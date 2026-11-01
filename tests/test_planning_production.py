"""取消策略人工确认后的真实控制API闭环；ComfyUI与口型均为替身。"""
import io


from backend.database import Entity
from backend.service import Service
from test_core import client
from test_planning import create, turn, detail
from test_comfyui import queue, add, finish_one
from test_reversing import movie


def draft(client):
    batch = create(client)
    card = turn(client, batch['id'])['cards'][0]
    assert card['confirmed_revision'] is None
    return batch, card


def test_export_import_generate_without_confirm_and_reads_do_not_enqueue(client, queue):
    batch, card = draft(client)
    url = '/api/planning/cards/' + card['id']
    response = client.get(url + '/export')
    assert response.status_code == 200, response.text
    assert len(response.json()['frame_inputs']) == 2
    assert queue.snapshot()['queued'] == [] and not queue.remote.submissions
    response = client.post(url + '/import-batch', headers={'Idempotency-Key': 'upload-prepare'})
    assert response.status_code == 200
    card = detail(client, batch['id'])['cards'][0]
    response = client.post('/api/comfyui/cards/' + card['id'] + '/generate',
                           json={'version': card['version'], 'batch_size': 2}, headers={'Idempotency-Key': 'start'})
    assert response.status_code == 200, response.text
    repeated = client.post('/api/comfyui/cards/' + card['id'] + '/generate',
                           json={'version': card['version'], 'batch_size': 2}, headers={'Idempotency-Key': 'start'})
    assert repeated.json() == response.json()
    assert len(queue.snapshot()['queued']) == 1
    item = queue.snapshot()['queued'][0]
    assert item['avatar_name'] == '测试人物' and item['scene_name'] == '历史待整理'
    assert 'snapshot' not in item and 'template' not in item


def test_discard_cancels_waiting_atomically_and_restore_needs_no_confirm(client, queue):
    batch, card = draft(client)
    first = add(queue, card)
    before = queue.snapshot()['version']
    url = '/api/planning/cards/' + card['id']
    response = client.post(url + '/state', json={'version': card['version'], 'action': 'discard'})
    assert response.status_code == 200
    # 测试客户端不启动队列后台循环，人工触发一次快照重建以核对取消结果。
    queue.cache_dirty = True
    assert queue.snapshot()['version'] > before and not queue.snapshot()['queued']
    assert queue.current_data(first)['status'] == 'cancelled'
    hidden = client.get('/api/planning/cards', params={'avatar_id': 'avatar', 'exclude_discarded': True}).json()
    assert hidden['total'] == 0
    assert client.get(url + '/export').status_code == 409
    restored = client.post(url + '/state', json={'version': response.json()['version'], 'action': 'restore'})
    assert restored.status_code == 200 and restored.json()['confirmed_revision'] is None
    assert client.get(url + '/export').status_code == 200
    add(queue, restored.json(), key='restored')
    queue.tick()
    locked = detail(client, batch['id'])['cards'][0]
    assert client.post(url + '/state', json={'version': locked['version'], 'action': 'discard'}).status_code == 409
    assert queue.snapshot()['current']['status'] == 'running'


def test_new_reference_refreshes_but_missing_reference_and_stale_versions_rejected(client, queue):
    batch, card = draft(client)
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'A')
        client.service.db.change(row, {**row.data, 'reference': client.service.store.put(io.BytesIO(b'new-reference'), 100)})
    assert client.get('/api/planning/cards/' + card['id'] + '/export').status_code == 200
    response = client.post('/api/comfyui/cards/' + card['id'] + '/generate',
                           json={'version': card['version'], 'batch_size': 2}, headers={'Idempotency-Key': 'invalid-ref'})
    assert response.status_code == 409 and not queue.remote.submissions
    fresh = detail(client, batch['id'])['cards'][0]
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'A')
        client.service.db.change(row, {**row.data, 'reference': None})
    response = client.post('/api/comfyui/cards/' + card['id'] + '/generate',
                           json={'version': fresh['version'], 'batch_size': 2}, headers={'Idempotency-Key': 'missing-ref'})
    assert response.status_code == 409 and not queue.remote.submissions


