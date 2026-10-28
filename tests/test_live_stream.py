"""fMP4渐进播放、完整动作收尾及句间超时回归；不使用真实模型。"""
import io
import copy
import struct
import threading
import time
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import av
import pytest
from PIL import Image

from backend.generation import PerformanceRequest
from backend.choreography import plan
from backend.runtime_media import prepare_speech, stream_performance, stable_lip_source
from test_core import client, edge, eventually, send
from test_streaming import setup_real, pending_stream, offered, consume, video, wav


@pytest.mark.parametrize('fail_at', [None, 2, 'wait', 'close'])
def test_multi_asset_speech_splits_pcm_and_reuses_original_sources(client, tmp_path, fail_at):
    from array import array
    from backend.runtime_media import cached_lip_parts
    path = tmp_path / 'five-seconds.mp4'
    video(path, 125)
    with path.open('rb') as handle:
        obj = client.service.store.put(handle, 1024**2)
    assets = [edge('a', 'A', 'B', object=obj, duration=5, frame_count=125),
              edge('b', 'B', 'A', object=obj, duration=5, frame_count=125)]
    pcm = array('h', (i % 30000 for i in range(13 * 48000))).tobytes()
    raw = io.BytesIO()
    with wave.open(raw, 'wb') as output:
        output.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
        output.writeframes(pcm)
    audio = client.service.store.put(io.BytesIO(raw.getvalue()), 2 * 1024**2)
    calls, cancelled, waited = [], [], []
    class Lips:
        def start_stream(self, source, audio, cancel, report, speed):
            if fail_at == len(calls) + 1:
                raise ValueError('submission failed')
            with wave.open(str(audio), 'rb') as reader:
                piece = reader.readframes(reader.getnframes())
            calls.append((source, audio, speed, piece))
            return 'job-' + str(len(calls))
        def wait_stream(self, job, *args):
            assert all(c[1].exists() for c in calls)
            waited.append(job)
            if fail_at == 'wait' and len(waited) == 2:
                raise ValueError('render failed')
        def cancel_stream(self, job): cancelled.append(job)
    request = PerformanceRequest('test', 1, 'voice', [
        {'id': 1, 'text': '完整台词', 'emotion': '平静', 'action': {'category': '普通说话'}}],
        'A', 'A', 5)
    stream = stream_performance(request, {}, assets, {'speaking': ['a', 'b']}, object(), Lips(),
                                client.service.store, tmp_path / 'cache', prepared_audio=[(audio, 624000)])
    if fail_at == 2:
        with pytest.raises(ValueError, match='submission failed'):
            list(stream)
        assert cancelled == ['job-1']
        assert not calls[0][1].exists()
        return
    chunk = next(stream)
    if fail_at == 'close':
        stream.close()
        assert cancelled == ['job-' + str(i + 1) for i in range(len(calls))]
        assert all(not c[1].exists() for c in calls)
        return
    if fail_at == 'wait':
        with pytest.raises(ValueError, match='render failed'):
            list(stream)
        assert cancelled == ['job-' + str(i + 1) for i in range(1, len(calls))]
        assert all(not c[1].exists() for c in calls)
        return
    parts = chunk['lip_parts']
    assert len(parts) >= 3
    assert all(source == client.service.store.path(obj['key']) for source, *_ in calls)
    joined = b''.join(c[3] for c in calls)
    assert joined[:len(pcm)] == pcm
    assert set(joined[len(pcm):]) <= {0}
    assert len(joined) - len(pcm) < 1920 * 2
    assert not (tmp_path / 'cache' / 'lip-sources').exists()
    assert all(.9 <= c[2] <= 1.1 for c in calls)
    assert all(a['last_frame'] == b['first_frame'] for a, b in zip(parts, parts[1:]))
    assert chunk['segments'][0]['sample_count'] == 624000
    assert list(stream) == [{'kind': 'render_complete', 'index': 0}]
    assert len(waited) == len(calls) and not cancelled
    assert all(not c[1].exists() for c in calls)
    # 裁剪不是自然前缀，拒绝伪称可以复用原代理。
    assets[0]['trim_start'] = .4
    assert cached_lip_parts(chunk['plan'], assets, client.service.store,
                            (chunk['lip_first_frame'], chunk['lip_last_frame'])) == []


def test_player_decodes_each_lip_part_on_one_continuous_timeline(tmp_path, monkeypatch):
    import queue
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtGui import QGuiApplication
    from workbench.video import VideoFrames
    app = QGuiApplication.instance() or QGuiApplication([])
    base = tmp_path / 'base.mp4'
    video(base, 10)
    bodies = []
    for color in ('red', 'blue'):
        buffer = io.BytesIO()
        with av.open(buffer, 'w', format='mp4') as output:
            s = output.add_stream('libx264', rate=25)
            s.width, s.height, s.pix_fmt = 64, 48, 'yuv420p'
            for _ in range(5):
                for packet in s.encode(av.VideoFrame.from_image(Image.new('RGB', (64, 48), color))):
                    output.mux(packet)
            for packet in s.encode(None): output.mux(packet)
        bodies.append(buffer.getvalue())
    requested = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_GET(self):
            part = int(self.path.rsplit('&part=', 1)[1])
            requested.append(part)
            body = bodies[part]
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    frames, errors, decoded = VideoFrames(), [], []
    frames.failure.connect(lambda generation, reason: errors.append(reason))
    try:
        frames.open(base, duration=.4, stream_url=f'http://127.0.0.1:{server.server_port}/stream?epoch=x',
                    speech_frames=(0, 10), stream_parts=[{'first_frame': 0, 'last_frame': 5},
                                                       {'first_frame': 5, 'last_frame': 10}])
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            app.processEvents()
            try:
                item = frames.frames.get(timeout=.02)
            except queue.Empty:
                continue
            if item is None: break
            decoded.append(item)
        assert not errors
        assert requested == [0, 1]
        assert [pts for pts, image in decoded] == list(range(0, 19200, 1920))
        assert all(image.pixelColor(0, 0).red() > 200 for pts, image in decoded[:5])
        assert all(image.pixelColor(0, 0).blue() > 200 for pts, image in decoded[5:])
        assert frames.decoded_end and frames.available_until == 19200
    finally:
        frames.stop()
        server.shutdown()
        server.server_close()


