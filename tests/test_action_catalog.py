"""F06全量目录、输入预算及组/分类意图回归，不调用真实模型。"""
import copy
import json
import httpx
import pytest

from backend.action_catalog import build_catalog
from backend.adapters import DeepSeek, ContextBudgetError, validate_decision, decision_messages, SYSTEM
from backend.choreography import plan
from backend.config import load, validate
from backend.database import Entity
from test_core import client, edge, started, send, ready_task


def test_stable_preference_precedes_freshness_but_preserves_explicit_intent():
    import random
    from backend.selection import choose_grouped
    stable = edge('stable')
    moving = edge('moving', end='B')
    assets = [stable, moving]
    picked, trace = choose_grouped(assets, assets, {'stable': 100}, ['stable'], random.Random(1),
                                  prefer_stable=True)
    assert picked['id'] == 'stable'
    assert trace['candidates'] == ['stable', 'moving']
    picked, _ = choose_grouped(assets, assets, {}, [], random.Random(1), prefer_stable=True,
                              llm_score=lambda a: float(a['id'] == 'moving'))
    assert picked['id'] == 'moving'
    picked, _ = choose_grouped([moving], assets, {}, [], random.Random(1), prefer_stable=True)
    assert picked['id'] == 'moving'


def decision(action):
    return {'decision': 'reply', 'segments': [{'id': 1, 'text': '你好', 'emotion': '平静', 'action': action}]}


def catalog_assets():
    return [edge(str(i), group_id='g' + str(i), name='视频' + str(i), category='挥手',
                 description=('完整介绍' * 50) + str(i)) for i in range(35)]


def test_group_catalog_skips_invalid_members_and_keeps_group_description():
    assets = catalog_assets()
    assets += [edge('disabled', group_id='g0', name='同组已停用', description='独有的第二段介绍',
                    object={'url': 'private'}, proxy={'key': 'private'}, enabled=False, duration=5),
               edge('unavailable', group_id='g0', name='同组未就绪', status='unavailable', duration=6),
               edge('silent', group_id='g0', name='同组无声', duration=4, allow_speech=False,
                    has_original_audio=True, original_audio_source='manual',
                    original_audio_types=['environment']),
               edge('broken', group_id='broken', name='只有无效素材', enabled=False, duration=7),
               edge('transition', group_id='t', purpose='transition', description='衔接介绍')]
    original = copy.deepcopy(assets)
    groups = build_catalog(assets)
    assert len(groups) == 36
    assert not any('videos' in group for group in groups)
    assert 'broken' not in {group['id'] for group in groups}
    g0 = next(g for g in groups if g['id'] == 'g0')
    assert g0['description'] == assets[0]['description']
    assert g0['video_count'] == 2
    assert (g0['duration_min'], g0['duration_max']) == (2, 4)
    assert (g0['speaking_duration_min'], g0['speaking_duration_max']) == (2, 2)
    assert (g0['silent_duration_min'], g0['silent_duration_max']) == (2, 4)
    assert g0['has_original_audio'] is True and g0['original_audio_confirmed'] is True
    assert g0['original_audio_types'] == ['environment']
    assert next(g for g in groups if g['id'] == 'g34')['description'] == assets[34]['description']
    transition = next(g for g in groups if g['id'] == 't')
    assert transition['description'] == '衔接介绍' and transition['silent_selectable']
    assert not transition['reply_selectable']
    assert 'private' not in json.dumps(groups) and assets == original


def test_legacy_saved_prompt_gets_group_catalog_rule_once():
    snapshot = {'persona': '人设', 'memory_rounds': 0, 'actions': [{'id': 'g', 'video_count': 1}],
                'llm_input_budget_bytes': 100000, 'llm_system_prompt': '旧保存模板，videos列出成员'}
    messages = decision_messages('你好', snapshot, [])
    assert '旧保存模板' in messages[0]['content']
    assert messages[0]['content'].count('【组级动作目录】') == 1
    snapshot['llm_system_prompt'] = SYSTEM
    assert '【组级动作目录】' not in decision_messages('你好', snapshot, [])[0]['content']


def test_accepted_task_freezes_current_avatar_group_catalog(client):
    started(client)
    with client.service.db.transaction() as db:
        for i, asset in enumerate(catalog_assets()):
            client.service.db.add(db, 'asset', {**{k: v for k, v in asset.items() if k not in ('id', 'status')},
                                              'avatar_id': 'avatar'}, 'available', id='full-' + str(i))
        client.service.db.add(db, 'asset', {**edge(), 'avatar_id': 'foreign', 'description': '不能泄露外部人物'},
                              'available', id='foreign-video')
        client.service.db.add(db, 'asset', {**edge(), 'description': '已删除不送模型'}, 'removed', id='removed-video')
    send(client)
    task = ready_task(client)
    snapshot = task['snapshot']
    assert snapshot['action_catalog_version'] == 2
    assert not any('videos' in g for g in snapshot['actions'])
    assert len(snapshot['actions']) == 36
    assert all('foreign' not in g['description'] and '已删除' not in g['description']
               for g in snapshot['actions'])
    full34 = next(g for g in snapshot['actions'] if g['description'].endswith('34'))
    assert full34['video_count'] == 1
    with client.service.db.transaction() as db:
        asset = db.get(Entity, 'full-34')
        client.service.db.change(asset, {**asset.data, 'description': '新介绍'})
    assert full34['description'] != '新介绍'


