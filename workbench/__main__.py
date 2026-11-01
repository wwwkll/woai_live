import argparse
import os
import io
import json
import random
import sys
import time
import traceback
import uuid
import wave
import hashlib
from collections import deque
import tempfile
import threading
from pathlib import Path
from urllib.parse import quote
from PySide6.QtCore import QObject, Property, Signal, Slot, QTimer, QUrl, QByteArray, Qt
from PySide6.QtGui import QGuiApplication, QDesktopServices, QImage, QPainter, QColor, QFont
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest, QNetworkReply
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickImageProvider
from concurrent.futures import ThreadPoolExecutor
from backend.config import ROOT
from backend.polling import interval as polling_interval
from backend.protocol import SharedRing
from backend.selection import choose_grouped
from backend.video_groups import group_key
from .player import Player, append_segment_audio, playback_segments, read_playback_wav
from .video import VideoFrames
from .transitions import SwitchFade
from .ownership import PlayerOwner, PlayerBusy
from .activation import serve_activation
from .streaming import StreamOutput
from . import overlay as overlay_style

IDLE_POSE_SECONDS = 60  # 同一姿态连续待机时长上限，达到后优先换到可返回的相邻姿态
IDLE_POSE_RUNS = 20  # 同一姿态连续待机片段数上限，与时长上限先到者生效
IDLE_BREATH_SECONDS = 10  # 连续待机呼吸累计时长，达到后插一段同姿态普通待机再继续呼吸


