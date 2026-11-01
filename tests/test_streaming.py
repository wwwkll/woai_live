"""逐句真实文件桥的替身集成测试；不调用线上模型或音频硬件。"""
import io
import threading
import time
import wave
from pathlib import Path

import av
import pytest
from PIL import Image
from sqlalchemy import select
from sqlalchemy.dialects.mysql import dialect
from sqlalchemy.schema import CreateTable

from backend.choreography import plan
from backend.database import Entity, Event
from backend.generation import PerformanceRequest
from backend.runtime_media import render_performance
from test_core import client, seed, send, started, eventually, edge


def video(path, frames=50):
    with av.open(str(path), 'w') as output:
        stream = output.add_stream('libx264', rate=25)
        stream.width, stream.height, stream.pix_fmt = 64, 48, 'yuv420p'
        for n in range(frames):
            for packet in stream.encode(av.VideoFrame.from_image(Image.new('RGB', (64, 48), (n * 3 % 255, 40, 90)))):
                output.mux(packet)
        for packet in stream.encode(None):
            output.mux(packet)


def wav(samples=19200):
    data = io.BytesIO()
    with wave.open(data, 'wb') as output:
        output.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
        output.writeframes(b'\0' * samples * 2)
    return data.getvalue()


def setup_real(client, tmp_path, monkeypatch, count=2, block=None, fail=False, stream_lips=None,
               parallel=False, barrier=None):
    seed(client)
    path = tmp_path / 'source.mp4'
    video(path)
    with path.open('rb') as source:
        obj = client.service.store.put(source, 1024**2)
    with client.service.db.transaction() as db:
        a = db.get(Entity, 'a')
        a.data = {**a.data, 'object': obj}
        for id, provider in [('llm', 'deepseek'), ('tts', 'qwen3_tts'), ('lip_sync', 'musetalk')]:
            row = db.get(Entity, id)
            row.data = {**row.data, 'provider': provider, 'endpoint': 'http://test'}
    client.service.simulation = False
    monkeypatch.setattr(client.service.vault, 'get', lambda _: 'test-key')
    class LLM:
        def decide(self, *args):
            return {'decision': 'reply', 'reason': 'test', 'segments': [
                {'id': n + 1, 'text': str(n), 'emotion': '平静', 'action': {'category': '普通说话'}} for n in range(count)]}
    calls = []
    tts_parallel = parallel
    class TTS:
        parallel = tts_parallel
        def __init__(self, *args): pass
        def synthesize(self, text, **options):
            calls.append(text)
            if barrier is not None:
                barrier.wait()
            if text == '1':
                if block:
                    assert block.wait(8)
                if fail:
                    raise ValueError('test second sentence failure')
            return wav(), {}
    class Lips:
        def __init__(self, *args): pass
        def render(self, source, audio, **options):
            return source.read_bytes()
    monkeypatch.setattr('backend.service.DeepSeek', lambda *args: LLM())
    monkeypatch.setattr('backend.service.LocalTTS', TTS)
    monkeypatch.setattr('backend.service.LocalLipSync', stream_lips or Lips)
    session = client.post('/api/sessions/start', headers={'Idempotency-Key': 'stream'}).json()
    message = send(client).json()
    client.service.tick()
    return session, message, calls


def offered(client):
    client.service.tick()
    return client.service.status()['current']


def pending_stream(client, message, chunks=1):
    state = client.service.status()
    task = state['next']
    if task and len(task.get('media_chunks', [])) >= chunks:
        return task
    detail = client.get('/api/messages/' + message['id']).json()['task']
    assert detail['status'] != 'failed', detail.get('error')
    return None


def consume(client, session, task, chunk):
    return client.post('/api/playback/ack', json={'epoch': session['epoch'], 'task_id': task['id'],
                       'chunk_index': chunk['index'], 'played_pts': chunk['offset'] + chunk['plan']['end_pts'],
                       'clock_quality': 'simulation'})


def test_first_sentence_plays_before_second_tts_finishes(client, tmp_path, monkeypatch):
    gate = threading.Event()
    session, message, calls = setup_real(client, tmp_path, monkeypatch, block=gate)
    try:
        eventually(lambda: pending_stream(client, message))
        task = offered(client)
        assert not task['generation_complete'] and len(task['media_chunks']) == 1
        assert task['media_chunks'][0]['playback_audio']['checksum']
        assert consume(client, session, task, task['media_chunks'][0]).status_code == 200
        assert client.service.status()['current']['status'] == 'playing'
        assert client.service.status()['session']['memory'] == []
        gate.set()
        eventually(lambda: client.service.status()['current']['generation_complete'])
        task = client.service.status()['current']
        assert consume(client, session, task, task['media_chunks'][1]).status_code == 200
        assert client.service.status()['current'] is None
        detail = client.get('/api/messages/' + message['id']).json()
        assert detail['task']['status'] == 'completed'
        assert detail['task']['played_segments'] == [1, 2]
        assert detail['model_calls'][0]['duration_ms'] >= 0
        stages = [e['data'] for e in detail['events'] if e['kind'] == 'generation.stage']
        assert any(s['stage'] == 'tts.request' and s['segment_id'] == 2 for s in stages)
        assert all(s['duration_ms'] >= 0 for s in stages)
    finally:
        gate.set()


