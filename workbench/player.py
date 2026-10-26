"""唯一音频设备；有界提交，消费估算与纯模拟时钟明确区分。"""
import math
import os
import struct
import time
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices, QtAudio
from backend.original_audio import OriginalAudioGate, AUDIO_LAYOUT, COOLDOWN_SAMPLES


def playback_segments(task):
    """新双通道对象保留分轨；旧混音不可安全拆开，回退原始TTS。"""
    if task.get('playback_audio') and task.get('audio_layout') == AUDIO_LAYOUT:
        task['_tts_only'] = False
        return [{'audio': task['playback_audio']}]
    task['_tts_only'] = True
    return list(task.get('segments', []))


def read_playback_wav(wav, task):
    channels = 2 if task.get('audio_layout') == AUDIO_LAYOUT and not task.get('_tts_only') else 1
    if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (48000, channels, 2):
        raise ValueError('播放音频格式不兼容')
    return wav.readframes(wav.getnframes())


def append_segment_audio(buffers, segment, pcm):
    """句段相对首句音频的偏移包含显式静音，不能直接拼接并提前念下一句。"""
    filled = sum(len(part) for part in buffers) // 2
    start = segment.get('audio_start', filled)
    if type(start) is not int or start < filled:
        raise ValueError('句段音频时间重叠或偏移非法')
    buffers.append(b'\0' * ((start - filled) * 2))
    buffers.append(pcm)


