"""拦截真实DeepSeek HTTP封包，逐轮检查超长返修的上下文与实际TTS闭环。"""
import copy
import json
from pathlib import Path

import httpx
import pytest

from backend.adapters import DeepSeek, SYSTEM, DURATION_REPAIR_RULE, TTS_INSTRUCT_RULE, SOURCE_AUDIO_RULE
from backend.database import Entity, VideoGroup
from backend.generation import PerformanceEngine
from backend.prompts import current
from backend.speech_repair import SpeechDurationRepair
from backend.storage import LocalStore
from test_core import client, edge, seed, send, eventually
from test_speech_repair import catalog, finite_assets, request, sentence, TTS
from test_streaming import video, wav
from test_video_chains import fixture_chain


QUESTION = '今天该先做什么'
ORIGINAL = '弹幕说：' + QUESTION + '。可以先列出重要的事情，然后一步一步完成，别一下子给自己太大压力。'
FIRST_SHORT = '弹幕说：' + QUESTION + '。先列出重要事项，再分步完成。'
FINAL_SHORT = '弹幕说：' + QUESTION + '。先做最重要的一件事。'
CUSTOM = SYSTEM + '\n\n原有自定义规则：回答行动建议，保留温和语气。'
HISTORY = [{'message': '旧问题' + str(i), 'reply': ['旧回答' + str(i)], 'complete': True} for i in range(3)]
ARTIFACTS = Path(__file__).parent / '.artifacts' / 'speech-repair-context'


def segment(text=ORIGINAL, action=None, id=1):
    return {**sentence(text, action, id), 'tts_instruct': '自然平静，保持人物音色', 'before': []}


def install_transport(monkeypatch, answers):
    """只替换HTTP传输，保留DeepSeek.decide/request_json/request_message及JSON校验。"""
    remaining, captured = copy.deepcopy(answers), []
    original_client = httpx.Client
    def handle(req):
        assert req.method == 'POST'
        assert str(req.url) == 'http://speech-context.invalid/v1/chat/completions'
        payload = json.loads(req.content)
        assert payload['model'] == 'deepseek-context-test'
        assert payload['thinking'] == {'type': 'disabled'}
        assert payload['response_format'] == {'type': 'json_object'}
        assert payload['max_tokens'] == 4096
        assert remaining, '发现超出预期轮数的额外HTTP请求'
        answer = remaining.pop(0)
        captured.append({'body': payload, 'scripted_response': answer})
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop',
            'message': {'role': 'assistant', 'content': json.dumps(answer, ensure_ascii=False)}}]}, request=req)
    def factory(*args, **kwargs):
        return original_client(*args, **{**kwargs, 'trust_env': False, 'transport': httpx.MockTransport(handle)})
    monkeypatch.setattr(httpx, 'Client', factory)
    return captured, remaining


def inspect_request(capture, template, memory, snapshot):
    messages = capture['body']['messages']
    assert [m['role'] for m in messages] == ['system', 'user']
    system = messages[0]['content']
    context = json.loads(messages[1]['content'])
    assert system.startswith(template + '\n\n')
    assert system.endswith('\n人设：' + snapshot['persona'])
    assert system.count(TTS_INSTRUCT_RULE) == system.count(SOURCE_AUDIO_RULE.strip()) == 1
    assert context['text'] == QUESTION
    assert context['memory'] == memory
    assert context['actions'] == snapshot['actions']
    assert context['tts_voice_style'] == snapshot['voice_params']['instruct']
    for name in ('avatar_context', 'scene_context', 'pose_context'):
        assert context[name] == snapshot[name]
    # 动作描述、原始成员时长和倍速不丢失，且不泄漏路径或凭据。
    assert any(g['description'] for g in context['actions'])
    for group in context['actions']:
        for member in group['videos']:
            assert 'duration' in member and 'speed_min' in member and 'speed_max' in member
            assert not {'object', 'proxy', 'path', 'key_ref', 'api_key'} & member.keys()
    return system, context


@pytest.mark.parametrize('case', ['group_reselect', 'group_rewrite', 'group_both',
                                  'group_two_rounds', 'chain_rewrite'])