def test_later_generation_failure_cannot_complete_current_reply(client, tmp_path, monkeypatch):
    gate = threading.Event()
    session, message, _ = setup_real(client, tmp_path, monkeypatch, block=gate, fail=True)
    try:
        eventually(lambda: pending_stream(client, message))
        task = offered(client)
        consume(client, session, task, task['media_chunks'][0])
        gate.set()
        eventually(lambda: client.service.status()['session']['status'] == 'faulted')
        detail = client.get('/api/messages/' + message['id']).json()
        assert detail['task']['status'] == 'failed' and detail['task']['played_segments'] == [1]
        assert client.service.status()['session']['memory'][0]['complete'] is False
        assert any(e['data'].get('status') == 'failed' for e in detail['events'])
    finally:
        gate.set()


def test_cancel_unplayed_stream_rejects_late_sentence(client, tmp_path, monkeypatch):
    gate = threading.Event()
    _, message, _ = setup_real(client, tmp_path, monkeypatch, block=gate)
    try:
        eventually(lambda: pending_stream(client, message))
        assert client.post('/api/sessions/end').status_code == 200
        gate.set()
        eventually(lambda: client.get('/api/messages/' + message['id']).json()['task']['status'] == 'cancelled')
        assert client.service.status()['session'] is None
    finally:
        gate.set()


def test_next_message_accepted_while_current_still_generating(client, tmp_path, monkeypatch):
    gate = threading.Event()
    session, message, calls = setup_real(client, tmp_path, monkeypatch, count=2, block=gate)
    try:
        eventually(lambda: pending_stream(client, message))
        task = offered(client)
        assert not task['generation_complete']
        second = send(client, '排队中的第二条', 'queued-second').json()
        client.service.tick()
        state = client.service.status()
        assert state['current']['id'] == task['id']
        assert state['next'] and state['next']['message_id'] == second['id']
        assert state['queues']['reply']['count'] == 0
    finally:
        gate.set()


def test_prepare_queue_accepts_multiple_waiting_tasks(client):
    from backend.database import Entity
    session = started(client)
    with client.service.db.transaction() as db:
        message = client.service.db.add(db, 'message', {'text': '当前', 'received_at': time.time()}, 'playing', session['id'])
        task = client.service.db.add(db, 'task', {
            'message_id': message.id, 'text': '当前', 'snapshot': {}, 'accepted_at': time.time(),
            'plan': {'end_pts': 48000, 'speech_start': 0, 'speech_end': 48000, 'end': 'A',
                     'segments': [], 'duration': 1},
            'segments': [], 'played_pts': 0, 'played_segments': [], 'streaming': False,
            'generation_complete': True}, 'playing', session['id'])
        row = db.get(Entity, session['id'])
        client.service.db.change(row, {**row.data, 'current': task.id})
    client.service.heartbeat = time.monotonic()
    messages = [send(client, f'排队{i}', f'queue-{i}').json() for i in range(4)]
    for _ in range(4):
        client.service.tick()
    state = client.service.status()
    slots = client.service.config['scheduler']['prepare_slots']
    assert state['queues']['waiting']['count'] == slots
    assert state['queues']['reply']['count'] == 1
    queue = state['session']['queue']
    assert len(queue) == slots and state['session']['next'] == queue[0]
    with client.service.db.transaction() as db:
        accepted = [db.get(Entity, id) for id in queue]
        assert [item.data['depends_on'] for item in accepted] == [state['session']['current']] + queue[:-1]
        assert {item.data['message_id'] for item in accepted} == {m['id'] for m in messages[:slots]}
    # 结束会话取消全部等待任务，不只取消next。
    assert client.post('/api/sessions/end').status_code == 200
    with client.service.db.transaction() as db:
        assert all(db.get(Entity, id).status == 'cancelled' for id in queue)
        assert not db.get(Entity, session['id']).data['queue']


def test_wait_generation_returns_after_previous_reply_submitted(client):
    """后续回复只需等上一条最后一句提交，不应等它的口型渲染完成。"""
    session = started(client)
    with client.service.db.transaction() as db:
        message = client.service.db.add(db, 'message', {'text': '上一条', 'received_at': time.time()},
                                        'playing', session['id'])
        task = client.service.db.add(db, 'task', {
            'message_id': message.id, 'text': '上一条', 'snapshot': {}, 'accepted_at': time.time(),
            'segments': [{'id': 1}], 'media_chunks': [{'index': 0, 'final': True}],
            'plan': {'end_pts': 48000}, 'played_pts': 0, 'played_segments': [],
            'streaming': True, 'planning_complete': True, 'generation_complete': False}, 'ready', session['id'])
    result, deadline = [], time.monotonic() + .5
    def run():
        try:
            client.service.wait_generation(task.id, lambda: time.monotonic() > deadline)
            result.append('returned')
        except InterruptedError:
            result.append('cancelled')
    worker = threading.Thread(target=run)
    worker.start()
    worker.join(timeout=1)
    assert result == ['returned']


def test_backpressure_limits_unconsumed_sentences(client, tmp_path, monkeypatch):
    session, message, calls = setup_real(client, tmp_path, monkeypatch, count=4)
    ahead = client.service.config['scheduler']['render_ahead']
    eventually(lambda: pending_stream(client, message, 2))
    eventually(lambda: len(calls) == ahead)
    time.sleep(.1)
    # 正常待播不再复用模型总期限；旧配置缺省使用600秒队列无进展宽限。
    client.service.config['timeouts']['model_request_total_seconds'] = .05
    time.sleep(.15)
    assert calls == [str(index) for index in range(ahead)]
    client.service.config['timeouts']['model_request_total_seconds'] = 120
    task = offered(client)
    consume(client, session, task, task['media_chunks'][0])
    eventually(lambda: len(client.service.status()['current']['media_chunks']) == 4)
    time.sleep(.15)
    assert calls == [str(index) for index in range(4)]
    task = client.service.status()['current']
    consume(client, session, task, task['media_chunks'][1])
    eventually(lambda: client.service.status()['current']['generation_complete'])
    task = client.service.status()['current']
    assert consume(client, session, task, task['media_chunks'][3]).status_code == 409
    for chunk in task['media_chunks'][2:]:
        assert consume(client, session, task, chunk).status_code == 200


