"""实际语音超长返修：候选重选、链成员锁定、预算及真实文件桥替身。"""
import copy
import json
import threading

import pytest

from backend.adapters import decision_messages, DURATION_REPAIR_RULE, ModelRequestError, ContextBudgetError
from backend.choreography import plan, PlanError, SpeechCapacityError
from backend.database import Entity, VideoGroup
from backend.generation import PerformanceEngine, PerformanceRequest
from backend.speech_repair import SpeechDurationRepair, SpeechRepairError
from backend.storage import LocalStore
from test_core import client, edge, seed, send, eventually
from test_streaming import video, wav, consume, offered
from test_video_chains import fixture_chain


def sentence(text='原回复较长', action=None, id=1):
    return {'id': id, 'text': text, 'emotion': '平静', 'action': action or {'group_id': 'short'}}


def catalog(assets):
    from backend.action_catalog import build_catalog
    return {'persona': '测试人设', 'memory_rounds': 0, 'action_catalog_version': 2,
            'actions': build_catalog(assets), 'llm_input_budget_bytes': 64000}


def finite_assets():
    return [edge('short', 'A', 'B', group_id='short', purpose='interaction', allow_self_loop=False),
            edge('tail', 'B', 'A', group_id='tail', allow_speech=False, purpose='transition')]


def request(segments, chains=()):
    return PerformanceRequest('test', 1, 'voice', segments, 'A', 'A', 4, chains=chains)


class TTS:
    def __init__(self, times):
        self.times, self.calls = times, []

    def speech(self, text, voice, emotion, **kwargs):
        self.calls.append(text)
        samples = round(self.times[text] * 48000)
        return wav(samples), samples


class LLM:
    def __init__(self, results):
        self.results, self.calls = list(results), []

    def decide(self, text, snapshot, memory):
        self.calls.append((text, copy.deepcopy(snapshot)))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return {'decision': 'reply', 'segments': [result]}


def test_capacity_is_structured_and_resource_errors_do_not_trigger_repair():
    assets = finite_assets()
    with pytest.raises(SpeechCapacityError) as found:
        plan(assets, {'speaking': ['short']}, 'A', 'A', 5, 4, group_id='short')
    assert found.value.audio_seconds == 5
    assert found.value.capacity_seconds == pytest.approx(2 / .9)
    assert found.value.reference_plan['segments'][0]['asset_id'] == 'short'
    assets[0]['enabled'] = False
    with pytest.raises(PlanError) as missing:
        plan(assets, {'speaking': ['short']}, 'A', 'A', 5, 4, group_id='short')
    assert not isinstance(missing.value, SpeechCapacityError)


def test_group_reselection_reuses_actual_audio_and_preserves_original_context(tmp_path):
    assets = finite_assets() + [edge('long', 'A', 'B', group_id='long', purpose='interaction',
                                   duration=6, frame_count=150, allow_self_loop=False)]
    original = sentence()
    changed = sentence(action={'group_id': 'long'})
    model = LLM([changed])
    snapshot = {**catalog(assets), 'llm_system_prompt': '用户自己的规则，保留原样。'}
    repair = SpeechDurationRepair(model, '原弹幕问题', snapshot, [], [original])
    tts = TTS({original['text']: 5})
    result = PerformanceEngine(tts, LocalStore(tmp_path)).generate(request([original]), assets,
        {'speaking': ['short']}, repair=repair)
    assert tts.calls == [original['text']]
    assert result['sample_count'] == 5 * 48000
    assert result['plan']['segments'][0]['asset_id'] == 'long'
    text, sent = model.calls[0]
    assert text == '原弹幕问题'
    feedback = sent['speech_duration_feedback']
    assert feedback['original_question'] == text
    assert feedback['audio_seconds'] == 5
    assert feedback['video_total_seconds'] == 4  # 包括无声收尾，容量单独列出。
    assert feedback['capacity_seconds'] == pytest.approx(2 / .9)
    assert {g['id'] for g in sent['actions']} == {'short', 'tail', 'long'}
    assert snapshot['llm_system_prompt'] == '用户自己的规则，保留原样。'
    messages = decision_messages(text, sent, [])
    assert messages[0]['content'].startswith(snapshot['llm_system_prompt'])
    assert messages[0]['content'].count(DURATION_REPAIR_RULE) == 1
    assert 'speech_duration_feedback' in json.loads(messages[1]['content'])
    assert DURATION_REPAIR_RULE not in decision_messages(text, snapshot, [])[0]['content']


