"""Command Code 双协议适配：OpenAI Chat 与 Anthropic Messages。"""
import json

import backend.llm_services as llm
from test_core import client  # noqa: F401  pytest 复用隔离客户端


def test_commandcode_paths_and_protocol_rules():
    assert llm.service_root('commandcode', 'https://api.commandcode.ai/provider/v1') == \
        'https://api.commandcode.ai/provider'
    assert llm.service_root('commandcode', 'https://api.commandcode.ai/provider/v1/messages') == \
        'https://api.commandcode.ai/provider'
    assert llm.service_root('commandcode', 'https://api.commandcode.ai') == \
        'https://api.commandcode.ai/provider'
    root, discover, chat = llm.paths('commandcode', 'https://api.commandcode.ai/provider/v1')
    assert root == 'https://api.commandcode.ai/provider'
    assert discover == 'https://api.commandcode.ai/provider/v1/models'
    assert chat == 'https://api.commandcode.ai/provider/v1/chat/completions'
    assert llm.call_url('commandcode', 'https://api.commandcode.ai/provider/v1',
                        llm.PROTOCOL_ANTHROPIC) == \
        'https://api.commandcode.ai/provider/v1/messages'

    both = {'metadata': {'supported_endpoints': ['/v1/chat/completions', '/v1/messages']}}
    messages = {'metadata': {'supported_endpoints': ['/v1/messages']}}
    chat_only = {'metadata': {'supported_endpoints': ['/v1/chat/completions']}}
    assert llm.protocol_for_model('commandcode', both) == llm.PROTOCOL_OPENAI
    assert llm.protocol_for_model('commandcode', messages) == llm.PROTOCOL_ANTHROPIC
    assert llm.protocol_for_model('commandcode', chat_only) == llm.PROTOCOL_OPENAI
    assert llm.protocol_for_model('commandcode', {'provider_model_id': 'claude-sonnet-4-6'}) == \
        llm.PROTOCOL_ANTHROPIC
    assert llm.protocol_for_model('commandcode', {'provider_model_id': 'deepseek/x'}) == \
        llm.PROTOCOL_OPENAI
    assert llm.protocol_for_model('deepseek', {'provider_model_id': 'claude-x'}) == \
        llm.PROTOCOL_OPENAI


def test_commandcode_error_codes():
    assert llm._error_code(401) == 'LLM_AUTH'
    assert llm._error_code(403) == 'LLM_FORBIDDEN'
    assert llm._error_code(422) == 'LLM_UNPROCESSABLE'
    assert llm._error_code(429) == 'LLM_RATE_LIMIT'
    assert '套餐' in llm._message(403)


class FakeResponse:
    def __init__(self, data, status_code=200):
        self.status_code = status_code
        self.data = data
        self.content = json.dumps(data).encode('utf-8')

    def json(self):
        return self.data


class FakeClient:
    def __init__(self, calls, response):
        self.calls = calls
        self.response = response

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def get(self, url, headers=None):
        self.calls.append({'method': 'GET', 'url': url, 'headers': headers})
        return self.response

    def post(self, url, json=None, headers=None):
        self.calls.append({'method': 'POST', 'url': url, 'json': json, 'headers': headers})
        return self.response


def fake_client(monkeypatch, response):
    calls = []
    monkeypatch.setattr(llm.httpx, 'Client', lambda **kwargs: FakeClient(calls, response))
    return calls


def test_commandcode_discovery_marks_protocol(monkeypatch):
    calls = fake_client(monkeypatch, FakeResponse({'data': [
        {'id': 'deepseek/deepseek-v4-flash',
         'supported_endpoints': ['/v1/chat/completions']},
        {'id': 'claude-sonnet-4-6', 'supported_endpoints': ['/v1/messages']},
    ]}))
    result = llm.discover_models('commandcode', 'https://api.commandcode.ai/provider/v1', 'key')
    assert calls[0]['url'] == 'https://api.commandcode.ai/provider/v1/models'
    assert calls[0]['headers']['Authorization'] == 'Bearer key'
    protocols = {item['provider_model_id']: item['protocol'] for item in result['models']}
    assert protocols == {'deepseek/deepseek-v4-flash': llm.PROTOCOL_OPENAI,
                         'claude-sonnet-4-6': llm.PROTOCOL_ANTHROPIC}


