"""素材策划 MCP 接口：规则凭证、查询、写入、行级编辑和试运行。"""
import copy

from backend.h3_validation import mock_prompt
from test_core import client, seed  # noqa: F401  pytest 复用隔离客户端与种子数据


def call(client, tool, payload):
    response = client.post('/api/mcp/' + tool, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def batch(client, **extra):
    seed(client)
    values = {'avatar_id': 'avatar', 'title': 'MCP批次', 'requirements': '补少量自然待机',
              'pose_ids': ['A'], 'pose_notes': {'A': '正面坐姿'}, 'duration_min': 1,
              'duration_max': 6, 'max_candidates': 5, **extra}
    data = call(client, 'write', {'action': 'create_batch', 'avatar_id': 'avatar', 'payload': values})
    assert not data.get('isError'), data
    return data['batch']


def script(seconds=3, prompt=None, **extra):
    return {'name': '正面轻点头', 'purpose': 'idle', 'category': '普通待机', 'emotion': '平静',
            'start': 'A', 'end': 'A', 'allow_speech': True, 'target_seconds': seconds,
            'reason': '适合长时间待机', 'process': '轻微吸气后点头一次', 'constraints': '固定机位与光照',
            'prompt': mock_prompt(seconds) if prompt is None else prompt,
            'group_description': '人物正面坐姿，轻微点头后停稳，机位不变',
            'has_original_audio': False, 'original_audio_types': [],
            'original_audio_description': '全时段安静', **extra}


def token(client):
    data = call(client, 'query', {'action': 'skill'})
    assert not data.get('isError'), data
    return data['rules_token']


def test_skill_returns_rules_and_token(client):
    data = call(client, 'query', {'action': 'skill'})
    assert data['skill_id'] == 'planning_rules'
    assert data['rules_token'].startswith('rt_')
    assert data['checks'] and data['limits']['generate_seconds_max'] == 7
    assert '首尾帧' in data['content']


def test_create_batch_rejects_over_seven_seconds(client):
    seed(client)
    data = call(client, 'write', {'action': 'create_batch', 'avatar_id': 'avatar', 'payload': {
        'title': '超长', 'requirements': '测试', 'pose_ids': ['A'], 'duration_max': 9}})
    assert data['isError']
    assert data['error']['issues'][0]['code'] == 'DURATION_EXCEEDED'


def test_save_cards_requires_rules_token(client):
    row = batch(client)
    data = call(client, 'write', {'action': 'save_cards', 'batch_id': row['id'],
                                  'payload': {'cards': [{'script': script()}]}})
    assert data['isError'] and data['error']['code'] == 'RULES_NOT_READ'


def test_save_cards_then_list_and_detail(client):
    row = batch(client)
    created = call(client, 'write', {'action': 'save_cards', 'batch_id': row['id'],
                                     'rules_token': token(client),
                                     'payload': {'cards': [{'script': script()}]}})
    assert created['cards_created'], created
    card_id = created['cards_created'][0]['card_id']
    listed = call(client, 'query', {'action': 'list', 'resource': 'card', 'avatar_id': 'avatar'})
    assert listed['total'] == 1 and listed['items'][0]['card_id'] == card_id
    detail = call(client, 'query', {'action': 'detail', 'resource': 'card', 'avatar_id': 'avatar', 'id': card_id})
    assert detail['item']['prompts'][0]['prompt_id'] == 'prompt-1'
    assert 'First-last-frame' in detail['item']['prompts'][0]['content']


def test_save_cards_dry_run_does_not_write(client):
    row = batch(client)
    result = call(client, 'write', {'action': 'save_cards', 'batch_id': row['id'], 'dry_run': True,
                                    'rules_token': token(client),
                                    'payload': {'cards': [{'script': script()}]}})
    assert result['dry_run'] and result['valid']
    listed = call(client, 'query', {'action': 'list', 'resource': 'card', 'avatar_id': 'avatar'})
    assert listed['total'] == 0


def test_edit_prompt_line_mismatch_and_ambiguous(client):
    row = batch(client)
    created = call(client, 'write', {'action': 'save_cards', 'batch_id': row['id'],
                                     'rules_token': token(client),
                                     'payload': {'cards': [{'script': script()}]}})
    card_id = created['cards_created'][0]['card_id']
    detail = call(client, 'query', {'action': 'detail', 'resource': 'card', 'avatar_id': 'avatar', 'id': card_id})
    prompt = detail['item']['prompts'][0]
    lines = prompt['content'].split('\n')
    target = next((n for n, line in enumerate(lines, 1) if 'No cuts or teleportation' in line), None)
    assert target
    mismatch = call(client, 'write', {'action': 'edit_prompt', 'card_id': card_id, 'prompt_id': 'prompt-1',
                                      'expected_version': detail['item']['version'],
                                      'expected_prompt_revision': prompt['revision'],
                                      'rules_token': token(client), 'operation': 'replace_text',
                                      'line_no': target, 'expected_line': '不一致', 'old_text': 'No',
                                      'new_text': 'NO'})
    assert mismatch['error']['code'] == 'LINE_MISMATCH'
    ambiguous = call(client, 'write', {'action': 'edit_prompt', 'card_id': card_id, 'prompt_id': 'prompt-1',
                                       'expected_version': detail['item']['version'],
                                       'expected_prompt_revision': prompt['revision'],
                                       'rules_token': token(client), 'operation': 'replace_text',
                                       'line_no': target, 'expected_line': lines[target - 1],
                                       'old_text': 'No', 'new_text': 'NO'})
    assert ambiguous['error']['code'] == 'AMBIGUOUS_MATCH'


def test_edit_prompt_replaces_only_target_line(client):
    row = batch(client)
    created = call(client, 'write', {'action': 'save_cards', 'batch_id': row['id'],
                                     'rules_token': token(client),
                                     'payload': {'cards': [{'script': script()}]}})
    card_id = created['cards_created'][0]['card_id']
    detail = call(client, 'query', {'action': 'detail', 'resource': 'card', 'avatar_id': 'avatar', 'id': card_id})
    prompt = detail['item']['prompts'][0]
    lines = prompt['content'].split('\n')
    target = next((n for n, line in enumerate(lines, 1) if 'gently nod' in line), None)
    assert target
    result = call(client, 'write', {'action': 'edit_prompt', 'card_id': card_id, 'prompt_id': 'prompt-1',
                                    'expected_version': detail['item']['version'],
                                    'expected_prompt_revision': prompt['revision'],
                                    'rules_token': token(client), 'operation': 'replace_text',
                                    'line_no': target, 'expected_line': lines[target - 1],
                                    'old_text': 'gently nod', 'new_text': 'slowly nod'})
    assert not result.get('isError'), result
    after = call(client, 'query', {'action': 'detail', 'resource': 'card', 'avatar_id': 'avatar', 'id': card_id})
    new_lines = after['item']['prompts'][0]['content'].split('\n')
    assert new_lines[target - 1] == lines[target - 1].replace('gently nod', 'slowly nod')
    assert [n for n, line in enumerate(new_lines, 1) if line != lines[n - 1]] == [target]


def test_update_public_fields_without_token(client):
    row = batch(client)
    created = call(client, 'write', {'action': 'save_cards', 'batch_id': row['id'],
                                     'rules_token': token(client),
                                     'payload': {'cards': [{'script': script()}]}})
    card_id = created['cards_created'][0]['card_id']
    detail = call(client, 'query', {'action': 'detail', 'resource': 'card', 'avatar_id': 'avatar', 'id': card_id})
    changed = copy.deepcopy(detail['item']['script'])
    changed['name'] = '改名后的策略'
    result = call(client, 'write', {'action': 'save_cards', 'batch_id': row['id'], 'payload': {'updates': [
        {'card_id': card_id, 'version': detail['item']['version'], 'script': changed}]}})
    assert not result.get('isError'), result
    after = call(client, 'query', {'action': 'detail', 'resource': 'card', 'avatar_id': 'avatar', 'id': card_id})
    assert after['item']['name'] == '改名后的策略'


def test_stdio_protocol_exposes_two_tools():
    from backend.mcp_stdio import handle
    init = handle(None, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
    assert init['result']['protocolVersion']
    listing = handle(None, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
    assert [tool['name'] for tool in listing['result']['tools']] == ['query_materials', 'write_materials']
    missing = handle(None, {'jsonrpc': '2.0', 'id': 3, 'method': 'unknown/method'})
    assert missing['error']['code'] == -32601


def test_set_state_confirm_and_scope_isolation(client):
    row = batch(client)
    created = call(client, 'write', {'action': 'save_cards', 'batch_id': row['id'],
                                     'rules_token': token(client),
                                     'payload': {'cards': [{'script': script()}]}})
    card_id = created['cards_created'][0]['card_id']
    detail = call(client, 'query', {'action': 'detail', 'resource': 'card', 'avatar_id': 'avatar', 'id': card_id})
    result = call(client, 'write', {'action': 'set_state', 'card_id': card_id,
                                    'expected_version': detail['item']['version'],
                                    'payload': {'state': 'confirm'}})
    assert not result.get('isError'), result
    assert result['card']['status'] == 'confirmed'
    missing = call(client, 'query', {'action': 'detail', 'resource': 'card', 'avatar_id': 'avatar',
                                     'id': 'not-exist'})
    assert missing['error']['code'] == 'NOT_FOUND'
