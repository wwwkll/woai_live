"""短剧生成队列：单任务串行、直播互斥、工作流提交、OOM 降级与成品回收。

短剧任务使用独立的 `drama_job` 模型，不写直播 `comfy_job`；但复用同一套
ComfyUI HTTP 客户端、工作流编译器和内容寻址对象存储。同一时刻只允许一个
GPU 重任务运行，直播运行中不派发短剧任务。
"""
import copy
import hashlib
import json
import threading
import time
import uuid
from pathlib import Path

import httpx
from fastapi import APIRouter
from sqlalchemy import select

from ..comfy_runtime import ComfyClient, ComfyResponseError, settings, safe_file
from ..database import Entity
from . import rules as rule_scope
from .service import DramaError, alive, now_iso, ordered_segment_rows
from .workflow import (FIRST_PASS_MEGAPIXELS, WorkflowError, chunk_count, compile_template,
                       load_workflow, profile_for, reference_inputs, render, validate)

ACTIVE = ('queued', 'preparing', 'submitting', 'running', 'unknown', 'collecting')
TERMINAL = ('completed', 'partial', 'failed', 'oom', 'cancelled')
# 只需要核对ComfyUI服务、不需要读取数据库的状态。
REMOTE = ('submitting', 'unknown', 'running')
MAX_ATTEMPTS = 3
VIDEO_SUFFIXES = ('.mp4', '.webm', '.mkv', '.mov')


def drama_active(db):
    """是否有短剧任务正在占用 GPU；供直播队列让路。"""
    return bool(db.scalar(select(Entity.id).where(
        Entity.kind == 'drama_job', Entity.status.in_(ACTIVE)).limit(1)))


def _video_files(output):
    return [f for key in ('gifs', 'videos', 'images') for f in (output or {}).get(key, [])
            if Path(f.get('filename', '')).suffix.lower() in VIDEO_SUFFIXES]


def default_params(duration):
    """默认生成参数：一采固定 0.4 像素；分块和放大只作用于二采。"""
    return {'n_tiles': chunk_count(duration), 'scale': 2.0,
            'megapixels': FIRST_PASS_MEGAPIXELS}


def _public(row):
    data = row.data
    return {
        'id': row.id, 'status': row.status, 'version': row.version,
        'project_id': data.get('project_id'), 'episode_id': data.get('episode_id'),
        'segment_id': data.get('segment_id'), 'segment_no': data.get('segment_no'),
        'prompt_id': data.get('prompt_id'), 'pid': data.get('pid'),
        'duration': data.get('duration'), 'attempt': data.get('attempt', 0),
        'stage': data.get('stage') or 'full', 'batch': bool(data.get('batch')),
        'remote_prompt_id': data.get('remote_prompt_id'),
        'error': data.get('error'), 'oom': data.get('oom'),
        'results': data.get('results', []), 'created': row.created, 'updated': row.updated,
    }


