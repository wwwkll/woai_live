"""真实FFmpeg本地RTMP接收、音视频编码及推流故障隔离。"""
import socket
import math
import subprocess
import struct
import threading
import time

import av
import pytest
from PySide6.QtGui import QColor, QImage
from backend.media import ffmpeg
from workbench.streaming import StreamOutput


@pytest.mark.parametrize('platform', ['bilibili', 'douyin'])
def test_final_canvas_and_pcm_reach_local_rtmp_receiver(tmp_path, platform):
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
    target = f'rtmp://127.0.0.1:{port}/live/test'
    output = tmp_path / (platform + '.flv')
    errors = tmp_path / 'receiver.log'
    with errors.open('wb') as log:
        receiver = subprocess.Popen([ffmpeg(), '-hide_banner', '-loglevel', 'error', '-listen', '1',
            '-i', target, '-c', 'copy', '-f', 'flv', str(output)], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=log, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        stream = StreamOutput()
        try:
            time.sleep(.3)
            stream.start({'target': target, 'platform': platform, 'width': 160, 'height': 128, 'bitrate_kbps': 300})
            image = QImage(160, 128, QImage.Format_ARGB32)
            image.fill(QColor('red'))
            pcm = b''.join(struct.pack('<h', round(8000 * math.sin(2 * math.pi * 1000 * n / 48000)))
                           for n in range(1920))
            for i in range(100):
                stream.offer(image, pcm)
                time.sleep(.04)
                if stream.status()['status'] == 'failed':
                    break
            assert stream.status()['status'] == 'pushing', stream.status()
        finally:
            stream.stop()
            try:
                receiver.wait(timeout=4)
            except subprocess.TimeoutExpired:
                receiver.kill()
                receiver.wait(timeout=2)
        assert not stream.thread.is_alive()
    assert output.exists(), errors.read_text(errors='replace')
    with av.open(str(output)) as media:
        assert media.streams.video[0].codec_context.name == 'h264'
        assert media.streams.audio[0].codec_context.name == 'aac'
        frame = next(media.decode(video=0))
        assert (frame.width, frame.height) == (160, 128)
        pixel = frame.to_image().getpixel((60, 60))
        assert pixel[0] > 200 and pixel[1] < 40
    with av.open(str(output)) as media:
        frames = []
        for audio in media.decode(audio=0):
            assert audio.sample_rate == 48000
            frames.append(audio)
            if len(frames) == 5: break
        assert max(abs(x[0]) for frame in frames for x in struct.iter_unpack('<f', bytes(frame.planes[0]))) > .1


def test_slow_network_queue_fails_without_blocking_offer():
    stream = StreamOutput()
    # 替身工作线程不消费，验证GUI投递不会等待网络。
    release = threading.Event()
    stream.thread = threading.Thread(target=lambda: release.wait(2), daemon=True)
    stream.thread.start()
    image = QImage(160, 128, QImage.Format_ARGB32)
    start = time.monotonic()
    for i in range(10):
        stream.offer(image, bytes(3840))
    assert time.monotonic() - start < .2
    assert stream.status()['status'] == 'failed'
    assert stream.queue.qsize() == 8
    release.set()
    stream.stop()


def test_process_failure_status_never_includes_target_or_secret():
    def broken(*args, **kwargs):
        raise OSError('rtmp://secret-host/secret-key')
    stream = StreamOutput(broken)
    stream.start({'target':'rtmp://secret-host/secret-key', 'platform':'douyin',
                  'width':160, 'height':128, 'bitrate_kbps':300})
    stream.thread.join(timeout=2)
    assert stream.status()['status'] == 'failed'
    assert 'secret' not in str(stream.status())


def test_player_pcm_copy_uses_consumed_interval_and_clock_never_reverses(monkeypatch):
    from PySide6.QtGui import QGuiApplication
    import workbench.player as module
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    app = QGuiApplication.instance() or QGuiApplication([])
    player = module.Player(software_clock=True)
    player.running, player.started = True, 0
    player.task = {'plan': {'end_pts': 10000}}
    player.base, player.audio_start = 0, 0
    player.audio = b'\x00\x10' * 10000
    player.played = player.output_consumed = 1500
    player.last_advance = 0
    copied, positions = [], []
    player.pcmPresented.connect(copied.append)
    player.progress.connect(lambda pts, _: positions.append(pts))
    monkeypatch.setattr(module.time, 'monotonic', lambda: 1499 / 48000)
    player.tick()
    assert player.played == 1500 and not copied
    monkeypatch.setattr(module.time, 'monotonic', lambda: 2400 / 48000)
    player.tick()
    assert copied == [b'\x00\x10' * 900] and positions == [1500, 2400]
    player.stop()
