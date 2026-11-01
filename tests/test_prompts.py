"""核心提示词版本、任务冻结与请求透明度；不调用线上模型。"""
import json
import threading
import httpx

from backend.adapters import DeepSeek, SYSTEM, READ_COMMENT_RULE, TTS_INSTRUCT_RULE, SOURCE_AUDIO_RULE, decision_messages
from backend.database import Entity
from backend.prompts import current
from test_core import client, seed, started, send, ready_task
from test_planning import create, turn, wait


def get(client, id='live'):
    return next(p for p in client.get('/api/prompts').json()['items'] if p['id'] == id)


def save(client, content, id='live', version=None):
    return client.put('/api/prompts/' + id, json={
        'version': get(client, id)['version'] if version is None else version,
        'content': content, 'note': '专项验证'})


def test_read_comment_rule_is_additive_and_preserves_json_contract(client):
    assert SYSTEM.endswith('\n\n' + READ_COMMENT_RULE)
    assert '只输出JSON对象' in SYSTEM.removesuffix('\n\n' + READ_COMMENT_RULE)
    assert 'segments的text' in READ_COMMENT_RULE
    assert 'skip仍保持segments为空' in READ_COMMENT_RULE
    old = '原有自定义提示词\n保持人设与编排规则'
    save(client, old)
    assert save(client, old + '\n\n' + READ_COMMENT_RULE).status_code == 200
    assert get(client)['content'].removesuffix('\n\n' + READ_COMMENT_RULE) == old
    revisions = client.get('/api/prompts/live/history').json()
    assert revisions[1]['content'] == old


def test_tone_rule_only_appends_to_custom_template_and_uses_group_metadata():
    custom = '原有规则逐字保留\n先读弹幕并保持人物身份'
    actions = [{'id': 'g', 'category': '普通说话', 'emotions': ['开心'], 'description': '微笑着挥手'}]
    snapshot = {'llm_system_prompt': custom, 'persona': '人物', 'memory_rounds': 1,
                'voice_params': {'instruct': '自然清晰'}, 'actions': actions}
    messages = decision_messages('你好', snapshot, [])
    assert messages[0]['content'] == custom + '\n\n' + TTS_INSTRUCT_RULE + '\n\n' + SOURCE_AUDIO_RULE + '\n人设：人物'
    context = json.loads(messages[1]['content'])
    assert context['actions'] == actions and context['tts_voice_style'] == '自然清晰'
    assert snapshot['llm_system_prompt'] == custom
    snapshot['llm_system_prompt'] += '\n\n' + TTS_INSTRUCT_RULE
    assert decision_messages('你好', snapshot, [])[0]['content'].count(TTS_INSTRUCT_RULE) == 1


def test_defaults_and_auxiliary_are_read_only_until_saved(client):
    data = client.get('/api/prompts').json()
    assert len(data['items']) == 2
    assert get(client)['content'] == SYSTEM
    assert get(client)['version'] == 0
    assert len(data['auxiliary']) == 7
    from backend.adapters import CHAIN_RULE
    assert any(item['content'] == CHAIN_RULE for item in data['auxiliary'])
    with client.service.db.transaction() as db:
        assert not client.service.db.list(db, 'system_prompt')


def test_planning_stability_rule_preserves_custom_text_and_is_idempotent(client):
    from backend.planning_prompt import (STABILITY_PROTOCOL, IDLE_BREATHING_PROTOCOL, EMOTION_PROTOCOL,
                                         VARIANT_PROTOCOL, PAGE_INDEX_PROTOCOL, SILENT_AUDIO_PROTOCOL,
                                         PROMPT_CONTEXT_PROTOCOL)
    original = '自定义原文\n保持现有结构'
    assert save(client, original, 'planning').status_code == 200
    effective = get(client, 'planning')['content']
    assert effective == original + '\n\n' + STABILITY_PROTOCOL + '\n\n' + IDLE_BREATHING_PROTOCOL + '\n\n' + EMOTION_PROTOCOL + '\n\n' + VARIANT_PROTOCOL + '\n\n' + PAGE_INDEX_PROTOCOL + '\n\n' + SILENT_AUDIO_PROTOCOL + '\n\n' + PROMPT_CONTEXT_PROTOCOL
    assert save(client, effective, 'planning').status_code == 200
    assert get(client, 'planning')['content'].count(STABILITY_PROTOCOL.strip()) == 1
    assert get(client, 'planning')['content'].count(IDLE_BREATHING_PROTOCOL.strip()) == 1
    assert get(client, 'planning')['content'].count(EMOTION_PROTOCOL.strip()) == 1
    assert get(client, 'planning')['content'].count(VARIANT_PROTOCOL.strip()) == 1
    assert get(client, 'planning')['content'].count(PAGE_INDEX_PROTOCOL.strip()) == 1
    assert get(client, 'planning')['content'].count(SILENT_AUDIO_PROTOCOL.strip()) == 1
    assert get(client, 'planning')['content'].count(PROMPT_CONTEXT_PROTOCOL.strip()) == 1
    assert all(emotion in EMOTION_PROTOCOL for emotion in ('平静', '开心', '安慰', '疑问', '惊讶'))
    assert '不能只换标签' in EMOTION_PROTOCOL


