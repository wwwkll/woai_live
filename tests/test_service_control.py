"""控制服务受控重启前置能力：进程识别、就绪核对、版本字段与受控停止。

隔离原则与 tests/test_core.py 的 client fixture 一致：使用临时 SQLite、临时媒体与日志目录，
不连接真实数据库、不启动真实模型、不触碰正在运行的本机服务。
"""
import gc
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.config import load, ROOT
from backend.database import Base
from backend.main import BUILD_VERSION, SERVICE_NAME, create_app

MODULE_PATH = ROOT / 'scripts' / 'service_control.py'
_SPEC = importlib.util.spec_from_file_location('woai_service_control', MODULE_PATH)
service_control = importlib.util.module_from_spec(_SPEC)
sys.modules.setdefault('woai_service_control', service_control)
_SPEC.loader.exec_module(service_control)

VENV_PYTHON = r'C:\woai_live\.venv\Scripts\python.exe'
BASE_PYTHON = r'C:\Python312\python.exe'
SHELL_CMD = r'C:\Windows\System32\cmd.exe'


@pytest.fixture
def client(tmp_path):
    config = load(development=True)
    file = tmp_path / ('test-' + uuid.uuid4().hex + '.sqlite3')
    config['database']['path'] = str(file)
    config['storage']['local_root'] = str(tmp_path / 'objects')
    config['logging']['root'] = str(tmp_path / 'logs')
    config['cache']['root'] = str(tmp_path / 'cache')
    app = create_app(config, background=False)
    service = app.state.service
    from backend.credentials import Vault
    service.vault = Vault(tmp_path / 'credentials')
    Base.metadata.create_all(service.db.engine)
    with TestClient(app) as test_client:
        test_client.headers['x-control-token'] = app.state.token
        test_client.service = service
        yield test_client
    gc.collect()
    service.db.engine.dispose()
    file.unlink(missing_ok=True)


def _process(pid, ppid, name, exe, cmdline, created=1.0):
    return {'pid': pid, 'ppid': ppid, 'name': name, 'exe': exe, 'cmdline': cmdline,
            'created_epoch': created}


def _control_tree():
    """真实环境中的典型结构：命令外壳 → 虚拟环境启动器 → 实际解释器（监听端口）。"""
    return [
        _process(90, 1, 'explorer.exe', r'C:\Windows\explorer.exe', 'explorer.exe', 0.5),
        _process(100, 90, 'cmd.exe', SHELL_CMD,
                 'cmd /k ".venv\\Scripts\\python.exe -m backend --config config\\config.local.json"', 1.0),
        _process(101, 100, 'python.exe', VENV_PYTHON,
                 '.venv\\Scripts\\python.exe -m backend --config config\\config.local.json', 2.0),
        _process(102, 101, 'python.exe', BASE_PYTHON,
                 '"C:\\Python312\\python.exe" -m backend --config config\\config.local.json', 2.1),
        _process(201, 200, 'python.exe', VENV_PYTHON,
                 '.venv\\Scripts\\python.exe -m backend.drama.mcp_stdio --config config/config.local.json', 3.0),
        _process(202, 201, 'python.exe', BASE_PYTHON,
                 '"C:\\Python312\\python.exe" -m backend.drama.mcp_stdio --config config/config.local.json', 3.1),
        _process(205, 202, 'python.exe', BASE_PYTHON, '"C:\\Python312\\python.exe" -c "workbench helper"', 3.2),
        _process(300, 1, 'python.exe', BASE_PYTHON,
                 '"C:\\Python312\\python.exe" -m backend --config config\\config.local.json', 4.0),
    ]


