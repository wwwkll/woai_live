"""本机控制服务的受控重启、进程身份核对、启动就绪与版本上报。

本脚本只操作本项目配置端口上的目标控制进程：先核对项目路径、虚拟环境解释器、
启动参数、父进程、控制锁和实际监听端口，再请求该进程正常退出并等待端口释放，
最后用同一配置启动新实例并限时核对 `/api/bootstrap`。禁止按进程名批量结束进程，
MCP 转发进程、工作台和其他 Python 进程一律只报告、不停止。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
CONTROL_LOCK = 'data/control.lock'
DEFAULT_CONFIG = 'config/config.local.json'
LOG_OUT = 'logs/backend.out.log'
LOG_ERR = 'logs/backend.err.log'
MCP_MODULES = ('backend.mcp_stdio', 'backend.drama.mcp_stdio')
SHELL_NAMES = {'cmd.exe', 'powershell.exe', 'pwsh.exe', 'windowsterminal.exe', 'wt.exe'}
SERVICE_NAME_FALLBACK = 'woai-control'
READY_POLL_SECONDS = 0.5
STOP_TIMEOUT_SECONDS = 30.0
START_TIMEOUT_SECONDS = 60.0
PROCESS_CREATION_TOLERANCE_SECONDS = 180.0

PROCESS_SCRIPT = r'''
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'SilentlyContinue'
Get-CimInstance Win32_Process | ForEach-Object {
  $created = $null
  if ($_.CreationDate -is [datetime]) {
    $created = [int64]((($_.CreationDate).ToUniversalTime() - [datetime]'1970-01-01T00:00:00Z').TotalSeconds)
  }
  [pscustomobject]@{
    pid = [int]$_.ProcessId
    ppid = [int]$_.ParentProcessId
    name = [string]$_.Name
    exe = [string]$_.ExecutablePath
    cmdline = [string]$_.CommandLine
    created_epoch = $created
  }
} | ConvertTo-Json -Compress -Depth 3
'''

PORTS_SCRIPT = r'''
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ErrorActionPreference = 'SilentlyContinue'
Get-NetTCPConnection -State Listen | ForEach-Object {
  [pscustomobject]@{ port = [int]$_.LocalPort; pid = [int]$_.OwningProcess }
} | ConvertTo-Json -Compress -Depth 2
'''


# ---------------------------------------------------------------- 通用小工具

def _ensure_project_path():
    root = str(PROJECT_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


def _backend_main():
    """按需导入后端主模块，避免脚本只做进程核对时加载整条业务依赖。"""
    _ensure_project_path()
    from backend import main as backend_main
    return backend_main


def _short_error(exc, limit=240):
    text = str(exc).strip().replace('\n', ' ')
    return text[:limit] if text else exc.__class__.__name__


def _same_path(left, right):
    if not left or not right:
        return False
    try:
        return os.path.normcase(os.path.realpath(str(left))) == os.path.normcase(os.path.realpath(str(right)))
    except OSError:
        return os.path.normcase(os.path.abspath(str(left))) == os.path.normcase(os.path.abspath(str(right)))


def project_file(relative):
    return PROJECT_ROOT / relative


def service_url(port, path='/api/bootstrap'):
    return f'http://127.0.0.1:{int(port)}{path}'


def public_bootstrap(payload):
    """去掉控制凭证后的 bootstrap 副本；报告与日志只用这个副本。"""
    if not isinstance(payload, dict):
        return {}
    return {key: value for key, value in payload.items() if key not in ('token',)}


def _tokens(cmdline):
    if not cmdline:
        return []
    import shlex
    try:
        raw = shlex.split(cmdline, posix=False)
    except ValueError:
        raw = cmdline.split()
    return [token.strip('"\'') for token in raw if token and token.strip('"\'')]


def _module_after_dash_m(tokens):
    for index, token in enumerate(tokens[:-1]):
        if token in ('-m', '--module'):
            return tokens[index + 1]
    return None


def _is_python_name(name):
    return bool(name) and name.lower().startswith('python')


# ---------------------------------------------------------------- 进程与端口识别

def _run_powershell(script, timeout=30):
    for name in ('pwsh', 'powershell'):
        executable = shutil.which(name)
        if executable:
            break
    else:
        raise RuntimeError('找不到 PowerShell，无法读取本机进程与端口信息')
    completed = subprocess.run([executable, '-NoProfile', '-NonInteractive', '-Command', script],
                               capture_output=True, text=True, encoding='utf-8', errors='replace',
                               timeout=timeout)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or '').strip().splitlines()
        raise RuntimeError(f'PowerShell 查询失败：{detail[0][:200] if detail else "未知错误"}')
    return completed.stdout or ''


def _json_rows(raw):
    if not raw or not raw.strip():
        return []
    data = json.loads(raw)
    if isinstance(data, dict):
        return [data]
    return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []


def process_table():
    """读取本机进程快照：进程号、父进程号、名称、可执行文件、命令行与创建时间。"""
    rows = _json_rows(_run_powershell(PROCESS_SCRIPT))
    processes = []
    for row in rows:
        try:
            pid = int(row.get('pid'))
        except (TypeError, ValueError):
            continue
        try:
            ppid = int(row.get('ppid'))
        except (TypeError, ValueError):
            ppid = None
        created = row.get('created_epoch')
        try:
            created_epoch = float(created) if created is not None else None
        except (TypeError, ValueError):
            created_epoch = None
        processes.append({'pid': pid, 'ppid': ppid, 'name': row.get('name') or '',
                          'exe': row.get('exe') or '', 'cmdline': row.get('cmdline') or '',
                          'created_epoch': created_epoch})
    return processes


def _parse_netstat(text):
    ports = {}
    for line in (text or '').splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != 'TCP' or parts[3].upper() != 'LISTENING':
            continue
        try:
            port = int(parts[1].rsplit(':', 1)[1])
            pid = int(parts[4])
        except (IndexError, ValueError):
            continue
        ports.setdefault(pid, set()).add(port)
    return ports


def listening_ports():
    """本机监听端口快照：进程号 → 端口集合。Get-NetTCPConnection 不可用时退回 netstat。"""
    try:
        rows = _json_rows(_run_powershell(PORTS_SCRIPT))
        ports = {}
        for row in rows:
            try:
                ports.setdefault(int(row.get('pid')), set()).add(int(row.get('port')))
            except (TypeError, ValueError):
                continue
        return ports
    except (RuntimeError, ValueError):
        try:
            completed = subprocess.run(['netstat', '-ano', '-p', 'tcp'], capture_output=True, text=True,
                                       timeout=20, encoding='utf-8', errors='replace')
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f'无法读取本机监听端口：{_short_error(exc)}') from exc
        return _parse_netstat(completed.stdout)


def find_process(processes, pid):
    for process in processes:
        if process.get('pid') == pid:
            return process
    return None


def pid_alive(pid):
    """只查询进程是否仍在运行，不发送任何信号，因此不会误杀目标。"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name != 'nt':
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    synchronize = 0x00100000
    wait_timeout = 0x00000102
    handle = ctypes.windll.kernel32.OpenProcess(synchronize, False, pid)
    if not handle:
        return False
    try:
        return ctypes.windll.kernel32.WaitForSingleObject(handle, 0) == wait_timeout
    finally:
        ctypes.windll.kernel32.CloseHandle(handle)