def test_versions_stale_writes_default_and_history_restore(client):
    default = get(client)['content']
    first = save(client, '第一版规则').json()
    assert first['version'] == 1 and first['content'] == '第一版规则'
    assert save(client, '过期覆盖', version=0).status_code == 409
    assert save(client, '第二版规则').json()['version'] == 2
    history = client.get('/api/prompts/live/history').json()
    assert [h['revision'] for h in history] == [2, 1, 0]
    assert history[-1]['content'] == default
    assert save(client, history[1]['content']).json()['version'] == 3
    assert save(client, default).json()['version'] == 4
    with client.service.db.transaction() as db:
        assert current(db, 'live')['content'] == default
    assert get(client, 'planning')['version'] == 0


def test_prompt_validation_and_control_token(client):
    assert save(client, '   ').status_code == 422
    assert save(client, 'x' * 40001).status_code == 422
    assert save(client, 'x', version=True).status_code == 422
    assert client.put('/api/prompts/unknown', json={'version': 0, 'content': 'x'}).status_code == 422
    response = client.put('/api/prompts/live', headers={'x-control-token': 'wrong'},
                          json={'version': 0, 'content': 'x'})
    assert response.status_code == 403


def test_live_preview_uses_draft_without_saving_and_matches_actual_builder(client):
    seed(client)
    result = client.post('/api/prompts/live/preview', json={
        'avatar_id': 'avatar', 'text': '你好', 'content': '草稿规则'}).json()
    assert result['draft'] and result['messages'][0]['content'] == '草稿规则\n\n' + TTS_INSTRUCT_RULE + '\n\n' + SOURCE_AUDIO_RULE + '\n人设：简短陪聊'
    assert json.loads(result['messages'][1]['content'])['text'] == '你好'
    assert get(client)['content'] == SYSTEM
    assert client.get('/api/prompts/traces').json() == []
    assert client.post('/api/prompts/live/preview', json={'avatar_id': 'foreign'}).status_code == 409


def test_live_task_freezes_prompt_and_records_trimmed_request(client):
    save(client, '直播第一版')
    started(client)
    message = send(client).json()
    task = ready_task(client)
    save(client, '直播第二版')
    detail = client.get('/api/messages/' + message['id']).json()['task']
    assert detail['snapshot']['llm_system_prompt'] == '直播第一版'
    trace = client.get('/api/prompts/traces/' + task['id']).json()
    assert trace['messages'][0]['content'].startswith('直播第一版\n\n' + TTS_INSTRUCT_RULE + '\n\n' + SOURCE_AUDIO_RULE + '\n人设：')
    assert trace['simulation']
    assert trace['prompt_version'].endswith('/r1')
    assert any(r['id'] == task['id'] for r in client.get('/api/prompts/traces').json())


def test_real_live_adapter_uses_frozen_template(monkeypatch):
    sent = []
    def handle(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop',
            'message': {'content': '{"decision":"skip","segments":[]}'}}]})
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda *a, **k: original(*a, transport=httpx.MockTransport(handle), **k))
    snapshot = {'persona': '人物', 'memory_rounds': 1, 'llm_system_prompt': '冻结规则'}
    DeepSeek('http://test', 'model', 'key').decide('你好', snapshot, [{'reply': '旧'}, {'reply': '新'}])
    assert sent[0]['messages'] == decision_messages('你好', snapshot, [{'reply': '旧'}, {'reply': '新'}])
    assert sent[0]['messages'][0]['content'] == '冻结规则\n\n' + TTS_INSTRUCT_RULE + '\n\n' + SOURCE_AUDIO_RULE + '\n人设：人物'
    assert json.loads(sent[0]['messages'][1]['content'])['memory'] == [{'reply': '新'}]


