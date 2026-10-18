"""控制重连、迟到响应与启动预检；全部使用隔离替身。"""
import json
import os
import subprocess
import sys

import pytest

from backend.config import ROOT, load


@pytest.fixture
def bridge(monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import QObject, Signal, QByteArray, QUrl, QCoreApplication
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtNetwork import QNetworkReply
    from workbench import __main__ as workbench
    app = QGuiApplication.instance() or QGuiApplication([])
    class Reply(QObject):
        finished = Signal()
        def __init__(self, path, method, body):
            super().__init__()
            self.path, self.method, self.body = path, method, body
            self.code, self.content = None, b''
            self.network_error = QNetworkReply.NetworkError.NoError
        def attribute(self, key): return self.code
        def error(self): return self.network_error
        def readAll(self): return QByteArray(self.content)
        def deliver(self, code=200, content=None):
            self.code = code
            self.content = content if isinstance(content, bytes) else json.dumps(content or {}).encode()
            self.finished.emit()
        def abort(self):
            self.code = None
            self.network_error = QNetworkReply.NetworkError.OperationCanceledError
            self.finished.emit()
    class Network:
        def __init__(self, parent): self.replies = []
        def sendCustomRequest(self, request, method, payload):
            reply = Reply(QUrl(request.url()).path().removeprefix('/api'), method.decode(),
                          json.loads(bytes(payload)) if bytes(payload) else None)
            self.replies.append(reply)
            return reply
    monkeypatch.setattr(workbench, 'QNetworkAccessManager', Network)
    instance = workbench.Bridge(workbench.Frames(), software_clock=True)
    instance.timer.stop()
    instance.video_timer.stop()
    try:
        yield instance
    finally:
        instance.close()
        QCoreApplication.processEvents()


def state(**updates):
    return {'simulation': True, 'session': None, 'current': None, 'next': None,
            'avatar': {}, 'overlay': '', **updates}


def connected(bridge):
    bridge.network.replies[0].deliver(content={'token': 'first-token'})
    bridge.network.replies[-1].deliver(content=state())


def test_slow_bootstrap_and_status_reads_never_overlap(bridge):
    def count(path): return len([r for r in bridge.network.replies if r.path == path])
    for _ in range(50): bridge.poll()
    assert count('/bootstrap') == 1
    bridge.network.replies[0].deliver(content={'token': 'token'})
    for _ in range(50): bridge.poll()
    assert count('/sessions/current') == 1
    bridge.network.replies[-1].deliver(content=state())
    bridge.poll()
    assert count('/sessions/current') == 2


def test_restart_refreshes_token_with_backoff_and_does_not_resend_mutation(bridge):
    connected(bridge)
    bridge.send('hello')
    receipt = bridge.message_receipt.copy()
    bridge.network.replies[-1].deliver(403, {'detail': '缺少本地控制令牌'})
    assert not bridge.connection and bridge.token == ''
    assert bridge.message_receipt == receipt
    count = len(bridge.network.replies)
    bridge.poll()
    assert len(bridge.network.replies) == count
    bridge.retry_at = 0
    bridge.poll()
    bridge.network.replies[-1].deliver(content={'token': 'new-token'})
    bridge.network.replies[-1].deliver(content=state())
    assert bridge.token == 'new-token' and bridge.connection
    assert sum(r.path == '/messages' for r in bridge.network.replies) == 1


def test_cancelled_old_response_cannot_overwrite_new_connection(bridge):
    connected(bridge)
    called = []
    bridge.request('/avatar', callback=called.append)
    old = bridge.network.replies[-1]
    bridge.control_lost('lost')
    bridge.retry_at = 0
    bridge.poll()
    fresh = bridge.network.replies[-1]
    old.deliver(content={'old': True})
    assert called == []
    assert bridge.read_requests['/bootstrap'] is fresh


def test_reconnect_never_replays_a_partially_consumed_task(bridge):
    connected(bridge)
    bridge.control_lost('lost')
    bridge.state = state()
    snapshot = state(session={'id': 's', 'epoch': 'e', 'status': 'running'},
                     current={'id': 't', 'status': 'playing', 'played_pts': 12000})
    bridge.update(snapshot)
    bridge.update(snapshot)
    faults = [r for r in bridge.network.replies if r.path == '/playback/ack']
    assert len(faults) == 1 and faults[0].body['played_pts'] == 12000
    assert faults[0].body['fault']
    assert not bridge.player.running and bridge.task_id is None
    bridge.update(state(session={'id': 's', 'epoch': 'e', 'status': 'faulted'}))
    assert not bridge.needs_resync


def test_bad_control_json_triggers_resync_and_old_ack_does_not_replace_error(bridge):
    connected(bridge)
    bridge.poll()
    bridge.network.replies[-1].deliver(content=b'invalid json')
    assert not bridge.connection and bridge.needs_resync
    bridge.retry_at = 0
    bridge.poll()
    bridge.network.replies[-1].deliver(content={'token': 'replacement'})
    bridge.network.replies[-1].deliver(content=state())
    bridge.error = 'preserved'
    bridge.request('/playback/ack', 'POST', {'task_id': 'old', 'epoch': 'old'})
    bridge.network.replies[-1].deliver(409, {'detail': '旧代次或任务消费确认已拒绝'})
    assert bridge.error == 'preserved'


def test_failed_read_does_not_unlock_an_unrelated_pending_command(bridge):
    connected(bridge)
    bridge.pending = True
    bridge.request('/avatar')
    bridge.network.replies[-1].deliver(404, {'detail': 'missing'})
    assert bridge.pending


def test_corrupt_media_is_reported_as_failure_instead_of_silent_reload(bridge):
    connected(bridge)
    bridge.state = state(session={'id': 's', 'epoch': 'e', 'status': 'running'},
                         current={'id': 't', 'streaming': True})
    bridge.load_object({'checksum': 'a' * 64}, lambda path: pytest.fail('不应接纳损坏媒体'))
    bridge.network.replies[-1].deliver(content=b'corrupt')
    assert '校验失败' in bridge.error
    assert bridge.network.replies[-1].body['fault']


def test_close_aborts_callbacks_and_new_requests(bridge):
    connected(bridge)
    called = []
    bridge.request('/avatar', callback=called.append)
    old = bridge.network.replies[-1]
    bridge.close()
    old.deliver(content={'late': True})
    count = len(bridge.network.replies)
    bridge.poll()
    bridge.request('/bootstrap')
    assert not called and len(bridge.network.replies) == count


@pytest.mark.parametrize('has_credentials', [False, True])
def test_startup_preflight_validates_env_without_touching_control_lock(tmp_path, has_credentials):
    config = load(development=True)
    config['database'] = {'driver': 'mysql+pymysql', 'host': '127.0.0.1', 'port': 3306,
                          'database': 'woai_live', 'charset': 'utf8mb4',
                          'username_env': 'WOAI_TEST_DB_USER', 'password_env': 'WOAI_TEST_DB_PASSWORD'}
    path = tmp_path / 'preflight.json'
    path.write_text(json.dumps(config), encoding='utf-8')
    environment = os.environ.copy()
    environment['PYTHONPATH'] = str(ROOT / '.venv' / 'Lib' / 'site-packages')
    for key in ('WOAI_TEST_DB_USER', 'WOAI_TEST_DB_PASSWORD'): environment.pop(key, None)
    if has_credentials:
        environment.update(WOAI_TEST_DB_USER='test-user', WOAI_TEST_DB_PASSWORD='never-print-this')
    lock = ROOT / 'data' / 'control.lock'
    before = lock.stat().st_mtime_ns if lock.exists() else None
    result = subprocess.run([sys.executable, '-s', '-m', 'backend', '--config', str(path), '--check-only'],
                            cwd=ROOT, env=environment, capture_output=True, timeout=15)
    assert (result.returncode == 0) == has_credentials
    assert b'never-print-this' not in result.stdout + result.stderr
    assert (lock.stat().st_mtime_ns if lock.exists() else None) == before


def test_only_one_player_owns_the_project_and_release_allows_restart(tmp_path):
    from workbench.ownership import PlayerOwner, PlayerBusy
    path = tmp_path / 'player.lock'
    with PlayerOwner(path):
        with pytest.raises(PlayerBusy):
            with PlayerOwner(path): pytest.fail('不能让两个播放器接管')
    with PlayerOwner(path):
        assert path.exists()


def test_real_probe_refuses_second_player_before_any_api_or_session_mutation(monkeypatch):
    from scripts import verify_live
    from workbench.ownership import PlayerBusy
    class Busy:
        def __init__(self, path): pass
        def __enter__(self): raise PlayerBusy('busy')
        def __exit__(self, *args): pass
    monkeypatch.setattr(verify_live, 'PlayerOwner', Busy)
    monkeypatch.setattr(verify_live.urllib.request, 'urlopen', lambda *args, **kwargs: pytest.fail('不能查询或创建会话'))
    monkeypatch.setattr(sys, 'argv', ['verify_live.py'])
    assert verify_live.main() == 1