def _context_snapshot(service, db, project, episode):
    """冻结提交时的文档、绑定知识和规则版本，运行中改规则不影响已入队任务。"""
    documents = []
    if project is not None:
        for row in service.db.list(db, 'drama_document'):
            if row.data.get('project_id') != project.id and row.parent != episode.id \
                    and row.data.get('episode_id') != episode.id:
                continue
            documents.append({'id': row.id, 'title': row.data.get('title') or '',
                              'type': row.data.get('type') or '',
                              'revision': row.data.get('revision', 1),
                              'body': row.data.get('draft') or ''})
    knowledge = []
    if project is not None:
        bound = {row.data.get('knowledge_id')
                 for row in service.db.list(db, 'drama_binding', project.id)
                 if row.status != 'deleted'}
        by_id, by_name = rule_scope.project_maps(service.db, db)
        for row in service.db.list(db, 'drama_knowledge_item'):
            if row.status == 'deleted':
                continue
            if row.data.get('kind') == 'rule':
                if not rule_scope.applies(row, project, by_id, by_name):
                    continue
            elif row.id not in bound and project.id not in (row.data.get('bound_projects') or []):
                continue
            knowledge.append({'id': row.id, 'kind': row.data.get('kind') or '',
                              'type': row.data.get('type') or '',
                              'title': row.data.get('title') or '',
                              'revision': row.data.get('revision', 1),
                              'read': row.data.get('read') or 'full',
                              'timing': row.data.get('timing') or '',
                              'tasks': row.data.get('tasks') or [],
                              'body': row.data.get('body') or ''})
    rules = [item for item in knowledge
             if item['kind'] == 'rule' and item['type'] != 'skill']
    digest = hashlib.sha256(json.dumps(
        [[item['id'], item['revision'], item['read']] for item in rules],
        ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()
    return {'captured_at': now_iso(), 'documents': documents,
            'knowledge': knowledge, 'rule_set': {'version': digest, 'items': rules}}


def _adopt_pass2(service, db, job, pass2):
    """二采完成后把仍采用一采的时间线片段切到二采，并保留撤销所需信息。"""
    timeline = db.get(Entity, 'timeline-' + job['episode_id'])
    if pass2 is None or timeline is None or timeline.kind != 'drama_timeline':
        return False
    clips = copy.deepcopy(timeline.data.get('clips') or {})
    entry = clips.get(job['segment_id'])
    if not entry or not entry.get('adopted'):
        return False
    if entry.get('stage') not in (None, '', 'pass1'):
        return False
    if entry.get('asset_id') == pass2['asset_id']:
        return False
    entry.update({'asset_id': pass2['asset_id'], 'stage': 'pass2',
                  'filename': pass2['filename'],
                  'previous_asset_id': entry.get('asset_id'),
                  'auto_switched_at': now_iso()})
    service.db.change(timeline, {**timeline.data, 'clips': clips})
    return True


class DramaQueue:
    def __init__(self, service):
        self.service = service
        self.config = settings(service.config)
        self.remote = ComfyClient(self.config, 'woai-drama-generation')
        self.stop = threading.Event()
        # 空闲时等待此事件；入队、取消、暂停等写操作主动唤醒，避免定时空转查库。
        self.wake = threading.Event()
        self.active_hint = False
        # 活动任务的内存副本：任务运行期间定时只查ComfyUI，不再读取数据库。
        self.active_job = None
        # 控制服务状态变化时置位，下一轮必须完整查库刷新会话与队列。
        self.session_dirty = True
        self.live = False
        self.paused = False
        self.thread = None
        self.tick_lock = threading.Lock()
        # 队列快照只在内存维护：启动和每次变化后重建，查询接口直接返回缓存，不查库。
        self.cache = None
        self.cache_dirty = True
        self.cache_lock = threading.Lock()
        self.health = {'connected': None, 'error': None}
        self.profile_failures = 0

    def state(self, db):
        return db.get(Entity, 'drama_queue') or self.service.db.add(
            db, 'drama_queue', {'paused': False, 'order': [], 'blocked_reason': None},
            'ready', id='drama_queue')

    def initialize(self, background=True):
        with self.service.lock, self.service.db.transaction() as db:
            state = self.state(db)
            for row in self.service.db.list(db, 'drama_job'):
                if row.status in ('submitting', 'running'):
                    self.service.db.change(row, status='unknown')
                elif row.status in ('preparing', 'collecting'):
                    # 重启时准备工作回到排队；回收工作放回队首继续回收，避免成品留在 ComfyUI 里没人认领。
                    if row.status == 'preparing':
                        self.service.db.change(row, status='queued')
                    if row.id not in state.data['order']:
                        self.service.db.change(state, {**state.data,
                                                       'order': [row.id, *state.data['order']]})
            self.active_hint = bool(state.data['order'])
            self.active_job = None
            self.session_dirty = True
        self.cache_dirty = True
        if background and self.config['enabled']:
            self.thread = threading.Thread(target=self.loop, name='drama-generation-queue', daemon=True)
            self.thread.start()

    def shutdown(self):
        self.stop.set()
        self.wake.set()
        if self.thread:
            self.thread.join()

    def live_active(self):
        with self.service.lock, self.service.db.transaction() as db:
            return self.service.active(db) is not None

    def notify_change(self):
        """控制服务状态变化：下一轮完整刷新会话与队列，不依赖定时查库。"""
        self.session_dirty = True
        self.wake.set()

    def check_remote(self, job):
        """活动任务期间只核对ComfyUI服务；状态不变时不读写数据库。"""
        if self.live or self.paused:
            return False
        try:
            return self.watch(job)
        except (ComfyResponseError, httpx.HTTPError):
            self.health.update(connected=False, error='ComfyUI连接或响应异常，短剧任务保留')
            return False

    def loop(self):
        while not self.stop.is_set():
            self.wake.clear()
            changed = False
            try:
                job = self.active_job
                if job and job['status'] in REMOTE and not self.session_dirty:
                    changed = self.check_remote(job)
                else:
                    self.tick()
            except (ComfyResponseError, httpx.HTTPError):
                self.health.update(connected=False, error='ComfyUI连接失败，短剧任务保留')
            except Exception as exc:
                self.health.update(connected=False,
                                   error='短剧队列暂不可用，任务保留：' + str(exc)[:200])
            if changed:
                # 状态已变化，立即走完整调度完成回收或派发下一任务。
                continue
            # 运行中按采样间隔只对账ComfyUI；队列空闲时只等待入队、会话变化或推送唤醒，不访问数据库。
            self.wake.wait(self.config['poll_seconds'] if self.active_hint else None)

    def change(self, job_id, status=None, **fields):
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, job_id)
            if row is None:
                return
            self.service.db.change(row, {**row.data, **fields}, status)
            if status:
                self.service.db.event(db, 'drama.generation.' + status,
                                      {'job_id': job_id, 'segment_id': row.data.get('segment_id')},
                                      task_id=job_id)
            value = _job_data(row)
        self.cache_dirty = True
        if value['status'] in ACTIVE and value['status'] != 'queued':
            self.active_job, self.active_hint = value, True
        elif self.active_job and self.active_job['id'] == job_id:
            # 当前任务离开推进状态后由下一轮完整调度派发或结束队列。
            self.active_job, self.active_hint = None, True

    def refresh(self):
        """用户手动刷新：只核对当前活动任务并返回最新快照，不派发新任务、不绕过暂停与直播互斥。"""
        job = self.active_job
        if job and job['status'] in REMOTE and not self.session_dirty:
            if self.check_remote(job):
                self.wake.set()
        return self.snapshot()

    def snapshot(self):
        """返回内存快照；只有队列发生变化时才重建并读取数据库。"""
        if self.cache_dirty:
            with self.cache_lock:
                if self.cache_dirty:
                    self.cache = self._build_snapshot()
                    self.cache_dirty = False
        return {**copy.deepcopy(self.cache), 'health': copy.deepcopy(self.health)}

    def detail(self, job_id):
        """按编号读取单个生成任务，包含已离开最近历史窗口的旧任务。"""
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, job_id)
            if row is None or row.kind != 'drama_job':
                raise DramaError('NOT_FOUND', '生成任务不存在', 404)
            return {**_public(row), 'context_snapshot': row.data.get('context_snapshot')}

    def _build_snapshot(self):
        with self.service.lock, self.service.db.transaction() as db:
            state = self.state(db)
            jobs = self.service.db.list(db, 'drama_job')
            active = next((row for row in jobs if row.status in ACTIVE and row.status != 'queued'), None)
            busy = any(row.status in ACTIVE for row in jobs)
            queued = {row.id: row for row in jobs if row.status == 'queued'}
            live = self.service.active(db) is not None
            mode = db.get(Entity, 'drama_mode')
            run_mode = (mode.status if mode is not None and mode.status in
                        ('IDLE', 'LIVE', 'DRAMA', 'MAINTENANCE') else 'IDLE')
            return {
                'enabled': self.config['enabled'], 'paused': state.data['paused'],
                'blocked_reason': state.data.get('blocked_reason'),
                'mode': 'LIVE' if live else ('DRAMA' if busy else 'IDLE'),
                'run_mode': run_mode,
                'deferred_for_live': live or run_mode in ('LIVE', 'MAINTENANCE'),
                'current': _public(active) if active else None,
                'queued': [_public(queued[item]) for item in state.data['order'] if item in queued],
                'history': [_public(row) for row in jobs if row.status in TERMINAL][-100:][::-1],
            }

    def candidates(self, episode_id):
        """列出本集可勾选生成的提示词，以及可批量二采的选中段。"""
        with self.service.lock, self.service.db.transaction() as db:
            episode = db.get(Entity, episode_id)
            if episode is None or episode.kind != 'drama_episode':
                raise DramaError('NOT_FOUND', '集不存在', 404)
            prompts, second_pass = [], []
            segments, _ = ordered_segment_rows(self.service.db, db, episode_id)
            for segment in segments:
                selected = segment.data.get('selected_prompt_id') or ''
                for prompt in alive(self.service.db.list(db, 'drama_prompt', segment.id)):
                    videos = prompt.data.get('videos') or []
                    stages = {item.get('stage') for item in videos}
                    has_video = bool(videos or prompt.data.get('video_asset_id'))
                    selected_prompt = prompt.id == selected or bool(prompt.data.get('selected'))
                    prompts.append({
                        'prompt_id': prompt.id, 'pid': prompt.data.get('pid'),
                        'intro': prompt.data.get('intro'), 'prompt': prompt.data.get('prompt'),
                        'segment_id': segment.id, 'segment_order': segment.data.get('order'),
                        'segment_no': segment.data.get('no'),
                        'duration': segment.data.get('duration'),
                        'status': prompt.status, 'video_status': prompt.data.get('video_status'),
                        'has_video': has_video, 'selected': selected_prompt,
                        'videos': len(videos),
                    })
                    if selected_prompt and 'pass1' in stages and 'pass2' not in stages:
                        second_pass.append({'segment_id': segment.id,
                                            'segment_order': segment.data.get('order'),
                                            'segment_no': segment.data.get('no'),
                                            'prompt_id': prompt.id, 'pid': prompt.data.get('pid'),
                                            'duration': segment.data.get('duration')})
            return {'episode_id': episode_id, 'prompts': prompts,
                    'second_pass': second_pass}

    def batch(self, episode_id, payload):
        prompt_ids = payload.get('prompt_ids')
        if not isinstance(prompt_ids, list) or not prompt_ids:
            raise DramaError('INVALID_ARGUMENT', '请先勾选要生成的提示词')
        submitted, skipped = [], []
        with self.service.lock, self.service.db.transaction() as db:
            rows = {row.id: row for row in alive(self.service.db.list(db, 'drama_prompt'))}
            segments = {row.id: row for row in alive(self.service.db.list(db, 'drama_segment'))}
        for prompt_id in prompt_ids:
            prompt = rows.get(prompt_id)
            if prompt is None or prompt.parent not in segments:
                skipped.append({'prompt_id': prompt_id, 'reason': '提示词不存在'})
                continue
            if prompt.data.get('videos') or prompt.data.get('video_asset_id'):
                skipped.append({'prompt_id': prompt_id, 'pid': prompt.data.get('pid'),
                                'reason': '已有视频，不重抽'})
                continue
            try:
                job = self.enqueue(prompt.parent, {'prompt_id': prompt.id, 'batch': True})
                submitted.append(job)
            except DramaError as exc:
                skipped.append({'prompt_id': prompt_id, 'pid': prompt.data.get('pid'),
                                'reason': exc.message})
        return {'episode_id': episode_id, 'submitted': submitted, 'skipped': skipped}

    def second_pass(self, episode_id, payload):
        segment_ids = payload.get('segment_ids')
        data = self.candidates(episode_id)
        targets = data['second_pass']
        if isinstance(segment_ids, list) and segment_ids:
            targets = [item for item in targets if item['segment_id'] in segment_ids]
        submitted, skipped = [], []
        for item in targets:
            try:
                job = self.enqueue(item['segment_id'], {'prompt_id': item['prompt_id'],
                                                       'stage': 'pass2'})
                submitted.append(job)
            except DramaError as exc:
                skipped.append({**item, 'reason': exc.message})
        return {'episode_id': episode_id, 'submitted': submitted, 'skipped': skipped}

    def enqueue(self, segment_id, payload):
        if not self.config['enabled']:
            raise DramaError('COMFY_DISABLED', 'ComfyUI生成尚未启用，请先完成配置', 409)
        with self.service.lock, self.service.db.transaction() as db:
            if self.service.active(db):
                raise DramaError('LIVE_ACTIVE', '直播运行中，不能派发短剧生成任务', 409)
            segment = db.get(Entity, segment_id)
            if segment is None or segment.kind != 'drama_segment' or segment.status == 'deleted':
                raise DramaError('NOT_FOUND', '分镜段不存在', 404)
            prompt_id = payload.get('prompt_id') or segment.data.get('selected_prompt_id')
            prompt = db.get(Entity, prompt_id) if prompt_id else None
            if prompt is None or prompt.kind != 'drama_prompt' or prompt.parent != segment.id \
                    or prompt.status == 'deleted':
                raise DramaError('NOT_FOUND', '分镜段没有可生成的提示词', 404)
            # 生成默认只跑一采；二采必须由用户单独触发，并从一采保存的 latent 还原。
            stage = payload.get('stage') or 'pass1'
            if stage not in ('full', 'pass1', 'pass2'):
                raise DramaError('INVALID_ARGUMENT', '生成阶段只能是 full、pass1 或 pass2')
            if (prompt.data.get('videos') or prompt.data.get('video_asset_id')) \
                    and stage != 'pass2' and not payload.get('rerun'):
                raise DramaError('ALREADY_GENERATED', '该提示词已有视频；需要更多选择请新增提示词', 409)
            if stage == 'pass2':
                videos = prompt.data.get('videos') or []
                if not any(item.get('stage') == 'pass1' for item in videos):
                    raise DramaError('NO_PASS1', '该提示词还没有完成一采，不能二采', 409)
                if not (prompt.data.get('latents') or {}).get('video'):
                    raise DramaError('NO_PASS1_LATENT',
                                     '该提示词的一采没有保存 latent，请重新生成一采', 409)
            jobs = self.service.db.list(db, 'drama_job')
            if any(row.data.get('prompt_id') == prompt.id and row.status in ACTIVE for row in jobs):
                raise DramaError('DUPLICATE_JOB', '该提示词已经在生成队列中', 409)
            if len([row for row in jobs if row.status in ACTIVE]) >= 100:
                raise DramaError('QUEUE_FULL', '短剧生成队列已满', 409)
            episode = db.get(Entity, segment.parent)
            if episode is None:
                raise DramaError('NOT_FOUND', '分镜段所属集不存在', 404)
            project = db.get(Entity, episode.parent) if episode else None
            job = self.service.db.add(db, 'drama_job', {
                'project_id': project.id if project else '',
                'episode_id': episode.id,
                'episode_no': episode.data.get('no'),
                'segment_id': segment.id,
                'segment_order': segment.data.get('order'),
                'segment_no': segment.data.get('no'),
                'prompt_id': prompt.id,
                'pid': prompt.data.get('pid'),
                'prompt_revision': prompt.data.get('revision', 1),
                'stage': stage,
                'batch': bool(payload.get('batch')),
                'duration': segment.data.get('duration'),
                'prompt_text': prompt.data.get('prompt', ''),
                'context_snapshot': _context_snapshot(self.service, db, project, episode),
                'attempt': 0, 'oom': [], 'results': [], 'error': None,
                'remote_prompt_id': None, 'params': None, 'template': None,
            }, 'queued', parent=segment.id)
            state = self.state(db)
            self.service.db.change(state, {**state.data, 'order': [*state.data['order'], job.id]})
            self.service.db.event(db, 'drama.generation.queued',
                                  {'job_id': job.id, 'segment_id': segment.id,
                                   'prompt_id': prompt.id}, task_id=job.id)
            self.active_hint = True
            self.wake.set()
            return _public(job)

    def cancel(self, job_id):
        with self.service.lock, self.service.db.transaction() as db:
            job = db.get(Entity, job_id)
            if job is None or job.kind != 'drama_job':
                raise DramaError('NOT_FOUND', '生成任务不存在', 404)
            if job.status not in ('queued', 'preparing', 'submitting', 'running', 'unknown', 'collecting'):
                return _public(job)
            remote_id = job.data.get('remote_prompt_id')
            state = self.state(db)
            order = [item for item in state.data['order'] if item != job.id]
            self.service.db.change(state, {**state.data, 'order': order})
            self.service.db.change(job, {**job.data, 'error': '用户取消'}, 'cancelled')
            # 取消后把仍显示“生成中”的提示词和分镜段恢复成可再次生成的状态。
            prompt = db.get(Entity, job.data.get('prompt_id')) if job.data.get('prompt_id') else None
            if prompt is not None and prompt.data.get('video_status') == 'generating':
                value = 'completed' if (prompt.data.get('videos')
                                        or prompt.data.get('video_asset_id')) else 'draft'
                self.service.db.change(prompt, {**prompt.data, 'video_status': value})
            segment = db.get(Entity, job.data.get('segment_id')) if job.data.get('segment_id') else None
            if segment is not None and segment.data.get('video_status') == 'generating':
                value = 'completed' if segment.data.get('selected_video_asset_id') else 'draft'
                self.service.db.change(segment, {**segment.data, 'video_status': value})
        self.cache_dirty = True
        if self.active_job and self.active_job['id'] == job_id:
            self.active_job = None
        self.wake.set()
        if remote_id:
            try:
                self.remote.cancel(remote_id)
            except Exception:
                pass
        return {'id': job_id, 'status': 'cancelled'}

    def pause(self, paused, reason=None):
        with self.service.lock, self.service.db.transaction() as db:
            state = self.state(db)
            self.service.db.change(state, {**state.data, 'paused': bool(paused),
                                           'blocked_reason': None if not paused else (reason or '用户暂停')})
        self.cache_dirty = True
        self.paused = bool(paused)
        self.wake.set()
        return self.snapshot()

    def tick(self):
        if self.stop.is_set() or not self.config['enabled'] or not self.tick_lock.acquire(blocking=False):
            return
        try:
            self.live = self.live_active()
            self.session_dirty = False
            if self.live:
                return
            self._tick()
        finally:
            self.cache_dirty = True
            self.tick_lock.release()

    def _tick(self):
        with self.service.lock, self.service.db.transaction() as db:
            state = self.state(db)
            mode = db.get(Entity, 'drama_mode')
            if mode is not None and mode.status in ('LIVE', 'MAINTENANCE'):
                self.paused = True
                self.active_hint = False
                self.active_job = None
                return
            if state.data['paused'] or not state.data['order']:
                self.paused = bool(state.data['paused'])
                self.active_hint = False
                self.active_job = None
                return
            self.paused = False
            self.active_hint = True
            waiting_id = state.data['order'][0]
            row = db.get(Entity, waiting_id)
            if row is None or row.status not in ('queued', 'unknown', 'submitting', 'running', 'collecting'):
                self.active_job = None
                self.service.db.change(state, {**state.data, 'order': state.data['order'][1:]})
                return
            job = _job_data(row)
            # 排队任务还需要准备和提交；其余状态交给远端对账或回收。
            self.active_job = None if job['status'] == 'queued' else job
        if job['status'] == 'queued':
            self.prepare(job)
        elif job['status'] == 'collecting':
            self.collect(job)
        else:
            self.watch(job)

    def prepare(self, job):
        if self.live_active():
            return
        try:
            with self.service.lock, self.service.db.transaction() as db:
                segment = db.get(Entity, job['segment_id'])
                prompt = db.get(Entity, job['prompt_id'])
                episode = db.get(Entity, job['episode_id'])
                project = db.get(Entity, job['project_id']) if job.get('project_id') else None
                if not segment or not prompt or not episode:
                    raise WorkflowError('分镜、提示词或集已不存在')
                source_root = ((project.data.get('settings') or {}).get('import_source', '')
                               if project else '')
                profile = profile_for(segment, self.service.db.list(db, 'drama_workflow_profile'))
                workflow, digest = load_workflow(segment, self.service.store, source_root, profile)
                assets = {asset.id: asset for asset in self.service.db.list(db, 'drama_asset')}
                refs = reference_inputs(prompt, assets)
                params = dict(job.get('params') or default_params(job['duration']))
                if params.get('megapixels') is None:
                    params['megapixels'] = FIRST_PASS_MEGAPIXELS
                stage = job.get('stage') or 'pass1'
                latents = dict(prompt.data.get('latents') or {}) if stage == 'pass2' else None
                if stage == 'pass2' and not (latents or {}).get('video'):
                    raise WorkflowError('二采缺少一采保存的 latent，请重新生成一采')
                attempt = int(job.get('attempt') or 1)
                self.service.db.change(segment, {**segment.data, 'video_status': 'generating'})
                self.service.db.change(prompt, {**prompt.data, 'video_status': 'generating'})
            template = compile_template(workflow, self.remote)
            refs = self.upload_refs(refs, assets)
            validate(template, job['prompt_text'], job['duration'], refs)
            with self.service.lock, self.service.db.transaction() as db:
                row = db.get(Entity, job['id'])
                if row is None or row.status != 'queued':
                    return
                self.service.db.change(row, {
                    **row.data, 'template': template, 'refs': refs, 'stage': stage,
                    'latents': latents, 'workflow_checksum': digest, 'params': params,
                    'attempt': attempt, 'remote_prompt_id': str(uuid.uuid4()),
                    'submitted_at': time.time(),
                }, 'submitting')
            self.submit(job['id'])
        except (WorkflowError, ValueError) as exc:
            self.fail(job['id'], '准备失败：' + str(exc))
        except httpx.HTTPError:
            self.fail(job['id'], 'ComfyUI连接失败，未提交生成')
        except Exception:
            self.fail(job['id'], '准备失败，请检查工作流、参考素材和ComfyUI连接')

    def upload_refs(self, refs, assets):
        """把提示词引用的参考文件送进ComfyUI输入目录，图中改用实际上传文件名。

        ComfyUI按文件名读取参考图/音频；平台素材只存在受管存储里，不能假定
        用户已手工把文件放到ComfyUI的input目录。
        """
        for ref in refs:
            asset = assets.get(ref['asset_id'])
            data = (asset.data if asset is not None else {}) or {}
            key = data.get('media_key') or ''
            if not key:
                raise WorkflowError('参考素材没有可上传的文件：'
                                    + (ref.get('name') or ref['asset_id']))
            suffix = Path(ref.get('input_name') or '').suffix or '.png'
            name = (data.get('checksum') or hashlib.sha256(key.encode()).hexdigest())[:16] + suffix
            with self.service.store.get(key) as source:
                uploaded = self.remote.upload(source, name)
            ref['input_name'] = uploaded.split('/')[-1]
        return refs

    def submit(self, job_id):
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, job_id)
            if row is None or row.status not in ('submitting', 'unknown'):
                return
            job = _job_data(row)
        try:
            graph = render(job['template'], job['prompt_text'], job['duration'], job['refs'],
                           self.output_prefix(job), stage=job.get('stage') or 'pass1',
                           latents=job.get('latents'), **(job['params'] or {}))
            result = self.remote.submit(graph, job['remote_prompt_id'])
            if result.get('prompt_id') != job['remote_prompt_id']:
                raise ValueError('ComfyUI未返回预分配任务编号')
            self.change(job_id, 'running', error=None)
        except WorkflowError as exc:
            self.fail(job_id, str(exc))
        except httpx.HTTPError as exc:
            if getattr(getattr(exc, 'response', None), 'status_code', 0) == 400:
                self.fail(job_id, 'ComfyUI拒绝工作流，请检查节点参数与模型文件')
            else:
                self.change(job_id, 'unknown', error='提交结果未知，保留远端编号，不自动重发')
        except Exception:
            self.change(job_id, 'unknown', error='远端提交回执异常，须按已记录编号核对')

    def watch(self, job):
        """按远端编号对账；返回True表示状态已变化，需要下一次完整调度。"""
        remote = self.remote.queue()
        self.health.update(connected=True, error=None)
        running = any(item[1] == job['remote_prompt_id'] for item in remote['queue_running'])
        pending = any(item[1] == job['remote_prompt_id'] for item in remote['queue_pending'])
        history = self.remote.history(job['remote_prompt_id'])
        if history:
            status = history.get('status', {})
            if status.get('status_str') == 'error':
                message = str(status.get('messages', [])).lower()
                oom = any(text in message for text in
                          ('outofmemory', 'out of memory', 'cuda_error_out_of_memory'))
                if oom:
                    self.retry_oom(job)
                else:
                    self.fail(job['id'], 'ComfyUI执行失败，已保留远端任务编号')
                # 失败或降级重排都由下一次完整调度接手，不使用旧远端编号继续对账。
                self.active_job = None
                return True
            if status.get('completed'):
                self.change(job['id'], 'collecting', output_history=history.get('outputs', {}))
                return True
        if not running and not pending and not history:
            if job['status'] != 'unknown':
                self.change(job['id'], 'unknown', error='远端队列及历史暂未找到该任务，需要人工核对；不会自动重发')
                return True
            return False
        if time.time() - job.get('submitted_at', 0) > self.config['task_timeout_seconds']:
            self.fail(job['id'], '生成超时，已保留远端编号')
            self.active_job = None
            return True
        return False

    def retry_oom(self, job):
        attempt = int(job.get('attempt', 1))
        self.profile_failures += 1
        if attempt >= MAX_ATTEMPTS:
            self.fail(job['id'], '二采连续OOM，已停止重试；一采未完成时整段标记失败', status='oom')
            if self.profile_failures >= 2:
                self.pause(True, '同一工作流连续OOM，请检查显存后手动继续')
            return
        params = dict(job.get('params') or default_params(job['duration']))
        if params.get('megapixels') is None:
            params['megapixels'] = FIRST_PASS_MEGAPIXELS
        if attempt == 1:
            params['n_tiles'] = min(int(params.get('n_tiles', 2)) + 1, 5)
        else:
            params['scale'] = max(1.0, float(params.get('scale', 2.0)) - 0.5)
        try:
            self.remote.cancel(job['remote_prompt_id'])
        except Exception:
            pass
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, job['id'])
            state = self.state(db)
            order = [item for item in state.data['order'] if item != job['id']]
            self.service.db.change(state, {**state.data, 'order': [job['id'], *order]})
            self.service.db.change(row, {
                **row.data, 'params': params, 'attempt': attempt + 1,
                'remote_prompt_id': str(uuid.uuid4()),
                'submitted_at': None, 'oom': [*(row.data.get('oom') or []),
                                              {'attempt': attempt, 'params': copy.deepcopy(job.get('params'))}],
                'error': None,
            }, 'queued')

    def _store_latents(self, job, history):
        """把一采保存的视频/音频 latent 送进 ComfyUI 输入目录，供二采从 latent 加载。

        走 ComfyUI 自己的上传接口，不依赖平台进程对 ComfyUI 安装目录的文件权限。
        """
        names = {}
        limit = self.service.config['imports']['max_file_mb'] * 1024**2
        for node_id, key in (('276', 'video'), ('277', 'audio')):
            entries = ((history.get(node_id) or {}).get('latents') or [])
            if not entries:
                continue
            entry = entries[0]
            handle = self.remote.download({**entry, 'type': entry.get('type') or 'output'}, limit)
            try:
                name = 'drama_%s_%s.latent' % (job['id'][:8], key)
                names[key] = self.remote.upload(handle, name).split('/')[-1]
            finally:
                handle.close()
        return names

    def collect(self, job):
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, job['id'])
            if row is None:
                return
            job = _job_data(row)
        history = job.get('output_history') or {}
        if not history:
            history = self.remote.history(job['remote_prompt_id']).get('outputs', {})
        results = []
        for node_id in ('12', '207'):
            files = _video_files(history.get(node_id) or {})
            if not files:
                continue
            file = files[0]
            safe_file(file)
            handle = self.remote.download(file, self.service.config['imports']['max_file_mb'] * 1024**2)
            try:
                stored = self.service.store.put(handle, self.service.config['imports']['max_file_mb'] * 1024**2)
            finally:
                handle.close()
            stage = 'pass1' if node_id == '12' else 'pass2'
            results.append({'stage': stage, 'node_id': node_id, **stored,
                            'filename': file.get('filename', ''), 'prompt_id': job['prompt_id']})
        if not results:
            self.fail(job['id'], '生成结束但没有可回收的视频')
            return
        latents = {}
        if (job.get('stage') or 'pass1') == 'pass1':
            latents = self._store_latents(job, history)
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, job['id'])
            prompt = db.get(Entity, job['prompt_id'])
            segment = db.get(Entity, job['segment_id'])
            assets = []
            for item in results:
                asset = self.service.db.add(db, 'drama_asset', {
                    'type': '视频', 'name': '第%02d段 %s %s' % (
                        job.get('segment_no') or 0, job.get('pid') or 'A',
                        '一采' if item['stage'] == 'pass1' else '二采'),
                    'owner': '', 'cat1': '视频', 'cat2': '短剧生成',
                    'desc': 'ComfyUI短剧生成输出；来源任务 %s。' % job['id'],
                    'use': '第%02d段提示词%s' % (job.get('segment_no') or 0, job.get('pid') or 'A'),
                    'media_id': '', 'media_key': item['key'], 'checksum': item['checksum'],
                    'size': item['size'], 'storage_driver': 'local',
                    'mime': 'video/mp4', 'source_path': item['filename'],
                    'stage': item['stage'], 'generation_job_id': job['id'],
                }, 'active', parent=job['project_id'])
                assets.append({'asset_id': asset.id, 'stage': item['stage'],
                               'media_key': item['key'], 'checksum': item['checksum'],
                               'size': item['size'], 'filename': item['filename']})
            final = next((x for x in assets if x['stage'] == 'pass2'), assets[0])
            if prompt:
                self.service.db.change(prompt, {
                    **prompt.data, 'videos': [*(prompt.data.get('videos') or []), *assets],
                    'latents': latents or prompt.data.get('latents') or {},
                    'video_asset_id': final['asset_id'], 'video_status': 'completed',
                    'rerun_suggested': False, 'rerun_reason': '', 'rerun_suggested_at': '',
                })
            if segment:
                self.service.db.change(segment, {
                    **segment.data, 'selected_video_asset_id': final['asset_id'],
                    'video_status': 'completed',
                })
            # 二采完成后，若该段当前采用的是一采，自动切换到二采并保留采用状态；
            # 用户仍可在时间线里选回一采，视为撤销。
            pass2 = next((x for x in assets if x['stage'] == 'pass2'), None)
            _adopt_pass2(self.service, db, job, pass2)
            self.service.db.change(row, {**row.data, 'results': assets, 'error': None},
                                   'completed')
            state = self.state(db)
            self.service.db.change(state, {
                **state.data,
                'order': [item for item in state.data['order'] if item != job['id']],
            })
        self.profile_failures = 0

    def fail(self, job_id, message, status='failed'):
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, job_id)
            if row is None:
                return
            self.service.db.change(row, {**row.data, 'error': message, 'completed_at': time.time()}, status)
            state = self.state(db)
            self.service.db.change(state, {**state.data,
                                           'order': [item for item in state.data['order'] if item != job_id]})
            prompt = db.get(Entity, row.data.get('prompt_id'))
            if prompt:
                self.service.db.change(prompt, {**prompt.data, 'video_status': status})
            segment = db.get(Entity, row.data.get('segment_id'))
            if segment:
                self.service.db.change(segment, {**segment.data, 'video_status': status})

    def output_prefix(self, job):
        return 'drama/%s/ep%02d/seg%02d/%s' % (
            (job.get('project_id') or 'project')[:8],
            int(job.get('episode_no') or 0), int(job.get('segment_no') or 0),
            job.get('pid') or 'A')