def test_actual_http_context_and_audio_revalidation(tmp_path, monkeypatch, case):
    chain_mode = case == 'chain_rewrite'
    if chain_mode:
        chain, assets = fixture_chain()
        assets[1]['natural_loop_confirmed'] = False
        assets.append({**assets[1], 'id': 'alternate', 'duration': 1, 'frame_count': 25})
        # 普通候选仍可见，不能在链返修时借此改选链外更长视频。
        assets.append(edge('ordinary-long', duration=12, frame_count=300, group_id='ordinary-long',
                           group_description='普通长回答，不能替换已锁定视频链'))
        original = segment(action={'chain_id': chain['id']})
        pools, chains = {'speaking': []}, (chain,)
    else:
        assets = finite_assets() + [edge('long', 'A', 'B', group_id='long', purpose='interaction',
            category='长解释', group_description='适合较完整的解释与行动建议',
            duration=8, frame_count=200, speed_min=.9, speed_max=1.1, allow_self_loop=False)]
        assets[0].update(group_description='短答动作，简洁回应', speed_min=.9, speed_max=1.1)
        original = segment()
        pools, chains = {'speaking': ['short']}, ()
    snapshot = {**catalog(assets), 'llm_system_prompt': CUSTOM, 'memory_rounds': 2,
        'voice_params': {'instruct': '人物固定声音风格，温和清晰'},
        'avatar_context': {'id': 'avatar-test', 'name': '测试人物'},
        'scene_context': {'id': 'study', 'name': '书房', 'appearance': '蓝色衬衣', 'background': '木桌'},
        'pose_context': [{'id': 'A', 'name': '自然正面', 'description': '手放桌面'}],
        'video_chains': list(chains)}
    if case == 'group_reselect':
        revisions = [segment(action={'group_id': 'long'})]
    elif case == 'group_both':
        revisions = [segment(FINAL_SHORT, {'group_id': 'long'})]
    elif case == 'group_two_rounds':
        revisions = [segment(FIRST_SHORT), segment(FINAL_SHORT)]
    else:
        revisions = [segment(FINAL_SHORT, original['action'])]
    answers = [{'decision': 'reply', 'segments': [s]} for s in [original] + revisions]
    captured, remaining = install_transport(monkeypatch, answers)
    model = DeepSeek('http://speech-context.invalid/v1', 'deepseek-context-test', 'fixture-token-not-exported')
    decision = model.decide(QUESTION, snapshot, HISTORY)
    audit = []
    repair = SpeechDurationRepair(model, QUESTION, snapshot, HISTORY, decision['segments'],
                                  audit=lambda state, data: audit.append((state, copy.deepcopy(data))))
    durations = {ORIGINAL: 7.4, FIRST_SHORT: 3.2, FINAL_SHORT: 1.0}
    tts = TTS(durations)
    performance = PerformanceEngine(tts, LocalStore(tmp_path / 'objects')).generate(
        request(decision['segments'], chains), assets, pools, repair=repair)
    assert not remaining and len(captured) == len(answers)
    initial_system, initial_context = inspect_request(captured[0], CUSTOM, HISTORY[-2:], snapshot)
    assert DURATION_REPAIR_RULE not in initial_system
    assert 'speech_duration_feedback' not in initial_context
    starts = [data for state, data in audit if state == 'started']
    for number, capture in enumerate(captured[1:], 1):
        system, context = inspect_request(capture, CUSTOM, HISTORY[-2:], snapshot)
        assert system.count(DURATION_REPAIR_RULE) == 1
        assert system.removesuffix('\n人设：' + snapshot['persona']) == (
            initial_system.removesuffix('\n人设：' + snapshot['persona']) + '\n\n' + DURATION_REPAIR_RULE)
        feedback = context['speech_duration_feedback']
        assert starts[number - 1]['prompt_messages'] == capture['body']['messages']
        assert feedback['original_question'] == QUESTION
        assert feedback['reason'] == '实际生成语音超过所选视频路径的可说话容量'
        assert feedback['mode'] == ('video_chain' if chain_mode else 'video_group')
        assert feedback['segment_id'] == original['id']
        assert feedback['attempt'] == number and feedback['attempt_limit'] == 2
        expected_segment = original if number == 1 else revisions[number - 2]
        assert feedback['current_segment'] == expected_segment
        assert feedback['reply_segments'] == [expected_segment]
        assert feedback['audio_seconds'] == durations[expected_segment['text']]
        assert feedback['capacity_seconds'] == pytest.approx(2 / .9)
        assert feedback['target_seconds'] == pytest.approx(2)
        assert feedback['video_total_seconds'] == (6 if chain_mode else 4)
        assert feedback['video_total_seconds'] > feedback['capacity_seconds']
        assert feedback['allowed_changes'] == (['text'] if chain_mode else ['text', 'action'])
        assert feedback['locked_chain_id'] == ('chain' if chain_mode else None)
        assert feedback['selected_videos'][0]['asset_id'] == ('lead' if chain_mode else 'short')
    assert performance['segments'][0]['text'] == revisions[-1]['text']
    if case == 'group_reselect':
        assert tts.calls == [ORIGINAL]
        assert performance['segments'][0]['sample_count'] == round(7.4 * 48000)
    else:
        assert tts.calls == [ORIGINAL] + [s['text'] for s in revisions]
        assert performance['segments'][0]['sample_count'] == 48000
    if chain_mode:
        assert [p['asset_id'] for p in performance['plan']['segments']] == ['lead', 'talk', 'tail']
    elif case in ('group_reselect', 'group_both'):
        assert performance['plan']['segments'][0]['asset_id'] == 'long'
    assert snapshot['llm_system_prompt'] == CUSTOM
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    (ARTIFACTS / (case + '.json')).write_text(json.dumps({'case': case, 'requests': captured,
        'tts_texts': tts.calls, 'final_sample_count': performance['sample_count'],
        'final_asset_ids': [p['asset_id'] for p in performance['plan']['segments']]},
        ensure_ascii=False, indent=2), encoding='utf-8')


