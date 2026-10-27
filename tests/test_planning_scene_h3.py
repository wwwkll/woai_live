"""场景归属、完整文字策划输入、H3返修及批量/单条修改的隔离验证；不调用真实模型。"""
import copy
import json
import pytest

from backend.adapters import DeepSeek
from backend.database import Entity
from backend.h3_validation import errors, mock_prompt
from backend.schemas import Avatar
from backend.planning import normalize_model_result, PlanResult
from test_core import client
from test_planning import create, turn, list_update


def test_inventory_cross_batch_deduplicates_groups_and_omits_scripts(client):
    from backend.planning import Planning
    first = create(client)
    result = turn(client, first['id'])
    card = result['cards'][0]
    second = create(client)
    with client.service.db.transaction() as db:
        planning = Planning(client.service)
        inventory = planning.inventory(db, 'avatar', '')
        summary = next(p for p in inventory['plans'] if p['id'] == card['id'])
        assert summary['has_video'] is False
        assert 'prompt' not in summary and 'process' not in summary
        from backend.database import VideoGroup
        db.add(VideoGroup(id='inventory-group', avatar_id='avatar', name='安静待机', data={'scene_id': ''}))
        row = db.get(Entity, card['id'])
        row.data = {**row.data, 'import_group_id': 'inventory-group'}
        client.service.db.add(db, 'asset', {'avatar_id': 'avatar', 'scene_id': '', 'object': {'key': 'fake'}},
                              'available', id='inventory-video')
        db.get(Entity, 'inventory-video').group_id = 'inventory-group'
        client.service.db.add(db, 'planning_asset', {'asset_id': 'inventory-video',
            'script_revision': row.data['script_revision']}, 'review', row.id)
    context = json.loads(turn(client, second['id'], 'discuss')['job']['prompt_messages'][1]['content'])
    inventory = context['inventory']
    group = next(g for g in inventory['groups'] if g['id'] == 'inventory-group')
    assert group['has_video'] is True and group['video_count'] == 1
    assert group['planning_refs'][0]['current_video_count'] == 1
    assert card['id'] not in {p['id'] for p in inventory['plans']}
    assert 'prompt' not in json.dumps(inventory)
    with client.service.db.transaction() as db:
        row = db.get(Entity, card['id'])
        row.data = {**row.data, 'script_revision': row.data['script_revision'] + 1}
        inventory = Planning(client.service).inventory(db, 'avatar', '')
        group = next(g for g in inventory['groups'] if g['id'] == 'inventory-group')
        assert group['has_video'] is True
        assert group['planning_refs'][0]['current_video_count'] == 0
        db.get(Entity, 'inventory-video').status = 'removed'
    with client.service.db.transaction() as db:
        inventory = Planning(client.service).inventory(db, 'avatar', '')
        group = next(g for g in inventory['groups'] if g['id'] == 'inventory-group')
        assert group['has_video'] is False


def configure_real_stub(client):
    service = client.service
    ref = service.vault.put('test-only-key')
    with service.db.transaction() as db:
        row = db.get(Entity, 'llm')
        row.data = {**row.data, 'provider': 'deepseek', 'endpoint': 'http://test', 'model': 'vision-stub', 'key_ref': ref}
    service.simulation = False


def test_scene_form_fields_version_and_idle_round_trip(client):
    create(client)
    service = client.service
    with service.db.transaction() as db:
        avatar = service.avatar(db, 'avatar')
        values = {k: v for k, v in avatar.data.items() if k in Avatar.model_fields}
    service.save_avatar({**values, 'initial_idle': 'a'}, 'avatar')
    response = client.post('/api/scenes', json={'avatar_id': 'avatar', 'name': '客厅',
        'appearance': '白色衬衫，短发', 'background': '窗在左侧，沙发在后方'})
    assert response.status_code == 200
    scene = response.json()
    assert scene['appearance'] == '白色衬衫，短发'
    assert client.post('/api/avatars/avatar/scene', json={'scene_id': scene['id']}).json()['initial_idle'] == ''
    assert client.post('/api/avatars/avatar/scene', json={'scene_id': ''}).json()['initial_idle'] == 'a'
    assert client.put('/api/scenes/'+scene['id'], json={'avatar_id': 'avatar', 'name': '客厅',
        'appearance': '新服装', 'background': '新背景', 'version': scene['version']}).status_code == 200
    assert client.put('/api/scenes/'+scene['id'], json={'avatar_id': 'avatar', 'name': '客厅',
        'version': scene['version']}).status_code == 409
    assert client.post('/api/scenes', json={'avatar_id': 'avatar', 'name': '过长', 'appearance': '长'*4001}).status_code == 409
    assert client.put('/api/scenes/__legacy__', json={'avatar_id': 'avatar', 'name': '历史待整理',
        'appearance': '历史服装', 'background': '历史背景'}).status_code == 200
    assert client.get('/api/scenes?avatar_id=avatar').json()['items'][0]['background'] == '历史背景'


