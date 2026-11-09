"""Command Code 双协议适配：OpenAI Chat 与 Anthropic Messages。"""
import json
from types import SimpleNamespace

import backend.llm_services as llm
from backend.database import Entity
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


def test_generic_openai_paths_headers_and_service(client):
    root, discover, chat = llm.paths('openai_compatible', 'https://gw.example.com/v1')
    assert root == 'https://gw.example.com'
    assert discover == 'https://gw.example.com/v1/models'
    assert chat == 'https://gw.example.com/v1/chat/completions'
    assert llm.protocol_for_model('openai_compatible', {'provider_model_id': 'claude-x'}) == \
        llm.PROTOCOL_OPENAI
    headers = llm._headers('key', provider='openai_compatible')
    assert headers['Authorization'] == 'Bearer key'
    assert 'x-api-key' not in headers

    service = client.post('/api/llm/services', json={
        'name': '网关A', 'provider': 'openai_compatible',
        'endpoint': 'https://gw.example.com/v1', 'api_key': 'key'}).json()['data']
    assert service['endpoint'] == 'https://gw.example.com'
    assert service['provider_label'] == 'OpenAI 格式（兼容网关）'
    model = client.post('/api/llm/services/%s/models' % service['id'], json={
        'provider_model_id': 'gateway-pro', 'name': '网关模型'}).json()['data']
    assert model['protocol'] == llm.PROTOCOL_OPENAI


def test_generic_anthropic_paths_headers_and_service(client):
    root, discover, _ = llm.paths('anthropic_compatible', 'https://api.anthropic.com/v1')
    assert discover == root + '/v1/models'
    assert llm.protocol_for_model('anthropic_compatible', {'provider_model_id': 'gw-pro'}) == \
        llm.PROTOCOL_ANTHROPIC
    headers = llm._headers('key', provider='anthropic_compatible')
    assert headers['x-api-key'] == 'key'
    assert 'Authorization' not in headers
    assert headers['anthropic-version'] == '2023-06-01'
    assert llm.call_url('anthropic_compatible', 'https://api.anthropic.com',
                        llm.PROTOCOL_ANTHROPIC) == 'https://api.anthropic.com/v1/messages'

    service = client.post('/api/llm/services', json={
        'name': '网关B', 'provider': 'anthropic_compatible',
        'endpoint': 'https://api.anthropic.com', 'api_key': 'key'}).json()['data']
    assert service['provider_label'] == 'Anthropic 格式（兼容网关）'
    model = client.post('/api/llm/services/%s/models' % service['id'], json={
        'provider_model_id': 'gw-pro', 'name': '网关Claude'}).json()['data']
    assert model['protocol'] == llm.PROTOCOL_ANTHROPIC


def test_generic_anthropic_discovery_and_chat(monkeypatch):
    calls = fake_client(monkeypatch, FakeResponse({'data': [
        {'id': 'gw-pro', 'display_name': '网关Claude'}]}))
    result = llm.discover_models('anthropic_compatible', 'https://api.anthropic.com', 'key')
    assert calls[0]['url'] == 'https://api.anthropic.com/v1/models'
    assert calls[0]['headers']['x-api-key'] == 'key'
    assert result['models'][0]['name'] == '网关Claude'
    assert result['models'][0]['protocol'] == llm.PROTOCOL_ANTHROPIC

    calls2 = fake_client(monkeypatch, FakeResponse({
        'content': [{'type': 'text', 'text': '{"ok":true}'}], 'stop_reason': 'end_turn'}))
    probe = llm.probe_chat('anthropic_compatible', 'https://api.anthropic.com',
                           'gw-pro', 'key')
    assert probe['ok'] is True
    assert calls2[0]['url'] == 'https://api.anthropic.com/v1/messages'
    assert calls2[0]['headers']['x-api-key'] == 'key'
    assert calls2[0]['json']['system'].startswith('只输出JSON')

    calls3 = fake_client(monkeypatch, FakeResponse({
        'content': [{'type': 'text', 'text': '你好'}], 'stop_reason': 'end_turn'}))
    chat = llm.ChatClient('anthropic_compatible', 'https://api.anthropic.com',
                          'gw-pro', 'key', max_tokens=1024, thinking=True)
    result = chat.chat('系统', '用户', temperature=0.1)
    assert result['content'] == '你好' and result['protocol'] == llm.PROTOCOL_ANTHROPIC
    assert calls3[0]['json']['max_tokens'] == 1024
    assert 'thinking' not in calls3[0]['json']