class Player(QObject):
    progress = Signal(int, str)
    failure = Signal(str)
    pcmPresented = Signal(bytes)

    def __init__(self, software_clock=False):
        super().__init__()
        self.software_clock = software_clock
        self.sink = None
        self.device = None
        self.submitted = 0
        self.base = 0
        self.task = None
        self.audio = b''
        self.played = 0
        self.last_advance = time.monotonic()
        self.started = time.monotonic()
        self.audio_start = 0
        self.running = False
        self.availability = None
        self.buffering = False
        self.pause_started = None
        self.paused_total = 0
        self.max_buffer_wait = 30
        self.processed_us = None
        self.video_limit = None
        self.output_consumed = 0
        self.original_audio_gate = OriginalAudioGate()
        self.audio_session_id = None
        self.audio_restart_deadline = None
        self.timer = QTimer(self)
        self.timer.setInterval(20)
        self.timer.timeout.connect(self.tick)

    def start_session(self, session_id=None):
        if self.running:
            return
        if session_id != self.audio_session_id:
            self.audio_restart_deadline = None
        self.audio_session_id = session_id
        self.started = time.monotonic()
        self.submitted = 0
        self.base = 0
        self.played = 0
        self.output_consumed = 0
        self.original_audio_gate = OriginalAudioGate()
        if self.audio_restart_deadline is not None:
            remaining = max(0, self.audio_restart_deadline - time.monotonic())
            if remaining:
                self.original_audio_gate.last_end = round(remaining * 48000) - COOLDOWN_SAMPLES
        if not self.software_clock:
            fmt = QAudioFormat()
            fmt.setSampleRate(48000)
            fmt.setChannelCount(1)
            fmt.setSampleFormat(QAudioFormat.Int16)
            device = QMediaDevices.defaultAudioOutput()
            if device.isNull() or not device.isFormatSupported(fmt):
                self.failure.emit('音频设备不支持48kHz单声道S16；请检查设备')
                return
            self.sink = QAudioSink(device, fmt, self)
            self.sink.setBufferSize(9600)
            self.device = self.sink.start()
            if self.device is None:
                self.failure.emit('音频设备启动失败')
                return
        self.running = True
        self.timer.start()

    def offer(self, task, pcm):
        if self.buffering and self.sink:
            self.sink.resume()
        self.buffering = False
        self.pause_started = None
        self.paused_total = 0
        self.availability = None
        self.task = task
        self.audio = pcm
        # 已提交窗口不可撤回；任务从下一可写位置开始，不覆盖旧PCM。
        self.base = self.submitted if not self.software_clock else round((time.monotonic() - self.started) * 48000)
        self.audio_start = 0 if task.get('playback_audio') else task['plan']['speech_start']
        if task.get('_tts_only'):
            self.audio_start = task['plan']['speech_start']
        elif task.get('audio_layout') == AUDIO_LAYOUT:
            self.audio, task['original_audio_decisions'] = self.original_audio_gate.mix(
                pcm, task.get('original_audio_regions', []), self.base, self.output_consumed, self.submitted)
            self.audio_start = 0
        self.played = 0
        self.last_advance = time.monotonic()

    def tick(self):
        if not self.running:
            return
        limit = self.availability() if self.task and self.availability else None
        self.video_limit = limit
        if limit is not None:
            limit = min(self.task['plan']['end_pts'], limit)
            # 音频提交不超过已解码视频，欠载时共同暂停，而非音频先跑、动作被丢。
            ahead = limit - self.played
            needs_pause = ahead <= 4800 and limit < self.task['plan']['end_pts']
            can_resume = ahead >= 9600 or limit == self.task['plan']['end_pts']
            if needs_pause and not self.buffering:
                self.buffering = True
                self.pause_started = time.monotonic()
                if self.sink:
                    self.sink.suspend()
            elif self.buffering and can_resume:
                self.buffering = False
                self.paused_total += time.monotonic() - self.pause_started
                self.pause_started = None
                self.last_advance = time.monotonic()
                if self.sink:
                    self.sink.resume()
        if self.software_clock:
            paused = self.paused_total + (time.monotonic() - self.pause_started if self.pause_started is not None else 0)
            consumed = round((time.monotonic() - self.started - paused) * 48000)
            quality = 'simulation'
        else:
            if self.sink.error() not in (QtAudio.NoError, QtAudio.UnderrunError):
                self.failure.emit('音频设备故障')
                self.stop()
                return
            if self.task and self.sink.error() == QtAudio.UnderrunError and limit is None:
                self.failure.emit('音频持续供给不足')
                self.stop()
                return
            # Qt processedUSecs不是扬声器硬件时间戳；标为估算并保守扣50ms设备延迟。
            self.processed_us = self.sink.processedUSecs()
            consumed = max(0, self.processed_us * 48000 // 1_000_000 - 2400)
            quality = 'estimated'
            queued = max(0, self.submitted - consumed)
            capacity = max(0, min(self.sink.bytesFree() // 2, 4800 - queued))
            count = min(960, capacity)
            if self.buffering:
                count = 0
            elif limit is not None:
                # 视频完整就绪后补设备延迟所需的静音，消费确认仍按设备时钟计算。
                # 微秒时钟向下取整最多损失一个采样，额外一个零采样保证钟能越过出口。
                drain = 2401 if limit == self.task['plan']['end_pts'] else 0
                count = min(count, max(0, self.base + limit + drain - self.submitted))
            if count:
                block = bytearray(count * 2)
                if self.task:
                    local = self.submitted - self.base
                    a0 = max(local, self.audio_start)
                    a1 = min(local + count, self.audio_start + len(self.audio) // 2)
                    if a1 > a0:
                        block[(a0-local)*2:(a1-local)*2] = self.audio[(a0-self.audio_start)*2:(a1-self.audio_start)*2]
                written = self.device.write(bytes(block))
                if written < 0:
                    self.failure.emit('音频写入失败')
                    self.stop()
                    return
                self.submitted += written // 2
        # 暂停时刻与累计暂停时长分别取样，软件钟舍入可能差一个采样；消费位置不得倒退。
        consumed = max(self.output_consumed, consumed)
        self.original_audio_gate.observe(consumed)
        # 输出副本取设备已经消费的样本区间，不能重播底片原音轨或另开TTS。
        # 缓冲暂停时消费位置不前移，推流端保持画面并填明确静音。
        begin, end = self.output_consumed, consumed
        presented = b''
        if end > begin:
            if end - begin > 48000:
                begin = end - 48000  # 设备异常大跳变不产生无界副本；推流端会检测节奏故障。
            block = bytearray((end - begin) * 2)
            if self.task:
                a0 = max(begin - self.base, self.audio_start)
                a1 = min(end - self.base, self.audio_start + len(self.audio) // 2)
                if a1 > a0:
                    offset = a0 + self.base - begin
                    block[offset * 2:(offset + a1 - a0) * 2] = self.audio[(a0-self.audio_start)*2:(a1-self.audio_start)*2]
            presented = bytes(block)
            self.output_consumed = end
        if self.task:
            local = max(0, min(self.task['plan']['end_pts'], consumed - self.base))
            if limit is not None:
                local = min(local, limit)
            if local > self.played:
                self.last_advance = time.monotonic()
            elif time.monotonic() - self.last_advance > (self.max_buffer_wait if self.availability else 2):
                self.failure.emit('流式口型缓冲超时' if self.availability else '设备消费时钟停滞')
                self.stop()
                return
            self.played = local
            self.progress.emit(local, quality)
            if self.task and local >= self.task['plan']['end_pts']:
                self.task = None
                self.audio = b''
        if presented:
            self.pcmPresented.emit(presented)

    def diagnostic_state(self):
        """仅数值状态与固定实现标识，不含原文、路径或凭据。"""
        return {'revision': 'stream-drain-2', 'pid': os.getpid(),
                'submitted_samples': self.submitted, 'base_samples': self.base,
                'processed_us': self.processed_us, 'available_pts': self.video_limit,
                'local_pts': self.played, 'buffering': self.buffering,
                'stalled_ms': round((time.monotonic() - self.last_advance) * 1000),
                'sink_state': self.sink.state().value if self.sink else None,
                'sink_error': self.sink.error().value if self.sink else None}

    def stop(self):
        if self.running and self.original_audio_gate.last_end is not None:
            remaining = max(0, self.original_audio_gate.last_end + COOLDOWN_SAMPLES - self.output_consumed)
            self.audio_restart_deadline = time.monotonic() + remaining / 48000
        self.timer.stop()
        if self.sink:
            self.sink.reset()
            self.sink.deleteLater()
            self.sink = None
        self.task = None
        self.audio = b''
        self.running = False
        self.availability = None
        self.buffering = False
