import argparse
import os
import uvicorn
from .config import load, project_path, database_url
from .main import create_app

parser = argparse.ArgumentParser()
parser.add_argument('--simulation', action='store_true')
parser.add_argument('--config')
parser.add_argument('--check-only', action='store_true', help='仅检查配置及必需环境变量，不接管服务或修改数据库')
args = parser.parse_args()
config = load(args.config, args.simulation)
database_url(config)  # 在取得控制锁前检查依赖的环境变量，不输出连接串。
if args.check_only:
    print('配置及数据库环境变量检查通过；尚未验证服务连接')
    raise SystemExit(0)
lock_path = project_path('data/control.lock')
lock_path.parent.mkdir(parents=True, exist_ok=True)
lock_file = lock_path.open('a+b')
lock_file.write(b'0')
lock_file.flush()
lock_file.seek(0)
try:
    if os.name == 'nt':
        import msvcrt
        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
except OSError:
    raise SystemExit('本项目控制服务已有所有者，不能启动第二进程')
uvicorn.run(create_app(config), host=config['app']['host'], port=config['app']['port'], workers=1,
            access_log=False, log_level='warning')