def test_model_delete_and_rebind_protection(client):
    service = client.post('/api/llm/services', json={
        'name': '删除用服务', 'provider': 'openai_compatible',
        'endpoint': 'https://gw.example.com/v1', 'api_key': 'key'}).json()['data']
    kept = client.post('/api/llm/services/%s/models' % service['id'], json={
        'provider_model_id': 'keep-model', 'name': '保留模型',
        'context_tokens': 50000, 'max_output_tokens': 4000}).json()['data']
    removed = client.post('/api/llm/services/%s/models' % service['id'], json={
        'provider_model_id': 'drop-model', 'name': '删除模型'}).json()['data']
    assert client.delete('/api/llm/models/%s' % removed['id']).status_code == 200
    rows = client.get('/api/llm/services/%s/models' % service['id']).json()['data']
    assert [row['provider_model_id'] for row in rows] == ['keep-model']

    with client.service.db.transaction() as db:
        row = db.get(Entity, kept['id'])
        client.service.db.change(row, {**row.data, 'verified': True,
                                       'verification': {'ok': True, 'summary': '测试替身'}},
                                 'active')
    client.put('/api/llm/bindings/review', json={
        'service_id': service['id'], 'model_id': kept['id'],
        'params': {'timeout_seconds': 60, 'max_output_tokens': 4000,
                   'context_tokens': 50000}}).raise_for_status()
    blocked = client.delete('/api/llm/models/%s' % kept['id'])
    assert blocked.status_code == 409
    assert '场景' in blocked.json()['detail']
    assert client.delete('/api/llm/models/%s' % removed['id']).status_code == 404


def test_save_binding_auto_verifies_and_applies(client, monkeypatch):
    service = client.post('/api/llm/services', json={
        'name': '自动验证服务', 'provider': 'openai_compatible',
        'endpoint': 'https://gw.example.com/v1', 'api_key': 'key'}).json()['data']
    model = client.post('/api/llm/services/%s/models' % service['id'], json={
        'provider_model_id': 'auto-model', 'name': '自动验证模型',
        'context_tokens': 60000, 'max_output_tokens': 4000}).json()['data']
    assert model['verified'] is False
    monkeypatch.setattr(llm, 'probe_chat', lambda *a, **k: {
        'ok': True, 'summary': '自动验证通过', 'checked_at': '2026-11-07T00:00:00+08:00'})
    response = client.put('/api/llm/bindings/review', json={
        'service_id': service['id'], 'model_id': model['id'],
        'params': {'timeout_seconds': 60, 'max_output_tokens': 4000,
                   'context_tokens': 60000}})
    assert response.status_code == 200, response.text
    data = response.json()['data']
    assert data['ready'] is True
    binding = next(item for item in client.get('/api/llm/bindings').json()['data']
                   if item['scene'] == 'review')
    assert binding['service_name'] == '自动验证服务'
    rows = client.get('/api/llm/services/%s/models' % service['id']).json()['data']
    verified = next(row for row in rows if row['id'] == model['id'])
    assert verified['verified'] is True
    assert verified['verification']['summary'] == '自动验证通过'


def test_save_binding_auto_verify_failure_blocks(client, monkeypatch):
    service = client.post('/api/llm/services', json={
        'name': '失败验证服务', 'provider': 'openai_compatible',
        'endpoint': 'https://gw.example.com/v1', 'api_key': 'key'}).json()['data']
    model = client.post('/api/llm/services/%s/models' % service['id'], json={
        'provider_model_id': 'fail-model', 'name': '失败验证模型',
        'context_tokens': 60000, 'max_output_tokens': 4000}).json()['data']

    def fail(*args, **kwargs):
        raise llm.LLMError('LLM_TIMEOUT', '自动验证失败示例', 504)

    monkeypatch.setattr(llm, 'probe_chat', fail)
    response = client.put('/api/llm/bindings/review', json={
        'service_id': service['id'], 'model_id': model['id'],
        'params': {'timeout_seconds': 60, 'max_output_tokens': 4000,
                   'context_tokens': 60000}})
    assert response.status_code == 504
    assert '自动验证失败示例' in response.json()['detail']
    binding = next(item for item in client.get('/api/llm/bindings').json()['data']
                   if item['scene'] == 'review')
    assert binding['service_name'] != '失败验证服务'
    rows = client.get('/api/llm/services/%s/models' % service['id']).json()['data']
    assert next(row for row in rows if row['id'] == model['id'])['verified'] is False


class FakeStreamContext:
    def __init__(self, status_code, lines):
        self.status_code = status_code
        self.lines = lines

    def read(self):
        return b''

    def iter_lines(self):
        return iter(self.lines)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeStreamClient:
    def __init__(self, calls, stream):
        self.calls = calls
        self.stream_response = stream

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def close(self):
        pass

    def stream(self, method, url, json=None, headers=None):
        self.calls.append({'method': method, 'url': url, 'json': json, 'headers': headers})
        return self.stream_response


def fake_stream_client(monkeypatch, lines, status_code=200):
    calls = []
    monkeypatch.setattr(llm.httpx, 'Client',
                        lambda **kwargs: FakeStreamClient(calls, FakeStreamContext(status_code, lines)))
    return calls


