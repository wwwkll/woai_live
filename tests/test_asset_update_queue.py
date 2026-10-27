"""批量统一队列：落库回执、串行派发、真实阶段和失败隔离。"""
import threading

import pytest

from backend.database import Entity
from test_core import client, seed, eventually
from test_asset_processing import stop_worker


def prepare(client):
    stop_worker(client.service)
    seed(client)
    with client.service.db.transaction() as db:
        asset = db.get(Entity, 'a')
        client.service.db.change(asset, {**asset.data, 'media_state': 'ready', 'lip_cache_state': 'ready',
            'asset_check': {'state': 'passed'}, 'media_steps': {'white_balance': {'state': 'ready'}}})
        client.service.db.add(db, 'asset', {**asset.data, 'name': '第二条'}, 'available', id='b')


def submit(client, ids=('a',), force=False, key='update-1'):
    return client.post('/api/assets/batch/process', json={'asset_ids': list(ids), 'force': force, 'queue': True},
                       headers={'Idempotency-Key': key})


def snapshot(client):
    return client.get('/api/assets/update-queue').json()


def test_queue_receipt_is_durable_and_retry_does_not_enqueue_twice(client):
    prepare(client)
    first = submit(client).json()
    assert first['queued'] and first['processed'] == ['a']
    assert snapshot(client)['counts']['queued'] == 1
    assert submit(client).json() == first
    assert snapshot(client)['counts']['queued'] == 1
    assert submit(client, force=True).status_code == 409
    repeated = submit(client, key='different-click').json()
    assert not repeated['processed'] and len(repeated['skipped']) == 1
    assert snapshot(client)['counts']['queued'] == 1
    client.service.asset_updates.initialize()
    assert snapshot(client)['counts']['queued'] == 1


def test_ordinary_and_force_share_fifo_and_report_completion_not_acceptance(client):
    prepare(client)
    submit(client, ('a',))
    submit(client, ('b',), force=True, key='forced')
    queue = client.service.asset_updates
    queue.dispatch_next()
    result = snapshot(client)
    assert result['counts']['completed'] == 1 and result['counts']['queued'] == 1
    queue.dispatch_next()
    result = snapshot(client)
    assert result['counts']['running'] == 1 and result['counts']['completed'] == 1
    running = next(j for j in result['items'] if j['status'] == 'running')
    assert running['asset_id'] == 'b' and running['force']
    assert result['batches'][0]['done'] == 0
    queue.dispatch_next()  # 在途未结束不能派发另一个。
    with client.service.db.transaction() as db:
        asset = db.get(Entity, 'b')
        client.service.db.change(asset, {**asset.data, 'media_state': 'ready', 'color_pending': False,
            'color_media_pending': False, 'process_check_pending': False, 'asset_check': {'state': 'passed'}}, 'available')
    assert snapshot(client)['counts']['completed'] == 2


def test_failures_do_not_block_next_job_and_details_are_retained(client, monkeypatch):
    prepare(client)
    submit(client, ('a', 'b'))
    original = client.service.process_asset
    def process(id, force=False):
        if id == 'a':
            raise ValueError('测试：原片不存在')
        return original(id, force)
    monkeypatch.setattr(client.service, 'process_asset', process)
    client.service.asset_updates.dispatch_next()
    client.service.asset_updates.dispatch_next()
    result = snapshot(client)
    assert result['counts']['failed'] == 1 and result['counts']['completed'] == 1
    assert '原片不存在' in next(j for j in result['items'] if j['status'] == 'failed')['error']


def test_dispatch_race_cannot_mark_force_completed_before_dispatch_returns(client, monkeypatch):
    prepare(client)
    submit(client, force=True)
    observed = []
    original = client.service.process_asset
    def process(id, force=False):
        observed.append(snapshot(client)['counts'])
        return original(id, force)
    monkeypatch.setattr(client.service, 'process_asset', process)
    client.service.asset_updates.dispatch_next()
    assert observed[0]['running'] == 1 and observed[0]['completed'] == 0