def test_changed_reply_is_measured_again_and_second_repair_uses_new_duration(tmp_path):
    assets = finite_assets()
    original = sentence()
    model = LLM([sentence('第一次缩写'), sentence('短答')])
    events = []
    repair = SpeechDurationRepair(model, '问题', catalog(assets), [], [original],
                                  audit=lambda state, data: events.append((state, data)))
    tts = TTS({original['text']: 5, '第一次缩写': 3, '短答': 1})
    result = PerformanceEngine(tts, LocalStore(tmp_path)).generate(request([original]), assets,
        {'speaking': ['short']}, repair=repair)
    assert tts.calls == [original['text'], '第一次缩写', '短答']
    assert model.calls[1][1]['speech_duration_feedback']['audio_seconds'] == 3
    assert result['sample_count'] == result['segments'][0]['sample_count'] == 48000
    assert result['segments'][0]['text'] == '短答'
    assert result['plan']['speech_end'] - result['plan']['speech_start'] == 48000
    assert [s for s, _ in events].count('completed') == 1


def test_chain_shortening_keeps_selected_members_even_if_new_score_prefers_another(tmp_path):
    chain, assets = fixture_chain()
    assets[1]['natural_loop_confirmed'] = False
    alternative = {**assets[1], 'id': 'alternative', 'duration': 1, 'frame_count': 25}
    assets.append(alternative)
    original = sentence(action={'chain_id': chain['id']})
    changed = sentence('短答', original['action'])
    model = LLM([changed])
    repair = SpeechDurationRepair(model, '问题', {**catalog(assets), 'video_chains': [chain]}, [], [original])
    tts = TTS({original['text']: 8, '短答': .5})
    result = PerformanceEngine(tts, LocalStore(tmp_path)).generate(request([original], (chain,)), assets,
                                                               {'speaking': []}, repair=repair)
    selected = [p['asset_id'] for p in result['plan']['segments']]
    assert selected == ['lead', 'talk', 'tail']
    assert 'alternative' not in selected
    assert result['plan']['chain_id'] == chain['id']
    assert model.calls[0][1]['speech_duration_feedback']['allowed_changes'] == ['text']


@pytest.mark.parametrize('mutation', ['chain', 'before', 'id', 'quote'])
def test_repair_rejects_changes_outside_allowed_scope(mutation):
    assets = finite_assets()
    original = sentence('弹幕说：问题。原回答')
    revised = sentence('弹幕说：问题。短答')
    chain = {'id': 'chain', 'name': '链', 'description': '链', 'nodes': []}
    if mutation == 'chain':
        original['action'] = {'chain_id': 'chain'}
    elif mutation == 'before':
        revised['before'] = [{'group_id': 'tail'}]
    elif mutation == 'id':
        revised['id'] = 9
    else:
        revised['text'] = '删掉原弹幕只留回答'
    repair = SpeechDurationRepair(LLM([revised]), '问题',
        {**catalog(assets), 'video_chains': [chain]}, [], [original])
    error = SpeechCapacityError(5, 2, {'segments': []})
    with pytest.raises((SpeechRepairError, ValueError)):
        repair(original, error, assets)