def test_chatclient_stream_openai_payload_and_usage(monkeypatch):
    sse = [
        'data: ' + json.dumps({'choices': [{'delta': {'content': '{"ok"'}, 'finish_reason': None}]}),
        '',
        'data: ' + json.dumps({'choices': [{'delta': {'content': ':true}'}, 'finish_reason': 'stop'}]}),
        '',
        'data: ' + json.dumps({'usage': {'prompt_tokens': 1000,
                                         'prompt_tokens_details': {'cached_tokens': 900},
                                         'completion_tokens': 7, 'total_tokens': 1007},
                               'choices': []}),
        'data: [DONE]',
    ]
    calls = fake_stream_client(monkeypatch, sse)
    chat = llm.ChatClient('commandcode', 'https://api.commandcode.ai/provider/v1',
                          'z-ai/glm-5.3-flash', 'key', max_tokens=16384, timeout=60)
    result = chat.chat('系统', '用户', temperature=0.2, stream=True)
    assert result['content'] == '{"ok":true}'
    assert result['finish_reason'] == 'stop'
    assert result['usage']['cache_hit_tokens'] == 900
    assert result['usage']['cache_hit_rate'] == 0.9
    assert result['usage']['prompt_tokens'] == 1000
    assert result['usage']['completion_tokens'] == 7
    call = calls[0]
    assert call['url'] == 'https://api.commandcode.ai/provider/v1/chat/completions'
    assert call['json']['stream'] is True
    assert call['json']['stream_options'] == {'include_usage': True}


def test_chatclient_stream_anthropic_events(monkeypatch):
    sse = [
        'data: ' + json.dumps({'type': 'message_start', 'message': {
            'usage': {'input_tokens': 2000, 'cache_read_input_tokens': 1800}}}),
        'data: ' + json.dumps({'type': 'content_block_delta',
                               'delta': {'type': 'text_delta', 'text': '{"ok"'}}),
        'data: ' + json.dumps({'type': 'content_block_delta',
                               'delta': {'type': 'text_delta', 'text': ':true}'}}),
        'data: ' + json.dumps({'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'},
                               'usage': {'output_tokens': 9}}),
        'data: [DONE]',
    ]
    calls = fake_stream_client(monkeypatch, sse)
    chat = llm.ChatClient('anthropic_compatible', 'https://api.anthropic.com', 'gw-pro',
                          'key', max_tokens=16384, timeout=60)
    result = chat.chat('系统', '用户', stream=True)
    assert result['content'] == '{"ok":true}'
    assert result['finish_reason'] == 'end_turn'
    assert result['usage']['prompt_tokens'] == 2000
    assert result['usage']['cache_hit_tokens'] == 1800
    assert result['usage']['completion_tokens'] == 9
    assert calls[0]['url'] == 'https://api.anthropic.com/v1/messages'
    assert calls[0]['json']['stream'] is True
    assert 'stream_options' not in calls[0]['json']
    assert calls[0]['headers']['x-api-key'] == 'key'


def test_stage_review_calls_are_stream(monkeypatch):
    """审核调用必须走流式：空闲检测而非整体时限。"""
    captured = {}

    class FakeAuditClient:
        def __init__(self):
            self.timeout = None

        def chat(self, system, user, *, temperature=0.2, stream=False, progress=None,
                 http_client=None):
            captured['stream'] = stream
            captured['temperature'] = temperature
            captured['progress'] = progress
            return {'content': '{"issues":[]}', 'usage': {}, 'finish_reason': 'stop'}

    import backend.drama.stage_review as stub

    class FakeFactory:
        def __init__(self, service):
            pass

        def client_for(self, resolved, session_id=None):
            return FakeAuditClient()

    reviews = stub.StageReviewService.__new__(stub.StageReviewService)
    reviews.usage_log = type('L', (), {'write': staticmethod(lambda row: None)})()
    reviews.service = SimpleNamespace(simulation=False)
    monkeypatch.setattr(stub, 'LLMServices', FakeFactory)
    reviews._call_once({}, {'timeout_seconds': 60}, 's', 'u', 60, progress=lambda info: None)
    assert captured['stream'] is True
    assert captured['temperature'] == 0.2
    assert callable(captured['progress'])


def test_stream_progress_reports_counts(monkeypatch):
    sse = [
        'data: ' + json.dumps({'choices': [
            {'delta': {'content': '正文一二'}, 'finish_reason': None}]}),
        'data: ' + json.dumps({'choices': [
            {'delta': {'reasoning_content': '思考思考'}, 'finish_reason': None}]}),
        'data: ' + json.dumps({'choices': [
            {'delta': {'content': '结尾'}, 'finish_reason': 'stop'},
            ],
        }),
        'data: [DONE]',
    ]
    calls = fake_stream_client(monkeypatch, sse)
    monkeypatch.setattr(llm, 'STREAM_PROGRESS_SECONDS', 0)
    seen = []
    chat = llm.ChatClient('commandcode', 'https://api.commandcode.ai/provider/v1',
                          'z-ai/glm-5.3-flash', 'key', timeout=60)
    result = chat.chat('系统', '用户', stream=True,
                       progress=lambda info: seen.append(info))
    assert result['content'] == '正文一二结尾'
    assert seen, 'progress callback should fire during streaming'
    assert seen[-1]['final'] is True
    assert seen[-1]['text_chars'] == 6
    assert seen[-1]['reasoning_chars'] == 4
    for entry in seen:
        assert set(entry).issubset({'elapsed_seconds', 'text_chars', 'reasoning_chars', 'final'})
