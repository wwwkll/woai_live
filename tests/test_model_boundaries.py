"""模型不可信输出、资源上限与失败后的队列恢复；不调用真实模型。"""
import copy
import gzip
import io
import json
import wave

import httpx
import pytest

from backend.adapters import (DeepSeek, LocalLipSync, ModelRequestError, bounded_post,
                              parse_model_json, resample_wav)
from backend.database import Entity
from backend.comfy_runtime import ComfyClient, ComfyResponseError, safe_file
from test_core import client, started, send, eventually, ready_task


@pytest.mark.parametrize('content', [
    '{"decision":"reply","decision":"skip"}', '{"x":NaN}', '{"x":Infinity}',
    '{"x":1e999}', '[' * 100 + '0' + ']' * 100, '{"x":"\\ud800"}',
    '解释：{"decision":"skip"}', '{"decision":"skip"} trailing',
])
def test_ambiguous_json_is_rejected(content):
    with pytest.raises(json.JSONDecodeError):
        parse_model_json(content)


def test_complete_fence_is_unwrapped_without_changing_business_fields():
    assert parse_model_json('\ufeff```json\n{"decision":"skip","segments":[]}\n```') == {
        'decision': 'skip', 'segments': []}


class Chunks(httpx.SyncByteStream):
    def __init__(self):
        self.reads = 0
        self.closed = False

    def __iter__(self):
        for _ in range(100):
            self.reads += 1
            yield b'x' * 100

    def close(self):
        self.closed = True


def test_response_stops_reading_at_limit_and_closes():
    chunks = Chunks()
    with httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, stream=chunks))) as transport:
        with pytest.raises(ValueError, match='过大'):
            bounded_post(transport, 'http://test', limit=150, seconds=30)
    assert chunks.reads == 2 and chunks.closed


def test_slow_response_stops_at_total_deadline_and_closes(monkeypatch):
    chunks = Chunks()
    clock = iter([0, 31])
    with httpx.Client(transport=httpx.MockTransport(
            lambda request: httpx.Response(200, stream=chunks))) as transport:
        monkeypatch.setattr('backend.adapters.time.monotonic', lambda: next(clock))
        with pytest.raises(httpx.ReadTimeout):
            bounded_post(transport, 'http://test', limit=10000, seconds=30)
    assert chunks.reads == 1 and chunks.closed


def test_compressed_response_is_decoded_once():
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200,
            headers={'content-encoding': 'gzip'}, content=gzip.compress(b'{"ok":true}')))) as transport:
        result = bounded_post(transport, 'http://test', limit=100, seconds=30)
    assert result.json() == {'ok': True}


@pytest.mark.parametrize('route,payload', [('queue', []), ('queue', {}),
    ('queue', {'queue_running': [[1]], 'queue_pending': []}),
    ('history', {'job': {'status': {'completed': 'false', 'status_str': 'success'}}}),
    ('history', {'job': []})])
def test_comfy_protocol_rejects_ambiguous_shapes(monkeypatch, route, payload):
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda *a, **k: original(*a,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload)), **k))
    remote = ComfyClient({'endpoint': 'http://test'})
    with pytest.raises(ComfyResponseError):
        remote.queue() if route == 'queue' else remote.history('job')


@pytest.mark.parametrize('file', [None, [], {'filename': []}, {'filename': 'ok', 'subfolder': 4},
                                 {'filename': 'bad\x00.mp4'}])
def test_comfy_file_shape_rejected(file):
    with pytest.raises(ValueError):
        safe_file(file)


@pytest.mark.parametrize('job', [None, [], {}, {'job_id': '../other'}, {'job_id': '汉字'},
                                 {'job_id': True}, {'job_id': 'x' * 101}])
def test_lip_job_ids_cannot_change_request_path(job):
    with pytest.raises(ValueError):
        LocalLipSync._job_id(job)


@pytest.mark.parametrize('state', [[], None, {}, {'status': []}, {'status': 'unknown'}])
def test_invalid_lip_state_is_rejected_immediately(state):
    with pytest.raises(ValueError, match='状态响应非法'):
        LocalLipSync._state(httpx.Response(200, json=state))


def test_optional_invalid_metrics_do_not_destroy_success(monkeypatch):
    original = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda *a, **k: original(*a,
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json={
            'status': 'succeeded', 'metrics': ['invalid']})), **k))
    LocalLipSync('http://test').wait_stream('safe-job')


@pytest.mark.parametrize('bad', [None, [], {'decision': 'reply', 'segments': [None]},
    {'decision': 'reply', 'segments': [{'id': 1, 'text': '不能朗读', 'emotion': '平静',
                                       'action': {'group_id': 'invented'}}]}])
def test_bad_decision_fails_only_its_task_and_next_message_runs(client, monkeypatch, bad):
    started(client)
    service = client.service
    original = service.mock.decide
    calls = []
    def decide(text, *args, **kwargs):
        calls.append(text)
        return copy.deepcopy(bad) if text == '坏结果' else original(text, *args, **kwargs)
    monkeypatch.setattr(service.mock, 'decide', decide)
    message = send(client, '坏结果', 'bad').json()['id']
    service.tick()
    def failed():
        with service.db.transaction() as db:
            return db.get(Entity, message).status == 'failed'
    eventually(failed)
    assert calls == ['坏结果', '坏结果']
    assert service.status()['session']['status'] == 'running'
    assert not service.status()['session']['memory']
    send(client, '正常结果', 'good')
    assert ready_task(client)['status'] == 'ready'


def test_transport_failure_is_not_retried_or_reported_as_format_error(client, monkeypatch):
    started(client)
    service = client.service
    calls = []
    def fail(*args, **kwargs):
        calls.append(1)
        raise ModelRequestError('LLM_REQUEST_TIMEOUT', '大模型请求等待超时')
    monkeypatch.setattr(service.mock, 'decide', fail)
    message = send(client).json()['id']
    service.tick()
    def failed():
        with service.db.transaction() as db:
            return db.get(Entity, message).status == 'failed'
    eventually(failed)
    with service.db.transaction() as db:
        records = service.db.list(db, 'model_call')
        assert len(records) == 1 and records[0].data['error_code'] == 'LLM_REQUEST_TIMEOUT'
    assert calls == [1] and service.status()['session']['status'] == 'running'


def test_second_attempt_receives_feedback_and_can_recover(client, monkeypatch):
    started(client)
    original = client.service.mock.decide
    snapshots = []
    def decide(text, snapshot, memory):
        snapshots.append(copy.deepcopy(snapshot))
        return {} if len(snapshots) == 1 else original(text, snapshot, memory)
    monkeypatch.setattr(client.service.mock, 'decide', decide)
    send(client)
    task = ready_task(client)
    assert len(snapshots) == 2
    assert snapshots[1]['decision_validation_feedback']['attempt'] == 1
    assert 'decision_validation_feedback' not in task['snapshot']
    context = json.loads(task['prompt_messages'][1]['content'])
    assert context['validation_feedback']['attempt'] == 1


def test_empty_and_missing_audio_rejected():
    with pytest.raises(ValueError):
        resample_wav(b'')
    source = io.BytesIO()
    with wave.open(source, 'wb') as output:
        output.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
        output.writeframes(b'')
    with pytest.raises(ValueError, match='为空'):
        resample_wav(source.getvalue())


def test_long_decoded_audio_is_bounded():
    source = io.BytesIO()
    with wave.open(source, 'wb') as output:
        output.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        output.writeframes(b'\0' * (301 * 8000 * 2))
    with pytest.raises(ValueError, match='300秒'):
        resample_wav(source.getvalue())