def test_global_attempt_budget_shared_by_different_segments():
    assets = finite_assets()
    originals = [sentence('原回复1'), sentence('原回复2', id=2)]
    model = LLM([sentence('短1'), sentence('短2', id=2)])
    repair = SpeechDurationRepair(model, '问题', catalog(assets), [], originals)
    error = SpeechCapacityError(5, 2, {'segments': []})
    first = repair(originals[0], error, assets)
    repair.accepted(first, 48000, {'segments': []})
    second = repair(originals[1], error, assets)
    with pytest.raises(SpeechRepairError, match='2次调整'):
        repair(second, error, assets)
    assert len(model.calls) == 2


def test_cancelled_late_model_result_never_reaches_new_tts(tmp_path):
    assets, original = finite_assets(), sentence()
    stopped = [False]
    class Late:
        def decide(self, *args):
            stopped[0] = True
            return {'decision': 'reply', 'segments': [sentence('短答')]}
    repair = SpeechDurationRepair(Late(), '问题', catalog(assets), [], [original], lambda: stopped[0])
    tts = TTS({original['text']: 5})
    with pytest.raises(InterruptedError):
        PerformanceEngine(tts, LocalStore(tmp_path)).generate(request([original]), assets,
            {'speaking': ['short']}, repair=repair)
    assert tts.calls == [original['text']]


def test_transport_failure_is_not_retried():
    model = LLM([ModelRequestError('LLM_HTTP', '网络错误')])
    original = sentence()
    repair = SpeechDurationRepair(model, '问题', catalog(finite_assets()), [], [original])
    with pytest.raises(SpeechRepairError, match='未自动重发'):
        repair(original, SpeechCapacityError(5, 2, {'segments': []}), finite_assets())
    assert len(model.calls) == 1


def test_expired_budget_does_not_send_another_model_request():
    model, original = LLM([sentence('短答')]), sentence()
    repair = SpeechDurationRepair(model, '问题', catalog(finite_assets()), [], [original])
    repair.deadline = 0
    with pytest.raises(SpeechRepairError, match='总期限'):
        repair(original, SpeechCapacityError(5, 2, {'segments': []}), finite_assets())
    assert not model.calls


def test_adding_empty_optional_field_is_not_a_meaningful_repair():
    original = sentence()
    model = LLM([{**original, 'before': []}])
    repair = SpeechDurationRepair(model, '问题', catalog(finite_assets()), [], [original])
    with pytest.raises(SpeechRepairError, match='未调整台词或选组'):
        repair(original, SpeechCapacityError(5, 2, {'segments': []}), finite_assets())
    assert len(model.calls) == 1


def test_feedback_over_budget_never_truncates_or_calls_llm():
    model, original = LLM([sentence('短答')]), sentence()
    snapshot = {**catalog(finite_assets()), 'llm_input_budget_bytes': 5000,
                'llm_system_prompt': '原文' * 4000}
    repair = SpeechDurationRepair(model, '问题', snapshot, [], [original])
    with pytest.raises(SpeechRepairError) as failure:
        repair(original, SpeechCapacityError(5, 2, {'segments': []}), finite_assets())
    assert isinstance(failure.value.__cause__, ContextBudgetError)
    assert not model.calls and snapshot['llm_system_prompt'] == '原文' * 4000