def test_process_classification_separates_launcher_worker_and_mcp_bridge():
    processes = _control_tree()
    ports = {102: {8765}, 202: set()}
    result = service_control.classify_processes(processes, ports, VENV_PYTHON, 8765)
    assert result['conflicts'] == []
    assert result['target']['pid'] == 102
    assert len(result['control_groups']) == 1
    group = result['control_groups'][0]
    assert group['launcher']['pid'] == 101
    assert group['worker']['pid'] == 102
    assert group['port_listener']['pid'] == 102
    assert [item['pid'] for item in result['mcp_bridges']] == [201, 202]
    assert result['launchers'][0]['pid'] == 100
    # 其他项目或全局解释器运行的后端/辅助进程不属于本项目，只报告不触碰
    assert sorted(item['pid'] for item in result['other_python']) == [205, 300]
    assert [item['pid'] for item in result['project_python']] == []


def test_process_classification_reports_foreign_port_owner():
    processes = _control_tree()
    ports = {999: {8765}}
    result = service_control.classify_processes(processes, ports, VENV_PYTHON, 8765)
    assert result['target'] is None
    codes = [item['code'] for item in result['conflicts']]
    assert 'foreign_port_owner' in codes
    assert 'port_not_owned' in codes


def test_process_classification_reports_duplicate_control_chains():
    processes = _control_tree()
    processes.append(_process(401, 400, 'python.exe', VENV_PYTHON,
                              '.venv\\Scripts\\python.exe -m backend --config config\\config.local.json', 5.0))
    ports = {102: {8765}, 401: set()}
    result = service_control.classify_processes(processes, ports, VENV_PYTHON, 8765)
    assert len(result['control_groups']) == 2
    assert any(item['code'] == 'duplicate_control' for item in result['conflicts'])
    assert result['target'] is None


def test_process_classification_ignores_backend_started_outside_project_venv():
    processes = [_process(300, 1, 'python.exe', BASE_PYTHON,
                          '"C:\\Python312\\python.exe" -m backend --config config\\config.local.json', 4.0)]
    result = service_control.classify_processes(processes, {300: {8765}}, VENV_PYTHON, 8765)
    assert result['control_groups'] == []
    assert result['target'] is None
    assert [item['pid'] for item in result['other_python']] == [300]


def test_extract_launch_args_only_reuses_known_flags():
    config_process = {'cmdline': '.venv\\Scripts\\python.exe -m backend --config config\\config.local.json'}
    assert service_control.extract_launch_args(config_process) == ['--config', 'config\\config.local.json']
    simulation_process = {'cmdline': '.venv\\Scripts\\python.exe -m backend --simulation'}
    assert service_control.extract_launch_args(simulation_process) == ['--simulation']
    with pytest.raises(RuntimeError):
        service_control.extract_launch_args({'cmdline': '.venv\\Scripts\\python.exe -m backend --unknown'})
    with pytest.raises(RuntimeError):
        service_control.extract_launch_args({'cmdline': 'python.exe scripts/service_control.py status'})


def test_plugin_version_compatible_range():
    assert service_control.plugin_version_compatible('1.0.0') is True
    assert service_control.plugin_version_compatible('1.42.7') is True
    assert service_control.plugin_version_compatible('1.99.99') is True
    assert service_control.plugin_version_compatible('2.0.0') is False
    assert service_control.plugin_version_compatible('0.9.9') is False
    assert service_control.plugin_version_compatible('') is None
    assert service_control.plugin_version_compatible('abc') is None
    assert service_control.plugin_version_compatible(None) is None


def _plugin_implementation_version():
    """直接从插件实现脚本读取它派工时自报的版本，作为版本单一来源的核对基准。"""
    text = (ROOT / 'scripts' / 'drama-pipeline-harness.mjs').read_text(encoding='utf-8')
    match = re.search(r"""export\s+const\s+version\s*=\s*['"]([^'"]+)['"]""", text)
    assert match, '插件实现脚本缺少导出的版本常量'
    return match.group(1).strip()


def test_plugin_declaration_matches_implementation_version():
    """安装包声明版本必须与插件实现脚本自报版本一致，否则兼容判断会拿声明版本误判。"""
    declared = json.loads((ROOT / 'scripts' / 'drama-pipeline-plugin' / 'package.json')
                          .read_text(encoding='utf-8'))['version']
    assert declared == _plugin_implementation_version()