@pytest.mark.parametrize('enhance', [False, True])
def test_silent_tail_bypasses_lipsync_and_preserves_full_legal_exit(client, tmp_path, enhance):
    path = tmp_path / 'source.mp4'
    video(path)
    with path.open('rb') as source:
        obj = client.service.store.put(source, 1024**2)
    assets = [edge(object=obj)]
    seen = []
    class TTS:
        def synthesize(self, *args, **kwargs): return wav(19201), {}
    class Lips:
        gfpgan = enhance
        def render(self, source, audio, **options):
            assert options['options']['gfpgan'] is enhance
            with wave.open(str(audio), 'rb') as reader:
                seen.append(reader.getnframes())
            return source.read_bytes()
    request = PerformanceRequest('test', 1, 'test', [{'id': 1, 'text': '短句', 'emotion': '平静',
                                 'action': {'category': '普通说话'}}], 'A', 'A', 1)
    result = render_performance(request, {}, assets, {'speaking': ['a']}, TTS(), Lips(),
                                client.service.store, tmp_path / 'cache')
    assert seen == [19201]
    p = result['plan']
    # 完整动作仍保留到合法出口，但语音结束后的底片按 fit_speed_max 本地加速。
    assert p['end_pts'] > p['speech_end']
    assert p['segments'][-1]['speed'] == 1.0
    assert p['segments'][-1]['tail_speed'] == 1.3
    with av.open(str(client.service.store.path(result['video']['key']))) as source:
        assert sum(1 for _ in source.decode(video=0)) == (p['end_pts'] + 1919) // 1920


def test_shorter_candidate_does_not_override_explicit_action():
    assets = [edge('long', duration=10, frame_count=250), edge('short')]
    p = plan(assets, {'speaking': ['long', 'short']}, 'A', 'A', 1, 5, minimize_tail=True)
    assert p['segments'][0]['asset_id'] == 'short'
    p = plan(assets, {'speaking': ['long', 'short']}, 'A', 'A', 1, 5, asset_id='long', minimize_tail=True)
    assert p['segments'][0]['asset_id'] == 'long'
    assets[0]['allow_self_loop'] = False
    p = plan(assets, {'speaking': ['long', 'short']}, 'A', 'A', 1, 5, previous_asset_id='long')
    assert p['segments'][0]['asset_id'] == 'short'


def test_minimize_tail_prefers_close_duration_and_accelerates_tail():
    assets = [edge('long', duration=10, frame_count=250), edge('short', duration=4, frame_count=100)]
    p = plan(assets, {'speaking': ['long', 'short']}, 'A', 'A', 3.68, 5, minimize_tail=True)
    assert p['segments'][0]['asset_id'] == 'short'
    assert p['segments'][0]['speed'] == 1.0
    assert p['segments'][0]['tail_speed'] == 1.3
    assert p['end_pts'] - p['speech_end'] < 48000 * .5


def test_fit_speed_caps_overlong_asset_tail():
    assets = [edge('long', duration=10, frame_count=250)]
    p = plan(assets, {'speaking': ['long']}, 'A', 'A', 5.12, 5, minimize_tail=True)
    assert p['segments'][0]['speed'] == 1.0
    assert p['segments'][0]['tail_speed'] == 1.3
    assert 0 < p['end_pts'] - p['speech_end'] < 48000 * 4


def test_event_precision_and_redacted_stage_export(client):
    ddl = str(CreateTable(Event.__table__).compile(dialect=dialect()))
    assert 'FLOAT(53)' in ddl
    with client.service.db.transaction() as db:
        seq = client.service.db.event(db, 'generation.stage', {'stage': 'tts.request', 'duration_ms': 1.25,
                                    'segment_id': 1, 'api_key': 'never-export'})
        event = db.scalar(select(Event).where(Event.seq == seq))
        assert event is None  # 高频诊断不再写业务events表
    exact = client.service.db.events(after=seq-1)[0]['data']['recorded_at']
    event = client.get('/api/events?after=' + str(seq - 1)).json()[0]
    assert event['time'] == exact
    exported = client.get('/api/diagnostics').json()
    assert 'never-export' not in str(exported)
    assert exported['events'][-1]['data']['duration_ms'] == 1.25