def test_progress_stage_and_white_balance_failure_not_reported_as_success(client):
    prepare(client)
    submit(client, force=True)
    client.service.asset_updates.dispatch_next()
    with client.service.db.transaction() as db:
        asset = db.get(Entity, 'a')
        client.service.db.change(asset, {**asset.data, 'color_building': True,
            'media_steps': {'white_balance': {'state': 'processing'}}})
    assert next(j for j in snapshot(client)['items'] if j['status'] == 'running')['stage'] == 'white_balance'
    with client.service.db.transaction() as db:
        asset = db.get(Entity, 'a')
        client.service.db.change(asset, {**asset.data, 'color_building': False, 'color_pending': False,
            'color_media_pending': False, 'process_check_pending': False, 'media_state': 'ready',
            'media_failure_stage': 'white_balance', 'asset_check': {'state': 'passed'}}, 'available')
    result = snapshot(client)
    assert result['counts']['failed'] == 1 and result['counts']['completed'] == 0


def test_restart_retains_waiting_jobs_and_reports_interrupted_running_job(client):
    prepare(client)
    submit(client, force=True)
    submit(client, ('b',), key='next')
    client.service.asset_updates.dispatch_next()
    client.service.asset_updates.initialize()
    result = snapshot(client)
    assert result['counts']['failed'] == 1 and result['counts']['queued'] == 1
    assert any('重启中断' in j['error'] for j in result['items'])


def test_empty_scope_and_missing_receipt_key_are_explicit(client):
    prepare(client)
    response = client.post('/api/assets/batch/process', json={'queue': True, 'asset_ids': ['a']})
    assert response.status_code == 409
    response = submit(client, ('no-such-id',))
    assert response.status_code == 200 and response.json()['total'] == 0


def test_occupied_voice_preview_shows_waiting_reason_without_losing_job(client):
    prepare(client)
    submit(client)
    client.service.preview_active = True
    try:
        client.service.asset_updates.dispatch_next()
        result = snapshot(client)
        assert result['counts']['queued'] == 1 and '音色试听' in result['pause_reason']
    finally:
        client.service.preview_active = False
    client.service.asset_updates.dispatch_next()
    assert snapshot(client)['counts']['completed'] == 1


def test_real_media_worker_dispatches_then_finishes_queue(client, monkeypatch):
    seed(client)
    calls = []
    def publish(id, resolution=None):
        calls.append(id)
        with client.service.db.transaction() as db:
            asset = db.get(Entity, id)
            client.service.db.change(asset, {**asset.data, 'media_state': 'ready', 'lip_cache_state': 'ready',
                'color_pending': False, 'color_media_pending': False, 'color_version': {'fingerprint': 'test-only'},
                'color_analysis': {'state': 'applied'}})
    monkeypatch.setattr(client.service, 'process_media', publish)
    with client.service.db.transaction() as db:
        asset = db.get(Entity, 'a')
        client.service.db.change(asset, {**asset.data, 'media_state': 'ready', 'lip_cache_state': 'ready'})
    assert submit(client, force=True).status_code == 200
    eventually(lambda: snapshot(client)['counts']['completed'] == 1)
    assert calls == ['a']


def control(client, action='stop', ids=None, all=False):
    return client.post('/api/assets/update-queue/control', json={'action': action, 'job_ids': ids, 'all': all})


def test_duplicate_clicks_create_neither_job_nor_empty_batch(client):
    prepare(client)
    first = submit(client).json()
    second = submit(client, key='repeat-click').json()
    assert second['processed'] == [] and second['total'] == 0 and second['requested_total'] == 1
    assert second['skipped'][0]['job_id'] == snapshot(client)['items'][0]['id']
    assert second['batch_id'] == first['batch_id']
    with client.service.db.transaction() as db:
        assert len(client.service.db.list(db, 'asset_update_job')) == 1
        assert len(client.service.db.list(db, 'asset_update_batch')) == 1
    receipt = client.get('/api/assets/update-queue', params={'request_key': 'repeat-click'}).json()['receipt']
    assert receipt == second
    assert submit(client, key='repeat-click').json() == second


def test_old_duplicate_history_is_hidden_without_hiding_real_batches(client):
    prepare(client)
    submit(client)
    with client.service.db.transaction() as db:
        for _ in range(12):
            batch = client.service.db.add(db, 'asset_update_batch', {'force': True, 'total': 1})
            client.service.db.add(db, 'asset_update_job', {'asset_id': 'a'}, 'skipped', batch.id)
    result = snapshot(client)
    assert len(result['items']) == 1 and len(result['batches']) == 1
    assert result['counts']['skipped'] == 0