def test_gfpgan_service_setting_persists_freezes_and_locks(client):
    from test_core import seed, send, ready_task
    seed(client)
    get_lip = lambda: next(s for s in client.get('/api/model-services').json() if s['id'] == 'lip_sync')
    assert get_lip()['gfpgan'] is False
    assert get_lip()['render_fps'] == 25
    values = {'provider': 'musetalk', 'endpoint': 'http://127.0.0.1:8770', 'gfpgan': True,
              'render_fps': 12}
    saved = client.put('/api/model-services/lip_sync', json=values).json()
    assert saved['gfpgan'] is True and saved['render_fps'] == 12
    values.pop('gfpgan')
    values.pop('render_fps')
    assert client.put('/api/model-services/lip_sync', json=values).json()['render_fps'] == 12
    client.service.initialize()
    assert get_lip()['gfpgan'] is True and get_lip()['render_fps'] == 12
    assert client.put('/api/model-services/lip_sync', json={**values, 'gfpgan': 'true'}).status_code == 422
    assert client.put('/api/model-services/lip_sync', json={**values, 'render_fps': 15}).status_code == 422
    assert client.put('/api/model-services/tts', json={'provider': 'mock', 'gfpgan': True}).status_code == 409
    assert client.put('/api/model-services/tts', json={'provider': 'mock', 'render_fps': 12}).status_code == 409
    assert client.post('/api/sessions/start', headers={'Idempotency-Key': 'enhance'}).status_code == 200
    send(client)
    task = ready_task(client)
    assert task['snapshot']['lip_sync_options'] == {'gfpgan': True, 'render_fps': 12}
    assert client.put('/api/model-services/lip_sync', json={**values, 'gfpgan': False}).status_code == 409


@pytest.mark.parametrize('enabled', [False, True])
def test_fmp4_submission_uses_selected_face_enhancement(monkeypatch, tmp_path, enabled):
    import json
    import httpx
    from backend.adapters import LocalLipSync
    original = httpx.Client
    payloads = []
    def handle(request):
        payloads.append(json.loads(request.content))
        return httpx.Response(202, json={'job_id': 'job1'})
    monkeypatch.setattr(httpx, 'Client', lambda *args, **kwargs: original(*args, transport=httpx.MockTransport(handle), **kwargs))
    lips = LocalLipSync('http://test')
    lips.gfpgan = enabled
    lips.render_fps = 12
    assert lips.start_stream(tmp_path / 'source.mp4', tmp_path / 'speech.wav', speed=.9) == 'job1'
    assert payloads[0]['options']['gfpgan'] is enabled
    assert payloads[0]['options']['stream'] is True
    assert payloads[0]['options']['render_fps'] == 12
    assert payloads[0]['options']['preset'] == 'veryfast'
    assert payloads[0]['options']['crf'] == 20
    assert payloads[0]['options']['speed'] == .9


def test_lip_source_cache_reuses_stable_file_for_non_natural_frames(client, tmp_path):
    path = tmp_path / 'base.mp4'
    video(path, 100)
    with path.open('rb') as handle:
        obj = client.service.store.put(handle, 1024**2)
    sources = []
    class TTS:
        def synthesize(self, *args, **kwargs): return wav(), {}
    class Lips:
        def start_stream(self, source, audio, *args):
            sources.append(source)
            return 'job' + str(len(sources))
        def wait_stream(self, *args): pass
        def cancel_stream(self, *args): pass
    request = PerformanceRequest('r', 1, 'test', [{'id': 1, 'text': '短句', 'emotion': '平静',
                                 'action': {'category': '普通说话'}}], 'A', 'A', 1)
    assets = [edge(object=obj, duration=4, frame_count=100, trim_start=.5)]
    for _ in range(2):
        iterator = stream_performance(request, {}, assets, {'speaking': ['a']}, TTS(), Lips(),
                                      client.service.store, tmp_path / 'cache')
        list(iterator)
    assert len(sources) == 2
    assert sources[0] == sources[1]
    assert 'lip-sources' in str(sources[0])
    assert sources[0].exists()


def test_stream_performance_reuses_proxy_as_base_for_natural_prefix(client, tmp_path):
    path = tmp_path / 'base.mp4'
    video(path, 100)
    with path.open('rb') as handle:
        obj = client.service.store.put(handle, 1024**2)
    sources = []
    class TTS:
        # 语音与4秒素材等长，保持速度1.0，专门验证自然前缀的代理复用。
        def synthesize(self, *args, **kwargs): return wav(192000), {}
    class Lips:
        def start_stream(self, source, audio, *args): sources.append(source); return 'job'
        def wait_stream(self, *args): pass
        def cancel_stream(self, *args): pass
    request = PerformanceRequest('r', 1, 'test', [{'id': 1, 'text': '短句', 'emotion': '平静',
                                 'action': {'category': '普通说话'}}], 'A', 'A', 1)
    assets = [edge(object=obj, duration=4, frame_count=100, trim_start=0)]
    chunk = next(stream_performance(request, {}, assets, {'speaking': ['a']}, TTS(), Lips(),
                                    client.service.store, tmp_path / 'cache'))
    assert chunk['video']['checksum'] == obj['checksum']
    assert sources and sources[0] == client.service.store.path(obj['key'])


def test_tail_acceleration_reuses_full_proxy_for_speech_prefix(client, tmp_path):
    path = tmp_path / 'base.mp4'
    video(path, 50)
    with path.open('rb') as handle:
        obj = client.service.store.put(handle, 1024**2)
    asset = edge(object=obj, duration=2, frame_count=50)
    plans = [plan([asset], {'speaking': ['a']}, 'A', 'A', duration, 5, minimize_tail=True,
                  fit_speed_max=1.3) for duration in (.4, .8)]
    sources = []
    for p in plans:
        assert p['segments'][0]['speed'] == 1.0
        assert p['segments'][0]['tail_speed'] == 1.3
        assert p['end_pts'] > p['speech_end']
        first, last = p['speech_start'] // 1920, (p['speech_end'] + 1919) // 1920
        source, speed = stable_lip_source(p, [asset], client.service.store, tmp_path / 'cache', (first, last))
        assert speed == 1.0
        sources.append(source)
    # 尾段加速只改底片帧，不参与口型源文件；不同句长复用同一个完整素材代理，
    # MuseTalk只渲染语音范围内的帧，语音结束后的两秒由平台本地加速接上。
    assert sources[0] == sources[1] == client.service.store.path(obj['key'])
    with av.open(str(sources[0])) as reader:
        assert sum(1 for _ in reader.decode(video=0)) == 50


