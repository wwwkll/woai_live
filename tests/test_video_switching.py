"""切换画面、预解码交接与取消回退的轻量验证。"""
from pathlib import Path

import pytest


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QObject, Signal
    from PySide6.QtGui import QGuiApplication
    import workbench.__main__ as wb

    class Decoder(QObject):
        ready = Signal(int)
        failure = Signal(int, str)

        def __init__(self):
            super().__init__()
            self.generation = 0
            self.last = None
            self.done = False
            self.opens = 0
            self.options = {}

        def open(self, *args, **kwargs):
            self.opens += 1
            self.options = kwargs

        def stop(self):
            self.generation += 1

        def present(self, pts):
            return self.last

    app = QGuiApplication.instance() or QGuiApplication([])
    monkeypatch.setattr(wb, 'VideoFrames', Decoder)
    monkeypatch.setattr(wb.Bridge, 'request', lambda *args, **kwargs: None)
    item = wb.Bridge(wb.Frames(), software_clock=True)
    item.timer.stop()
    item.video_timer.stop()
    item.epoch, item.idle_pose = 'e', 'P'
    item.state.update(simulation=False, session={'epoch': 'e', 'status': 'running'},
                      idle_clips=[{'id': 'a', 'start': 'P', 'end': 'P', 'duration': 3,
                                   'object': {}, 'allow_self_loop': True}])
    monkeypatch.setattr(item, 'load_object', lambda obj, callback, **kw: callback(Path('idle.mp4')))
    monkeypatch.setattr(item.player, 'offer', lambda *args: None)
    yield item
    item.close()
    app.processEvents()


def test_predecode_handoff_is_bounded_and_only_counts_played_clip(bridge):
    bridge.start_idle()
    bridge.video_ready(bridge.video.generation)
    prepared = bridge.idle_prefetch
    assert prepared and bridge.idle_use == {'a': 1}
    decoder = prepared['video']
    assert decoder.options['buffer_frames'] == 1
    bridge.prefetch_idle()
    assert bridge.idle_prefetch is prepared
    decoder.ready.emit(decoder.generation)
    bridge.idle_clip = None
    bridge.start_idle()
    assert bridge.video is decoder and decoder.opens == 1
    assert bridge.idle_use == {'a': 2}
    assert bridge.idle_prefetch is not prepared


def test_predecode_failure_falls_back_and_ignores_late_ready(bridge):
    bridge.start_idle()
    bridge.video_ready(bridge.video.generation)
    prepared = bridge.idle_prefetch
    decoder = prepared['video']
    generation = decoder.generation
    decoder.failure.emit(generation, 'bad clip')
    assert bridge.idle_prefetch is None
    decoder.ready.emit(generation)
    assert bridge.idle_prefetch is None and not bridge.error
    bridge.idle_clip = None
    previous_opens = bridge.video.opens
    bridge.start_idle()
    assert bridge.video.opens == previous_opens + 1


@pytest.mark.parametrize('change', ['target', 'epoch', 'removed', 'ending'])
def test_predecode_invalid_context_never_activates(bridge, change):
    bridge.start_idle()
    bridge.video_ready(bridge.video.generation)
    prepared = bridge.idle_prefetch
    prepared['video'].ready.emit(prepared['video'].generation)
    if change == 'target':
        bridge.pending_media = ({'plan': {'segments': [{'start': 'Q'}]}}, b'', None, 'e')
    elif change == 'epoch':
        bridge.epoch = 'new'
    elif change == 'removed':
        bridge.state['idle_clips'] = []
    else:
        bridge.state['session']['status'] = 'ending'
    assert not bridge.idle_prefetch_valid(prepared)
    bridge.drop_idle_prefetch()
    assert bridge.idle_prefetch is None and prepared['video'].generation == 1


def test_late_download_cannot_reopen_cancelled_predecode(bridge, monkeypatch):
    callbacks = []
    bridge.idle_clip = bridge.state['idle_clips'][0]
    monkeypatch.setattr(bridge, 'load_object', lambda obj, callback, **kw: callbacks.append(callback))
    bridge.prefetch_idle()
    prepared = bridge.idle_prefetch
    bridge.drop_idle_prefetch()
    callbacks[0](Path('late.mp4'))
    assert prepared['video'] is None


def test_predecode_download_failure_does_not_fault_playback(bridge, monkeypatch):
    bridge.idle_clip = bridge.state['idle_clips'][0]
    monkeypatch.setattr(bridge, 'load_object', lambda obj, callback, **kw: kw['on_error']())
    bridge.prefetch_idle()
    assert bridge.idle_prefetch is None and not bridge.error