def test_local_version_report_reads_existing_sources():
    report = service_control.local_version_report()
    assert report['build_version'] == BUILD_VERSION
    compat = report['plugin_compat']
    assert compat['min_plugin_version'] and compat['max_plugin_version']
    assert compat['max_is_inclusive'] is True
    assert compat['version_source'] == 'loaded'
    plugin = report['plugin']
    package_file = ROOT / plugin['source']
    assert package_file.is_file()
    declared = json.loads(package_file.read_text(encoding='utf-8'))['version']
    assert plugin['declared_version'] == declared
    # 兼容判断用实际实现版本，不用安装包声明版本。
    assert plugin['implementation_version'] == _plugin_implementation_version()
    assert plugin['version'] == plugin['implementation_version']
    assert plugin['version_source'] == 'loaded'
    assert plugin['declaration_matches_implementation'] is True
    assert plugin['compatible'] is True
    assert plugin['declared_compatible'] is True
    assert report['plugin_version'] == plugin['version']
    assert report['plugin_version_source'] == 'loaded'
    workflow_file = json.loads((ROOT / 'config' / 'drama-pipeline.json').read_text(encoding='utf-8'))
    assert report['workflow_version'] == workflow_file['version']
    assert report['workflow_valid'] is True
    digest = report['workflow_digest']
    assert isinstance(digest, str) and len(digest) == 64
    int(digest, 16)


def test_public_bootstrap_never_keeps_control_token():
    payload = {'token': 'secret-token', 'ready': True, 'service': {'pid': 1}}
    public = service_control.public_bootstrap(payload)
    assert 'token' not in public
    assert 'secret-token' not in json.dumps(public, ensure_ascii=False)


def _bootstrap_payload(token='secret-token', pid=None, ready=True, with_service=True):
    payload = {'token': token, 'simulation': True, 'version': BUILD_VERSION, 'warning': '',
               'runtime_error': None, 'build_version': BUILD_VERSION, 'build_commit': 'abc123',
               'started_at': '2026-12-12T23:00:00+08:00', 'started_at_epoch': time.time(),
               'ready': ready,
               'plugin': {'package': '@local/woai-drama-pipeline', 'declared_version': '1.6.2',
                          'implementation_version': '1.6.2', 'reported_version': None,
                          'version': '1.6.2', 'version_source': 'loaded',
                          'compatible': True, 'declared_compatible': True},
               'plugin_version': '1.6.2', 'plugin_version_source': 'loaded',
               'plugin_compat': {'min_plugin_version': '1.0.0', 'max_plugin_version': '1.99.99',
                                 'max_is_inclusive': True, 'compatible_major': '1', 'rule': '规则',
                                 'version': '1.6.2', 'version_source': 'loaded', 'compatible': True},
               'workflow_version': '1.6.2', 'workflow_digest': 'a' * 64,
               'workflow_valid': True, 'workflow_error': None}
    if with_service:
        payload['service'] = {'name': SERVICE_NAME, 'instance': uuid.uuid4().hex,
                              'pid': os.getpid() if pid is None else pid,
                              'project_root': str(ROOT), 'host': '127.0.0.1', 'port': 8765,
                              'mode': 'simulation'}
    return payload


def test_evaluate_bootstrap_reports_plugin_version_source():
    steps = service_control.evaluate_bootstrap(_bootstrap_payload(), {
        'pid': os.getpid(), 'project_root': str(ROOT), 'build_version': BUILD_VERSION,
        'process_creation_epoch': time.time() - 5, 'require_identity': True})
    by_name = {step['name']: step for step in steps}
    assert by_name['插件版本']['ok'] is True
    assert '1.6.2' in by_name['插件版本']['detail']
    assert '实际加载/自报' in by_name['插件版本']['detail']
    # 旧实例没有插件版本字段时只跳过这一项，不阻断就绪判断。
    legacy = _bootstrap_payload()
    for key in ('plugin', 'plugin_version', 'plugin_version_source'):
        legacy.pop(key)
    legacy_steps = service_control.evaluate_bootstrap(legacy, {'require_identity': True})
    assert '插件版本' not in {step['name'] for step in legacy_steps}
    assert all(step['ok'] for step in legacy_steps if step['required'])


