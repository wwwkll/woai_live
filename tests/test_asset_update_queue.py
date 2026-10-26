"""批量统一队列：落库回执、串行派发、真实阶段和失败隔离。"""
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
