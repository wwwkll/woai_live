"""短剧生成队列：单任务串行、直播互斥、工作流提交、OOM 降级与成品回收。

短剧任务使用独立的 `drama_job` 模型，不写直播 `comfy_job`；但复用同一套
ComfyUI HTTP 客户端、工作流编译器和内容寻址对象存储。同一时刻只允许一个
GPU 重任务运行，直播运行中不派发短剧任务。
"""
import copy
import hashlib
import json
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
from fastapi import APIRouter
from sqlalchemy import select

from ..comfy_runtime import ComfyClient, ComfyResponseError, settings, safe_file
from ..database import Entity
from . import rules as rule_scope
from .audio_workflow import compile_audio, inject_audio, load_audio_workflow
from .service import (DramaError, DramaService, GEN_MODE_LABELS, alive,
                      effective_record, now_iso, ordered_segment_rows)
from .pipeline_production import enforce_image_preflight, image_source_inputs
from .pipeline_images import flag_image_routes, request_plan_fields, update_image_plan
from .sound import GENERATABLE as SOUND_GENERATABLE
from .sound import MAX_AUDIO_SECONDS
from .sound import PLAN_KIND as SOUND_PLAN_KIND
from .sound import SoundService, plan_id as sound_plan_id
from .sound_prompt import SoundPromptService
from .workflow import (FIRST_PASS_MEGAPIXELS, WorkflowError, chunk_count, compile_template,
                       load_workflow, profile_for, reference_inputs, render, validate)
from .h3_audio import POLICY_KEY, short_reference
from .image_workflow import (IMAGE_ASPECT, IMAGE_MEGAPIXELS, ImageWorkflowError,
                             api_image_graph_nodes, check_image_reference_count, compile_image,
                             h3_api_image, h3_background_upload, h3_image_node_types,
                             image_output_size, image_repaint_base_slot, image_workflow_retired,
                             inject, load_workflow as load_image_file,
                             qwen_api_image, randomize_seeds, standard_image_workflow_rows,
                             workflow_accepts_route)
from . import tela as tela_engine

ACTIVE = ('queued', 'preparing', 'submitting', 'running', 'unknown', 'collecting')
TERMINAL = ('completed', 'partial', 'failed', 'oom', 'cancelled')
# 只需要核对ComfyUI服务、不需要读取数据库的状态。
REMOTE = ('submitting', 'unknown', 'running')
MAX_ATTEMPTS = 3
VIDEO_SUFFIXES = ('.mp4', '.webm', '.mkv', '.mov')
IMAGE_SUFFIXES = ('.png', '.jpg', '.jpeg', '.webp')
AUDIO_SUFFIXES = ('.flac', '.wav', '.mp3', '.ogg', '.opus')
SOUND_MAX_SECONDS = MAX_AUDIO_SECONDS
# 音频显存不足时按采样步数降级；工作流默认 8 步 lcm。
SOUND_STEPS = (8, 6, 4)
# 四类任务分组：生图、视频生成、二采、声音。新任务进入自己组末尾，减少ComfyUI换模型。
# 视频生成组同时容纳 ComfyUI 一采与 Tela 单次出片；二采只属于 ComfyUI。
TASK_KINDS = ('image', 'pass1', 'pass2', 'sound')
TASK_KIND_LABELS = {'image': '生图', 'pass1': '视频生成', 'pass2': '二采', 'sound': '声音'}
# 视频引擎：提交时冻结引擎与参数，之后改配置不影响已排队任务。
ENGINES = ('comfyui', 'tela')
ENGINE_LABELS = {'comfyui': 'ComfyUI', 'tela': tela_engine.ENGINE_LABEL}
# 提交来源：页面、获授权 Agent、MCP 或插件；用于队列里区分同一段的多次生成。
SUBMIT_SOURCES = ('page', 'agent', 'mcp', 'plugin', 'api')
DEFAULT_SUBMIT_SOURCE = 'api'
IMAGE_MEGAPIXELS = 2.0
IMAGE_MAX_MEGAPIXELS = 2.0
IMAGE_MIN_MEGAPIXELS = 1.0
IMAGE_DEGRADE_STEP = 0.5


def drama_active(db):
    """是否有短剧任务正在占用 GPU；供直播队列让路。"""
    return bool(db.scalar(select(Entity.id).where(
        Entity.kind == 'drama_job', Entity.status.in_(ACTIVE)).limit(1)))


def _video_files(output):
    return [f for key in ('gifs', 'videos', 'images') for f in (output or {}).get(key, [])
            if Path(f.get('filename', '')).suffix.lower() in VIDEO_SUFFIXES]


def _image_files(output):
    return [f for key in ('images',) for f in (output or {}).get(key, [])
            if Path(f.get('filename', '')).suffix.lower() in IMAGE_SUFFIXES]


def _audio_files(output):
    return [f for key in ('audio', 'audios', 'files', 'gifs')
            for f in (output or {}).get(key, [])
            if Path(f.get('filename', '')).suffix.lower() in AUDIO_SUFFIXES]


def job_kind(data):
    """任务类型：旧任务没有 kind 时按 stage 推导。"""
    kind = (data or {}).get('kind')
    if kind in TASK_KINDS:
        return kind
    return 'pass2' if (data or {}).get('stage') == 'pass2' else 'pass1'


# 用户明确打回后关键帧进入返修；返修完成前不能被下游视频继续引用。
FRAME_REWORK_STATES = ('changes_requested', 'in_progress')


def frame_usable(frame):
    """当前关键帧是否可直接用于下游：有图且未被用户打回，不再要求人工确认。"""
    if not isinstance(frame, dict) or not frame.get('current'):
        return False
    if (frame.get('status') or '') in FRAME_REWORK_STATES:
        return False
    image = frame.get('image') or {}
    return bool(image.get('asset_id') and image.get('media_key'))


def type_order(state_data):
    """大组顺序：保留已登记的，缺失的按默认顺序补齐。"""
    order = [item for item in (state_data or {}).get('type_order') or []
             if item in TASK_KINDS]
    for kind in TASK_KINDS:
        if kind not in order:
            order.append(kind)
    return order


def rebuild_order(order, kinds, order_types):
    """按大组顺序重建执行顺序；组内保持传入的相对顺序。"""
    valid = [item for item in order if item in kinds]
    result = []
    for kind in order_types:
        result.extend([item for item in valid if kinds[item] == kind])
    result.extend([item for item in valid if item not in result])
    return result


def default_params(duration):
    """保留已经登记的旧版 ComfyUI 视频任务参数。"""
    return {'n_tiles': chunk_count(duration), 'scale': 2.0,
            'megapixels': FIRST_PASS_MEGAPIXELS}


def _first_pass_params(megapixels=None):
    """只保留显式指定的一采像素；默认宽高和二采倍率由模板给出。"""
    if megapixels is None:
        return None
    return {'n_tiles': chunk_count(5), 'megapixels': float(megapixels)}


def video_render_params(job):
    """新任务保留模板实际画幅、像素及倍率；旧任务继续采用已排队时的规则。"""
    if job.get('video_uses_workflow_defaults'):
        return {'n_tiles': chunk_count(job['duration']), **(job.get('params') or {})}
    value = dict(job.get('params') or default_params(job['duration']))
    if value.get('megapixels') is None:
        value['megapixels'] = FIRST_PASS_MEGAPIXELS
    return value


def engine_of(data):
    """任务引擎：旧任务没有 engine 时按 ComfyUI 处理。"""
    value = (data or {}).get('engine')
    return value if value in ENGINES else 'comfyui'


def source_of(data):
    value = (data or {}).get('source')
    return value if value in SUBMIT_SOURCES else DEFAULT_SUBMIT_SOURCE


def _elapsed(data, start_key, end_key=None):
    """排队时间与运行时间分开计算，尚未开始的按提交至今估算。"""
    start = (data or {}).get(start_key)
    if not start:
        return 0
    end = (data or {}).get(end_key) if end_key else None
    return round(max(0.0, float(end or time.time()) - float(start)), 3)


def _tela_seed(segment_id, prompt_id):
    """Tela 任务稳定随机种子：同一段同一提示词重跑可复现，不随重启变化。"""
    key = 'tela:%s:%s' % (segment_id, prompt_id)
    return int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], 'big') >> 11


