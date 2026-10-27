"""离线ComfyUI串行队列：持久化、生成锁、缓存复用、OOM恢复与成品回收。"""
import copy
import hashlib
from pathlib import Path
import threading
import time
import uuid

import httpx

from fastapi import APIRouter, Header
from pydantic import Field
from sqlalchemy import select

from .config import project_path
from .database import Entity, Receipt, dump, uid
from .schemas import Strict
from .planning import Script, Brief
from . import planning_variants as variants
from .comfy_workflow import load_workflow, compile_workflow, render_workflow
from .comfy_runtime import settings, ComfyClient, GpuWindow, sample_gpu, LocalRecovery, safe_file, ComfyResponseError

ACTIVE = ('preparing', 'submitting', 'unknown', 'running', 'recovering', 'collecting', 'download_failed')
TERMINAL = ('completed', 'partial', 'failed', 'oom', 'cancelled')


def assert_card_editable(db, card_id):
    rows = db.scalars(select(Entity).where(Entity.kind == 'comfy_job', Entity.parent == card_id,
                                          Entity.status.in_(ACTIVE)))
    if next(iter(rows), None):
        raise ValueError('该剧本正在生成或等待生成结果恢复，暂不可编辑或放弃')


class Enqueue(Strict):
    version: int = Field(ge=1, strict=True)
    batch_size: int = Field(default=2, ge=1, le=100, strict=True)
    prompt_version_id: str | None = Field(default=None, max_length=64)
    target_count: int | None = Field(default=None, ge=1, le=100, strict=True)


class JobEdit(Strict):
    id: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1, strict=True)
    batch_size: int = Field(ge=1, le=100, strict=True)


class QueueEdit(Strict):
    version: int = Field(ge=1, strict=True)
    updates: list[JobEdit] = Field(default_factory=list, max_length=100)
    delete_ids: list[str] = Field(default_factory=list, max_length=100)
    order: list[str] | None = Field(default=None, max_length=100)


class QueueControl(Strict):
    paused: bool = Field(strict=True)


