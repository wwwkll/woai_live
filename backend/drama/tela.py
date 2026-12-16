"""Tela 视频引擎适配：按冻结配方拼命令行、跑单条进程并核对产物。

本模块只做“确定性提交层”：把一条已在队列里冻结参数的任务换算成
`tela.exe render ...` 命令、准备提示词与按序参考图、启动一个子进程，
最后核对产物文件是否存在、可解码、尺寸与时长是否符合计划。

引擎退出码不可信（接入说明第 4.4 节）：同一套参数退出码可能为 0 也可能
为 1，成片都正常，所以成功判定只看产物文件与核对结果，不做退出码判断。

单卡只能串行：本模块不并发，调用方（短剧生成队列）保证同一时刻只跑一条。
这里不读写数据库，也不关心业务字段；任务状态由队列维护。
"""
import hashlib
import json
import math
import os
import subprocess
import time
from pathlib import Path

from ..config import project_path

ENGINE = 'tela'
ENGINE_LABEL = 'Tela'
# 工作流版本随参数一起保存；参数变化必须提升版本号，已排队的旧任务不受影响。
WORKFLOW_VERSION = 'tela-ref2va-turbo8-768p-v1'
CLI_VERSION = 'v0.5.19'

FPS = 24
WIDTH = 1344
HEIGHT = 768
AUDIO = 'generate'
CHECKPOINT = 'minimax_h3_ref2va_pruned_int8_convrot.safetensors'
QUANT = 'dit=int8'
LORA = 'minimax_h3_fl2v_turbo_8step_v1.0_768p_comfyui_bf16(1).safetensors:1.0:fold'
SAMPLER = 'euler'
CFG = 1.0
SHIFT_VIDEO = 6
SHIFT_AUDIO = 3
# 九节点采样表即 8 步；只传 --knots，不再另写 --steps。
KNOTS = ('1.0', '0.976744', '0.947368', '0.909091', '0.857143',
         '0.782609', '0.666667', '0.461538', '0.0')
ENVIRONMENT = {
    'COMFYUI_MODELS': r'C:\models\minimax\models',
    'TELA_MODELS': r'D:\Tela\models',
    'TELA_PRELOAD_CODECS': '1',
    'H3_HOST_PIN_LIMIT_MB': '56320',
}
DEFAULTS = {
    'enabled': True,
    'exe': r'D:\Tela\bin\tela.exe',
    'work_root': None,
    'timeout_seconds': 3600,
    'min_free_mb': 12000,
    'comfy_min_free_mb': 6000,
    'duration_tolerance_seconds': 0.5,
    'extra_env': {},
}
# 冻结配方字段：这些值随工作流版本保存，单条任务不可改。
FROZEN_FIELDS = ('checkpoint', 'quant', 'lora', 'sampler', 'cfg', 'shift',
                 'knots', 'width', 'height', 'fps', 'audio', 'version')


def settings(config):
    """读取 tela 配置分组；缺省使用接入说明锁定的本机取值。"""
    result = {**DEFAULTS, **(config.get('tela') or {})}
    if type(result['enabled']) is not bool:
        raise ValueError('tela.enabled 须为布尔值')
    for key in ('timeout_seconds', 'min_free_mb', 'comfy_min_free_mb',
                'duration_tolerance_seconds'):
        value = result[key]
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError('tela 参数须为有限正数：' + key)
    if not isinstance(result['extra_env'], dict):
        raise ValueError('tela.extra_env 须为对象')
    return result


