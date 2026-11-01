"""素材处理、筛选与策划成品双向删除；隔离数据库与替身，不访问真实模型。"""
import pytest
from backend.database import Entity, dump
from test_core import client, seed
from test_planning import create, turn


def stop_worker(service):
    service.pipeline.put(None)
    service.pipeline_thread.join(timeout=3)
    assert not service.pipeline_thread.is_alive()


def test_process_skips_ready_steps_and_batch_respects_ids(client, monkeypatch):
    service = client.service
    stop_worker(service)
    seed(client)
    monkeypatch.setattr(service, 'color_request', lambda *a, **kw: False)
    with service.db.transaction() as db:
        row = db.get(Entity, 'a')
        service.db.change(row, {**row.data, 'media_state': 'ready', 'lip_cache_state': 'ready',
                               'asset_check': {'state': 'passed'}})
        service.db.add(db, 'asset', {**row.data, 'name': 'second', 'enabled': False}, 'available', id='second')
    monkeypatch.setattr(service, 'check_asset', lambda *a: (_ for _ in ()).throw(AssertionError('不重复检查')))
    monkeypatch.setattr(service, 'retry_media', lambda *a: (_ for _ in ()).throw(AssertionError('不重复转码缓存')))
    assert client.post('/api/assets/a/process').status_code == 200
    result = client.post('/api/assets/batch/process', json={'asset_ids': ['second']})
    assert result.status_code == 200 and result.json()['processed'] == ['second']
    result = client.post('/api/assets/batch/enabled', json={'asset_ids': ['second'], 'enabled': True}).json()
    assert result['updated'] == ['second']
    result = client.post('/api/assets/batch/enabled', json={'asset_ids': ['second'], 'enabled': True}).json()
    assert not result['updated'] and result['skipped'][0]['reason'] == '状态已一致'


def test_abnormal_filter_and_group_counts_use_same_scope(client):
    seed(client)
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'a')
        client.service.db.change(row, {**row.data, 'media_state': 'failed', 'lip_cache_error': '缓存服务未启动'})
    data = client.get('/api/assets', params={'status': 'abnormal'}).json()
    assert data['total'] == 1 and sum(data['group_counts'].values()) == 1
    assert data['items'][0]['enable_block_reason'] == '缓存服务未启动'
    assert client.get('/api/assets', params={'status': 'available'}).json()['total'] == 0
    blocked = client.post('/api/assets/a/enabled', json={'enabled': True})
    assert blocked.status_code == 409 and '缓存服务未启动' in blocked.json()['detail']
    assert client.get('/api/assets', params={'q': 'no-such-video'}).json()['group_counts'] == {}


def test_force_process_requeues_completed_selected_video_only(client, monkeypatch):
    service = client.service
    stop_worker(service)
    seed(client)
    jobs = []
    monkeypatch.setattr(service.pipeline, 'put', jobs.append)
    with service.db.transaction() as db:
        row = db.get(Entity, 'a')
        service.db.change(row, {**row.data, 'media_state': 'ready', 'lip_cache_state': 'ready',
            'color_generation': 4, 'color_version': {'old': True}, 'media_candidate': {'old': True},
            'asset_check': {'state': 'passed'}})
        service.db.add(db, 'asset', {**row.data, 'name': 'unselected'}, 'available', id='unselected')
    response = client.post('/api/assets/batch/process', json={'asset_ids': ['a'], 'force': True})
    assert response.status_code == 200 and response.json()['processed'] == ['a']
    assert len(jobs) == 1 and jobs[0][0] == 'a'
    with service.db.transaction() as db:
        row = db.get(Entity, 'a')
        assert row.data['color_generation'] == 5 and row.data['media_candidate'] is None
        assert row.data['process_check_pending'] and row.data['media_state'] == 'queued'
        assert not row.data['enabled'] and row.data['restore_enabled']
        untouched = db.get(Entity, 'unselected')
        assert untouched.data['media_state'] == 'ready' and untouched.data['color_generation'] == 4
    repeated = client.post('/api/assets/batch/process', json={'asset_ids': ['a'], 'force': True}).json()
    assert not repeated['processed'] and repeated['failed'] and len(jobs) == 1


@pytest.mark.parametrize('body', [{'force': True}, {'force': True, 'asset_ids': []},
                                 {'force': 'true', 'asset_ids': ['a']}])
def test_force_batch_requires_explicit_selection_and_boolean(client, body):
    seed(client)
    assert client.post('/api/assets/batch/process', json=body).status_code == 409


def test_force_batch_selection_still_intersects_filter(client, monkeypatch):
    seed(client)
    called = []
    monkeypatch.setattr(client.service, 'process_asset', lambda *args, **kw: called.append(args))
    result = client.post('/api/assets/batch/process', json={
        'asset_ids': ['a'], 'force': True, 'q': 'no-match'}).json()
    assert result['total'] == 0 and not called


