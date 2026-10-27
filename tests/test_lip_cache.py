"""强制重建协议、完整清单及本平台引用安全释放；全部使用隔离库/HTTP替身。"""
import io
import json

import httpx
import pytest

from backend.adapters import LocalLipSync
from backend.database import Entity
from test_core import client, seed, eventually
from test_asset_processing import stop_worker


def transport(monkeypatch, handler):
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda *a, **kw:
        original(*a, transport=httpx.MockTransport(handler), **kw))


@pytest.mark.parametrize('mode', ['supported', 'unsupported', 'ignored', 'missing_generation'])
def test_force_requires_capability_and_rebuild_evidence(monkeypatch, mode):
    calls = []
    def handle(request):
        calls.append(request)
        if request.url.path.endswith('/capabilities'):
            return httpx.Response(200, json={'avatar_prepare_force': mode != 'unsupported'})
        assert json.loads(request.content)['force'] is True
        result = {'ok': True, 'key': 'abc', 'cached': False, 'rebuilt': True, 'cache_generation': 'new'}
        if mode == 'ignored':
            result.update(cached=True, rebuilt=False)
        if mode == 'missing_generation':
            result.pop('cache_generation')
        return httpx.Response(200, json=result)
    transport(monkeypatch, handle)
    if mode == 'supported':
        assert LocalLipSync('http://lip').prepare_avatar('video', force=True)['rebuilt']
    else:
        with pytest.raises(ValueError):
            LocalLipSync('http://lip').prepare_avatar('video', force=True)
    if mode == 'unsupported':
        assert len(calls) == 1


def test_ordinary_prepare_preserves_old_payload(monkeypatch):
    def handle(request):
        assert json.loads(request.content) == {'video_path': 'video'}
        return httpx.Response(200, json={'ok': True, 'cached': True})
    transport(monkeypatch, handle)
    assert LocalLipSync('http://lip').prepare_avatar('video')['cached']


@pytest.mark.parametrize('detail', ['显存管理器不可用（http://127.0.0.1:8772）',
                                   'GPU lease timeout', 'avatar/render lock timeout'])
def test_prepare_503_preserves_actual_service_failure(monkeypatch, detail):
    transport(monkeypatch, lambda request: httpx.Response(503, json={'detail': detail}))
    with pytest.raises(ValueError) as error:
        LocalLipSync('http://lip').prepare_avatar('video')
    assert 'HTTP 503' in str(error.value) and detail in str(error.value)


@pytest.mark.parametrize('bad', [None, 'partial', 'count', 'cursor'])
def test_inventory_requires_complete_single_scan(monkeypatch, bad):
    def handle(request):
        if request.url.path.endswith('/capabilities'):
            return httpx.Response(200, json={'avatar_cache_inventory': True})
        assert not request.url.params
        page = {'items': [{'key': 'a'}, {'key': 'b'}], 'count': 2, 'complete': True,
                'next_cursor': None, 'total_bytes': 123, 'statistics_complete': False}
        if bad == 'partial': page['complete'] = False
        if bad == 'count': page['count'] = 3
        if bad == 'cursor': page['next_cursor'] = 'page2'
        return httpx.Response(200, json=page)
    transport(monkeypatch, handle)
    if bad:
        with pytest.raises(ValueError, match='不完整'):
            LocalLipSync('http://lip').avatar_inventory()
    else:
        result = LocalLipSync('http://lip').avatar_inventory()
        assert result['count'] == 2 and result['total_bytes'] == 123
        assert result['statistics_complete'] is False


