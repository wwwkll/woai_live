"""素材策划异步对话、版本保护、模型复用及成品录入闭环。"""
import copy
import io
import threading
import time
import uuid

import httpx
import pytest

from backend.adapters import DeepSeek
from backend.database import Entity, VideoGroup
from backend.planning import Brief
from test_core import client, edge, seed, started


def create(client, **extra):
    with client.service.db.transaction() as db:
        seeded = db.get(Entity, 'a') is not None
    if not seeded: seed(client)
    values = {'avatar_id': 'avatar', 'title': '第一批轻动作', 'requirements': '补少量自然待机和认可互动，不穷举',
              'pose_ids': ['A'], 'pose_notes': {'A': '正面坐姿，双手放在身前'}, **extra}
    response = client.post('/api/planning/batches', json=values)
    assert response.status_code == 200, response.text
    return response.json()


def detail(client, id):
    response = client.get('/api/planning/batches/' + id)
    assert response.status_code == 200, response.text
    return response.json()


def wait(client, id):
    end = time.monotonic() + 4
    while time.monotonic() < end:
        value = detail(client, id)
        if value['batch']['status'] != 'working': return value
        time.sleep(.02)
    pytest.fail('策划未结束')


def turn(client, batch, mode='recommend', card=None, text='请提出少量候选', key=None):
    response = client.post('/api/planning/batches/' + batch + '/messages', json={
        'text': text, 'mode': mode, **({'card_id': card['id']} if card else {})},
        headers={'Idempotency-Key': key or uuid.uuid4().hex})
    assert response.status_code == 200, response.text
    return wait(client, batch)


def action(client, card, state):
    response = client.post('/api/planning/cards/' + card['id'] + '/state',
        json={'action': state, 'version': card['version']})
    assert response.status_code == 200, response.text
    return response.json()


def confirmed(client):
    batch = create(client)
    cards = turn(client, batch['id'])['cards']
    selected = action(client, cards[0], 'select')
    data = turn(client, batch['id'], 'expand', selected)
    card = action(client, data['cards'][0], 'confirm')
    return batch, card


def test_strategy_card_list_filters_and_includes_assets(client):
    batch, card = confirmed(client)
    second = create(client, title='第二批策略')
    turn(client, second['id'])
    data = client.get('/api/planning/cards', params={'avatar_id': 'avatar'}).json()
    assert data['total'] == 2 and len(data['items']) == 2
    assert {item['batch_title'] for item in data['items']} == {'第一批轻动作', '第二批策略'}
    data = client.get('/api/planning/cards', params={'avatar_id': 'avatar', 'batch_id': batch['id']}).json()
    assert data['total'] == 1 and data['items'][0]['id'] == card['id']
    data = client.get('/api/planning/cards', params={'avatar_id': 'avatar', 'q': '第二批'}).json()
    assert data['total'] == 1 and data['items'][0]['batch_title'] == '第二批策略'
    data = client.get('/api/planning/cards', params={'avatar_id': 'avatar', 'has_asset': 'false'}).json()
    assert data['total'] == 2
    with client.service.db.transaction() as db:
        asset_data = {key: value for key, value in edge().items() if key not in ('id', 'status', 'version')}
        client.service.db.add(db, 'asset', {**asset_data, 'avatar_id': 'avatar'}, 'available', id='planned-asset')
        client.service.db.add(db, 'planning_asset', {'asset_id': 'planned-asset',
            'script_revision': card['script_revision'], 'status': 'review'}, 'review', parent=card['id'])
    data = client.get('/api/planning/cards', params={'avatar_id': 'avatar', 'has_asset': 'true'}).json()
    assert data['total'] == 1 and data['items'][0]['assets'][0]['asset']['id'] == 'planned-asset'