def test_force_ready_video_is_checked_again_after_worker_publish(client, monkeypatch):
    from test_core import eventually
    service = client.service
    seed(client)
    monkeypatch.setattr(service, 'color_request', lambda *a, **kw: False)
    called = []
    original = service.check_asset
    def check(id):
        called.append(id)
        return original(id)
    def publish(id, resolution=None):
        with service.db.transaction() as db:
            row = db.get(Entity, id)
            service.db.change(row, {**row.data, 'media_state': 'ready', 'lip_cache_state': 'ready'})
    monkeypatch.setattr(service, 'check_asset', check)
    monkeypatch.setattr(service, 'process_media', publish)
    with service.db.transaction() as db:
        row = db.get(Entity, 'a')
        batch = service.db.add(db, 'batch', {'auto_enable': True})
        row.parent = batch.id
        service.db.change(row, {**row.data, 'enabled': False, 'media_state': 'ready', 'lip_cache_state': 'ready',
                               'asset_check': {'state': 'passed'}})
    result = client.post('/api/assets/batch/process', json={'asset_ids': ['a'], 'force': True})
    assert result.status_code == 200
    eventually(lambda: 'a' in called)
    def finished():
        with service.db.transaction() as db:
            row = db.get(Entity, 'a')
            if row.data.get('process_check_pending'):
                return False
            assert not row.data['enabled'] and not row.data.get('process_force_pending')
            return True
    eventually(finished)
    assert called == ['a']


def test_planning_results_remove_from_both_views_without_acceptance(client):
    seed(client)
    batch = create(client)
    card = turn(client, batch['id'])['cards'][0]
    with client.service.db.transaction() as db:
        source = client.service.db.add(db, 'batch', {'planning_card_id': card['id'],
            'planning_script_revision': card['script_revision']})
        original = db.get(Entity, 'a')
        for id in ('result1', 'result2'):
            client.service.db.add(db, 'asset', {**original.data, 'enabled': False, 'confirmed': False,
                'media_state': 'ready', 'lip_cache_state': 'ready'}, 'available', source.id, id)
            client.service.db.add(db, 'planning_asset', {'asset_id': id, 'script_revision': card['script_revision']}, 'review', card['id'])
    # 不确认首尾、不采用；就绪的视频使用普通素材的启用规则。
    assert client.post('/api/assets/result1/enabled', json={'enabled': True}).status_code == 200
    assert client.post('/api/assets/result1/enabled', json={'enabled': False}).status_code == 200
    assert client.delete('/api/assets/result1').status_code == 200
    assert client.delete('/api/assets/result2').status_code == 200
    cards = client.get('/api/planning/cards', params={'avatar_id': 'avatar'}).json()['items']
    assert not next(c for c in cards if c['id'] == card['id'])['assets']
    assert not client.get('/api/planning/batches/' + batch['id']).json()['assets']
    assert not client.get('/api/planning/cards', params={'avatar_id': 'avatar', 'has_asset': True}).json()['items']
    assert all(r['id'] not in ('result1', 'result2') for r in client.get('/api/assets').json()['items'])


def test_queued_processing_checks_after_media_publish(client, monkeypatch):
    import time
    service = client.service
    seed(client)
    monkeypatch.setattr(service, 'color_request', lambda *a, **kw: False)
    def publish(id, resolution=None):
        with service.db.transaction() as db:
            row = db.get(Entity, id)
            service.db.change(row, {**row.data, 'media_state': 'ready', 'lip_cache_state': 'ready'})
    monkeypatch.setattr(service, 'process_media', publish)
    with service.db.transaction() as db:
        row = db.get(Entity, 'a')
        service.db.change(row, {**row.data, 'media_state': 'failed', 'lip_cache_state': 'failed'})
    assert client.post('/api/assets/a/process').status_code == 200
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        with service.db.transaction() as db:
            row = db.get(Entity, 'a')
            if (row.data.get('asset_check') or {}).get('state') == 'passed':
                assert row.status == 'available' and not row.data['process_check_pending']
                break
        time.sleep(.02)
    else:
        raise AssertionError('媒体发布后必须执行可用性检查')


def test_delete_video_removes_reverse_pair_and_keeps_group_members(client):
    seed(client)
    with client.service.db.transaction() as db:
        base = db.get(Entity, 'a')
        for id, name in (('forward', '正向'), ('reverse', '反向'), ('sibling', '同组其它')):
            row = client.service.db.add(db, 'asset',
                {**base.data, 'name': name, 'enabled': False, 'confirmed': True}, 'available', id=id)
            row.group_id = 'group-pair'
        reverse = db.get(Entity, 'reverse')
        client.service.db.change(reverse, {**reverse.data, 'reverse_job': {'source_asset_id': 'forward'}})
        forward = db.get(Entity, 'forward')
        client.service.db.change(forward, {**forward.data, 'reverse_asset_id': 'reverse'})
    response = client.delete('/api/assets/forward')
    assert response.status_code == 200
    assert set(response.json()['removed_ids']) == {'forward', 'reverse'}
    remaining = {row['id'] for row in client.get('/api/assets').json()['items']}
    assert 'forward' not in remaining and 'reverse' not in remaining and 'sibling' in remaining