def test_service_http_context_keeps_prior_segment_and_saved_template(client, tmp_path, monkeypatch):
    seed(client)
    source = tmp_path / 'source.mp4'
    video(source)
    with source.open('rb') as handle:
        obj = client.service.store.put(handle, 1024**2)
    chain, assets = fixture_chain()
    assets[1]['natural_loop_confirmed'] = False
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'a')
        row.data = {**row.data, 'object': obj, 'description': '普通陪聊，简洁回答问题'}
        if row.group_id:
            group = db.get(VideoGroup, row.group_id)
            group.data = {**group.data, 'description': '普通陪聊，简洁回答问题'}
        for asset in assets:
            values = {k: v for k, v in asset.items() if k not in ('id', 'version', 'status', 'group_id')}
            values['object'] = obj
            db.add(VideoGroup(id=asset['group_id'], avatar_id='avatar', name=asset['id'], data=values))
            row = client.service.db.add(db, 'asset', values, 'available', id=asset['id'])
            row.group_id = asset['group_id']
        client.service.db.add(db, 'video_chain', {**chain, 'avatar_id': 'avatar', 'scene_id': ''}, id='chain')
        client.service.db.add(db, 'prompt_config', {'content': CUSTOM, 'note': '仅隔离测试'}, id='prompt:live')
        avatar = db.get(Entity, 'avatar')
        avatar.data = {**avatar.data, 'voice_params': {'instruct': '人物固定声音风格'}, 'memory_rounds': 2}
        for id, provider in [('llm', 'deepseek'), ('tts', 'qwen3_tts'), ('lip_sync', 'musetalk')]:
            row = db.get(Entity, id)
            row.data = {**row.data, 'provider': provider, 'endpoint': 'http://speech-context.invalid/v1',
                        'model': 'deepseek-context-test' if id == 'llm' else ''}
    prefix = segment('弹幕说：' + QUESTION + '。', {'category': '普通说话'})
    target = segment(ORIGINAL.removeprefix('弹幕说：' + QUESTION + '。'), {'chain_id': 'chain'}, 2)
    revised = segment('先做最重要的一件事。', {'chain_id': 'chain'}, 2)
    answers = [{'decision': 'reply', 'segments': [prefix, target]}, {'decision': 'reply', 'segments': [revised]}]
    captured, remaining = install_transport(monkeypatch, answers)
    class Voice:
        calls = []
        def synthesize(self, text, **kwargs):
            self.calls.append(text)
            return wav(5 * 48000 if text == target['text'] else 19200), {}
    class Lips:
        def __init__(self, *args): pass
        def start_stream(self, *args): return {'job_id': 'isolated-job'}
        def wait_stream(self, *args): pass
        def cancel_stream(self, *args): pass
    voice = Voice()
    monkeypatch.setattr(client.service, 'tts_client', lambda *args: voice)
    monkeypatch.setattr('backend.service.LocalLipSync', Lips)
    monkeypatch.setattr(client.service.vault, 'get', lambda _: 'fixture-token-not-exported')
    client.service.simulation = False
    session = client.post('/api/sessions/start', headers={'Idempotency-Key': 'context'}).json()
    with client.service.db.transaction() as db:
        row = db.get(Entity, session['id'])
        row.data = {**row.data, 'memory': HISTORY}
    message = send(client, QUESTION).json()
    client.service.tick()
    def completed():
        task = client.get('/api/messages/' + message['id']).json().get('task')
        assert not task or task['status'] != 'failed', task
        return task if task and task.get('generation_complete') else None
    task = eventually(completed)
    assert not remaining and len(captured) == 2
    for capture in captured:
        inspect_request(capture, CUSTOM, HISTORY[-2:], task['snapshot'])
    feedback = json.loads(captured[1]['body']['messages'][1]['content'])['speech_duration_feedback']
    assert feedback['segment_id'] == 2
    assert feedback['reply_segments'] == [prefix, target]
    assert feedback['current_segment'] == target
    assert task['segments'][0]['text'] == prefix['text']
    assert task['segments'][1]['text'] == revised['text']
    assert voice.calls == [prefix['text'], target['text'], revised['text']]
    assert task['prompt_messages'] == captured[0]['body']['messages']
    assert task['duration_repairs'][0]['prompt_messages'] == captured[1]['body']['messages']
    with client.service.db.transaction() as db:
        assert current(db, 'live')['content'] == CUSTOM
        assert db.get(Entity, session['id']).data['memory'] == HISTORY
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    (ARTIFACTS / 'service_multisegment.json').write_text(json.dumps({'case': 'service_multisegment',
        'requests': captured, 'tts_texts': voice.calls, 'final_reply': [s['text'] for s in task['segments']]},
        ensure_ascii=False, indent=2), encoding='utf-8')
