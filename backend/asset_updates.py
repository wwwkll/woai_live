"""普通/强制批量素材更新的持久化串行队列；复用既有媒体线程。"""
import copy
import time

from sqlalchemy import select, func

from .database import Entity, Receipt, dump

ACTIVE = ('queued', 'running')
STATUSES = (*ACTIVE, 'completed', 'failed', 'skipped')


def active_jobs(db, statuses=ACTIVE):
    return list(db.scalars(select(Entity).where(Entity.kind == 'asset_update_job', Entity.status.in_(statuses))
                           .order_by(Entity.created, Entity.id)))


class AssetUpdates:
    def __init__(self, service):
        self.service = service

    def initialize(self):
        with self.service.lock, self.service.db.transaction() as db:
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
            batch = service.db.add(db, 'asset_update_batch', {'force': force, 'total': len(rows), 'request_key': key}, 'accepted')
            occupied = {j.data['asset_id'] for j in active_jobs(db)}
            accepted, skipped = [], []
            for asset in rows:
                duplicate = asset['id'] in occupied
                avatar = db.get(Entity, asset.get('avatar_id')) if asset.get('avatar_id') else None
                scene = db.get(Entity, asset.get('scene_id')) if asset.get('scene_id') else None
                service.db.add(db, 'asset_update_job', {'asset_id': asset['id'], 'name': asset.get('name') or asset.get('filename') or '未命名视频',
                    'avatar_id': asset.get('avatar_id'), 'scene_id': asset.get('scene_id', ''),
                    'avatar_name': avatar.data.get('name', '') if avatar else '',
                    'scene_name': scene.data.get('name', '') if scene else '历史待整理',
                    'force': force, 'stage': 'queued', 'error': '已在统一更新队列中，未重复提交' if duplicate else '',
                    'finished_at': time.time() if duplicate else None}, 'skipped' if duplicate else 'queued', batch.id)
                if duplicate:
                    skipped.append({'id': asset['id'], 'reason': '已在统一更新队列中'})
                else:
                    accepted.append(asset['id'])
                    occupied.add(asset['id'])
            response = {'batch_id': batch.id, 'total': len(rows), 'processed': accepted, 'failed': [], 'skipped': skipped,
                        'queued': True}
            db.add(Receipt(scope='asset_updates', key=key, result={'request': copy.deepcopy(request), 'response': response}))
            return response

    @staticmethod
    def stage(data):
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
                    service.db.change(job, {**job.data, 'error': str(error)[:300], 'finished_at': time.time()}, 'failed')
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
            if service.closed or service.active(db) or service.test_active or service.preview_active:
                return
            jobs = active_jobs(db)
            if any(j.status == 'running' for j in jobs):
                return
            job = next((j for j in jobs if j.status == 'queued'), None)
            if not job:
                return
            service.db.change(job, {**job.data, 'started_at': time.time(), 'stage': 'dispatching', 'dispatching': True}, 'running')
            id, asset_id, force = job.id, job.data['asset_id'], job.data['force']
        try:
            service.process_asset(asset_id, force=force)
        except Exception as exc:
            with service.lock, service.db.transaction() as db:
                job = db.get(Entity, id)
                service.db.change(job, {**job.data, 'dispatching': False, 'error': str(exc)[:300], 'finished_at': time.time()}, 'failed')
        else:
            with service.lock, service.db.transaction() as db:
                job = db.get(Entity, id)
                service.db.change(job, {**job.data, 'dispatching': False})
            self.reconcile(asset_id)
        return True

    def fail(self, asset_id, error):
        service = self.service
        with service.lock, service.db.transaction() as db:
            if service.active(db):
                return
            for job in active_jobs(db, ('running',)):
                if job.status == 'running' and job.data['asset_id'] == asset_id:
                    service.db.change(job, {**job.data, 'error': str(error)[:300], 'finished_at': time.time()}, 'failed')

    def snapshot(self):
        self.reconcile()
        service = self.service
        with service.db.transaction() as db:
            recent = list(db.scalars(select(Entity).where(Entity.kind == 'asset_update_batch')
                          .order_by(Entity.created.desc(), Entity.id.desc()).limit(10)))
            grouped = {}
            if recent:
                grouped = {(parent, status): count for parent, status, count in db.execute(
                    select(Entity.parent, Entity.status, func.count()).where(Entity.kind == 'asset_update_job',
                        Entity.parent.in_([b.id for b in recent])).group_by(Entity.parent, Entity.status))}
            batches = []
            for batch in recent:
                counts = {status: grouped.get((batch.id, status), 0) for status in STATUSES}
                status = 'running' if counts['running'] else 'queued' if counts['queued'] else 'failed' if counts['failed'] else 'completed'
                batches.append({**dump(batch), 'status': status, 'counts': counts,
                                'done': sum(counts[s] for s in ('completed', 'failed', 'skipped'))})
            totals = dict(db.execute(select(Entity.status, func.count()).where(Entity.kind == 'asset_update_job')
                          .group_by(Entity.status)).all())
            counts = {status: totals.get(status, 0) for status in STATUSES}
            active = [dump(j) for j in active_jobs(db)]
            history = [dump(j) for j in db.scalars(select(Entity).where(Entity.kind == 'asset_update_job',
                Entity.status.notin_(ACTIVE)).order_by(Entity.updated.desc(), Entity.id.desc()).limit(100))]
            live = bool(service.active(db))
            reason = ('直播期间暂停派发，结束会话后继续' if live else '编排测试占用，退出后继续' if service.test_active
                      else '音色试听占用，结束后继续' if service.preview_active else '')
            return {'counts': counts, 'items': active + history, 'batches': batches,
                    'waiting_live': live, 'pause_reason': reason}