def test_default_context_includes_all_scene_poses_and_scene_fields(client):
    batch = create(client)
    with client.service.db.transaction() as db:
        ref = db.get(Entity, 'A').data['reference']
        client.service.db.add(db, 'pose', {'name': '侧身', 'description': '头向左，双手放下',
            'avatar_id': 'avatar', 'scene_id': '', 'reference': ref}, id='B')
        avatar = db.get(Entity, 'avatar')
        avatar.data = {**avatar.data, 'legacy_scene': {'appearance': '蓝色外套', 'background': '客厅'}}
    data = turn(client, batch['id'], 'discuss')
    context = json.loads(data['job']['prompt_messages'][1]['content'])
    assert context['avatar']['name'] == '测试人物'
    assert context['scene']['appearance'] == '蓝色外套'
    assert {p['id'] for p in context['poses']} == {'A', 'B'}
    assert next(p for p in context['poses'] if p['id'] == 'B')['allowed'] is False
    assert set(context['tools']) == {'generate_materials', 'manage_materials', 'check_prompt_consistency', 'batch_check_prompt_consistency'}


def test_h3_validation_rejects_missing_fields_music_and_wrong_duration():
    prompt = mock_prompt(5)
    assert errors(prompt, 5) == []
    assert errors(prompt.replace('integrated_multimodal_description:', 'missing:'), 5)
    assert any('NO MUSICAL SCORE' in e for e in errors(prompt.replace('NO MUSICAL SCORE.', ''), 5))
    assert any('总时长' in e for e in errors(prompt, 6))
    assert errors(prompt.replace('N/A', 'cinematic music'), 5)


def test_non_json_model_output_is_available_for_structural_repair(monkeypatch):
    def invalid(*args):
        raise json.JSONDecodeError('invalid JSON', 'Here is a non-JSON response', 0)
    monkeypatch.setattr(DeepSeek, 'request_json', invalid)
    result = DeepSeek('http://test', 'test', 'test-only-key').structured('规则', {'text': '策划'})
    assert result == {'unparsed_model_output': 'Here is a non-JSON response'}


def test_invalid_h3_is_returned_to_model_then_committed_once(client, monkeypatch):
    batch = create(client)
    planner = client.app.state.planning
    calls = []
    script = {'name': '点头', 'purpose': 'idle', 'category': '普通说话', 'emotion': '平静',
        'start': 'A', 'end': 'A', 'allow_speech': True, 'target_seconds': 5,
        'process': '轻微点头后停稳', 'constraints': '固定人物和场景',
        'prompt': mock_prompt(5), 'group_description': '人物轻微点头后回到自然坐姿。'}
    configure_real_stub(client)
    def model(self, system, data, budget):
        calls.append(copy.deepcopy(data))
        return {'reply': '完成', 'cards': [{**script, 'prompt': '不合格'} if len(calls) == 1 else script]}
    monkeypatch.setattr(DeepSeek, 'structured', model)
    result = turn(client, batch['id'])
    assert result['job']['status'] == 'completed' and len(result['cards']) == 1
    assert len(calls) == 2 and calls[1]['validation_feedback']['errors']
    assert '_image_inputs' not in calls[1]
    assert all('reference' not in p for p in calls[1]['poses'])
    assert len(result['job']['validation_attempts']) == 2
    assert result['cards'][0]['script_revision'] == 1
    client.service.simulation = True