def test_stable_lip_source_bakes_speed_for_legacy_24fps(client, tmp_path):
    path = tmp_path / 'a24.mp4'
    with av.open(str(path), 'w') as output:
        stream = output.add_stream('libx264', rate=24)
        stream.width, stream.height, stream.pix_fmt = 64, 48, 'yuv420p'
        for n in range(48):
            for packet in stream.encode(av.VideoFrame.from_image(
                    Image.new('RGB', (64, 48), (n * 3 % 255, 40, 90)))):
                output.mux(packet)
        for packet in stream.encode(None):
            output.mux(packet)
    with path.open('rb') as handle:
        obj = client.service.store.put(handle, 1024**2)
    asset = edge(object=obj, duration=2, frame_count=48, fps=24, trim_start=0)

    def timeline(frames):
        ticks = frames * 1920
        indices = [min(47, int(n * .9 * 24 / 25 + 1e-9)) for n in range(frames)]
        return {'segments': [{'asset_id': 'a', 'asset_version': 1, 'pts': 0,
                              'duration_ticks': ticks, 'start': 'A', 'end': 'A', 'speed': .9,
                              'source_indices': indices, 'mode': 'lip'}],
                'end_pts': ticks, 'speech_start': 0, 'speech_end': ticks}

    first, speed = stable_lip_source(timeline(25), [asset], client.service.store, tmp_path / 'cache', (0, 25))
    again, again_speed = stable_lip_source(timeline(25), [asset], client.service.store, tmp_path / 'cache', (0, 25))
    assert speed == again_speed == 1.0
    assert first == again and 'lip-sources' in str(first) and first.exists()
    assert first != client.service.store.path(obj['key'])


def test_stable_lip_source_passes_speed_for_25fps_proxy(client, tmp_path):
    original, proxy_file = tmp_path / 'original.mp4', tmp_path / 'proxy.mp4'
    def make(path, color):
        with av.open(str(path), 'w') as output:
            stream = output.add_stream('libx264', rate=25)
            stream.width, stream.height, stream.pix_fmt = 64, 48, 'yuv420p'
            for _ in range(50):
                for packet in stream.encode(av.VideoFrame.from_image(Image.new('RGB', (64, 48), color))):
                    output.mux(packet)
            for packet in stream.encode(None):
                output.mux(packet)
    make(original, (200, 40, 90))
    make(proxy_file, (20, 120, 90))
    with original.open('rb') as handle:
        original_object = client.service.store.put(handle, 1024**2)
    with proxy_file.open('rb') as handle:
        proxy_object = client.service.store.put(handle, 1024**2)
    asset = edge(object=original_object, proxy=proxy_object, duration=2, frame_count=50,
                 fps=25, trim_start=0)

    def timeline(frames, speed):
        ticks = frames * 1920
        indices = [min(49, int(n * speed + 1e-9)) for n in range(frames)]
        return {'segments': [{'asset_id': 'a', 'asset_version': 1, 'pts': 0,
                              'duration_ticks': ticks, 'start': 'A', 'end': 'A', 'speed': speed,
                              'source_indices': indices, 'mode': 'lip'}],
                'end_pts': ticks, 'speech_start': 0, 'speech_end': ticks}

    first, speed = stable_lip_source(timeline(40, .9), [asset], client.service.store, tmp_path / 'cache', (0, 40))
    again, again_speed = stable_lip_source(timeline(40, .9), [asset], client.service.store, tmp_path / 'cache', (0, 40))
    longer, longer_speed = stable_lip_source(timeline(50, .9), [asset], client.service.store, tmp_path / 'cache', (0, 50))
    normal, normal_speed = stable_lip_source(timeline(50, 1.0), [asset], client.service.store, tmp_path / 'cache', (0, 50))
    assert first == again == longer == normal == client.service.store.path(proxy_object['key'])
    assert (speed, again_speed, longer_speed, normal_speed) == (.9, .9, .9, 1.0)
    assert first != client.service.store.path(original_object['key'])


def test_speed_is_quantized_for_cache_reuse():
    asset = edge(duration=4.06, frame_count=101)
    result = plan([asset], {'speaking': ['a']}, 'A', 'A', 4.48, 5)
    lip = [s for s in result['segments'] if s['mode'] == 'lip']
    assert lip and lip[0]['speed'] == 0.9


def test_full_action_speed_preserves_audio_coverage_with_different_speed_limits():
    assets = [edge('a', 'A', 'B', allow_self_loop=False, speed_min=1.1, speed_max=1.1),
              edge('b', 'B', 'A', allow_self_loop=False, speed_min=.9, speed_max=1.1)]
    timeline = plan(assets, {'speaking': ['a', 'b']}, 'A', 'A', 3.99, 1, asset_id='a')
    assert timeline['end_pts'] >= timeline['speech_end']
    assert timeline['segments'][1]['speed'] < 1


def test_next_sentence_ready_does_not_shrink_wait_to_two_seconds(client, tmp_path, monkeypatch):
    gate = threading.Event()
    session, message, _ = setup_real(client, tmp_path, monkeypatch, block=gate)
    try:
        eventually(lambda: pending_stream(client, message))
        task = offered(client)
        consume(client, session, task, task['media_chunks'][0])
        # 精确复现用户日志：第一句已结束20秒，第二句刚刚变成最终就绪。
        client.service.heartbeat = time.monotonic() - 20
        gate.set()
        eventually(lambda: client.service.status()['current']['generation_complete'])
        client.service.tick()
        assert client.service.status()['session']['status'] == 'running'
        task = client.service.status()['current']
        assert consume(client, session, task, task['media_chunks'][1]).status_code == 200
        assert client.service.status()['current'] is None
    finally:
        gate.set()