def test_workbench_consumes_each_sentence_once_with_local_timestamps(client, tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QGuiApplication
    from workbench.__main__ import Bridge, Frames
    app = QGuiApplication.instance() or QGuiApplication([])
    gate = threading.Event()
    session, message, _ = setup_real(client, tmp_path, monkeypatch, block=gate)
    errors, consumed, started = [], [], []
    def request(self, path, method='GET', data=None, callback=None, key=None, raw=False):
        def deliver():
            response = client.request(method, '/api' + path, json=data)
            if response.status_code >= 400:
                errors.append(response.text)
                return
            if path == '/playback/ack':
                consumed.append(data['played_pts'])
            self.connection = True
            if callback:
                callback(response.content if raw else response.json())
        QTimer.singleShot(0, deliver)
    monkeypatch.setattr(Bridge, 'request', request)
    bridge = Bridge(Frames(), software_clock=True)
    bridge.timer.stop()
    original_offer = bridge.player.offer
    def offer(task, pcm):
        if 'chunk_index' not in task:
            return original_offer(task, pcm)
        started.append(task['chunk_index'])
        if task['chunk_index'] == 0:
            # 确认工作台已经开始首句之后，才允许后句TTS返回。
            assert not client.service.status()['current']['generation_complete']
            gate.set()
        original_offer(task, pcm)
    monkeypatch.setattr(bridge.player, 'offer', offer)
    try:
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            client.service.tick()
            bridge.poll()
            app.processEvents()
            detail = client.get('/api/messages/' + message['id']).json()['task']
            if detail and detail['status'] in ('failed', 'completed'):
                break
            time.sleep(.02)
        assert not errors, errors
        assert detail['status'] == 'completed', detail.get('error')
        assert started == [0, 1]
        assert consumed == sorted(consumed)
        assert detail['played_segments'] == [1, 2]
        assert len(detail['playback_metrics']) == 6
    finally:
        gate.set()
        bridge.timer.stop()
        bridge.close()
        app.processEvents()


def test_idle_selection_is_logged_for_replay(client):
    from test_core import started
    session = started(client)
    result = client.post('/api/playback/idle', json={
        'epoch': session['epoch'], 'asset_id': 'a', 'start': 'A', 'end': 'A', 'duration': 2})
    assert result.status_code == 200
    events = client.service.db.events(session_id=session['id'], kind='playback.idle_selected')
    assert events and events[-1]['data']['asset_id'] == 'a'
    assert client.post('/api/playback/idle', json={
        'epoch': 'old', 'asset_id': 'a', 'start': 'A', 'end': 'A', 'duration': 2}).status_code == 409


def test_idle_selection_accepts_asset_in_session_idle_pool(client):
    from test_core import started
    session = started(client)
    with client.service.db.transaction() as db:
        asset = db.get(Entity, 'a')
        asset.data = {**asset.data, 'purpose': 'interaction'}
        row = db.get(Entity, session['id'])
        row.data = {**row.data, 'idle_pool': ['a']}
    result = client.post('/api/playback/idle', json={
        'epoch': session['epoch'], 'asset_id': 'a', 'start': 'A', 'end': 'A', 'duration': 2})
    assert result.status_code == 200


def test_workbench_does_not_offer_task_from_idle_decoder_while_staging(client, tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtGui import QGuiApplication
    import workbench.__main__ as wb
    class FakeFrames(QObject):
        ready = Signal(int)
        failure = Signal(int, str)
        def __init__(self):
            super().__init__()
            self.generation = 0
            self.available_until = 0
            self.decoded_end = False
            self.last = None
            self.done = False
        def open(self, *args, **kwargs): pass
        def stop(self): self.generation += 1
        def present(self, pts): return None
    monkeypatch.setattr(wb, 'VideoFrames', FakeFrames)
    app = QGuiApplication.instance() or QGuiApplication([])
    monkeypatch.setattr(wb.Bridge, 'request', lambda self, *args, **kwargs: None)
    bridge = wb.Bridge(wb.Frames(), software_clock=True)
    bridge.timer.stop()
    bridge.video_timer.stop()
    try:
        task = {'id': 't', 'chunk_index': 0, 'streaming': True, 'lip_job': 'job',
                'lip_first_frame': 0, 'lip_last_frame': 10,
                'plan': {'segments': [{'start': 'P'}], 'end_pts': 101},
                'video': {}, 'segments': []}
        bridge.state['session'] = {'epoch': 'e', 'status': 'running'}
        bridge.state['current'] = {'id': 't'}
        bridge.epoch, bridge.idle_pose = 'e', 'P'
        bridge.pending_media = (task, b'', Path('base.mp4'), 'e')
        bridge.start_pending_video()
        # 待机仍在播放时只启动staged，不能把当前待机解码器提前标记为任务。
        assert bridge.video_mode != 'task'
        assert bridge.staged_video is not None
        offers = []
        monkeypatch.setattr(bridge.player, 'offer', lambda task, pcm: offers.append(task['id']))
        bridge.video_mode = 'idle'
        bridge.video.generation = 1
        bridge.video_ready(1)
        assert offers == []
        # 即使模式被误置为task，staged尚未激活时也不能用旧解码器开播。
        bridge.video_mode = 'task'
        bridge.video.generation = 2
        bridge.video_ready(2)
        assert offers == []
    finally:
        bridge.close()
        app.processEvents()


def test_workbench_does_not_restart_idle_after_staged_task_activates(client, tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtGui import QGuiApplication
    import workbench.__main__ as wb
    class FakeFrames(QObject):
        ready = Signal(int)
        failure = Signal(int, str)
        def __init__(self):
            super().__init__()
            self.generation = 0
            self.available_until = 0
            self.decoded_end = False
            self.last = None
            self.done = False
        def open(self, *args, **kwargs): pass
        def stop(self): self.generation += 1
        def present(self, pts): return None
    monkeypatch.setattr(wb, 'VideoFrames', FakeFrames)
    app = QGuiApplication.instance() or QGuiApplication([])
    monkeypatch.setattr(wb.Bridge, 'request', lambda self, *args, **kwargs: None)
    bridge = wb.Bridge(wb.Frames(), software_clock=True)
    bridge.timer.stop()
    bridge.video_timer.stop()
    try:
        task = {'id': 't', 'chunk_index': 0, 'streaming': True, 'lip_job': 'job',
                'lip_first_frame': 0, 'lip_last_frame': 10,
                'plan': {'segments': [{'start': 'P'}], 'end_pts': 101},
                'video': {}, 'segments': []}
        bridge.state['simulation'] = False
        bridge.state['session'] = {'epoch': 'e', 'status': 'running'}
        bridge.state['current'] = {'id': 't'}
        bridge.epoch, bridge.idle_pose = 'e', 'P'
        bridge.pending_media = (task, b'', Path('base.mp4'), 'e')
        bridge.start_pending_video()
        assert bridge.staged_video is not None and bridge.opening_media is not None
        bridge.staged_ready_flag = True
        bridge.idle_clip = {'id': 'idle', 'start': 'P', 'end': 'P', 'duration': 10}
        bridge.idle_started = time.monotonic() - 11
        bridge.player.played = 11 * 48000
        bridge.video_mode = 'idle'
        bridge.video.done = True
        calls = []
        monkeypatch.setattr(bridge, 'start_idle', lambda: calls.append('idle'))
        monkeypatch.setattr(bridge.player, 'offer', lambda task, pcm: calls.append(('offer', task['id'])))
        bridge.video_tick()
        assert bridge.task_id == 't' and bridge.video_mode == 'task'
        assert bridge.idle_clip is None and bridge.staged_video is None
        assert calls == [('offer', 't')], '任务激活后不得再用待机覆盖任务解码器'
    finally:
        bridge.close()
        app.processEvents()


def test_workbench_returns_to_idle_after_playback_failure(client, tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtGui import QGuiApplication
    import workbench.__main__ as wb
    class FakeFrames(QObject):
        ready = Signal(int)
        failure = Signal(int, str)
        def __init__(self):
            super().__init__()
            self.generation = 0
            self.available_until = 0
            self.decoded_end = False
            self.last = None
            self.done = False
        def open(self, *args, **kwargs): pass
        def stop(self): self.generation += 1
        def present(self, pts): return None
    monkeypatch.setattr(wb, 'VideoFrames', FakeFrames)
    app = QGuiApplication.instance() or QGuiApplication([])
    monkeypatch.setattr(wb.Bridge, 'request', lambda self, *args, **kwargs: None)
    bridge = wb.Bridge(wb.Frames(), software_clock=True)
    bridge.timer.stop()
    bridge.video_timer.stop()
    try:
        bridge.state['simulation'] = False
        bridge.state['session'] = {'epoch': 'e', 'status': 'running', 'cursor': 'P'}
        bridge.state['current'] = {'id': 't'}
        bridge.state['idle_clips'] = [{'id': 'idle', 'start': 'P', 'end': 'P', 'duration': 10,
                                       'allow_self_loop': True, 'object': {}}]
        bridge.epoch, bridge.idle_pose = 'e', 'P'
        bridge.task_id, bridge.video_mode = 't', 'task'
        bridge.state['overlay'] = '不应残留的弹幕'
        monkeypatch.setattr(bridge, 'load_object', lambda obj, callback: callback(Path('idle.mp4')))
        stopped = []
        monkeypatch.setattr(bridge.video, 'stop', lambda: stopped.append(1))
        import numpy as np
        bridge.fail('流式口型缓冲超时')
        deadline = time.monotonic() + 2
        while bridge.video_mode != 'idle' and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.01)
        assert bridge.task_id is None and bridge.video_mode == 'idle'
        assert bridge.idle_clip and bridge.idle_clip['id'] == 'idle' and not stopped
        assert bridge.state['overlay'] == ''
        # 服务端随后标记 faulted 时仍保持可用待机，不清空画面。
        bridge.state['session'] = {'epoch': 'e', 'status': 'faulted', 'cursor': 'P'}
        bridge.state['current'] = None
        bridge.update_real(bridge.state)
        assert bridge.video_mode == 'idle' and not stopped and bridge.idle_clip
    finally:
        bridge.close()
        app.processEvents()


def test_workbench_preloads_next_reply_without_idle_when_pose_matches(client, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtGui import QGuiApplication
    import workbench.__main__ as wb
    class FakeFrames(QObject):
        ready = Signal(int)
        failure = Signal(int, str)
        def __init__(self):
            super().__init__()
            self.generation = 0
            self.available_until = 0
            self.decoded_end = False
            self.last = None
            self.done = False
        def open(self, *args, **kwargs): pass
        def stop(self): self.generation += 1
        def present(self, pts): return None
    monkeypatch.setattr(wb, 'VideoFrames', FakeFrames)
    app = QGuiApplication.instance() or QGuiApplication([])
    monkeypatch.setattr(wb.Bridge, 'request', lambda self, *args, **kwargs: None)
    bridge = wb.Bridge(wb.Frames(), software_clock=True)
    bridge.timer.stop()
    bridge.video_timer.stop()
    try:
        chunk = {'index': 0, 'offset': 0, 'final': True, 'video': {'key': 'v'}, 'segments': [],
                 'lip_job': 'job', 'lip_first_frame': 0, 'lip_last_frame': 10,
                 'plan': {'segments': [{'mode': 'lip', 'start': 'P', 'end': 'P'}], 'end_pts': 100}}
        current = {'id': 't1', 'streaming': True, 'media_chunks': [chunk],
                   'plan': {'segments': [{'start': 'P', 'end': 'P'}]}}
        following = {'id': 't2', 'streaming': True,
                     'media_chunks': [{**chunk, 'video': {'key': 'v'}, 'segments': [],
                                       'plan': {'segments': [{'mode': 'lip', 'start': 'P', 'end': 'P'}],
                                                'end_pts': 200}}]}
        bridge.state['session'] = {'epoch': 'e', 'status': 'running'}
        bridge.state['current'] = current
        bridge.state['next'] = following
        bridge.epoch, bridge.idle_pose = 'e', 'P'
        bridge.task_id, bridge.stream_id = 't1', 't1'
        bridge.stream_active = {**chunk, 'chunk_index': 0}
        bridge.stream_next = 1
        monkeypatch.setattr(bridge, 'load_object', lambda obj, callback: callback(Path('next.mp4')))
        bridge.prefetch_next(current)
        assert bridge.next_media is not None and bridge.next_staged is not None
        bridge.next_ready = True
        bridge.state['current'], bridge.state['next'] = following, None
        bridge.task_id = None
        bridge.stream_active = None
        monkeypatch.setattr(bridge.player, 'offer', lambda *args: None)
        bridge.update_stream(following)
        # 姿态连续时直接接棒，不启动待机。
        assert bridge.task_id == 't2' and bridge.idle_clip is None
        assert bridge.next_media is None and bridge.next_staged is None
    finally:
        bridge.close()
        app.processEvents()


def test_workbench_playback_queue_labels_video_kinds(client, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtGui import QGuiApplication
    import workbench.__main__ as wb
    class FakeFrames(QObject):
        ready = Signal(int)
        failure = Signal(int, str)
        def __init__(self):
            super().__init__()
            self.generation = 0
            self.available_until = 0
            self.decoded_end = False
            self.last = None
            self.done = False
        def open(self, *args, **kwargs): pass
        def stop(self): self.generation += 1
        def present(self, pts): return None
    monkeypatch.setattr(wb, 'VideoFrames', FakeFrames)
    app = QGuiApplication.instance() or QGuiApplication([])
    monkeypatch.setattr(wb.Bridge, 'request', lambda self, *args, **kwargs: None)
    bridge = wb.Bridge(wb.Frames(), software_clock=True)
    bridge.timer.stop()
    bridge.video_timer.stop()
    try:
        bridge.epoch, bridge.idle_pose = 'e', 'P'
        bridge.state['session'] = {'epoch': 'e', 'status': 'running'}
        bridge.state['idle_clips'] = [
            {'id': 'idleclip', 'start': 'P', 'end': 'P', 'duration': 3,
             'allow_self_loop': True, 'object': {}}]
        monkeypatch.setattr(bridge, 'load_object', lambda obj, callback: callback(Path('idle.mp4')))
        bridge.start_idle()
        assert [item['tag'] for item in bridge.playback_queue()] == ['待机']
        lip = {'id': 't1', 'chunk_index': 0, 'chunk_offset': 0, 'segments': [{'text': '你好'}],
               'plan': {'end_pts': 96000, 'segments': [{'mode': 'lip', 'asset_id': 'aaaaaaaa'}]},
               'render_complete': True}
        bridge_item = {'index': 1, 'segments': [], 'render_complete': True,
                       'plan': {'end_pts': 48000, 'segments': [{'mode': 'silent', 'asset_id': 'bbbbbbbb'}]}}
        bridge.task_id = 't1'
        bridge.stream_active = {**lip, 'media_chunks': [lip, bridge_item]}
        bridge.stream_next = 1
        bridge.pending_media = (bridge_item, b'', Path('chunk.mp4'), 'e')
        queue = bridge.playback_queue()
        assert [item['tag'] for item in queue] == ['口型', '衔接']
        assert [item['state'] for item in queue] == ['当前播放', '预载待播']
    finally:
        bridge.close()
        app.processEvents()


def test_workbench_prefers_shortest_transition_while_bridging(client, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtGui import QGuiApplication
    import workbench.__main__ as wb
    app = QGuiApplication.instance() or QGuiApplication([])
    monkeypatch.setattr(wb.Bridge, 'request', lambda self, *args, **kwargs: None)
    bridge = wb.Bridge(wb.Frames(), software_clock=True)
    bridge.timer.stop()
    bridge.video_timer.stop()
    try:
        bridge.epoch, bridge.idle_pose = 'e', 'P'
        bridge.state['session'] = {'epoch': 'e', 'status': 'running'}
        bridge.state['current'] = {'id': 't'}
        bridge.state['idle_clips'] = [
            {'id': 'long', 'start': 'P', 'end': 'Q', 'duration': 10, 'object': {},
             'allow_self_loop': True, 'purpose': 'idle'},
            {'id': 'short', 'start': 'P', 'end': 'Q', 'duration': 1.2, 'object': {},
             'allow_self_loop': True, 'purpose': 'transition'}]
        monkeypatch.setattr(bridge, 'load_object', lambda obj, callback: None)
        bridge.start_idle()
        # 等待下一句时优先最短的过渡片段，避免 10 秒长待机把回复衔接拖长。
        assert bridge.idle_clip and bridge.idle_clip['id'] == 'short'
    finally:
        bridge.close()
        app.processEvents()


def test_workbench_idle_uses_reachable_transition_after_stable_cycle(client, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtGui import QGuiApplication
    import workbench.__main__ as wb
    class FakeFrames(QObject):
        ready = Signal(int)
        failure = Signal(int, str)
        def __init__(self):
            super().__init__()
            self.generation = 0
            self.available_until = 0
            self.decoded_end = False
            self.last = None
            self.done = False
        def open(self, *args, **kwargs): pass
        def stop(self): self.generation += 1
        def present(self, pts): return None
    monkeypatch.setattr(wb, 'VideoFrames', FakeFrames)
    app = QGuiApplication.instance() or QGuiApplication([])
    monkeypatch.setattr(wb.Bridge, 'request', lambda self, *args, **kwargs: None)
    bridge = wb.Bridge(wb.Frames(), software_clock=True)
    bridge.timer.stop()
    bridge.video_timer.stop()
    try:
        bridge.epoch, bridge.idle_pose = 'e', 'P'
        bridge.state['session'] = {'epoch': 'e', 'status': 'running'}
        bridge.state['idle_clips'] = [
            {'id': 'idle-p', 'start': 'P', 'end': 'P', 'duration': 3, 'object': {}, 'purpose': 'idle'},
            {'id': 'bridge-pq', 'start': 'P', 'end': 'Q', 'duration': 3, 'object': {},
             'purpose': 'transition'},
            {'id': 'idle-q', 'start': 'Q', 'end': 'Q', 'duration': 3, 'object': {}, 'purpose': 'idle'}]
        bridge.last_idle, bridge.idle_recent = 'idle-p', ['idle-p']
        monkeypatch.setattr(bridge, 'load_object', lambda obj, callback: callback(Path('idle.mp4')))
        bridge.start_idle()
        # 当前姿态的稳定待机刚播过时，允许走可继续的过渡到另一姿态，而不是永久重复同一组。
        assert bridge.idle_clip and bridge.idle_clip['id'] == 'bridge-pq'
    finally:
        bridge.close()
        app.processEvents()


def test_workbench_idle_targets_pending_task_entry_pose(client, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtGui import QGuiApplication
    import workbench.__main__ as wb
    class FakeFrames(QObject):
        ready = Signal(int)
        failure = Signal(int, str)
        def __init__(self):
            super().__init__()
            self.generation = 0
            self.available_until = 0
            self.decoded_end = False
            self.last = None
            self.done = False
        def open(self, *args, **kwargs): pass
        def stop(self): self.generation += 1
        def present(self, pts): return None
    monkeypatch.setattr(wb, 'VideoFrames', FakeFrames)
    app = QGuiApplication.instance() or QGuiApplication([])
    monkeypatch.setattr(wb.Bridge, 'request', lambda self, *args, **kwargs: None)
    bridge = wb.Bridge(wb.Frames(), software_clock=True)
    bridge.timer.stop()
    bridge.video_timer.stop()
    try:
        bridge.epoch, bridge.idle_pose = 'e', 'P'
        bridge.state['session'] = {'epoch': 'e', 'status': 'running'}
        bridge.state['idle_clips'] = [
            {'id': 'idle-p', 'start': 'P', 'end': 'P', 'duration': 3, 'object': {}, 'purpose': 'idle'},
            {'id': 'bridge-pq', 'start': 'P', 'end': 'Q', 'duration': 3, 'object': {},
             'purpose': 'transition'},
            {'id': 'idle-q', 'start': 'Q', 'end': 'Q', 'duration': 3, 'object': {}, 'purpose': 'idle'}]
        bridge.pending_media = ({'plan': {'segments': [{'start': 'Q'}]}}, b'', Path('task.mp4'), 'e')
        bridge.last_idle, bridge.idle_recent = 'idle-p', ['idle-p']
        monkeypatch.setattr(bridge, 'load_object', lambda obj, callback: callback(Path('idle.mp4')))
        bridge.start_idle()
        # 有任务等待时必须先走到任务入口姿态，不能继续在P姿态播稳定待机。
        assert bridge.idle_clip and bridge.idle_clip['id'] == 'bridge-pq'
    finally:
        bridge.close()
        app.processEvents()


def test_workbench_idle_skips_dead_end_and_repeats_only_legal_path(client, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtGui import QGuiApplication
    import workbench.__main__ as wb
    class FakeFrames(QObject):
        ready = Signal(int)
        failure = Signal(int, str)
        def __init__(self):
            super().__init__()
            self.generation = 0
            self.available_until = 0
            self.decoded_end = False
            self.last = None
            self.done = False
        def open(self, *args, **kwargs): pass
        def stop(self): self.generation += 1
        def present(self, pts): return None
    monkeypatch.setattr(wb, 'VideoFrames', FakeFrames)
    app = QGuiApplication.instance() or QGuiApplication([])
    monkeypatch.setattr(wb.Bridge, 'request', lambda self, *args, **kwargs: None)
    bridge = wb.Bridge(wb.Frames(), software_clock=True)
    bridge.timer.stop()
    bridge.video_timer.stop()
    try:
        bridge.epoch, bridge.idle_pose = 'e', 'P'
        bridge.state['session'] = {'epoch': 'e', 'status': 'running'}
        bridge.state['idle_clips'] = [
            {'id': 'idle-p', 'start': 'P', 'end': 'P', 'duration': 3, 'object': {}, 'purpose': 'idle'},
            {'id': 'dead-end', 'start': 'P', 'end': 'Z', 'duration': 3, 'object': {},
             'purpose': 'transition'}]
        monkeypatch.setattr(bridge, 'load_object', lambda obj, callback: callback(Path('idle.mp4')))
        bridge.start_idle()
        # 没有素材从Z继续的过渡不能进候选，避免播完停在无法继续的姿态。
        assert bridge.idle_clip and bridge.idle_clip['id'] == 'idle-p'
        # 唯一合法待机被标记为上一片段时仍允许重复，不把无替代误报成回路缺失。
        bridge.idle_clip, bridge.last_idle, bridge.idle_recent = None, 'idle-p', ['idle-p']
        bridge.state['idle_clips'] = [
            {'id': 'idle-p', 'start': 'P', 'end': 'P', 'duration': 3, 'object': {}, 'purpose': 'idle'}]
        bridge.start_idle()
        assert bridge.idle_clip and bridge.idle_clip['id'] == 'idle-p'
        assert bridge.error == ''
    finally:
        bridge.close()
        app.processEvents()


def test_workbench_idle_rotates_pose_after_full_round():
    import workbench.__main__ as wb
    bridge = wb.Bridge.__new__(wb.Bridge)
    bridge.state = {'idle_clips': [
        {'id': 'idle-p1', 'start': 'P', 'end': 'P', 'duration': 3, 'purpose': 'idle'},
        {'id': 'idle-p2', 'start': 'P', 'end': 'P', 'duration': 3, 'purpose': 'idle'},
        {'id': 'to-q', 'start': 'P', 'end': 'Q', 'duration': 1.2, 'purpose': 'transition'},
        {'id': 'idle-q', 'start': 'Q', 'end': 'Q', 'duration': 3, 'purpose': 'idle'},
        {'id': 'to-p', 'start': 'Q', 'end': 'P', 'duration': 1.2, 'purpose': 'transition'}],
        'asset_labels': {}, 'session': {'usage': {}}, 'selection_weights': None}
    bridge.pending_media = bridge.staged_video = None
    bridge.next_ready = False
    bridge.idle_use = {}
    bridge.idle_pose_runs = wb.IDLE_POSE_RUNS - 1
    bridge.idle_pose_seconds = 0
    clip = bridge.choose_idle('P', 'idle-p1', ['idle-p1'])
    # 还没播满一轮时继续在同一姿态的待机片段间切换。
    assert clip['start'] == clip['end'] == 'P'
    bridge.idle_pose_runs = wb.IDLE_POSE_RUNS
    clip = bridge.choose_idle('P', 'idle-p1', ['idle-p1'])
    # 播满20段后走可返回的过渡，去另一姿态的稳定待机，而不是永久困在P。
    assert clip['id'] == 'to-q' and clip['end'] == 'Q'
    bridge.idle_pose_runs = 0
    bridge.idle_pose_seconds = wb.IDLE_POSE_SECONDS
    clip = bridge.choose_idle('P', 'idle-p1', ['idle-p1'])
    # 或累计播放满60秒后同样轮换，两者先到者生效。
    assert clip['id'] == 'to-q' and clip['end'] == 'Q'


def test_workbench_idle_breath_rhythm_between_breath_and_normal():
    import workbench.__main__ as wb
    bridge = wb.Bridge.__new__(wb.Bridge)
    bridge.state = {'idle_clips': [
        {'id': 'breath', 'start': 'P', 'end': 'P', 'duration': 3, 'purpose': 'idle_breath'},
        {'id': 'normal', 'start': 'P', 'end': 'P', 'duration': 3, 'purpose': 'idle'}],
        'asset_labels': {}, 'session': {'usage': {}}, 'selection_weights': None}
    bridge.pending_media = bridge.staged_video = None
    bridge.next_ready = False
    bridge.idle_use = {}
    bridge.idle_pose_runs = 0
    bridge.idle_pose_seconds = 0
    bridge.idle_breath_seconds = 0
    bridge.last_idle = None
    assert bridge.choose_idle('P', None, [])['purpose'] == 'idle_breath'
    # 呼吸累计不足10秒时连续选呼吸，达到后插一段同姿态普通待机。
    bridge.idle_breath_seconds = wb.IDLE_BREATH_SECONDS
    assert bridge.choose_idle('P', 'breath', ['breath'])['purpose'] == 'idle'
    # 没有普通待机时继续用呼吸，不强行换成过渡而提前离开当前姿态。
    bridge.state['idle_clips'] = [
        {'id': 'breath', 'start': 'P', 'end': 'P', 'duration': 3, 'purpose': 'idle_breath'},
        {'id': 'to-q', 'start': 'P', 'end': 'Q', 'duration': 1.2, 'purpose': 'transition'}]
    assert bridge.choose_idle('P', 'breath', ['breath'])['purpose'] == 'idle_breath'


def test_timestamp_migration_changes_only_three_mysql_columns(monkeypatch):
    import importlib
    from types import SimpleNamespace
    migration = importlib.import_module('migrations.versions.0002_timestamp_precision')
    changes = []
    monkeypatch.setattr(migration.op, 'get_bind', lambda: SimpleNamespace(dialect=SimpleNamespace(name='mysql')))
    monkeypatch.setattr(migration.op, 'alter_column', lambda table, column, **values: changes.append((table, column, values)))
    migration.upgrade()
    assert [(t, c) for t, c, _ in changes] == [('entities', 'created'), ('entities', 'updated'), ('events', 'time')]
    assert all(values['type_'].precision == 53 for _, _, values in changes)
    changes.clear()
    monkeypatch.setattr(migration.op, 'get_bind', lambda: SimpleNamespace(dialect=SimpleNamespace(name='sqlite')))
    migration.upgrade()
    assert changes == []


@pytest.mark.skip(reason='备份仅允许写入项目data目录，临时路径测试暂不执行')
def test_backup_roundtrip_accepts_timestamp_revision(client, tmp_path):
    from test_reliability import backup_args
    from scripts import manage
    seed(client)
    args = backup_args(client, tmp_path)
    with client.service.db.engine.begin() as db:
        db.exec_driver_sql("UPDATE alembic_version SET version_num='0002'")
    manage.backup(args)
    assert manage.restore_check(args)['schema'] == '0002'
    manage.restore(args)