def log_workbench(text):
    """把工作台异常与断线原因写入诊断日志，供现场排查。"""
    try:
        with (ROOT / 'logs/workbench-errors.log').open('a', encoding='utf-8') as fh:
            fh.write('%s %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), text))
    except OSError:
        pass


class Frames(QQuickImageProvider):
    def __init__(self):
        super().__init__(QQuickImageProvider.Image)
        self.image = QImage(1280, 720, QImage.Format_ARGB32)
        self.image.fill(QColor('#172c3b'))
        self.sample = self.image.copy()

    def requestImage(self, id, size, requestedSize):
        return (self.sample if id.startswith('overlay-sample') else self.image).copy()


class Bridge(QObject):
    changed = Signal()
    frameChanged = Signal()
    sent = Signal()
    mayClose = Signal()
    avatarsChanged = Signal()

    def __init__(self, frames, software_clock=False):
        super().__init__()
        self.frames = frames
        self.overlay_path = ROOT / 'data' / 'workbench-overlay.json'
        self.overlay_style, self.overlay_warning = overlay_style.load(self.overlay_path)
        self.overlay_rect = dict(x=.05, y=.72, width=.9, height=.12)
        self.ring = None
        self.network = QNetworkAccessManager(self)
        self.token = ''
        self.state = {'session': None, 'current': None, 'next': None, 'avatar': {}, 'overlay': ''}
        self.error = ''
        self.task_id = None
        self.loading = False
        self.pending = False
        self.connection = False
        self.request_generation = 0
        self.active_replies = set()
        self.read_requests = {}
        self.retry_at = 0
        self.retry_delay = .25
        self.needs_resync = True
        self.resync_fault = None
        self.closed = False
        self.close_requested = False
        self.frame_id = 0
        self.last_ack = 0
        self.ui_beat = time.monotonic()
        self.beat_timer = QTimer(self)
        self.beat_timer.setInterval(200)
        self.beat_timer.timeout.connect(self.beat)
        self.beat_timer.start()
        self.test_result = '{}'
        self.recent = []
        self.detail_result = '{}'
        self.last_records = 0
        self.message_receipt = None
        self.start_receipt = None
        self.start_avatar = ''
        self.avatars = []
        self.avatars_at = 0.0
        self.test_avatar_id = ''
        self.test_options = '{"poses":[],"assets":[],"entry":""}'
        self.player = Player(software_clock)
        self.stream_output = StreamOutput()
        self.stream_pcm = bytearray()
        self.stream_frames = deque()
        self.stream_request = 0
        self.stream_pending = False
        self.live_panel = {'states': {}, 'gifts': []}
        self.live_at = 0
        self.stream_timer = QTimer(self)
        self.stream_timer.setInterval(40)
        self.stream_timer.timeout.connect(self.stream_tick)
        self.player.pcmPresented.connect(self.stream_audio)
        self.player.progress.connect(self.progress)
        self.player.failure.connect(self.fail)
        self.video = VideoFrames()
        self.video.ready.connect(self.video_ready)
        self.video.failure.connect(self.video_failed)
        self.idle_prefetch = None
        self.switch_fade = SwitchFade(0 if os.environ.get('WOAI_VIDEO_FADE_FRAMES') == '0' else 3)
        self.staged_video = None
        self.staged_ready_flag = False
        self.media_warning = ''
        self.idle_retry = 0
        cache = ROOT / 'data' / 'cache' / 'playback'
        cache.mkdir(parents=True, exist_ok=True)
        self.files = tempfile.TemporaryDirectory(prefix='player-', dir=cache)
        self.epoch = None
        self.idle_clip = None
        self.idle_pose = None
        self.last_idle = None
        self.idle_recent = []
        self.idle_use = {}
        self.idle_pose_runs = 0
        self.idle_pose_seconds = 0.0
        self.idle_breath_seconds = 0.0
        self.idle_started = None
        self.pending_media = None
        self.next_media = None
        self.next_staged = None
        self.next_ready = False
        self.next_loading = False
        self.next_opening = None
        self.stream_id = None
        self.stream_next = 0
        self.stream_active = None
        self.stream_last_pts = 0
        self.media_times = {}
        self.opening_media = None
        self.video_mode = None
        self.video_timer = QTimer(self)
        self.video_timer.setInterval(20)
        self.video_timer.timeout.connect(self.video_tick)
        self.video_timer.start()
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        self.request('/bootstrap', callback=self.bootstrap)

    @Property(str, notify=changed)
    def statusJson(self):
        # 只序列化界面实际使用的字段；素材标签、待机片段等大块数据留在Python侧，
        # 避免播放时每帧重建十几万字节状态并让QML重复解析。
        return json.dumps({'session': self.state.get('session'), 'current': self.state.get('current'),
                           'next': self.state.get('next'), 'avatar': self.state.get('avatar') or {},
                           'queues': self.state.get('queues') or {}, 'overlay': self.state.get('overlay', ''),
                           'error': self.error, 'runtime_error': self.state.get('runtime_error'),
                           'task_error': self.state.get('task_error'), 'simulation': self.state.get('simulation'),
                           'connected': self.connection,
                           'media_warning': self.media_warning,
                           'pending': self.pending, 'messages':self.recent,
                           'live': self.live_panel, 'streaming': {**self.stream_output.status(), 'pending': self.stream_pending},
                           'playback_queue': self.playback_queue()}, ensure_ascii=False)

    @Property(int, notify=frameChanged)
    def frameId(self):
        return self.frame_id

    @Slot()
    def beat(self):
        self.ui_beat = time.monotonic()

    def playback_queue(self):
        """播放队列：当前与待播视频标注口型、待机或衔接，避免把等待误认为卡住。"""
        queue = []
        active = self.stream_active if self.task_id else None
        if active:
            queue.append(self.media_queue_item(active, '当前播放'))
        elif self.idle_clip:
            queue.append(self.idle_queue_item(self.idle_clip, '当前播放'))
        elif self.task_id and self.state.get('current'):
            queue.append(self.media_queue_item(self.state['current'], '当前播放'))
        pending = self.pending_media[0] if self.pending_media else None
        if pending is not None and pending is not active:
            queue.append(self.media_queue_item(pending, '预载待播'))
        if self.next_media is not None and self.next_media[0] is not pending:
            # 下一条回复若姿态连续，会在当前回复结束前预开口型解码器。
            queue.append(self.media_queue_item(self.next_media[0], '预载待播'))
        if active:
            loaded = pending.get('chunk_index', pending.get('index')) if pending is not None else None
            for chunk in active.get('media_chunks', [])[self.stream_next:]:
                if len(queue) >= 6:
                    break
                if chunk.get('index') == loaded:
                    # 该句已作为“预载待播”列出，stream_next 在真正开播后才前移。
                    continue
                queue.append(self.media_queue_item(
                    chunk, '待播' if chunk.get('render_complete') else '渲染中'))
        next_task = self.state.get('next') or {}
        if not self.next_media or next_task.get('id') != self.next_media[0].get('id'):
            for chunk in next_task.get('media_chunks', [])[:3]:
                if len(queue) >= 6:
                    break
                queue.append(self.media_queue_item(
                    chunk, '排队' if chunk.get('render_complete') else '渲染中'))
        return queue

    def media_queue_item(self, item, state):
        plan = item.get('plan') or {}
        segments = plan.get('segments') or []
        kind = 'lip' if any(s.get('mode') == 'lip' for s in segments) else 'silent'
        assets = []
        for segment in segments:
            if segment.get('asset_id') and segment['asset_id'] not in assets:
                assets.append(segment['asset_id'])
        title = ''.join(s.get('text', '') for s in item.get('segments') or [])[:30]
        if not title:
            title = '口型动作' if kind == 'lip' else '衔接动作'
        duration = round(plan.get('end_pts', 0) / 48000, 1)
        labels = self.state.get('asset_labels') or {}
        names = [(labels.get(a) or {}).get('name') or a[:8] for a in assets[:2]]
        detail = '素材 ' + '、'.join(names) if names else ''
        tail = next((s.get('tail_speed') for s in segments if s.get('tail_speed')), None)
        if tail:
            detail = (detail + ' · ' if detail else '') + '尾段 ' + str(tail) + 'x'
        if duration:
            detail = (detail + ' · ' if detail else '') + str(duration) + ' 秒'
        return {'kind': kind, 'tag': '口型' if kind == 'lip' else '衔接', 'state': state,
                'title': title, 'detail': detail, 'duration': duration}

    def idle_queue_item(self, clip, state):
        duration = round(clip.get('duration') or 0, 1)
        labels = self.state.get('asset_labels') or {}
        name = (labels.get(clip.get('id')) or {}).get('name') or (clip.get('id') or '')[:8]
        return {'kind': 'idle', 'tag': '待机', 'state': state, 'title': '待机动作',
                'detail': '素材 ' + name + ' · ' + str(duration) + ' 秒',
                'duration': duration}

    @Property(str, notify=changed)
    def detailJson(self):
        return self.detail_result

    @Slot(str)
    def openMessage(self,id):
        self.request('/messages/'+id,callback=self.got_detail)

    def got_detail(self,result):
        self.detail_result=json.dumps(result,ensure_ascii=False)
        self.changed.emit()

    @Property(str, notify=avatarsChanged)
    def avatarsJson(self):
        return json.dumps(self.avatars, ensure_ascii=False)

    def got_avatars(self, rows):
        rows = [{'id': r['id'], 'name': r.get('name') or '未命名数字人',
                 'scene_id': r.get('scene_id', ''), 'scene_name': r.get('scene_name', '历史待整理')} for r in rows]
        if rows != self.avatars:
            self.avatars = rows
            self.avatarsChanged.emit()

    @Property(str, notify=changed)
    def testJson(self):
        return self.test_result

    @Property(str, notify=changed)
    def testOptions(self):
        return self.test_options

    @Slot(str)
    def enterTest(self, avatar_id=''):
        self.test_avatar_id = avatar_id
        owner = '?avatar_id=' + quote(avatar_id) if avatar_id else ''
        self.request('/choreography-tests/enter','POST',
                     callback=lambda _:self.request('/pose-states' + owner, callback=self.test_poses))

    def test_poses(self, poses):
        owner = '?avatar_id=' + quote(self.test_avatar_id) if self.test_avatar_id else ''
        self.request('/assets' + owner, callback=lambda assets: self.request(
            '/sessions/check' + owner, callback=lambda check: self.test_setup(poses, assets, check)))

    def test_setup(self, poses, assets, check):
        self.test_options = json.dumps({'poses':[p for p in poses if p.get('reference')], 'assets':assets['items'],
                                       'entry':check['library']['entry']}, ensure_ascii=False)
        self.changed.emit()

    @Slot(str)
    def generateTest(self, parameters):
        self.test_result = '{}'
        self.changed.emit()
        self.request('/choreography-tests', 'POST', json.loads(parameters), self.test_generated)

    def test_generated(self, result):
        self.test_result = json.dumps(result, ensure_ascii=False)
        self.changed.emit()

    @Slot()
    def leaveTest(self):
        self.test_result = '{}'
        self.request('/choreography-tests', 'DELETE')

    def request(self, path, method='GET', data=None, callback=None, key=None, raw=False, on_error=None):
        if self.closed:
            return
        single_read = method == 'GET' and path in ('/bootstrap', '/sessions/current', '/avatars')
        if single_read and path in self.read_requests:
            return
        generation = self.request_generation
        request = QNetworkRequest(QUrl('http://127.0.0.1:8765/api' + path))
        request.setRawHeader(b'x-control-token', self.token.encode())
        request.setRawHeader(b'Content-Type', b'application/json')
        if not single_read:
            request.setTransferTimeout(5000)
        if key:
            request.setRawHeader(b'Idempotency-Key', key.encode())
        payload = QByteArray(json.dumps(data).encode()) if data is not None else QByteArray()
        reply = self.network.sendCustomRequest(request, method.encode(), payload)
        self.active_replies.add(reply)
        if single_read:
            self.read_requests[path] = reply

        def finish():
            try:
                if self.closed or generation != self.request_generation:
                    return
                code = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
                content = bytes(reply.readAll())
                if on_error and (not code or reply.error() != QNetworkReply.NetworkError.NoError or code >= 400):
                    on_error()
                    return
                if not code or code in (401, 403):
                    log_workbench('status/no-code path=%s code=%s net=%s' % (path, code, reply.errorString()))
                    if single_read:
                        self.control_lost('控制连接或令牌已失效，正在重新同步')
                    else:
                        # 单次消费确认或待机上报超时只影响本次请求；连接健康由状态读取判断，
                        # 不能因为一次POST超时就停播并把正在播放的回复判成断线。
                        self.error = '控制请求超时，已忽略本次'
                        if method != 'GET':
                            self.pending = False
                        self.changed.emit()
                    return
                if reply.error() != QNetworkReply.NetworkError.NoError or not code or code >= 400:
                    if path == '/playback/ack' and code == 409:
                        current, session = self.state.get('current'), self.state.get('session')
                        if (not current or not session or session['status'] == 'faulted'
                                or data['task_id'] != current['id'] or data['epoch'] != session['epoch']):
                            return  # 已结束任务的迟到ACK不能覆盖新任务提示。
                    detail = json.loads(content).get('detail', '') if content else '控制连接中断'
                    raise ValueError(str(detail))
                result = content if raw else json.loads(content)
                self.connection = True
                if callback:
                    callback(result)
            except Exception as exc:
                try:
                    with (ROOT / 'logs/workbench-errors.log').open('a', encoding='utf-8') as fh:
                        fh.write('===== %s %s code=%s net=%s\n'
                                 % (time.strftime('%Y-%m-%d %H:%M:%S'), path, code, reply.errorString()))
                        traceback.print_exc(file=fh)
                except OSError:
                    pass
                log_workbench('request-failed path=%s exc=%r' % (path, exc))
                if on_error:
                    on_error()
                    return
                self.error = str(exc)
                if single_read:
                    self.control_lost('控制状态读取失败，正在重新同步')
                elif method != 'GET':
                    self.pending = False
                elif raw:
                    self.fail('播放媒体读取或校验失败')
            finally:
                self.active_replies.discard(reply)
                if self.read_requests.get(path) is reply:
                    self.read_requests.pop(path)
                reply.deleteLater()
                if not self.closed:
                    self.changed.emit()
        reply.finished.connect(finish)

    def control_lost(self, reason):
        log_workbench('control_lost %s\n%s' % (reason, ''.join(traceback.format_stack(limit=8))))
        self.stopStreaming()
        self.request_generation += 1
        self.connection = False
        self.token = ''
        self.error = reason
        self.retry_at = time.monotonic() + self.retry_delay
        self.retry_delay = min(3, self.retry_delay * 2)
        self.needs_resync = True
        self.resync_fault = None
        self.pending = self.loading = False
        self.player.stop()
        self.video.stop()
        self.drop_idle_prefetch()
        self.switch_fade.reset()
        self.epoch = self.task_id = self.idle_clip = self.pending_media = None
        self.stream_id = self.stream_active = self.opening_media = None
        self.state = {**self.state, 'session': None, 'current': None, 'next': None, 'overlay': ''}
        self.read_requests.clear()
        for active_reply in tuple(self.active_replies):
            active_reply.abort()
        self.draw(0)

    def bootstrap(self, boot):
        self.token = boot['token']
        self.error = ''
        self.poll()

    @Slot()
    def poll(self):
        if self.closed or time.monotonic() < self.retry_at:
            return
        if not self.token:
            self.request('/bootstrap', callback=self.bootstrap)
            return
        self.request('/sessions/current', callback=self.update)

    def update(self, state):
        self.state = state
        # 状态包包含全部素材与队列信息；按不低于0.2秒的节拍拉取，兼顾接续速度与控制服务负载。
        delay = max(.2, polling_interval(state.get('session'), bool(state.get('current') or state.get('next'))))
        self.timer.setInterval(round(delay * 1000))
        self.retry_delay = .25
        # 未开播时定期刷新可选数字人；开播后只显示会话冻结的人物。
        if not state.get('session') and time.monotonic() - self.avatars_at > 2:
            self.avatars_at = time.monotonic()
            self.request('/avatars', callback=self.got_avatars)
        session, task = state.get('session'), state.get('current')
        if not session or session['status'] == 'faulted':
            self.stopStreaming()
        if time.monotonic() - self.live_at > 2:
            self.live_at = time.monotonic()
            self.request('/live-inputs', callback=lambda data: self.live_update('states', data['states']))
            self.request('/live-records?kind=gift', callback=lambda data: self.live_update('gifts', data['items']))
        if self.needs_resync:
            if (session and task and session['status'] != 'faulted'
                    and (task.get('started_at') or task.get('played_pts', 0) > 0 or task.get('status') == 'playing')):
                identity = (session['epoch'], task['id'])
                if self.resync_fault != identity:
                    self.resync_fault = identity
                    self.request('/playback/ack', 'POST', {
                        'epoch': session['epoch'], 'task_id': task['id'],
                        'played_pts': task.get('played_pts', 0), 'clock_quality': 'estimated',
                        'fault': '工作台重新连接，已停止未完成播放；请恢复会话'})
                self.error = '重新连接后已停止未完成播放，请恢复会话'
                self.changed.emit()
                return
            self.needs_resync = False
            self.resync_fault = None
        session, task = state.get('session'), state.get('current')
        if session and time.monotonic()-self.last_records>1:
            self.last_records=time.monotonic()
            self.request('/records?kind=message&parent='+session['id'],callback=self.got_records)
        if state.get('runtime_error'):
            self.player.stop()
            self.video.stop()
            self.drop_idle_prefetch()
            self.switch_fade.reset()
            self.error = state['runtime_error']
            return
        if state.get('simulation') is False:
            self.update_real(state)
            self.changed.emit()
            return
        if session and session['status'] != 'faulted':
            self.player.start_session((self.state.get('session') or {}).get('id'))
        if not session or session['status'] == 'faulted':
            self.player.stop()
            self.task_id = None
            if self.close_requested and not session:
                self.mayClose.emit()
        elif task and task['id'] != self.task_id and not self.loading:
            self.loading = True
            # 完整模拟句段的受控WAV对象；不经JSON传PCM。
            buffers = []
            segments = playback_segments(task)
            def fetch_next():
                if not segments:
                    self.task_id = task['id']
                    self.loading = False
                    self.player.offer(task, b''.join(buffers))
                    return
                segment = segments.pop(0)
                def got(content):
                    with wave.open(io.BytesIO(content), 'rb') as wav:
                        append_segment_audio(buffers, segment, read_playback_wav(wav, task))
                    fetch_next()
                self.request('/objects/' + segment['audio']['checksum'], callback=got, raw=True)
            fetch_next()
        self.draw(self.player.played if task else 0)
        self.changed.emit()

    def load_object(self, obj, callback, on_error=None):
        checksum = obj['checksum']
        if len(checksum) != 64 or any(c not in '0123456789abcdef' for c in checksum):
            raise ValueError('播放对象编号非法')
        path = Path(self.files.name) / checksum
        if path.exists():
            callback(path)
            return
        def received(content):
            if len(content) > 500 * 1024**2 or hashlib.sha256(content).hexdigest() != checksum:
                raise ValueError('播放对象校验失败')
            path.write_bytes(content)
            callback(path)
        options = {'on_error': on_error} if on_error else {}
        self.request('/objects/' + checksum, callback=received, raw=True, **options)

    def valid_media(self, task, epoch):
        session, current = self.state.get('session'), self.state.get('current')
        return bool(session and session['epoch'] == epoch and session['status'] != 'faulted'
                    and current and current['id'] == task['id'])

    def update_real(self, state):
        session, task = state.get('session'), state.get('current')
        prepared = self.idle_prefetch
        if prepared and (prepared['target'] != self.pending_pose()
                         or not any(c == prepared['source'] for c in state.get('idle_clips', []))):
            self.drop_idle_prefetch()
        if session and session.get('status') in ('ending', 'faulted'):
            self.drop_idle_prefetch()
        if not session:
            self.player.stop()
            self.video.stop()
            self.drop_idle_prefetch()
            self.switch_fade.reset()
            self.drop_staged()
            self.drop_next()
            self.epoch = self.task_id = self.idle_clip = self.pending_media = None
            self.stream_id = self.stream_active = self.opening_media = None
            self.loading = False
            self.draw(0)
            if self.close_requested:
                self.mayClose.emit()
            return
        if session['status'] == 'faulted':
            # 故障待机也使用设备消费时钟；不能每次轮询重置其音轨。
            if self.task_id or self.epoch != session['epoch']:
                self.player.stop()
            self.player.start_session((self.state.get('session') or {}).get('id'))
            self.drop_staged()
            self.drop_next()
            self.pending_media = self.stream_active = self.stream_id = self.task_id = None
            self.loading = False
            if self.epoch != session['epoch']:
                self.epoch = session['epoch']
                self.idle_recent, self.idle_use = [], {}
                self.idle_pose_runs = 0
                self.idle_pose_seconds = 0.0
                self.idle_breath_seconds = 0.0
                self.idle_pose = session.get('cursor')
            if not self.idle_clip:
                self.start_idle()
            self.state['overlay'] = ''
            self.changed.emit()
            return
        if self.epoch != session['epoch']:
            self.player.stop()
            self.video.stop()
            self.drop_idle_prefetch()
            self.switch_fade.reset()
            self.drop_staged()
            self.drop_next()
            self.epoch = session['epoch']
            self.task_id = self.idle_clip = self.pending_media = self.last_idle = None
            self.idle_recent, self.idle_use = [], {}
            self.idle_pose_runs = 0
            self.idle_pose_seconds = 0.0
            self.idle_breath_seconds = 0.0
            self.loading = False
            self.idle_pose = session['cursor']
        self.player.start_session((self.state.get('session') or {}).get('id'))
        if not task and self.next_ready:
            # 当前回复已消费完，服务端正在把下一条提升为current；保持最后画面，不插待机。
            QTimer.singleShot(80, self.poll)
            return
        if task and task.get('streaming'):
            self.update_stream(task)
            return
        if not task:
            self.stream_id = self.stream_active = None
        if not task and (self.task_id or self.pending_media):
            self.video.stop()
            self.drop_staged()
            self.pending_media = self.task_id = None
            self.loading = False
            self.idle_pose = session['cursor']
        if task and task['id'] != self.task_id and not self.loading:
            self.loading = True
            epoch = self.epoch
            if not task.get('video'):
                self.loading = False
                self.fail('真实任务缺少口型视频')
                return
            def video_loaded(path):
                buffers, segments = [], playback_segments(task)
                def fetch_next():
                    if not self.valid_media(task, epoch):
                        self.loading = False
                        return
                    if not segments:
                        self.pending_media = (task, b''.join(buffers), path, epoch)
                        if self.idle_clip is None:
                            self.start_pending_video()
                        return
                    segment = segments.pop(0)
                    def audio_loaded(audio):
                        with wave.open(str(audio), 'rb') as wav:
                            append_segment_audio(buffers, segment, read_playback_wav(wav, task))
                        fetch_next()
                    self.load_object(segment['audio'], audio_loaded)
                fetch_next()
            self.load_object(task['video'], video_loaded)
        if not self.task_id and not self.idle_clip and not self.pending_media:
            self.start_idle()

    def media_event(self, stage, started, chunk_index):
        session = self.state.get('session')
        if session and self.stream_id:
            self.request('/playback/metrics', 'POST', {'epoch': session['epoch'], 'task_id': self.stream_id,
                         'stage': stage, 'chunk_index': chunk_index,
                         'duration_ms': round((time.monotonic() - started) * 1000, 3)})

    def update_stream(self, task):
        """当前句播放时预取下一句；缓冲耗尽只能在已承诺的安全出口转待机。"""
        if self.stream_id != task['id']:
            if (self.next_media and self.next_media[0].get('id') == task['id']
                    and self.next_staged is not None and self.next_ready):
                # 上一条回复结束时已预开口型解码器：直接接棒，不插入待机。
                view, pcm, path, epoch = self.next_media
                staged = self.next_staged
                self.next_media = self.next_staged = None
                self.next_ready = self.next_loading = False
                self.next_opening = None
                self.stream_id, self.stream_next, self.stream_last_pts = task['id'], 1, 0
                self.stream_active = None
                self.drop_staged()
                self.pending_media = (view, pcm, path, epoch)
                self.staged_video, self.staged_ready_flag = staged, True
                self.opening_media = (epoch, task['id'], view.get('chunk_index'))
                try:
                    staged.ready.disconnect()
                except (RuntimeError, TypeError):
                    pass
                try:
                    staged.failure.disconnect()
                except (RuntimeError, TypeError):
                    pass
                staged.ready.connect(self.staged_ready)
                staged.failure.connect(self.staged_failed)
                self.loading = False
            else:
                self.stream_id, self.stream_next, self.stream_last_pts = task['id'], 0, 0
                self.stream_active = None
                self.drop_staged()
                self.drop_next()
                self.opening_media = None
        chunks = task.get('media_chunks', [])
        if not self.loading and self.pending_media is None and self.stream_next < len(chunks):
            chunk = chunks[self.stream_next]
            view = {**task, 'plan': chunk['plan'], 'segments': chunk['segments'],
                    'video': chunk['video'], 'chunk_index': chunk['index'], 'chunk_offset': chunk['offset']}
            view.update({k: chunk[k] for k in ('lip_job', 'lip_parts', 'lip_first_frame', 'lip_last_frame', 'playback_audio', 'audio_layout', 'original_audio_regions') if k in chunk})
            self.loading = True
            epoch, begin = self.epoch, time.monotonic()
            def loaded_video(path):
                if not self.valid_media(view, epoch):
                    return
                buffers, segments = [], playback_segments(view)
                def fetch_next():
                    if not self.valid_media(view, epoch):
                        return
                    if not segments:
                        self.media_event('playback.fetch', begin, view['chunk_index'])
                        self.pending_media = (view, b''.join(buffers), path, epoch)
                        self.media_times['boundary'] = time.monotonic()
                        if not self.task_id and self.idle_clip is None:
                            self.start_pending_video()
                        elif (self.task_id and self.stream_active
                              and view['plan']['segments'][0]['start']
                              == self.stream_active['plan']['segments'][-1]['end']):
                            # 当前句还在播放时预开下一句口型解码器，句末直接切换。
                            self.prepare_staged(view, path, epoch)
                        return
                    segment = segments.pop(0)
                    def audio_loaded(audio):
                        with wave.open(str(audio), 'rb') as wav:
                            append_segment_audio(buffers, segment, read_playback_wav(wav, view))
                        fetch_next()
                    self.load_object(segment['audio'], audio_loaded)
                fetch_next()
            self.load_object(view['video'], loaded_video)
        if self.stream_active and self.task_id:
            self.prefetch_next(task)
        if not self.task_id and not self.idle_clip:
            if self.pending_media:
                self.start_pending_video()
            elif self.next_ready:
                # 下一条回复已预载完毕，等当前句结束事件完成交接，不插入待机。
                return
            else:
                self.start_idle()

    def drop_staged(self):
        staged, self.staged_video = self.staged_video, None
        self.staged_ready_flag = False
        if staged is None:
            return
        try:
            staged.ready.disconnect()
        except (RuntimeError, TypeError):
            pass
        try:
            staged.failure.disconnect()
        except (RuntimeError, TypeError):
            pass
        staged.stop()

    def drop_next(self):
        """丢弃下一条回复的预载；会话结束、代次变化或姿态不连续时使用。"""
        staged, self.next_staged = self.next_staged, None
        self.next_media = None
        self.next_ready = False
        self.next_loading = False
        self.next_opening = None
        if staged is None:
            return
        try:
            staged.ready.disconnect()
        except (RuntimeError, TypeError):
            pass
        try:
            staged.failure.disconnect()
        except (RuntimeError, TypeError):
            pass
        staged.stop()

    def valid_next(self, task, epoch):
        session, pending = self.state.get('session'), self.state.get('next')
        return bool(session and session['epoch'] == epoch and session['status'] != 'faulted'
                    and pending and pending['id'] == task['id'])

    def prefetch_next(self, task):
        """当前回复的最后一句播放时预载下一回复首句；姿态不连续则等待待机衔接。"""
        if (not task or not self.stream_active or self.loading or self.next_loading
                or self.next_media is not None or self.next_staged is not None):
            return
        pending = self.state.get('next')
        if not pending or not pending.get('streaming') or not pending.get('media_chunks'):
            return
        chunks = task.get('media_chunks') or []
        last = chunks[-1] if chunks else None
        if (not last or not last.get('final')
                or self.stream_active.get('chunk_index') != last.get('index')):
            return
        end_pose = ((task.get('plan') or {}).get('segments') or [{}])[-1].get('end')
        chunk = pending['media_chunks'][0]
        start_pose = ((chunk.get('plan') or {}).get('segments') or [{}])[0].get('start')
        if not end_pose or end_pose != start_pose or not chunk.get('video'):
            return
        if not chunk.get('lip_job') or 'lip_first_frame' not in chunk or 'lip_last_frame' not in chunk:
            return
        view = {**pending, 'plan': chunk['plan'], 'segments': chunk['segments'],
                'video': chunk['video'], 'chunk_index': chunk['index'], 'chunk_offset': chunk['offset']}
        view.update({k: chunk[k] for k in ('lip_job', 'lip_parts', 'lip_first_frame', 'lip_last_frame', 'playback_audio', 'audio_layout', 'original_audio_regions') if k in chunk})
        epoch = self.epoch
        self.next_loading = True
        def loaded_video(path):
            if not self.valid_next(view, epoch):
                self.drop_next()
                return
            buffers, segments = [], playback_segments(view)
            def fetch_next():
                if not self.valid_next(view, epoch):
                    self.drop_next()
                    return
                if not segments:
                    self.next_media = (view, b''.join(buffers), path, epoch)
                    self.next_loading = False
                    self.open_next_staged(view, path, epoch)
                    return
                segment = segments.pop(0)
                def audio_loaded(audio):
                    with wave.open(str(audio), 'rb') as wav:
                        append_segment_audio(buffers, segment, read_playback_wav(wav, view))
                    fetch_next()
                self.load_object(segment['audio'], audio_loaded)
            fetch_next()
        self.load_object(view['video'], loaded_video)

    def open_next_staged(self, task, path, epoch):
        if self.next_media is None or self.next_staged is not None:
            return
        identity = (epoch, task['id'], task.get('chunk_index'))
        if self.next_opening == identity:
            return
        self.next_opening = identity
        staged = VideoFrames()
        self.next_staged = staged
        self.next_ready = False
        staged.ready.connect(lambda generation, video=staged: self.next_staged_ready(video, generation))
        staged.failure.connect(lambda generation, reason, video=staged:
                               self.next_staged_failed(video, generation, reason))
        url = ('http://127.0.0.1:8765/api/live-media/' + task['id'] + '/' + str(task['chunk_index'])
               + '?epoch=' + epoch)
        stream_settings = self.state.get('stream_settings', {})
        stream_timeout = (stream_settings.get('cold_start_seconds', 90)
                          if task.get('chunk_index', 0) == 0
                          else stream_settings.get('stall_seconds', 30))
        staged.open(path, stream_url=url, headers='x-control-token: ' + self.token + '\r\n',
                    duration=task['plan']['end_pts'] / 48000,
                    speech_frames=(task['lip_first_frame'], task['lip_last_frame']),
                    stream_parts=task.get('lip_parts'),
                    require_lip_ready=bool(task['plan'].get('chain_id')),
                    startup_ms=stream_settings.get('startup_ms', 1000),
                    stream_timeout=stream_timeout)

    def next_staged_ready(self, staged, generation):
        if staged is not self.next_staged or generation != staged.generation:
            return
        if self.next_media is None or not self.valid_next(self.next_media[0], self.next_media[3]):
            self.drop_next()
            return
        self.next_ready = True

    def next_staged_failed(self, staged, generation, reason):
        if staged is not self.next_staged or generation != staged.generation:
            return
        # 预载失败不终止当前回复；下一条按原流程重新加载或插入待机衔接。
        self.drop_next()
        self.media_warning = '下一条口型预载失败，将回退待机衔接'

    def prepare_staged(self, task, path, epoch):
        """为待播句段预开口型解码器；当前句仍在播放时不激活。"""
        if self.staged_video is not None or not task.get('lip_job'):
            return False
        identity = (epoch, task['id'], task.get('chunk_index'))
        if self.opening_media == identity:
            return self.staged_ready_flag
        self.opening_media = identity
        if task.get('streaming'):
            self.media_event('playback.boundary_wait', self.media_times.get('boundary', time.monotonic()), task['chunk_index'])
            self.media_times['decode'] = time.monotonic()
        staged = VideoFrames()
        self.staged_video = staged
        self.staged_ready_flag = False
        staged.ready.connect(lambda generation, video=staged: self.staged_ready(video, generation))
        staged.failure.connect(lambda generation, reason, video=staged:
                               self.staged_failed(video, generation, reason))
        url = ('http://127.0.0.1:8765/api/live-media/' + task['id'] + '/' + str(task['chunk_index'])
               + '?epoch=' + epoch)
        stream_settings = self.state.get('stream_settings', {})
        stream_timeout = (stream_settings.get('cold_start_seconds', 90)
                          if task.get('chunk_index', 0) == 0
                          else stream_settings.get('stall_seconds', 30))
        staged.open(path, stream_url=url, headers='x-control-token: ' + self.token + '\r\n',
                    duration=task['plan']['end_pts'] / 48000,
                    speech_frames=(task['lip_first_frame'], task['lip_last_frame']),
                    stream_parts=task.get('lip_parts'),
                    require_lip_ready=bool(task['plan'].get('chain_id')),
                    startup_ms=stream_settings.get('startup_ms', 1000),
                    stream_timeout=stream_timeout)
        return True

    def start_pending_video(self):
        if not self.pending_media:
            return
        task, _, path, epoch = self.pending_media
        identity = (epoch, task['id'], task.get('chunk_index'))
        if not self.valid_media(task, epoch):
            self.pending_media = None
            self.loading = False
            self.drop_staged()
            return
        if self.idle_pose != task['plan']['segments'][0]['start']:
            self.start_idle()
            return
        if self.opening_media == identity:
            # 启动缓冲已就绪时仍在待机：等当前待机片段走到合法出口再切换。
            if self.staged_ready_flag:
                self.activate_staged()
            return
        if task.get('lip_job'):
            # 口型流首帧可能晚于底片：待机继续播放，达到启动门槛后再切换，避免冻结在上一帧。
            self.prepare_staged(task, path, epoch)
            return
        self.drop_idle_prefetch()
        self.idle_clip = None
        self.idle_pose_runs = 0
        self.idle_pose_seconds = 0.0
        self.idle_breath_seconds = 0.0
        self.video_mode = 'task'
        self.video.open(path)

    def staged_ready(self, staged, generation):
        if staged is not self.staged_video or generation != staged.generation:
            return
        pending = self.pending_media
        if not pending or not self.valid_media(pending[0], pending[3]):
            self.drop_staged()
            self.pending_media = None
            self.loading = False
            self.opening_media = None
            return
        self.staged_ready_flag = True
        if self.idle_clip is None and self.task_id is None:
            self.activate_staged()

    def activate_staged(self):
        staged, pending = self.staged_video, self.pending_media
        if staged is None or not self.staged_ready_flag:
            return
        if not pending or not self.valid_media(pending[0], pending[3]):
            self.drop_staged()
            self.pending_media = None
            self.loading = False
            self.opening_media = None
            return
        # 启动缓冲已到齐且到达合法姿态出口，再用新解码器替换待机画面并接入唯一音频播放器。
        try:
            staged.ready.disconnect()
        except (RuntimeError, TypeError):
            pass
        try:
            staged.failure.disconnect()
        except (RuntimeError, TypeError):
            pass
        staged.ready.connect(self.video_ready)
        staged.failure.connect(self.video_failed)
        self.drop_idle_prefetch()
        old = self.video
        self.video = staged
        self.staged_video = None
        self.staged_ready_flag = False
        self.idle_clip = None
        self.idle_started = None
        self.idle_pose_runs = 0
        self.idle_pose_seconds = 0.0
        self.idle_breath_seconds = 0.0
        self.video_mode = 'task'
        old.stop()
        self.opening_media = None
        self.video_ready(staged.generation)

    def staged_failed(self, staged, generation, reason):
        if staged is not self.staged_video or generation != staged.generation:
            return
        self.drop_staged()
        self.opening_media = None
        self.fail(reason)

    def pending_pose(self):
        """待播任务首段入口姿态；有任务在等时，待机应朝它收口。"""
        pending = self.pending_media
        if not pending:
            return None
        task = pending[0] or {}
        segments = (task.get('plan') or {}).get('segments') or []
        return segments[0].get('start') if segments else None

    def drop_idle_prefetch(self):
        prepared, self.idle_prefetch = self.idle_prefetch, None
        if prepared and prepared.get('video') is not None:
            prepared['video'].stop()

    def idle_prefetch_valid(self, prepared):
        return (self.idle_prefetch is prepared and self.epoch == prepared['epoch']
                and prepared['target'] == self.pending_pose()
                and any(c == prepared['source'] for c in self.state.get('idle_clips', []))
                and (self.state.get('session') or {}).get('status') not in ('faulted', 'ending')
                and prepared['clip']['start'] == self.idle_pose)

    def prefetch_idle(self):
        if self.idle_prefetch is not None or not self.epoch:
            return
        session = self.state.get('session') or {}
        if session.get('status') in ('faulted', 'ending'):
            return
        if self.idle_clip:
            pose, last = self.idle_clip['end'], self.idle_clip['id']
            recent = self.idle_recent
        elif self.task_id:
            active = self.stream_active or self.state.get('current') or {}
            segments = (active.get('plan') or {}).get('segments') or []
            pose = segments[-1].get('end') if segments else None
            if not pose:
                return
            last, recent = self.last_idle, self.idle_recent
        else:
            return
        clip = self.choose_idle(pose, last, recent)
        if not clip:
            return
        source = next(c for c in self.state['idle_clips'] if c['id'] == clip['id'])
        prepared = dict(epoch=self.epoch, target=self.pending_pose(), clip=clip,
                        source=dict(source), video=None, ready=False)
        self.idle_prefetch = prepared
        def loaded(path):
            if self.idle_prefetch is not prepared or self.epoch != prepared['epoch']:
                return
            video = prepared['video'] = VideoFrames()
            def ready(generation):
                if self.idle_prefetch is prepared and generation == video.generation:
                    prepared['ready'] = True
            def failed(generation, reason):
                if self.idle_prefetch is prepared and generation == video.generation:
                    self.drop_idle_prefetch()
            video.ready.connect(ready)
            video.failure.connect(failed)
            video.open(path, clip.get('trim_start') or 0, clip['duration'],
                       buffer_frames=1, max_frame_bytes=16 * 1024 * 1024)
        def failed_load():
            if self.idle_prefetch is prepared:
                self.drop_idle_prefetch()
        try:
            self.load_object(clip.get('proxy') or clip['object'], loaded, on_error=failed_load)
        except Exception:
            failed_load()

    def idle_rotations(self, pose, options):
        """从当前姿态出发、终点有稳定待机且能回到当前姿态的过渡片段。"""
        clips = self.state.get('idle_clips', [])
        stable = {c.get('start') for c in clips if c.get('start') and c.get('start') == c.get('end')}

        def returns(clip):
            queue, seen = deque([clip['end']]), {clip['end']}
            while queue:
                node = queue.popleft()
                for other in clips:
                    if other.get('start') != node:
                        continue
                    if other.get('end') == pose:
                        return True
                    if other.get('end') not in seen:
                        seen.add(other['end'])
                        queue.append(other['end'])
            return False

        return [c for c in options if c['start'] != c['end'] and c['end'] != pose
                and c['end'] in stable and returns(c)]

    def choose_idle(self, pose, last_idle, recent):
        clips = self.state.get('idle_clips', [])

        def continuable(clip):
            """过渡片段必须能落到还有后继素材的姿态；稳定待机自身可循环。"""
            return clip['start'] == clip['end'] or any(
                other['start'] == clip['end'] and other['id'] != clip['id'] for other in clips)

        here = [c for c in clips if c['start'] == pose]
        if not here:
            return
        # 优先排除播完就没有后继的过渡；没有更安全候选时仍保留原有可达路径。
        safe = [c for c in here if continuable(c)]
        if safe:
            here = safe
        # 同一姿态有替代片段时仍避重；唯一合法路径允许重复，不能直接放弃待机。
        options = [c for c in here if c['id'] != last_idle or c.get('allow_self_loop')] or here
        target_pose = self.pending_pose()
        target_options = []
        if target_pose and target_pose != pose:
            target_options = [c for c in options if c['end'] == target_pose]
            if not target_options:
                # 目标出口比避重优先；允许重复上一段过渡，避免在别的姿态间反复游走。
                target_options = [c for c in here if c['end'] == target_pose]
        # 同一姿态的稳定片段再多，也不能永久困在这一姿态：达到时长或段数上限后主动走可返回的过渡。
        rotations = self.idle_rotations(pose, options)
        rotating = bool(rotations and not target_options
                        and (self.idle_pose_seconds >= IDLE_POSE_SECONDS
                             or self.idle_pose_runs >= IDLE_POSE_RUNS))
        preferred = self.state.get('initial_idle')
        bridging = bool(self.pending_media or self.staged_video is not None or self.next_ready
                        or self.state.get('current') or self.state.get('next'))
        if target_options:
            options = target_options
        elif rotating:
            options = rotations
            quiet = [c for c in options if c.get('has_original_audio') is False
                     and c.get('original_audio_source') in ('manual', 'no_track')]
            if quiet:
                options = quiet
        else:
            matched = []
            if preferred and not recent:
                # 会话开始时优先播放后台选择的初始待机动作，之后仍按实时避重编排。
                matched = [c for c in options if c['id'] == preferred or group_key(c) == preferred]
                if matched:
                    options = matched
            if not matched and not bridging:
                breath = [c for c in options if c.get('purpose') == 'idle_breath']
                other = [c for c in options if c.get('purpose') != 'idle_breath' and c['start'] == c['end']]
                if breath and other:
                    # 呼吸块连续约10秒后插一段同姿态普通待机，再继续呼吸；换姿态仍由60秒上限决定。
                    options = (breath if getattr(self, 'idle_breath_seconds', 0.0) < IDLE_BREATH_SECONDS
                               else other)
            # 稳定待机仍是偏好；最近已经用过的稳定片段不再阻挡合法过渡，否则单一姿态会永久循环。
            stable = [c for c in options if c['start'] == c['end']]
            unseen = [c for c in stable if c['id'] not in recent]
            if unseen:
                options = unseen
        # 同一套两层避重规则用于待机和说话；最短过渡只在同等避重条件下优先。
        usage = dict((self.state.get('session') or {}).get('usage', {}))
        for id, count in self.idle_use.items():
            usage[id] = max(usage.get(id, 0), count)
        labels = self.state.get('asset_labels') or {}
        identities = [{'id': id, **value} for id, value in labels.items()] or clips
        if target_options:
            cost = lambda a: (a['duration'], a.get('purpose') != 'transition')
        elif bridging:
            cost = lambda a: (a.get('purpose') != 'transition', a['duration'])
        else:
            cost = lambda a: (a['start'] != a['end'], a['duration'])
        clip, trace = choose_grouped(options, identities, usage, recent, random,
            cost=cost, target=3.0, scoring=self.state.get('selection_weights'),
            prefer_stable=False, prefer_quiet=not rotating)
        return {**clip, 'selection_id': uuid.uuid4().hex, 'choice': trace}

    def start_idle(self):
        if self.task_id or not self.epoch or time.monotonic() < self.idle_retry:
            return
        prepared = self.idle_prefetch
        if prepared and self.idle_prefetch_valid(prepared) and prepared['ready']:
            self.idle_prefetch = None
            clip, staged = prepared['clip'], prepared['video']
            staged.ready.disconnect()
            staged.failure.disconnect()
            staged.ready.connect(self.video_ready)
            staged.failure.connect(self.video_failed)
            old, self.video = self.video, staged
            self.idle_clip, self.idle_started = clip, None
            clip['_pcm'] = b'\0' * (round(clip['duration'] * 48000) * 2)
            self.video_mode = 'idle'
            old.stop()
            self.video_ready(staged.generation)
            return
        self.drop_idle_prefetch()
        clip = self.choose_idle(self.idle_pose, self.last_idle, self.idle_recent)
        if clip is None:
            self.error = '没有可继续的待机视频，请检查当前姿态的回路'
            self.changed.emit()
            return
        epoch = self.epoch
        self.idle_clip, self.idle_started = clip, None
        def loaded(path):
            if self.epoch != epoch or self.idle_clip != clip:
                return
            clip['_pcm'] = b'\0' * (round(clip['duration'] * 48000) * 2)
            self.video_mode = 'idle'
            self.video.open(path, clip.get('trim_start') or 0, clip['duration'])
        self.load_object(clip.get('proxy') or clip['object'], loaded)

    def video_ready(self, generation):
        if generation != self.video.generation:
            return
        if self.video_mode == 'idle':
            if not self.idle_clip or '_pcm' not in self.idle_clip:
                return
            if self.idle_started is None and self.idle_clip:
                clip = self.idle_clip
                usage = (self.state.get('session') or {}).get('usage', {})
                self.idle_use[clip['id']] = max(self.idle_use.get(clip['id'], 0), usage.get(clip['id'], 0)) + 1
                self.idle_recent = (self.idle_recent + [clip['id']])[-3:]
                self.idle_pose_runs = self.idle_pose_runs + 1 if clip['end'] == self.idle_pose else 0
                self.idle_pose_seconds = (self.idle_pose_seconds + clip['duration']
                                          if clip['end'] == self.idle_pose else 0.0)
                # 呼吸块内累计；普通待机或过渡插入后清零，形成“呼吸10秒→普通待机→再呼吸”。
                self.idle_breath_seconds = (self.idle_breath_seconds + clip['duration']
                                            if clip.get('purpose') == 'idle_breath'
                                            and clip['end'] == self.idle_pose else 0.0)
                # 姿态在片段完整播放后由 video_tick 更新，避免过渡中断时提前换姿态。
                if self.connection:
                    self.request('/playback/idle', 'POST', {'epoch': self.epoch, 'asset_id': clip['id'],
                        'start': clip['start'], 'end': clip['end'], 'duration': clip['duration'],
                        'selection_id': clip['selection_id'], 'choice': clip['choice']})
            self.idle_started = time.monotonic()
            self.player.start_session((self.state.get('session') or {}).get('id'))
            self.player.offer({'plan': {'speech_start': 0, 'end_pts': round(self.idle_clip['duration'] * 48000)}}, self.idle_clip.pop('_pcm', b''))
            self.media_warning = ''
            self.prefetch_idle()
        elif self.pending_media and self.video_mode == 'task' and self.staged_video is None:
            task, pcm, _, epoch = self.pending_media
            if self.valid_media(task, epoch):
                self.task_id = task['id']
                self.opening_media = None
                if task.get('streaming'):
                    self.stream_active = task
                    self.stream_next = task['chunk_index'] + 1
                    # 预开解码时任务可能还不是current；在真正开播时补记一次，服务端按键去重。
                    self.media_event('playback.boundary_wait', self.media_times.get('boundary', time.monotonic()), task['chunk_index'])
                    self.media_event('playback.decode_startup', self.media_times.get('decode', time.monotonic()), task['chunk_index'])
                self.pending_media = None
                self.loading = False
                self.error = ''
                self.player.offer(task, pcm)
                self.prefetch_idle()
                if task.get('lip_job'):
                    self.player.availability = lambda: self.video.available_until
                    self.player.max_buffer_wait = self.state.get('stream_settings', {}).get('stall_seconds', 30)

    def video_failed(self, generation, reason):
        if generation != self.video.generation:
            return
        if self.video_mode == 'idle' and ('MemoryError' in reason or 'Cannot allocate memory' in reason):
            # 模型冷加载的暂时内存峰值：保留最后显示帧，稍后重试，不把任务冒充完成。
            self.video.stop()
            self.drop_idle_prefetch()
            self.switch_fade.reset()
            self.idle_clip = None
            self.idle_started = None
            self.idle_retry = time.monotonic() + 3
            self.media_warning = '模型加载时内存不足，暂时保留待机画面并重试'
            self.changed.emit()
            return
        self.fail(reason)

    def video_tick(self):
        if self.state.get('simulation') is not False or not self.epoch or self.task_id:
            return
        prepared = self.idle_prefetch
        if prepared and (prepared['epoch'] != self.epoch or prepared['target'] != self.pending_pose()
                         or not any(c == prepared['source'] for c in self.state.get('idle_clips', []))):
            self.drop_idle_prefetch()
            self.prefetch_idle()
        if self.idle_clip and self.idle_started is not None:
            pts = self.player.played
            self.video.present(pts)
            self.draw(pts)
            if self.video.done and pts >= round(self.idle_clip['duration'] * 48000):
                self.idle_pose = self.idle_clip['end']
                self.last_idle = self.idle_clip['id']
                self.idle_clip = None
                if self.pending_media:
                    self.start_pending_video()
                if self.idle_clip is None and self.task_id is None and self.staged_video is not None and self.opening_media is not None:
                    # 口型流尚未达到启动门槛，继续下一个待机片段，避免冻结在最后一帧。
                    self.start_idle()
                elif self.idle_clip is None and self.task_id is None and not self.pending_media:
                    self.start_idle()
            self.changed.emit()

    def got_records(self,result):
        self.recent=result['items']
        self.changed.emit()

    def live_update(self, key, value):
        self.live_panel[key] = value
        self.changed.emit()

    @Slot(str, str)
    def liveCommand(self, platform, action):
        if platform in ('bilibili', 'douyin') and action in ('connect', 'disconnect'):
            self.request('/live-inputs/' + platform + '/' + action, 'POST')

    @Slot(str)
    def startStreaming(self, platform):
        if self.stream_pending or self.stream_output.status()['status'] in ('connecting', 'pushing'):
            return
        if not self.state.get('session') or not self.connection:
            self.error = '请先开始会话并连接控制服务'
            self.changed.emit()
            return
        self.stream_request += 1
        generation = self.stream_request
        self.stream_pending = True
        def resolved(config):
            if generation != self.stream_request:
                return
            self.stream_pending = False
            try:
                self.stream_output.start(config)
                self.stream_pcm.clear()
                self.stream_frames.clear()
                self.stream_timer.start()
            except ValueError as exc:
                self.error = str(exc)
            self.changed.emit()
        self.request('/streaming/resolve/' + platform, 'POST', callback=resolved)
        QTimer.singleShot(6000, lambda: self.stream_timeout(generation))

    def stream_timeout(self, generation):
        if generation == self.stream_request and self.stream_pending:
            self.stream_pending = False
            self.stream_request += 1
            self.changed.emit()

    @Slot()
    def stopStreaming(self):
        self.stream_request += 1
        self.stream_pending = False
        self.stream_timer.stop()
        self.stream_output.stop()
        self.stream_pcm.clear()
        self.stream_frames.clear()

    def stream_audio(self, pcm):
        if not self.stream_timer.isActive():
            return
        if len(self.stream_pcm) + len(pcm) > 48000:
            self.stream_output.fail('推流音频副本积压，已停止推流；本地播放继续')
            return
        self.stream_pcm.extend(pcm)

    def stream_tick(self):
        status = self.stream_output.status()
        if status['status'] in ('failed', 'stopped'):
            self.stream_timer.stop()
            self.changed.emit()
            return
        c = self.stream_output.config
        # 与本地相同的最终合成画面，等比留边适配固定推流画布。
        image = QImage(c['width'], c['height'], QImage.Format_ARGB32)
        image.fill(QColor('black'))
        source = self.frames.image.scaled(c['width'], c['height'],
                                         Qt.KeepAspectRatio, Qt.SmoothTransformation)
        painter = QPainter(image)
        painter.drawImage((image.width() - source.width()) // 2, (image.height() - source.height()) // 2, source)
        painter.end()
        self.stream_frames.append(image)
        # 80ms小缓冲抵御设备消费回调与40ms采样定时器的相位差，音画一同延后。
        if len(self.stream_frames) <= 2:
            return
        frame = self.stream_frames.popleft()
        pcm = bytes(self.stream_pcm[:3840])
        del self.stream_pcm[:3840]
        self.stream_output.offer(frame, pcm.ljust(3840, b'\0'))
        self.changed.emit()

    def draw(self, pts):
        real = self.state.get('simulation') is False
        video = self.video.present(pts) if real and self.task_id else self.video.last if real else None
        if video is not None:
            plan = (self.stream_active or self.state.get('current') or {}).get('plan') or {}
            segments = plan.get('segments') or []
            start = self.idle_clip.get('start') if self.idle_clip else (segments[0].get('start') if segments else None)
            end = self.idle_clip.get('end') if self.idle_clip else (segments[-1].get('end') if segments else None)
            video = self.switch_fade.present(video, (id(self.video), self.video.generation), pts, start, end)
        # 画布沿用视频原始分辨率；固定缩放到640×360会把全分辨率预览再次压糊。
        width, height = (video.width(), video.height()) if video is not None else (1280, 720)
        image = QImage(width, height, QImage.Format_ARGB32)
        image.fill(QColor('#152d3c'))
        painter = QPainter(image)
        scale = height / 360
        margin = max(8, round(26 * scale))
        if video is not None:
            painter.drawImage((width - video.width()) // 2, (height - video.height()) // 2, video)
        painter.setPen(QColor('#91dacc'))
        painter.setFont(QFont('Microsoft YaHei', max(9, round(15 * scale))))
        if not real:
            painter.drawText(margin, round(40 * scale), 'SIMULATION · 模拟画面')
        painter.setPen(QColor('#dde9ee'))
        painter.setFont(QFont('Microsoft YaHei', max(8, round(11 * scale))))
        current = self.state.get('current')
        if real:
            if video is None:
                painter.drawText(margin, round(100 * scale), '等待实际视频' if self.state.get('session') else '会话未开始')
        elif current:
            painter.drawText(margin, round(80 * scale), '测试音播放 · 非真实TTS / 非真实口型')
            segment = next((s for s in current['plan']['segments'] if s['pts'] <= pts < s['pts'] + s['duration_ticks']), None)
            if segment:
                painter.drawText(margin, round(115 * scale), '素材 ' + segment['asset_id'][:12] + ' · ' + segment['start'] + ' → ' + segment['end'])
            bar = int((width - 2 * margin) * min(1, pts / max(1, current['plan']['end_pts'])))
            painter.fillRect(margin, round(180 * scale), bar, max(4, round(12 * scale)), QColor('#57b6a5'))
        else:
            painter.drawText(margin, round(100 * scale), '静音待机模拟' if self.state.get('session') else '尚未开始 · 请先完成后台配置')
        overlay = self.state.get('overlay', '')
        # 示例单独绘制，不进入最终输出、镜像或推流。
        self.frames.sample = image.copy()
        sample_painter = QPainter(self.frames.sample)
        self.overlay_rect = overlay_style.paint(sample_painter, overlay or '弹幕样式预览：今天有什么优惠？',
                                               width, height, self.overlay_style)
        sample_painter.end()
        if overlay:
            self.overlay_rect = overlay_style.paint(painter, overlay, width, height, self.overlay_style)
        painter.end()
        # 全分辨率画布按需扩容共享槽位；镜像只读取安全显示副本。
        need = width * height * 4
        if self.ring is None or self.ring.slot_bytes < need:
            if self.ring is not None:
                self.ring.close()
            self.ring = SharedRing(2, need)
        descriptor = self.ring.publish(bytes(image.constBits()), timeout=0.01)
        pixels = self.ring.read(descriptor)
        self.frames.image = QImage(pixels, width, height, QImage.Format_ARGB32).copy()
        self.ring.release(descriptor)
        self.frame_id += 1
        self.frameChanged.emit()

    @Property(str, notify=changed)
    def overlayStyleJson(self):
        return json.dumps(self.overlay_style, ensure_ascii=False)

    @Property(str, notify=changed)
    def overlayRectJson(self):
        return json.dumps(self.overlay_rect)

    @Property(str, notify=changed)
    def overlayWarning(self):
        return self.overlay_warning

    @Slot(str)
    def saveOverlayStyle(self, payload):
        try:
            value = overlay_style.normalize(json.loads(payload))
            self.overlay_style = overlay_style.save(self.overlay_path, value)
            self.overlay_warning = ''
            self.draw(self.player.played)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            self.overlay_warning = '弹幕样式保存失败：' + str(exc)
        self.changed.emit()

    @Slot(float, float)
    def moveOverlay(self, x, y):
        self.overlay_style = overlay_style.normalize({**self.overlay_style,
            'x': max(0, min(1 - self.overlay_rect['width'], x)),
            'y': max(0, min(1 - self.overlay_rect['height'], y))})
        self.draw(self.player.played)
        self.changed.emit()

    @Slot()
    def refreshOverlayPreview(self):
        self.draw(self.player.played)
        self.changed.emit()

    def progress(self, pts, quality):
        current, session = self.state.get('current'), self.state.get('session')
        if not current or not session or self.task_id != current['id']:
            return
        if self.stream_active:
            view = self.stream_active
            absolute = view['chunk_offset'] + pts
            self.stream_last_pts = absolute
            p = view['plan']
            if self.player.buffering:
                self.media_warning = '口型正在缓冲，音画同步暂停；缓冲恢复后继续完整动作'
            elif self.media_warning.startswith('口型正在缓冲'):
                self.media_warning = ''
            self.state['overlay'] = (current['text'][:80] + ('…' if len(current['text']) > 80 else '')
                                     if p['speech_start'] <= pts < p['speech_end']
                                     and self.state.get('avatar', {}).get('overlay', True) else '')
            self.draw(pts)
            if time.monotonic() - self.last_ack >= .2 or pts == p['end_pts']:
                self.last_ack = time.monotonic()
                player_state = {**self.player.diagnostic_state(), 'decoded_end': self.video.decoded_end,
                                'queued_frames': self.video.frames.qsize()}
                self.request('/playback/ack', 'POST', {'epoch': session['epoch'], 'task_id': current['id'],
                             'played_pts': absolute, 'clock_quality': quality, 'chunk_index': view['chunk_index'],
                             'buffering': self.player.buffering, 'player_state': player_state})
                # 状态快照按确认节拍刷新；画面单独走frameId，避免每20ms重建整份状态阻塞界面线程。
                self.changed.emit()
            if pts == p['end_pts']:
                self.idle_pose = p['end']
                self.stream_active = None
                self.task_id = None
                if self.next_ready:
                    # 下一条回复已预载：立即拉取服务端交接，不进入待机。
                    QTimer.singleShot(0, self.poll)
                else:
                    # Player.tick在本次progress返回后才释放旧句，切换延后一个事件循环。
                    QTimer.singleShot(0, lambda: self.update_stream(self.state['current'])
                                      if (self.state.get('current') or {}).get('id') == self.stream_id else None)
            return
        # 本地画面按消费位置更新，服务端按同一位置更新叠加。
        if current['plan']['speech_start'] <= pts < current['plan']['speech_end'] and self.state.get('avatar', {}).get('overlay', True):
            self.state['overlay'] = current['text'][:80] + ('…' if len(current['text']) > 80 else '')
        else:
            self.state['overlay'] = ''
        self.draw(pts)
        if time.monotonic() - self.last_ack >= 0.2 or pts == current['plan']['end_pts']:
            self.last_ack = time.monotonic()
            self.request('/playback/ack', 'POST', {'epoch': session['epoch'], 'task_id': current['id'],
                         'played_pts': pts, 'clock_quality': quality})
            self.changed.emit()

    @Slot(str)
    def fail(self, reason):
        self.error = reason
        self.player.stop()
        self.drop_idle_prefetch()
        self.switch_fade.reset()
        self.drop_staged()
        self.drop_next()
        task, session = self.state.get('current'), self.state.get('session')
        if task and session:
            self.request('/playback/ack', 'POST', {'epoch': session['epoch'], 'task_id': task['id'],
                          'played_pts': self.stream_last_pts if task.get('streaming') else self.player.played,
                          'clock_quality': 'estimated', 'fault': reason})
        # 故障按业务规则尽量回到合法待机，而不是停在最后一帧或黑屏。
        self.pending_media = None
        self.stream_active = None
        self.task_id = None
        self.loading = False
        if session and self.epoch:
            self.start_idle()
            if self.error != reason:
                self.error = reason + '；' + self.error
        else:
            self.video.stop()
            self.drop_idle_prefetch()
            self.switch_fade.reset()
        self.state['overlay'] = ''
        self.changed.emit()

    @Slot(str)
    def command(self, action):
        if not self.connection or self.pending:
            return
        self.pending = True
        def complete(value):
            self.pending = False
            self.error = ''
            if action=='start':self.start_receipt=None
            self.poll()
        if action=='start' and not self.start_receipt:self.start_receipt=uuid.uuid4().hex
        self.request('/sessions/' + action, 'POST', callback=complete, key=self.start_receipt if action == 'start' else None)

    @Slot(str)
    def startSession(self, avatar_id):
        """开播前选定数字人；开播后服务端冻结，工作台和后台都不能替换。"""
        if not avatar_id:
            self.error = '请选择开播数字人'
            self.changed.emit()
            return
        if not self.connection or self.pending:
            return
        self.pending = True
        if not self.start_receipt or self.start_avatar != avatar_id:
            self.start_receipt = uuid.uuid4().hex
            self.start_avatar = avatar_id
        def complete(value):
            self.pending = False
            self.error = ''
            self.start_receipt = None
            self.poll()
        selected = next((a for a in self.avatars if a['id'] == avatar_id), {})
        self.request('/sessions/start', 'POST', {'avatar_id': avatar_id, 'scene_id': selected.get('scene_id', '')},
                     complete, key=self.start_receipt)

    @Slot(str)
    def send(self, text):
        if not self.connection or self.pending:
            return
        self.pending = True
        text=text.strip()
        if not self.message_receipt or self.message_receipt['text']!=text:
            self.message_receipt={'text':text,'key':uuid.uuid4().hex}
        def complete(value):
            self.pending = False
            self.error = ''
            self.message_receipt=None
            self.sent.emit()
        self.request('/messages', 'POST', {'text': text}, complete, key=self.message_receipt['key'])

    @Slot(bool)
    def overlay(self, enabled):
        self.request('/avatar', callback=lambda row: self.save_overlay(row, enabled))

    def save_overlay(self, row, enabled):
        fields = ('name','persona','voice','voice_mode','voice_params','voice_service_version','idle_pool','speaking_pool',
                  'initial_idle','render_resolution','memory_rounds','overlay')
        values = {k: row[k] for k in fields if k in row}
        values['initial_idle'] = row.get('initial_idle', '')
        values['overlay'] = enabled
        self.state['avatar']['overlay'] = enabled
        if not enabled:
            self.state['overlay'] = ''
        self.draw(self.player.played)
        self.request('/avatar', 'PUT', values)

    @Slot()
    def openAdmin(self):
        QDesktopServices.openUrl(QUrl('http://127.0.0.1:8765'))

    @Slot()
    def endAndClose(self):
        self.close_requested = True
        self.command('end')

    def close(self):
        self.stopStreaming()
        self.closed = True
        self.request_generation += 1
        self.timer.stop()
        for reply in tuple(self.active_replies):
            reply.abort()
        self.video_timer.stop()
        self.drop_next()
        self.drop_staged()
        self.video.stop()
        self.drop_idle_prefetch()
        self.switch_fade.reset()
        self.player.stop()
        if self.ring is not None:
            self.ring.close()
        self.files.cleanup()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--software-clock', action='store_true', help='仅自动化模拟验证，不能证明设备已播')
    parser.add_argument('--smoke-test', action='store_true')
    args = parser.parse_args()
    try:
        with PlayerOwner(ROOT / 'data/workbench.lock'):
            return run(args)
    except PlayerBusy as exc:
        print(str(exc), file=sys.stderr)
        return 1


def run(args):
    app = QGuiApplication(sys.argv)
    app.setApplicationName('Woai Live v0.5')
    frames = Frames()
    bridge = Bridge(frames, args.software_clock)
    engine = QQmlApplicationEngine()
    engine.addImageProvider('frames', frames)
    engine.rootContext().setContextProperty('bridge', bridge)
    engine.load(QUrl.fromLocalFile(str(ROOT / 'workbench' / 'Main.qml')))
    if not engine.rootObjects():
        bridge.close()
        return 1
    bridge.mayClose.connect(app.quit)
    if os.environ.get('WOAI_WORKBENCH_LAG_LOG', '1') == '1':
        # 卡顿诊断：独立线程监视界面心跳，界面线程被阻塞超过1.5秒时导出全部线程栈。
        import faulthandler
        lag_path = ROOT / 'logs/workbench-lag.log'
        lag_path.parent.mkdir(parents=True, exist_ok=True)
        lag_file = lag_path.open('a', buffering=1)

        def watch_lag():
            while True:
                time.sleep(0.5)
                lag = time.monotonic() - bridge.ui_beat
                if lag > 1.5:
                    lag_file.write('===== %s 界面阻塞 %.1f 秒 =====\n'
                                   % (time.strftime('%Y-%m-%d %H:%M:%S'), lag))
                    faulthandler.dump_traceback(file=lag_file)
                    time.sleep(1.0)
        threading.Thread(target=watch_lag, daemon=True).start()
    activation = serve_activation(ROOT, engine.rootObjects()[0], app)
    if args.smoke_test:
        QTimer.singleShot(1500, app.quit)
    code = app.exec()
    activation.close()
    bridge.close()
    return code


if __name__ == '__main__':
    sys.exit(main())