def align_frames(seconds):
    """把计划时长换算成引擎合法的 17k+5 帧档位。

    帧率固定 24；引擎只接受正整数字且不小于 5，非档位值会自动补到下一个
    合法值（实测 144 帧补到 158 帧），所以平台先对齐，计划时长和实际帧数都
    按对齐后的值展示与校验。
    """
    wanted = max(5, int(round(float(seconds) * FPS)))
    step = max(0, (wanted - 5 + 16) // 17)
    return 5 + 17 * step


def frames_duration(frames):
    return round(int(frames) / FPS, 3)


def workflow_params(seconds, seed=None):
    """生成一条 Tela 任务的冻结参数快照。"""
    frames = align_frames(seconds)
    value = {
        'version': WORKFLOW_VERSION,
        'cli_version': CLI_VERSION,
        'checkpoint': CHECKPOINT,
        'quant': QUANT,
        'lora': LORA,
        'sampler': SAMPLER,
        'cfg': CFG,
        'shift_video': SHIFT_VIDEO,
        'shift_audio': SHIFT_AUDIO,
        'shift': '%d/%d' % (SHIFT_VIDEO, SHIFT_AUDIO),
        'knots': list(KNOTS),
        'width': WIDTH,
        'height': HEIGHT,
        'fps': FPS,
        'frames': frames,
        'seconds': float(seconds),
        'duration': frames_duration(frames),
        'audio': AUDIO,
        'seed': int(seed) if seed is not None else 0,
    }
    return value


def merge_params(seconds, overrides=None):
    """按冻结配方生成参数，只允许覆盖随机种子。

    页面提交时不能改底模、LoRA、采样器、偏移和尺寸，避免出现“看着是
    已验证配方、实际跑了另一套参数”的任务。
    """
    overrides = dict(overrides or {})
    allowed = {'seed'}
    unknown = sorted(set(overrides) - allowed)
    if unknown:
        raise ValueError('Tela 参数只允许覆盖随机种子，不能修改：' + '、'.join(unknown))
    value = workflow_params(seconds, overrides.get('seed'))
    return value


def validate_params(value):
    """核对已保存的参数仍是本版本冻结配方；返回规范化副本。"""
    data = dict(value or {})
    if data.get('version') != WORKFLOW_VERSION:
        raise ValueError('Tela 工作流版本与当前冻结配方不一致：%s' % data.get('version'))
    for key in FROZEN_FIELDS:
        if key == 'version':
            continue
        if key in data and data[key] != workflow_params(
                float(data.get('seconds') or 1)).get(key):
            raise ValueError('Tela 参数与冻结配方不一致：' + key)
    if type(data.get('frames')) is not int or data['frames'] < 5:
        raise ValueError('Tela 帧数必须是合法正整数')
    return data


def default_work_root(config):
    root = (config.get('tela') or {}).get('work_root')
    if root:
        return project_path(root)
    return project_path(config['cache']['root']) / 'drama-tela'


class TelaEngine:
    """单条 Tela 渲染：准备文件、起进程、核对产物。"""

    def __init__(self, config):
        self.config = settings(config)
        self.work_root = default_work_root(config)
        self.environment = {**os.environ, **ENVIRONMENT, **self.config['extra_env']}
        # 子进程与产物核对都可替换，测试用桩即可验证拼装与调度，不真跑引擎。
        self.runner = self._run_process
        self.prober = self._probe_with_av
        self.gpu_prober = self._gpu_with_nvidia_smi
        self.killer = self._kill_process_tree
        self.aliver = self._pid_alive

    # ------------------------------------------------------------ 路径与输入
    def available(self):
        if not self.config['enabled']:
            return False
        exe = Path(str(self.config['exe']))
        return exe.is_file()

    def workdir(self, job_id):
        path = self.work_root / str(job_id)[:16]
        path.mkdir(parents=True, exist_ok=True)
        return path

    def prompt_path(self, job_id):
        return self.workdir(job_id) / 'prompt.txt'

    def log_path(self, job_id):
        return self.workdir(job_id) / 'render.log'

    def output_path(self, job_id, attempt=1):
        directory = self.workdir(job_id)
        # 引擎不覆盖已有文件；同一任务重试时按尝试次数另起文件名。
        name = '%s-a%d.mp4' % (str(job_id)[:16], int(attempt or 1))
        path = directory / name
        index = 2
        while path.exists():
            path = directory / ('%s-a%d-%d.mp4' % (str(job_id)[:16], int(attempt or 1), index))
            index += 1
        return path

    @staticmethod
    def write_prompt(text, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(text or ''), encoding='utf-8')
        return path

    def materialize(self, refs, store, job_id):
        """把按序参考素材落到任务工作目录，返回按顺序排列的文件路径。

        参考图顺序同时决定提示词里的 Picture 1、2、3，已在入队时冻结，
        这里只按冻结顺序取文件，不再重排。
        """
        directory = self.workdir(job_id) / 'refs'
        directory.mkdir(parents=True, exist_ok=True)
        paths = []
        for index, ref in enumerate(refs or [], start=1):
            key = ref.get('media_key') or ''
            if not key:
                raise ValueError('参考素材没有可读取文件：' + str(ref.get('purpose') or index))
            suffix = Path(str(ref.get('input_name') or '')).suffix.lower() or '.png'
            if suffix not in ('.png', '.jpg', '.jpeg', '.webp', '.wav', '.mp3', '.flac', '.ogg'):
                suffix = '.png'
            name = 'ref_%02d_%s%s' % (
                index, hashlib.sha256(str(key).encode()).hexdigest()[:8], suffix)
            target = directory / name
            if not target.exists():
                with store.get(key) as source, target.open('wb') as output:
                    while True:
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        output.write(chunk)
            paths.append(target)
        return paths

    # ------------------------------------------------------------ 命令拼装
    def compose(self, params, prompt_file, ref_paths, output_file, log_file=None):
        """按接入说明第 2 节生产模板拼出完整命令行。"""
        value = validate_params(params)
        command = [
            str(self.config['exe']), 'render',
            '--checkpoint', value['checkpoint'],
            '--quant', value['quant'],
            '--lora', value['lora'],
            '--sampler', value['sampler'],
            '--cfg', _number(value['cfg']),  # 冻结值 1.0，保持模板写法
            '--shift', value['shift'],
            '--knots', ','.join(value['knots']),
        ]
        for path in ref_paths or []:
            command += ['--ref', str(path)]
        command += [
            '--size', '%dx%d' % (int(value['width']), int(value['height'])),
            '--frames', str(int(value['frames'])),
            '--audio', value['audio'],
            '--seed', str(int(value['seed'])),
            '--prompt', '@' + str(prompt_file),
            '-o', str(output_file),
        ]
        return {'command': command, 'env': dict(self.environment),
                'prompt_file': str(prompt_file), 'output': str(output_file),
                'log': str(log_file or (Path(str(prompt_file)).parent / 'render.log'))}

    # ------------------------------------------------------------ 进程
    def _run_process(self, command, env, log_path, on_start=None, timeout=None):
        log_path = Path(log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        started = time.time()
        with log_path.open('ab') as log:
            process = subprocess.Popen(command, env=env, stdout=log,
                                       stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
            if on_start is not None:
                on_start(process.pid)
            timed_out = False
            try:
                code = process.wait(timeout=timeout or self.config['timeout_seconds'])
            except subprocess.TimeoutExpired:
                timed_out = True
                self.killer(process.pid)
                try:
                    code = process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    code = None
        return {'returncode': code, 'timed_out': timed_out,
                'seconds': round(time.time() - started, 3), 'pid': process.pid}

    def run(self, command, env, log_path, on_start=None, timeout=None):
        """启动一条渲染；on_start 拿到进程号，供队列记录与取消。"""
        return self.runner(command, env, log_path, on_start=on_start,
                           timeout=timeout or self.config['timeout_seconds'])

    def cancel(self, pid):
        if not pid:
            return False
        try:
            self.killer(int(pid))
            return True
        except Exception:
            return False

    def alive(self, pid):
        if not pid:
            return False
        try:
            return bool(self.aliver(int(pid)))
        except Exception:
            return False

    @staticmethod
    def _pid_alive(pid):
        try:
            os.kill(int(pid), 0)
            return True
        except OSError:
            return False

    @staticmethod
    def _kill_process_tree(pid):
        if os.name == 'nt':
            subprocess.run(['taskkill', '/PID', str(int(pid)), '/T', '/F'],
                           capture_output=True, timeout=30)
        else:
            os.kill(int(pid), 9)

    # ------------------------------------------------------------ 资源核对
    def gpu_memory(self):
        try:
            return self.gpu_prober()
        except Exception:
            return None

    @staticmethod
    def _gpu_with_nvidia_smi():
        result = subprocess.run(
            ['nvidia-smi', '--query-gpu=memory.free,memory.total',
             '--format=csv,noheader,nounits'],
            capture_output=True, text=True, timeout=15)
        if result.returncode != 0:
            return None
        rows = [line for line in result.stdout.splitlines() if line.strip()]
        if not rows:
            return None
        free, total = (int(float(part)) for part in rows[0].split(',')[:2])
        return {'free_mb': free, 'total_mb': total}

    # ------------------------------------------------------------ 产物核对
    @staticmethod
    def _probe_with_av(path):
        import av
        with av.open(str(path)) as container:
            streams = [stream for stream in container.streams if stream.type == 'video']
            if not streams:
                return {'readable': False, 'error': '文件没有视频流'}
            stream = streams[0]
            width = stream.codec_context.width
            height = stream.codec_context.height
            duration = None
            if container.duration:
                duration = float(container.duration) / 1000000
            frames = 0
            for _frame in container.decode(stream):
                frames += 1
                if frames >= 3:
                    break
            if duration is None and stream.average_rate:
                try:
                    total = container.streams.video[0].frames
                except Exception:
                    total = 0
                if total:
                    duration = float(total) / float(stream.average_rate)
            return {'readable': True, 'width': int(width), 'height': int(height),
                    'duration_seconds': round(duration, 3) if duration else None,
                    'duration_known': duration is not None,
                    'has_audio': any(stream.type == 'audio' for stream in container.streams),
                    'decoded_frames': frames}

    def probe(self, path):
        try:
            return self.prober(Path(path))
        except Exception as exc:
            return {'readable': False, 'error': str(exc)[:200]}

    def verify_output(self, path, params, probe=None, input_current=True,
                      workdir=None, tolerated=None):
        """核对产物：文件归属、非空、可解码、尺寸、时长与当前输入版本。"""
        value = validate_params(params)
        path = Path(path)
        info = dict(probe if probe is not None else self.probe(path))
        checks = {}
        reasons = []
        checks['owner'] = True
        if workdir is not None:
            try:
                checks['owner'] = path.resolve().is_relative_to(Path(workdir).resolve())
            except (OSError, ValueError):
                checks['owner'] = False
            if not checks['owner']:
                reasons.append('产物文件不在本任务工作目录内')
        checks['exists'] = path.is_file()
        checks['size'] = path.stat().st_size if checks['exists'] else 0
        checks['nonempty'] = checks['size'] > 0
        checks['readable'] = bool(info.get('readable'))
        checks['width'] = info.get('width')
        checks['height'] = info.get('height')
        checks['size_match'] = (checks['width'] == int(value['width'])
                                and checks['height'] == int(value['height']))
        expected = frames_duration(value['frames'])
        actual = info.get('duration_seconds')
        limit = float(tolerated if tolerated is not None
                      else self.config['duration_tolerance_seconds'])
        checks['duration'] = actual
        checks['duration_match'] = (actual is not None
                                    and abs(float(actual) - expected) <= limit)
        checks['input_current'] = bool(input_current)
        if not checks['exists']:
            reasons.append('没有生成产物文件')
        elif not checks['nonempty']:
            reasons.append('产物文件为空')
        elif not checks['readable']:
            reasons.append('产物无法解码：' + str(info.get('error') or '未知原因'))
        elif not checks['size_match']:
            reasons.append('产物尺寸为 %s×%s，与计划的 %d×%d 不符' % (
                checks['width'], checks['height'], value['width'], value['height']))
        elif not checks['duration_match']:
            reasons.append('产物时长为 %s 秒，与计划的 %.3f 秒不符' % (
                checks['duration'], expected))
        elif not checks['input_current']:
            reasons.append('产物对应的是旧输入版本，已归入历史')
        return {'ok': not reasons, 'checks': checks,
                'expected': {'frames': value['frames'], 'duration': expected,
                             'width': value['width'], 'height': value['height']},
                'reason': reasons[0] if reasons else ''}


def _number(value):
    # 冻结配方里 cfg 写作 1.0；保留一位小数对外仍是同一个数值。
    if isinstance(value, float):
        return ('%.1f' % value).rstrip('0').rstrip('.') + ('.0' if value.is_integer() else '')
    return str(value)