def test_fade_uses_media_pts_and_skips_incompatible_poses(bridge):
    from PySide6.QtGui import QImage, QColor
    from workbench.transitions import SwitchFade
    red = QImage(8, 8, QImage.Format_ARGB32)
    red.fill(QColor('red'))
    blue = QImage(8, 8, QImage.Format_ARGB32)
    blue.fill(QColor('blue'))
    fade = SwitchFade()
    fade.present(red, 'old', 90000, 'P', 'P')
    colors = [fade.present(blue, 'new', pts, 'P', 'P').pixelColor(0, 0)
              for pts in (0, 1920, 1920, 3840, 5760)]
    assert colors[0].red() == 255 and colors[-1].blue() == 255
    assert colors[1] == colors[2]
    assert colors[0].red() > colors[1].red() > colors[3].red() > colors[4].red()
    assert fade.present(red, 'different', 0, 'Q', 'Q') == red
    fade.reset()
    assert fade.present(blue, 'reset', 0, 'P', 'P') == blue
    disabled = SwitchFade(0)
    disabled.present(red, 1, 0, 'P', 'P')
    assert disabled.present(blue, 2, 0, 'P', 'P') == blue


@pytest.mark.parametrize('old_kind,new_kind', [('idle', 'idle'), ('idle', 'task'),
                                               ('task', 'task'), ('task', 'idle')])
def test_final_canvas_fades_before_overlay(bridge, monkeypatch, old_kind, new_kind):
    from PySide6.QtGui import QImage, QColor
    import workbench.__main__ as wb
    def paint(painter, text, width, height, style):
        painter.fillRect(0, 0, 2, 2, QColor('lime'))
        return {}
    monkeypatch.setattr(wb.overlay_style, 'paint', paint)
    bridge.state['overlay'] = '弹幕'
    def frame(kind, color):
        image = QImage(8, 8, QImage.Format_ARGB32)
        image.fill(QColor(color))
        bridge.video.last = image
        bridge.task_id = 't' if kind == 'task' else None
        bridge.idle_clip = {'start': 'P', 'end': 'P'} if kind == 'idle' else None
        bridge.state['current'] = {'plan': {'segments': [{'start': 'P', 'end': 'P'}]}}
    frame(old_kind, 'red')
    bridge.draw(0)
    bridge.video.generation += 1
    frame(new_kind, 'blue')
    bridge.draw(0)
    assert bridge.frames.image.pixelColor(4, 4).red() == 255
    assert bridge.frames.image.pixelColor(0, 0) == QColor('lime')
    bridge.draw(5760)
    assert bridge.frames.image.pixelColor(4, 4).blue() == 255


def test_real_predecode_one_frame_budget_pts_and_stop(tmp_path, bridge):
    import time
    import av
    from PIL import Image
    from workbench.video import VideoFrames
    path = tmp_path / 'clip.mp4'
    with av.open(str(path), 'w') as output:
        stream = output.add_stream('libx264', rate=25)
        stream.width, stream.height, stream.pix_fmt = 64, 48, 'yuv420p'
        for _ in range(8):
            for packet in stream.encode(av.VideoFrame.from_image(Image.new('RGB', (64, 48), 'red'))):
                output.mux(packet)
        for packet in stream.encode(None):
            output.mux(packet)
    decoder = VideoFrames()
    try:
        decoder.open(path, buffer_frames=1, max_frame_bytes=64*48*4)
        deadline = time.monotonic() + 3
        while decoder.frames.empty() and time.monotonic() < deadline:
            time.sleep(.01)
        assert decoder.frames.maxsize == 1 and decoder.frames.qsize() == 1
        pts = []
        while time.monotonic() < deadline:
            entry = decoder.frames.get(timeout=1)
            if entry is None:
                break
            pts.append(entry[0])
        assert pts == [n * 1920 for n in range(8)]
        decoder.stop()
        assert decoder.frames.empty() and not decoder.worker_thread.is_alive()
        decoder.open(path, buffer_frames=1, max_frame_bytes=1)
        decoder.worker_thread.join(2)
        assert decoder.frames.empty() and not decoder.worker_thread.is_alive()
    finally:
        decoder.stop()


def test_session_end_releases_predecode_and_late_signals(bridge):
    bridge.start_idle()
    bridge.video_ready(bridge.video.generation)
    prepared = bridge.idle_prefetch
    decoder = prepared['video']
    generation = decoder.generation
    bridge.state['session'] = None
    bridge.update_real(bridge.state)
    decoder.ready.emit(generation)
    assert bridge.idle_prefetch is None and decoder.generation > generation
    assert bridge.switch_fade.previous is None


def test_task_activation_discards_idle_predecode(bridge):
    bridge.start_idle()
    bridge.video_ready(bridge.video.generation)
    prepared = bridge.idle_prefetch
    decoder = prepared['video']
    generation = decoder.generation
    task = {'id': 't', 'plan': {'segments': [{'start': 'P', 'end': 'P'}]}}
    bridge.state['current'] = task
    bridge.pending_media = (task, b'', Path('task.mp4'), 'e')
    bridge.idle_clip = None
    bridge.start_pending_video()
    assert bridge.idle_prefetch is None and decoder.generation > generation