def test_planning_freezes_prompt_during_running_request(client, monkeypatch):
    batch = create(client)
    save(client, '策划第一版', 'planning')
    service = client.service
    service.simulation = False
    key = service.vault.put('secret-not-for-preview')
    with service.db.transaction() as db:
        row = db.get(Entity, 'llm')
        row.data = {**row.data, 'provider': 'deepseek', 'endpoint': 'http://test', 'model': 'test', 'key_ref': key}
    gate, entered, captured = threading.Event(), threading.Event(), []
    def structured(self, system, data, budget):
        captured.append((system, data)); entered.set()
        assert gate.wait(5)
        return {'reply': '讨论', 'cards': []}
    monkeypatch.setattr(DeepSeek, 'structured', structured)
    response = client.post('/api/planning/batches/' + batch['id'] + '/messages',
                           json={'text': '请讨论', 'mode': 'discuss'}, headers={'Idempotency-Key': 'freeze-prompt'})
    try:
        assert response.status_code == 200 and entered.wait(3)
        save(client, '策划第二版', 'planning')
    finally:
        gate.set()
    result = wait(client, batch['id'])
    assert result['job']['status'] == 'completed'
    trace = client.get('/api/prompts/traces/' + response.json()['job_id']).json()
    assert captured[0][0].startswith('策划第一版\n\n')
    assert '策划第二版' not in captured[0][0]
    assert trace['messages'][0]['content'] == captured[0][0]
    assert json.loads(trace['messages'][1]['content']) == captured[0][1]
    assert 'secret-not-for-preview' not in str(trace)
    assert trace['prompt_version'].endswith('/r1')
    service.simulation = True


def test_planning_preview_is_marked_example_and_old_trace_is_explicit(client):
    seed(client)
    result = client.post('/api/prompts/planning/preview', json={'text': '讨论动作'}).json()
    assert json.loads(result['messages'][1]['content'])['brief'] is None
    assert '示例' in result['explanation']
    assert client.get('/api/prompts/traces/unknown').status_code == 409


def test_live_preview_contains_named_scene_and_only_its_pose_text(client):
    seed(client)
    scene = client.post('/api/scenes', json={'avatar_id': 'avatar', 'name': '客厅',
        'appearance': '蓝色衬衫，短发', 'background': '左侧窗户，身后书架'}).json()
    client.post('/api/avatars/avatar/scene', json={'scene_id': scene['id']})
    with client.service.db.transaction() as db:
        pose = next(p for p in client.service.db.list(db, 'pose') if p.data.get('scene_id') == scene['id'])
        pose.data = {**pose.data, 'description': '双手在桌上，目视前方'}
    result = client.post('/api/prompts/live/preview', json={'avatar_id': 'avatar', 'text': '你好'}).json()
    context = json.loads(result['messages'][1]['content'])
    assert result['messages'][0]['content'].endswith('人设：简短陪聊')
    assert context['avatar_context'] == {'id': 'avatar', 'name': '测试人物'}
    assert context['scene_context']['name'] == '客厅'
    assert context['scene_context']['appearance'] == '蓝色衬衫，短发'
    assert context['scene_context']['background'] == '左侧窗户，身后书架'
    assert len(context['pose_context']) == 1
    assert context['pose_context'][0]['description'] == '双手在桌上，目视前方'
    assert 'reference' not in context['pose_context'][0]


def test_live_task_scene_context_is_frozen_when_accepted(client):
    started(client)
    with client.service.db.transaction() as db:
        avatar = db.get(Entity, 'avatar')
        avatar.data = {**avatar.data, 'legacy_scene': {'appearance': '白色上衣', 'background': '初始房间'}}
    message = send(client).json()
    ready_task(client)
    task = client.get('/api/messages/'+message['id']).json()['task']
    assert task['snapshot']['scene_context']['background'] == '初始房间'
    with client.service.db.transaction() as db:
        avatar = db.get(Entity, 'avatar')
        avatar.data = {**avatar.data, 'legacy_scene': {'appearance': '黑色上衣', 'background': '另一个房间'}}
    frozen = client.get('/api/messages/'+message['id']).json()['task']['snapshot']
    context = json.loads(decision_messages('你好', frozen, [])[1]['content'])
    assert context['scene_context']['background'] == '初始房间'
    assert context['scene_context']['appearance'] == '白色上衣'