def port_listening(host, port, timeout=0.4):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _group_python_processes(processes, pids):
    """把同一启动链上的 Python 进程合并为一组（虚拟环境启动器与其实际解释器子进程）。"""
    by_pid = {process['pid']: process for process in processes}
    allowed = set(pids)
    groups = {}
    for pid in sorted(allowed):
        root = pid
        guard = set()
        while True:
            parent = by_pid.get(by_pid.get(root, {}).get('ppid'))
            if parent and parent.get('pid') in allowed and parent['pid'] not in guard:
                guard.add(parent['pid'])
                root = parent['pid']
            else:
                break
        groups.setdefault(root, []).append(by_pid[pid])
    return [sorted(group, key=lambda item: item.get('created_epoch') or 0) for _, group in sorted(groups.items())]


def _describe_process(process):
    if not process:
        return None
    return {'pid': process.get('pid'), 'ppid': process.get('ppid'), 'name': process.get('name') or '',
            'exe': process.get('exe') or '', 'cmdline': process.get('cmdline') or '',
            'created_epoch': process.get('created_epoch')}


def classify_processes(processes, ports, venv_python, service_port, project_root=PROJECT_ROOT):
    """区分虚拟环境启动进程、实际控制服务、MCP 转发进程与其他 Python；只报告，不结束任何进程。

    纯函数：只依据传入的进程与端口快照判断角色和冲突，便于隔离测试。
    虚拟环境（uv 等）的 python.exe 可能是启动器，真正监听端口的是它拉起的解释器子进程，
    因此按父子链把同一启动链合并为一个服务组，并以实际监听端口的进程作为目标。
    """
    by_pid = {process['pid']: process for process in processes}

    def in_project_venv_chain(process, depth=6):
        """沿父进程链确认进程由本项目虚拟环境启动（虚拟环境启动器可能再拉起解释器子进程）。"""
        current = process
        seen = 0
        while current and seen < depth:
            if _same_path(current.get('exe'), venv_python):
                return True
            current = by_pid.get(current.get('ppid'))
            seen += 1
        return False

    roles = {}
    for process in processes:
        tokens = _tokens(process.get('cmdline'))
        module = _module_after_dash_m(tokens)
        in_venv = _same_path(process.get('exe'), venv_python)
        name = (process.get('name') or '').lower()
        if module == 'backend' and '--check-only' not in tokens:
            roles[process['pid']] = 'control_python' if in_project_venv_chain(process) else 'other_python'
        elif module in MCP_MODULES:
            roles[process['pid']] = 'mcp_python' if in_project_venv_chain(process) else 'other_python'
        elif in_venv:
            roles[process['pid']] = 'project_python'
        elif _is_python_name(name):
            roles[process['pid']] = 'other_python'
        elif name in SHELL_NAMES:
            roles[process['pid']] = 'shell'
        else:
            roles[process['pid']] = 'other'

    control_pids = [pid for pid, role in roles.items() if role == 'control_python']
    mcp_pids = [pid for pid, role in roles.items() if role == 'mcp_python']
    control_groups = []
    for group in _group_python_processes(processes, control_pids):
        launcher = next((process for process in group if _same_path(process.get('exe'), venv_python)), None)
        listener = None
        if service_port:
            for process in group:
                if service_port in ports.get(process['pid'], set()):
                    listener = process
                    break
        worker = next((process for process in group if process is not launcher), None)
        worker = worker or launcher or group[0]
        control_groups.append({'processes': [_describe_process(item) for item in group],
                               'launcher': _describe_process(launcher),
                               'worker': _describe_process(worker),
                               'port_listener': _describe_process(listener),
                               'pids': [item['pid'] for item in group]})
    mcp_groups = [{'processes': [_describe_process(item) for item in group],
                   'pids': [item['pid'] for item in group]}
                  for group in _group_python_processes(processes, mcp_pids)]
    mcp_bridges = [item for group in mcp_groups for item in group['processes']]
    project_python = [process for process in processes if roles.get(process['pid']) == 'project_python']
    other_python = [process for process in processes if roles.get(process['pid']) == 'other_python']

    port_owner = None
    if service_port:
        for pid, owned in ports.items():
            if service_port in owned:
                port_owner = by_pid.get(pid) or {'pid': pid, 'name': '', 'exe': '', 'cmdline': ''}
                break

    conflicts = []
    target = None
    if len(control_groups) > 1:
        conflicts.append({'code': 'duplicate_control',
                          'message': '同时存在多个本项目控制服务启动链：' +
                                     '；'.join('、'.join(str(pid) for pid in group['pids'])
                                              for group in control_groups)})
    elif len(control_groups) == 1:
        group = control_groups[0]
        if service_port and group['port_listener'] is None:
            owned = sorted(port for pid in group['pids'] for port in ports.get(pid, set()))
            conflicts.append({'code': 'port_not_owned',
                              'message': f"识别到控制服务启动链（进程 {'、'.join(str(pid) for pid in group['pids'])}），"
                                         f"但未监听配置端口 {service_port}"
                                         f"（实际监听：{','.join(str(port) for port in owned) or '无'}）"})
        elif group['port_listener'] is not None:
            target = by_pid.get(group['port_listener']['pid'])
    if port_owner is not None and (target is None or port_owner.get('pid') != target.get('pid')):
        conflicts.append({'code': 'foreign_port_owner',
                          'message': f"配置端口 {service_port} 被非本项目控制服务的进程占用："
                                     f"{port_owner.get('pid')} {port_owner.get('name') or ''} "
                                     f"{port_owner.get('cmdline') or ''}".strip()})

    launchers = []
    for group in control_groups + mcp_groups:
        for pid in group['pids']:
            parent = by_pid.get(by_pid[pid].get('ppid'))
            if (parent and parent['pid'] not in [item['pid'] for item in launchers]
                    and roles.get(parent['pid']) == 'shell'):
                launchers.append(parent)
    notes = []
    if target is None and not control_groups:
        notes.append('未发现本项目控制服务进程')
    return {'target': target, 'control_groups': control_groups, 'mcp_groups': mcp_groups,
            'mcp_bridges': mcp_bridges, 'project_python': project_python,
            'other_python': other_python, 'launchers': launchers, 'port_owner': port_owner,
            'conflicts': conflicts, 'notes': notes}