@pytest.mark.parametrize('action', [{'group_id': 'g34'}, {'category': '挥手'}])
def test_deepseek_receives_full_group_catalog_and_accepts_group_or_category(monkeypatch, action):
    sent = []
    catalog = build_catalog(catalog_assets())
    def handle(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {
            'content': json.dumps(decision(action))}}]})
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda *a, **k: original(*a, transport=httpx.MockTransport(handle), **k))
    result = DeepSeek('http://test', 'model', 'key').decide('你好', {'persona': '', 'memory_rounds': 0,
        'actions': catalog, 'action_catalog_version': 2, 'llm_input_budget_bytes': 128000}, [])
    payload = json.loads(sent[0]['messages'][1]['content'])
    assert payload['actions'] == catalog
    assert result['segments'][0]['action'] == action


@pytest.mark.parametrize('action', [{'group_id': 'foreign'}, {'category': '不存在'},
    {'asset_id': '0'}, {'group_id': 'g0', 'category': '挥手'}, {}])
def test_model_cannot_invent_directory_or_select_individual_member(action):
    with pytest.raises(ValueError):
        validate_decision(decision(action), build_catalog(catalog_assets()))


def test_budget_includes_full_catalog_and_playing_without_http_or_silent_truncation(monkeypatch):
    monkeypatch.setattr(httpx, 'Client', lambda *a, **k: pytest.fail('预算超限不应调用网络'))
    catalog = build_catalog(catalog_assets())
    snapshot = {'persona': '', 'memory_rounds': 3, 'actions': catalog, 'llm_input_budget_bytes': 8192}
    with pytest.raises(ContextBudgetError, match='当前人物动作目录.*字节'):
        DeepSeek('http://test', 'model', 'key').decide('你好', snapshot, [])
    assert len(snapshot['actions']) == 35
    with pytest.raises(ContextBudgetError):
        DeepSeek('http://test', 'model', 'key').decide('你好', {**snapshot, 'actions': []}, [], playing='长' * 4000)


def test_budget_drops_old_complete_memory_but_retains_full_directory(monkeypatch):
    sent = []
    def handle(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {
            'content': '{"decision":"skip","segments":[]}'}}]})
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda *a, **k: original(*a, transport=httpx.MockTransport(handle), **k))
    catalog = build_catalog([edge(description='完整介绍')])
    DeepSeek('http://test', 'model', 'key').decide('你好', {'persona': '', 'memory_rounds': 2,
        'actions': catalog, 'llm_input_budget_bytes': len(SYSTEM.encode('utf-8')) + 8192},
        [{'text': '旧' * 5000}, {'text': '新记忆'}])
    data = json.loads(sent[0]['messages'][1]['content'])
    assert data['memory'] == [{'text': '新记忆'}] and data['actions'] == catalog


def test_budget_failure_not_retried_or_followed_by_tts(client, monkeypatch):
    started(client)
    def fail(*args): raise ContextBudgetError('当前人物动作目录超过预算')
    monkeypatch.setattr(client.service.mock, 'decide', fail)
    send(client)
    client.service.tick()
    import time
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        with client.service.db.transaction() as db:
            tasks = client.service.db.list(db, 'task')
            if tasks and tasks[0].status == 'failed':
                calls = client.service.db.list(db, 'model_call')
                assert len(calls) == 1 and calls[0].data['error_code'] == 'CONTEXT_BUDGET_EXCEEDED'
                assert '当前人物动作目录' in tasks[0].data['error']
                return
        time.sleep(.02)
    pytest.fail('预算失败未明确终止任务')


@pytest.mark.parametrize('action', [{'group_id': 'wave'}, {'category': '挥手'}])
def test_both_model_intents_use_existing_weighted_group_and_member_selection(action):
    assets = [edge('a1', group_id='wave', category='挥手'), edge('a2', group_id='wave', category='挥手'),
              edge('b', group_id='normal')]
    result = plan(assets, {'speaking': ['a1', 'a2', 'b']}, 'A', 'A', 2, 1,
                  usage=(('a1', 5),), **action)
    assert result['segments'][0]['asset_id'] == 'a2'
    trace = result['choices'][0]
    assert trace['group_scores']['wave']['dimensions']['llm'] == 1
    assert trace['group_scores']['normal']['dimensions']['llm'] == 0


def test_budget_configuration_validates_integer_range():
    for value in (True, 0, 8191, 4194305, 10000.5):
        config = load(development=True)
        config['models']['llm']['input_budget_bytes'] = value
        with pytest.raises(ValueError): validate(config)


def test_provider_context_limit_has_explicit_error(monkeypatch):
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda *a, **k: original(*a, transport=httpx.MockTransport(
        lambda request: httpx.Response(400, json={'error': {'code': 'context_length_exceeded'}})), **k))
    with pytest.raises(ContextBudgetError, match='模型上下文容量不足'):
        DeepSeek('http://test', 'model', 'key').decide('你好', {'persona': '', 'memory_rounds': 0}, [])