@pytest.mark.parametrize('succeeds,consume_early', [(False, False), (False, True), (True, False)])
def test_live_repair_success_or_failure_drains_published_chunk(client, tmp_path, monkeypatch, succeeds, consume_early):
    seed(client)
    source = tmp_path / 'source.mp4'
    video(source)
    with source.open('rb') as handle:
        obj = client.service.store.put(handle, 1024**2)
    chain, assets = fixture_chain()
    assets[1]['natural_loop_confirmed'] = False
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'a')
        row.data = {**row.data, 'object': obj}
        for asset in assets:
            values = {k: v for k, v in asset.items() if k not in ('id', 'version', 'status', 'group_id')}
            values['object'] = obj
            db.add(VideoGroup(id=asset['group_id'], avatar_id='avatar', name=asset['id'], data=values))
            row = client.service.db.add(db, 'asset', values, 'available', id=asset['id'])
            row.group_id = asset['group_id']
        client.service.db.add(db, 'video_chain', {**chain, 'avatar_id': 'avatar', 'scene_id': ''}, id='chain')
        for id, provider in [('llm', 'deepseek'), ('tts', 'qwen3_tts'), ('lip_sync', 'musetalk')]:
            row = db.get(Entity, id)
            row.data = {**row.data, 'provider': provider, 'endpoint': 'http://isolated'}
    class LiveLLM:
        def decide(self, text, snapshot, memory):
            feedback = snapshot.get('speech_duration_feedback')
            if feedback:
                return {'decision': 'reply', 'segments': [sentence('返修' + str(feedback['attempt']), {'chain_id': 'chain'}, 2)]}
            return {'decision': 'reply', 'segments': [sentence('先说完这一句', {'category': '普通说话'}),
                                                     sentence('太长的回复', {'chain_id': 'chain'}, 2)]}
    class LiveTTS:
        def synthesize(self, text, **kwargs):
            if text == '太长的回复' and consume_early:
                assert release.wait(8)
            samples = 19200 if text == '先说完这一句' or (succeeds and text.startswith('返修')) else 5 * 48000
            return wav(samples), {}
    class Lips:
        def __init__(self, *args): self.calls = []
        def start_stream(self, *args):
            self.calls.append(args)
            return {'job_id': str(len(self.calls))}
        def wait_stream(self, *args): pass
        def cancel_stream(self, *args): pass
    monkeypatch.setattr('backend.service.DeepSeek', lambda *args: LiveLLM())
    monkeypatch.setattr(client.service, 'tts_client', lambda *args: LiveTTS())
    monkeypatch.setattr('backend.service.LocalLipSync', Lips)
    monkeypatch.setattr(client.service.vault, 'get', lambda _: 'test-key')
    client.service.simulation = False
    release = threading.Event()
    session = client.post('/api/sessions/start', headers={'Idempotency-Key': 'start'}).json()
    message = send(client).json()
    client.service.tick()
    if consume_early:
        try:
            def first_ready():
                row = client.get('/api/messages/' + message['id']).json().get('task')
                return row if row and len(row.get('media_chunks', [])) == 1 else None
            eventually(first_ready)
            current = offered(client)
            assert consume(client, session, current, current['media_chunks'][0]).status_code == 200
        finally:
            release.set()
    def sealed():
        task = client.get('/api/messages/' + message['id']).json().get('task')
        return task if task and task.get('generation_complete') and (succeeds or task.get('generation_error')) else None
    task = eventually(sealed)
    if succeeds:
        assert len(task['media_chunks']) == 2
        assert task['segments'][1]['text'] == '返修1'
        assert task['segments'][1]['sample_count'] == 19200
        assert task['speech_repair']['state'] == 'completed'
        assert task['duration_repairs'][0]['actual_audio_seconds'] == .4
        current = offered(client)
        for chunk in current['media_chunks']:
            assert consume(client, session, current, chunk).status_code == 200
        with client.service.db.transaction() as db:
            assert db.get(Entity, task['id']).status == 'completed'
            assert db.get(Entity, session['id']).data['memory'][-1]['reply'] == ['先说完这一句', '返修1']
        return
    assert len(task['media_chunks']) == 1
    assert task['media_chunks'][0]['final']
    assert [s['text'] for s in task['segments']] == ['先说完这一句']
    assert len(task['duration_repairs']) == 2
    assert task['duration_repairs'][-1]['state'] == 'failed'
    assert task['speech_repair']['attempt'] == 2
    if not consume_early:
        current = offered(client)
        assert current['id'] == task['id']
        assert consume(client, session, current, current['media_chunks'][0]).status_code == 200
    with client.service.db.transaction() as db:
        row = db.get(Entity, task['id'])
        assert row.status == 'failed', task
        s = db.get(Entity, session['id'])
        assert s.status == 'running' and not s.data.get('current')
        assert s.data['memory'][-1]['reply'] == ['先说完这一句']
        assert not s.data['memory'][-1]['complete']
