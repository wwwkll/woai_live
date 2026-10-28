"""检查每轮实际HTTP请求中的任务、参考资料、额度与收尾协议。"""
import copy
import json

import httpx
import pytest

from backend.adapters import DeepSeek
from backend.database import Entity
from backend.planning_tools import POLICY
from test_core import client
from test_planning import turn
from test_runtime_changes import reader_fixture


def response(message):
    return httpx.Response(200, json={'choices': [{'finish_reason':
        'tool_calls' if message.get('tool_calls') else 'stop', 'message': message}]})


def call(number, card='a', name='read_planning_prompts'):
    return {'id': 'read-'+str(number), 'type': 'function', 'function': {
        'name': name, 'arguments': json.dumps({'card_ids': [card]})}}


def state(payload):
    value = json.loads(payload['messages'][2]['content'])
    assert value['protocol'] == 'PLANNING_TURN_STATE'
    return value


def transport(monkeypatch, script):
    captured = []
    original = httpx.Client
    def handle(request):
        payload = json.loads(request.content)
        captured.append(payload)
        return response(script(payload, len(captured)))
    monkeypatch.setattr(httpx, 'Client', lambda *a, **kw:
                        original(*a, transport=httpx.MockTransport(handle), **kw))
    return captured


class Reader:
    def __init__(self, bodies):
        self.bodies = bodies
        self.bytes_read = 0
        self.delivered = []

    def __call__(self, name, args):
        if name != 'read_planning_prompts' or args['card_ids'][0] not in self.bodies:
            return {'read_only': True, 'error': '目标不存在，请使用目录中的编号'}
        id = args['card_ids'][0]
        result = {'read_only': True, 'references': [{'card_id': id, 'prompts': [
            {'id': 'p-'+id, 'content': self.bodies[id]}]}]}
        self.bytes_read += len(json.dumps(result, ensure_ascii=False).encode())
        return result

    def record_delivery(self, result):
        self.delivered.extend(copy.deepcopy(result.get('references', [])))


def test_each_round_retains_original_task_and_all_read_results(monkeypatch):
    task = {'mode': 'discuss', 'target_card_id': 'current',
            'text': '比较A和B的区别，然后给当前策划建议，不要只说已读取。',
            'cards': [{'id': 'current', 'version': 7}],
            'reference_catalog': [{'id': 'a'}, {'id': 'b'}]}
    reader = Reader({'a': '轻微抬手一次', 'b': '轻微抬手两次'})
    def script(payload, n):
        assert json.loads(payload['messages'][1]['content']) == task
        assert payload['messages'][0]['content'] == '用户原系统规则\n不得改动'+'\n\n'+POLICY
        control = state(payload)
        assert control['mode'] == 'discuss' and control['target_card_id'] == 'current'
        assert control['remaining_tool_rounds'] == 5-n
        if n <= 2:
            return {'tool_calls': [call(n, 'a' if n == 1 else 'b')]}
        results = [json.loads(item['content']) for item in payload['messages'] if item['role'] == 'tool']
        assert [result['references'][0]['card_id'] for result in results] == ['a', 'b']
        assert [item['tool_call_id'] for item in payload['messages'] if item['role'] == 'tool'] == ['read-1', 'read-2']
        return {'content': '{"reply":"A抬手一次，B抬手两次；建议保留克制变化。","cards":[]}'}
    captured = transport(monkeypatch, script)
    model = DeepSeek('https://model.test', 'mock', 'dummy')
    model.tool_handler = reader
    result = model.structured('用户原系统规则\n不得改动', task, 32768)
    assert len(captured) == 3 and 'A抬手一次' in result['reply']
    assert [item['input_bytes'] for item in model.tool_stats['requests']] == [
        len(json.dumps(payload, ensure_ascii=False).encode()) for payload in captured]


def test_four_read_rounds_are_followed_by_explicit_finish_request(monkeypatch):
    def script(payload, n):
        if n <= 4:
            assert state(payload)['phase'] == 'read_or_finish'
            return {'tool_calls': [call(n)]}
        assert 'tools' not in payload
        control = state(payload)
        assert control['phase'] == 'finish_only' and control['remaining_tool_rounds'] == 0
        assert '完整JSON' in control['instruction']
        assert len([item for item in payload['messages'] if item['role'] == 'tool']) == 4
        return {'content': '{"reply":"依据已有资料完成建议。","cards":[]}'}
    captured = transport(monkeypatch, script)
    model = DeepSeek('https://model.test', 'mock', 'dummy')
    model.tool_handler = Reader({'a': '已有完整参考'})
    assert model.structured('规则', {'mode': 'discuss', 'text': '给建议'}, 32768)['cards'] == []
    assert len(captured) == 5


def test_eight_parallel_calls_disable_tools_even_before_round_four(monkeypatch):
    def script(payload, n):
        if n <= 2:
            return {'tool_calls': [call(n*10+i) for i in range(4)]}
        assert state(payload)['remaining_tool_calls'] == 0
        assert state(payload)['phase'] == 'finish_only' and 'tools' not in payload
        return {'content': '{"reply":"完成。","cards":[]}'}
    captured = transport(monkeypatch, script)
    model = DeepSeek('https://model.test', 'mock', 'dummy')
    model.tool_handler = Reader({'a': '文稿'})
    model.structured('规则', {'mode': 'discuss'}, 32768)
    assert len(captured) == 3