def test_next_sentence_first_zero_pts_ack_starts_bounded_phase_without_faking_progress(client, tmp_path, monkeypatch):
    from backend.database import Entity
    gate = threading.Event()
    session, message, _ = setup_real(client, tmp_path, monkeypatch, block=gate)
    try:
        eventually(lambda: pending_stream(client, message))
        task = offered(client)
        assert consume(client, session, task, task['media_chunks'][0]).status_code == 200
        gate.set()
        eventually(lambda: client.service.status()['current']['generation_complete'])
        task = client.service.status()['current']
        offset = task['media_chunks'][1]['offset']
        client.service.heartbeat = time.monotonic() - 26.9
        old_heartbeat = client.service.heartbeat
        ack = {'epoch': session['epoch'], 'task_id': task['id'], 'played_pts': offset,
               'chunk_index': 1, 'clock_quality': 'estimated'}
        assert client.post('/api/playback/ack', json=ack).status_code == 200
        assert client.service.heartbeat == old_heartbeat
        phase = client.service.status()['current']['playback_phase_started']
        client.service.tick()
        assert client.service.status()['session']['status'] == 'running'
        assert client.post('/api/playback/ack', json=ack).status_code == 200
        stale = client.post('/api/playback/ack', json={**ack, 'chunk_index': 0}).json()
        assert stale['stale'] is True
        assert client.service.status()['current']['playback_phase_started'] == phase
        with client.service.db.transaction() as db:
            row = db.get(Entity, task['id'])
            client.service.db.change(row, {**row.data, 'playback_phase_started': time.monotonic() - 3})
        client.service.tick()
        assert client.service.status()['session']['status'] == 'faulted'
    finally:
        gate.set()


def test_live_generator_hands_off_before_render_completes_and_keeps_full_tail(client, tmp_path):
    path = tmp_path / 'base.mp4'
    video(path, 100)
    with path.open('rb') as handle:
        obj = client.service.store.put(handle, 1024**2)
    calls = []
    class TTS:
        # 与4秒素材等长，验证速度1.0下保留完整安全收尾和原代理复用。
        def synthesize(self, *args, **kwargs): return wav(192000), {}
    class Lips:
        def start_stream(self, source, audio, *args):
            calls.append('submitted')
            # 25fps、单发声段、从素材第0帧开始时直接复用原文件，命中MuseTalk内容缓存。
            assert source == client.service.store.path(obj['key'])
            with av.open(str(source)) as reader:
                assert sum(1 for _ in reader.decode(video=0)) == 100
            return 'job1'
        def wait_stream(self, *args): calls.append('completed')
        def cancel_stream(self, *args): calls.append('cancelled')
    request = PerformanceRequest('r', 1, 'test', [{'id': 1, 'text': '短句', 'emotion': '平静',
                                 'action': {'category': '普通说话'}}], 'A', 'A', 1)
    iterator = stream_performance(request, {}, [edge(object=obj, duration=4, frame_count=100)],
                                  {'speaking': ['a']}, TTS(), Lips(), client.service.store, tmp_path / 'cache')
    chunk = next(iterator)
    assert calls == ['submitted']
    assert chunk['plan']['end_pts'] == 4 * 48000
    assert chunk['plan']['segments'][0]['speed'] == 1
    assert chunk['plan']['segments'][0]['source_indices'][-1] == 99
    assert not chunk['render_complete'] and chunk['final']
    with av.open(str(client.service.store.path(chunk['video']['key']))) as reader:
        assert sum(1 for _ in reader.decode(video=0)) == 100
    assert next(iterator) == {'kind': 'render_complete', 'index': 0}
    assert calls == ['submitted', 'completed']
    with pytest.raises(StopIteration): next(iterator)
    iterator = stream_performance(request, {}, [edge(object=obj, duration=4, frame_count=100)],
                                  {'speaking': ['a']}, TTS(), Lips(), client.service.store, tmp_path / 'cache')
    next(iterator)
    iterator.close()
    assert calls[-1] == 'cancelled'


def test_cloud_tts_prepares_next_sentence_while_previous_render_runs(client, tmp_path):
    path = tmp_path / 'base.mp4'
    video(path, 200)
    with path.open('rb') as handle:
        obj = client.service.store.put(handle, 1024**2)
    events = []
    class TTS:
        def synthesize(self, text, **kwargs):
            events.append(('tts', text))
            return wav(), {}
    class Lips:
        def start_stream(self, source, audio, *args):
            events.append(('submit', sum(1 for e in events if e[0] == 'submit')))
            return 'job' + str(sum(1 for e in events if e[0] == 'submit') - 1)
        def wait_stream(self, job, *args): events.append(('wait', job))
        def cancel_stream(self, job): events.append(('cancel', job))
    segments = [{'id': n + 1, 'text': text, 'emotion': '平静', 'action': {'category': '普通说话'}}
                for n, text in enumerate(('第一句', '第二句'))]
    request = PerformanceRequest('r', 1, 'test', segments, 'A', 'A', 1)
    iterator = stream_performance(request, {}, [edge(object=obj, duration=8, frame_count=200)],
                                  {'speaking': ['a']}, TTS(), Lips(), client.service.store, tmp_path / 'cache')
    assert next(iterator)['index'] == 0
    assert next(iterator)['index'] == 1
    # 第二句在第一次wait之前已提交：云端TTS与上一句MuseTalk渲染重叠。
    assert events == [('tts', '第一句'), ('submit', 0), ('tts', '第二句'), ('submit', 1)]
    assert next(iterator) == {'kind': 'render_complete', 'index': 0}
    assert next(iterator) == {'kind': 'render_complete', 'index': 1}
    with pytest.raises(StopIteration): next(iterator)
    assert [e for e in events if e[0] == 'wait'] == [('wait', 'job0'), ('wait', 'job1')]


def test_prepare_speech_synthesizes_all_segments_concurrently(client):
    barrier = threading.Barrier(2, timeout=5)
    events = []
    class TTS:
        parallel = True
        def synthesize(self, text, **kwargs):
            events.append(('start', text))
            barrier.wait()
            events.append(('end', text))
            return wav(), {}
    segments = [{'id': n + 1, 'text': text, 'emotion': '平静', 'action': {'category': '普通说话'}}
                for n, text in enumerate(('第一句', '第二句'))]
    request = PerformanceRequest('r', 1, 'test', segments, 'A', 'A', 1)
    result = prepare_speech(request, {}, TTS(), client.service.store)
    assert len(result) == 2 and all(samples == 19200 for _, samples in result)
    assert [event[0] for event in events] == ['start', 'start', 'end', 'end']
    assert {event[1] for event in events if event[0] == 'start'} == {'第一句', '第二句'}


