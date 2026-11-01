"""ComfyUI有界HTTP、活动GPU窗口及限定本机进程恢复。"""
import collections
import json
import math
import os
from pathlib import Path, PurePosixPath
import subprocess
import tempfile
import time
from urllib.parse import urlsplit

import httpx


class ComfyResponseError(ValueError):
    """远端返回不符合协议；保留已提交任务，不据此重发生成。"""


DEFAULTS = {
    'enabled': False, 'endpoint': 'http://127.0.0.1:8190',
    'workflow_path': 'work/comfyui/h3_pipe_lock_9c41f2.json',
    'comfy_root': 'D:/ComfyUI-aki-v1.5', 'gpu_index': 0,
    'poll_seconds': 2, 'gpu_window_seconds': 60, 'gpu_warmup_seconds': 30,
    'gpu_utilization_threshold': 90, 'gpu_power_threshold_w': 120,
    'interrupt_grace_seconds': 20, 'restart_timeout_seconds': 180,
    'task_timeout_seconds': 7200, 'allow_restart': True,
    'launch_args': ['--port', '8190', '--lowvram', '--disable-cuda-malloc',
                    '--disable-smart-memory', '--reserve-vram', '5', '--use-sage-attention',
                    '--enable-triton-backend', '--disable-async-offload', '--preview-method', 'none'],
}


def settings(config):
    result = {**DEFAULTS, **config.get('comfyui', {})}
    url = urlsplit(result['endpoint'])
    if (url.scheme != 'http' or url.hostname not in ('localhost', '127.0.0.1')
            or url.username or url.password or url.path not in ('', '/') or url.query or url.fragment):
        raise ValueError('当前ComfyUI适配仅支持本机HTTP根地址')
    if type(result['enabled']) is not bool or type(result['allow_restart']) is not bool:
        raise ValueError('ComfyUI开关须为布尔值')
    for key in ('gpu_index',):
        if type(result[key]) is not int or result[key] < 0:
            raise ValueError('ComfyUI GPU编号须为非负整数')
    for key in ('poll_seconds', 'gpu_window_seconds', 'gpu_warmup_seconds',
                'gpu_utilization_threshold', 'gpu_power_threshold_w', 'interrupt_grace_seconds',
                'restart_timeout_seconds', 'task_timeout_seconds'):
        v = result[key]
        if type(v) not in (int, float) or not math.isfinite(v) or v <= 0:
            raise ValueError('ComfyUI监控参数须为有限正数：' + key)
    if (result['gpu_utilization_threshold'] > 100 or result['poll_seconds'] > 10
            or result['gpu_window_seconds'] < 3 * result['poll_seconds']):
        raise ValueError('ComfyUI监控窗口至少三个采样间隔，采样间隔不超过10秒')
    if not isinstance(result['launch_args'], list) or not all(isinstance(a, str) for a in result['launch_args']):
        raise ValueError('ComfyUI启动参数须为字符串列表')
    return result