def test_unknown_tool_result_can_be_corrected_without_losing_task(monkeypatch):
    def script(payload, n):
        assert json.loads(payload['messages'][1]['content'])['text'] == '比较后建议'
        if n == 1:
            return {'tool_calls': [call(n, name='generate_materials')]}
        if n == 2:
            assert 'error' in json.loads(payload['messages'][-1]['content'])
            return {'tool_calls': [call(n)]}
        assert json.loads(payload['messages'][-1]['content'])['references'][0]['card_id'] == 'a'
        return {'content': '{"reply":"参考后给出建议，未调用生成。","cards":[]}'}
    transport(monkeypatch, script)
    model = DeepSeek('https://model.test', 'mock', 'dummy')
    model.tool_handler = Reader({'a': '完整参考'})
    assert '未调用生成' in model.structured('规则', {'text': '比较后建议'}, 32768)['reply']


def test_large_tool_result_returns_recoverable_error_then_smaller_read(monkeypatch):
    reader = Reader({'large': '甲'*6000, 'small': '乙'*50})
    def script(payload, n):
        assert json.loads(payload['messages'][1]['content'])['text'] == '参考文稿后给建议'
        if n == 1:
            return {'tool_calls': [call(n, 'large')]}
        if n == 2:
            result = json.loads(payload['messages'][-1]['content'])
            assert result['code'] == 'CONTEXT_BUDGET_EXCEEDED'
            assert '甲'*10 not in json.dumps(payload, ensure_ascii=False)
            assert state(payload)['remaining_input_bytes'] > 0
            return {'tool_calls': [call(n, 'small')]}
        assert json.loads(payload['messages'][-1]['content'])['references'][0]['prompts'][0]['content'] == '乙'*50
        return {'content': '{"reply":"根据完整的小范围参考给出建议。","cards":[]}'}
    captured = transport(monkeypatch, script)
    model = DeepSeek('https://model.test', 'mock', 'dummy')
    model.tool_handler = reader
    model.structured('规则', {'text': '参考文稿后给建议'}, 12000)
    assert len(captured) == 3 and [item['card_id'] for item in reader.delivered] == ['small']
    assert all(len(json.dumps(payload, ensure_ascii=False).encode())+4096 <= 12000 for payload in captured)


def test_repair_keeps_read_references_after_all_tool_rounds_used(client, monkeypatch):
    reader, source, target = reader_fixture(client)
    service = client.service
    with service.db.transaction() as db:
        llm = db.get(Entity, 'llm')
        service.db.change(llm, {**llm.data, 'provider': 'deepseek', 'endpoint': 'https://model.test',
                               'model': 'test', 'key_ref': 'a'*32})
    monkeypatch.setattr(service.vault, 'get', lambda ref: 'dummy')
    valid_script = copy.deepcopy(source['script'])
    valid_script['name'] = '模拟新增稳定待机'
    invalid_script = {**valid_script, 'prompt': 'not-a-valid-FL2VA-prompt'}
    def script(payload, n):
        context = json.loads(payload['messages'][1]['content'])
        assert context['text'] == '参考已有文稿，为当前批次新增一条稳定待机方案'
        if n <= 4:
            return {'tool_calls': [call(n, source['id'])]}
        if n == 5:
            assert state(payload)['phase'] == 'finish_only'
            return {'content': json.dumps({'reply': '首次文稿格式不合格', 'cards': [invalid_script]}, ensure_ascii=False)}
        assert n == 6 and 'tools' not in payload
        assert context['validation_feedback']['errors']
        references = context['read_reference_results']
        assert len(references) == 1 and references[0]['card_id'] == source['id']
        assert references[0]['prompts'][0]['content']
        assert state(payload)['references_from_previous_attempt'] == 1
        return {'content': json.dumps({'reply': '按错误修正文稿，提交新增待机方案。',
                                       'cards': [valid_script]}, ensure_ascii=False)}
    captured = transport(monkeypatch, script)
    service.simulation = False
    try:
        result = turn(client, target['id'], 'auto', text='参考已有文稿，为当前批次新增一条稳定待机方案')
        assert result['job']['status'] == 'completed', result['job'].get('error')
        assert len(captured) == 6 and len(result['job']['validation_attempts']) == 2
        assert all(payload['messages'][0]['content'] == result['job']['prompt_content']+'\n\n'+POLICY
                   for payload in captured)
        assert len(result['cards']) == 1 and result['cards'][0]['script']['name'] == '模拟新增稳定待机'
        assert result['job']['validation_attempts'][0]['errors']
        assert not result['job']['validation_attempts'][1]['errors']
        assert len(result['job']['tool_turns']) == 6
        assert result['job']['tool_reads'][0]['delivered'] is True
    finally:
        service.simulation = True


def test_parallel_budget_error_still_pairs_every_tool_call(monkeypatch):
    reader = Reader({'large': '甲'*6000, 'small': '乙'*50})
    def script(payload, n):
        if n == 1:
            return {'tool_calls': [call(1, 'large'), call(2, 'small')]}
        results = [item for item in payload['messages'] if item['role'] == 'tool']
        assert [item['tool_call_id'] for item in results] == ['read-1', 'read-2']
        assert json.loads(results[0]['content'])['code'] == 'CONTEXT_BUDGET_EXCEEDED'
        assert json.loads(results[1]['content'])['references'][0]['card_id'] == 'small'
        return {'content': '{"reply":"基于已成功读取的小范围资料完成建议。","cards":[]}'}
    captured = transport(monkeypatch, script)
    model = DeepSeek('https://model.test', 'mock', 'dummy')
    model.tool_handler = reader
    assert model.structured('规则', {'mode': 'discuss'}, 12000)['cards'] == []
    assert len(captured) == 2