def single_control_worker(classification):
    """在只识别到一条控制服务启动链时，取其中的实际解释器进程用于复用启动参数。"""
    groups = classification.get('control_groups') or []
    if len(groups) != 1:
        return None
    group = groups[0]
    return group.get('worker') or group.get('launcher')


def control_lock_state(path=None):
    """尝试短暂取得控制锁判断是否已被运行中的服务独占；取得后立即释放，不改变服务状态。"""
    lock_path = Path(path) if path else project_file(CONTROL_LOCK)
    state = {'path': str(lock_path), 'exists': lock_path.is_file(), 'held': None}
    if not state['exists']:
        return state
    try:
        handle = lock_path.open('a+b')
    except OSError:
        return state
    try:
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                state['held'] = True
            else:
                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
                state['held'] = False
        else:
            import fcntl
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                state['held'] = True
            else:
                try:
                    fcntl.flock(handle, fcntl.LOCK_UN)
                except OSError:
                    pass
                state['held'] = False
    finally:
        handle.close()
    return state


# ---------------------------------------------------------------- 启动与配置

def extract_launch_args(process):
    """从目标进程命令行还原 `-m backend` 之后的启动参数；出现未知参数时拒绝复用。"""
    tokens = _tokens(process.get('cmdline')) if process else []
    start = None
    for index, token in enumerate(tokens):
        if token in ('-m', '--module') and index + 1 < len(tokens) and tokens[index + 1] == 'backend':
            start = index + 2
            break
    if start is None:
        raise RuntimeError('目标进程不是以 -m backend 启动，无法安全复用启动参数')
    allowed = []
    unknown = []
    index = start
    while index < len(tokens):
        token = tokens[index]
        if token == '--simulation':
            allowed.append(token)
            index += 1
        elif token == '--config' and index + 1 < len(tokens):
            allowed.extend(['--config', tokens[index + 1]])
            index += 2
        elif token.startswith('--config=') and len(token) > len('--config='):
            allowed.extend(['--config', token.split('=', 1)[1]])
            index += 1
        else:
            unknown.append(token)
            index += 1
    if unknown:
        raise RuntimeError('目标进程带有无法安全复用的启动参数：' + ' '.join(unknown))
    return allowed


def load_launch_config(launch_args):
    """按启动参数读取并校验后端配置；不连接数据库、不启动服务。"""
    _ensure_project_path()
    from backend.config import load as load_backend_config
    args = list(launch_args)
    if '--simulation' in args:
        config = load_backend_config(development=True)
    elif '--config' in args:
        index = args.index('--config')
        if index + 1 >= len(args):
            raise ValueError('启动参数 --config 缺少配置文件路径')
        config = load_backend_config(args[index + 1])
    else:
        config = load_backend_config()
    return config


def resolve_launch_context(explicit_config, simulation, target):
    """确定本次启动参数与配置：显式参数优先，其次复用运行中实例，最后用本机默认配置。"""
    if simulation:
        return ['--simulation'], load_launch_config(['--simulation'])
    if explicit_config:
        return ['--config', explicit_config], load_launch_config(['--config', explicit_config])
    if target is not None:
        launch = extract_launch_args(target)
        return launch, load_launch_config(launch)
    if project_file(DEFAULT_CONFIG).is_file():
        return ['--config', DEFAULT_CONFIG], load_launch_config(['--config', DEFAULT_CONFIG])
    return ['--simulation'], load_launch_config(['--simulation'])


def local_version_report():
    """本地磁盘侧的版本汇总：服务未运行时也能说明后端构建、插件实际版本与来源、工作流版本。"""
    try:
        backend_main = _backend_main()
        report = backend_main.version_report()
    except Exception as exc:
        return {'error': f'无法读取本地版本信息：{_short_error(exc)}'}
    report['service'] = None
    return report


def plugin_version_compatible(value):
    try:
        report = _backend_main().plugin_version_compatible(value)
    except Exception:
        report = None
    return report


# ---------------------------------------------------------------- HTTP 只读核对

def fetch_bootstrap(port, timeout=3.0):
    request = urllib.request.Request(service_url(port), headers={'Accept': 'application/json'})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(512 * 1024)
            payload = json.loads(body.decode('utf-8'))
            return {'ok': True, 'status': getattr(response, 'status', 200), 'payload': payload}
    except urllib.error.HTTPError as exc:
        return {'ok': False, 'step': 'http', 'status': exc.code, 'error': f'HTTP {exc.code}'}
    except (urllib.error.URLError, OSError) as exc:
        return {'ok': False, 'step': 'connect', 'error': _short_error(exc)}
    except ValueError as exc:
        return {'ok': False, 'step': 'parse', 'error': f'响应不是有效 JSON：{_short_error(exc)}'}


def _expected_defaults():
    try:
        backend_main = _backend_main()
        return {'service_name': backend_main.SERVICE_NAME,
                'build_version': backend_main.BUILD_VERSION,
                'project_root': str(PROJECT_ROOT)}
    except Exception:
        return {'service_name': SERVICE_NAME_FALLBACK, 'build_version': None,
                'project_root': str(PROJECT_ROOT)}