def test_evaluate_bootstrap_accepts_ready_instance_and_hides_token():
    payload = _bootstrap_payload()
    steps = service_control.evaluate_bootstrap(payload, {
        'pid': os.getpid(), 'project_root': str(ROOT), 'build_version': BUILD_VERSION,
        'process_creation_epoch': time.time() - 5, 'require_identity': True})
    assert all(step['ok'] for step in steps if step['required']), steps
    assert 'secret-token' not in json.dumps(steps, ensure_ascii=False)


def test_evaluate_bootstrap_rejects_wrong_process_identity():
    payload = _bootstrap_payload(pid=999999)
    steps = service_control.evaluate_bootstrap(payload, {
        'pid': os.getpid(), 'project_root': str(ROOT), 'build_version': BUILD_VERSION,
        'require_identity': True})
    by_name = {step['name']: step for step in steps}
    assert by_name['进程身份']['ok'] is False
    assert by_name['进程身份']['final'] is True
    assert by_name['项目路径']['ok'] is True


class _StubBootstrapServer:
    """隔离桩：在本进程内起一个只读 bootstrap / 受控停止 HTTP 服务，使用临时端口。"""

    def __init__(self, payload):
        self.payload = payload
        self.server = None
        self.thread = None

    def __enter__(self):
        import http.server

        payload = self.payload

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps(payload).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                ok = self.headers.get('x-control-token') == payload.get('token')
                body = b'{"ok": true}' if ok else b'{"ok": false}'
                self.send_response(200 if ok else 403)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    @property
    def port(self):
        return self.server.server_address[1]

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def test_readiness_check_accepts_ready_service():
    payload = _bootstrap_payload()
    with _StubBootstrapServer(payload) as stub:
        report = service_control.readiness_report(stub.port, {
            'pid': os.getpid(), 'project_root': str(ROOT), 'build_version': BUILD_VERSION,
            'process_creation_epoch': time.time() - 5, 'require_identity': True}, timeout=5)
    assert report['ready'] is True
    assert report['failure_step'] is None
    assert 'token' not in report['bootstrap']


def test_readiness_check_keeps_token_only_in_internal_key_when_requested():
    payload = _bootstrap_payload()
    with _StubBootstrapServer(payload) as stub:
        report = service_control.readiness_report(stub.port, {
            'pid': os.getpid(), 'project_root': str(ROOT), 'build_version': BUILD_VERSION,
            'require_identity': True}, timeout=5, include_token=True)
    assert report['_control_token'] == payload['token']
    assert 'token' not in report['bootstrap']


def test_dispatch_judgement_explains_blocking_reason():
    blocked = service_control._dispatch_judgement(False, '1.0.0', True)
    assert blocked['allowed'] is False
    assert any('受控重启' in reason for reason in blocked['reasons'])
    incompatible = service_control._dispatch_judgement(True, '2.0.0', True)
    assert incompatible['allowed'] is False
    assert any('重载插件' in reason or '重启宿主' in reason for reason in incompatible['reasons'])
    allowed = service_control._dispatch_judgement(True, '1.0.0', True)
    assert allowed['allowed'] is True
    invalid_workflow = service_control._dispatch_judgement(True, '1.0.0', False)
    assert invalid_workflow['allowed'] is False


