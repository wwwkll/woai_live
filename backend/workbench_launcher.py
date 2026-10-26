"""管理端启动固定Qt入口；复用已有窗口，不接收浏览器提供的命令。"""
import os
import subprocess
import sys
import threading
from pathlib import Path

from workbench.activation import activate_existing
from workbench.ownership import PlayerOwner, PlayerBusy


class WorkbenchLauncher:
    def __init__(self, root):
        self.root = Path(root)
        self.lock = threading.Lock()
        self.child = None

    def open(self):
        with self.lock:
            if activate_existing(self.root):
                return {'status': 'activated', 'message': '已打开工作台窗口'}
            if self.child is not None and self.child.poll() is None:
                return {'status': 'starting', 'message': '工作台正在启动'}
            if self.child is not None and self.child.returncode:
                self.child = None
                raise ValueError('工作台启动失败，请查看 logs/workbench-launch.log')
            try:
                with PlayerOwner(self.root / 'data/workbench.lock'):
                    pass
            except PlayerBusy:
                return {'status': 'already_running', 'message': '工作台已在运行；旧版窗口请从任务栏切换，更新工作台后可自动唤起'}
            executable = Path(sys.executable)
            windowless = executable.with_name('pythonw.exe')
            if os.name == 'nt' and windowless.is_file():
                executable = windowless
            log_path = self.root / 'logs/workbench-launch.log'
            log_path.parent.mkdir(parents=True, exist_ok=True)
            try:
                with log_path.open('ab') as log:
                    self.child = subprocess.Popen([str(executable), '-m', 'workbench'],
                        cwd=self.root, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            except OSError as exc:
                raise ValueError('无法启动工作台，请检查项目Python环境及 logs/workbench-launch.log') from exc
            return {'status': 'starting', 'message': '工作台正在启动'}