def test_reference_registration_and_release_payload(monkeypatch):
    cache_key, generation = 'a' * 16, 'b' * 32
    def handle(request):
        if request.url.path.endswith('/capabilities'):
            return httpx.Response(200, json={'avatar_cache_inventory': True, 'avatar_cache_delete': True})
        if request.method == 'GET':
            return httpx.Response(200, json={'count': 1, 'complete': True, 'next_cursor': None,
                'items': [{'key': cache_key, 'cache_generation': generation,
                           'references': [['owner', 'reference']]}]})
        payload = json.loads(request.content)
        assert payload['owner_id'] == 'owner' and payload['reference_id'] == 'reference'
        if request.method == 'DELETE':
            assert payload['cache_generation'] == generation
            return httpx.Response(200, json={'ok': True, 'key': cache_key, 'status': 'deferred_in_use'})
        return httpx.Response(200, json={'ok': True, 'key': cache_key, 'cache_generation': generation})
    transport(monkeypatch, handle)
    lip = LocalLipSync('http://lip')
    lip.cache_reference = {'owner_id': 'owner', 'reference_id': 'reference'}
    assert lip.prepare_avatar('video')['_reference_registered']
    assert lip.release_avatar(cache_key, generation, 'owner', 'reference')['status'] == 'deferred_in_use'
    with pytest.raises(ValueError):
        lip.release_avatar('../anything', generation, 'owner', 'reference')


@pytest.mark.parametrize('problem', ['inventory_down', 'wrong_owner', 'wrong_generation'])
def test_unconfirmed_registration_keeps_successful_prepare_but_blocks_deletion(monkeypatch, problem):
    def handle(request):
        if request.url.path.endswith('/capabilities'):
            return httpx.Response(200, json={'avatar_cache_inventory': True, 'avatar_cache_delete': True})
        if request.method == 'POST':
            assert json.loads(request.content)['owner_id'] == 'owner'
            return httpx.Response(200, json={'ok': True, 'key': 'a' * 16, 'cache_generation': 'b' * 32})
        if problem == 'inventory_down':
            return httpx.Response(503)
        return httpx.Response(200, json={'count': 1, 'complete': True, 'next_cursor': None,
            'items': [{'key': 'a' * 16, 'cache_generation': 'c' * 32 if problem == 'wrong_generation' else 'b' * 32,
                       'references': [['other' if problem == 'wrong_owner' else 'owner', 'ref']]}]})
    transport(monkeypatch, handle)
    lip = LocalLipSync('http://lip')
    lip.cache_reference = {'owner_id': 'owner', 'reference_id': 'ref'}
    result = lip.prepare_avatar('video')
    assert result['ok'] and result['_reference_registration_pending']
    assert not result['_reference_registered'] and result['_reference_error']


@pytest.mark.parametrize('status', ['failed', 'conflict', 'deleted'])
def test_release_parses_service_200_status_and_failure_reason(monkeypatch, status):
    def handle(request):
        if request.method == 'GET':
            return httpx.Response(200, json={'avatar_cache_delete': True})
        return httpx.Response(200, json={'ok': status == 'deleted', 'status': status,
            'key': 'a' * 16, 'freed_bytes': 0, 'reason': 'disk busy'})
    transport(monkeypatch, handle)
    result = LocalLipSync('http://lip').release_avatar('a' * 16, 'b' * 32, 'owner', 'asset:123:proxy:v2')
    assert result['status'] == status
    if status == 'failed': assert result['error'] == 'disk busy'


def binding(client, monkeypatch, registered=True, force=False):
    service = client.service
    stop_worker(service)
    seed(client)
    service.simulation = False
    with service.db.transaction() as db:
        row = db.get(Entity, 'a')
        proxy = service.store.put(io.BytesIO(b'independent-cache-proxy'), 100)
        service.db.change(row, {**row.data, 'proxy': proxy, 'media_state': 'ready'})
        lip = db.get(Entity, 'lip_sync')
        service.db.change(lip, {**lip.data, 'endpoint': 'http://lip', 'provider': 'musetalk'})
    calls = []
    class Prepared:
        def prepare_avatar(self, video, **kw):
            calls.append(kw)
            return {'key': 'cache', 'cache_generation': 'generation', 'cached': not force,
                    'rebuilt': force, '_reference_registered': registered}
    service.lip_cache.prepare(Prepared(), 'video', 'a', '1080p', proxy,
                             {'endpoint': 'http://lip'}, force=force)
    return service, calls