def test_upload_prepare_checks_entity_version_and_retries_same_receipt(client):
    _, card = draft(client)
    url = '/api/planning/cards/' + card['id'] + '/import-batch'
    headers = {'Idempotency-Key': 'frozen-upload-version'}
    created = client.post(url, json={'version': card['version']}, headers=headers)
    assert created.status_code == 200
    repeated = client.post(url, json={'version': card['version']}, headers=headers)
    assert repeated.status_code == 200 and repeated.json() == created.json()
    stale = client.post(url, json={'version': card['version']}, headers={'Idempotency-Key': 'another'})
    assert stale.status_code == 409
    reused = client.post(url, json={'version': card['version'] + 1}, headers=headers)
    assert reused.status_code == 409


def test_generate_collect_group_inspect_enable_without_accept_chain(client, queue, tmp_path, monkeypatch):
    # 媒体工人停止后手动控制阶段；不调用真实缓存服务。
    service = client.service
    service.pipeline.put(None)
    service.pipeline_thread.join(timeout=3)
    assert not service.pipeline_thread.is_alive()
    batch, card = draft(client)
    monkeypatch.setattr(service, 'import_item', Service.import_item.__get__(service, Service))
    content = movie(tmp_path / 'output.mp4')
    monkeypatch.setattr(queue.remote, 'download', lambda *_: io.BytesIO(content))
    id = add(queue, card, batch_size=1)
    queue.tick()
    finish_one(queue)
    job = queue.current_data(id)
    assert job['status'] == 'completed' and len(job['asset_ids']) == 1
    card_now = client.get('/api/planning/cards', params={'avatar_id': 'avatar', 'batch_id': batch['id']}).json()['items'][0]
    link = card_now['assets'][0]
    asset = link['asset']
    assert asset['group_name'] and asset['group_description']
    assert asset['confirmed'] and asset['endpoint_source'] == 'planning_generation'
    assert not asset['enabled'] and link['status'] == 'review'
    url = '/api/assets/' + asset['id']
    assert client.post(url + '/enabled', json={'enabled': True}).status_code == 409
    # 模拟媒体与口型服务完成，真实POST check仍走项目检查逻辑。
    with service.db.transaction() as db:
        row = db.get(Entity, asset['id'])
        service.db.change(row, {**row.data, 'media_state': 'ready', 'lip_cache_state': 'ready',
                                'proxy': row.data['object'], 'confirmed': False}, 'unchecked')
    response = client.post(url + '/check')
    assert response.status_code == 200
    checked = response.json()
    assert checked['confirmed'] and checked['endpoint_source'] == 'planning_generation'
    from backend.schemas import AssetEdit
    fields = AssetEdit.model_fields
    edit = {key: value for key, value in checked.items() if key in fields}
    edit['confirmed'] = True
    saved = client.put(url, json=edit)
    assert saved.status_code == 200, saved.text
    with service.db.transaction() as db:
        row = db.get(Entity, asset['id'])
        service.db.change(row, {**row.data, 'media_state': 'ready', 'lip_cache_state': 'ready'}, 'available')
    # 媒体已就绪即可在视频素材启用，不再要求策划采用。
    enabled = client.post(url + '/enabled', json={'enabled': True})
    assert enabled.status_code == 200 and enabled.json()['enabled']


def test_batch_queue_conflict_is_atomic_and_old_queued_revision_not_replaced(client, queue):
    batch, card = draft(client)
    id = add(queue, card)
    snapshot = queue.snapshot()
    response = client.put('/api/comfyui/queue', json={'version': snapshot['version'], 'updates': [
        {'id': id, 'version': snapshot['queued'][0]['version'], 'batch_size': 5}]})
    assert response.status_code == 200
    assert client.put('/api/comfyui/queue', json={'version': snapshot['version'], 'delete_ids': [id]}).status_code == 409
    assert queue.current_data(id)['status'] == 'queued' and queue.current_data(id)['batch_size'] == 5
    updated = client.put('/api/planning/cards/' + card['id'], json={'version': card['version'],
                          'script': {**card['script'], 'name': '更新后的策略'}})
    assert updated.status_code == 200
    queue.tick()
    assert queue.current_data(id)['status'] == 'failed' and not queue.remote.submissions
    assert client.get('/api/planning/cards/' + card['id'] + '/export').status_code == 200
