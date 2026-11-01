"""普通/强制批量素材更新的持久化串行队列；复用既有媒体线程。"""
import copy
import time

from sqlalchemy import select, func
from sqlalchemy.orm import aliased

from .database import Entity, Receipt, dump

ACTIVE = ('queued', 'running', 'cancelling')
STATUSES = (*ACTIVE, 'completed', 'failed', 'cancelled', 'skipped')


def public_job(job):
    value = dump(job)
    value.pop('media_before', None)
    return value


def media_field(key):
    return key.startswith(('color_', 'media_', 'lip_cache_', 'process_')) or key in (
        'proxy', 'variants', 'width', 'height', 'fps', 'duration', 'frame_count',
        'enabled', 'restore_enabled', 'asset_check', 'error')


def active_jobs(db, statuses=ACTIVE):
    return list(db.scalars(select(Entity).where(Entity.kind == 'asset_update_job', Entity.status.in_(statuses))
                           .order_by(Entity.created, Entity.id)))


class AssetUpdates:
    def __init__(self, service):
        self.service = service
        self.stops = set()

    def initialize(self):
        with self.service.lock, self.service.db.transaction() as db:
            for job in active_jobs(db, ('cancelling',)):
                self._finish_cancel(db, job)
            for job in active_jobs(db, ('running',)):
                self.service.db.change(job, {**job.data, 'error': '服务重启中断了本次更新，请核对素材结果后重新提交',
                    'finished_at': time.time()}, 'failed')

    def submit(self, rows, force, key, request):
        if not key or len(key) > 128:
            raise ValueError('提交统一更新队列须提供有效幂等键')
        service = self.service
        with service.lock, service.db.transaction() as db:
            receipt = db.scalar(select(Receipt).where(Receipt.scope == 'asset_updates', Receipt.key == key))
            if receipt:
                if receipt.result['request'] != request:
                    raise ValueError('同一幂等键不能提交不同更新范围')
                return copy.deepcopy(receipt.result['response'])
            service.unlocked(db)
            occupied = {j.data['asset_id']: j for j in active_jobs(db)}
            rows = list({a['id']: a for a in rows}.values())
            new_rows = [a for a in rows if a['id'] not in occupied]
            batch = (service.db.add(db, 'asset_update_batch', {'force': force, 'total': len(new_rows),
                'request_key': key}, 'accepted') if new_rows else None)
            accepted, skipped = [], []
            for asset in rows:
                if asset['id'] in occupied:
                    existing = occupied[asset['id']]
                    skipped.append({'id': asset['id'], 'job_id': existing.id,
                                    'reason': '已在统一更新队列中，本次未新增任务'})
                    continue
                avatar = db.get(Entity, asset.get('avatar_id')) if asset.get('avatar_id') else None
                scene = db.get(Entity, asset.get('scene_id')) if asset.get('scene_id') else None
                service.db.add(db, 'asset_update_job', {'asset_id': asset['id'], 'name': asset.get('name') or asset.get('filename') or '未命名视频',
                    'avatar_id': asset.get('avatar_id'), 'scene_id': asset.get('scene_id', ''),
                    'avatar_name': avatar.data.get('name', '') if avatar else '',
                    'scene_name': scene.data.get('name', '') if scene else '历史待整理',
                    'force': force, 'stage': 'queued', 'error': '', 'finished_at': None}, 'queued', batch.id)
                accepted.append(asset['id'])
            existing_batch = occupied[skipped[0]['id']].parent if skipped else ''
            response = {'batch_id': batch.id if batch else existing_batch, 'total': len(accepted),
                        'requested_total': len(rows), 'processed': accepted, 'failed': [], 'skipped': skipped,
                        'queued': True}
            db.add(Receipt(scope='asset_updates', key=key, result={'request': copy.deepcopy(request), 'response': response}))
            service.material_wake.set()
            return response

    @staticmethod
    def stage(data):
        if data.get('media_current_stage') and data.get('color_building'):
            return data['media_current_stage']
        if (data.get('process_check_pending') and data.get('media_state') == 'ready'
                and not any(data.get(k) for k in ('color_building', 'color_pending', 'color_media_pending'))):
            return 'check'
        steps = data.get('media_steps') or {}
        processing = [key for key, value in steps.items() if value.get('state') == 'processing']
        if processing:
            return processing[-1]
        if data.get('color_building') or data.get('color_pending'):
            return 'white_balance'
        return {'transcoding': 'transcode', 'caching': 'lip_cache'}.get(data.get('media_state'),
            'check' if data.get('process_check_pending') and data.get('media_state') == 'ready' else 'queued')

    def reconcile(self, asset_id=None):
        service = self.service
        with service.lock, service.db.transaction() as db:
            for job in active_jobs(db, ('running',)):
                if job.status != 'running' or (asset_id and job.data['asset_id'] != asset_id):
                    continue
                if job.data.get('dispatching'):
                    continue
                asset = db.get(Entity, job.data['asset_id'])
                data = asset.data if asset and asset.status != 'removed' else {}
                error = ('视频已移除' if not data else data.get('media_error') or data.get('lip_cache_error') or
                    ('媒体处理失败：' + str(data.get('media_failure_stage')) if data.get('media_failure_stage') else '') or
                    ('白平衡需要复查' if (data.get('color_analysis') or {}).get('state') == 'review' else ''))
                pending = bool(data.get('color_building') or data.get('color_pending') or data.get('color_media_pending')
                    or data.get('process_check_pending') or data.get('media_state') in ('queued', 'transcoding', 'caching'))
                if error and (not pending or data.get('media_state') == 'failed') and not data.get('color_building'):
                    service.db.change(job, {**job.data, 'stage': data.get('media_failure_stage') or job.data.get('stage'),
                        'error': str(error)[:300], 'finished_at': time.time()}, 'failed')
                elif not pending:
                    passed = (data.get('asset_check') or {}).get('state') == 'passed' and asset.status == 'available'
                    service.db.change(job, {**job.data, 'stage': 'done', 'error': '' if passed else data.get('error') or '检查未通过',
                        'finished_at': time.time()}, 'completed' if passed else 'failed')
                else:
                    stage = 'waiting_live' if service.active(db) else self.stage(data)
                    if stage != job.data.get('stage'):
                        service.db.change(job, {**job.data, 'stage': stage})

    def dispatch_next(self):
        service = self.service
        self.reconcile()
        with service.lock, service.db.transaction() as db:
            control = db.get(Entity, 'asset_update_control')
            if (service.closed or service.active(db) or service.test_active or service.preview_active
                    or (control and control.data.get('paused'))):
                return
            jobs = active_jobs(db)
            # cancelling尚未确认或CPU队列仍有任务时不派发；已交GPU线程的running任务不阻塞下一条CPU段。
            if any(j.status == 'cancelling' for j in jobs) or not service.pipeline.empty():
                return
            job = next((j for j in jobs if j.status == 'queued'), None)
            if not job:
                return
            asset = db.get(Entity, job.data['asset_id'])
            before = {'status': asset.status, 'data': {k: copy.deepcopy(v) for k, v in asset.data.items()
                if media_field(k)}} if asset else None
            self.stops.discard(job.data['asset_id'])
            if asset:
                service.db.change(asset, {**asset.data, 'asset_update_cancelled': False})
            service.db.change(job, {**job.data, 'media_before': before,
                'started_at': time.time(), 'stage': 'dispatching', 'dispatching': True}, 'running')
            id, asset_id, force = job.id, job.data['asset_id'], job.data['force']
        try:
            service.process_asset(asset_id, force=force)
        except Exception as exc:
            with service.lock, service.db.transaction() as db:
                job = db.get(Entity, id)
                if job.status == 'cancelling':
                    self._finish_cancel(db, job)
                else:
                    service.db.change(job, {**job.data, 'dispatching': False, 'error': str(exc)[:300], 'finished_at': time.time()}, 'failed')
        else:
            with service.lock, service.db.transaction() as db:
                job = db.get(Entity, id)
                service.db.change(job, {**job.data, 'dispatching': False})
            self.reconcile(asset_id)
            if self.cancelled(asset_id) and service.pipeline.empty():
                self.finish_cancel(asset_id)
        return True

    def cancelled(self, asset_id):
        return asset_id in self.stops

    def checkpoint(self, asset_id):
        if self.cancelled(asset_id):
            raise InterruptedError('用户已请求停止更新')

    def published(self, db, asset_id):
        for job in active_jobs(db, ('running', 'cancelling')):
            if job.data['asset_id'] == asset_id:
                self.service.db.change(job, {**job.data, 'media_published': True})

    def finish_idle_cancellations(self):
        # 只由空闲媒体线程调用；此时没有正在执行的阶段（含GPU口型任务）。
        with self.service.lock, self.service.db.transaction() as db:
            if self.service.active(db) or not self.service.pipeline.empty() or self.service.gpu_busy():
                return
            for job in active_jobs(db, ('cancelling',)):
                if not job.data.get('dispatching'):
                    self._finish_cancel(db, job)

    def _finish_cancel(self, db, job):
        service = self.service
        asset = db.get(Entity, job.data['asset_id'])
        before = job.data.get('media_before') or {}
        if asset and asset.status != 'removed':
            generation = asset.data.get('color_generation', 0) + 1
            published = job.data.get('media_published')
            data = (dict(asset.data) if published else
                    {k: v for k, v in asset.data.items() if not media_field(k)})
            if not published:
                data.update(before.get('data', {}))
            ready = data.get('proxy') and data.get('media_state') == 'ready'
            data.update(color_generation=generation, color_building=False, color_pending=False,
                color_media_pending=False, process_check_pending=False, process_force_pending=False,
                asset_update_cancelled=True, media_current_stage=None)
            if not ready:
                data.update(enabled=False, media_state='failed', media_error='更新已停止，可重新处理',
                            error='更新已停止，可重新处理')
            if published:
                data.update(enabled=False, error='媒体已完成，检查已停止，可重新处理')
            service.db.change(asset, data, 'unchecked' if published else
                              before.get('status', asset.status) if ready else 'failed')
        service.db.change(job, {**job.data, 'stage': 'cancelled', 'dispatching': False,
            'finished_at': time.time(), 'error': '已停止；已发布结果保留，未发布结果不再采用'}, 'cancelled')
        self.stops.discard(job.data['asset_id'])

    def finish_cancel(self, asset_id):
        with self.service.lock, self.service.db.transaction() as db:
            if self.service.active(db):
                return False
            for job in active_jobs(db, ('cancelling',)):
                if job.data['asset_id'] == asset_id:
                    self._finish_cancel(db, job)
                    return True
        return False

    def control(self, action, ids=None, all_jobs=False):
        if action not in ('pause', 'resume', 'stop') or type(all_jobs) is not bool:
            raise ValueError('队列操作参数非法')
        if ids is not None and (not isinstance(ids, list) or len(ids) > 1000
                or any(not isinstance(id, str) or not id for id in ids)):
            raise ValueError('请选择有效任务，单次最多1000条')
        if action == 'stop' and not all_jobs and not ids:
            raise ValueError('停止任务必须选择任务或明确停止全部')
        service = self.service
        with service.lock, service.db.transaction() as db:
            control = db.get(Entity, 'asset_update_control')
            if control is None:
                control = service.db.add(db, 'asset_update_control', {'paused': False}, id='asset_update_control')
            if action in ('pause', 'resume') or all_jobs:
                service.db.change(control, {'paused': action != 'resume'})
            changed = []
            if action == 'stop':
                for job in active_jobs(db):
                    if not all_jobs and job.id not in ids:
                        continue
                    changed.append(job.id)
                    if job.status == 'queued':
                        service.db.change(job, {**job.data, 'stage': 'cancelled', 'finished_at': time.time(),
                            'error': '开始前已停止'}, 'cancelled')
                    else:
                        self.stops.add(job.data['asset_id'])
                        service.db.change(job, {**job.data, 'cancel_requested_at': time.time()}, 'cancelling')
            service.db.event(db, 'asset.update_queue_control', {'action': action, 'all': all_jobs, 'job_ids': changed})
            service.material_wake.set()
            return {'ok': True, 'changed': changed, 'paused': control.data.get('paused', False)}

    def fail(self, asset_id, error):
        service = self.service
        with service.lock, service.db.transaction() as db:
            if service.active(db):
                return
            for job in active_jobs(db, ('running',)):
                if job.status == 'running' and job.data['asset_id'] == asset_id:
                    service.db.change(job, {**job.data, 'error': str(error)[:300], 'finished_at': time.time()}, 'failed')

    def snapshot(self, request_key=''):
        self.reconcile()
        service = self.service
        with service.db.transaction() as db:
            job_row = aliased(Entity)
            recent = list(db.scalars(select(Entity).where(Entity.kind == 'asset_update_batch')
                          .where(Entity.id.in_(select(job_row.parent).where(job_row.kind == 'asset_update_job',
                                                                          job_row.status != 'skipped')))
                          .order_by(Entity.created.desc(), Entity.id.desc()).limit(10)))
            grouped = {}
            if recent:
                grouped = {(parent, status): count for parent, status, count in db.execute(
                    select(Entity.parent, Entity.status, func.count()).where(Entity.kind == 'asset_update_job',
                        Entity.parent.in_([b.id for b in recent])).group_by(Entity.parent, Entity.status))}
            batches = []
            for batch in recent:
                counts = {status: grouped.get((batch.id, status), 0) for status in STATUSES}
                total = sum(counts[s] for s in STATUSES if s != 'skipped')
                if not total:
                    continue
                status = ('cancelling' if counts['cancelling'] else 'running' if counts['running'] else
                    'queued' if counts['queued'] else 'failed' if counts['failed'] else
                    'cancelled' if counts['cancelled'] else 'completed')
                batches.append({**dump(batch), 'status': status, 'counts': counts,
                                'total': total, 'done': sum(counts[s] for s in ('completed', 'failed', 'cancelled'))})
            totals = dict(db.execute(select(Entity.status, func.count()).where(Entity.kind == 'asset_update_job')
                          .group_by(Entity.status)).all())
            counts = {status: totals.get(status, 0) for status in STATUSES}
            counts['skipped'] = 0
            active = [public_job(j) for j in active_jobs(db)]
            history = [public_job(j) for j in db.scalars(select(Entity).where(Entity.kind == 'asset_update_job',
                Entity.status.in_(('completed', 'failed', 'cancelled'))).order_by(Entity.updated.desc(), Entity.id.desc()).limit(100))]
            control = db.get(Entity, 'asset_update_control')
            paused = bool(control and control.data.get('paused'))
            live = bool(service.active(db))
            reason = ('队列已暂停，点击继续后派发等待任务' if paused else '直播期间暂停派发，结束会话后继续' if live else '编排测试占用，退出后继续' if service.test_active
                      else '音色试听占用，结束后继续' if service.preview_active else '')
            receipt = db.scalar(select(Receipt).where(Receipt.scope == 'asset_updates', Receipt.key == request_key)) if request_key else None
            return {'counts': counts, 'items': active + history, 'batches': batches, 'paused': paused,
                    'control_supported': True, 'receipt': receipt.result['response'] if receipt else None,
                    'waiting_live': live, 'pause_reason': reason}