def test_end_to_end_mock_selection_expand_edit_version_confirm_export(client):
    batch, card = confirmed(client)
    exported = client.get('/api/planning/cards/' + card['id'] + '/export')
    assert exported.status_code == 200 and exported.json()['script']['prompt']
    assert exported.json()['references'][0]['id'] == 'A'
    assert 'F03-' in exported.json()['suggested_filename']
    old_version = card['version']
    changed = {**card['script'], 'prompt': '人工修改后完整提示词'}
    saved = client.put('/api/planning/cards/' + card['id'], json={'version': old_version, 'script': changed})
    assert saved.status_code == 200, saved.text
    assert saved.json()['status'] == 'draft' and saved.json()['confirmed_revision'] is None
    assert client.get('/api/planning/cards/' + card['id'] + '/export').status_code == 409
    assert client.put('/api/planning/cards/' + card['id'], json={'version': old_version, 'script': changed}).status_code == 409
    revisions = client.get('/api/planning/cards/' + card['id'] + '/revisions').json()
    assert len(revisions) == 2 and revisions[-1]['script']['prompt'] == card['script']['prompt']
    assert len(detail(client, batch['id'])['messages']) == 4


def test_new_recommendations_preserve_selected_and_confirmed_cards(client):
    batch, card = confirmed(client)
    result = turn(client, batch['id'])
    assert len(result['cards']) == 2
    old = next(c for c in result['cards'] if c['id'] == card['id'])
    assert old['script'] == card['script'] and old['status'] == 'confirmed'
    bad = client.post('/api/planning/batches/' + batch['id'] + '/messages', json={
        'text': '覆盖旧剧本', 'mode': 'revise', 'card_id': card['id']}, headers={'Idempotency-Key': 'bad'})
    assert bad.status_code == 409


def test_discuss_only_does_not_create_candidates_or_call_speech(client, monkeypatch):
    batch = create(client)
    monkeypatch.setattr(client.service.mock, 'speech', lambda *a: pytest.fail('策划不调用TTS'))
    result = turn(client, batch['id'], 'discuss', text='应该先补什么？')
    assert not result['cards'] and len(result['messages']) == 2
    with client.service.db.transaction() as db:
        assert not client.service.db.list(db, 'task')


def test_idempotency_prevents_duplicate_model_turns_and_cross_payload_reuse(client):
    batch = create(client)
    first = turn(client, batch['id'], key='once')
    repeated = turn(client, batch['id'], key='once')
    assert len(first['cards']) == len(repeated['cards']) == 1
    assert len(repeated['messages']) == 2
    bad = client.post('/api/planning/batches/' + batch['id'] + '/messages', json={'text': '另一个问题'},
                      headers={'Idempotency-Key': 'once'})
    assert bad.status_code == 409


def test_uses_current_configured_llm_endpoint_model_credentials(client, monkeypatch):
    batch = create(client)
    service = client.service
    service.simulation = False
    ref = service.vault.put('only-existing-llm-key')
    with service.db.transaction() as db:
        row = db.get(Entity, 'llm')
        service.db.change(row, {**row.data, 'provider': 'deepseek', 'endpoint': 'https://configured.test/v1',
                               'model': 'configured-model', 'key_ref': ref})
    captured = []
    def structured(self, system, data, budget):
        captured.append((self.endpoint, self.model, self.key, data, budget))
        return {'reply': '先讨论，不扩大候选', 'cards': []}
    monkeypatch.setattr(DeepSeek, 'structured', structured)
    result = turn(client, batch['id'], 'discuss')
    assert result['job']['status'] == 'completed'
    endpoint, model, key, context, budget = captured[0]
    assert (endpoint, model, key) == ('https://configured.test/v1', 'configured-model', 'only-existing-llm-key')
    assert context['poses'][0]['description'] == '正面坐姿，双手放在身前'
    assert 'reference' not in context['poses'][0]  # 文字模型不伪装看图。
    assert 'only-existing-llm-key' not in str(result) and result['job']['model'] == 'configured-model'
    service.simulation = True


def test_bad_model_result_failure_does_not_partially_add_cards_or_retry(client, monkeypatch):
    batch = create(client)
    planner = client.app.state.planning
    calls = []
    def bad(turn, brief, context):
        calls.append(1)
        script = planner.__class__.mock_result(planner, turn, brief, context)['cards'][0]
        return {'reply': '错误的第二个候选', 'cards': [script, {**script, 'start': 'foreign-pose'}]}
    monkeypatch.setattr(planner, 'mock_result', bad)
    result = turn(client, batch['id'])
    assert result['job']['status'] == 'failed' and not result['cards'] and len(calls) == 1
    assert len(result['messages']) == 1