def test_stream_performance_uses_prepared_audio_without_calling_tts(client, tmp_path):
    path = tmp_path / 'base.mp4'
    video(path, 200)
    with path.open('rb') as handle:
        obj = client.service.store.put(handle, 1024**2)
    class TTS:
        parallel = True
        def synthesize(self, *args, **kwargs):
            raise AssertionError('预合成语音后不应再次调用TTS')
    class Lips:
        def start_stream(self, source, audio, *args): return 'job'
        def wait_stream(self, job, *args): pass
        def cancel_stream(self, job): pass
    segments = [{'id': n + 1, 'text': text, 'emotion': '平静', 'action': {'category': '普通说话'}}
                for n, text in enumerate(('第一句', '第二句'))]
    request = PerformanceRequest('r', 1, 'test', segments, 'A', 'A', 1)
    audio = client.service.store.put(io.BytesIO(wav()), 1024**2)
    iterator = stream_performance(request, {}, [edge(object=obj, duration=8, frame_count=200)],
                                  {'speaking': ['a']}, TTS(), Lips(), client.service.store,
                                  tmp_path / 'cache', prepared_audio=[(audio, 19200), (audio, 19200)])
    assert [next(iterator)['index'], next(iterator)['index']] == [0, 1]
    assert next(iterator) == {'kind': 'render_complete', 'index': 0}
    assert next(iterator) == {'kind': 'render_complete', 'index': 1}
    with pytest.raises(StopIteration): next(iterator)


def test_service_prepares_second_reply_speech_without_type_error(client, tmp_path, monkeypatch):
    class Lips:
        def __init__(self, *args): pass
        def start_stream(self, source, audio, *args): return 'job'
        def wait_stream(self, job, cancelled, report): pass
        def cancel_stream(self, job): pass
    session, message, calls = setup_real(client, tmp_path, monkeypatch, count=1,
                                         stream_lips=Lips, parallel=True)
    eventually(lambda: pending_stream(client, message))
    offered(client)
    second = send(client, '第二条', 'second-reply').json()
    client.service.tick()

    def ready():
        state = client.service.status()
        task = state.get('next') or {}
        return task.get('message_id') == second['id'] and task.get('status') == 'ready'

    eventually(ready)
    task = client.service.status()['next']
    # prepare_speech 返回 (音频对象, 样本数) 元组；服务层不得再按字典索引它。
    assert len(task['prepared_audio']) == len(task['segments']) == 1
    assert task['prepared_audio'][0]['sample_count'] > 0


def test_parallel_tts_synthesizes_sentences_together_but_submits_in_order(client, tmp_path):
    path = tmp_path / 'base.mp4'
    video(path, 200)
    with path.open('rb') as handle:
        obj = client.service.store.put(handle, 1024**2)
    barrier = threading.Barrier(2, timeout=5)
    tts_events, lip_events = [], []
    class TTS:
        parallel = True
        def synthesize(self, text, **kwargs):
            tts_events.append(('start', text))
            barrier.wait()
            tts_events.append(('end', text))
            return wav(), {}
    class Lips:
        def start_stream(self, source, audio, *args):
            lip_events.append(('submit', sum(1 for e in lip_events if e[0] == 'submit')))
            return 'job' + str(sum(1 for e in lip_events if e[0] == 'submit') - 1)
        def wait_stream(self, job, *args): lip_events.append(('wait', job))
        def cancel_stream(self, job): lip_events.append(('cancel', job))
    segments = [{'id': n + 1, 'text': text, 'emotion': '平静', 'action': {'category': '普通说话'}}
                for n, text in enumerate(('第一句', '第二句'))]
    request = PerformanceRequest('r', 1, 'test', segments, 'A', 'A', 1)
    iterator = stream_performance(request, {}, [edge(object=obj, duration=8, frame_count=200)],
                                  {'speaking': ['a']}, TTS(), Lips(), client.service.store, tmp_path / 'cache')
    assert next(iterator)['index'] == 0
    assert next(iterator)['index'] == 1
    # 两句TTS在任一结束前都已开始；渲染提交仍按第一句、第二句顺序。
    assert [event[0] for event in tts_events] == ['start', 'start', 'end', 'end']
    assert {event[1] for event in tts_events if event[0] == 'start'} == {'第一句', '第二句'}
    assert [event for event in lip_events if event[0] == 'submit'] == [('submit', 0), ('submit', 1)]
    assert next(iterator) == {'kind': 'render_complete', 'index': 0}
    assert next(iterator) == {'kind': 'render_complete', 'index': 1}
    with pytest.raises(StopIteration): next(iterator)
    assert [event[0] for event in lip_events[:2]] == ['submit', 'submit']


def test_service_publishes_two_sentences_before_waiting_for_first_render(client, tmp_path, monkeypatch):
    release = threading.Event()
    events = []
    class Lips:
        def __init__(self, *args): pass
        def start_stream(self, source, audio, *args):
            events.append('submit')
            return 'job' + str(len([e for e in events if e == 'submit']) - 1)
        def wait_stream(self, job, cancelled, report):
            events.append('wait')
            assert release.wait(5)
        def cancel_stream(self, job): events.append('cancel')
    session, message, calls = setup_real(client, tmp_path, monkeypatch, count=2, stream_lips=Lips)
    try:
        eventually(lambda: pending_stream(client, message, 2))
        task = client.service.status()['next']
        assert calls == ['0', '1']
        assert events[:2] == ['submit', 'submit']
        assert not task['generation_complete']
        task = offered(client)
        assert consume(client, session, task, task['media_chunks'][0]).status_code == 200
        release.set()
        eventually(lambda: client.service.status()['current']['generation_complete'])
        task = client.service.status()['current']
        assert consume(client, session, task, task['media_chunks'][1]).status_code == 200
        detail = client.get('/api/messages/' + message['id']).json()
        assert detail['task']['status'] == 'completed'
    finally:
        release.set()


