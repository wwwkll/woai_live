"""项目内唯一播放器的进程锁；操作系统在进程退出后自动释放。"""
import os
from pathlib import Path


class PlayerBusy(RuntimeError):
    pass


class PlayerOwner:
    def __init__(self, path):
        self.path = Path(path)
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open('a+b')
        try:
            if not self.path.stat().st_size:
                self.file.write(b'0')
                self.file.flush()
            self.file.seek(0)
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.file.close()
            self.file = None
            raise PlayerBusy('已有工作台或验证播放器正在运行，请先关闭另一实例') from exc
        return self

    def __exit__(self, *args):
        if self.file is not None:
            self.file.close()
            self.file = None
