"""素材缓存登记与引用释放；仅管理本数据库明确登记的服务端引用。"""
import hashlib
import time

from sqlalchemy import select

from .adapters import LocalLipSync
from .database import Entity, uid


def evidence(result):
    return {'lip_cache_cached': result.get('cached'), 'lip_cache_rebuilt': result.get('rebuilt'),
            'lip_cache_generation': result.get('cache_generation')}


class LipCache:
    def __init__(self, service):
        self.service = service
        self.next_cleanup = 0

    def prepare(self, client, video, asset_id, resolution, proxy, lip_data, force=False):
        service = self.service
        endpoint = lip_data.get('endpoint', '').strip().rstrip('/')
        with service.lock, service.db.transaction() as db:
            owner = db.get(Entity, 'lip_cache_owner')
            if owner is None:
                owner = service.db.add(db, 'lip_cache_owner', {'owner_id': uid()}, id='lip_cache_owner')
            reference = hashlib.sha256(f'{asset_id}:{resolution}:{proxy["key"]}:{endpoint}'.encode()).hexdigest()
            binding_id = reference[:32]
            binding = db.get(Entity, binding_id)
            data = {'asset_id': asset_id, 'resolution': resolution, 'proxy_key': proxy['key'],
                    'endpoint': endpoint, 'key_ref': lip_data.get('key_ref'),
                    'owner_id': owner.data['owner_id'], 'reference_id': reference}
            if binding is None:
                binding = service.db.add(db, 'lip_cache_binding', data, 'preparing', id=binding_id)
            else:
                service.db.change(binding, {**binding.data, **data}, 'preparing')
            old_generation = binding.data.get('cache_generation')
            old_key = binding.data.get('key')
            if not old_generation:
                asset = db.get(Entity, asset_id)
                previous = ((asset.data.get('variants') or {}).get(resolution) or asset.data) if asset else {}
                old_generation, old_key = previous.get('lip_cache_generation'), previous.get('lip_cache_key')
            client.cache_reference = {k: data[k] for k in ('owner_id', 'reference_id')}
        try:
            # 普通调用保留旧方法签名；测试替身及旧服务继续兼容。
            result = client.prepare_avatar(video, force=True) if force else client.prepare_avatar(video)
            if (force and old_generation and old_key == result.get('key')
                    and result.get('cache_generation') == old_generation):
                raise ValueError('口型服务强制重建后仍返回旧缓存代次')
            with service.lock, service.db.transaction() as db:
                binding = db.get(Entity, binding_id)
                if (binding.data.get('registered') is True and binding.data.get('key')
                        and binding.data['key'] != result.get('key')):
                    # 相同代理因服务算法/参数升级换key，也不能覆盖丢失旧缓存释放记录。
                    service.db.add(db, 'lip_cache_binding', {**binding.data, 'retired': True,
                        'retry_at': 0}, 'bound')
                service.db.change(binding, {**binding.data, 'key': result.get('key'),
                    'cache_generation': result.get('cache_generation'),
                    'registered': result.get('_reference_registered') is True,
                    'error': result.get('_reference_error'), 'release_result': None},
                    'unknown' if result.get('_reference_registration_pending')
                                 and not result.get('_reference_registered') else 'bound')
            return result
        except Exception as exc:
            with service.lock, service.db.transaction() as db:
                binding = db.get(Entity, binding_id)
                # 结果未知时不猜测注册成功，更不删除远端缓存。
                service.db.change(binding, {**binding.data, 'error': str(exc)[:300]}, 'unknown')
            raise

    def client(self, data):
        key = self.service.vault.get(data['key_ref']) if data.get('key_ref') else None
        return LocalLipSync(data['endpoint'], key)

    @staticmethod
    def references(db):
        """完整保守扫描；包含所有人物、变体、候选及历史任务快照。"""
        found = set()
        def scan(value):
            if isinstance(value, dict):
                if isinstance(value.get('key'), str) and value['key'].startswith('sha256/'):
                    found.add(value['key'])
                for child in value.values():
                    scan(child)
            elif isinstance(value, list):
                for child in value:
                    scan(child)
        for row in db.scalars(select(Entity)):
            if row.kind.startswith('lip_cache_') or (row.kind == 'asset' and row.status == 'removed'):
                continue
            scan(row.data)
        return found

    @staticmethod
    def cache_keys(db):
        found = set()
        def scan(value):
            if isinstance(value, dict):
                if isinstance(value.get('lip_cache_key'), str):
                    found.add(value['lip_cache_key'])
                for child in value.values():
                    scan(child)
            elif isinstance(value, list):
                for child in value:
                    scan(child)
        for row in db.scalars(select(Entity)):
            if not row.kind.startswith('lip_cache_') and not (row.kind == 'asset' and row.status == 'removed'):
                scan(row.data)
        return found

    @staticmethod
    def referenced(data, proxies, keys):
        return data.get('key') in keys if data.get('retired') else data.get('proxy_key') in proxies

    def snapshot(self):
        service = self.service
        with service.lock, service.db.transaction() as db:
            refs = self.references(db)
            keys = self.cache_keys(db)
            return [{'id': r.id, **r.data, 'status': r.status,
                     'locally_referenced': self.referenced(r.data, refs, keys)}
                    for r in service.db.list(db, 'lip_cache_binding')]

    def inventory(self):
        service = self.service
        with service.db.transaction() as db:
            lip = db.get(Entity, 'lip_sync')
            data = dict(lip.data)
        if service.simulation:
            return {'items': [], 'count': 0, 'complete': False, 'simulation': True}
        return self.client(data).avatar_inventory()

    def cleanup(self):
        """每轮至多释放一个引用；锁阻止业务引用在复核与远端释放之间变化。"""
        service = self.service
        if service.simulation:
            return {'status': 'simulation'}
        with service.lock:
            with service.db.transaction() as db:
                if (service.active(db) or service.test_active or service.preview_active
                        or not service.pipeline.empty() or service.gpu_busy()):
                    return {'status': 'busy'}
                assets = service.db.list(db, 'asset')
                if any(a.status != 'removed' and (a.data.get('color_building') or
                        a.data.get('media_state') in ('queued', 'transcoding', 'caching')) for a in assets):
                    return {'status': 'busy'}
                refs = self.references(db)
                keys = self.cache_keys(db)
                lip = db.get(Entity, 'lip_sync')
                current_endpoint = lip.data.get('endpoint', '').strip().rstrip('/')
                candidates = [r for r in service.db.list(db, 'lip_cache_binding')
                    if (r.status in ('unknown', 'conflict') or
                        (r.status in ('bound', 'release_pending') and r.data.get('registered') is True
                         and r.data.get('key') and r.data.get('cache_generation')))
                    and not self.referenced(r.data, refs, keys) and r.data.get('endpoint') == current_endpoint
                    and r.data.get('retry_at', 0) <= time.time()]
                if not candidates:
                    return {'status': 'idle'}
                binding = candidates[0]
                id, data, previous_status = binding.id, dict(binding.data), binding.status
                service.db.change(binding, {**data, 'retry_at': time.time() + 300}, 'release_pending')
            try:
                if previous_status in ('unknown', 'conflict'):
                    # 仅凭服务明确列出的本owner/reference恢复未知结果或过期代次。
                    inventory = self.client(data).avatar_inventory()
                    matches = [item for item in inventory['items'] if isinstance(item, dict)
                        and (previous_status != 'conflict' or item.get('key') == data.get('key'))
                        and LocalLipSync.avatar_has_reference(item, data['owner_id'], data['reference_id'])]
                    if len(matches) != 1 or not matches[0].get('key') or not matches[0].get('cache_generation'):
                        raise ValueError('缓存清单未唯一确认本平台引用，保留缓存待核对')
                    item = matches[0]
                    with service.db.transaction() as db:
                        binding = db.get(Entity, id)
                        service.db.change(binding, {**binding.data, 'key': item['key'],
                            'cache_generation': item['cache_generation'], 'registered': True,
                            'retry_at': 0, 'error': None}, 'bound')
                    return {'status': 'reference_recovered'}
                result = self.client(data).release_avatar(data['key'], data['cache_generation'],
                                                          data['owner_id'], data['reference_id'])
            except Exception as exc:
                result = {'status': 'failed', 'error': str(exc)[:300]}
            status = result['status']
            with service.db.transaction() as db:
                binding = db.get(Entity, id)
                # deferred仍需重试确认实际物理回收；共享保留表示本平台引用已解除。
                state = (previous_status if previous_status in ('unknown', 'conflict') else
                         'released' if status in ('deleted', 'not_found', 'retained_shared') else
                         'conflict' if status == 'conflict' else 'release_pending')
                service.db.change(binding, {**binding.data, 'release_result': result,
                    'error': result.get('error'), 'retry_at': time.time() + 300}, state)
                service.db.event(db, 'asset.cache_release', {'binding_id': id, 'key': data.get('key'), **result})
            return result

    def tick(self):
        if time.monotonic() >= self.next_cleanup:
            self.next_cleanup = time.monotonic() + 60
            self.cleanup()