def test_repair_has_three_call_limit_and_never_commits_invalid_cards(client, monkeypatch):
    batch = create(client)
    configure_real_stub(client)
    calls = []
    def model(*args):
        calls.append(1)
        return {'reply': '错误', 'cards': [{'unexpected': True}]}
    monkeypatch.setattr(DeepSeek, 'structured', model)
    result = turn(client, batch['id'])
    assert result['job']['status'] == 'failed' and result['cards'] == [] and len(calls) == 3
    assert len(result['job']['validation_attempts']) == 3
    client.service.simulation = True


def test_delete_keeps_history_and_video_objects(client, monkeypatch):
    batch = create(client)
    card = turn(client, batch['id'])['cards'][0]
    monkeypatch.setattr(client.app.state.planning, 'mock_result', lambda *args: {
        'reply': '已放弃', 'deletes': [{'card_id': card['id'], 'version': card['version']}]})
    result = turn(client, batch['id'], 'edit_list', text='删除第一条')
    assert result['job']['status'] == 'completed'
    assert result['cards'][0]['status'] == 'discarded'
    assert len(client.get('/api/planning/cards/'+card['id']+'/revisions').json()) == 1
    with client.service.db.transaction() as db:
        assert db.get(Entity, 'a').status == 'available'


def test_single_modification_cannot_touch_other_cards(client, monkeypatch):
    batch = create(client)
    turn(client, batch['id'])
    cards = turn(client, batch['id'])['cards']
    planner = client.app.state.planning
    monkeypatch.setattr(planner, 'mock_result', lambda *args: {'reply': '越权修改',
        'updates': [list_update(cards[1], name='错误目标')]})
    result = turn(client, batch['id'], 'edit_one', cards[0], '修改当前条目的中文说明')
    assert result['job']['status'] == 'failed'
    assert [c['version'] for c in result['cards']] == [c['version'] for c in cards]
    monkeypatch.setattr(planner, 'mock_result', lambda *args: {'reply': '已修改',
        'updates': [list_update(cards[0], group_description='修改后的中文说明')]})
    result = turn(client, batch['id'], 'edit_one', cards[0], '修改当前条目的中文说明')
    assert result['job']['status'] == 'completed'
    assert result['cards'][0]['script']['group_description'] == '修改后的中文说明'
    assert result['cards'][1]['version'] == cards[1]['version']


def test_legacy_chinese_prompt_migration_is_idempotent_and_lossless(client):
    batch = create(client)
    card = turn(client, batch['id'])['cards'][0]
    original = '旧中文动作说明。'*100
    with client.service.db.transaction() as db:
        row = db.get(Entity, card['id'])
        row.data = {**row.data, 'prompt_format': '', 'script': {**row.data['script'], 'prompt': original}}
    client.app.state.planning.initialize()
    client.app.state.planning.initialize()
    result = client.get('/api/planning/batches/'+batch['id']).json()['cards'][0]
    assert result['script']['prompt'] == '' and result['legacy_description'] == original
    history = client.get('/api/planning/cards/'+card['id']+'/revisions').json()
    assert len(history) == 1 and history[0]['script']['prompt'] == original


def test_fl2va_rejects_reference_mode_dialogue_and_wrong_endpoints():
    text = mock_prompt(5)
    assert errors(text.replace('Picture 2', 'Picture 3'), 5)
    assert errors(text.replace('No dialogue.', '<d>[Chinese]你好</d>'), 5)
    assert errors(text.replace('[Shot 1]', '[Shot 2]'), 5)
    assert errors(text.replace('0.00 seconds', '1.00 seconds'), 5)
    assert errors(text.replace('5.00 seconds.', '4.00 seconds.'), 5)
    assert errors(text.replace('integrated_multimodal_description:', 'subject_definitions:'), 5)
    assert errors(text.replace('No dialogue.', 'No dialogue. The person says: "Hello".'), 5)