def test_binding_force_persists_and_rejects_reused_generation(client, monkeypatch):
    service, calls = binding(client, monkeypatch, force=True)
    assert calls == [{'force': True}]
    row = service.lip_cache.snapshot()[0]
    assert row['registered'] and row['locally_referenced']
    class Same:
        def prepare_avatar(self, video, **kw):
            return {'key': 'cache', 'cache_generation': 'generation'}
    with pytest.raises(ValueError, match='旧缓存代次'):
        service.lip_cache.prepare(Same(), 'video', 'a', '1080p', {'key': row['proxy_key']},
                                 {'endpoint': 'http://lip'}, force=True)
    assert service.lip_cache.snapshot()[0]['status'] == 'unknown'


@pytest.mark.parametrize('registered', [False, True])
def test_cleanup_never_deletes_referenced_or_unowned_cache(client, monkeypatch, registered):
    service, _ = binding(client, monkeypatch, registered=registered)
    released = []
    class Remote:
        def release_avatar(self, *args):
            released.append(args)
            return {'status': 'retained_shared', 'freed_bytes': 0}
    monkeypatch.setattr(service.lip_cache, 'client', lambda data: Remote())
    assert service.lip_cache.cleanup()['status'] == 'idle'
    assert not released
    with service.db.transaction() as db:
        row = db.get(Entity, 'a')
        service.db.change(row, status='removed')
    result = service.lip_cache.cleanup()
    assert bool(released) == registered
    assert result['status'] == ('retained_shared' if registered else 'idle')


def test_cleanup_keeps_cross_avatar_and_task_references(client, monkeypatch):
    service, _ = binding(client, monkeypatch)
    proxy = service.lip_cache.snapshot()[0]['proxy_key']
    with service.db.transaction() as db:
        row = db.get(Entity, 'a')
        service.db.change(row, status='removed')
        service.db.add(db, 'task', {'snapshot': {'other_avatar': {'proxy': {'key': proxy}}}}, 'completed')
    monkeypatch.setattr(service.lip_cache, 'client', lambda data: pytest.fail('仍被任务引用不得释放'))
    assert service.lip_cache.cleanup()['status'] == 'idle'


def test_cleanup_failure_is_durable_and_does_not_undo_removed_asset(client, monkeypatch):
    service, _ = binding(client, monkeypatch)
    with service.db.transaction() as db:
        service.db.change(db.get(Entity, 'a'), status='removed')
    class Broken:
        def release_avatar(self, *args):
            raise ValueError('服务不可达')
    monkeypatch.setattr(service.lip_cache, 'client', lambda data: Broken())
    assert service.lip_cache.cleanup()['status'] == 'failed'
    assert service.lip_cache.snapshot()[0]['status'] == 'release_pending'
    with service.db.transaction() as db:
        assert db.get(Entity, 'a').status == 'removed'


@pytest.mark.parametrize('remote_status', ['deferred_in_use', 'conflict'])
def test_deferred_release_and_conflict_are_not_reported_as_freed(client, monkeypatch, remote_status):
    service, _ = binding(client, monkeypatch)
    with service.db.transaction() as db:
        service.db.change(db.get(Entity, 'a'), status='removed')
    class Remote:
        def release_avatar(self, *args):
            return {'status': remote_status}
    monkeypatch.setattr(service.lip_cache, 'client', lambda data: Remote())
    assert service.lip_cache.cleanup()['status'] == remote_status
    row = service.lip_cache.snapshot()[0]
    assert row['status'] == ('conflict' if remote_status == 'conflict' else 'release_pending')
    assert row['retry_at'] > 0