def test_service_parallel_tts_prefetch_keeps_publication_order(client, tmp_path, monkeypatch):
    barrier = threading.Barrier(2, timeout=5)
    class Lips:
        def __init__(self, *args): pass
        def start_stream(self, source, audio, *args): return 'job'
        def wait_stream(self, job, cancelled, report): pass
        def cancel_stream(self, job): pass
    session, message, calls = setup_real(client, tmp_path, monkeypatch, count=2, stream_lips=Lips,
                                         parallel=True, barrier=barrier)
    eventually(lambda: pending_stream(client, message, 2))
    assert set(calls) == {'0', '1'}
    task = offered(client)
    eventually(lambda: task['id'] == client.service.status()['current']['id'] and
               client.service.status()['current']['generation_complete'])
    task = client.service.status()['current']
    assert [chunk['index'] for chunk in task['media_chunks']] == [0, 1]
    for chunk in task['media_chunks']:
        assert consume(client, session, task, chunk).status_code == 200
    detail = client.get('/api/messages/' + message['id']).json()
    assert detail['task']['status'] == 'completed'


def test_stream_pipeline_keeps_configured_unconsumed_limit_for_long_reply(client, tmp_path, monkeypatch):
    class Lips:
        def __init__(self, *args): pass
        def start_stream(self, source, audio, *args): return 'job'
        def wait_stream(self, job, cancelled, report): pass
        def cancel_stream(self, job): pass
    session, message, calls = setup_real(client, tmp_path, monkeypatch, count=4, stream_lips=Lips)
    ahead = client.service.config['scheduler']['render_ahead']
    eventually(lambda: pending_stream(client, message, min(ahead, 2)))
    eventually(lambda: len(calls) == ahead)
    assert calls == [str(index) for index in range(ahead)]
    task = offered(client)
    assert consume(client, session, task, task['media_chunks'][0]).status_code == 200
    eventually(lambda: len(client.service.status()['current']['media_chunks']) == 4)
    eventually(lambda: len(calls) == 4)
    assert calls == [str(index) for index in range(4)]
    task = client.service.status()['current']
    for chunk in task['media_chunks'][1:]:
        assert consume(client, session, task, chunk).status_code == 200
    detail = client.get('/api/messages/' + message['id']).json()
    assert detail['task']['status'] == 'completed'


def test_cold_start_grace_applies_before_first_lip_chunk(client, tmp_path, monkeypatch):
    class Lips:
        def __init__(self, *args): pass
        def start_stream(self, source, audio, *args): return 'job'
        def wait_stream(self, job, cancelled, report): time.sleep(.2)
        def cancel_stream(self, job): pass
    session, message, _ = setup_real(client, tmp_path, monkeypatch, count=1, stream_lips=Lips)
    eventually(lambda: pending_stream(client, message))
    task = offered(client)
    assert task and not task.get('started_at')
    client.service.config['timeouts']['model_first_chunk_seconds'] = 5
    client.service.config['timeouts']['model_cold_start_seconds'] = 20
    client.service.heartbeat = time.monotonic() - 15
    client.service.tick()
    assert client.service.status()['session']['status'] == 'running'
    client.service.heartbeat = time.monotonic() - 25
    client.service.tick()
    assert client.service.status()['session']['status'] == 'faulted'
    assert client.service.status()['stream_settings']['cold_start_seconds'] == 20


def test_stream_wait_reports_server_stage_metrics(monkeypatch):
    import httpx
    from backend.adapters import LocalLipSync
    original = httpx.Client
    def handle(request):
        return httpx.Response(200, json={'status': 'succeeded', 'metrics': {
            'queue_wait_s': 1.5, 'elapsed': 5.0, 'unet_s': 2.0, 'post_s': 3.0}})
    monkeypatch.setattr(httpx, 'Client',
                        lambda *a, **k: original(*a, transport=httpx.MockTransport(handle), **k))
    stages = []
    LocalLipSync('http://test').wait_stream('job1', report=lambda name, values: stages.append((name, values)))
    assert ('lipsync.server_queue', {'duration_ms': 1500.0}) in stages
    assert ('lipsync.server_render', {'duration_ms': 5000.0}) in stages
    assert ('lipsync.server_unet', {'duration_ms': 2000.0}) in stages
    assert ('lipsync.server_post', {'duration_ms': 3000.0}) in stages


def test_stream_wait_surfaces_lipsync_service_error(monkeypatch):
    import httpx
    from backend.adapters import LocalLipSync
    original = httpx.Client
    def handle(request):
        return httpx.Response(200, json={'status': 'failed', 'error': 'GpuBusy: manager down'})
    monkeypatch.setattr(httpx, 'Client',
                        lambda *a, **k: original(*a, transport=httpx.MockTransport(handle), **k))
    with pytest.raises(ValueError, match='GpuBusy'):
        LocalLipSync('http://test').wait_stream('job1')


def test_controlled_stream_rejects_old_epoch_and_unreferenced_job(client, tmp_path, monkeypatch):
    from backend.database import Entity
    session, message, _ = setup_real(client, tmp_path, monkeypatch, count=1)
    eventually(lambda: pending_stream(client, message))
    task = offered(client)
    with client.service.db.transaction() as db:
        row = db.get(Entity, task['id'])
        data = copy.deepcopy(row.data)
        data['media_chunks'][0]['lip_job'] = 'job1'
        data['media_chunks'][0]['lip_parts'] = [
            {'job': 'job1', 'first_frame': 0, 'last_frame': 5},
            {'job': 'job2', 'first_frame': 5, 'last_frame': 10}]
        client.service.db.change(row, data)
    observed_timeouts, observed_jobs = [], []
    def stream_bytes(self, job, timeout=30):
        observed_timeouts.append(timeout)
        observed_jobs.append(job)
        return iter([b'fragment1', b'fragment2'])
    client.service.config['timeouts']['model_cold_start_seconds'] = 47
    monkeypatch.setattr('backend.adapters.LocalLipSync.stream_bytes', stream_bytes)
    url = '/api/live-media/' + task['id'] + '/0?epoch='
    assert client.get(url + 'old').status_code == 409
    assert client.get(url + session['epoch'], headers={'x-control-token': ''}).status_code == 403
    assert client.get(url + session['epoch']).content == b'fragment1fragment2'
    assert observed_timeouts == [47]
    assert client.get(url + session['epoch'] + '&part=1').content == b'fragment1fragment2'
    assert observed_jobs == ['job1', 'job2']
    assert client.get(url + session['epoch'] + '&part=-1').status_code == 409
    assert client.get(url + session['epoch'] + '&part=2').status_code == 409
    assert client.get('/api/live-media/' + task['id'] + '/9?epoch=' + session['epoch']).status_code == 409