def evaluate_bootstrap(payload, expected=None):
    """逐项核对 bootstrap 响应：服务标识、进程身份、就绪状态、加载版本与工作流版本。"""
    expected = dict(expected or {})
    defaults = _expected_defaults()
    expected.setdefault('service_name', defaults['service_name'])
    if 'build_version' not in expected:
        expected['build_version'] = defaults['build_version']
    if 'project_root' not in expected:
        expected['project_root'] = defaults['project_root']
    steps = []
    data = payload if isinstance(payload, dict) else None

    def add(name, ok, detail='', required=True, final=False):
        steps.append({'name': name, 'ok': bool(ok), 'detail': detail,
                      'required': bool(required), 'final': bool(final)})

    add('响应可解析', data is not None, '已取得 /api/bootstrap JSON 响应' if data is not None else '响应不是 JSON 对象')
    data = data or {}
    token = data.get('token')
    add('控制凭证可取得', isinstance(token, str) and bool(token.strip()), '响应包含本机控制凭证' if token else '响应缺少控制凭证')
    service = data.get('service') if isinstance(data.get('service'), dict) else {}
    has_identity = bool(service)
    add('服务标识', (not has_identity) or service.get('name') == expected['service_name'],
        f"服务标识 {service.get('name')}" if has_identity else '响应未提供服务标识（旧版本启动）',
        required=False, final=has_identity)
    if expected.get('require_identity'):
        add('服务标识存在', has_identity, '响应提供服务标识' if has_identity
            else '响应未提供服务标识（更新前的旧版本启动，需先人工停止）', final=True)
    if has_identity and expected.get('project_root'):
        matches = _same_path(service.get('project_root'), expected['project_root'])
        add('项目路径', matches, f"服务项目路径 {service.get('project_root')}", final=True)
    if expected.get('pid') is not None:
        pid_matches = service.get('pid') == expected['pid'] if has_identity else False
        add('进程身份', pid_matches, f"服务进程号 {service.get('pid')}，期望 {expected['pid']}",
            final=has_identity)
    if expected.get('instance'):
        instance_matches = service.get('instance') == expected['instance'] if has_identity else False
        add('实例身份', instance_matches, '服务实例标识一致' if instance_matches else '服务实例标识不一致', final=True)
    add('就绪状态', data.get('ready') is True,
        '服务已声明就绪' if data.get('ready') is True else f"当前就绪值 {data.get('ready')!r}",
        final=not isinstance(data.get('ready'), bool))
    build_version = data.get('build_version')
    expected_build = expected.get('build_version')
    version_ok = bool(build_version) and (not expected_build or build_version == expected_build)
    add('加载版本', version_ok,
        f"服务构建版本 {build_version}，本地代码版本 {expected_build or '未取到'}",
        final=not build_version)
    compat = data.get('plugin_compat') if isinstance(data.get('plugin_compat'), dict) else {}
    add('插件兼容范围', bool(compat.get('min_plugin_version')) and bool(compat.get('max_plugin_version')),
        f"兼容范围 {compat.get('min_plugin_version')}～{compat.get('max_plugin_version')}")
    plugin = data.get('plugin') if isinstance(data.get('plugin'), dict) else {}
    if plugin:
        source = plugin.get('version_source') or data.get('plugin_version_source')
        compatible = plugin.get('compatible')
        add('插件版本', bool(plugin.get('version')) and source in ('declared', 'loaded'),
            f"插件版本 {plugin.get('version')}（来源："
            f"{'实际加载/自报' if source == 'loaded' else '安装包声明' if source == 'declared' else '未标注'}；"
            f"兼容结论：{'兼容' if compatible else '不兼容' if compatible is False else '未知'}）",
            required=False)
    add('工作流版本', bool(data.get('workflow_version')) and bool(data.get('workflow_digest')),
        f"工作流 {data.get('workflow_version')} 指纹 {data.get('workflow_digest')}")
    started = data.get('started_at_epoch')
    add('启动时间', isinstance(started, (int, float)) and started > 0,
        f'服务启动时间 {data.get("started_at") or started}')
    if expected.get('process_creation_epoch') and isinstance(started, (int, float)):
        gap = abs(float(started) - float(expected['process_creation_epoch']))
        add('启动时间与进程一致', gap <= PROCESS_CREATION_TOLERANCE_SECONDS,
            f'相差 {gap:.1f} 秒（容差 {PROCESS_CREATION_TOLERANCE_SECONDS:.0f} 秒）', required=False)
    return steps


def readiness_report(port, expected=None, timeout=START_TIMEOUT_SECONDS, wait=True, include_token=False):
    """限时核对本机启动状态；就绪前按短间隔重试，身份冲突立即失败，不查业务库。

    include_token=True 时把控制凭证放在内部键 `_control_token` 供停止请求使用，
    调用方必须在使用后立即移除；默认报告与公开输出不含控制凭证。
    """
    deadline = time.monotonic() + max(1.0, float(timeout))
    last = None

    def wrap(report, payload):
        if include_token:
            token = payload.get('token') if isinstance(payload, dict) else None
            report['_control_token'] = token if isinstance(token, str) else None
        return report

    while True:
        fetched = fetch_bootstrap(port, timeout=3.0)
        if fetched['ok']:
            payload = fetched['payload']
            steps = evaluate_bootstrap(payload, expected)
            report = wrap({'ready': all(step['ok'] for step in steps if step['required']),
                           'steps': steps, 'bootstrap': public_bootstrap(payload),
                           'port': int(port),
                           'checked_at': datetime.now().astimezone().isoformat(timespec='seconds')}, payload)
            failures = [step for step in steps if step['required'] and not step['ok']]
            final_failure = next((step for step in failures if step['final']), None)
            if report['ready']:
                report['failure_step'] = None
                report['failure_reason'] = None
                return report
            report['failure_step'] = (final_failure or (failures[0] if failures else {})).get('name')
            report['failure_reason'] = (final_failure or (failures[0] if failures else {})).get('detail', '')
            if final_failure is not None or not wait:
                return report
            last = report
        else:
            last = wrap({'ready': False, 'steps': [], 'bootstrap': {}, 'port': int(port),
                         'failure_step': fetched.get('step'),
                         'failure_reason': fetched.get('error'),
                         'checked_at': datetime.now().astimezone().isoformat(timespec='seconds')}, None)
            if not wait:
                return last
        if time.monotonic() >= deadline:
            last = dict(last or {})
            last['ready'] = False
            last.setdefault('failure_step', 'ready')
            last.setdefault('failure_reason', '超时仍未就绪')
            last['timeout_seconds'] = float(timeout)
            return last
        time.sleep(READY_POLL_SECONDS)


# ---------------------------------------------------------------- 状态汇总

def _dispatch_judgement(ready, plugin_version, workflow_valid, version_source='declared'):
    """判断能否派工：兼容判断优先用插件实际加载/自报版本，只有取不到时才用安装包声明版本。"""
    source_label = '插件实际加载/自报版本' if version_source == 'loaded' else '插件包声明版本'
    reasons = []
    hints = []
    if not ready:
        reasons.append('服务未就绪或未运行')
        hints.append('先用 scripts/start.ps1 -Restart 完成受控重启并核对就绪')
    if not plugin_version:
        reasons.append('未取到插件版本（自报、实现文件与安装包声明均不可用），无法按兼容范围判断')
        hints.append('重新加载插件或重启宿主后新开对话再派工')
    else:
        compatible = plugin_version_compatible(plugin_version)
        if compatible is False:
            reasons.append(f'{source_label} {plugin_version} 不在兼容范围内')
            hints.append('重新加载插件或重启宿主后新开对话再派工')
        elif compatible is None:
            reasons.append(f'插件版本 {plugin_version} 无法识别，按不拦截处理')
    if workflow_valid is False:
        reasons.append('工作流配置无效，不能按当前工作流派工')
    if hints:
        reasons.append('处理建议：' + '；'.join(hints))
    return {'allowed': not reasons, 'reasons': reasons,
            'plugin_version': plugin_version, 'plugin_version_source': version_source,
            'note': '兼容判断优先用插件实际加载/自报版本，取不到时才退回安装包声明版本并标注来源；'
                    '后端只声明兼容范围，不读取宿主内模块版本'}