def test_single_worker_and_edit_lock_during_model_call(client, monkeypatch):
    batch = create(client)
    planner = client.app.state.planning
    release = threading.Event()
    original = planner.mock_result
    monkeypatch.setattr(planner, 'mock_result', lambda *args: (release.wait(3), original(*args))[1])
    try:
        a = client.post('/api/planning/batches/' + batch['id'] + '/messages', json={'text': '生成'},
                        headers={'Idempotency-Key': 'first'})
        assert a.status_code == 200
        b = client.post('/api/planning/batches/' + batch['id'] + '/messages', json={'text': '重复'},
                        headers={'Idempotency-Key': 'second'})
        assert b.status_code == 409
        assert client.put('/api/planning/batches/' + batch['id'] + '?version=1', json=batch['brief']).status_code == 409
    finally:
        release.set()
    assert wait(client, batch['id'])['job']['status'] == 'completed'


def test_reference_change_blocks_confirmation_and_export_until_manual_recheck(client):
    batch, card = confirmed(client)
    obj = client.service.store.put(io.BytesIO(b'new-reference'), 100)
    with client.service.db.transaction() as db:
        p = db.get(Entity, 'A')
        client.service.db.change(p, {**p.data, 'reference': obj})
    assert client.get('/api/planning/cards/' + card['id'] + '/export').status_code == 409
    result = client.post('/api/planning/cards/' + card['id'] + '/state', json={'version': card['version'], 'action': 'confirm'})
    assert result.status_code == 409
    saved = client.put('/api/planning/cards/' + card['id'], json={'version': card['version'], 'script': card['script']})
    assert saved.status_code == 200
    fresh = action(client, saved.json(), 'confirm')
    assert client.get('/api/planning/cards/' + fresh['id'] + '/export').status_code == 200


def test_import_prefills_existing_pipeline_and_keeps_manual_confirmation(client, monkeypatch):
    batch, card = confirmed(client)
    service = client.service
    service.pipeline.put = lambda *a: None
    prep = client.post('/api/planning/cards/' + card['id'] + '/import-batch', headers={'Idempotency-Key': 'upload1'})
    assert prep.status_code == 200, prep.text
    assert client.post('/api/planning/cards/' + card['id'] + '/import-batch', headers={'Idempotency-Key': 'upload1'}).json() == prep.json()
    from backend import media
    monkeypatch.setattr(media, 'probe', lambda p: {'width': 320, 'height': 240, 'fps': 25, 'frame_count': 75, 'duration': 3})
    uploaded = client.post(f"/api/import-batches/{prep.json()['batch_id']}/items/plannedvideo", files={'file': ('成品.mp4', b'fake', 'video/mp4')})
    assert uploaded.status_code == 200, uploaded.text
    asset = uploaded.json()
    assert not asset['confirmed'] and not asset['enabled'] and asset['start'] == 'A'
    assert asset['description'] == card['script']['group_description']
    assert asset['group_id'] == prep.json()['group_id']
    value = detail(client, batch['id'])
    assert len(value['assets']) == 1 and value['assets'][0]['asset']['id'] == asset['id']
    bad = client.post('/api/planning/cards/' + card['id'] + '/assets', json={'asset_id': asset['id'], 'action': 'accept'})
    assert bad.status_code == 409
    with service.db.transaction() as db:
        row = db.get(Entity, asset['id'])
        service.db.change(row, {**row.data, 'confirmed': True, 'media_state': 'ready'}, 'available')
    good = client.post('/api/planning/cards/' + card['id'] + '/assets', json={'asset_id': asset['id'], 'action': 'accept', 'note': '实际首尾已对照'})
    assert good.status_code == 200 and good.json()['status'] == 'imported'
    rejected = client.post('/api/planning/cards/' + card['id'] + '/assets', json={'asset_id': asset['id'], 'action': 'reject', 'note': '动作不自然'})
    assert rejected.json()['status'] == 'review'
    assert detail(client, batch['id'])['assets'][0]['note'] == '动作不自然'