def test_live_task_needs_both_consumed_tail_and_successful_renderer(client, tmp_path, monkeypatch):
    gate = threading.Event()
    class Lips:
        def __init__(self, *args): pass
        def start_stream(self, source, audio, *args):
            self.source = source
            return 'live-job'
        def wait_stream(self, job, cancelled, report):
            assert self.source.exists()
            assert gate.wait(5)
        def cancel_stream(self, job): pass
    session, message, _ = setup_real(client, tmp_path, monkeypatch, count=1, stream_lips=Lips)
    try:
        eventually(lambda: pending_stream(client, message))
        task = offered(client)
        assert task['media_chunks'][0]['lip_job'] == 'live-job'
        assert not task['generation_complete']
        assert consume(client, session, task, task['media_chunks'][0]).status_code == 200
        assert client.service.status()['current']['status'] == 'playing'
        gate.set()
        eventually(lambda: client.service.status()['current'] is None)
        detail = client.get('/api/messages/' + message['id']).json()['task']
        assert detail['status'] == 'completed' and detail['generation_complete']
        assert detail['played_pts'] == detail['plan']['end_pts']
    finally:
        gate.set()


def fragmented_video():
    data = io.BytesIO()
    with av.open(data, 'w', format='mp4', options={'movflags': 'frag_keyframe+empty_moov+default_base_moof'}) as output:
        stream = output.add_stream('libx264', rate=25)
        stream.width, stream.height, stream.pix_fmt = 128, 96, 'yuv420p'
        stream.options = {'g': '5', 'bf': '0', 'tune': 'zerolatency', 'preset': 'ultrafast'}
        for n in range(75):
            frame = av.VideoFrame.from_image(Image.effect_noise((128, 96), 100).convert('RGB'))
            frame.pts = n
            for packet in stream.encode(frame): output.mux(packet)
        for packet in stream.encode(None): output.mux(packet)
    raw, pos, fragments = data.getvalue(), 0, 0
    while pos < len(raw):
        size, kind = struct.unpack('>I4s', raw[pos:pos+8])
        assert size >= 8
        pos += size
        if kind == b'mdat':
            fragments += 1
        if fragments == 7:
            return raw[:pos], raw[pos:]
    raise AssertionError('缺少渐进分片')