def test_pause_is_durable_and_resume_dispatches(client):
    prepare(client)
    submit(client)
    assert control(client, 'pause').json()['paused']
    client.service.asset_updates.dispatch_next()
    assert snapshot(client)['counts']['queued'] == 1
    client.service.asset_updates.initialize()
    assert snapshot(client)['paused']
    assert control(client, 'resume').status_code == 200
    client.service.asset_updates.dispatch_next()
    assert snapshot(client)['counts']['completed'] == 1


def test_stop_selected_waiting_job_does_not_stop_others(client):
    prepare(client)
    submit(client, ('a', 'b'))
    id = next(j['id'] for j in snapshot(client)['items'] if j['asset_id'] == 'a')
    assert control(client, ids=[id]).json()['changed'] == [id]
    result = snapshot(client)
    assert result['counts']['cancelled'] == 1 and result['counts']['queued'] == 1
    client.service.asset_updates.dispatch_next()
    assert snapshot(client)['counts']['completed'] == 1
    assert control(client, ids=[id]).json()['changed'] == []
    assert submit(client, key='requeue-stopped').json()['processed'] == ['a']


def test_stop_all_cancels_waiting_and_persists_pause(client):
    prepare(client)
    submit(client, ('a', 'b'))
    result = control(client, all=True).json()
    assert result['paused'] and len(result['changed']) == 2
    assert snapshot(client)['counts']['cancelled'] == 2
    assert snapshot(client)['batches'][0]['done'] == 2
    assert snapshot(client)['batches'][0]['total'] == 2


@pytest.mark.parametrize('body', [{}, {'action': 'stop'}, {'action': 'stop', 'all': 'false'},
    {'action': 'stop', 'job_ids': 'a'}, {'action': 'unknown'}])
def test_invalid_controls_do_not_expand_to_all_jobs(client, body):
    prepare(client)
    submit(client)
    assert client.post('/api/assets/update-queue/control', json=body).status_code == 409
    assert snapshot(client)['counts']['queued'] == 1


def test_running_stop_remains_active_until_ack_then_restores_old_media(client):
    prepare(client)
    service = client.service
    with service.db.transaction() as db:
        row = db.get(Entity, 'a')
        old = row.data['object']
        service.db.change(row, {**row.data, 'proxy': old, 'enabled': True})
    submit(client, force=True)
    service.asset_updates.dispatch_next()
    job = next(j for j in snapshot(client)['items'] if j['status'] == 'running')
    assert 'media_before' not in job
    assert control(client, ids=[job['id']]).status_code == 200
    assert snapshot(client)['counts']['cancelling'] == 1
    assert not submit(client, force=True, key='during-stop').json()['processed']
    assert service.asset_updates.finish_cancel('a')
    assert snapshot(client)['counts']['cancelled'] == 1
    with service.db.transaction() as db:
        row = db.get(Entity, 'a')
        assert row.data['proxy'] == old and row.data['enabled']
        assert not row.data['color_pending'] and not row.data['process_check_pending']
        assert row.data['asset_update_cancelled']
    assert submit(client, force=True, key='after-stop').json()['processed'] == ['a']


def test_restart_finishes_requested_stop_without_recovering_background_work(client):
    prepare(client)
    submit(client, force=True)
    client.service.asset_updates.dispatch_next()
    id = next(j['id'] for j in snapshot(client)['items'] if j['status'] == 'running')
    control(client, ids=[id])
    client.service.asset_updates.initialize()
    assert snapshot(client)['counts']['cancelled'] == 1
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'a')
        assert not row.data['color_pending'] and not row.data['process_force_pending']


def test_cancel_after_final_publication_keeps_new_media_but_not_false_check_success(client):
    prepare(client)
    service = client.service
    submit(client, force=True)
    service.asset_updates.dispatch_next()
    job = next(j for j in snapshot(client)['items'] if j['status'] == 'running')
    with service.db.transaction() as db:
        asset = db.get(Entity, 'a')
        service.db.change(asset, {**asset.data, 'proxy': {'key': 'sha256/new'}, 'media_state': 'ready'})
        service.asset_updates.published(db, 'a')
    control(client, ids=[job['id']])
    service.asset_updates.finish_cancel('a')
    with service.db.transaction() as db:
        asset = db.get(Entity, 'a')
        assert asset.data['proxy']['key'] == 'sha256/new'
        assert asset.status == 'unchecked' and not asset.data['enabled']


