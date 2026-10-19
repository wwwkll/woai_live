"""消费最终画布和已播放PCM的有界推流副本；FFmpeg阻塞不影响主播放。"""
from fractions import Fraction
import queue
import subprocess
import threading
import time

import av
from backend.media import ffmpeg


def command(target, width, height, bitrate):
    return [ffmpeg(), '-hide_banner', '-loglevel', 'error', '-nostdin', '-thread_queue_size', '8',
            '-f', 'nut', '-i', 'pipe:0', '-map', '0:v:0', '-map', '0:a:0',
            '-c:v', 'libx264', '-preset', 'veryfast', '-tune', 'zerolatency', '-pix_fmt', 'yuv420p',
            '-b:v', str(bitrate) + 'k', '-maxrate', str(bitrate) + 'k', '-bufsize', str(bitrate * 2) + 'k',
            '-g', '50', '-keyint_min', '50', '-r', '25', '-s', f'{width}x{height}',
            '-c:a', 'aac', '-b:a', '128k', '-ar', '48000', '-ac', '1',
            '-progress', 'pipe:1', '-stats_period', '0.5', '-rw_timeout', '5000000',
            '-flvflags', 'no_duration_filesize', '-f', 'flv', target]


class StreamOutput:
    def __init__(self, process_factory=subprocess.Popen):
        self.factory = process_factory
        self.lock = threading.RLock()
        self.thread = None
        self.process = None
        self.state = {'status': 'stopped', 'error': '', 'frames': 0}
        self.cancel = threading.Event()
        self.queue = queue.Queue(maxsize=8)
        self.last_offer = 0
        self.last_write = 0

    def status(self):
        with self.lock:
            return dict(self.state)

    def fail(self, reason):
        with self.lock:
            self.state.update(status='failed', error=reason)
        self.cancel.set()
        proc = self.process
        if proc and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass

    def start(self, config):
        if self.thread and self.thread.is_alive():
            raise ValueError('已有推流正在运行，请先停止')
        self.cancel = threading.Event()
        self.queue = queue.Queue(maxsize=8)
        self.config = config
        self.last_offer = self.last_write = time.monotonic()
        self.state = {'status': 'connecting', 'platform': config['platform'], 'error': '', 'frames': 0,
                      'width': config['width'], 'height': config['height'], 'bitrate_kbps': config['bitrate_kbps']}
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def offer(self, image, pcm):
        if self.cancel.is_set() or not self.thread or not self.thread.is_alive():
            return
        if len(pcm) != 3840:
            self.fail('推流音频块格式错误')
            return
        try:
            self.queue.put_nowait((image.copy(), pcm))
            self.last_offer = time.monotonic()
        except queue.Full:
            self.fail('推流网络或编码持续堵塞，已停止推流；本地播放继续')

    def watchdog(self):
        while not self.cancel.wait(.25):
            if time.monotonic() - self.last_offer > 2 or time.monotonic() - self.last_write > 8:
                self.fail('推流媒体供给或网络超时，请检查后重新开始')
                return

    def progress(self, process):
        try:
            for line in process.stdout:
                key, _, value = line.decode('ascii', 'ignore').strip().partition('=')
                if key == 'out_time_us' and value.isdigit() and int(value) > 0:
                    with self.lock:
                        if process is self.process and not self.cancel.is_set():
                            self.state.update(status='pushing', output_seconds=int(value) / 1000000)
        except (OSError, ValueError):
            pass

    def run(self):
        mux = None
        proc = None
        try:
            c = self.config
            proc = self.factory(command(c['target'], c['width'], c['height'], c['bitrate_kbps']),
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), bufsize=0)
            self.process = proc
            threading.Thread(target=self.watchdog, daemon=True).start()
            threading.Thread(target=self.progress, args=(proc,), daemon=True).start()
            mux = av.open(proc.stdin, mode='w', format='nut')
            video = mux.add_stream('rawvideo', rate=25)
            video.width, video.height, video.pix_fmt = c['width'], c['height'], 'bgra'
            audio = mux.add_stream('pcm_s16le', rate=48000)
            audio.layout = 'mono'
            index = 0
            while not self.cancel.is_set():
                try:
                    image, pcm = self.queue.get(timeout=.2)
                except queue.Empty:
                    if proc.poll() is not None:
                        raise ValueError('推流编码器退出')
                    continue
                frame = av.VideoFrame(c['width'], c['height'], 'bgra')
                pixels = bytes(image.constBits())
                row_bytes = c['width'] * 4
                stride = frame.planes[0].line_size
                if stride == row_bytes:
                    frame.planes[0].update(pixels)
                else:
                    padded = bytearray(stride * c['height'])
                    for y in range(c['height']):
                        padded[y * stride:y * stride + row_bytes] = pixels[y * row_bytes:(y + 1) * row_bytes]
                    frame.planes[0].update(padded)
                frame.pts, frame.time_base = index, Fraction(1, 25)
                aframe = av.AudioFrame(format='s16', layout='mono', samples=1920)
                aframe.sample_rate, aframe.pts, aframe.time_base = 48000, index * 1920, Fraction(1, 48000)
                aframe.planes[0].update(pcm)
                for stream, raw in ((video, frame), (audio, aframe)):
                    for pkt in stream.encode(raw):
                        mux.mux(pkt)
                self.last_write = time.monotonic()
                index += 1
                with self.lock:
                    self.state['frames'] = index
        except Exception:
            if not self.cancel.is_set():
                self.fail('推流失败，请检查地址、密钥、平台推流权限及网络')
        finally:
            # 先终止网络进程，确保管道flush/close不会无限等待远端。
            if proc:
                if proc.poll() is None:
                    proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2)
            if mux:
                try:
                    mux.close()
                except Exception:
                    pass
            if proc:
                for handle in (proc.stdin, proc.stdout):
                    if handle:
                        handle.close()
            self.process = None
            self.cancel.set()
            with self.lock:
                if self.state['status'] != 'failed':
                    self.state['status'] = 'stopped'

    def stop(self):
        self.cancel.set()
        proc = self.process
        if proc and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        if self.thread:
            self.thread.join(timeout=3)
        if not self.thread or not self.thread.is_alive():
            while True:
                try:
                    self.queue.get_nowait()
                except queue.Empty:
                    break
