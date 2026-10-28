"""其他模型请求上下文与实际操作闭环复核，不调用真实模型。"""
import copy
import json
import time
from types import SimpleNamespace

import pytest

from backend.adapters import DeepSeek, ModelRequestError
from backend.database import Entity
from backend.planning_tools import POLICY, turn_request
from test_core import client, started, send, ready_task
from test_planning import confirmed
from test_prompts import get as get_prompt
from test_planning_variants import add_prompt, configure_checker, check


def test_first_prompt_repair_syncs_script_and_independent_recheck_context(client, monkeypatch):
    batch, card = confirmed(client)
    card = add_prompt(client, card)
    before = copy.deepcopy(card)
    with client.service.db.transaction() as db:
        row = db.get(Entity, batch['id'])
        brief = {**row.data['brief'], 'pose_notes': {'A': '批次指定：双手交叠放在桌面'}}
        row.data = {**row.data, 'brief': brief}
        pose = db.get(Entity, 'A')
        pose.data = {**pose.data, 'description': '全局旧说明，不应覆盖批次'}
    requests, timeouts = [], []
    def model(self, system, context, budget):
        requests.append(copy.deepcopy(context))
        timeouts.append(self.request_timeout)
        first = context['prompts'][0]['id']
        if context['check_phase'] == 'repair':
            body = context['prompts'][0]['content'].replace('integrated_multimodal_description:',
                'integrated_multimodal_description: A subtle finger movement. ', 1)
            repairs = [{'id': first, 'content': body}]
        else:
            repairs = []
        if context['check_phase'] == 'independent_recheck':
            assert context['script']['prompt'] == context['prompts'][0]['content']
            assert context['script']['prompt'] != before['script']['prompt']
            assert 'previous_checks' not in context and 'failed_ids' not in context
        assert context['poses'][0]['description'] == '批次指定：双手交叠放在桌面'
        assert context['avatar']['id'] == 'avatar'
        return {'checks': [{'id': p['id'], 'passed': len(requests) == 3 or p['id'] != first,
                            'reason': '本轮独立检查结论'} for p in context['prompts']], 'repairs': repairs}
    configure_checker(client, monkeypatch, model)
    checked = check(client, batch, card, True)
    assert checked['prompt_check']['status'] == 'passed'
    assert checked['prompts'][0]['revision'] == 2
    assert checked['prompts'][1] == before['prompts'][1]
    assert [ctx['check_phase'] for ctx in requests] == ['initial_check', 'repair', 'independent_recheck']
    assert timeouts == sorted(timeouts, reverse=True) and all(0 < value <= 120 for value in timeouts)
    trace = client.get('/api/prompts/traces/'+checked['prompt_check']['job_id']).json()
    assert len(trace['check_attempts']) == 3 and not trace['simulation']
    assert json.loads(trace['messages'][1]['content'])['check_phase'] == 'independent_recheck'


def test_failed_recheck_keeps_original_content_and_completed_attempt_evidence(client, monkeypatch):
    batch, card = confirmed(client)
    original = copy.deepcopy(card)
    calls = []
    def model(self, system, context, budget):
        calls.append(context['check_phase'])
        if len(calls) == 3:
            raise ModelRequestError('LLM_REQUEST_TIMEOUT', '独立复检请求超时，未自动重试')
        id = context['prompts'][0]['id']
        return {'checks': [{'id': id, 'passed': False, 'reason': '需要局部修改'}], 'repairs': [
            {'id': id, 'content': context['prompts'][0]['content'].replace('integrated_multimodal_description:',
                'integrated_multimodal_description: A subtle finger movement. ', 1)}] if context['repair'] else []}
    configure_checker(client, monkeypatch, model)
    checked = check(client, batch, card, True)
    assert checked['prompt_check']['status'] == 'failed'
    assert checked['prompts'] == original['prompts'] and checked['script'] == original['script']
    id = checked['prompt_check']['job_id']
    trace = client.get('/api/prompts/traces/'+id).json()
    assert len(trace['check_attempts']) == 2
    with client.service.db.transaction() as db:
        assert db.get(Entity, id).data['error_code'] == 'LLM_REQUEST_TIMEOUT'