def _job_data(row):
    return {'id': row.id, 'status': row.status, **copy.deepcopy(row.data)}


def create_router(queue):
    api = APIRouter(prefix='/api/drama')

    @api.get('/queue')
    def snapshot():
        return {'ok': True, 'data': queue.snapshot()}

    @api.post('/queue/refresh')
    def refresh_queue():
        return {'ok': True, 'data': queue.refresh()}

    @api.post('/segments/{segment_id}/generate')
    def generate(segment_id: str, payload: dict | None = None):
        return {'ok': True, 'data': queue.enqueue(segment_id, payload or {})}

    @api.get('/episodes/{episode_id}/generation-candidates')
    def candidates(episode_id: str):
        return {'ok': True, 'data': queue.candidates(episode_id)}

    @api.post('/episodes/{episode_id}/generate-batch')
    def generate_batch(episode_id: str, payload: dict | None = None):
        return {'ok': True, 'data': queue.batch(episode_id, payload or {})}

    @api.post('/episodes/{episode_id}/second-pass-batch')
    def second_pass_batch(episode_id: str, payload: dict | None = None):
        return {'ok': True, 'data': queue.second_pass(episode_id, payload or {})}

    @api.post('/queue/{job_id}/cancel')
    def cancel(job_id: str):
        return {'ok': True, 'data': queue.cancel(job_id)}

    @api.post('/queue/pause')
    def pause(payload: dict | None = None):
        value = payload or {}
        return {'ok': True, 'data': queue.pause(bool(value.get('paused', True)),
                                                value.get('reason'))}

    return api