def collect_status(explicit_config=None, simulation=False, timeout=10.0):
    venv_python = str(project_file('.venv/Scripts/python.exe'))
    processes = process_table()
    ports = listening_ports()
    preliminary = classify_processes(processes, ports, venv_python, None)
    target = single_control_worker(preliminary)
    errors = []
    launch_args = None
    config = None
    try:
        launch_args, config = resolve_launch_context(explicit_config, simulation, target)
    except Exception as exc:
        errors.append(f'无法确定本机服务配置：{_short_error(exc)}')
    service_port = None
    if config is not None:
        try:
            service_port = int(config['app']['port'])
        except (KeyError, TypeError, ValueError):
            errors.append('配置缺少有效的 app.port')
    classification = classify_processes(processes, ports, venv_python, service_port)
    lock = control_lock_state()
    target = classification['target']
    group = None
    for candidate in classification['control_groups']:
        if target is not None and target['pid'] in candidate['pids']:
            group = candidate
            break
    versions = local_version_report()
    readiness = None
    if service_port:
        expected = {'pid': target['pid'] if target else None,
                    'project_root': str(PROJECT_ROOT),
                    'process_creation_epoch': target.get('created_epoch') if target else None,
                    'require_identity': bool(target)}
        readiness = readiness_report(service_port, expected, timeout=min(float(timeout), 15.0), wait=True)
    ready = bool(readiness and readiness.get('ready'))
    plugin = versions.get('plugin') or {}
    dispatch = _dispatch_judgement(ready, plugin.get('version'), versions.get('workflow_valid'),
                                   version_source=plugin.get('version_source'))
    warnings = []
    if classification['conflicts']:
        warnings.extend(conflict['message'] for conflict in classification['conflicts'])
    if errors:
        warnings.extend(errors)
    if lock.get('held') is True and target is None:
        warnings.append('控制锁仍被占用，但没有识别出本项目控制服务进程')
    if lock.get('held') is False and target is not None:
        warnings.append('已识别控制服务进程，但未取得控制锁，身份可能不是本项目实例')
    return {
        'ok': not classification['conflicts'] and not errors and (ready or target is None),
        'project_root': str(PROJECT_ROOT),
        'venv_python': venv_python,
        'config': {'launch_args': launch_args, 'port': service_port},
        'service': {
            'running': bool(target), 'pid': target['pid'] if target else None,
            'port': service_port, 'identity_verified': ready and bool(target),
            'process': ({'pid': target['pid'], 'ppid': target.get('ppid'), 'name': target.get('name'),
                         'exe': target.get('exe'), 'cmdline': target.get('cmdline'),
                         'created_epoch': target.get('created_epoch')} if target else None),
            'launchers': [{'pid': item['pid'], 'name': item.get('name'),
                           'cmdline': item.get('cmdline')} for item in classification['launchers']],
            'startup_chain': ({'launcher': group.get('launcher'), 'worker': group.get('worker'),
                               'port_listener': group.get('port_listener'),
                               'processes': group.get('processes')} if group else None),
        },
        'protected': {
            'mcp_bridges': [{'pid': item['pid'], 'cmdline': item.get('cmdline')}
                            for item in classification['mcp_bridges']],
            'project_python': [{'pid': item['pid'], 'cmdline': item.get('cmdline')}
                               for item in classification['project_python']],
            'other_python_count': len(classification['other_python']),
            'note': '这些进程只报告、不停止；更新只影响本项目目标控制服务',
        },
        'lock': lock,
        'versions': {
            'build': {'version': versions.get('build_version'), 'commit': versions.get('build_commit'),
                      'source': 'backend/main.py'},
            'plugin': {'package': plugin.get('package'),
                       'declared_version': plugin.get('declared_version'),
                       'declared_compatible': plugin.get('declared_compatible'),
                       'implementation_version': plugin.get('implementation_version'),
                       'reported_version': plugin.get('reported_version'),
                       'version': plugin.get('version'),
                       'version_source': plugin.get('version_source'),
                       'compatible': plugin.get('compatible'),
                       'declaration_matches_implementation': plugin.get('declaration_matches_implementation'),
                       'source': plugin.get('source'),
                       'implementation_source': plugin.get('implementation_source'),
                       'note': 'version 为兼容判断实际使用的版本：优先插件自报，其次实现文件版本常量，'
                               '再取不到才用安装包声明版本并由 version_source 标注；declared_version 只是安装包声明'},
            'plugin_compat': versions.get('plugin_compat'),
            'workflow': {'version': versions.get('workflow_version'),
                         'digest': versions.get('workflow_digest'),
                         'valid': versions.get('workflow_valid'),
                         'error': versions.get('workflow_error'),
                         'source': 'config/drama-pipeline.json'},
            'workflow_version': versions.get('workflow_version'),
            'workflow_digest': versions.get('workflow_digest'),
        },
        'readiness': readiness,
        'dispatch': dispatch,
        'conflicts': classification['conflicts'],
        'warnings': warnings,
        'errors': errors,
    }


# ---------------------------------------------------------------- 受控重启

def rotate_previous_logs():
    """启动新实例前保留上一实例的标准输出与错误日志，不覆盖旧文件。"""
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    rotated = []
    for relative in (LOG_OUT, LOG_ERR):
        path = project_file(relative)
        if not path.is_file():
            continue
        target = path.with_name(path.stem + '.' + stamp + path.suffix)
        counter = 1
        while target.exists():
            target = path.with_name(path.stem + '.' + stamp + '-' + str(counter) + path.suffix)
            counter += 1
        try:
            path.replace(target)
            rotated.append(str(target))
        except OSError as exc:
            raise RuntimeError(f'无法保留上一实例日志 {relative}：{_short_error(exc)}') from exc
    return rotated


def start_service(launch_args):
    """以指定启动参数拉起新实例；输出写入日志文件，子进程与当前脚本分离。"""
    venv_python = project_file('.venv/Scripts/python.exe')
    if not venv_python.is_file():
        raise RuntimeError('找不到 .venv/Scripts/python.exe，请先创建虚拟环境并安装依赖')
    project_file(LOG_OUT).parent.mkdir(parents=True, exist_ok=True)
    flags = 0
    if os.name == 'nt':
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    with open(project_file(LOG_OUT), 'w', encoding='utf-8') as out, \
            open(project_file(LOG_ERR), 'w', encoding='utf-8') as err:
        env = os.environ.copy()
        env.setdefault('PYTHONIOENCODING', 'utf-8')
        process = subprocess.Popen([str(venv_python), '-m', 'backend'] + list(launch_args),
                                   cwd=str(PROJECT_ROOT), stdin=subprocess.DEVNULL,
                                   stdout=out, stderr=err, creationflags=flags, env=env)
    return process