def test_stage_uses_current_step_instead_of_old_processing_insertion_order(client):
    prepare(client)
    submit(client, force=True)
    client.service.asset_updates.dispatch_next()
    with client.service.db.transaction() as db:
        asset = db.get(Entity, 'a')
        client.service.db.change(asset, {**asset.data, 'color_building': True, 'media_current_stage': 'lip_cache',
            'media_steps': {'lip_cache': {'state': 'processing'}, 'store_proxy': {'state': 'processing'}}})
    assert next(j for j in snapshot(client)['items'] if j['status'] == 'running')['stage'] == 'lip_cache'


def test_cancel_during_external_prepare_drops_late_result(client, monkeypatch):
    prepare(client)
    service = client.service
    with service.db.transaction() as db:
        asset = db.get(Entity, 'a')
        old = asset.data['object']
        service.db.change(asset, {**asset.data, 'proxy': old, 'enabled': True})
    submit(client, force=True)
    service.asset_updates.dispatch_next()
    job = next(j for j in snapshot(client)['items'] if j['status'] == 'running')
    service.simulation = False
    with service.db.transaction() as db:
        asset = db.get(Entity, 'a')
        service.db.change(asset, {**asset.data, 'color_pending': False, 'color_review': {'mode': 'original'}})
        lip = db.get(Entity, 'lip_sync')
        service.db.change(lip, {**lip.data, 'provider': 'musetalk', 'endpoint': 'http://test'})
    candidate = {'proxy': old, 'metadata': {'duration': 2}, 'color': None,
                 'report': {'state': 'unchanged'}, 'steps': {}}
    monkeypatch.setattr(service, 'reusable_media_candidate', lambda *a: candidate)
    class Prepared:
        def __init__(self, *a): pass
        def prepare_avatar(self, path, **kw):
            assert control(client, ids=[job['id']]).status_code == 200
            return {'key': 'late-cache', 'cache_generation': 'new', 'cached': False, 'rebuilt': True}
    monkeypatch.setattr('backend.materials.LocalLipSync', Prepared)
    service.process_color_media('a')
    assert service.asset_updates.finish_cancel('a')
    with service.db.transaction() as db:
        asset = db.get(Entity, 'a')
        assert asset.data['proxy'] == old and asset.data['enabled']
        assert asset.data.get('lip_cache_key') != 'late-cache'


def test_media_thread_acknowledges_running_stop_and_continues_next_job(client, monkeypatch):
    seed(client)
    service = client.service
    entered, release = threading.Event(), threading.Event()
    with service.db.transaction() as db:
        asset = db.get(Entity, 'a')
        service.db.change(asset, {**asset.data, 'proxy': asset.data['object'], 'media_state': 'ready',
            'lip_cache_state': 'ready', 'asset_check': {'state': 'passed'}})
        service.db.add(db, 'asset', {**asset.data, 'name': '后续视频'}, 'available', id='b')
    def media(id, resolution=None):
        if id == 'a':
            entered.set()
            assert release.wait(5)
        else:
            with service.db.transaction() as db:
                row = db.get(Entity, id)
                service.db.change(row, {**row.data, 'media_state': 'ready', 'lip_cache_state': 'ready',
                    'color_pending': False, 'color_media_pending': False,
                    'color_analysis': {'state': 'applied'}})
    monkeypatch.setattr(service, 'process_media', media)
    submit(client, ('a', 'b'), force=True)
    try:
        assert entered.wait(4)
        job = next(j for j in snapshot(client)['items'] if j['asset_id'] == 'a')
        control(client, ids=[job['id']])
        assert snapshot(client)['counts']['cancelling'] == 1
    finally:
        release.set()
    eventually(lambda: snapshot(client)['counts']['cancelled'] == 1)
    eventually(lambda: snapshot(client)['counts']['completed'] == 1)