def test_dispatch_judgement_prefers_loaded_version_and_marks_source():
    """兼容判断用实际加载/自报版本，并在结果里标注口径来源。"""
    loaded = service_control._dispatch_judgement(True, '2.0.0', True, version_source='loaded')
    assert loaded['allowed'] is False
    assert loaded['plugin_version'] == '2.0.0'
    assert loaded['plugin_version_source'] == 'loaded'
    assert any('实际加载/自报版本' in reason for reason in loaded['reasons'])
    declared = service_control._dispatch_judgement(True, '2.0.0', True, version_source='declared')
    assert any('插件包声明版本' in reason for reason in declared['reasons'])
    assert service_control._dispatch_judgement(True, '1.6.2', True, version_source='loaded')['allowed'] is True


def test_readiness_check_keeps_waiting_while_service_not_ready():
    payload = _bootstrap_payload(ready=False)
    with _StubBootstrapServer(payload) as stub:
        report = service_control.readiness_report(stub.port, {
            'pid': os.getpid(), 'project_root': str(ROOT), 'build_version': BUILD_VERSION,
            'require_identity': True}, timeout=1.2)
    assert report['ready'] is False
    assert report['failure_step'] == '就绪状态'


def test_readiness_check_reports_unreachable_port_without_credentials():
    probe = socket.socket()
    probe.bind(('127.0.0.1', 0))
    port = probe.getsockname()[1]
    probe.close()
    report = service_control.readiness_report(port, {'require_identity': True}, timeout=0.8)
    assert report['ready'] is False
    assert report['failure_step'] in ('connect', 'http')


STUB_SERVER = r'''
import http.server, json, sys, threading

port_file, payload_file = sys.argv[1], sys.argv[2]
payload = json.loads(open(payload_file, encoding='utf-8').read())

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps(payload).encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get('Content-Length') or 0)
        self.rfile.read(length)
        ok = self.headers.get('x-control-token') == payload.get('token')
        body = b'{"ok": true}' if ok else b'{"ok": false}'
        self.send_response(200 if ok else 403)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        if ok:
            threading.Thread(target=self.server.shutdown, daemon=True).start()

    def log_message(self, *args):
        pass

server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
with open(port_file, 'w', encoding='utf-8') as handle:
    handle.write(str(server.server_address[1]))
    handle.flush()
server.serve_forever()
server.server_close()
'''


def _wait_for_file(path, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.is_file() and path.read_text(encoding='utf-8').strip():
            return path.read_text(encoding='utf-8').strip()
        time.sleep(0.05)
    raise AssertionError('桩服务未在限定时间内给出端口')


def test_verify_started_instance_accepts_new_launch_chain():
    processes = [
        _process(500, 1, 'python.exe', VENV_PYTHON, '.venv\\Scripts\\python.exe -m backend --simulation', 10.0),
        _process(501, 500, 'python.exe', BASE_PYTHON, '"C:\\Python312\\python.exe" -m backend --simulation', 10.1),
    ]
    result = service_control.verify_started_instance(500, 501, 8765, processes=processes, ports={501: {8765}})
    assert result['ok'] is True
    assert result['listening_ports'] == [8765]


def test_verify_started_instance_rejects_foreign_process():
    processes = [
        _process(500, 1, 'python.exe', VENV_PYTHON, '.venv\\Scripts\\python.exe -m backend --simulation', 10.0),
        _process(700, 1, 'python.exe', BASE_PYTHON, '"C:\\Python312\\python.exe" -m backend --simulation', 10.1),
    ]
    result = service_control.verify_started_instance(500, 700, 8765, processes=processes, ports={700: {8765}})
    assert result['ok'] is False
    assert '启动链' in result['reason']
    missing = service_control.verify_started_instance(500, None, 8765, processes=processes, ports={})
    assert missing['ok'] is False
    chain = processes + [_process(501, 500, 'python.exe', BASE_PYTHON,
                                  '"C:\\Python312\\python.exe" -m backend --simulation', 10.2)]
    not_listening = service_control.verify_started_instance(500, 501, 8765,
                                                            processes=chain, ports={})
    assert not_listening['ok'] is False
    assert '未监听' in not_listening['reason']


def test_stop_service_requests_graceful_stop_and_waits_for_port_release(tmp_path):
    port_file = tmp_path / 'port.txt'
    payload_file = tmp_path / 'payload.json'
    script_file = tmp_path / 'stub_server.py'
    payload_file.write_text(json.dumps(_bootstrap_payload()), encoding='utf-8')
    script_file.write_text(STUB_SERVER, encoding='utf-8')
    child = subprocess.Popen([sys.executable, str(script_file), str(port_file), str(payload_file)],
                             cwd=str(tmp_path))
    try:
        port = int(_wait_for_file(port_file))
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not service_control.port_listening('127.0.0.1', port):
            time.sleep(0.05)
        assert service_control.pid_alive(child.pid) is True
        result = service_control.stop_service(port, 'secret-token', child.pid)
        assert result['stopped'] is True
        assert result['port_released'] is True
        assert child.wait(timeout=10) == 0
        assert service_control.pid_alive(child.pid) is False
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)