def _log_tail(relative, lines=12):
    path = project_file(relative)
    if not path.is_file():
        return None
    try:
        content = path.read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return None
    return '\n'.join(content[-lines:])[-2000:] if content else None


def verify_started_instance(launcher_pid, service_pid, port, processes=None, ports=None):
    """核对新实例：bootstrap 报告的进程确实由本次启动器拉起，并实际监听配置端口。"""
    result = {'ok': False, 'launcher_pid': launcher_pid, 'service_pid': service_pid,
              'port': int(port), 'reason': None}
    if not service_pid:
        result['reason'] = '新实例未报告服务进程号，无法确认启动结果'
        return result
    table = processes if processes is not None else process_table()
    by_pid = {process['pid']: process for process in table}
    if service_pid not in by_pid:
        result['reason'] = f'未在进程列表中找到 bootstrap 报告的服务进程 {service_pid}'
        return result
    descendants = set()
    frontier = {launcher_pid}
    while frontier:
        current = frontier.pop()
        for process in table:
            if process.get('ppid') == current and process['pid'] not in descendants:
                descendants.add(process['pid'])
                frontier.add(process['pid'])
    if service_pid != launcher_pid and service_pid not in descendants:
        result['reason'] = f'服务进程 {service_pid} 不是本次启动器 {launcher_pid} 的启动链'
        return result
    ports = ports if ports is not None else listening_ports()
    owned = ports.get(service_pid, set())
    result['listening_ports'] = sorted(owned)
    if int(port) not in owned:
        result['reason'] = f'服务进程 {service_pid} 未监听配置端口 {port}'
        return result
    creation = by_pid[service_pid].get('created_epoch')
    if creation:
        result['started_after_launch'] = True
    result['ok'] = True
    return result


def stop_service(port, token, pid):
    """请求目标实例正常停止，并等待进程退出且端口释放；超时不强杀，交由人工处理。"""
    request = urllib.request.Request(service_url(port, '/api/control/shutdown'), data=b'',
                                     method='POST', headers={'x-control-token': token})
    try:
        with urllib.request.urlopen(request, timeout=5.0) as response:
            response.read(64 * 1024)
    except urllib.error.HTTPError as exc:
        detail = ''
        try:
            detail = exc.read(1024).decode('utf-8', 'replace')
        except OSError:
            detail = ''
        raise RuntimeError(f'受控停止被拒绝（HTTP {exc.code}）{detail[:200]}') from exc
    except (urllib.error.URLError, OSError) as exc:
        raise RuntimeError(f'无法发出受控停止请求：{_short_error(exc)}') from exc
    deadline = time.monotonic() + STOP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if not pid_alive(pid) and not port_listening('127.0.0.1', port):
            return {'stopped': True, 'pid': pid, 'port_released': True}
        time.sleep(READY_POLL_SECONDS)
    return {'stopped': not pid_alive(pid), 'port_released': not port_listening('127.0.0.1', port),
            'pid': pid, 'timeout_seconds': STOP_TIMEOUT_SECONDS}


