"""网页启动工作台、复用窗口及本机控制权限验证。"""
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from backend.workbench_launcher import WorkbenchLauncher
from workbench.ownership import PlayerOwner
from test_core import client


def test_launch_fixed_entry_and_duplicate_clicks_wait(tmp_path, monkeypatch):
    import backend.workbench_launcher as module
    monkeypatch.setattr(module, 'activate_existing', lambda root: False)
    calls = []
    child = SimpleNamespace(poll=lambda: None, returncode=None)
    def spawn(args, **kwargs):
        calls.append((args, kwargs))
        return child
    monkeypatch.setattr(module.subprocess, 'Popen', spawn)
    launcher = WorkbenchLauncher(tmp_path)
    assert launcher.open()['status'] == 'starting'
    assert launcher.open()['status'] == 'starting'
    assert len(calls) == 1
    assert calls[0][0][1:] == ['-m', 'workbench']
    assert calls[0][1]['cwd'] == tmp_path
    assert 'shell' not in calls[0][1]


def test_existing_window_is_activated_without_launch(tmp_path, monkeypatch):
    import backend.workbench_launcher as module
    monkeypatch.setattr(module, 'activate_existing', lambda root: True)
    monkeypatch.setattr(module.subprocess, 'Popen', lambda *a, **k: pytest.fail('不应创建第二窗口'))
    assert WorkbenchLauncher(tmp_path).open()['status'] == 'activated'


def test_existing_old_player_lock_does_not_spawn_another(tmp_path, monkeypatch):
    import backend.workbench_launcher as module
    monkeypatch.setattr(module, 'activate_existing', lambda root: False)
    monkeypatch.setattr(module.subprocess, 'Popen', lambda *a, **k: pytest.fail('唯一播放器锁不能绕过'))
    with PlayerOwner(tmp_path / 'data/workbench.lock'):
        assert WorkbenchLauncher(tmp_path).open()['status'] == 'already_running'


def test_startup_error_is_reported_then_allows_retry(tmp_path, monkeypatch):
    import backend.workbench_launcher as module
    monkeypatch.setattr(module, 'activate_existing', lambda root: False)
    launcher = WorkbenchLauncher(tmp_path)
    launcher.child = SimpleNamespace(poll=lambda: 1, returncode=1)
    with pytest.raises(ValueError, match='启动失败'):
        launcher.open()
    assert launcher.child is None


def test_open_endpoint_requires_control_token_and_allowed_origin(client, monkeypatch):
    launcher = client.app.state.workbench_launcher
    monkeypatch.setattr(launcher, 'open', lambda: {'status': 'activated', 'message': '已打开工作台窗口'})
    assert client.post('/api/workbench/open').status_code == 200
    assert client.post('/api/workbench/open', headers={'x-control-token': 'wrong'}).status_code == 403
    assert client.post('/api/workbench/open', headers={'Origin': 'https://example.com'}).status_code == 403
    client.app.state.runtime_error = 'test fault'
    assert client.post('/api/workbench/open').status_code == 200


def test_real_local_activation_channel_restores_window(tmp_path, monkeypatch):
    monkeypatch.setenv('QT_QPA_PLATFORM', 'offscreen')
    from workbench.activation import activate_existing, server_name
    ready = tmp_path / 'ready'
    visible = tmp_path / 'visible'
    assert server_name(tmp_path) != server_name(tmp_path / 'other-project')
    # 真实产品是后端/Qt两个进程，避免同进程Python GIL阻塞Qt事件循环。
    script = (
        'import sys; sys.path[:0]=' + repr(sys.path) + '\n'
        'from pathlib import Path\n'
        'from PySide6.QtGui import QGuiApplication,QWindow\n'
        'from PySide6.QtCore import QTimer\n'
        'from workbench.activation import serve_activation\n'
        'app=QGuiApplication([]); window=QWindow()\n'
        'window.visibilityChanged.connect(lambda value: Path(' + repr(str(visible)) + ').write_text("shown") if window.isVisible() else None)\n'
        'server=serve_activation(' + repr(str(tmp_path)) + ',window,app)\n'
        'Path(' + repr(str(ready)) + ').write_text("ready")\n'
        'QTimer.singleShot(10000,app.quit); app.exec()\n'
    )
    child = subprocess.Popen([sys.executable, '-c', script], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        until = time.monotonic() + 5
        while not ready.exists() and child.poll() is None and time.monotonic() < until:
            time.sleep(.02)
        assert ready.exists()
        assert activate_existing(tmp_path, 1000)
        assert visible.exists()
        assert activate_existing(tmp_path, 1000)  # 重复点击仍复用同一窗口。
    finally:
        if child.poll() is None:
            child.terminate()
        child.communicate(timeout=3)
