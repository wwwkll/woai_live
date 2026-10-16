import argparse
import io
import json
import sys
import time
import uuid
import wave
from pathlib import Path
from PySide6.QtCore import QObject, Property, Signal, Slot, QTimer, QUrl, QByteArray
from PySide6.QtGui import QGuiApplication, QDesktopServices, QImage, QPainter, QColor, QFont
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickImageProvider
from backend.config import ROOT
from backend.protocol import SharedRing
from .player import Player


class Frames(QQuickImageProvider):
    def __init__(self):
        super().__init__(QQuickImageProvider.Image)
        self.image = QImage(640, 360, QImage.Format_ARGB32)
        self.image.fill(QColor('#172c3b'))

    def requestImage(self, id, size, requestedSize):
        return self.image.copy()


class Bridge(QObject):
    changed = Signal()
    sent = Signal()
    mayClose = Signal()

    def __init__(self, frames, software_clock=False):
        super().__init__()
        self.frames = frames
        self.ring = SharedRing(2, 640 * 360 * 4)
        self.network = QNetworkAccessManager(self)
        self.token = ''
        self.state = {'session': None, 'current': None, 'next': None, 'avatar': {}, 'overlay': ''}
        self.error = ''
        self.task_id = None
        self.loading = False
        self.pending = False
        self.connection = False
        self.close_requested = False
        self.frame_id = 0
        self.last_ack = 0
        self.test_result = '{}'
        self.recent = []
        self.detail_result = '{}'
        self.last_records = 0
        self.message_receipt = None
        self.start_receipt = None
        self.test_options = '{"poses":[],"assets":[],"entry":""}'
        self.player = Player(software_clock)
        self.player.progress.connect(self.progress)
        self.player.failure.connect(self.fail)
        self.timer = QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        self.request('/bootstrap', callback=self.bootstrap)

    @Property(str, notify=changed)
    def statusJson(self):
        return json.dumps({**self.state, 'error': self.error, 'connected': self.connection,
                           'pending': self.pending, 'frame_id': self.frame_id, 'messages':self.recent}, ensure_ascii=False)

    @Property(str, notify=changed)
    def detailJson(self):
        return self.detail_result

    @Slot(str)
    def openMessage(self,id):
        self.request('/messages/'+id,callback=self.got_detail)

    def got_detail(self,result):
        self.detail_result=json.dumps(result,ensure_ascii=False)
        self.changed.emit()

    @Property(str, notify=changed)
    def testJson(self):
        return self.test_result

    @Property(str, notify=changed)
    def testOptions(self):
        return self.test_options

    @Slot()
    def enterTest(self):
        self.request('/choreography-tests/enter','POST',callback=lambda _:self.request('/pose-states', callback=self.test_poses))

    def test_poses(self, poses):
        self.request('/assets', callback=lambda assets: self.request('/sessions/check', callback=lambda check: self.test_setup(poses,assets,check)))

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

    def request(self, path, method='GET', data=None, callback=None, key=None, raw=False):
        request = QNetworkRequest(QUrl('http://127.0.0.1:8765/api' + path))
        request.setRawHeader(b'x-control-token', self.token.encode())
        request.setRawHeader(b'Content-Type', b'application/json')
        request.setTransferTimeout(5000)
        if key:
            request.setRawHeader(b'Idempotency-Key', key.encode())
        payload = QByteArray(json.dumps(data).encode()) if data is not None else QByteArray()
        reply = self.network.sendCustomRequest(request, method.encode(), payload)

        def finish():
            try:
                code = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
                content = bytes(reply.readAll())
                if reply.error() or not code or code >= 400:
                    detail = json.loads(content).get('detail', '') if content else '控制连接中断'
                    raise ValueError(str(detail))
                result = content if raw else json.loads(content)
                self.connection = True
                if callback:
                    callback(result)
            except Exception as exc:
                self.error = str(exc)
                if reply.error():
                    self.connection = False
                    self.player.stop()
                    self.task_id = None
                    self.state['overlay']=''
                    self.state['current']=None
                    self.draw(0)
                self.pending = False
                self.loading = False
            finally:
                reply.deleteLater()
                self.changed.emit()
        reply.finished.connect(finish)

    def bootstrap(self, boot):
        self.token = boot['token']
        self.error = ''
        self.poll()

    @Slot()
    def poll(self):
        if not self.token:
            self.request('/bootstrap', callback=self.bootstrap)
            return
        self.request('/sessions/current', callback=self.update)

    def update(self, state):
        self.state = state
        session, task = state.get('session'), state.get('current')
        if session and time.monotonic()-self.last_records>1:
            self.last_records=time.monotonic()
            self.request('/records?kind=message&parent='+session['id'],callback=self.got_records)
        if state.get('runtime_error'):
            self.player.stop()
            self.error = state['runtime_error']
            return
        if session and session['status'] != 'faulted':
            self.player.start_session()
        if not session or session['status'] == 'faulted':
            self.player.stop()
            self.task_id = None
            if self.close_requested and not session:
                self.mayClose.emit()
        elif task and task['id'] != self.task_id and not self.loading:
            self.loading = True
            # 完整模拟句段的受控WAV对象；不经JSON传PCM。
            buffers = []
            segments = list(task['segments'])
            def fetch_next():
                if not segments:
                    self.task_id = task['id']
                    self.loading = False
                    self.player.offer(task, b''.join(buffers))
                    return
                segment = segments.pop(0)
                def got(content):
                    with wave.open(io.BytesIO(content), 'rb') as wav:
                        if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (48000, 1, 2):
                            raise ValueError('音频格式不兼容')
                        buffers.append(wav.readframes(wav.getnframes()))
                    fetch_next()
                self.request('/objects/' + segment['audio']['checksum'], callback=got, raw=True)
            fetch_next()
        self.draw(self.player.played if task else 0)
        self.changed.emit()

    def got_records(self,result):
        self.recent=result['items']
        self.changed.emit()

    def draw(self, pts):
        image = QImage(640, 360, QImage.Format_ARGB32)
        image.fill(QColor('#152d3c'))
        painter = QPainter(image)
        painter.setPen(QColor('#91dacc'))
        painter.setFont(QFont('Microsoft YaHei', 15))
        painter.drawText(26, 40, 'SIMULATION · 模拟画面')
        painter.setPen(QColor('#dde9ee'))
        painter.setFont(QFont('Microsoft YaHei', 11))
        current = self.state.get('current')
        if current:
            painter.drawText(26, 80, '测试音播放 · 非真实TTS / 非真实口型')
            segment = next((s for s in current['plan']['segments'] if s['pts'] <= pts < s['pts'] + s['duration_ticks']), None)
            if segment:
                painter.drawText(26, 115, '素材 ' + segment['asset_id'][:12] + ' · ' + segment['start'] + ' → ' + segment['end'])
            width = int(570 * min(1, pts / max(1, current['plan']['end_pts'])))
            painter.fillRect(26, 180, width, 12, QColor('#57b6a5'))
        else:
            painter.drawText(26, 100, '静音待机模拟' if self.state.get('session') else '尚未开始 · 请先完成后台配置')
        overlay = self.state.get('overlay', '')
        if overlay:
            painter.fillRect(24, 260, 592, 80, QColor(0, 0, 0, 170))
            painter.setPen(QColor('white'))
            painter.drawText(34, 269, 570, 65, 0x1000, overlay)
        painter.end()
        # 合成帧经过相同有界槽位生命周期；镜像只读取安全显示副本。
        descriptor = self.ring.publish(bytes(image.constBits()), timeout=0.01)
        pixels = self.ring.read(descriptor)
        self.frames.image = QImage(pixels, 640, 360, QImage.Format_ARGB32).copy()
        self.ring.release(descriptor)
        self.frame_id += 1

    def progress(self, pts, quality):
        current, session = self.state.get('current'), self.state.get('session')
        if not current or not session or self.task_id != current['id']:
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
        task, session = self.state.get('current'), self.state.get('session')
        if task and session:
            self.request('/playback/ack', 'POST', {'epoch': session['epoch'], 'task_id': task['id'],
                          'played_pts': self.player.played, 'clock_quality': 'estimated', 'fault': reason})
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
        fields = ('name','persona','voice','voice_service_version','idle_pool','speaking_pool','memory_rounds','overlay')
        values = {k: row[k] for k in fields}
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
        self.player.stop()
        self.ring.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--software-clock', action='store_true', help='仅自动化模拟验证，不能证明设备已播')
    parser.add_argument('--smoke-test', action='store_true')
    args = parser.parse_args()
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
    if args.smoke_test:
        QTimer.singleShot(1500, app.quit)
    code = app.exec()
    bridge.close()
    return code


if __name__ == '__main__':
    sys.exit(main())