def test_checker_total_deadline_prevents_second_full_wait(client, monkeypatch):
    import backend.planning_variants as variants
    batch, card = confirmed(client)
    clock = SimpleNamespace(now=0)
    monkeypatch.setattr(variants, 'time', SimpleNamespace(monotonic=lambda: clock.now,
                                                       time=time.time, sleep=time.sleep))
    calls = []
    def model(self, system, context, budget):
        calls.append(context['check_phase'])
        clock.now = 121
        return {'checks': [{'id': p['id'], 'passed': False, 'reason': '需要修复'} for p in context['prompts']]}
    configure_checker(client, monkeypatch, model)
    checked = check(client, batch, card, True)
    assert calls == ['initial_check'] and checked['prompt_check']['status'] == 'failed'
    assert '总等待超时' in checked['prompt_check']['error']


@pytest.mark.parametrize('specific', [True, False])
def test_live_retry_preserves_task_and_safe_actionable_feedback(client, monkeypatch, specific):
    started(client)
    original = client.service.mock.decide
    requests = []
    def decide(text, snapshot, memory):
        requests.append((text, copy.deepcopy(snapshot), copy.deepcopy(memory)))
        if len(requests) == 1:
            if not specific:
                raise ValueError('private-url-secret-must-not-be-fed-back')
            result = original(text, snapshot, memory)
            result['segments'][0]['action'] = {'group_id': 'invented'}
            return result
        return original(text, snapshot, memory)
    monkeypatch.setattr(client.service.mock, 'decide', decide)
    send(client, '当前弹幕原文')
    task = ready_task(client)
    assert len(requests) == 2 and requests[0][0] == requests[1][0] == '当前弹幕原文'
    assert requests[0][1]['actions'] == requests[1][1]['actions']
    assert requests[0][1]['llm_system_prompt'] == requests[1][1]['llm_system_prompt']
    feedback = requests[1][1]['decision_validation_feedback']
    if specific:
        assert feedback['error'] == '模型选择的视频组不在当前人物目录中'
    else:
        assert feedback['error'] == '模型返回未通过JSON或业务结构校验'
    assert 'private-url-secret' not in json.dumps(task['prompt_messages'], ensure_ascii=False)
    assert task['status'] == 'ready'


@pytest.mark.parametrize('enabled', [True, False])
def test_planning_preview_matches_active_read_protocol_without_calling_model(client, monkeypatch, enabled):
    client.service.config['models']['llm']['planning_tools_enabled'] = enabled
    def forbidden(*args, **kwargs):
        raise AssertionError('预览不应调用模型')
    monkeypatch.setattr(DeepSeek, 'structured', forbidden)
    baseline = get_prompt(client, 'planning')['content']
    preview = client.post('/api/prompts/planning/preview', json={
        'avatar_id': 'avatar', 'text': '讨论素材规划', 'content': '原样草稿规则'}).json()
    assert get_prompt(client, 'planning')['content'] == baseline
    assert preview['messages'][0]['content'].startswith('原样草稿规则')
    if enabled:
        assert preview['messages'][0]['content'] == '原样草稿规则\n\n'+POLICY
        assert 'reference_catalog' in json.loads(preview['messages'][1]['content'])
        control = json.loads(preview['messages'][2]['content'])
        assert control['protocol'] == 'PLANNING_TURN_STATE' and control['phase'] == 'read_or_finish'
        context = json.loads(preview['messages'][1]['content'])
        messages = copy.deepcopy(preview['messages'])
        payload, _ = turn_request(messages, context, '', preview['budget_bytes'], {'rounds': 0, 'calls': 0}, 120, 65536)
        assert payload['messages'] == preview['messages'] and payload['tools'] == preview['native_tools']
        assert preview['bytes_with_reserve'] == len(json.dumps(payload, ensure_ascii=False).encode())+4096
    else:
        assert len(preview['messages']) == 2 and preview['messages'][0]['content'] == '原样草稿规则'
        assert preview['native_tools'] == []
    assert client.get('/api/prompts/traces').json() == []


def test_checker_context_budget_failure_is_not_mislabeled_as_content_problem(client, monkeypatch):
    from backend.adapters import ContextBudgetError
    batch, card = confirmed(client)
    calls = []
    def model(*args):
        calls.append(1)
        raise ContextBudgetError('检查上下文超过预算，未裁剪正文')
    configure_checker(client, monkeypatch, model)
    checked = check(client, batch, card, True)
    assert calls == [1] and checked['prompt_check']['status'] == 'failed'
    with client.service.db.transaction() as db:
        row = db.get(Entity, checked['prompt_check']['job_id'])
        assert row.data['error_code'] == 'CONTEXT_BUDGET_EXCEEDED'
    assert checked['prompts'] == card['prompts']