def test_unknown_prepare_result_recovers_only_explicit_owned_reference(client, monkeypatch):
    service, _ = binding(client, monkeypatch)
    row = service.lip_cache.snapshot()[0]
    with service.db.transaction() as db:
        service.db.change(db.get(Entity, 'a'), status='removed')
        service.db.change(db.get(Entity, row['id']), status='unknown')
    class Remote:
        def avatar_inventory(self):
            return {'items': [{'key': 'cache', 'cache_generation': 'new', 'references': [
                [row['owner_id'], row['reference_id']]]}]}
        def release_avatar(self, *args):
            pytest.fail('恢复引用本轮不立即删除')
    monkeypatch.setattr(service.lip_cache, 'client', lambda data: Remote())
    assert service.lip_cache.cleanup()['status'] == 'reference_recovered'
    recovered = service.lip_cache.snapshot()[0]
    assert recovered['cache_generation'] == 'new' and recovered['status'] == 'bound'


def test_same_proxy_new_algorithm_key_keeps_old_release_record(client, monkeypatch):
    service, _ = binding(client, monkeypatch)
    row = service.lip_cache.snapshot()[0]
    class New:
        def prepare_avatar(self, video):
            return {'key': 'new_key', 'cache_generation': 'new_gen', '_reference_registered': True}
    service.lip_cache.prepare(New(), 'video', 'a', '1080p', {'key': row['proxy_key']},
                             {'endpoint': 'http://lip'})
    rows = service.lip_cache.snapshot()
    assert {r['key'] for r in rows} == {'cache', 'new_key'}
    retired = next(r for r in rows if r.get('retired'))
    assert not retired['locally_referenced']
    with service.db.transaction() as db:
        service.db.add(db, 'task', {'snapshot': {'lip_cache_key': 'cache'}}, 'completed')
    assert next(r for r in service.lip_cache.snapshot() if r.get('retired'))['locally_referenced']


def test_local_cache_api_uses_registered_bindings(client, monkeypatch):
    stop_worker(client.service)
    assert client.get('/api/lip-cache/bindings').json() == {'items': []}
    assert client.post('/api/lip-cache/reconcile').json()['status'] == 'simulation'
    remote = client.get('/api/lip-cache').json()['remote']
    assert remote['simulation'] and not remote['complete']


@pytest.mark.parametrize('force', [False, True])
def test_candidate_retry_passes_force_and_publishes_evidence(client, monkeypatch, force):
    service = client.service
    stop_worker(service)
    seed(client)
    service.simulation = False
    proxy = service.store.put(io.BytesIO(b'proxy'), 100)
    candidate = {'proxy': proxy, 'metadata': {'duration': 2, 'fps': 25, 'frame_count': 50},
                 'color': None, 'report': {'state': 'unchanged'}, 'steps': {}}
    with service.db.transaction() as db:
        row = db.get(Entity, 'a')
        service.db.change(row, {**row.data, 'color_managed': True, 'color_pending': False,
            'color_building': False, 'resolution': '1080p', 'process_force_pending': force,
            'media_state': 'failed', 'color_review': {'mode': 'original'}})
        lip = db.get(Entity, 'lip_sync')
        service.db.change(lip, {**lip.data, 'provider': 'musetalk', 'endpoint': 'http://lip'})
    monkeypatch.setattr(service, 'reusable_media_candidate', lambda *args: candidate)
    monkeypatch.setattr('backend.materials.media.normalize', lambda *a, **kw: pytest.fail('候选重试不转码'))
    calls = []
    class Prepared:
        def __init__(self, *args): pass
        def prepare_avatar(self, video, **kw):
            calls.append(kw)
            return {'key': 'cache', 'cached': not force, 'rebuilt': force, 'cache_generation': 'new'}
    monkeypatch.setattr('backend.materials.LocalLipSync', Prepared)
    service.process_color_media('a')
    eventually(lambda: not service.gpu_busy())  # 口型prepare移交GPU线程，等待完成后核对发布结果。
    assert calls == ([{'force': True}] if force else [{}])
    with service.db.transaction() as db:
        data = db.get(Entity, 'a').data
        assert data['media_state'] == 'ready', data
        assert data['lip_cache_rebuilt'] is force and data['lip_cache_generation'] == 'new'
        assert data['variants']['1080p']['lip_cache_cached'] is (not force)