@pytest.mark.parametrize('delay,limit,expect_failure', [(6, 10, False), (1.5, .5, True)])
def test_first_fragment_wait_uses_stream_timeout(tmp_path, monkeypatch, delay, limit, expect_failure):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtGui import QGuiApplication
    from workbench.video import VideoFrames
    app = QGuiApplication.instance() or QGuiApplication([])
    head, tail = fragmented_video()
    raw = head + tail
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        def log_message(self, *args): pass
        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Type', 'video/mp4')
            self.send_header('Transfer-Encoding', 'chunked')
            self.end_headers()
            self.wfile.flush()
            time.sleep(delay)
            try:
                for offset in range(0, len(raw), 4096):
                    block = raw[offset:offset+4096]
                    self.wfile.write(('%x\r\n' % len(block)).encode() + block + b'\r\n')
                    self.wfile.flush()
                self.wfile.write(b'0\r\n\r\n')
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    path = tmp_path / 'base.mp4'
    video(path, 100)
    frames, errors, ready = VideoFrames(), [], []
    frames.failure.connect(lambda generation, reason: errors.append(reason))
    frames.ready.connect(lambda generation: ready.append(generation))
    try:
        begin = time.monotonic()
        frames.open(path, stream_url=f'http://127.0.0.1:{server.server_port}/video',
                    speech_frames=(0, 75), stream_timeout=limit)
        while time.monotonic() - begin < delay + 5:
            app.processEvents()
            if errors or ready:
                break
            time.sleep(.01)
        if expect_failure:
            assert errors and not ready
            assert time.monotonic() - begin < delay
        else:
            assert ready and not errors, errors
            assert time.monotonic() - begin >= 5
    finally:
        frames.stop()
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize('end_pts', [192000, 192080])
def test_fragmented_http_starts_early_rebuffers_and_finishes_original_action(tmp_path, monkeypatch, end_pts):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtGui import QGuiApplication
    from workbench.video import VideoFrames
    from workbench.player import Player
    app = QGuiApplication.instance() or QGuiApplication([])
    head, tail = fragmented_video()
    release, requested = threading.Event(), threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Type', 'video/mp4')
            self.end_headers()
            requested.set()
            self.wfile.write(head)
            self.wfile.flush()
            if release.wait(15):
                self.wfile.write(tail)
                self.wfile.flush()
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    path = tmp_path / 'base.mp4'
    video(path, 100)
    frames, player = VideoFrames(), Player(software_clock=True)
    errors, ready, points = [], [], []
    frames.failure.connect(lambda generation, reason: errors.append(reason))
    frames.ready.connect(lambda generation: ready.append(generation))
    player.failure.connect(errors.append)
    def progress(pts, quality):
        points.append(pts)
        frames.present(pts)
    player.progress.connect(progress)
    def spin(check, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if errors or check(): return
            time.sleep(.01)
        raise AssertionError('渐进读取或播放未在期限内推进')
    try:
        frames.open(path, stream_url=f'http://127.0.0.1:{server.server_port}/video', speech_frames=(0, 75),
                    duration=end_pts / 48000)
        spin(lambda: bool(ready))
        assert requested.is_set() and ready and not release.is_set(), errors
        assert not frames.decoded_end
        assert frames.frames.maxsize == 50
        player.start_session()
        player.offer({'plan': {'speech_start': 0, 'end_pts': end_pts}}, b'\0' * (144000 * 2))
        player.availability = lambda: frames.available_until
        spin(lambda: player.buffering)
        paused = player.played
        until = time.monotonic() + .15
        while time.monotonic() < until:
            app.processEvents(); time.sleep(.01)
        assert player.played <= paused + 960
        release.set()
        spin(lambda: player.task is None)
        assert not errors, errors
        assert points[-1] == end_pts and points == sorted(points)
        assert frames.last.pixelColor(10, 10).red() < 65  # 尾帧来自原动作，而非冻结口型帧
    finally:
        release.set()
        player.stop()
        frames.stop()
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize('complete', [True, False])
@pytest.mark.parametrize('end_pts', [194000, 192000, 193999])
@pytest.mark.parametrize('base_samples', [0, 12345])
def test_device_clock_can_drain_complete_stream_without_crossing_unready_video(monkeypatch, complete, end_pts, base_samples):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtMultimedia import QtAudio, QAudioFormat
    from workbench.player import Player
    app = QGuiApplication.instance() or QGuiApplication([])
    player = Player()
    fmt = QAudioFormat()
    fmt.setSampleRate(48000)
    fmt.setChannelCount(1)
    fmt.setSampleFormat(QAudioFormat.Int16)
    blocks, points, errors = [], [], []
    class Sink:
        def error(self): return QtAudio.NoError
        def bytesFree(self): return 9600
        def processedUSecs(self): return fmt.durationForBytes(player.submitted * 2)
        def state(self): return QtAudio.ActiveState
        def suspend(self): pass
        def resume(self): pass
        def reset(self): pass
        def deleteLater(self): pass
    class Device:
        def write(self, block):
            blocks.append(block)
            return len(block)
    player.running, player.sink, player.device = True, Sink(), Device()
    player.submitted = base_samples
    player.progress.connect(lambda pts, quality: points.append(pts))
    player.failure.connect(errors.append)
    player.offer({'plan': {'speech_start': 0, 'end_pts': end_pts}}, b'\x01\x00' * 176640)
    player.availability = lambda: end_pts if complete else end_pts - 2000
    try:
        for _ in range(300):
            player.tick()
            if player.task is None: break
        assert not errors
        state = player.diagnostic_state()
        assert state['revision'] == 'stream-drain-2' and state['pid'] > 0
        assert state['submitted_samples'] == player.submitted
        assert state['processed_us'] >= 0
        if complete:
            assert player.task is None
            assert points[-1] == end_pts
            assert player.submitted == base_samples + end_pts + 2401
            assert b''.join(blocks)[176640 * 2:] == b'\0' * ((end_pts + 2401 - 176640) * 2)
        else:
            assert player.task is not None and player.buffering
            assert player.submitted <= base_samples + end_pts - 2000
            assert points[-1] < end_pts
    finally:
        player.stop()


@pytest.mark.parametrize('client', [True], indirect=True)
def test_device_diagnostics_survive_watchdog_and_export_without_resetting_progress(client, tmp_path, monkeypatch):
    import json
    session, message, _ = setup_real(client, tmp_path, monkeypatch, count=1)
    eventually(lambda: client.service.status()['current'] or pending_stream(client, message))
    task = offered(client)
    end = task['plan']['end_pts']
    state = {'revision': 'stream-drain-2', 'pid': 123, 'submitted_samples': end + 2400,
             'base_samples': 0, 'processed_us': (end + 2400) * 1_000_000 // 48000,
             'available_pts': end, 'local_pts': end - 1, 'buffering': False, 'stalled_ms': 1000,
             'sink_state': 2, 'sink_error': 0, 'decoded_end': True, 'queued_frames': 0}
    ack = {'epoch': session['epoch'], 'task_id': task['id'], 'played_pts': end - 1,
           'clock_quality': 'estimated', 'chunk_index': 0, 'player_state': state}
    assert client.post('/api/playback/ack', json={**ack, 'player_state': {**state, 'secret': 'forbidden'}}).status_code == 422
    assert client.post('/api/playback/ack', json=ack).status_code == 200
    first_heartbeat = client.service.heartbeat
    assert client.post('/api/playback/ack', json=ack).status_code == 200
    assert client.service.heartbeat == first_heartbeat  # 遥测不得冒充消费进展
    records = client.get('/api/events', params={'task_id': task['id'], 'kind': 'playback.device_state'}).json()
    assert len(records) == 1  # 1秒内多次ACK不生成逐帧日志
    assert records[0]['data']['player_state'] == state
    client.service.heartbeat = time.monotonic() - 5
    client.service.tick()
    detail = client.get('/api/messages/' + message['id']).json()['task']
    assert detail['status'] == 'failed' and detail['player_state'] == state
    export = client.get('/api/diagnostics', params={'task_id': task['id']}).json()
    watchdog = next(e for e in export['events'] if e['kind'] == 'playback.watchdog')['data']
    assert watchdog['played_pts'] == end - 1 and watchdog['end_pts'] == end
    assert watchdog['player_state'] == state and watchdog['ack_age_ms'] >= 0
    log = tmp_path / 'logs' / 'control.jsonl'
    def recorded():
        rows = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
        return next((r for r in rows if r['event_type'] == 'playback.watchdog' and r.get('task_id') == task['id']), None)
    row = eventually(recorded)
    assert row['player_state'] == state
    assert 'text' not in row and 'secret' not in json.dumps(export)


@pytest.mark.parametrize('finish', ['succeeded', 'cancel'])
def test_stream_wait_has_no_total_render_deadline(monkeypatch, finish):
    import httpx
    from backend.adapters import LocalLipSync
    original = httpx.Client
    clock = [0]
    polls, cancels = [], []
    def handle(request):
        if request.url.path.endswith('/cancel'):
            cancels.append(True)
            return httpx.Response(200, json={})
        polls.append(True)
        clock[0] += 400
        return httpx.Response(200, json={'status': 'succeeded' if len(polls) == 3 else 'running'})
    monkeypatch.setattr(httpx, 'Client',
                        lambda *a, **k: original(*a, transport=httpx.MockTransport(handle), **k))
    monkeypatch.setattr('backend.adapters.time.monotonic', lambda: clock[0])
    monkeypatch.setattr('backend.adapters.time.sleep', lambda _: None)
    lips = LocalLipSync('http://test')
    if finish == 'cancel':
        with pytest.raises(InterruptedError, match='已取消'):
            lips.wait_stream('job1', cancelled=lambda: len(polls) >= 2)
        assert cancels == [True]
    else:
        lips.wait_stream('job1')
        assert len(polls) == 3
        assert not cancels