def restart(explicit_config=None, simulation=False, check_only=False,
            timeout=START_TIMEOUT_SECONDS):
    """受控重启：核对身份 → 正常停止 → 确认端口释放 → 保留旧日志 → 启动 → 限时就绪核对。"""
    steps = []

    def record(name, ok, detail=''):
        steps.append({'name': name, 'ok': bool(ok), 'detail': detail})

    report = {'ok': False, 'check_only': bool(check_only), 'steps': steps,
              'project_root': str(PROJECT_ROOT), 'log_paths': {'stdout': str(project_file(LOG_OUT)),
                                                               'stderr': str(project_file(LOG_ERR))}}
    venv_python = str(project_file('.venv/Scripts/python.exe'))
    if not project_file('.venv/Scripts/python.exe').is_file():
        record('项目与虚拟环境', False, '找不到 .venv/Scripts/python.exe')
        report['failure_step'] = '项目与虚拟环境'
        report['failure_reason'] = '找不到 .venv/Scripts/python.exe'
        return report
    record('项目与虚拟环境', True, f'项目 {PROJECT_ROOT}；虚拟环境 .venv')
    if not _same_path(sys.executable, venv_python):
        record('脚本解释器', True, f'当前脚本解释器 {sys.executable}，将使用 {venv_python} 启动服务')
    else:
        record('脚本解释器', True, '使用项目虚拟环境运行')

    processes = process_table()
    ports = listening_ports()
    preliminary = classify_processes(processes, ports, venv_python, None)
    target = single_control_worker(preliminary)
    launch_args, config = None, None
    try:
        launch_args, config = resolve_launch_context(explicit_config, simulation, target)
        record('启动参数', True, f'{" ".join(launch_args) or "无附加参数"}（配置文件按该参数加载）')
    except Exception as exc:
        record('启动参数', False, _short_error(exc))
        report['failure_step'] = '启动参数'
        report['failure_reason'] = _short_error(exc)
        return report
    port = int(config['app']['port'])
    report['launch_args'] = launch_args
    report['port'] = port
    classification = classify_processes(processes, ports, venv_python, port)
    target = classification['target']
    group = None
    for candidate in classification['control_groups']:
        if target is not None and target['pid'] in candidate['pids']:
            group = candidate
            break
    report['service'] = {
        'running': bool(target), 'pid': target['pid'] if target else None, 'port': port,
        'process': ({'pid': target['pid'], 'ppid': target.get('ppid'), 'name': target.get('name'),
                     'exe': target.get('exe'), 'cmdline': target.get('cmdline'),
                     'created_epoch': target.get('created_epoch')} if target else None),
        'launchers': [{'pid': item['pid'], 'name': item.get('name'), 'cmdline': item.get('cmdline')}
                      for item in classification['launchers']],
        'startup_chain': ({'launcher': group.get('launcher'), 'worker': group.get('worker'),
                           'port_listener': group.get('port_listener')} if group else None),
        'protected': {'mcp_bridges': [{'pid': item['pid'], 'cmdline': item.get('cmdline')}
                                      for item in classification['mcp_bridges']],
                      'other_python_count': len(classification['other_python'])},
    }
    if classification['conflicts']:
        detail = '；'.join(item['message'] for item in classification['conflicts'])
        record('身份核对', False, detail)
        report['failure_step'] = '身份核对'
        report['failure_reason'] = detail
        report['conflicts'] = classification['conflicts']
        return report
    record('身份核对', True, f'控制服务进程 {target["pid"]}，端口 {port}'
          if target else f'未发现运行中的控制服务，将在端口 {port} 启动新实例')

    lock = control_lock_state()
    report['lock'] = lock
    if lock.get('held') is True and target is None:
        detail = '控制锁仍被占用，但未识别出本项目控制服务进程；请核对占用进程后再操作'
        record('控制锁', False, detail)
        report['failure_step'] = '控制锁'
        report['failure_reason'] = detail
        return report
    if lock.get('held') is False and target is not None:
        detail = '已识别控制服务进程，但控制锁未被占用，身份可能不是本项目实例；停止可能影响其他服务'
        record('控制锁', False, detail)
        report['failure_step'] = '控制锁'
        report['failure_reason'] = detail
        return report
    record('控制锁', True, '控制锁由目标服务独占' if target else '当前没有控制服务占用控制锁')

    versions = local_version_report()
    report['versions'] = {
        'build': {'version': versions.get('build_version'), 'commit': versions.get('build_commit')},
        'plugin': versions.get('plugin'),
        'plugin_compat': versions.get('plugin_compat'),
        'workflow': {'version': versions.get('workflow_version'),
                     'digest': versions.get('workflow_digest'),
                     'valid': versions.get('workflow_valid')},
    }
    record('本地版本', bool(versions.get('build_version')), f'后端构建版本 {versions.get("build_version")}')

    control_token = None
    if target is not None:
        current = readiness_report(port, {'pid': target['pid'], 'project_root': str(PROJECT_ROOT),
                                          'process_creation_epoch': target.get('created_epoch'),
                                          'require_identity': True}, timeout=min(15.0, timeout), wait=False,
                                   include_token=True)
        control_token = current.pop('_control_token', None)
        report['current_readiness'] = current
        if not current.get('ready'):
            bootstrap = current.get('bootstrap') or {}
            if not bootstrap.get('build_version') or not bootstrap.get('ready'):
                detail = ('运行中的实例是更新前的旧版本，未提供受控停止与就绪字段；'
                          '请先在原终端停止该服务，再运行本脚本或 scripts/start.ps1 -Restart')
            else:
                detail = f'运行中的服务未通过就绪核对：{current.get("failure_step")}（{current.get("failure_reason")}）'
            record('停止前核对', False, detail)
            report['failure_step'] = '停止前核对'
            report['failure_reason'] = detail
            return report
        record('停止前核对', True, '运行中的服务响应对应目标进程，且版本与工作流已加载')

    if check_only:
        record('受控重启', True, '仅核对：未停止、未启动任何服务')
        report['ok'] = True
        return report

    if target is not None:
        # 控制凭证只在本进程内存中使用一次，不进入报告、日志或异常信息。
        if not control_token:
            detail = '无法取得本机控制凭证，不能安全发出受控停止请求'
            record('正常停止', False, detail)
            report['failure_step'] = '正常停止'
            report['failure_reason'] = detail
            return report
        try:
            stopped = stop_service(port, control_token, target['pid'])
        except Exception as exc:
            detail = _short_error(exc)
            record('正常停止', False, detail)
            report['failure_step'] = '正常停止'
            report['failure_reason'] = detail
            return report
        finally:
            control_token = None
        record('正常停止', stopped['stopped'], f'目标进程 {target["pid"]} 已退出' if stopped['stopped']
               else f'目标进程在 {STOP_TIMEOUT_SECONDS:.0f} 秒内未退出')
        if not stopped['stopped'] or not stopped['port_released']:
            detail = '停止超时；未按进程名强制结束，请人工确认后重试'
            record('端口释放', False, detail)
            report['failure_step'] = '端口释放'
            report['failure_reason'] = detail
            return report
        record('端口释放', True, f'端口 {port} 已释放')
    else:
        record('正常停止', True, '没有运行中的目标服务，跳过停止')
        record('端口释放', True, f'端口 {port} 当前未监听')

    try:
        rotated = rotate_previous_logs()
        record('保留上一实例日志', True,
               '、'.join(Path(item).name for item in rotated) if rotated else '没有可保留的旧日志文件')
    except Exception as exc:
        record('保留上一实例日志', False, _short_error(exc))
        report['failure_step'] = '保留上一实例日志'
        report['failure_reason'] = _short_error(exc)
        return report

    try:
        process = start_service(launch_args)
    except Exception as exc:
        detail = _short_error(exc)
        record('启动新实例', False, detail)
        report['failure_step'] = '启动新实例'
        report['failure_reason'] = detail
        return report
    report['new_pid'] = process.pid
    record('启动新实例', True, f'启动器进程 {process.pid}，标准输出 {LOG_OUT}，错误输出 {LOG_ERR}')

    # 启动器可能再拉起实际解释器子进程，因此先核对响应与版本，再用 bootstrap 报告的进程号核对启动链。
    readiness = readiness_report(port, {'project_root': str(PROJECT_ROOT),
                                        'build_version': versions.get('build_version')},
                                 timeout=timeout, wait=True)
    report['readiness'] = readiness
    if not readiness.get('ready'):
        detail = f'失败步骤：{readiness.get("failure_step")}；{readiness.get("failure_reason")}'
        record('启动后就绪核对', False, detail)
        report['failure_step'] = '启动后就绪核对'
        report['failure_reason'] = detail
        report['log_tail'] = {'stdout': _log_tail(LOG_OUT), 'stderr': _log_tail(LOG_ERR)}
        return report
    bootstrap = readiness.get('bootstrap') or {}
    service_pid = (bootstrap.get('service') or {}).get('pid')
    identity = verify_started_instance(process.pid, service_pid, port)
    report['startup_identity'] = identity
    if not identity.get('ok'):
        detail = f"失败步骤：启动身份核对；{identity.get('reason')}"
        record('启动身份核对', False, detail)
        report['failure_step'] = '启动身份核对'
        report['failure_reason'] = detail
        report['log_tail'] = {'stdout': _log_tail(LOG_OUT), 'stderr': _log_tail(LOG_ERR)}
        return report
    record('启动身份核对', True, f"服务进程 {service_pid} 由本次启动器 {process.pid} 拉起，"
                             f"监听端口 {port}")
    started = bootstrap.get('started_at_epoch')
    creation = (find_process(process_table(), service_pid) or {}).get('created_epoch')
    if isinstance(started, (int, float)) and creation:
        gap = abs(float(started) - float(creation))
        record('启动时间核对', gap <= PROCESS_CREATION_TOLERANCE_SECONDS,
               f'服务启动时间与进程创建时间相差 {gap:.1f} 秒，容差 {PROCESS_CREATION_TOLERANCE_SECONDS:.0f} 秒')
        if gap > PROCESS_CREATION_TOLERANCE_SECONDS:
            report['failure_step'] = '启动时间核对'
            report['failure_reason'] = '服务报告的启动时间与进程创建时间不一致'
            return report
    record('启动后就绪核对', True, f'端口 {port} 就绪；服务构建版本 {bootstrap.get("build_version")}，'
                             f'工作流 {bootstrap.get("workflow_version")}')
    report['ok'] = True
    return report