def test_fl2va_export_has_two_frame_slots_even_for_identical_pose(client):
    from test_planning import confirmed
    batch, card = confirmed(client)
    result = client.get('/api/planning/cards/'+card['id']+'/export').json()
    assert result['generation_mode'] == 'FL2VA'
    assert [p['role'] for p in result['frame_inputs']] == ['first_frame', 'last_frame']
    assert [p['picture'] for p in result['frame_inputs']] == ['Picture 1', 'Picture 2']
    assert result['frame_inputs'][0]['pose_id'] == result['frame_inputs'][1]['pose_id'] == 'A'
    with client.service.db.transaction() as db:
        row = db.get(Entity, card['id'])
        row.data = {**row.data, 'script': {**row.data['script'], 'prompt': 'subject_definitions: old reference mode'},
                    'prompts': [{**row.data['prompts'][0], 'content': 'subject_definitions: old reference mode'}]}
    assert client.get('/api/planning/cards/'+card['id']+'/export').status_code == 409


def test_legacy_reason_only_is_migrated_to_description_once(client):
    batch = create(client)
    card = turn(client, batch['id'])['cards'][0]
    with client.service.db.transaction() as db:
        row = db.get(Entity, card['id'])
        row.data = {**row.data, 'prompt_format': '', 'script': {**row.data['script'],
                    'prompt': '', 'group_description': '', 'reason': '旧版中文说明仅保存在理由中'}}
    client.app.state.planning.initialize()
    client.app.state.planning.initialize()
    current = client.get('/api/planning/batches/'+batch['id']).json()['cards'][0]
    assert current['script']['group_description'] == '旧版中文说明仅保存在理由中'
    assert current['script']['prompt'] == ''
    assert len(client.get('/api/planning/cards/'+card['id']+'/revisions').json()) == 1


def test_top_level_json_object_hint_is_compatible_without_mutating_raw():
    raw = {'type': 'json_object', 'reply': '只讨论，不改列表', 'cards': []}
    payload, notes = normalize_model_result(raw)
    assert PlanResult.model_validate(payload).reply == raw['reply']
    assert 'type' not in payload and raw['type'] == 'json_object' and notes


def test_model_edit_accepts_format_hint_and_keeps_raw_audit(client, monkeypatch):
    batch = create(client)
    card = turn(client, batch['id'])['cards'][0]
    monkeypatch.setattr(client.app.state.planning, 'mock_result', lambda *args: {
        'type': 'json_object', 'reply': '已修改中文说明',
        'updates': [list_update(card, group_description='小幅点头后自然停稳，保留原机位。')]})
    result = turn(client, batch['id'], 'edit_list', text='只修改中文说明')
    assert result['job']['status'] == 'completed' and len(result['cards']) == 1
    assert result['cards'][0]['script_revision'] == card['script_revision'] + 1
    attempt = result['job']['validation_attempts'][0]
    assert attempt['result']['type'] == 'json_object' and attempt['normalizations'] and not attempt['errors']


@pytest.mark.parametrize('extra', [{'type': 'delete'}, {'instruction': '覆盖全部'},
    {'type': 'json_object', 'tool_calls': []}, {'updates': [{'type': 'json_object'}]}])
def test_unknown_or_nested_extra_fields_remain_rejected(client, monkeypatch, extra):
    batch = create(client)
    monkeypatch.setattr(client.app.state.planning, 'mock_result', lambda *args: {'reply': '不合格结构', **extra})
    result = turn(client, batch['id'], 'edit_list', text='只讨论当前列表')
    assert result['job']['status'] == 'failed' and result['cards'] == []
    assert any('不允许额外字段' in e for e in result['job']['validation_attempts'][0]['errors'])


def test_manage_mode_extra_cards_reports_exact_constraint(client, monkeypatch):
    batch = create(client)
    card = turn(client, batch['id'])['cards'][0]
    monkeypatch.setattr(client.app.state.planning, 'mock_result', lambda *args: {
        'reply': '尝试新增', 'cards': [card['script']]})
    result = turn(client, batch['id'], 'edit_list', text='管理已有列表')
    errors = result['job']['validation_attempts'][0]['errors']
    assert any('edit_list' in e and '新增0条' in e for e in errors)
    assert len(result['cards']) == 1 and result['cards'][0]['version'] == card['version']