def test_invalid_pose_group_duration_and_unconfigured_service(client):
    seed(client)
    bad = client.post('/api/planning/batches', json={'avatar_id': 'avatar', 'title': 'x', 'requirements': 'y', 'pose_ids': ['missing']})
    assert bad.status_code == 409
    batch = create(client)
    card = turn(client, batch['id'])['cards'][0]
    values = copy.deepcopy(card['script'])
    values['target_seconds'] = 60
    assert client.put('/api/planning/cards/' + card['id'], json={'version': card['version'], 'script': values}).status_code == 409
    client.service.simulation = False
    bad = client.post('/api/planning/batches/' + batch['id'] + '/messages', json={'text': '使用已有模型'}, headers={'Idempotency-Key': 'not-configured'})
    assert bad.status_code == 409
    client.service.simulation = True


def test_restart_releases_working_state_without_automatic_retry(client):
    batch = create(client)
    with client.service.db.transaction() as db:
        row = db.get(Entity, batch['id'])
        client.service.db.change(row, status='working')
        client.service.db.add(db, 'planning_job', {}, 'working', batch['id'])
    client.app.state.planning.initialize()
    result = detail(client, batch['id'])
    assert result['batch']['status'] == 'open' and result['job']['status'] == 'failed'
    assert '未自动重试' in result['batch']['error']


def test_planning_structured_http_reuses_transport_and_budget(monkeypatch):
    requests = []
    original = httpx.Client
    def handle(request):
        import json
        requests.append((request.headers['Authorization'], json.loads(request.content)))
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {'content': '{"reply":"先讨论","cards":[]}'}}]})
    monkeypatch.setattr(httpx, 'Client', lambda *a, **k: original(*a, transport=httpx.MockTransport(handle), **k))
    result = DeepSeek('http://test', 'existing', 'existing-key').structured('策划规则', {'text': '规划'})
    assert result['reply'] == '先讨论'
    assert requests[0][0] == 'Bearer existing-key' and requests[0][1]['model'] == 'existing'
    assert requests[0][1]['max_tokens'] == 4096
    with pytest.raises(ValueError, match='预算'):
        DeepSeek('http://test', 'existing', 'existing-key').structured('规则', {'text': '长' * 20000}, 8192)
    assert len(requests) == 1


def test_discarded_card_cannot_export_or_resume_generation_without_reselection(client):
    batch, card = confirmed(client)
    dropped = action(client, card, 'discard')
    assert client.get('/api/planning/cards/' + card['id'] + '/export').status_code == 409
    bad = client.post('/api/planning/cards/' + card['id'] + '/state', json={'action': 'waiting', 'version': dropped['version']})
    assert bad.status_code == 409
    selected = action(client, dropped, 'select')
    assert selected['confirmed_revision'] is None


def test_target_group_must_match_owner_and_shared_rules(client):
    batch = create(client)
    card = turn(client, batch['id'])['cards'][0]
    with client.service.db.transaction() as db:
        db.add(VideoGroup(id='foreign', avatar_id='other', name='外部组', data={}))
    script = {**card['script'], 'group_id': 'foreign'}
    response = client.put('/api/planning/cards/' + card['id'], json={'version': card['version'], 'script': script})
    assert response.status_code == 409
    assert detail(client, batch['id'])['cards'][0]['script']['group_id'] == ''


def test_planning_writes_require_control_auth_and_empty_candidate_cannot_confirm(client):
    batch = create(client)
    card = turn(client, batch['id'])['cards'][0]
    with client.service.db.transaction() as db:
        row = db.get(Entity, card['id'])
        client.service.db.change(row, {**row.data, 'script': {**row.data['script'],
                                                             'prompt': '', 'group_description': ''}})
    updated = detail(client, batch['id'])['cards'][0]
    response = client.post('/api/planning/cards/' + card['id'] + '/state',
                           json={'version': updated['version'], 'action': 'confirm'})
    assert response.status_code == 409
    denied = client.post('/api/planning/batches/' + batch['id'] + '/messages', json={'text': '生成'},
                         headers={'x-control-token': 'wrong', 'Idempotency-Key': 'unauthorized'})
    assert denied.status_code == 403