# ---------------------------------------------------------------- 输出

def _format_check(step):
    mark = '通过' if step.get('ok') else '失败'
    detail = step.get('detail') or ''
    return f"[{mark}] {step.get('name')}：{detail}" if detail else f"[{mark}] {step.get('name')}"


def format_status(status):
    lines = ['本机控制服务状态']
    service = status.get('service') or {}
    if service.get('running'):
        lines.append(f"- 运行中：进程 {service.get('pid')}，端口 {service.get('port')}，"
                     f"身份核对{'通过' if service.get('identity_verified') else '未通过'}")
    else:
        lines.append(f"- 未运行：配置端口 {service.get('port')} 未发现本项目控制服务")
    lines.append(f"- 项目路径：{status.get('project_root')}")
    launchers = service.get('launchers') or []
    if launchers:
        lines.append('- 启动外壳：' + '、'.join(f"{item.get('pid')} {item.get('name')}" for item in launchers))
    chain = service.get('startup_chain') or {}
    if chain.get('launcher') or chain.get('worker'):
        launcher = chain.get('launcher') or {}
        worker = chain.get('worker') or {}
        lines.append(f"- 虚拟环境启动进程：{launcher.get('pid') or '无'}；"
                     f"实际控制服务进程：{worker.get('pid') or service.get('pid')}")
    protected = status.get('protected') or {}
    lines.append(f"- 未触碰的进程：MCP 转发 {len(protected.get('mcp_bridges') or [])} 个、"
                 f"本项目其他 Python {len(protected.get('project_python') or [])} 个、"
                 f"其他 Python {protected.get('other_python_count', 0)} 个")
    lock = status.get('lock') or {}
    lines.append(f"- 控制锁：{'被占用' if lock.get('held') else '未占用' if lock.get('held') is False else '未知'}")
    versions = status.get('versions') or {}
    build = versions.get('build') or {}
    lines.append(f"- 后端构建版本：{build.get('version')}" + (f"（{build.get('commit')}）" if build.get('commit') else ''))
    plugin = versions.get('plugin') or {}
    source = plugin.get('version_source')
    source_label = '实际加载/自报' if source == 'loaded' else '安装包声明' if source == 'declared' else '未标注'
    resolved_compatible = plugin.get('compatible')
    lines.append(f"- 插件版本（兼容判断口径）：{plugin.get('version') or '未取到'}"
                 f"（来源：{source_label}；兼容结论："
                 f"{'兼容' if resolved_compatible else '不兼容' if resolved_compatible is False else '未知'}）")
    declared = plugin.get('declared_version') or '未取到'
    declared_compatible = plugin.get('declared_compatible')
    matches = plugin.get('declaration_matches_implementation')
    match_note = '' if matches is None else '；与实现版本一致' if matches else '；与实现版本不一致'
    lines.append(f"- 插件安装包声明版本：{declared}"
                 f"（声明口径兼容结论："
                 f"{'兼容' if declared_compatible else '不兼容' if declared_compatible is False else '未知'}{match_note}）")
    compat = versions.get('plugin_compat') or {}
    lines.append(f"- 插件兼容范围：{compat.get('min_plugin_version')}～{compat.get('max_plugin_version')}，"
                 f"主版本 {compat.get('compatible_major')}")
    workflow = versions.get('workflow') or {}
    lines.append(f"- 工作流版本：{workflow.get('version') or '未取到'}；校验值：{workflow.get('digest') or '未取到'}")
    readiness = status.get('readiness')
    if readiness is not None:
        for step in readiness.get('steps') or []:
            lines.append('  ' + _format_check(step))
        if not readiness.get('steps'):
            lines.append(f"  就绪核对：{readiness.get('failure_step')}（{readiness.get('failure_reason')}）")
    dispatch = status.get('dispatch') or {}
    lines.append(f"- 能否派工：{'可以' if dispatch.get('allowed') else '不可以'}"
                 + ('' if dispatch.get('allowed') else '（' + '；'.join(dispatch.get('reasons') or []) + '）'))
    for warning in status.get('warnings') or []:
        lines.append(f"- 注意：{warning}")
    return '\n'.join(lines)


def format_restart(report):
    lines = ['受控重启' + ('（仅核对，不执行停启）' if report.get('check_only') else '')]
    for step in report.get('steps') or []:
        lines.append('  ' + _format_check(step))
    if report.get('ok'):
        lines.append('结论：' + ('核对通过，未改变服务状态' if report.get('check_only') else '重启完成，服务已就绪'))
    else:
        lines.append(f"结论：失败，步骤「{report.get('failure_step')}」；{report.get('failure_reason')}")
        lines.append(f"日志位置：标准输出 {report.get('log_paths', {}).get('stdout')}；"
                     f"错误输出 {report.get('log_paths', {}).get('stderr')}")
        tail = report.get('log_tail') or {}
        for name, content in tail.items():
            if content:
                lines.append(f"--- {name} 末尾 ---")
                lines.append(content)
    return '\n'.join(lines)


def _add_common_arguments(parser):
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--config', help='控制服务配置文件路径；省略时复用运行中实例的启动参数')
    group.add_argument('--simulation', action='store_true', help='以模拟模式运行（使用项目模拟数据库）')
    parser.add_argument('--json', action='store_true', dest='as_json', help='输出机器可读 JSON')
    parser.add_argument('--timeout', type=float, default=START_TIMEOUT_SECONDS,
                        help='启动后就绪核对超时秒数，默认 60')


def main(argv=None):
    parser = argparse.ArgumentParser(description='本机控制服务受控重启与版本核对；不按进程名批量结束进程')
    subparsers = parser.add_subparsers(dest='command', required=True)
    status_parser = subparsers.add_parser('status', aliases=['check'], help='只读查看服务状态、就绪情况与版本')
    _add_common_arguments(status_parser)
    restart_parser = subparsers.add_parser('restart', help='受控停止并启动新实例，最后核对启动就绪')
    _add_common_arguments(restart_parser)
    restart_parser.add_argument('--check-only', action='store_true',
                                help='只核对身份、配置、控制锁、当前就绪与版本，不停止也不启动')
    args = parser.parse_args(argv)
    if args.command in ('status', 'check'):
        status = collect_status(args.config, args.simulation, timeout=args.timeout)
        if args.as_json:
            print(json.dumps(status, ensure_ascii=False, indent=2))
        else:
            print(format_status(status))
        return 0 if status.get('ok') else 1
    report = restart(args.config, args.simulation, check_only=args.check_only, timeout=args.timeout)
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_restart(report))
    return 0 if report.get('ok') else 1


if __name__ == '__main__':
    raise SystemExit(main())