def test_commandcode_probe_uses_anthropic_shape(monkeypatch):
    calls = fake_client(monkeypatch, FakeResponse({
        'content': [{'type': 'text', 'text': '{"ok":true}'}], 'stop_reason': 'end_turn'}))
    result = llm.probe_chat('commandcode', 'https://api.commandcode.ai/provider/v1',
                            'claude-sonnet-4-6', 'key',
                            protocol=llm.PROTOCOL_ANTHROPIC)
    assert result['ok'] is True
    call = calls[0]
    assert call['url'] == 'https://api.commandcode.ai/provider/v1/messages'
    assert call['json']['system'] == '只输出JSON：{"ok":true}'
    assert call['json']['messages'] == [{'role': 'user', 'content': '请返回 {"ok":true}'}]
    assert 'response_format' not in call['json']
    assert call['headers']['anthropic-version'] == '2023-06-01'


def test_commandcode_chat_client_supports_both_protocols(monkeypatch):
    calls = fake_client(monkeypatch, FakeResponse({
        'content': [{'type': 'text', 'text': '你好'}], 'stop_reason': 'end_turn'}))
    anthropic = llm.ChatClient('commandcode', 'https://api.commandcode.ai/provider/v1',
                               'claude-sonnet-4-6', 'key',
                               protocol=llm.PROTOCOL_ANTHROPIC)
    result = anthropic.chat('系统', '用户', temperature=0.1)
    assert result['content'] == '你好' and result['protocol'] == llm.PROTOCOL_ANTHROPIC
    assert calls[0]['url'].endswith('/v1/messages')
    assert calls[0]['json']['max_tokens'] == 4096
    assert 'thinking' not in calls[0]['json']

    calls2 = fake_client(monkeypatch, FakeResponse({
        'choices': [{'message': {'content': '{"ok":true}'}, 'finish_reason': 'stop'}]}))
    openai = llm.ChatClient('commandcode', 'https://api.commandcode.ai/provider/v1',
                            'deepseek/deepseek-v4-flash', 'key',
                            protocol=llm.PROTOCOL_OPENAI)
    result = openai.chat('系统', '用户')
    assert result['content'] == '{"ok":true}' and result['protocol'] == llm.PROTOCOL_OPENAI
    assert calls2[0]['url'].endswith('/v1/chat/completions')
    assert calls2[0]['json']['messages'][0] == {'role': 'system', 'content': '系统'}
    assert 'thinking' not in calls2[0]['json']
    assert 'response_format' not in calls2[0]['json']


def test_commandcode_service_manual_model_and_protocol_override(client):
    service = client.post('/api/llm/services', json={
        'name': 'Command Code', 'provider': 'commandcode',
        'endpoint': 'https://api.commandcode.ai/provider/v1', 'api_key': 'key'}).json()['data']
    assert service['endpoint'] == 'https://api.commandcode.ai/provider'
    assert service['provider_label'] == 'Command Code'

    claude = client.post('/api/llm/services/%s/models' % service['id'], json={
        'provider_model_id': 'claude-sonnet-4-6', 'name': 'Claude'}).json()['data']
    assert claude['protocol'] == llm.PROTOCOL_ANTHROPIC
    deepseek = client.post('/api/llm/services/%s/models' % service['id'], json={
        'provider_model_id': 'deepseek/deepseek-v4-flash', 'name': 'DeepSeek'}).json()['data']
    assert deepseek['protocol'] == llm.PROTOCOL_OPENAI

    updated = client.put('/api/llm/models/%s' % claude['id'], json={
        'protocol': llm.PROTOCOL_OPENAI}).json()['data']
    assert updated['protocol'] == llm.PROTOCOL_OPENAI
    reset = client.put('/api/llm/models/%s' % claude['id'], json={
        'protocol': ''}).json()['data']
    assert reset['protocol'] == llm.PROTOCOL_ANTHROPIC


def test_commandcode_rediscovery_keeps_manual_protocol(client, monkeypatch):
    service = client.post('/api/llm/services', json={
        'name': 'Command Code 2', 'provider': 'commandcode',
        'endpoint': 'https://api.commandcode.ai/provider/v1', 'api_key': 'key'}).json()['data']
    model = client.post('/api/llm/services/%s/models' % service['id'], json={
        'provider_model_id': 'claude-sonnet-4-6', 'name': 'Claude'}).json()['data']
    client.put('/api/llm/models/%s' % model['id'], json={
        'protocol': llm.PROTOCOL_OPENAI})
    monkeypatch.setattr(llm, 'discover_models', lambda *args: {
        'fetched_at': '2026-11-05T00:00:00+08:00',
        'models': [{
            'provider_model_id': 'claude-sonnet-4-6', 'name': 'Claude',
            'metadata': {'supported_endpoints': ['/v1/messages']},
            'protocol': llm.PROTOCOL_ANTHROPIC,
        }],
    })
    client.post('/api/llm/services/%s/discover' % service['id'], json={})
    rows = client.get('/api/llm/services/%s/models' % service['id']).json()['data']
    assert next(item for item in rows if item['id'] == model['id'])['protocol'] == \
        llm.PROTOCOL_OPENAI