def test_bootstrap_exposes_version_startup_and_readiness_fields(client):
    data = client.get('/api/bootstrap').json()
    assert data['version'] == BUILD_VERSION
    assert data['build_version'] == BUILD_VERSION
    assert isinstance(data['ready'], bool) and data['ready'] is True
    assert isinstance(data['started_at'], str) and 'T' in data['started_at']
    assert isinstance(data['started_at_epoch'], (int, float)) and data['started_at_epoch'] > 0
    service = data['service']
    assert service['name'] == SERVICE_NAME
    assert service['pid'] == os.getpid()
    assert service['project_root'] == str(ROOT)
    assert len(service['instance']) == 32
    assert 'token' not in json.dumps(service, ensure_ascii=False)
    compat = data['plugin_compat']
    assert compat['min_plugin_version'] and compat['max_plugin_version']
    # 插件版本按实际实现版本上报，并注明来源，避免把安装包声明当实际加载版本。
    declared = json.loads((ROOT / 'scripts' / 'drama-pipeline-plugin' / 'package.json')
                          .read_text(encoding='utf-8'))['version']
    plugin = data['plugin']
    assert plugin['declared_version'] == declared == _plugin_implementation_version()
    assert plugin['version'] == plugin['implementation_version'] == plugin['declared_version']
    assert plugin['version_source'] == 'loaded'
    assert plugin['declaration_matches_implementation'] is True
    assert data['plugin_version'] == plugin['version']
    assert data['plugin_version_source'] == 'loaded'
    assert compat['version'] == plugin['version']
    assert compat['compatible'] is True
    workflow_file = json.loads((ROOT / 'config' / 'drama-pipeline.json').read_text(encoding='utf-8'))
    assert data['workflow_version'] == workflow_file['version']
    assert data['workflow_valid'] is True
    assert isinstance(data['workflow_digest'], str) and len(data['workflow_digest']) == 64
    assert data['workflow_error'] is None
    assert data['token']


def test_bootstrap_prefers_reported_plugin_version_over_declaration(client):
    reported = client.get('/api/bootstrap', params={'plugin_version': '2.0.0'}).json()
    assert reported['plugin_version'] == '2.0.0'
    assert reported['plugin_version_source'] == 'loaded'
    assert reported['plugin']['version'] == '2.0.0'
    assert reported['plugin']['compatible'] is False
    assert reported['plugin']['declared_version'] == _plugin_implementation_version()
    assert reported['plugin_compat']['compatible'] is False


def test_control_shutdown_endpoint_requires_supported_start_and_token(client):
    assert client.post('/api/control/shutdown').status_code == 503
    called = []
    client.app.state.request_shutdown = lambda: called.append(True)
    response = client.post('/api/control/shutdown')
    assert response.status_code == 200
    assert response.json()['ok'] is True
    assert response.json()['pid'] == os.getpid()
    assert called == [True]
    unauthorized = client.post('/api/control/shutdown', headers={'x-control-token': 'wrong'})
    assert unauthorized.status_code == 403