def _public(row):
    data = row.data
    kind = job_kind(data)
    return {
        'id': row.id, 'status': row.status, 'version': row.version,
        'kind': kind, 'kind_label': TASK_KIND_LABELS.get(kind, kind),
        'project_id': data.get('project_id'), 'episode_id': data.get('episode_id'),
        'segment_id': data.get('segment_id'), 'segment_no': data.get('segment_no'),
        'prompt_id': data.get('prompt_id'), 'pid': data.get('pid'),
        'request_id': data.get('request_id'), 'image_no': data.get('image_no'),
        'gen_mode': data.get('gen_mode'), 'negative_prompt': data.get('negative_prompt'),
        'image_workflow_id': data.get('image_workflow_id'),
        'image_workflow_version': data.get('image_workflow_version'),
        'seed': (data.get('params') or {}).get('seed'),
        'clip_id': data.get('clip_id'), 'category': data.get('category'),
        'clip_name': data.get('clip_name'),
        'target_duration_ms': data.get('target_duration_ms'),
        'seconds': data.get('seconds'),
        'audio_prompt': (data.get('audio_prompt') or '')[:400],
        'has_audio_prompt': bool(data.get('audio_prompt')),
        'degraded': bool(data.get('degraded')),
        'duration': data.get('duration'), 'attempt': data.get('attempt', 0),
        'stage': data.get('stage') or 'full', 'batch': bool(data.get('batch')),
        'engine': engine_of(data), 'engine_label': ENGINE_LABELS.get(engine_of(data), ''),
        'workflow_version': data.get('workflow_version'),
        'engine_params': copy.deepcopy(data.get('engine_params') or {}),
        'ref_order': copy.deepcopy(data.get('ref_order') or []),
        'planned_seconds': data.get('planned_seconds'),
        'planned_frames': data.get('planned_frames'),
        'source': source_of(data), 'source_label': {
            'page': '页面提交', 'agent': 'Agent 提交', 'mcp': 'MCP 提交',
            'plugin': '插件提交', 'api': '接口提交'}.get(source_of(data), ''),
        'queued_at': data.get('queued_at') or row.created,
        'started_at': data.get('started_at'), 'finished_at': data.get('finished_at'),
        'queue_seconds': _elapsed({**data, 'queued_at': data.get('queued_at') or row.created},
                                  'queued_at', 'started_at'),
        'run_seconds': _elapsed(data, 'started_at', 'finished_at') if data.get('started_at') else 0,
        'waiting_reason': data.get('waiting_reason') or '',
        'progress': None, 'late': bool(data.get('late')),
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
    # 合并调度来源标识：与直播生成队列按提交时间共用本地 ComfyUI。
    name = 'drama'
    label = '短剧生成队列'
    executor = 'local-comfyui'

    def __init__(self, service):
        self.service = service
        # 由 main 注入语言模型服务，声音任务准备阶段用它转换音频提示词。
        self.llm = getattr(service, 'llm', None)
        # 声音方案读写复用同一业务服务，避免队列直接拼装片段结构。
        self.sound_plan = SoundService(service)
        self.config = settings(service.config)
        self.remote = ComfyClient(self.config, 'woai-drama-generation')
        # Tela 视频引擎：命令行提交、单条串行；与 ComfyUI 共用同一张显卡。
        self.tela = tela_engine.TelaEngine(service.config)
        # 最近一次真正开始运行的引擎；跨引擎派发前先核对资源释放。
        self.last_engine = None
        # 显卡切换等待：任务保留在队首，只核对资源状态，不查数据库。
        self.switch_wait = None
        # 下一条视频任务的非显卡输入（提示词文件等）可提前准备，只存内存。
        self.prefetched = {}
        # 正在运行的 Tela 进程号，供取消与反向切换核对。
        self.tela_pid = None
        self.stop = threading.Event()
        # 合并调度裁决器；未注入时按单队列运行，不影响隔离测试。
        self.arbiter = None
        # 因另一来源更早提交的任务而让位时的说明，供界面显示。
        self.defer_reason = None
        # 空闲时等待此事件；入队、取消、暂停等写操作主动唤醒，避免定时空转查库。
        self.wake = threading.Event()
        self.image_result_hooks = set()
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
        row = db.get(Entity, 'drama_queue')
        if row is None:
            return self.service.db.add(
                db, 'drama_queue', {'paused': False, 'order': [], 'blocked_reason': None,
                                    'type_order': list(TASK_KINDS)},
                'ready', id='drama_queue')
        if 'type_order' not in row.data:
            # 旧队列没有分组顺序；补默认值，不改变现有任务顺序。
            row.data['type_order'] = list(TASK_KINDS)
        return row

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
            rows = self.service.db.list(db, 'drama_job')
            # 重启后先核对 Tela 任务的产物与进程归属，再决定继续、补收或保留现场。
            self._recover_tela(db)
            rows = self.service.db.list(db, 'drama_job')
            kinds = {row.id: job_kind(row.data) for row in rows}
            self.service.db.change(state, {
                **state.data,
                'type_order': type_order(state.data),
                'order': rebuild_order(state.data['order'], kinds, type_order(state.data)),
            })
            self.active_hint = bool(state.data['order'])
            self.active_job = None
            self.session_dirty = True
        self.switch_wait = None
        self.last_engine = None
        self.prefetched = {}
        self.tela_pid = None
        self.cache_dirty = True
        if background and (self.config['enabled'] or self.tela.config['enabled']):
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

    def dispatch_state(self, db):
        """供合并调度裁决：是否占用、能否派发及队首等待任务的提交时间。"""
        state = self.state(db)
        rows = self.service.db.list(db, 'drama_job')
        active = next((row for row in rows if row.status in ACTIVE and row.status != 'queued'), None)
        waiting = {row.id: row for row in rows if row.status == 'queued'}
        head = next((waiting[item] for item in state.data['order'] if item in waiting), None)
        mode = db.get(Entity, 'drama_mode')
        blocked = None
        if mode is not None and mode.status in ('LIVE', 'MAINTENANCE'):
            blocked = '运行模式为 %s，短剧队列暂不派发' % mode.status
        return {'name': self.name, 'executor': self.executor,
                'enabled': self.config['enabled'] or self.tela.config['enabled'],
                'paused': bool(state.data['paused']), 'blocked': blocked,
                'busy': active is not None,
                'head_id': head.id if head else None,
                'head_created': head.created if head else None}

    def dispatch_allowed(self, db):
        if self.arbiter is None:
            return True, ''
        return self.arbiter.decide(db, self.name)

    def wake_peers(self):
        if self.arbiter is not None:
            self.arbiter.wake_peers(self.name)

    def notify_image_result(self):
        for callback in tuple(self.image_result_hooks):
            callback()

    def notify_change(self):
        """控制服务状态变化：下一轮完整刷新会话与队列，不依赖定时查库。"""
        self.session_dirty = True
        self.wake.set()

    def check_remote(self, job):
        """活动任务期间只核对引擎服务；状态不变时不读写数据库。"""
        if self.live or self.paused:
            return False
        try:
            if engine_of(job) == 'tela':
                return self.watch_tela(job)
            return self.watch(job)
        except (ComfyResponseError, httpx.HTTPError):
            self.health.update(connected=False, error='ComfyUI连接或响应异常，短剧任务保留')
            return False

    def _switch_ready(self):
        """跨引擎切换前核对外部资源；不满足时把具体等待原因写回队首任务。"""
        wait = self.switch_wait or {}
        target = wait.get('target_engine')
        try:
            ready, reason = (self._comfy_released() if target == 'tela'
                             else self._tela_released())
        except Exception as exc:
            ready, reason = False, '核对显卡资源失败：' + str(exc)[:120]
        if not ready and isinstance(self.switch_wait, dict):
            self.switch_wait['reason'] = reason or '等待显卡资源释放'
            self.cache_dirty = True
        return ready

    def _comfy_released(self):
        """ComfyUI → Tela：实例空闲、无外部任务，卸载模型并确认可用显存。"""
        try:
            queue = self.remote.queue()
        except (ComfyResponseError, httpx.HTTPError):
            return False, 'ComfyUI无法连接，暂不启动 Tela，先保留队首'
        busy = len(queue.get('queue_running') or []) + len(queue.get('queue_pending') or [])
        if busy:
            return False, 'ComfyUI仍有 %d 个外部任务，暂不切换到 Tela' % busy
        try:
            self.remote.request('POST', '/free',
                                json={'unload_models': True, 'free_memory': True})
        except (ComfyResponseError, httpx.HTTPError):
            return False, 'ComfyUI未接受卸载模型与释放缓存请求，暂不切换到 Tela'
        memory = self.tela.gpu_memory()
        if not memory:
            return False, '无法读取显卡可用显存，暂不切换到 Tela'
        need = int(self.tela.config['min_free_mb'])
        if int(memory['free_mb']) < need:
            return False, '显卡可用显存 %d MB，低于 Tela 启动所需 %d MB' % (
                int(memory['free_mb']), need)
        return True, ''

    def _tela_released(self):
        """Tela → ComfyUI：本次渲染进程及子进程已退出，显存可用后再启动 ComfyUI。"""
        if self.tela_pid and self.tela.alive(self.tela_pid):
            return False, 'Tela 渲染进程仍在运行，等待本次进程及子进程退出'
        self.tela_pid = None
        memory = self.tela.gpu_memory()
        if not memory:
            return False, '无法读取显卡可用显存，等待核实后再启动 ComfyUI'
        need = int(self.tela.config['comfy_min_free_mb'])
        if int(memory['free_mb']) < need:
            return False, '显卡可用显存 %d MB，低于 ComfyUI 启动所需 %d MB' % (
                int(memory['free_mb']), need)
        return True, ''

    def loop(self):
        while not self.stop.is_set():
            self.wake.clear()
            if self.switch_wait and not self.session_dirty:
                # 跨引擎切换只核对显卡与进程等外部资源；满足后回到完整调度，
                # 队列有变化（暂停、取消、入队）则放弃本次等待重新裁决。不查数据库。
                if self._switch_ready():
                    self.last_engine = self.switch_wait['target_engine']
                    self.switch_wait = None
                    self.cache_dirty = True
                    continue
                self.wake.wait(self.config['poll_seconds'])
                if self.wake.is_set():
                    self.switch_wait = None
                    self.cache_dirty = True
                continue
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
        self.wake_peers()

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
                    # 先清标记再重建：重建期间若有入队等变化重新置位，下一次快照仍会刷新，
                    # 避免“变化刚好发生在重建窗口内”导致快照长期显示旧等待列表。
                    self.cache_dirty = False
                    try:
                        self.cache = self._build_snapshot()
                    except Exception:
                        self.cache_dirty = True
                        raise
        return {**copy.deepcopy(self.cache), 'health': copy.deepcopy(self.health)}

    def detail(self, job_id):
        """按编号读取单个生成任务，包含已离开最近历史窗口的旧任务。"""
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, job_id)
            if row is None or row.kind != 'drama_job':
                raise DramaError('NOT_FOUND', '生成任务不存在', 404)
            return {**_public(row), 'context_snapshot': row.data.get('context_snapshot')}

    def engine_options(self):
        """视频确认弹窗可选的引擎；每次打开默认选中 Tela，切换只对当前批次生效。"""
        return [{'value': 'tela', 'label': ENGINE_LABELS['tela'],
                 'default_selected': True, 'available': bool(self.tela.available())},
                {'value': 'comfyui', 'label': ENGINE_LABELS['comfyui'],
                 'default_selected': False, 'available': bool(self.config['enabled'])}]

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
            order_types = type_order(state.data)
            queued_rows = [queued[item] for item in state.data['order'] if item in queued]
            groups = []
            for kind in order_types:
                rows = [row for row in queued_rows if job_kind(row.data) == kind]
                groups.append({'kind': kind, 'label': TASK_KIND_LABELS.get(kind, kind),
                               'job_ids': [row.id for row in rows],
                               'count': len(rows)})
            # 等待原因：跨引擎切换时队首任务等待显卡释放，页面据此显示具体资源。
            waiting = self.switch_wait or {}
            waiting_id = waiting.get('job_id') if isinstance(waiting, dict) else None
            queued_values = []
            for row in queued_rows:
                value = _public(row)
                if waiting_id and row.id == waiting_id:
                    value['waiting_reason'] = waiting.get('reason') or value['waiting_reason']
                queued_values.append(value)
            terminal = [row for row in jobs if row.status in TERMINAL]
            terminal.sort(key=lambda row: row.data.get('finished_at')
                          or row.data.get('completed_at') or row.updated or 0, reverse=True)
            current = _public(active) if active else None
            if current is not None and waiting_id and active.id == waiting_id:
                current['waiting_reason'] = waiting.get('reason') or current['waiting_reason']
            return {
                'enabled': self.config['enabled'] or self.tela.config['enabled'],
                'paused': state.data['paused'],
                'pause_reason': state.data.get('blocked_reason') if state.data['paused'] else None,
                'version': state.version,
                'blocked_reason': state.data.get('blocked_reason'),
                'defer_reason': self.defer_reason,
                'mode': 'LIVE' if live else ('DRAMA' if busy else 'IDLE'),
                'run_mode': run_mode,
                'deferred_for_live': live or run_mode in ('LIVE', 'MAINTENANCE'),
                'arbiter_active': getattr(self.arbiter, 'active', None),
                'type_order': order_types,
                'groups': groups,
                'engines': self.engine_options(),
                'switch_wait': copy.deepcopy(self.switch_wait),
                'current': current,
                'queued': queued_values,
                'history': [_public(row) for row in terminal[:100]],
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
                job = self.enqueue(prompt.parent, {
                    'prompt_id': prompt.id, 'batch': True,
                    'engine': payload.get('engine'), 'source': payload.get('source'),
                    'engine_params': payload.get('engine_params')})
                submitted.append(job)
            except DramaError as exc:
                skipped.append({'prompt_id': prompt_id, 'pid': prompt.data.get('pid'),
                                'reason': exc.message})
        return {'episode_id': episode_id, 'submitted': submitted, 'skipped': skipped}

    def second_pass(self, episode_id, payload):
        # 二采只属于 ComfyUI：Tela 没有一采低分辨率 + latent 放大的链路。
        if (payload.get('engine') or 'comfyui') != 'comfyui':
            raise DramaError('INVALID_ARGUMENT',
                             '二采只支持 ComfyUI，Tela 一次出片没有二采', 409,
                             allowed_values=['comfyui'])
        segment_ids = payload.get('segment_ids')
        data = self.candidates(episode_id)
        targets = data['second_pass']
        if isinstance(segment_ids, list) and segment_ids:
            targets = [item for item in targets if item['segment_id'] in segment_ids]
        submitted, skipped = [], []
        for item in targets:
            try:
                job = self.enqueue(item['segment_id'], {'prompt_id': item['prompt_id'],
                                                       'stage': 'pass2',
                                                       'source': payload.get('source')})
                submitted.append(job)
            except DramaError as exc:
                skipped.append({**item, 'reason': exc.message})
        return {'episode_id': episode_id, 'submitted': submitted, 'skipped': skipped}

    def _normalize_engine(self, payload):
        """校验提交引擎；不传时默认 ComfyUI，保持旧调用与旧任务口径。"""
        engine = payload.get('engine') or 'comfyui'
        if engine not in ENGINES:
            raise DramaError('INVALID_ARGUMENT', '视频引擎只能是 ComfyUI 或 Tela',
                             field='engine', allowed_values=list(ENGINES))
        return engine

    @staticmethod
    def _normalize_source(payload):
        source = payload.get('source') or DEFAULT_SUBMIT_SOURCE
        if source not in SUBMIT_SOURCES:
            raise DramaError('INVALID_ARGUMENT', '提交来源不合法', field='source',
                             allowed_values=list(SUBMIT_SOURCES))
        return source

    def _tela_params(self, seconds, overrides=None, default_seed=0):
        """生成并核对 Tela 冻结参数；请求只允许覆盖随机种子。

        页面回传整份参数时，冻结字段必须与本版本配方一致，帧数必须等于按
        17k+5 对齐后的计划值，防止“看着是已验证配方、实际跑了另一套参数”。
        """
        overrides = dict(overrides or {})
        formula = tela_engine.workflow_params(seconds)
        readonly = set(tela_engine.FROZEN_FIELDS) | {
            'frames', 'seconds', 'duration', 'shift_video', 'shift_audio', 'cli_version'}
        unknown = sorted(set(overrides) - readonly - {'seed'})
        if unknown:
            raise DramaError('INVALID_ARGUMENT',
                             'Tela 参数只允许覆盖随机种子，不能修改：' + '、'.join(unknown),
                             field='engine_params', allowed_values=['seed'])
        for key in readonly:
            if key in overrides and overrides[key] != formula[key]:
                raise DramaError('INVALID_ARGUMENT',
                                 'Tela 参数只允许覆盖随机种子，不能修改：' + key,
                                 field='engine_params', allowed_values=['seed'])
        seed = overrides.get('seed')
        if seed is not None:
            if type(seed) not in (int, str) or (isinstance(seed, str) and not seed.isdigit()):
                raise DramaError('INVALID_ARGUMENT', '随机种子必须是整数',
                                 field='engine_params')
            seed = int(seed)
            if seed < 0:
                raise DramaError('INVALID_ARGUMENT', '随机种子不能为负数', field='engine_params')
        else:
            seed = int(default_seed or 0)
        return tela_engine.merge_params(seconds, {'seed': seed})

    def _tela_ref_order(self, db, segment, prompt, frame_images):
        """按提示词引用顺序整理 Tela 参考图；段首关键帧排第一。

        参考图顺序即提示词里的 Picture 1、2、3，入队时冻结，运行与校验都
        使用这份顺序，不在准备阶段重新排列。
        """
        keyframes = segment.data.get('keyframes') or []
        ordered = []
        first = next((frame for frame in keyframes if frame.get('current')), None)
        if first is None:
            raise DramaError('SEGMENT_KEYFRAME_MISSING',
                             '提交 Tela 前必须确认该段段首关键帧', 409)
        image = first['image']
        if (first.get('status') or '') in FRAME_REWORK_STATES:
            raise DramaError('SEGMENT_KEYFRAME_NOT_CONFIRMED',
                             '段首关键帧已被用户打回，请先完成返修再提交视频', 409)
        if not (image.get('media_key') or (frame_images.get(image.get('asset_id')) or {}).get('media_key')):
            raise DramaError('SEGMENT_KEYFRAME_MISSING', '段首关键帧没有可读取的图片文件', 409)
        ordered.append({'asset_id': image.get('asset_id'),
                        'media_key': (frame_images.get(image.get('asset_id')) or {}).get('media_key')
                        or image.get('media_key'),
                        'input_name': image.get('input_name') or '',
                        'purpose': '段首关键帧', 'slot': ''})
        for slot, asset_id in (prompt.data.get('slots') or {}).items():
            if not (slot.startswith('ref_image_') or slot.startswith('ref_audio_')):
                continue
            frame = frame_images.get(asset_id) or {}
            media_key = frame.get('media_key')
            input_name = frame.get('input_name') or ''
            if not media_key:
                asset = db.get(Entity, asset_id)
                if asset is not None and asset.kind == 'drama_asset':
                    media_key = asset.data.get('media_key') or ''
                    input_name = asset.data.get('input_name') or ''
            if not media_key:
                raise DramaError('IMAGE_REFERENCE_MISSING',
                                 '视频引用的参考素材没有可读取文件：' + slot, 409)
            ordered.append({'asset_id': asset_id, 'media_key': media_key,
                            'input_name': input_name, 'purpose': slot, 'slot': slot})
        deduped, seen = [], set()
        for item in ordered:
            key = (item['asset_id'], item['media_key'])
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)
        return deduped

    def enqueue(self, segment_id, payload):
        payload = dict(payload or {})
        engine = self._normalize_engine(payload)
        source = self._normalize_source(payload)
        if not (self.config['enabled'] or self.tela.config['enabled']):
            raise DramaError('COMFY_DISABLED', '视频生成尚未启用，请先完成配置', 409)
        if engine == 'comfyui' and not self.config['enabled']:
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
            # Tela 是单次出片，没有一采低分辨率加 latent 放大的链路，因此不接二采。
            if stage == 'pass2' and engine != 'comfyui':
                raise DramaError('INVALID_ARGUMENT',
                                 '二采只支持 ComfyUI，Tela 一次出片没有二采', 400,
                                 field='stage', allowed_values=['pass1', 'full'])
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
            drama = DramaService(self.service)
            if segment.data.get('shot_coverage'):
                drama.validate_shot_sequence([item.data for item in drama.segment_rows(db, segment.parent)],
                                             complete=True)
            segment_max = drama.segment_max_seconds(db, segment.data.get('workflow_profile_id'))
            if not 1 <= segment.data['duration'] <= segment_max:
                raise DramaError('INVALID_ARGUMENT', '生成段时长超出当前工作流上限', field='duration')
            slot_ids = set((prompt.data.get('slots') or {}).values())
            frame_images = {}
            for frame in segment.data.get('keyframes') or []:
                image = frame['image']
                if image['asset_id'] not in slot_ids:
                    continue
                if frame_usable(frame):
                    frame_images[image['asset_id']] = {**image, 'grid': frame.get('grid')}
                else:
                    frame_images.setdefault(image['asset_id'], None)
            if any(image is None for image in frame_images.values()):
                raise DramaError('KEYFRAME_NOT_CONFIRMED',
                                 '视频引用了已被用户打回待返修或没有有效图片的关键帧', 409)
            for slot, asset_id in (prompt.data.get('slots') or {}).items():
                if slot.startswith('ref_image_') and asset_id not in frame_images:
                    asset = db.get(Entity, asset_id)
                    if asset and asset.kind == 'drama_asset' and asset.data.get('media_key'):
                        frame_images[asset_id] = {'asset_id': asset_id, 'media_key': asset.data['media_key']}
            # 提交时冻结引擎、工作流版本、参数、参考图顺序与计划时长；
            # 之后改配置只影响新任务，已排队的旧任务按提交时快照执行。
            if engine == 'tela':
                seconds = float(segment.data.get('duration') or 0)
                engine_params = self._tela_params(
                    seconds, payload.get('engine_params'),
                    default_seed=_tela_seed(segment.id, prompt.id))
                ref_order = self._tela_ref_order(db, segment, prompt, frame_images)
                planned_seconds = seconds
                planned_frames = int(engine_params['frames'])
                workflow_version = engine_params['version']
                params = {}
            else:
                engine_params, ref_order = {}, []
                planned_seconds = planned_frames = None
                workflow_version = None
                params = _first_pass_params(payload.get('megapixels'))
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
                'kind': 'pass2' if stage == 'pass2' else 'pass1',
                'batch': bool(payload.get('batch')),
                'duration': segment.data.get('duration'),
                'prompt_text': prompt.data.get('prompt', ''),
                'keyframe_images': frame_images,
                'reference_slots': dict(prompt.data.get('slots') or {}),
                'segment_max_seconds': segment_max,
                'context_snapshot': _context_snapshot(self.service, db, project, episode),
                'attempt': 0, 'oom': [], 'results': [], 'error': None,
                'remote_prompt_id': None, 'template': None,
                'engine': engine, 'source': source,
                'video_uses_workflow_defaults': engine == 'comfyui',
                'workflow_version': workflow_version,
                'engine_params': engine_params, 'ref_order': ref_order,
                'planned_seconds': planned_seconds, 'planned_frames': planned_frames,
                'queued_at': time.time(), 'waiting_reason': '',
                'progress': None, 'late': False,
                'params': params,
            }, 'queued', parent=segment.id)
            state = self.state(db)
            kinds = {row.id: job_kind(row.data) for row in jobs}
            kinds[job.id] = job.data.get('kind') or 'pass1'
            self.service.db.change(state, {
                **state.data,
                'type_order': type_order(state.data),
                'order': rebuild_order([*state.data['order'], job.id], kinds,
                                       type_order(state.data)),
            })
            self.service.db.event(db, 'drama.generation.queued',
                                  {'job_id': job.id, 'segment_id': segment.id,
                                   'prompt_id': prompt.id}, task_id=job.id)
            self.active_hint = True
            self.wake.set()
            self.wake_peers()
            return _public(job)

    # ---------------------------------------------------------------- 生图任务
    def image_workflow_row(self, db, gen_mode, workflow_id=None, *, for_enqueue=False):
        records = self.service.db.list(db, 'drama_image_workflow')
        if for_enqueue or workflow_id:
            records = [*standard_image_workflow_rows(), *records]
        rows = [row for row in records
                if row.status != 'deleted'
                and (row.data.get('gen_mode') or '') == gen_mode
                and (not workflow_id or row.id == workflow_id)]
        label = GEN_MODE_LABELS.get(gen_mode, gen_mode)
        if for_enqueue:
            rows = [row for row in rows if row.status == 'active'
                    and not image_workflow_retired(row.data)]
            if workflow_id and not rows:
                raise WorkflowError(f'指定的生图工作流不可用或不匹配「{label}」，请核对需求的工作流编号')
            if len(rows) > 1:
                raise WorkflowError(f'「{label}」有多条可用生图工作流，请在需求中明确指定工作流编号')
        if not rows:
            raise WorkflowError('没有启用的生图工作流：' + label)
        return rows[0]

    def _image_candidate(self, db, request, image_no):
        project_id = request.data.get('project_id')
        pool = DramaService(self.service)._image_pool(db, project_id)
        seg_ids = set(request.data.get('segment_ids') or [])
        same_seg = [item for item in pool
                    if item.get('image_no') == image_no
                    and seg_ids & set(item.get('seg_ids') or [])]
        matches = same_seg or [item for item in pool if item.get('image_no') == image_no]
        if not matches:
            raise DramaError('DEPENDENCY_NOT_FOUND',
                             '图片编号"%s"在本项目内不存在' % image_no, 409)
        if len(matches) > 1:
            raise DramaError('AMBIGUOUS_IMAGE_NO',
                             '图片编号"%s"命中多条，无法确定参考图' % image_no, 409)
        candidate = matches[0]
        if candidate.get('is_sound'):
            raise DramaError('INVALID_ARGUMENT', '参考目标不能是声音素材',
                             allowed_values=[image_no])
        asset = db.get(Entity, candidate.get('asset_id')) if candidate.get('asset_id') else None
        if asset is None or not (asset.data.get('media_key') or asset.data.get('media_id')):
            raise DramaError('IMAGE_REFERENCE_MISSING',
                             '主参考图"%s"还没有图片文件，请先生成或上传' % image_no, 409)
        return asset

    def _image_request_values(self, db, request):
        data = request.data
        if data.get('type') == '声音':
            raise DramaError('INVALID_ARGUMENT', '声音素材不能提交生图')
        gen_mode = (data.get('gen_mode') or '').strip()
        if gen_mode not in ('text_to_image', 'image_to_image', 'reference_to_image'):
            raise DramaError('GEN_MODE_REQUIRED',
                             '请先补齐生图形式（文生图、图生图或参考生图）',
                             field='gen_mode', allowed_values=[
                                 'text_to_image', 'image_to_image', 'reference_to_image'])
        prompt = str(data.get('gen_prompt') or '').strip()
        if not prompt:
            raise DramaError('INVALID_ARGUMENT', '生成提示词为空', field='gen_prompt')
        main_image = str(data.get('main_image') or '').strip()
        reference = None
        if gen_mode == 'text_to_image' and main_image:
            raise DramaError('INVALID_ARGUMENT',
                             '文生图不使用主参考图；请改为图生图或参考生图',
                             field='main_image')
        if gen_mode in ('image_to_image', 'reference_to_image') and not data.get('references'):
            if not main_image:
                raise DramaError('IMAGE_REFERENCE_REQUIRED',
                                 '图生图和参考生图必须填写主参考图',
                                 field='main_image')
            reference = self._image_candidate(db, request, main_image)
        for dep in data.get('depends_on') or []:
            no = (dep or {}).get('image_no') or ''
            if no:
                self._image_candidate(db, request, no)
        # 三种生图形式都使用素材需求里填写的负面提示；画布内对应的负面节点会被写入。
        negative = str(data.get('negative_prompt') or '').strip()
        return gen_mode, prompt, negative, reference

    def _ordered_image_inputs(self, db, request, workflow, legacy):
        project_id = request.data.get('project_id')
        declared = request.data.get('references') or []
        if not declared:
            return ([{'asset_id': legacy.id, 'media_key': legacy.data.get('media_key'),
                      'input_name': legacy.data.get('input_name'),
                      'purpose': '主参考'}] if legacy else [])
        nodes = (workflow.data.get('workflow') or {}).get('reference_node_ids')
        if (workflow.data.get('workflow') or {}).get('format') in ('h3_api', 'qwen_api'):
            nodes = [None] * len(declared)
        elif (not isinstance(nodes, list) or len(nodes) != len(declared)
                or len(set(map(str, nodes))) != len(declared)):
            raise DramaError('IMAGE_REFERENCE_CAPACITY',
                             '所选工作流未配置与本次参考图数量一致的输入位置', 409)
        result = []
        for node, item in zip(nodes, declared):
            asset_id = item.get('asset_id')
            if item.get('request_id'):
                dependency = db.get(Entity, item['request_id'])
                if (dependency is None or dependency.kind != 'drama_asset_request'
                        or dependency.status in ('deleted', 'ignored')
                        or dependency.data.get('project_id') != project_id):
                    raise DramaError('DEPENDENCY_NOT_FOUND', '本项目中找不到提供参考图的需求', 409)
                asset_id = dependency.data.get('resolved_asset_id') or dependency.data.get('asset_id')
            asset = db.get(Entity, asset_id) if asset_id else None
            if (asset is None or asset.kind != 'drama_asset' or asset.parent != project_id
                    or asset.status != 'active' or not asset.data.get('media_key')
                    or not (asset.data.get('mime') or '').startswith('image/')):
                if item.get('request_id'):
                    self._check_image_reference_cycle(db, request, dependency)
                raise DramaError('IMAGE_REFERENCE_MISSING', f'缺少可用参考图：{item["purpose"]}', 409)
            result.append({'asset_id': asset.id, 'media_key': asset.data['media_key'],
                           'mime': asset.data.get('mime'),
                           'input_name': asset.data.get('input_name'), 'node_id': str(node) if node is not None else '',
                           'purpose': item['purpose'],
                           'white_model_capture_id': item.get('white_model_capture_id') or '',
                           **({'repaint_base': item['repaint_base']} if 'repaint_base' in item else {})})
        return result

    @staticmethod
    def _check_image_reference_cycle(db, request, dependency):
        project_id = request.data['project_id']
        stack = [(dependency, (request.id,))]
        seen = set()
        while stack:
            row, path = stack.pop()
            if row.id in path:
                cycle = [*path[path.index(row.id):], row.id]
                raise DramaError('IMAGE_REFERENCE_CYCLE', '生图需求互相等待参考图：' + ' → '.join(cycle),
                                 409, extra={'request_ids': cycle})
            if row.id in seen:
                continue
            seen.add(row.id)
            for ref in row.data.get('references') or []:
                target = db.get(Entity, ref['request_id']) if ref.get('request_id') else None
                if (target and target.kind == 'drama_asset_request'
                        and target.data.get('project_id') == project_id
                        and target.status not in ('deleted', 'ignored')):
                    asset_id = target.data.get('resolved_asset_id') or target.data.get('asset_id')
                    asset = db.get(Entity, asset_id) if asset_id else None
                    if not asset or asset.status != 'active' or not asset.data.get('media_key'):
                        stack.append((target, (*path, row.id)))

    @staticmethod
    def _image_seed(request, segment):
        scene_id = request.data.get('scene_id') or (segment.data.get('scene_id') if segment else None)
        # 稳定编号在重启和重跑后不变；旧需求没有场次时只在同一需求内复用。
        key = f'scene:{scene_id}' if scene_id else f'request:{request.id}'
        return int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], 'big') >> 11

    def enqueue_image(self, request_id, payload=None):
        """把一条素材需求提交为生图任务；校验不过直接拒绝。"""
        payload = payload or {}
        if not self.config['enabled']:
            raise DramaError('COMFY_DISABLED', 'ComfyUI生成尚未启用，请先完成配置', 409)
        with self.service.lock, self.service.db.transaction() as db:
            if self.service.active(db):
                raise DramaError('LIVE_ACTIVE', '直播运行中，不能派发短剧生成任务', 409)
            request = db.get(Entity, request_id)
            if request is None or request.kind != 'drama_asset_request' or request.status == 'deleted':
                raise DramaError('NOT_FOUND', '素材需求不存在', 404)
            if request.status in ('applied', 'resolved', 'merged', 'ignored'):
                raise DramaError('REQUEST_STATE_INVALID', '素材需求已经响应完成', 409)
            rerun = bool(payload.get('rerun'))
            if request.status == 'uploaded' and not rerun:
                raise DramaError('ALREADY_GENERATED', '该需求已有候选图片；需要重跑请传 rerun', 409)
            gen_mode, prompt, negative, reference = self._image_request_values(db, request)
            try:
                image_workflow = self.image_workflow_row(
                    db, gen_mode, request.data.get('image_workflow_id'), for_enqueue=True)
            except WorkflowError as exc:
                raise DramaError('IMAGE_WORKFLOW_MISSING', str(exc), 409) from None
            delivery = request.data.get('pipeline_preflight') or request.data.get('image_delivery') or {}
            if not delivery:
                DramaService.check_unreviewed_image_references(request.data)
            route = delivery.get('路线记录') or {}
            if not workflow_accepts_route(image_workflow.data, route.get('category'), request.data.get('cat1')):
                raise DramaError('IMAGE_WORKFLOW_INVALID', '所选生图工作流与该图片需求的路线不符', 409,
                                 field='image_workflow_id')
            references = self._ordered_image_inputs(db, request, image_workflow, reference)
            try:
                check_image_reference_count(image_workflow.data, len(references))
            except ImageWorkflowError as exc:
                raise DramaError('IMAGE_REFERENCE_CAPACITY', str(exc), 409) from None
            preflight = enforce_image_preflight(db, request.data, references)
            segment_ids = request.data.get('segment_ids') or []
            segment = db.get(Entity, segment_ids[0]) if segment_ids else None
            drama = DramaService(self.service)
            drama.asset_state_destination(db, request.data['project_id'], request.data)
            source_references = image_source_inputs(db, references, request.data['project_id'])
            adopted, white_model = drama.check_image_handoff(db, request.data, segment, references, source_references)
            if preflight and sorted({item['id'] for item in white_model}) != preflight['white_model_captures']:
                raise DramaError('CONFLICT', '实际接入的白模截图与审核放行的版本不一致', 409)
            storyboard = db.get(Entity, adopted) if adopted else None
            workflow_meta = image_workflow.data.get('workflow') or {}
            try:
                width, height = image_output_size(workflow_meta, request.data.get('image_width'),
                                                 request.data.get('image_height'))
                repaint_base_slot = image_repaint_base_slot(workflow_meta, references)
            except ImageWorkflowError as exc:
                raise DramaError('INVALID_ARGUMENT', str(exc), 409) from None
            jobs = self.service.db.list(db, 'drama_job')
            if any(row.data.get('request_id') == request.id and row.status in ACTIVE
                   for row in jobs):
                raise DramaError('DUPLICATE_JOB', '该素材需求已经在生成队列中', 409)
            if len([row for row in jobs if row.status in ACTIVE]) >= 100:
                raise DramaError('QUEUE_FULL', '短剧生成队列已满', 409)
            job = self.service.db.add(db, 'drama_job', {
                'project_id': request.data.get('project_id') or '',
                'episode_id': request.data.get('episode_id') or '',
                'segment_id': segment.id if segment else '',
                'segment_no': segment.data.get('no') if segment else 0,
                'request_id': request.id,
                'image_no': request.data.get('image_no') or '',
                'pid': request.data.get('image_no') or '',
                'kind': 'image',
                'gen_mode': gen_mode,
                'prompt_text': prompt,
                'negative_prompt': negative,
                'source_prompt': request.data.get('source_prompt') or '',
                'main_image': request.data.get('main_image') or '',
                'reference_asset_id': reference.id if reference else '',
                'references': references,
                'source_references': source_references,
                'asset_destination': {key: request.data.get(key)
                                      for key in ('project_id', 'profile_id', 'state_id', 'asset_purpose')},
                'storyboard_id': adopted or '',
                'storyboard_revision': (storyboard.data.get('revision') or 1) if storyboard is not None else None,
                'white_model': white_model,
                'image_workflow_id': image_workflow.id,
                'image_workflow_version': image_workflow.version,
                'image_api_format': workflow_meta.get('format'),
                'repaint_base_slot': repaint_base_slot,
                'duration': 0,
                'batch': bool(payload.get('batch')),
                'attempt': 0, 'oom': [], 'results': [], 'error': None,
                'remote_prompt_id': None, 'template': None, 'graph': None,
                'output_node': None,
                'params': {'megapixels': IMAGE_MEGAPIXELS, 'aspect': IMAGE_ASPECT,
                           'seed': self._image_seed(request, segment), 'width': width, 'height': height},
            }, 'queued', parent=request.data.get('project_id') or '')
            self.service.db.change(request, {
                **request.data, 'generation_status': 'queued',
                'generation_job_id': job.id, 'generation_error': '',
            })
            state = self.state(db)
            kinds = {row.id: job_kind(row.data) for row in jobs}
            kinds[job.id] = 'image'
            self.service.db.change(state, {
                **state.data,
                'type_order': type_order(state.data),
                'order': rebuild_order([*state.data['order'], job.id], kinds,
                                       type_order(state.data)),
            })
            self.service.db.event(db, 'drama.image.queued',
                                  {'job_id': job.id, 'request_id': request.id,
                                   'gen_mode': gen_mode}, task_id=job.id)
            if request.data.get('pipeline_image_plan_id'):
                update_image_plan(drama, db, request.data['pipeline_image_plan_id'], request_plan_fields(request), '生成中')
            self.active_hint = True
            self.wake.set()
            self.wake_peers()
            return _public(job)

    def submit_images(self, project_id=None, episode_id=None, request_ids=None,
                      rerun=False, limit=100):
        """批量提交生图；逐条校验，返回已提交和跳过。"""
        with self.service.lock, self.service.db.transaction() as db:
            rows = [row for row in self.service.db.list(db, 'drama_asset_request')
                    if row.status not in ('deleted', 'applied', 'resolved', 'merged', 'ignored')]
            if request_ids:
                wanted = {str(item) for item in request_ids}
                rows = [row for row in rows if row.id in wanted]
            elif episode_id:
                rows = [row for row in rows if row.data.get('episode_id') == episode_id]
            elif project_id:
                rows = [row for row in rows if row.data.get('project_id') == project_id]
            limit = max(1, min(int(limit or 100), 100))
        submitted, skipped, deferred = [], [], []
        for index, row in enumerate(rows):
            if len(submitted) >= limit:
                deferred = [item.id for item in rows[index:]]
                break
            try:
                submitted.append(self.enqueue_image(row.id, {'batch': True, 'rerun': rerun}))
            except DramaError as exc:
                skipped.append({'request_id': row.id,
                                'image_no': row.data.get('image_no') or '',
                                'reason': exc.message, 'code': exc.code,
                                **exc.extra})
            except WorkflowError as exc:
                skipped.append({'request_id': row.id,
                                'image_no': row.data.get('image_no') or '',
                                'reason': str(exc)})
        return {'submitted': submitted, 'skipped': skipped, 'deferred': deferred,
                'total': len(rows), 'accepted': len(submitted)}

    # ---------------------------------------------------------------- 声音任务
    def _audio_workflow_row(self, db):
        rows = [row for row in self.service.db.list(db, 'drama_audio_workflow')
                if row.status != 'deleted']
        if not rows:
            raise DramaError('AUDIO_WORKFLOW_MISSING',
                             '没有启用的音频工作流，请先在资源生成类型里登记纯音乐工作流', 409)
        return rows[0]

    def _sound_plan_row(self, db, episode_id):
        row = db.get(Entity, sound_plan_id(episode_id))
        if row is None or row.kind != SOUND_PLAN_KIND or row.status == 'deleted':
            raise DramaError('NOT_FOUND', '声音方案不存在', 404)
        return row

    def _sound_clip_update(self, db, job, fields, reset_status=False):
        """在已开启的事务里更新声音片段；方案或片段已删除时静默跳过。"""
        plan_row = db.get(Entity, sound_plan_id(job.get('episode_id') or ''))
        if plan_row is None or plan_row.kind != SOUND_PLAN_KIND or plan_row.status == 'deleted':
            return None
        data = copy.deepcopy(plan_row.data)
        clip = next((item for item in data.get('clips') or []
                     if item.get('id') == job.get('clip_id')), None)
        if clip is None:
            return None
        clip.update(fields)
        if reset_status and clip.get('status') != 'adopted':
            clip['status'] = 'generated' if clip.get('candidate_media_key') else 'planned'
        self.sound_plan._persist(db, job.get('episode_id'), data, plan_row)
        return clip

    def enqueue_sound(self, episode_id, clip_id, payload=None):
        """把一条声音片段提交为音频生成任务；提示词缺失时在准备阶段生成。"""
        payload = payload or {}
        if not self.config['enabled']:
            raise DramaError('COMFY_DISABLED', 'ComfyUI生成尚未启用，请先完成配置', 409)
        with self.service.lock, self.service.db.transaction() as db:
            if self.service.active(db):
                raise DramaError('LIVE_ACTIVE', '直播运行中，不能派发短剧生成任务', 409)
            plan_row = self._sound_plan_row(db, episode_id)
            data = copy.deepcopy(plan_row.data)
            clip = next((item for item in data.get('clips') or []
                         if item.get('id') == clip_id), None)
            if clip is None:
                raise DramaError('NOT_FOUND', '声音片段不存在', 404)
            category = clip.get('category') or ''
            if category not in SOUND_GENERATABLE:
                raise DramaError('SOUND_CATEGORY_UNSUPPORTED',
                                 '该声音类别不走音频工作流；后配对白、旁白请用独立配音流程',
                                 field='category', allowed_values=list(SOUND_GENERATABLE))
            if clip.get('status') == 'needs_check':
                raise DramaError('SOUND_TIMING_UNSTABLE',
                                 '该片段的时间待核对，请先完成剪辑后校时', 409)
            rerun = bool(payload.get('rerun'))
            if clip.get('status') == 'adopted' and not rerun:
                raise DramaError('ALREADY_GENERATED',
                                 '该片段已采用音频；需要重跑请传 rerun', 409)
            target_ms = int(clip.get('target_duration_ms')
                            or (int(clip.get('end_ms') or 0) - int(clip.get('start_ms') or 0))
                            or 0)
            if target_ms <= 0:
                raise DramaError('SOUND_DURATION_INVALID', '目标时长必须大于 0',
                                 field='target_duration_ms')
            if target_ms > SOUND_MAX_SECONDS * 1000:
                raise DramaError('SOUND_TOO_LONG',
                                 '目标时长超过 %d 秒上限' % int(SOUND_MAX_SECONDS),
                                 field='target_duration_ms',
                                 extra={'max_seconds': SOUND_MAX_SECONDS})
            self._audio_workflow_row(db)
            jobs = self.service.db.list(db, 'drama_job')
            if any(job_kind(row.data) == 'sound' and row.data.get('clip_id') == clip_id
                   and row.status in ACTIVE for row in jobs):
                raise DramaError('DUPLICATE_JOB', '该声音片段已经在生成队列中', 409)
            if len([row for row in jobs if row.status in ACTIVE]) >= 100:
                raise DramaError('QUEUE_FULL', '短剧生成队列已满', 409)
            episode = db.get(Entity, episode_id)
            project = db.get(Entity, plan_row.data.get('project_id')) \
                if plan_row.data.get('project_id') else None
            seconds = round(target_ms / 1000, 3)
            job = self.service.db.add(db, 'drama_job', {
                'project_id': project.id if project else '',
                'episode_id': episode_id,
                'episode_no': episode.data.get('no') if episode else 0,
                'clip_id': clip_id,
                'clip_name': clip.get('name') or '',
                'category': category,
                'kind': 'sound',
                'prompt_text': clip.get('prompt') or '',
                'audio_prompt': clip.get('audio_prompt') or '',
                'target_duration_ms': target_ms,
                'seconds': seconds,
                'duration': int(round(seconds)),
                'batch': bool(payload.get('batch')),
                'params': {'seconds': seconds, 'steps': SOUND_STEPS[0]},
                'attempt': 0, 'oom': [], 'results': [], 'error': None,
                'remote_prompt_id': None, 'graph': None, 'output_node': None,
            }, 'queued', parent=episode_id)
            if clip.get('status') != 'adopted':
                clip['status'] = 'pending_generation'
            clip['generation_status'] = 'queued'
            clip['generation_job_id'] = job.id
            clip['generation_error'] = ''
            self.sound_plan._persist(db, episode_id, data, plan_row)
            state = self.state(db)
            kinds = {row.id: job_kind(row.data) for row in jobs}
            kinds[job.id] = 'sound'
            self.service.db.change(state, {
                **state.data,
                'type_order': type_order(state.data),
                'order': rebuild_order([*state.data['order'], job.id], kinds,
                                       type_order(state.data)),
            })
            self.service.db.event(db, 'drama.sound.queued',
                                  {'job_id': job.id, 'clip_id': clip_id,
                                   'category': category}, task_id=job.id)
            self.active_hint = True
            self.wake.set()
            self.wake_peers()
            self.cache_dirty = True
            return _public(job)

    def submit_sound_generations(self, episode_id, clip_ids=None, rerun=False):
        """批量提交声音片段；逐条校验，返回已提交和跳过。"""
        plan_row = None
        with self.service.lock, self.service.db.transaction() as db:
            plan_row = self._sound_plan_row(db, episode_id)
            data = copy.deepcopy(plan_row.data)
        clips = data.get('clips') or []
        if clip_ids:
            wanted = {str(item) for item in clip_ids}
            selected = [clip for clip in clips if clip.get('id') in wanted]
        else:
            selected = [clip for clip in clips
                        if clip.get('category') in SOUND_GENERATABLE
                        and clip.get('status') not in ('adopted',)
                        and clip.get('generation_status') not in ('queued', 'generating')]
        submitted, skipped = [], []
        for clip in selected:
            try:
                submitted.append(self.enqueue_sound(episode_id, clip['id'],
                                                    {'batch': True, 'rerun': rerun}))
            except DramaError as exc:
                skipped.append({'clip_id': clip.get('id'), 'name': clip.get('name'),
                                'category': clip.get('category'), 'reason': exc.message})
        return {'episode_id': episode_id, 'submitted': submitted, 'skipped': skipped,
                'total': len(selected), 'accepted': len(submitted)}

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
            is_image = job_kind(job.data) == 'image' and job.data.get('request_id')
            if is_image:
                request = db.get(Entity, job.data['request_id'])
                if request is not None:
                    self.service.db.change(request, {
                        **request.data, 'generation_status': 'cancelled',
                        'generation_error': '用户取消'})
            if job_kind(job.data) == 'sound' and job.data.get('clip_id'):
                self._sound_clip_update(db, job.data, {
                    'generation_status': 'cancelled', 'generation_error': '用户取消'},
                    reset_status=True)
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
        self.wake_peers()
        if is_image:
            self.notify_image_result()
        if remote_id:
            try:
                self.remote.cancel(remote_id)
            except Exception:
                pass
        if engine_of(job.data) == 'tela':
            # Tela 是操作系统进程，取消时要连同子进程一起终止；产物与日志保留现场。
            self.tela.cancel(job.data.get('tela_pid') or self.tela_pid)
            self.tela_pid = None
            self.tela_result = None
        return {'id': job_id, 'status': 'cancelled'}

    def retry(self, job_id):
        """把失败、显存不足、未知或已取消的任务按原冻结参数重新排队。

        重试是一次的重新尝试，不改变原任务编号；原引擎、工作流版本、参考图
        顺序和计划时长都沿用，只有失败重试时才按当前冻结配方补一次参数。
        """
        with self.service.lock, self.service.db.transaction() as db:
            job = db.get(Entity, job_id)
            if job is None or job.kind != 'drama_job':
                raise DramaError('NOT_FOUND', '生成任务不存在', 404)
            if job.status in ACTIVE:
                raise DramaError('CONFLICT', '任务正在排队或执行，不能重试', 409)
            if job.status not in ('failed', 'oom', 'cancelled', 'unknown', 'partial'):
                raise DramaError('CONFLICT', '只有失败、显存不足、未知或已取消的任务可以重试', 409)
            kind = job_kind(job.data)
            engine = engine_of(job.data)
            attempt = int(job.data.get('attempt') or 0) + 1
            fields = {'attempt': attempt, 'error': None, 'waiting_reason': '',
                      'finished_at': None, 'completed_at': None, 'late': False,
                      'results': [], 'started_at': None}
            if engine == 'tela':
                try:
                    params = tela_engine.validate_params(job.data.get('engine_params'))
                except ValueError:
                    old = job.data.get('engine_params') or {}
                    params = self._tela_params(
                        float(job.data.get('duration') or 0),
                        {'seed': old.get('seed')} if old.get('seed') is not None else None,
                        default_seed=_tela_seed(job.data.get('segment_id') or '',
                                                job.data.get('prompt_id') or ''))
                fields.update({'engine_params': params,
                               'planned_seconds': params['seconds'],
                               'planned_frames': params['frames'],
                               'workflow_version': params['version'],
                               'tela_pid': None, 'tela_workdir': None, 'tela_output': None,
                               'tela_prompt_file': None, 'tela_log': None,
                               'tela_started_at': None})
            else:
                fields.update({'remote_prompt_id': str(uuid.uuid4()), 'submitted_at': None,
                               'graph': None, 'output_node': None, 'template': None,
                               'output_history': None})
            state = self.state(db)
            jobs = self.service.db.list(db, 'drama_job')
            kinds = {item.id: job_kind(item.data) for item in jobs}
            order = [item for item in state.data['order'] if item != job.id]
            self.service.db.change(state, {
                **state.data,
                'order': rebuild_order([job.id, *order], kinds, type_order(state.data))})
            self.service.db.change(job, {**job.data, **fields}, 'queued')
            if kind == 'image' and job.data.get('request_id'):
                request = db.get(Entity, job.data['request_id'])
                if request is not None:
                    self.service.db.change(request, {**request.data,
                                                     'generation_status': 'queued',
                                                     'generation_error': ''})
            if kind == 'sound' and job.data.get('clip_id'):
                self._sound_clip_update(db, job.data, {
                    'generation_status': 'queued', 'generation_error': ''})
            value = _public(job)
        self.cache_dirty = True
        self.active_hint = True
        self.wake.set()
        self.wake_peers()
        return value

    def pause(self, paused, reason=None):
        with self.service.lock, self.service.db.transaction() as db:
            state = self.state(db)
            self.service.db.change(state, {**state.data, 'paused': bool(paused),
                                           'blocked_reason': None if not paused else (reason or '用户暂停')})
        self.cache_dirty = True
        self.paused = bool(paused)
        self.wake.set()
        self.wake_peers()
        self.notify_image_result()
        return self.snapshot()

    def reorder(self, job_ids=None, version=None, order_types=None):
        """重排等待任务：可只调整大组顺序，也可提交完整组内顺序。

        `order_types` 是三类任务的大组顺序；`job_ids` 是等待任务的完整新顺序。
        两者都可单独使用；同时传时先按 `job_ids` 取组内相对顺序，再按大组顺序重建。
        """
        with self.service.lock, self.service.db.transaction() as db:
            state = self.state(db)
            if version is not None and state.version != version:
                raise DramaError('CONFLICT', '队列已变化，请刷新后操作', 409)
            rows = {row.id: row for row in self.service.db.list(db, 'drama_job')}
            kinds = {item: job_kind(row.data) for item, row in rows.items()}
            old_order = list(state.data['order'])
            waiting = [item for item in old_order
                       if item in rows and rows[item].status == 'queued']
            current_types = type_order(state.data)
            if order_types is not None:
                if (not isinstance(order_types, list)
                        or len(order_types) != len(set(order_types))
                        or any(item not in TASK_KINDS for item in order_types)):
                    raise DramaError('INVALID_ARGUMENT',
                                     '大组顺序只能包含生图、一采、二采且不得重复',
                                     allowed_values=list(TASK_KINDS))
                current_types = [*order_types,
                                 *[item for item in TASK_KINDS if item not in order_types]]
            if job_ids is not None:
                if (not isinstance(job_ids, list) or len(job_ids) != len(set(job_ids))
                        or set(job_ids) != set(waiting)):
                    raise DramaError('INVALID_ARGUMENT',
                                     '排序须完整包含全部等待任务且不得重复')
                order = job_ids
            else:
                order = old_order
            self.service.db.change(state, {
                **state.data,
                'type_order': current_types,
                'order': rebuild_order(order, kinds, current_types),
            })
        self.cache_dirty = True
        self.wake.set()
        self.wake_peers()
        return self.snapshot()

    def tick(self):
        if self.stop.is_set() or not (self.config['enabled'] or self.tela.config['enabled']) \
                or not self.tick_lock.acquire(blocking=False):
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
                self.defer_reason = None
                return
            if state.data['paused'] or not state.data['order']:
                self.paused = bool(state.data['paused'])
                self.active_hint = False
                self.active_job = None
                self.defer_reason = None
                return
            self.paused = False
            self.active_hint = True
            waiting_id = state.data['order'][0]
            row = db.get(Entity, waiting_id)
            if row is None or row.status not in ('queued', 'preparing', 'unknown',
                                                'submitting', 'running', 'collecting'):
                self.active_job = None
                self.service.db.change(state, {**state.data, 'order': state.data['order'][1:]})
                return
            job = _job_data(row)
            # 与直播队列共用本地执行资源时，等待中的任务只有最早提交的一方才派发；
            # 已在远端的任务继续对账和回收，不参与让位。
            if job['status'] == 'queued':
                allowed, reason = self.dispatch_allowed(db)
                if not allowed:
                    self.defer_reason = reason
                    # 让位时不设定时兜底，等直播队列变化主动唤醒，避免空闲查库。
                    self.active_hint = False
                    self.active_job = None
                    return
            self.defer_reason = None
            # 跨引擎派发前先停在队首等待显卡切换：外部资源核对放到队列线程里做，
            # 不在这里的数据库事务内发 HTTP 或读显卡，避免长时间占锁。
            if job['status'] == 'queued':
                target = 'tela' if (job_kind(job) == 'pass1'
                                    and engine_of(job) == 'tela') else 'comfyui'
                if self.last_engine is not None and self.last_engine != target:
                    self.switch_wait = {
                        'job_id': job['id'], 'target_engine': target,
                        'reason': '等待显卡切换：%s → %s' % (
                            ENGINE_LABELS.get(self.last_engine, self.last_engine),
                            ENGINE_LABELS.get(target, target))}
                    self.active_job = None
                    self.active_hint = True
                    return
            # 排队任务还需要准备和提交；其余状态交给远端对账或回收。
            self.active_job = None if job['status'] == 'queued' else job
        kind = job_kind(job)
        tela_video = kind == 'pass1' and engine_of(job) == 'tela'
        if job['status'] == 'queued':
            if kind == 'image':
                self.prepare_image(job)
            elif kind == 'sound':
                self.prepare_sound(job)
            elif tela_video:
                self.prepare_tela(job)
            else:
                self.prepare(job)
        elif job['status'] == 'collecting':
            if kind == 'image':
                self.collect_image(job)
            elif kind == 'sound':
                self.collect_sound(job)
            elif tela_video:
                self.collect_tela(job)
            else:
                self.collect(job)
        elif tela_video:
            self.watch_tela(job)
        else:
            self.watch(job)

    def _check_queued_image(self, db, request, job, workflow=None):
        if request is None or request.status == 'deleted':
            raise WorkflowError('素材需求已不存在')
        references = job.get('references') or []
        if 'repaint_base_slot' in job:
            if not (request.data.get('pipeline_preflight') or request.data.get('image_delivery')):
                DramaService.check_unreviewed_image_references(request.data)
            _, prompt, negative, legacy = self._image_request_values(db, request)
            if (prompt != job.get('prompt_text') or negative != job.get('negative_prompt')
                    or request.data.get('gen_mode') != job.get('gen_mode')
                    or self._ordered_image_inputs(db, request, workflow, legacy) != references):
                raise WorkflowError('生成提示词或实际参考图在入队后已变化，请重新提交')
        preflight = enforce_image_preflight(db, request.data, references)
        if not preflight:
            return
        if job.get('prompt_text') != request.data.get('gen_prompt'):
            raise WorkflowError('已审核的生成提示词与队列记录不一致，请重新提交')
        segment = db.get(Entity, job['segment_id']) if job.get('segment_id') else None
        _, captures = DramaService(self.service).check_image_handoff(
            db, request.data, segment, references, job.get('source_references') or [])
        if sorted({item['id'] for item in captures}) != preflight['white_model_captures']:
            raise WorkflowError('入队后采用的白模截图已变化，请重新提交')

    def prepare_image(self, job):
        """准备生图画布：注入提示词/参考图，编译成 API 图并提交。"""
        if self.live_active():
            return
        self.last_engine = 'comfyui'
        try:
            with self.service.lock, self.service.db.transaction() as db:
                request = db.get(Entity, job.get('request_id'))
                project = db.get(Entity, job.get('project_id')) if job.get('project_id') else None
                if 'repaint_base_slot' not in job:
                    self._check_queued_image(db, request, job)
                workflow_row = self.image_workflow_row(
                    db, job.get('gen_mode') or '', job.get('image_workflow_id'))
                if (job.get('image_workflow_version') is not None
                        and workflow_row.version != job['image_workflow_version']):
                    raise WorkflowError('生图工作流在入队后已更新，请按新版本重新提交')
                if 'repaint_base_slot' in job:
                    self._check_queued_image(db, request, job, workflow_row)
                meta = workflow_row.data.get('workflow') or {}
                source_root = ((project.data.get('settings') or {}).get('import_source', '')
                               if project else '')
                workflow, digest = load_image_file(meta, self.service.store, source_root)
                overrides = dict(workflow_row.data.get('model_overrides') or {})
                params = dict(job.get('params') or {})
                if params.get('seed') is None:
                    segment_id = job.get('segment_id')
                    segment = db.get(Entity, segment_id) if segment_id else None
                    params['seed'] = self._image_seed(request, segment)
                megapixels = float(params.get('megapixels') or IMAGE_MEGAPIXELS)
                aspect = params.get('aspect') or IMAGE_ASPECT
                reference_name = ''
                reference = db.get(Entity, job.get('reference_asset_id')) \
                    if job.get('reference_asset_id') else None
                reference_files = {}
                api_filenames = []
                api_format = meta.get('format')
                uses_api_graph = api_format in ('h3_api', 'qwen_api')
                variant = meta.get('variant') if meta.get('template_key') else None
                repaint_base_slot = job.get('repaint_base_slot', 0 if variant == 'background' else None)
                for index, item in enumerate(job.get('references') or []):
                    key = item.get('media_key')
                    if not key:
                        raise WorkflowError('参考素材没有可上传文件')
                    suffix = Path(item.get('input_name') or '').suffix or '.png'
                    name = hashlib.sha256(key.encode()).hexdigest()[:16] + suffix
                    with self.service.store.get(key) as source:
                        if index == repaint_base_slot:
                            with h3_background_upload(source, params['seed']) as prepared:
                                uploaded = self.remote.upload(prepared, f'{Path(name).stem}-{params["seed"]}-noise.png')
                        else:
                            uploaded = self.remote.upload(source, name)
                    filename = uploaded.split('/')[-1]
                    if uses_api_graph:
                        api_filenames.append(uploaded)
                    elif item.get('node_id'):
                        reference_files[item['node_id']] = filename
                    else:
                        reference_name = filename
                if reference is not None and not job.get('references'):
                    key = reference.data.get('media_key') or ''
                    if not key:
                        raise WorkflowError('主参考素材没有可上传文件')
                    suffix = Path(reference.data.get('input_name') or
                                  reference.data.get('source_path') or '').suffix or '.png'
                    name = (reference.data.get('checksum')
                            or hashlib.sha256(key.encode()).hexdigest())[:16] + suffix
                    with self.service.store.get(key) as source:
                        if repaint_base_slot == 0:
                            with h3_background_upload(source, params['seed']) as prepared:
                                uploaded = self.remote.upload(prepared, f'{Path(name).stem}-{params["seed"]}-noise.png')
                        else:
                            uploaded = self.remote.upload(source, name)
                    if uses_api_graph:
                        api_filenames.append(uploaded)
                    else:
                        reference_name = uploaded.split('/')[-1]
            if uses_api_graph:
                width, height = params.get('width'), params.get('height')
                info = {}
                if api_format == 'h3_api':
                    kinds = h3_image_node_types(workflow, bool(api_filenames),
                                               width=width, height=height, variant=variant)
                else:
                    kinds = api_image_graph_nodes(workflow, resize=width is not None)
                for kind in kinds:
                    info.update(self.remote.request('GET', '/object_info/' + kind))
                if api_format == 'h3_api':
                    template = h3_api_image(workflow, info, job.get('prompt_text') or '', api_filenames,
                                            width=width, height=height, overrides=overrides, variant=variant)
                else:
                    template = qwen_api_image(workflow, info, job.get('prompt_text') or '', api_filenames,
                                              width=width, height=height, overrides=overrides)
            else:
                info = self.remote.request('GET', '/object_info')
                injected = inject(workflow, job.get('prompt_text') or '',
                              job.get('negative_prompt') or '', reference_name,
                              megapixels=megapixels, aspect=aspect, reference_files=reference_files)
                template = compile_image(injected, info, overrides)
            for node_id, filename in reference_files.items():
                if template['graph'].get(node_id, {}).get('inputs', {}).get('image') != filename:
                    raise WorkflowError(f'参考图节点 {node_id} 未进入实际生图链路')
            graph = randomize_seeds(template['graph'], seed=params['seed'])
            output = graph.get(template['output_node'])
            if output is not None:
                output['inputs']['filename_prefix'] = self.image_output_prefix(job)
            with self.service.lock, self.service.db.transaction() as db:
                row = db.get(Entity, job['id'])
                if row is None or row.status != 'queued':
                    return
                allowed, reason = self.dispatch_allowed(db)
                if not allowed:
                    self.defer_reason = reason
                    self.active_hint = False
                    return
                self.defer_reason = None
                request_row = db.get(Entity, job.get('request_id'))
                self._check_queued_image(db, request_row, job, workflow_row)
                self.service.db.change(request_row, {
                    **request_row.data, 'generation_status': 'preparing',
                    'generation_error': ''})
                self.service.db.change(row, {
                    **row.data, 'graph': graph, 'output_node': template['output_node'],
                    'workflow_checksum': digest, 'params': {
                        **params, 'megapixels': megapixels, 'aspect': aspect},
                    'attempt': int(job.get('attempt') or 1),
                    'remote_prompt_id': str(uuid.uuid4()), 'submitted_at': time.time(),
                }, 'submitting')
            self.submit(job['id'])
        except DramaError as exc:
            self.fail(job['id'], '准备失败：' + exc.message)
        except (WorkflowError, ImageWorkflowError, ValueError) as exc:
            self.fail(job['id'], '准备失败：' + str(exc))
        except httpx.HTTPError:
            self.fail(job['id'], 'ComfyUI连接失败，未提交生成')
        except Exception:
            self.fail(job['id'], '准备失败，请检查生图工作流、参考图和ComfyUI连接')

    def collect_image(self, job):
        """回生图结果：写入需求占位素材，等待确认入库。"""
        history = job.get('output_history') or {}
        if not history:
            history = self.remote.history(job['remote_prompt_id']).get('outputs', {})
        node_id = job.get('output_node') or '9'
        files = _image_files(history.get(node_id) or {})
        if not files:
            self.fail(job['id'], '生成结束但没有可回收的图片')
            return
        file = files[0]
        safe_file(file)
        limit = self.service.config['imports']['max_file_mb'] * 1024**2
        handle = self.remote.download(file, limit)
        try:
            stored = self.service.store.put(handle, limit)
        finally:
            handle.close()
        suffix = Path(file.get('filename') or '').suffix.lower()
        mime = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
                '.webp': 'image/webp'}.get(suffix, 'image/png')
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, job['id'])
            request = db.get(Entity, job.get('request_id'))
            if row is None or request is None:
                return
            asset = db.get(Entity, request.data.get('asset_id')) \
                if request.data.get('asset_id') else None
            binding_error = ''
            if asset is not None:
                previous = asset.data.get('media_key') or ''
                self.service.db.change(asset, {
                    **asset.data, 'media_key': stored['key'], 'checksum': stored['checksum'],
                    'size': stored['size'], 'storage_driver': 'local', 'mime': mime,
                    'input_name': file.get('filename', ''), 'source_path': file.get('filename', ''),
                    'generation_job_id': job['id'],
                    'gen_mode': request.data.get('gen_mode') or '',
                    'previous_media_key': previous,
                }, 'active')
                if previous:
                    flag_image_routes(DramaService(self.service), db, asset.parent, asset, previous, exclude=request.id)
                destination = row.data.get('asset_destination') or {}
                if destination.get('profile_id'):
                    try:
                        DramaService(self.service).attach_profile_asset(db, destination, asset, exclude=request.id)
                    except DramaError as exc:
                        binding_error = exc.message
            effective = effective_record(
                'generated', asset_id=asset.id if asset is not None else '',
                media_key=stored['key'],
                version=(asset.version if asset is not None else None),
                job_id=job['id'])
            history = [item for item in request.data.get('effective_history') or []
                       if isinstance(item, dict)]
            history.append(effective)
            self.service.db.change(request, {
                **request.data, 'generation_status': 'uploaded', 'generation_error': '',
                'generated_at': now_iso(), 'generation_job_id': job['id'],
                'candidate_asset_id': asset.id if asset is not None else '',
                'candidate_media_key': stored['key'],
                'asset_binding_error': binding_error,
                'effective': effective, 'effective_at': effective['at'],
                'effective_source': 'generated',
                'effective_history': history[-20:],
            }, status='uploaded')
            self.service.db.change(row, {
                **row.data, 'results': [{'asset_id': asset.id if asset else '',
                                          'media_key': stored['key'],
                                          'checksum': stored['checksum'],
                                          'size': stored['size'],
                                          'filename': file.get('filename', '')}],
                'error': None}, 'completed')
            state = self.state(db)
            self.service.db.change(state, {
                **state.data,
                'order': [item for item in state.data['order'] if item != job['id']],
            })
        self.wake_peers()

        self.notify_image_result()

    def image_output_prefix(self, job):
        return 'drama-image/%s/%s' % (
            (job.get('project_id') or 'project')[:8], job.get('image_no') or job['id'][:8])

    # ---------------------------------------------------------------- 声音准备与回收
    def sound_output_prefix(self, job):
        return 'drama-audio/%s/%s' % (
            (job.get('project_id') or 'project')[:8],
            (job.get('clip_id') or job['id'])[:8])

    @staticmethod
    def _apply_audio_steps(graph, steps):
        """按降级步数改写采样节点；只调整 KSampler 的 steps。"""
        for node in (graph or {}).values():
            if node.get('class_type') == 'KSampler' and 'steps' in (node.get('inputs') or {}):
                node['inputs']['steps'] = int(steps)

    def _probe_audio_ms(self, key):
        """用 ffprobe 读取实际音频时长；不可用时返回 0，由目标时长兜底。"""
        exe = shutil.which('ffprobe')
        if not exe:
            return 0
        try:
            path = self.service.store.path(key)
            result = subprocess.run(
                [exe, '-v', 'error', '-show_entries', 'format=duration',
                 '-of', 'default=noprint_wrappers=1:nokey=1', str(path)],
                capture_output=True, text=True, timeout=20)
            return int(round(float(result.stdout.strip()) * 1000))
        except Exception:
            return 0

    def prepare_sound(self, job):
        """准备音频任务：提示词缺失时先转换，再注入时长并编译提交。"""
        if self.live_active():
            return
        self.last_engine = 'comfyui'
        try:
            with self.service.lock, self.service.db.transaction() as db:
                plan_row = self._sound_plan_row(db, job['episode_id'])
                clip = next((item for item in plan_row.data.get('clips') or []
                             if item.get('id') == job.get('clip_id')), None)
                if clip is None:
                    raise DramaError('NOT_FOUND', '声音片段已不存在', 404)
                prompt = (clip.get('audio_prompt') or '').strip()
            if not prompt:
                with self.service.db.transaction() as db:
                    result = SoundPromptService(self.service, self.llm).generate(
                        db, job['episode_id'], job['clip_id'])
                    prompt = (result['clip'].get('audio_prompt') or '').strip()
            if not prompt:
                raise DramaError('SOUND_PROMPT_EMPTY', '声音提示词为空，无法提交', 409)
            with self.service.lock, self.service.db.transaction() as db:
                workflow_row = self._audio_workflow_row(db)
                meta = workflow_row.data.get('workflow') or {}
                project = db.get(Entity, job['project_id']) if job.get('project_id') else None
                source_root = ((project.data.get('settings') or {}).get('import_source', '')
                               if project else '')
                overrides = dict(workflow_row.data.get('model_overrides') or {})
                workflow, digest = load_audio_workflow(meta, self.service.store, source_root)
                params = dict(job.get('params') or {})
                seconds = float(params.get('seconds') or job.get('seconds') or 1)
                steps = int(params.get('steps') or SOUND_STEPS[0])
            injected = inject_audio(workflow, prompt, seconds, '',
                                    self.sound_output_prefix(job))
            info = self.remote.request('GET', '/object_info')
            template = compile_audio(injected, info, overrides)
            graph = template['graph']
            self._apply_audio_steps(graph, steps)
            output = graph.get(template['output_node'])
            if output is not None:
                output['inputs']['filename_prefix'] = self.sound_output_prefix(job)
            with self.service.lock, self.service.db.transaction() as db:
                row = db.get(Entity, job['id'])
                if row is None or row.status != 'queued':
                    return
                # 准备阶段较慢，真正占用前再按提交时间裁决一次。
                allowed, reason = self.dispatch_allowed(db)
                if not allowed:
                    self.defer_reason = reason
                    self.active_hint = False
                    return
                self.defer_reason = None
                self._sound_clip_update(db, job, {
                    'generation_status': 'generating', 'generation_error': '',
                    'generation_job_id': job['id']})
                self.service.db.change(row, {
                    **row.data, 'graph': graph, 'output_node': template['output_node'],
                    'workflow_checksum': digest, 'audio_prompt': prompt,
                    'params': {**params, 'seconds': seconds, 'steps': steps},
                    'attempt': int(job.get('attempt') or 1),
                    'remote_prompt_id': str(uuid.uuid4()), 'submitted_at': time.time(),
                }, 'submitting')
            self.submit(job['id'])
        except DramaError as exc:
            self.fail(job['id'], '准备失败：' + exc.message)
        except (WorkflowError, ImageWorkflowError, ValueError) as exc:
            self.fail(job['id'], '准备失败：' + str(exc))
        except httpx.HTTPError:
            self.fail(job['id'], 'ComfyUI连接失败，未提交生成')
        except Exception:
            self.fail(job['id'], '准备失败，请检查音频工作流、提示词模型和ComfyUI连接')

    def collect_sound(self, job):
        """回声音结果：存为候选音频，等待用户试听后采用。"""
        history = job.get('output_history') or {}
        if not history:
            history = self.remote.history(job['remote_prompt_id']).get('outputs', {})
        node_id = job.get('output_node') or ''
        files = _audio_files(history.get(node_id) or {}) if node_id else []
        if not files:
            for entry in history.values():
                files = _audio_files(entry)
                if files:
                    break
        if not files:
            self.fail(job['id'], '生成结束但没有可回收的音频')
            return
        file = files[0]
        safe_file(file)
        limit = self.service.config['imports']['max_file_mb'] * 1024**2
        handle = self.remote.download(file, limit)
        try:
            stored = self.service.store.put(handle, limit)
        finally:
            handle.close()
        suffix = Path(file.get('filename') or '').suffix.lower()
        mime = {'.flac': 'audio/flac', '.wav': 'audio/wav', '.mp3': 'audio/mpeg',
                '.ogg': 'audio/ogg', '.opus': 'audio/ogg'}.get(suffix, 'audio/flac')
        duration_ms = self._probe_audio_ms(stored['key']) \
            or int(round(float(job.get('seconds') or 0) * 1000))
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, job['id'])
            if row is None:
                return
            self._sound_clip_update(db, job, {
                'generation_status': 'generated', 'generation_error': '',
                'generation_job_id': job['id'],
                'candidate_media_key': stored['key'], 'candidate_mime': mime,
                'candidate_size': stored['size'],
                'candidate_filename': file.get('filename', ''),
                'candidate_checksum': stored['checksum'],
                'candidate_duration_ms': duration_ms, 'generated_at': now_iso(),
            }, reset_status=True)
            self.service.db.change(row, {
                **row.data, 'results': [{'media_key': stored['key'],
                                          'checksum': stored['checksum'],
                                          'size': stored['size'],
                                          'duration_ms': duration_ms,
                                          'filename': file.get('filename', '')}],
                'error': None}, 'completed')
            state = self.state(db)
            self.service.db.change(state, {
                **state.data,
                'order': [item for item in state.data['order'] if item != job['id']],
            })
        self.wake_peers()

    def retry_sound_oom(self, job, attempt):
        """声音显存不足：停止当前任务，降低采样步数后回到声音组队首。"""
        if attempt >= MAX_ATTEMPTS:
            self.fail(job['id'], '声音生成连续显存不足，已停止重试', status='oom')
            return
        params = dict(job.get('params') or {})
        current = int(params.get('steps') or SOUND_STEPS[0])
        params['steps'] = next((item for item in reversed(SOUND_STEPS) if item < current),
                               SOUND_STEPS[-1])
        try:
            self.remote.cancel(job['remote_prompt_id'])
        except Exception:
            pass
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, job['id'])
            if row is None:
                return
            state = self.state(db)
            jobs = self.service.db.list(db, 'drama_job')
            kinds = {item.id: job_kind(item.data) for item in jobs}
            order = [item for item in state.data['order'] if item != job['id']]
            order = rebuild_order([job['id'], *order], kinds, type_order(state.data))
            self.service.db.change(state, {**state.data, 'order': order})
            self.service.db.change(row, {
                **row.data, 'params': params, 'attempt': attempt + 1,
                'degraded': True, 'remote_prompt_id': str(uuid.uuid4()),
                'submitted_at': None, 'graph': None, 'output_node': None,
                'oom': [*(row.data.get('oom') or []),
                        {'attempt': attempt, 'steps': current}],
                'error': None,
            }, 'queued')
            self._sound_clip_update(db, job, {
                'generation_status': 'queued', 'generation_error': ''})
        self.cache_dirty = True
        self.wake.set()

    def prepare(self, job):
        if self.live_active():
            return
        self.last_engine = 'comfyui'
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
                planned_prompt = (SimpleNamespace(data={**prompt.data, 'slots': job['reference_slots']})
                                  if 'reference_slots' in job else prompt)
                refs = reference_inputs(planned_prompt, assets)
                for ref in refs:
                    frame = (job.get('keyframe_images') or {}).get(ref['asset_id'])
                    if frame:
                        ref['media_key'] = frame['media_key']
                params = video_render_params(job)
                stage = job.get('stage') or 'pass1'
                latents = dict(prompt.data.get('latents') or {}) if stage == 'pass2' else None
                if stage == 'pass2' and not (latents or {}).get('video'):
                    raise WorkflowError('二采缺少一采保存的 latent，请重新生成一采')
                attempt = int(job.get('attempt') or 1)
            template = compile_template(workflow, self.remote)
            refs = self.upload_refs(refs, assets,
                                    reference_seconds=(template.get(POLICY_KEY) or {}).get('reference_seconds'))
            validate(template, job['prompt_text'], job['duration'], refs,
                     max_seconds=job.get('segment_max_seconds', 10))
            with self.service.lock, self.service.db.transaction() as db:
                row = db.get(Entity, job['id'])
                if row is None or row.status != 'queued':
                    return
                # 准备阶段较慢，真正占用前再按提交时间裁决一次，避免两边同时认领。
                allowed, reason = self.dispatch_allowed(db)
                if not allowed:
                    self.defer_reason = reason
                    self.active_hint = False
                    return
                self.defer_reason = None
                prompt_row = db.get(Entity, job['prompt_id'])
                if prompt_row is not None:
                    self.service.db.change(prompt_row, {**prompt_row.data, 'video_status': 'generating'})
                segment_row = db.get(Entity, job['segment_id'])
                if segment_row is not None:
                    self.service.db.change(segment_row, {**segment_row.data, 'video_status': 'generating'})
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

    def upload_refs(self, refs, assets, reference_seconds=None):
        """把提示词引用的参考文件送进ComfyUI输入目录，图中改用实际上传文件名。

        ComfyUI按文件名读取参考图/音频；平台素材只存在受管存储里，不能假定
        用户已手工把文件放到ComfyUI的input目录。
        """
        for ref in refs:
            asset = assets.get(ref['asset_id'])
            data = (asset.data if asset is not None else {}) or {}
            key = ref.get('media_key') or data.get('media_key') or ''
            if not key:
                raise WorkflowError('参考素材没有可上传的文件：'
                                    + (ref.get('name') or ref['asset_id']))
            suffix = Path(ref.get('input_name') or '').suffix or '.png'
            checksum = data.get('checksum') if key == data.get('media_key') else None
            name = (checksum or hashlib.sha256(key.encode()).hexdigest())[:16] + suffix
            with self.service.store.get(key) as source:
                if reference_seconds is not None and ref['slot'].startswith('ref_audio_'):
                    name = name.rsplit('.', 1)[0] + '_h3ref05.wav'
                    try:
                        with short_reference(source, reference_seconds) as excerpt:
                            uploaded = self.remote.upload(excerpt, name)
                    except ValueError as exc:
                        raise WorkflowError(str(exc)) from None
                    ref['reference_seconds'] = reference_seconds
                else:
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
            if job_kind(job) in ('image', 'sound'):
                graph = copy.deepcopy(job.get('graph') or {})
                if not graph:
                    raise WorkflowError('执行图为空，请重新提交')
            else:
                graph = render(job['template'], job['prompt_text'], job['duration'], job['refs'],
                               self.output_prefix(job), stage=job.get('stage') or 'pass1',
                               latents=job.get('latents'),
                               max_seconds=job.get('segment_max_seconds', 10), **(job['params'] or {}))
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
            # 未知任务同样受总期限约束；否则远端日志已丢失的旧任务会永久占住当前位，
            # 后面的排队任务一直派发不出去。
        if time.time() - job.get('submitted_at', 0) > self.config['task_timeout_seconds']:
            self.fail(job['id'], '生成超时，已保留远端编号')
            self.active_job = None
            return True
        return False

    # ------------------------------------------------------------ Tela 视频
    def _tela_plan(self, job, params, attempt=None):
        """准备 Tela 非显卡输入：提示词文件、按冻结顺序的参考素材、输出与日志路径。"""
        job_id = job['id']
        attempt = int(attempt if attempt is not None else job.get('attempt') or 1)
        prompt_file = self.tela.write_prompt(job.get('prompt_text') or '',
                                             self.tela.prompt_path(job_id))
        refs = self.tela.materialize(job.get('ref_order') or [], self.service.store, job_id)
        output = self.tela.output_path(job_id, attempt)
        log = self.tela.log_path(job_id)
        composed = self.tela.compose(params, prompt_file, refs, output, log)
        return {'job_id': job_id, 'attempt': attempt,
                'workdir': str(self.tela.workdir(job_id)),
                'prompt_file': str(prompt_file), 'refs': [str(item) for item in refs],
                'output': str(output), 'log': str(log),
                'command': composed['command'], 'env': composed['env'],
                'timeout': self.tela.config['timeout_seconds']}

    def _prefetch_tela(self, job):
        """提前把下一条 Tela 任务的非显卡输入落到任务目录；失败不影响当前任务。"""
        if not job.get('engine_params'):
            return
        try:
            params = tela_engine.validate_params(job.get('engine_params'))
            self.prefetched[job['id']] = self._tela_plan(job, params)
        except Exception:
            self.prefetched.pop(job['id'], None)

    def _prefetch_next_tela(self, job_id):
        """当前 Tela 任务开始跑显卡后，提前准备下一条 Tela 任务的文件输入。"""
        try:
            with self.service.lock, self.service.db.transaction() as db:
                order = list(self.state(db).data['order'])
                following = None
                if job_id in order:
                    for item in order[order.index(job_id) + 1:]:
                        row = db.get(Entity, item)
                        if row is not None:
                            following = _job_data(row)
                            break
            if following is None or following.get('status') != 'queued' \
                    or job_kind(following) != 'pass1' or engine_of(following) != 'tela':
                return
            if following['id'] not in self.prefetched:
                self._prefetch_tela(following)
        except Exception:
            return

    def _check_tela_inputs(self, db, job, segment, prompt):
        """启动前核对提交时冻结的参考顺序仍对应当前段首关键帧与提示词引用。"""
        refs = job.get('ref_order') or []
        if not refs or not refs[0].get('asset_id'):
            raise WorkflowError('Tela 参考图顺序为空，请重新提交视频')
        first = next((frame for frame in segment.data.get('keyframes') or []
                      if frame.get('current')), None)
        if first is None or not frame_usable(first):
            raise WorkflowError('段首关键帧在提交后已换版或被打回待返修，请重新提交视频')
        if first['image'].get('asset_id') != refs[0].get('asset_id'):
            raise WorkflowError('段首关键帧在提交后已更换，请重新提交视频')
        if dict(prompt.data.get('slots') or {}) != dict(job.get('reference_slots') or {}):
            raise WorkflowError('提示词引用的素材在提交后已变化，请重新提交视频')
        for item in refs:
            if not item.get('media_key'):
                raise WorkflowError('参考素材没有可读取文件：' + str(item.get('purpose') or ''))

    def prepare_tela(self, job):
        """准备并启动一条 Tela 渲染；渲染进程在后台线程运行，队列继续观察。"""
        if self.live_active():
            return
        job_id = job['id']
        try:
            with self.service.lock, self.service.db.transaction() as db:
                row = db.get(Entity, job_id)
                if row is None or row.status != 'queued':
                    return
                segment = db.get(Entity, job['segment_id'])
                prompt = db.get(Entity, job['prompt_id'])
                if segment is None or prompt is None:
                    raise WorkflowError('分镜或提示词已不存在')
                if int(prompt.data.get('revision', 1)) != int(job.get('prompt_revision') or 1):
                    raise WorkflowError('提示词已换版，请重新提交视频')
                if not self.tela.available():
                    raise WorkflowError('Tela 引擎程序不可用，请检查 tela.exe 路径与权限')
                self._check_tela_inputs(db, job, segment, prompt)
                # 准备阶段较慢，真正占用前再按提交时间裁决一次，避免两边同时认领。
                allowed, reason = self.dispatch_allowed(db)
                if not allowed:
                    self.defer_reason = reason
                    self.active_hint = False
                    return
                self.defer_reason = None
                params = tela_engine.validate_params(job.get('engine_params'))
                attempt = int(job.get('attempt') or 1)
                plan = self.prefetched.pop(job_id, None)
                if not plan or int(plan.get('attempt') or 0) != attempt:
                    plan = self._tela_plan(job, params, attempt)
                self.service.db.change(row, {
                    **row.data, 'tela_workdir': plan['workdir'],
                    'tela_output': plan['output'], 'tela_prompt_file': plan['prompt_file'],
                    'tela_log': plan['log'], 'tela_started_at': time.time(),
                    'tela_pid': None, 'waiting_reason': '', 'error': None,
                }, 'preparing')
                prompt_row = db.get(Entity, job['prompt_id'])
                if prompt_row is not None:
                    self.service.db.change(prompt_row, {**prompt_row.data,
                                                        'video_status': 'generating'})
                segment_row = db.get(Entity, job['segment_id'])
                if segment_row is not None:
                    self.service.db.change(segment_row, {**segment_row.data,
                                                         'video_status': 'generating'})
        except (WorkflowError, ValueError) as exc:
            self.fail(job_id, '准备失败：' + str(exc))
            return
        except Exception:
            self.fail(job_id, 'Tela 准备失败，请检查参考素材与引擎输出目录')
            return
        self.last_engine = 'tela'
        self.tela_result = None
        self._start_tela(job_id, plan)
        # 非显卡输入可以提前准备：当前渲染开始后，顺便落下一 Tela 任务的提示词与参考图。
        threading.Thread(target=self._prefetch_next_tela, args=(job_id,),
                         name='drama-tela-prefetch', daemon=True).start()

    def _start_tela(self, job_id, plan):
        threading.Thread(target=self._run_tela, args=(job_id, dict(plan)),
                         name='drama-tela-render', daemon=True).start()

    def _run_tela(self, job_id, plan):
        result = {'job_id': job_id, 'returncode': None, 'timed_out': False,
                  'seconds': 0, 'pid': None}

        def started(pid):
            self.tela_pid = int(pid)
            with self.service.lock, self.service.db.transaction() as db:
                row = db.get(Entity, job_id)
                if row is None or row.status not in ('preparing', 'submitting', 'unknown'):
                    # 启动期间用户已取消，直接终止本次进程，避免把已取消任务改回运行中。
                    self.tela.cancel(int(pid))
                    return
                self.service.db.change(row, {
                    **row.data, 'tela_pid': int(pid),
                    'started_at': row.data.get('started_at') or time.time(),
                    'waiting_reason': ''}, 'running')
            self.cache_dirty = True
            self.wake.set()

        try:
            result.update(self.tela.run(plan['command'], plan['env'], plan['log'],
                                        on_start=started, timeout=plan.get('timeout')))
        except Exception as exc:
            result['error'] = str(exc)[:300]
        finally:
            self.tela_pid = None
            self.tela_result = result
            self.wake.set()

    def watch_tela(self, job):
        """观察 Tela 子进程并核对产物；返回 True 表示状态已变化，需要完整调度。"""
        if job.get('status') == 'unknown':
            return self._watch_tela_unknown(job)
        result = self.tela_result if (self.tela_result or {}).get('job_id') == job['id'] else None
        pid = job.get('tela_pid') or self.tela_pid
        if result is None and pid and self.tela.alive(pid):
            timeout = float(self.tela.config['timeout_seconds'])
            if time.time() - float(job.get('started_at') or job.get('tela_started_at')
                                   or time.time()) > timeout:
                self.tela.cancel(pid)
                self.fail(job['id'], 'Tela 渲染超时，已停止本次进程；日志见任务记录')
                return True
            return False
        if result is None:
            # 进程还没有启动回调；超过启动期限按失败处理，避免任务永远停在准备中。
            if time.time() - float(job.get('tela_started_at') or time.time()) > 120:
                self.fail(job['id'], 'Tela 渲染进程启动超时，请检查引擎程序与日志目录')
                return True
            return False
        ok, reason = self._check_tela_output(job)
        if ok:
            self.change(job['id'], 'collecting', error=None, waiting_reason='')
            return True
        if result.get('error'):
            reason = str(result['error'])
        elif result.get('timed_out'):
            reason = '渲染超时'
        self.fail(job['id'], 'Tela 没有产出可用视频：' + (reason or '未知原因'))
        return True

    def _watch_tela_unknown(self, job):
        """重启后无法确认是否执行的任务：保留现场，只按总期限释放，不自动重跑。"""
        submitted = float(job.get('tela_started_at') or job.get('queued_at') or time.time())
        if time.time() - submitted > float(self.config['task_timeout_seconds']):
            self.fail(job['id'], '重启后无法确认该 Tela 任务是否执行，已按超时结束；产物与日志保留')
            return True
        return False

    def _check_tela_output(self, job):
        """只看产物判定成功：文件归属、可解码、尺寸、时长与计划一致。"""
        path = job.get('tela_output')
        params = job.get('engine_params')
        if not path:
            return False, '没有记录输出路径'
        if not params:
            return False, '没有保存 Tela 参数快照'
        try:
            probe = self.tela.probe(path)
            checked = self.tela.verify_output(path, params, probe=probe,
                                              workdir=job.get('tela_workdir'),
                                              input_current=True)
        except (ValueError, OSError) as exc:
            return False, str(exc)[:200]
        return bool(checked.get('ok')), checked.get('reason') or ''

    def _tela_input_current(self, job):
        """回收时核对提交时的提示词修订与段首关键帧仍是当前采用版本。"""
        with self.service.lock, self.service.db.transaction() as db:
            prompt = db.get(Entity, job['prompt_id']) if job.get('prompt_id') else None
            segment = db.get(Entity, job['segment_id']) if job.get('segment_id') else None
            if prompt is None or prompt.status == 'deleted' or segment is None:
                return False
            if int(prompt.data.get('revision', 1)) != int(job.get('prompt_revision') or 1):
                return False
            refs = job.get('ref_order') or []
            first = next((frame for frame in segment.data.get('keyframes') or []
                          if frame.get('current')), None)
            if first is None or not frame_usable(first):
                return False
            return not refs or first['image'].get('asset_id') == refs[0].get('asset_id')

    def collect_tela(self, job):
        """核对并通过后收下 Tela 成片，登记素材并回填提示词与分镜段。"""
        if self.live_active():
            return
        try:
            params = tela_engine.validate_params(job.get('engine_params'))
            path = Path(str(job.get('tela_output') or ''))
            probe = self.tela.probe(path)
            current = self._tela_input_current(job)
            checked = self.tela.verify_output(path, params, probe=probe,
                                              workdir=job.get('tela_workdir'),
                                              input_current=current)
            if not checked.get('ok'):
                self.fail(job['id'], 'Tela 产物校验未通过：' + (checked.get('reason') or '未知原因'))
                return
            limit = self.service.config['imports']['max_file_mb'] * 1024**2
            with path.open('rb') as handle:
                stored = self.service.store.put(handle, limit)
            duration = (checked.get('checks') or {}).get('duration') \
                or (checked.get('expected') or {}).get('duration') or 0
            with self.service.lock, self.service.db.transaction() as db:
                row = db.get(Entity, job['id'])
                if row is None:
                    return
                prompt = db.get(Entity, job['prompt_id']) if job.get('prompt_id') else None
                segment = db.get(Entity, job['segment_id']) if job.get('segment_id') else None
                asset = self.service.db.add(db, 'drama_asset', {
                    'type': '视频',
                    'name': '第%02d段 %s Tela' % (job.get('segment_no') or 0,
                                                 job.get('pid') or 'A'),
                    'owner': '', 'cat1': '视频', 'cat2': '短剧生成',
                    'desc': 'Tela短剧生成输出；来源任务 %s，工作流版本 %s。' % (
                        job['id'], (job.get('engine_params') or {}).get('version') or ''),
                    'use': '第%02d段提示词%s' % (job.get('segment_no') or 0,
                                               job.get('pid') or 'A'),
                    'media_id': '', 'media_key': stored['key'], 'checksum': stored['checksum'],
                    'size': stored['size'], 'storage_driver': 'local',
                    'mime': 'video/mp4', 'source_path': path.name,
                    'stage': 'pass1', 'engine': 'tela', 'generation_job_id': job['id'],
                }, 'active', parent=job.get('project_id'))
                value = {'asset_id': asset.id, 'stage': 'pass1', 'engine': 'tela',
                         'media_key': stored['key'], 'checksum': stored['checksum'],
                         'size': stored['size'], 'filename': path.name,
                         'duration_ms': int(round(float(duration) * 1000)),
                         'planned_frames': params['frames']}
                if prompt is not None:
                    fields = {**prompt.data,
                              'videos': [*(prompt.data.get('videos') or []), value],
                              'video_status': 'completed', 'rerun_suggested': False,
                              'rerun_reason': '', 'rerun_suggested_at': ''}
                    if current:
                        fields['video_asset_id'] = asset.id
                    self.service.db.change(prompt, fields)
                if segment is not None and current:
                    self.service.db.change(segment, {
                        **segment.data, 'selected_video_asset_id': asset.id,
                        'video_status': 'completed'})
                self.service.db.change(row, {
                    **row.data, 'results': [value], 'error': None,
                    'late': not current, 'finished_at': time.time(),
                    'tela_pid': None,
                    'waiting_reason': '' if current else '产物对应旧输入版本，已归入历史',
                }, 'completed')
                state = self.state(db)
                self.service.db.change(state, {
                    **state.data,
                    'order': [item for item in state.data['order'] if item != job['id']],
                })
        except (ValueError, OSError, KeyError) as exc:
            self.fail(job['id'], '回收 Tela 产物失败：' + str(exc)[:200])
            return
        self.tela_pid = None
        self.tela_result = None
        self.profile_failures = 0
        self.cache_dirty = True
        self.wake_peers()

    def _recover_tela(self, db):
        """重启后先核对 Tela 任务：进程归属、产物和当前状态，无法确认时保留现场。"""
        rows = [row for row in self.service.db.list(db, 'drama_job')
                if job_kind(row.data) == 'pass1' and engine_of(row.data) == 'tela']
        state = self.state(db)
        order = list(state.data['order'])
        order_changed = False
        for row in rows:
            data = row.data
            status = row.status
            if status not in ('unknown', 'running', 'collecting', 'preparing', 'queued'):
                continue
            pid = data.get('tela_pid')
            if pid and status in ('unknown', 'running', 'preparing') and self.tela.alive(int(pid)):
                self.service.db.change(row, {**data, 'waiting_reason': ''}, 'running')
                self.tela_pid = int(pid)
                continue
            output = data.get('tela_output')
            if output and (data.get('tela_started_at')
                           or status in ('unknown', 'running', 'collecting')):
                ok, _reason = self._check_tela_output({**_job_data(row), 'tela_output': output,
                                                       'status': status})
                if ok:
                    self.service.db.change(row, {**data, 'waiting_reason': ''}, 'collecting')
                    if row.id not in order:
                        order.insert(0, row.id)
                        order_changed = True
                    continue
            if status in ('unknown', 'running', 'preparing'):
                self.service.db.change(row, {
                    **data, 'tela_pid': None,
                    'waiting_reason': '服务重启后无法确认该 Tela 任务是否执行，'
                                      '等待人工确认后重试或取消',
                    'error': '重启后未找到运行中的渲染进程或可核对的产物，未自动重跑',
                }, 'unknown')
            # collecting 保留给回收流程：collect_tela 会再核对一次并给出具体失败原因。
        if order_changed:
            self.service.db.change(state, {**state.data, 'order': order})

    def retry_oom(self, job):
        attempt = int(job.get('attempt', 1))
        if job_kind(job) == 'image':
            self.retry_image_oom(job, attempt)
            return
        if job_kind(job) == 'sound':
            self.retry_sound_oom(job, attempt)
            return
        self.profile_failures += 1
        if attempt >= MAX_ATTEMPTS:
            self.fail(job['id'], '二采连续OOM，已停止重试；一采未完成时整段标记失败', status='oom')
            if self.profile_failures >= 2:
                self.pause(True, '同一工作流连续OOM，请检查显存后手动继续')
            return
        params = video_render_params(job)
        if attempt == 1:
            params['n_tiles'] = min(int(params.get('n_tiles', 2)) + 1, 5)
        else:
            template_nodes = ((job.get('template') or {}).get('graph') or {}).values()
            configured_scale = next((node['inputs'].get('mode.scale') for node in template_nodes
                                     if node.get('class_type') == 'GoohaiMinimaxH3LatentUpscalerGH'), None)
            fallback = (configured_scale if job.get('video_uses_workflow_defaults')
                        and isinstance(configured_scale, (int, float)) else 2.0)
            params['scale'] = max(1.0, float(params.get('scale', fallback)) - 0.5)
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

    def retry_image_oom(self, job, attempt):
        """保留新版工作流输出规格；仅旧画布沿用像素降级。"""
        if job.get('image_api_format') in ('h3_api', 'qwen_api'):
            self.fail(job['id'], '显存不足，未自动降低工作流的出图分辨率', status='oom')
            return
        if attempt >= MAX_ATTEMPTS:
            self.fail(job['id'], '生图连续显存不足，已停止重试', status='oom')
            return
        params = dict(job.get('params') or {})
        megapixels = max(IMAGE_MIN_MEGAPIXELS,
                         round(float(params.get('megapixels') or IMAGE_MEGAPIXELS)
                               - IMAGE_DEGRADE_STEP, 2))
        params['megapixels'] = megapixels
        try:
            self.remote.cancel(job['remote_prompt_id'])
        except Exception:
            pass
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, job['id'])
            if row is None:
                return
            state = self.state(db)
            jobs = self.service.db.list(db, 'drama_job')
            kinds = {item.id: job_kind(item.data) for item in jobs}
            order = [item for item in state.data['order'] if item != job['id']]
            order = rebuild_order([job['id'], *order], kinds, type_order(state.data))
            self.service.db.change(state, {**state.data, 'order': order})
            self.service.db.change(row, {
                **row.data, 'params': params, 'attempt': attempt + 1,
                'degraded': True, 'remote_prompt_id': str(uuid.uuid4()),
                'submitted_at': None, 'graph': None, 'output_node': None,
                'oom': [*(row.data.get('oom') or []),
                        {'attempt': attempt, 'megapixels': params.get('megapixels')}],
                'error': None,
            }, 'queued')
            request = db.get(Entity, job.get('request_id')) if job.get('request_id') else None
            if request is not None:
                self.service.db.change(request, {
                    **request.data, 'generation_status': 'queued',
                    'generation_error': ''})
        self.cache_dirty = True
        self.wake.set()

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
        self.wake_peers()

    def fail(self, job_id, message, status='failed'):
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, job_id)
            if row is None:
                return
            self.service.db.change(row, {**row.data, 'error': message, 'completed_at': time.time()}, status)
            state = self.state(db)
            self.service.db.change(state, {**state.data,
                                           'order': [item for item in state.data['order'] if item != job_id]})
            is_image = job_kind(row.data) == 'image' and row.data.get('request_id')
            if is_image:
                request = db.get(Entity, row.data['request_id'])
                if request is not None:
                    self.service.db.change(request, {
                        **request.data, 'generation_status': status,
                        'generation_error': message})
            if job_kind(row.data) == 'sound' and row.data.get('clip_id'):
                self._sound_clip_update(db, row.data, {
                    'generation_status': status, 'generation_error': message},
                    reset_status=True)
            prompt = db.get(Entity, row.data.get('prompt_id'))
            if prompt:
                self.service.db.change(prompt, {**prompt.data, 'video_status': status})
            segment = db.get(Entity, row.data.get('segment_id'))
            if segment:
                self.service.db.change(segment, {**segment.data, 'video_status': status})
        self.wake_peers()

        if is_image:
            self.notify_image_result()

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

    @api.post('/queue/order')
    def reorder(payload: dict | None = None):
        value = payload or {}
        return {'ok': True, 'data': queue.reorder(
            value.get('order'), value.get('version'),
            value.get('type_order') or value.get('order_types'))}

    @api.post('/segments/{segment_id}/generate')
    def generate(segment_id: str, payload: dict | None = None):
        return {'ok': True, 'data': queue.enqueue(segment_id, payload or {})}

    @api.post('/asset-requests/{request_id}/generate')
    def generate_image(request_id: str, payload: dict | None = None):
        return {'ok': True, 'data': queue.enqueue_image(request_id, payload or {})}

    @api.post('/asset-requests/generate-batch')
    def generate_images(payload: dict | None = None):
        value = payload or {}
        return {'ok': True, 'data': queue.submit_images(
            project_id=value.get('project_id'), episode_id=value.get('episode_id'),
            request_ids=value.get('request_ids') or value.get('asset_request_ids'),
            rerun=bool(value.get('rerun')), limit=int(value.get('limit') or 100))}

    @api.post('/episodes/{episode_id}/sound-plan/clips/{clip_id}/generate')
    def generate_sound(episode_id: str, clip_id: str, payload: dict | None = None):
        return {'ok': True, 'data': queue.enqueue_sound(episode_id, clip_id, payload or {})}

    @api.post('/episodes/{episode_id}/sound-plan/generate-batch')
    def generate_sounds(episode_id: str, payload: dict | None = None):
        value = payload or {}
        return {'ok': True, 'data': queue.submit_sound_generations(
            episode_id, value.get('clip_ids'), bool(value.get('rerun')))}

    @api.get('/episodes/{episode_id}/generation-candidates')
    def candidates(episode_id: str):
        return {'ok': True, 'data': queue.candidates(episode_id)}

    @api.post('/episodes/{episode_id}/generate-batch')
    def generate_batch(episode_id: str, payload: dict | None = None):
        return {'ok': True, 'data': queue.batch(episode_id, payload or {})}

    @api.post('/episodes/{episode_id}/second-pass-batch')
    def second_pass_batch(episode_id: str, payload: dict | None = None):
        return {'ok': True, 'data': queue.second_pass(episode_id, payload or {})}

    @api.post('/queue/{job_id}/retry')
    def retry(job_id: str):
        return {'ok': True, 'data': queue.retry(job_id)}

    @api.post('/queue/{job_id}/cancel')
    def cancel(job_id: str):
        return {'ok': True, 'data': queue.cancel(job_id)}

    @api.post('/queue/pause')
    def pause(payload: dict | None = None):
        value = payload or {}
        return {'ok': True, 'data': queue.pause(bool(value.get('paused', True)),
                                                value.get('reason'))}

    return api