class ComfyQueue:
    def __init__(self, service, planning):
        self.service, self.planning = service, planning
        self.config = settings(service.config)
        self.remote = ComfyClient(self.config)
        self.recovery = LocalRecovery(self.config, project_path(service.config['logging']['root']))
        self.stop = threading.Event()
        self.thread = None
        self.monitor_thread = None
        self.tick_lock = threading.Lock()
        self.gpu_lock = threading.Lock()
        self.gpu = GpuWindow(self.config)
        self.monitor_job = None
        self.running_target = None
        self.last_remote_queue = None
        self.health = {'connected': None, 'error': None, 'gpu': None}

    def state(self, db):
        return db.get(Entity, 'comfy_queue') or self.service.db.add(
            db, 'comfy_queue', {'paused': False, 'order': [], 'blocked_reason': None}, 'ready', id='comfy_queue')

    def initialize(self, background=True):
        with self.service.lock, self.service.db.transaction() as db:
            state = self.state(db)
            for row in self.service.db.list(db, 'comfy_job'):
                if row.status == 'submitting':
                    self.service.db.change(row, status='unknown')
                # preparing尚未提交远端，恢复原任务准备；不开放已开始任务的次数编辑。
                elif row.status == 'recovering':
                    self.service.db.change(state, {**state.data, 'paused': True,
                        'blocked_reason': '上次OOM恢复未完成，请检查ComfyUI后继续恢复当前任务'})
        if background and self.config['enabled']:
            self.thread = threading.Thread(target=self.loop, name='comfy-offline-queue', daemon=True)
            self.monitor_thread = threading.Thread(target=self.monitor_loop, name='comfy-gpu-monitor', daemon=True)
            self.monitor_thread.start()
            self.thread.start()

    def shutdown(self):
        self.stop.set()
        if self.thread:
            # 所有外部请求有界；先退出工作线程再关闭Service数据库，避免迟到写入。
            self.thread.join()
        if self.monitor_thread:
            self.monitor_thread.join()

    def live_active(self):
        with self.service.lock, self.service.db.transaction() as db:
            return self.service.active(db) is not None

    def monitor_loop(self):
        # GPU采样独立于ComfyUI HTTP，接口超时不会把采样窗口拖成长间隔。
        while not self.stop.is_set():
            if self.live_active():
                self.reset_gpu()
                self.stop.wait(self.config['poll_seconds'])
                continue
            with self.gpu_lock:
                target = self.running_target
            sample = sample_gpu(self.config['gpu_index']) if target else None
            with self.gpu_lock:
                if target != self.running_target:
                    continue
                self.health['gpu'] = sample
                self.health['gpu_monitor_available'] = sample is not None
                evidence = self.gpu.observe(time.monotonic(), sample, target is not None)
            if evidence and not self.stop.is_set():
                with self.service.lock:
                    with self.service.db.transaction() as db:
                        row = db.get(Entity, target[0])
                        job = dump(row) if (row and row.status in ('running', 'unknown')
                            and row.data.get('prompt_id') == target[1]) else None
                    if job:
                        self.begin_recovery(job, evidence, suspected=True)
            self.stop.wait(self.config['poll_seconds'])

    def reset_gpu(self):
        with self.gpu_lock:
            self.running_target = None
            self.gpu.reset()

    def loop(self):
        while not self.stop.is_set():
            try:
                self.tick()
            except Exception:
                self.health['error'] = 'ComfyUI队列暂不可用，任务保留；请检查连接、日志及数据库'
            self.stop.wait(self.config['poll_seconds'])

    def change(self, id, status=None, **fields):
        if self.stop.is_set():
            return
        with self.service.lock, self.service.db.transaction() as db:
            if self.stop.is_set():
                return
            row = db.get(Entity, id)
            if row.status == 'recovering' and status not in (None, 'recovering', 'oom', 'failed'):
                return
            previous = row.status
            self.service.db.change(row, {**row.data, **fields}, status)
            if status and status != previous:
                self.service.db.event(db, 'comfy.' + status, {'job_id': id, 'card_id': row.parent,
                    'script_revision': row.data['script_revision'], 'status': status}, task_id=id)

    def pause(self, reason):
        with self.service.lock, self.service.db.transaction() as db:
            if self.stop.is_set():
                return
            row = self.state(db)
            self.service.db.change(row, {**row.data, 'paused': True, 'blocked_reason': reason})

    def snapshot(self):
        with self.service.lock, self.service.db.transaction() as db:
            state = self.state(db)
            rows = self.service.db.list(db, 'comfy_job')
            active = [r for r in rows if r.status in ACTIVE]
            waiting = {r.id: r for r in rows if r.status == 'queued'}
            def public(r):
                value = {k: v for k, v in dump(r).items() if k not in ('template', 'snapshot', 'uploaded_frames')}
                avatar = db.get(Entity, r.data.get('avatar_id', ''))
                scene = db.get(Entity, r.data.get('scene_id', ''))
                return {**value, 'avatar_name': avatar.data.get('name', '') if avatar else '',
                        'scene_name': scene.data.get('name', '') if scene else '历史待整理'}
            return {'enabled': self.config['enabled'], 'version': state.version,
                    'paused': state.data['paused'], 'blocked_reason': state.data.get('blocked_reason'),
                    'deferred_for_live': self.service.active(db) is not None,
                    'current': public(active[0]) if active else None,
                    'queued': [public(waiting[id]) for id in state.data['order'] if id in waiting],
                    'history': [public(r) for r in rows if r.status in TERMINAL][-100:][::-1],
                    'health': copy.deepcopy(self.health), 'batch_mode': 'serial_workflows'}

    def preflight(self):
        # 仅GET请求和本地文件读取；不上传、不排队、不启动/中断ComfyUI。
        stats = self.remote.request('GET', '/system_stats')
        workflow, digest = load_workflow(project_path(self.config['workflow_path']))
        info = self.remote.request('GET', '/object_info')
        template = compile_workflow(workflow, info)
        return {'connected': True, 'comfyui_version': stats.get('system', {}).get('comfyui_version'),
                'workflow_checksum': digest, 'node_count': len(template['graph']),
                'batch_mode': template['batch_mode'], 'output_node': template['output_node'],
                'disabled_lora_nodes': template['disabled_lora_nodes'],
                'queue': self.remote.queue(), 'gpu': sample_gpu(self.config['gpu_index'])}

    def validate_card(self, db, id, version=None, prompt_version_id=None):
        card = self.planning.entity(db, id, 'planning_card')
        batch = self.planning.batch(db, card.parent, True)
        self.planning.same_scene(db, batch)
        if version is not None and card.version != version:
            raise ValueError('剧本已变化，请刷新')
        script = self.planning.production_script(db, card, batch, prompt_version_id)
        if int(script.target_seconds) != script.target_seconds or not 2 <= script.target_seconds <= 30:
            raise ValueError('当前MiniMax工作流只接受2～30秒整数时长，请修改剧本')
        return card, batch

    def enqueue(self, id, value, key):
        if not self.config['enabled']:
            raise ValueError('ComfyUI生成尚未启用，请先完成配置')
        if not key or len(key) > 128:
            raise ValueError('加入生成队列须提供1～128字幂等键')
        request = {'card_id': id, **value.model_dump()}
        with self.service.lock, self.service.db.transaction() as db:
            receipt = db.scalar(select(Receipt).where(Receipt.scope == 'comfy_enqueue', Receipt.key == key))
            if receipt:
                if receipt.result['request'] != request:
                    raise ValueError('同一幂等键不能用于不同生成请求')
                return receipt.result['response']
            self.service.unlocked(db)
            card, batch = self.validate_card(db, id, value.version, value.prompt_version_id)
            pending = [r for r in self.service.db.list(db, 'comfy_job') if r.status not in TERMINAL]
            prompt = variants.selected(self.planning, db, card, value.prompt_version_id)
            if len(pending) >= 100 or any(r.parent == id and (r.data.get('prompt_version_id') or 'prompt-1') == prompt['id'] for r in pending):
                raise ValueError('生成队列已满或该剧本已在队列中')
            count = value.batch_size
            if value.target_count is not None:
                existing = set()
                for link in self.service.db.list(db, 'planning_asset', id):
                    asset = db.get(Entity, link.data.get('asset_id'))
                    if (variants.link_prompt(self.planning, db, card, link) == prompt['id']
                            and asset and asset.status not in ('removed', 'failed')
                            and asset.data.get('object') and not asset.data.get('reverse_job')):
                        existing.add(asset.id)
                count = max(0, value.target_count - len(existing))
                if not count:
                    response = {'job_id': None, 'batch_size': 0, 'skipped': True}
                    db.add(Receipt(scope='comfy_enqueue', key=key, result={'request': request, 'response': response}))
                    return response
            snapshot = copy.deepcopy(card.data)
            snapshot['script']['prompt'] = prompt['content']
            workflow, digest = load_workflow(project_path(self.config['workflow_path']))
            template = compile_workflow(workflow, self.remote.request('GET', '/object_info'))
            job = self.service.db.add(db, 'comfy_job', {
                'name': card.data['script']['name'], 'avatar_id': batch.data['avatar_id'],
                'scene_id': batch.data.get('scene_id', ''), 'script_revision': card.data['script_revision'],
                'prompt_version_id': prompt['id'], 'prompt_revision': prompt['revision'],
                'prompt_name': prompt['name'], 'target_count': value.target_count,
                'batch_size': count, 'finished': 0, 'results': [], 'asset_ids': [],
                'workflow_checksum': digest, 'template': template, 'snapshot': snapshot,
                'error': None, 'oom': None, 'prompt_id': None, 'attempt': 0,
            }, 'queued', id)
            state = self.state(db)
            self.service.db.change(state, {**state.data, 'order': [*state.data['order'], job.id]})
            response = {'job_id': job.id, 'batch_size': count}
            db.add(Receipt(scope='comfy_enqueue', key=key, result={'request': request, 'response': response}))
            self.service.db.event(db, 'comfy.enqueued', {'job_id': job.id, 'card_id': id}, task_id=job.id)
            return response

    def edit(self, value):
        with self.service.lock, self.service.db.transaction() as db:
            state = self.state(db)
            if state.version != value.version:
                raise ValueError('队列已变化，请刷新后操作')
            order = list(state.data['order'])
            ids = [u.id for u in value.updates] + value.delete_ids
            if len(set(ids)) != len(ids):
                raise ValueError('同一任务不能重复修改或同时删除')
            for id in ids:
                row = db.get(Entity, id)
                if not row or row.kind != 'comfy_job' or row.status != 'queued' or id not in order:
                    raise ValueError('只能修改或删除尚未开始的排队任务')
            for update in value.updates:
                row = db.get(Entity, update.id)
                if row.version != update.version:
                    raise ValueError('排队任务已变化，请刷新')
                self.service.db.change(row, {**row.data, 'batch_size': update.batch_size})
            for id in value.delete_ids:
                self.service.db.change(db.get(Entity, id), status='cancelled')
                order.remove(id)
            if value.order is not None:
                if len(value.order) != len(set(value.order)) or set(value.order) != set(order):
                    raise ValueError('排序须完整包含剩余等待任务且不得重复')
                order = value.order
            self.service.db.change(state, {**state.data, 'order': order})
        return self.snapshot()

    def control(self, value):
        with self.service.lock, self.service.db.transaction() as db:
            state = self.state(db)
            self.service.db.change(state, {**state.data, 'paused': value.paused, 'blocked_reason': None})
        return self.snapshot()

    def current_data(self, id):
        with self.service.db.transaction() as db:
            row = db.get(Entity, id)
            if not row or row.kind != 'comfy_job':
                raise ValueError('视频生成任务不存在')
            return dump(row)

    def tick(self):
        if self.stop.is_set() or not self.config['enabled'] or not self.tick_lock.acquire(blocking=False):
            return
        try:
            if self.live_active():
                self.reset_gpu()
                return
            self._tick()
        except ComfyResponseError:
            # 响应损坏不证明远端未执行；保留编号继续只读对账，不重发或重启模型。
            self.health.update(connected=False, error='ComfyUI响应格式异常，保留当前任务并继续对账；请检查服务')
            self.reset_gpu()
        except httpx.HTTPError:
            if self.live_active():
                self.reset_gpu()
                return
            self.health.update(connected=False, error='ComfyUI连接失败，保留当前任务并继续对账')
            with self.service.db.transaction() as db:
                current = next((dump(r) for r in self.service.db.list(db, 'comfy_job')
                                if r.status == 'recovering'), None)
            if current and current.get('recovery', {}).get('stage') in ('restarting', 'restart_pending'):
                if time.time()-current['recovery'].get('restart_at', 0) > self.config['restart_timeout_seconds']:
                    self.pause('ComfyUI重启超时，队列暂停，请检查后恢复')
            elif current and not self.snapshot()['paused']:
                recovery = current['recovery']
                if time.time()-recovery['started_at'] > self.config['interrupt_grace_seconds']:
                    ownership = recovery.get('last_queue')
                    if ownership and ownership['running'] == [current['prompt_id']] and not ownership['pending']:
                        self.restart_process(current, recovery)
                    else:
                        self.pause('ComfyUI接口无响应且无法确认独占任务，已暂停自动重启，请检查后恢复')
        finally:
            self.tick_lock.release()

    def _tick(self):
        with self.service.lock, self.service.db.transaction() as db:
            if self.service.active(db):
                self.reset_gpu()
                return
            state = self.state(db)
            jobs = self.service.db.list(db, 'comfy_job')
            active = next((r for r in jobs if r.status in ACTIVE), None)
            if active:
                job = dump(active)
            else:
                if state.data['paused'] or not state.data['order'] or self.service.active(db):
                    self.reset_gpu()
                    return
                waiting_id = state.data['order'][0]
                row = db.get(Entity, waiting_id)
                if not row or row.status != 'queued':
                    self.service.db.change(state, {**state.data, 'order': state.data['order'][1:]})
                    return
                job = dump(row)
                self.service.db.event(db, 'comfy.preparing', {'job_id': row.id, 'card_id': row.parent}, task_id=row.id)
        if not active:
            remote = self.remote.queue()
            # 等待用户Web队列完全空闲；本地等待项仍可编辑，不预灌远端队列。
            if remote['queue_running'] or remote['queue_pending']:
                self.health['error'] = '等待ComfyUI已有任务结束'
                return
            with self.service.lock, self.service.db.transaction() as db:
                state = self.state(db)
                row = db.get(Entity, job['id'])
                if (state.data['paused'] or row.status != 'queued' or self.service.active(db)
                        or state.data['order'][:1] != [row.id] or row.version != job['version']):
                    return
                try:
                    card, _ = self.validate_card(db, row.parent, prompt_version_id=row.data.get('prompt_version_id'))
                    prompt = variants.selected(self.planning, db, card, row.data.get('prompt_version_id'))
                    if (card.data['script_revision'] != row.data['script_revision']
                            or prompt['revision'] != row.data.get('prompt_revision', 1)):
                        raise ValueError('排队期间剧本已修订，请重新加入队列')
                except ValueError as exc:
                    self.service.db.change(row, {**row.data, 'error': str(exc)}, 'failed')
                    self.service.db.change(state, {**state.data, 'order': [x for x in state.data['order'] if x != row.id]})
                    return
                # 等待期间允许换图；文字修订仍须重新入队，开始后冻结整组生产图片。
                snapshot = {**row.data['snapshot'], 'references': copy.deepcopy(card.data['references'])}
                self.service.db.change(row, {**row.data, 'snapshot': snapshot}, 'preparing')
                self.service.db.change(state, {**state.data, 'order': [x for x in state.data['order'] if x != row.id]})
                job = dump(row)
        if job['status'] == 'preparing':
            self.prepare(job)
        elif job['status'] in ('submitting', 'unknown', 'running'):
            self.watch(job)
        elif job['status'] == 'recovering':
            self.recover(job)
        elif job['status'] in ('collecting', 'download_failed'):
            if job['status'] == 'collecting':
                self.collect(job)

    def prepare(self, job):
        if self.live_active():
            return
        try:
            uploaded = job.get('uploaded_frames')
            if not uploaded:
                script, refs = job['snapshot']['script'], job['snapshot']['references']
                uploaded = []
                for side in ('start', 'end'):
                    ref = next(p['reference'] for p in refs if p['id'] == script[side])
                    with self.service.store.get(ref['key']) as source:
                        uploaded.append(self.remote.upload(source, ref['checksum']+'.png'))
                self.change(job['id'], uploaded_frames=uploaded)
            # 此处建立当前版本导入批次，生成锁防止后续改写原规则。
            with self.service.lock:
                if self.live_active():
                    return
                imported = job.get('import_batch') or self.planning.import_batch(job['parent'], 'comfy:'+job['id'], prompt_version_id=job.get('prompt_version_id'))
            with self.service.lock, self.service.db.transaction() as db:
                if self.stop.is_set():
                    return
                batch = db.get(Entity, imported['batch_id'])
                script = job['snapshot']['script']
                references = {side: next(p['reference'] for p in job['snapshot']['references']
                              if p['id'] == script[side]) for side in ('start', 'end')}
                if not batch.data.get('comfy_job_id'):
                    self.service.db.change(batch, {**batch.data, 'comfy_job_id': job['id'],
                        'generation_reference_snapshots': references})
            self.change(job['id'], import_batch=imported)
            self.submit_next({**job, 'uploaded_frames': uploaded, 'import_batch': imported})
        except Exception:
            if not self.stop.is_set() and not self.live_active():
                self.change(job['id'], 'failed', error='生成准备失败，请检查参考图、工作流、场景和服务连接')

    def submit_next(self, job):
        if self.stop.is_set() or self.live_active():
            return
        prompt = render_workflow(job['template'], job['snapshot']['script'], *job['uploaded_frames'])
        noise_seeds = {id: node['inputs']['noise_seed'] for id, node in prompt.items()
                       if node['class_type'] == 'RandomNoise'}
        prompt_id = str(uuid.uuid4())
        # 先提交本地事务，后执行POST。响应丢失时使用预存UUID对账，不重发。
        with self.service.lock:
            if self.live_active():
                return
            self.change(job['id'], 'submitting', prompt_id=prompt_id, submitted_at=time.time(),
                        attempt=job['attempt']+1, history_missing_since=None, noise_seeds=noise_seeds)
        if self.stop.is_set():
            return
        try:
            result = self.remote.submit(prompt, prompt_id)
            if result.get('prompt_id') != prompt_id:
                raise ValueError('ComfyUI未返回预分配任务编号')
            self.change(job['id'], 'running', error=None)
        except httpx.HTTPError as exc:
            if getattr(getattr(exc, 'response', None), 'status_code', 0) == 400:
                self.change(job['id'], 'failed', error='ComfyUI拒绝工作流，请检查节点参数与模型文件')
            else:
                self.change(job['id'], 'unknown', error='提交结果未知，保留远端编号并对账，禁止自动重复提交')
        except Exception:
            self.change(job['id'], 'unknown', error='远端提交回执异常，须按已记录编号核对')

    def watch(self, job):
        remote = self.remote.queue()
        self.last_remote_queue = {'running': [r[1] for r in remote['queue_running']],
                                  'pending': [r[1] for r in remote['queue_pending']], 'time': time.time()}
        self.health.update(connected=True, error=None)
        running = any(r[1] == job['prompt_id'] for r in remote['queue_running'])
        pending = any(r[1] == job['prompt_id'] for r in remote['queue_pending'])
        with self.gpu_lock:
            target = (job['id'], job['prompt_id']) if running else None
            if self.running_target != target:
                self.gpu.reset()
                self.running_target = target
        # 无后台线程的隔离测试也可主动执行一次采样。
        evidence = None
        sample = self.health.get('gpu')
        if not self.monitor_thread:
            sample = sample_gpu(self.config['gpu_index'])
            self.health['gpu'] = sample
            evidence = self.gpu.observe(time.monotonic(), sample, running)
        history = self.remote.history(job['prompt_id'])
        # 独立监控线程可能已将任务转入恢复，不覆盖它的故障状态。
        if self.current_data(job['id'])['status'] == 'recovering':
            return
        if history:
            status = history.get('status', {})
            messages = history.get('status', {}).get('messages', [])
            if status.get('status_str') == 'error':
                import json
                message = json.dumps(messages).lower()
                oom = any(s in message for s in ('outofmemory', 'out of memory', 'cuda_error_out_of_memory'))
                if oom:
                    self.begin_recovery(job, {'reason': 'remote_out_of_memory', 'gpu': sample}, suspected=False)
                else:
                    self.finish(job, 'failed', 'ComfyUI执行失败，已保留远端任务编号')
                return
            if status.get('completed'):
                self.reset_gpu()
                self.change(job['id'], 'collecting', output_history=history.get('outputs', {}))
                return
        if evidence:
            self.begin_recovery(job, evidence, suspected=True)
        elif time.time() - job['submitted_at'] > self.config['task_timeout_seconds']:
            self.begin_recovery(job, {'reason': 'task_timeout', 'gpu': sample}, suspected=False, timeout=True)
        elif not running and not pending and not history:
            # 历史清理/服务重启/提交响应丢失均可能，不能当作从未生成而自动重发。
            self.change(job['id'], 'unknown', error='远端队列及历史暂未找到该任务，需要人工核对；不会自动重发')

    def begin_recovery(self, job, evidence, suspected, timeout=False):
        with self.service.lock:
            if self.live_active():
                self.reset_gpu()
                return
            self._begin_recovery(job, evidence, suspected, timeout)

    def _begin_recovery(self, job, evidence, suspected, timeout=False):
        self.reset_gpu()
        code = 'timeout' if timeout else ('suspected_oom' if suspected else 'confirmed_oom')
        self.change(job['id'], 'recovering', oom=None if timeout else {'kind': code, **evidence},
                    recovery={'stage': 'cancel', 'started_at': time.time(), 'kind': code,
                              'last_queue': copy.deepcopy(self.last_remote_queue)}, error=code)
        with self.service.lock, self.service.db.transaction() as db:
            if not self.stop.is_set():
                self.service.db.event(db, 'comfy.'+code, {'job_id': job['id'], 'prompt_id': job['prompt_id'],
                    'evidence': evidence, 'batch_size': job['batch_size'], 'finished': job['finished']}, task_id=job['id'])

    def recover(self, job):
        if self.live_active():
            return
        recovery = job['recovery']
        state = self.snapshot()
        if state['paused']:
            return
        remote = self.remote.queue()
        owned = job['prompt_id']
        running_ids = [r[1] for r in remote['queue_running']]
        pending_ids = [r[1] for r in remote['queue_pending']]
        if recovery['stage'] == 'cancel':
            if owned not in running_ids and owned not in pending_ids:
                self.finish_oom(job)
                return
            try:
                with self.service.lock:
                    if self.live_active():
                        return
                    self.remote.cancel(owned)
            except Exception:
                pass
            self.change(job['id'], recovery={**recovery, 'stage': 'wait', 'cancelled_at': time.time()})
            return
        if recovery['stage'] == 'wait':
            if owned not in running_ids and owned not in pending_ids:
                self.finish_oom(job)
                return
            if time.time()-recovery['cancelled_at'] < self.config['interrupt_grace_seconds']:
                return
            if set(running_ids+pending_ids) - {owned}:
                self.pause('ComfyUI存在其他任务，不能自动重启；请处理后恢复队列')
                return
            self.restart_process(job, recovery)
            return
        if recovery['stage'] in ('restart_pending', 'restarting'):
            if not running_ids and not pending_ids:
                # queue已成功响应说明启动就绪；重置GPU异常窗口后再处理下个剧本。
                self.remote.request('GET', '/system_stats')
                self.finish_oom(job)
            elif time.time()-recovery.get('restart_at', 0) > self.config['restart_timeout_seconds']:
                self.pause('ComfyUI重启后未恢复空闲，请检查后继续')

    def restart_process(self, job, recovery):
        with self.service.lock:
            if self.live_active():
                return
            self._restart_process(job, recovery)

    def _restart_process(self, job, recovery):
        # 先记录重启意图，进程重启失败不会无限反复杀进程。
        self.change(job['id'], recovery={**recovery, 'stage': 'restart_pending', 'restart_at': time.time()})
        try:
            result = self.recovery.restart()
            self.change(job['id'], recovery={**recovery, 'stage': 'restarting',
                        'restart_at': time.time(), **result})
        except Exception:
            self.pause('ComfyUI自动重启失败或进程身份不匹配，请检查后恢复当前任务')

    def finish_oom(self, job):
        self.reset_gpu()
        self.finish(job, 'failed' if job['recovery']['kind'] == 'timeout' else 'oom',
                    '当前剧本剩余运行已跳过；异常证据已记录')

    def finish(self, job, status, error=None):
        self.reset_gpu()
        self.change(job['id'], status, error=error, completed_at=time.time())

    def collect(self, job):
        if self.live_active():
            return
        try:
            output = job['output_history'].get(job['template']['output_node'], {})
            files = [f for key in ('gifs', 'videos', 'images') for f in output.get(key, [])
                     if Path(f.get('filename', '')).suffix.lower() in ('.mp4', '.webm', '.mkv', '.mov')]
            if not files:
                raise ValueError('二采节点未提供成品视频')
            assets = list(job['asset_ids'])
            for file in files:
                safe_file(file)
                item_id = hashlib.sha256((job['id']+':'+job['prompt_id']+':'+safe_file(file)).encode()).hexdigest()
                with self.remote.download(file, self.service.config['imports']['max_file_mb'] * 1024**2) as stream:
                    if self.stop.is_set():
                        return
                    with self.service.lock:
                        if self.stop.is_set() or self.live_active():
                            return
                        asset = self.service.import_item(job['import_batch']['batch_id'], item_id, stream, file['filename'])
                if asset['status'] == 'failed':
                    raise ValueError('成品媒体检查失败')
                if item_id not in assets:
                    assets.append(item_id)
                self.change(job['id'], asset_ids=assets)
            finished = job['finished'] + 1
            results = [*job['results'], {'prompt_id': job['prompt_id'], 'index': finished,
                       'files': files, 'noise_seeds': job.get('noise_seeds', {})}]
            if finished >= job['batch_size']:
                self.reset_gpu()
                self.change(job['id'], 'completed', finished=finished, results=results,
                            output_history={}, error=None, completed_at=time.time())
            else:
                self.change(job['id'], 'preparing', finished=finished, results=results, output_history={})
                self.submit_next({**job, 'finished': finished, 'results': results, 'asset_ids': assets})
        except Exception:
            # 下载和导入可独立重试，不重新运行模型，也不丢弃已经回收的结果。
            self.change(job['id'], 'download_failed', error='视频下载或导入失败，可重试回收；不会重新生成')

    def retry_download(self, id):
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, id)
            if not row or row.kind != 'comfy_job' or row.status != 'download_failed':
                raise ValueError('仅允许重试回收失败的任务')
            self.service.db.change(row, {**row.data, 'error': None}, 'collecting')
        return self.snapshot()

    def skip_unknown(self, id):
        """仅人工核对后释放丢失的远端结果；不删除或中断任何其他任务。"""
        with self.tick_lock:
            job = self.current_data(id)
            if job['kind'] != 'comfy_job' or job['status'] != 'unknown':
                raise ValueError('只能人工跳过远端结果未知的任务')
            remote = self.remote.queue()
            if any(r[1] == job['prompt_id'] for r in remote['queue_running']+remote['queue_pending']):
                raise ValueError('该任务仍在ComfyUI队列，不能作为未知结果跳过')
            if self.remote.history(job['prompt_id']):
                raise ValueError('该任务已有历史结果，请等待自动回收')
            self.finish(job, 'failed', '人工确认跳过未知结果；未自动重发')
        return self.snapshot()


def router(queue):
    api = APIRouter(prefix='/api/comfyui')

    @api.get('/queue')
    def status():
        return queue.snapshot()

    @api.get('/preflight')
    def preflight():
        try:
            return queue.preflight()
        except Exception as exc:
            # 不回显HTTP完整正文或工作流历史媒体/凭据。
            raise ValueError('ComfyUI连接或工作流预检失败，请检查配置和节点') from exc

    @api.post('/cards/{id}/generate')
    def enqueue(id: str, value: Enqueue, idempotency_key: str | None = Header(default=None)):
        return queue.enqueue(id, value, idempotency_key)

    @api.put('/queue')
    def edit(value: QueueEdit):
        return queue.edit(value)

    @api.put('/queue/control')
    def control(value: QueueControl):
        return queue.control(value)

    @api.post('/jobs/{id}/retry-download')
    def retry(id: str):
        return queue.retry_download(id)

    @api.post('/jobs/{id}/skip-unknown')
    def skip(id: str):
        return queue.skip_unknown(id)

    return api
