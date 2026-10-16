"""唯一音频设备；有界提交，消费估算与纯模拟时钟明确区分。"""
import math
import struct
import time
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtMultimedia import QAudioFormat, QAudioSink, QMediaDevices, QtAudio


class Player(QObject):
    progress = Signal(int, str)
    failure = Signal(str)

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
        self.timer = QTimer(self)
        self.timer.setInterval(20)
        self.timer.timeout.connect(self.tick)

    def start_session(self):
        if self.running:
            return
        self.started = time.monotonic()
        self.submitted = 0
        self.base = 0
        self.played = 0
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
        self.task = task
        self.audio = pcm
        # 已提交窗口不可撤回；任务从下一可写位置开始，不覆盖旧PCM。
        self.base = self.submitted if not self.software_clock else round((time.monotonic() - self.started) * 48000)
        self.audio_start = task['plan']['speech_start']
        self.played = 0
        self.last_advance = time.monotonic()

    def tick(self):
        if not self.running:
            return
        if self.software_clock:
            consumed = round((time.monotonic() - self.started) * 48000)
            quality = 'simulation'
        else:
            if self.sink.error() not in (QtAudio.NoError, QtAudio.UnderrunError):
                self.failure.emit('音频设备故障')
                self.stop()
                return
            if self.task and self.sink.error() == QtAudio.UnderrunError:
                self.failure.emit('音频持续供给不足')
                self.stop()
                return
            # Qt processedUSecs不是扬声器硬件时间戳；标为估算并保守扣50ms设备延迟。
            consumed = max(0, int(self.sink.processedUSecs() * 48000 / 1_000_000) - 2400)
            quality = 'estimated'
            queued = max(0, self.submitted - consumed)
            capacity = max(0, min(self.sink.bytesFree() // 2, 4800 - queued))
            count = min(960, capacity)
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
        if self.task:
            local = max(0, min(self.task['plan']['end_pts'], consumed - self.base))
            if local > self.played:
                self.last_advance = time.monotonic()
            elif time.monotonic() - self.last_advance > 2:
                self.failure.emit('设备消费时钟停滞')
                self.stop()
                return
            self.played = local
            self.progress.emit(local, quality)
            if local >= self.task['plan']['end_pts']:
                self.task = None
                self.audio = b''

    def stop(self):
        self.timer.stop()
        if self.sink:
            self.sink.reset()
            self.sink.deleteLater()
            self.sink = None
        self.task = None
        self.audio = b''
        self.running = False