class ComfyClient:
    def __init__(self, config, client_id='woai-offline-generation'):
        self.endpoint = config['endpoint'].rstrip('/')
        # ComfyUI 的完成/失败推送只发给提交时登记的 client_id，WebSocket 必须使用同一标识。
        self.client_id = client_id

    def request(self, method, route, **kwargs):
        with httpx.Client(timeout=httpx.Timeout(10, connect=3), trust_env=False) as client:
            deadline = time.monotonic() + 10
            with client.stream(method, self.endpoint + route, **kwargs) as res:
                res.raise_for_status()
                data = bytearray()
                for chunk in res.iter_bytes():
                    if time.monotonic() > deadline:
                        raise httpx.ReadTimeout('ComfyUI响应超过总等待期限', request=res.request)
                    if len(data) + len(chunk) > 16 * 1024**2:
                        raise ComfyResponseError('ComfyUI JSON响应超过16MiB限制')
                    data.extend(chunk)
            try:
                result = json.loads(data)
            except (ValueError, RecursionError):
                raise ComfyResponseError('ComfyUI响应不是合法JSON对象') from None
            if not isinstance(result, dict):
                raise ComfyResponseError('ComfyUI响应不是JSON对象')
            return result

    def queue(self):
        result = self.request('GET', '/queue')
        for key in ('queue_running', 'queue_pending'):
            rows = result.get(key)
            if not isinstance(rows, list) or any(not isinstance(row, list) or len(row) < 2
                    or not isinstance(row[1], str) or not row[1] for row in rows):
                raise ComfyResponseError('ComfyUI队列响应结构非法')
        return result

    def history(self, id):
        result = self.request('GET', '/history/' + id).get(id)
        if result is not None:
            if not isinstance(result, dict) or not isinstance(result.get('status'), dict):
                raise ComfyResponseError('ComfyUI历史响应结构非法')
            status = result['status']
            if (type(status.get('completed')) is not bool or not isinstance(status.get('status_str'), str)
                    or not isinstance(status.get('messages', []), list)
                    or not isinstance(result.get('outputs', {}), dict)):
                raise ComfyResponseError('ComfyUI历史状态结构非法')
        return result

    def upload(self, stream, name):
        result = self.request('POST', '/upload/image', files={'image': (name, stream, 'image/png')},
                              data={'type': 'input', 'overwrite': 'false'})
        return safe_file(result)

    def submit(self, prompt, id):
        return self.request('POST', '/prompt', json={'prompt': prompt, 'prompt_id': id,
                             'client_id': self.client_id})

    def cancel(self, id):
        # 本机0.41.2支持原子按ID取消；不调用全局interrupt/clear。
        return self.request('POST', '/api/jobs/' + id + '/cancel', json={})

    def download(self, file, limit):
        safe_file(file)
        target = tempfile.TemporaryFile()
        try:
            with httpx.Client(timeout=httpx.Timeout(60, connect=3), trust_env=False) as client:
                with client.stream('GET', self.endpoint + '/view', params={
                        'filename': file.get('filename', file.get('name', '')),
                        'subfolder': str(file.get('subfolder', '')).replace('\\', '/'),
                        'type': file.get('type', 'output')}) as res:
                    res.raise_for_status()
                    size = 0
                    for chunk in res.iter_bytes(1024 * 1024):
                        size += len(chunk)
                        if size > limit:
                            raise ValueError('ComfyUI视频超过导入大小限制')
                        target.write(chunk)
            target.seek(0)
            return target
        except BaseException:
            target.close()
            raise


def safe_file(file):
    if not isinstance(file, dict):
        raise ValueError('ComfyUI返回的文件标识非法')
    name, sub = file.get('filename', file.get('name', '')), file.get('subfolder', '')
    # Windows版ComfyUI/VHS的子目录常返回反斜杠，先统一为URL分隔符再校验。
    if isinstance(sub, str):
        sub = sub.replace('\\', '/')
    if (not isinstance(name, str) or not isinstance(sub, str)
            or not name or '/' in name or '\\' in name or ':' in name or name in ('.', '..')
            or any(ord(c) < 32 for c in name + sub)
            or ':' in sub or sub.startswith('/') or '..' in PurePosixPath(sub).parts
            or file.get('type', 'input') not in ('input', 'output', 'temp')):
        raise ValueError('ComfyUI返回的文件标识非法')
    return (sub.rstrip('/') + '/' if sub else '') + name


