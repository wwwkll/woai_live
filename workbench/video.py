"""有界文件解码器；只产生画面，音频仍由 Player 唯一输出。"""
import queue
import threading
from contextlib import ExitStack

import av
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage


class VideoFrames(QObject):
    ready = Signal(int)
    failure = Signal(int, str)

    def __init__(self):
        super().__init__()
        self.cancel = threading.Event()
        self.frames = queue.Queue(maxsize=4)
        self.head = None
        self.done = False
        self.last = None
        self.generation = 0
        self.available_until = 0
        self.decoded_end = False

    def stop(self):
        self.generation += 1
        self.cancel.set()
        thread = getattr(self, 'worker_thread', None)
        if thread and thread is not threading.current_thread():
            thread.join(timeout=1)
        self.frames = queue.Queue(maxsize=4)
        self.head, self.last, self.done = None, None, False

    def open(self, path, start=0, duration=None, stream_url=None, headers='', speech_frames=None, startup_ms=1000,
             stream_timeout=30, stream_parts=None, buffer_frames=4, max_frame_bytes=None, require_lip_ready=False):
        self.stop()
        generation = self.generation
        self.cancel = cancel = threading.Event()
        self.frames = frames = queue.Queue(maxsize=50 if stream_url else max(1, min(4, buffer_frames)))
        self.available_until = 0
        self.decoded_end = False

        def put(item):
            while not cancel.is_set():
                try:
                    frames.put(item, timeout=.05)
                    return True
                except queue.Full:
                    pass
            return False

        def decode():
            try:
                with ExitStack() as stack:
                    source = stack.enter_context(av.open(str(path)))
                    stream = source.streams.video[0]
                    stream.thread_count = 1
                    # 预览保留原始分辨率：按约96MB像素预算收紧队列，避免竖屏大帧占满内存。
                    width = stream.codec_context.width or 640
                    height = stream.codec_context.height or 360
                    if max_frame_bytes is not None and width * height * 4 > max_frame_bytes:
                        raise ValueError('预解码单帧超过内存预算')
                    budget = 96 * 1024 * 1024 // max(1, width * height * 4)
                    frames.maxsize = (max(4, min(50, budget)) if stream_url
                                      else max(1, min(4, buffer_frames, budget)))
                    count = 0
                    lip_frames, last_lip, missing = None, None, 0
                    active_part, live = None, None
                    parts = stream_parts or ([{'first_frame': speech_frames[0],
                                              'last_frame': speech_frames[1]}] if stream_url else [])
                    if parts and (parts[0]['first_frame'] != speech_frames[0]
                                  or parts[-1]['last_frame'] != speech_frames[1]
                                  or any(p['first_frame'] >= p['last_frame'] for p in parts)
                                  or any(a['last_frame'] != b['first_frame'] for a, b in zip(parts, parts[1:]))):
                        raise ValueError('口型子段帧范围不连续')
                    threshold = max(1, min(50, (startup_ms + 39) // 40)) if stream_url else min(2, frames.maxsize)
                    signaled = False
                    prefetched_lip = None
                    if stream_url and require_lip_ready:
                        # 先读取首个真实口型帧，再允许底片起手进入启动队列。
                        # 不能等前导动作填满队列后再等首流，否则会提前开播或死锁。
                        url = stream_url + '&part=0' if stream_parts else stream_url
                        live = stack.enter_context(av.open(url, options={
                            'headers': headers, 'probesize': '4096', 'analyzeduration': '0'},
                            timeout=(stream_timeout, stream_timeout)))
                        live.streams.video[0].thread_count = 1
                        if live.streams.video[0].average_rate != 25:
                            raise ValueError('流式口型须为25fps')
                        lip_frames = iter(live.decode(video=0))
                        prefetched_lip = next(lip_frames)
                        active_part = 0
                        if cancel.is_set():
                            return
                    for index, frame in enumerate(source.decode(video=0)):
                        if cancel.is_set():
                            return
                        seconds = float(frame.time or 0)
                        if seconds < start:
                            continue
                        if duration is not None and seconds >= start + duration:
                            break
                        if stream_url and speech_frames[0] <= index < speech_frames[1]:
                            part_index = next(i for i, p in enumerate(parts)
                                              if p['first_frame'] <= index < p['last_frame'])
                            if active_part != part_index:
                                if live is not None:
                                    live.close()
                                url = stream_url + '&part=' + str(part_index) if stream_parts else stream_url
                                live = stack.enter_context(av.open(url, options={
                                    'headers': headers, 'probesize': '4096', 'analyzeduration': '0'},
                                    timeout=(stream_timeout, stream_timeout)))
                                live.streams.video[0].thread_count = 1
                                if live.streams.video[0].average_rate != 25:
                                    raise ValueError('流式口型须为25fps')
                                lip_frames = iter(live.decode(video=0))
                                active_part, last_lip, missing = part_index, None, 0
                            try:
                                if prefetched_lip is not None:
                                    last_lip, prefetched_lip = prefetched_lip, None
                                else:
                                    last_lip = next(lip_frames)
                            except StopIteration:
                                missing += 1
                                if missing > 1 or last_lip is None:
                                    raise ValueError('流式口型缺帧，不能截断动作冒充完成')
                            frame = last_lip
                        pixels = frame.to_image().convert('RGBA').tobytes('raw', 'BGRA')
                        image = QImage(pixels, frame.width, frame.height, frame.width * 4,
                                       QImage.Format_ARGB32).copy()
                        if not put((round((seconds - start) * 48000), image)):
                            return
                        if generation != self.generation:
                            return
                        self.available_until = round((seconds - start) * 48000) + 1920
                        count += 1
                        if count >= threshold and not signaled and not cancel.is_set():
                            self.ready.emit(generation)
                            signaled = True
                    if not count:
                        raise ValueError('视频没有可播放帧')
                    if stream_url and duration is not None and generation == self.generation:
                        end_pts = round(duration * 48000)
                        if end_pts - self.available_until > 1920:
                            raise ValueError('底片缺帧，不能截断动作冒充完成')
                        # 最后一帧覆盖计划出口的小数帧余量，不能等到不存在的下一帧。
                        self.available_until = end_pts
                    if not signaled and not cancel.is_set():
                        self.ready.emit(generation)
                    if generation == self.generation:
                        self.decoded_end = True
                    put(None)
            except Exception as exc:
                if not cancel.is_set():
                    self.failure.emit(generation, '视频解码失败：' + type(exc).__name__ + ' ' + str(exc)[:120])
        self.worker_thread = threading.Thread(target=decode, daemon=True)
        self.worker_thread.start()

    def present(self, pts):
        """丢弃已过期画面；始终保留一个未来帧，不积压整个视频。"""
        while not self.done:
            if self.head is None:
                try:
                    self.head = self.frames.get_nowait()
                except queue.Empty:
                    break
                if self.head is None:
                    self.done = True
                    break
            if self.head[0] > pts:
                break
            _, self.last = self.head
            self.head = None
        return self.last