class GpuWindow:
    """连续异常窗口，不用包含空闲/正常/缺失采样的整段平均数。"""
    def __init__(self, config):
        self.config = config
        self.samples = collections.deque()
        self.running_since = None
        self.latest = None

    def reset(self):
        self.samples.clear()
        self.running_since = None

    def observe(self, now, sample, running):
        self.latest = sample
        if not running:
            self.reset()
            return None
        if self.running_since is None:
            self.running_since = now
        if now - self.running_since < self.config['gpu_warmup_seconds']:
            return None
        if (not sample or sample['utilization'] <= self.config['gpu_utilization_threshold']
                or sample['power_w'] >= self.config['gpu_power_threshold_w']):
            self.samples.clear()
            return None
        if self.samples and now - self.samples[-1]['monotonic'] > self.config['poll_seconds'] * 2.5:
            self.samples.clear()
        self.samples.append({**sample, 'monotonic': now})
        window = self.config['gpu_window_seconds']
        while len(self.samples) > 2 and now - self.samples[1]['monotonic'] >= window:
            self.samples.popleft()
        if now - self.samples[0]['monotonic'] < window:
            return None
        values = list(self.samples)
        return {'reason': 'sustained_high_util_low_power', 'duration_seconds': now-values[0]['monotonic'],
                'samples': values, 'mean_utilization': sum(x['utilization'] for x in values)/len(values),
                'mean_power_w': sum(x['power_w'] for x in values)/len(values),
                'utilization_threshold': self.config['gpu_utilization_threshold'],
                'power_threshold_w': self.config['gpu_power_threshold_w']}


def sample_gpu(index):
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    try:
        result = subprocess.run(['nvidia-smi', '-i', str(index),
            '--query-gpu=uuid,utilization.gpu,power.draw,memory.used,memory.total',
            '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=4,
            creationflags=flags, check=True)
        uuid, util, power, used, total = [x.strip() for x in result.stdout.strip().split(',')]
        numbers = list(map(float, (util, power, used, total)))
        if not all(math.isfinite(n) for n in numbers):
            return None
        return dict(zip(('utilization', 'power_w', 'memory_used_mb', 'memory_total_mb'), numbers),
                    gpu_uuid=uuid, time=time.time())
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


class LocalRecovery:
    def __init__(self, config, log_root):
        self.config, self.log_root = config, Path(log_root)

    def restart(self):
        """仅停止占用配置端口且解释器/入口/端口均匹配的本机ComfyUI。"""
        if os.name != 'nt' or not self.config['allow_restart']:
            raise ValueError('ComfyUI自动重启未配置')
        root = Path(self.config['comfy_root']).resolve()
        python, main = root/'python/python.exe', root/'main.py'
        args = self.config['launch_args']
        port = urlsplit(self.config['endpoint']).port or 80
        if (not python.is_file() or not main.is_file() or '--port' not in args
                or args[args.index('--port')+1] != str(port)):
            raise ValueError('ComfyUI启动路径或端口不匹配')
        def ps_quote(s):
            return "'" + str(s).replace("'", "''") + "'"
        script = f"""$ErrorActionPreference='Stop'
$owners=@(Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
if ($owners.Count -ne 1) {{ throw 'ComfyUI listener is not unique' }}
$proc=Get-CimInstance Win32_Process -Filter ('ProcessId='+$owners[0])
if ($proc.ExecutablePath -ne {ps_quote(python)} -or $proc.CommandLine -notlike ('*'+{ps_quote(main)}+'*') -or $proc.CommandLine -notmatch '--port\\s+{port}(\\s|$)') {{ throw 'ComfyUI process identity mismatch' }}
$target=Get-Process -Id $proc.ProcessId
Stop-Process -InputObject $target -Force
if (-not $target.WaitForExit(15000)) {{ throw 'ComfyUI did not exit' }}
"""
        subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', script],
                       check=True, capture_output=True, timeout=25, creationflags=subprocess.CREATE_NO_WINDOW)
        self.log_root.mkdir(parents=True, exist_ok=True)
        env = os.environ.copy()
        env['TRITON_CACHE_DIR'] = str(Path(tempfile.gettempdir())/'triton_cache')
        Path(env['TRITON_CACHE_DIR']).mkdir(exist_ok=True)
        with (self.log_root/'comfyui-recovery.log').open('ab') as log:
            child = subprocess.Popen([str(python), '-u', str(main), *args], cwd=root, env=env,
                stdout=log, stderr=log, creationflags=subprocess.CREATE_NO_WINDOW)
        return {'pid': child.pid, 'port': port}
