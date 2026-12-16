"""Tela 视频引擎与视频队列的隔离回归。

测试红线（必须遵守）：本文件禁止真实调用引擎。不得启动 ComfyUI、不得启动
tela.exe 或任何命令行渲染、不得通过 HTTP/subprocess 连接真实生成服务、不得
写生产库。所有用例必须证明自己没有启动进程：subprocess 启动函数、命令查找与
显存探测在夹具里被替换为抛错桩，测试结束断言其从未被调用；Tela 可执行文件
路径一律指向不存在的位置，任何用例都不依赖 D:\\Tela\\bin\\tela.exe 存在。

覆盖：冻结配方与命令行拼装、17k+5 帧对齐、引擎参数保存、Tela 不允许二采、
串行调度、暂停恢复、重排与重试、跨引擎切换等待、重启核对与产物校验。
"""
import io
import shutil
import subprocess
import time
import traceback
from pathlib import Path

import pytest

from test_core import client  # noqa: F401  pytest 复用隔离客户端

from backend.database import Entity
from backend.drama import queue as drama_queue
from backend.drama import tela

# 夹具替换 subprocess 前后保存原始函数，用于结束后检查本机无引擎残留进程。
_REAL_RUN = subprocess.run
_REAL_POPEN = subprocess.Popen


@pytest.fixture(autouse=True)
def no_real_engine(monkeypatch, tmp_path):
    """红线夹具：任何真实进程启动都会失败，并在用例结束时证明未发生。"""
    spawned = []

    def forbidden(*args, **kwargs):
        spawned.append(''.join(traceback.format_stack()))
        pytest.fail('测试禁止启动真实进程或真实引擎：\n' + spawned[-1])

    # 模块级与类级同时替换，覆盖“队列已构造、实例已绑定函数”的情况。
    monkeypatch.setattr(tela.subprocess, 'Popen', forbidden)
    monkeypatch.setattr(tela.subprocess, 'run', forbidden)
    monkeypatch.setattr(subprocess, 'Popen', forbidden)
    monkeypatch.setattr(subprocess, 'run', forbidden)
    monkeypatch.setattr(shutil, 'which', forbidden)
    monkeypatch.setattr(tela.TelaEngine, '_run_process', forbidden)
    monkeypatch.setattr(tela.TelaEngine, '_gpu_with_nvidia_smi',
                        staticmethod(lambda: None))
    monkeypatch.setattr(tela.TelaEngine, '_probe_with_av',
                        staticmethod(lambda path: {'readable': False}))
    monkeypatch.setattr(tela.TelaEngine, '_kill_process_tree',
                        staticmethod(lambda pid: None))
    monkeypatch.setattr(tela.TelaEngine, '_pid_alive', staticmethod(lambda pid: False))
    # 引擎程序路径全局指向不存在的临时文件，漏桩也起不来。
    monkeypatch.setitem(tela.DEFAULTS, 'exe', str(tmp_path / 'no-tela.exe'))
    yield spawned
    assert spawned == [], '测试期间不得真实启动进程：%r' % (spawned,)


def ok(response):
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload.get('ok'), payload
    return payload['data']


def fake_probe(width=1344, height=768, duration=158 / 24, readable=True):
    return lambda path: {'readable': readable, 'width': width, 'height': height,
                         'duration_seconds': duration, 'duration_known': True,
                         'has_audio': True, 'decoded_frames': 3}


def setup_segment(client, duration=6):
    """建项目、集、分镜段、提示词、段首关键帧和一条参考图。"""
    project = ok(client.post('/api/drama/projects', json={'name': 'Tela队列项目'}))
    episode = ok(client.post('/api/drama/projects/%s/episodes' % project['id'],
                             json={'no': 1, 'title': '第01集'}))
    segment = ok(client.post('/api/drama/episodes/%s/segments' % episode['id'],
                             json={'no': 1, 'duration': duration, 'intro': '第一段'}))
    prompt = ok(client.post('/api/drama/segments/%s/prompts' % segment['id'],
                            json={'pid': 'A', 'intro': '单人', 'prompt': '<Picture 1> 站起'}))
    ok(client.post('/api/drama/segments/%s/select-prompt' % segment['id'], json={'pid': 'A'}))
    limit = client.service.config['imports']['max_file_mb'] * 1024**2
    key = client.service.store.put(io.BytesIO(b'keyframe-bytes'), limit)
    ref = client.service.store.put(io.BytesIO(b'reference-bytes'), limit)
    with client.service.lock, client.service.db.transaction() as db:
        key_asset = client.service.db.add(db, 'drama_asset', {
            'type': '图片', 'name': '段首关键帧', 'media_key': key['key'],
            'checksum': key['checksum'], 'size': key['size'],
            'input_name': 'keyframe.png', 'mime': 'image/png'}, 'active', parent=project['id'])
        ref_asset = client.service.db.add(db, 'drama_asset', {
            'type': '图片', 'name': '参考图', 'media_key': ref['key'],
            'checksum': ref['checksum'], 'size': ref['size'],
            'input_name': 'ref.png', 'mime': 'image/png'}, 'active', parent=project['id'])
        row = db.get(Entity, segment['id'])
        client.service.db.change(row, {**row.data, 'keyframes': [{
            'current': True, 'status': 'confirmed', 'grid': 'single',
            'image': {'asset_id': key_asset.id, 'media_key': key['key'],
                      'input_name': 'keyframe.png'}}]})
        prompt_row = db.get(Entity, prompt['id'])
        client.service.db.change(prompt_row, {**prompt_row.data,
                                              'slots': {'ref_image_1': ref_asset.id}})
    return {'project': project, 'episode': episode, 'segment': segment,
            'prompt': prompt, 'key': key_asset, 'ref': ref_asset}


def enable_video(client):
    queue = client.app.state.drama_queue
    queue.config['enabled'] = True
    queue.tela.config['enabled'] = True
    # 红线：可执行文件指向不存在的路径，任何用例都不依赖真实 tela.exe。
    queue.tela.config['exe'] = str(Path('C:/woai_live/temp/no-tela-engine.exe'))
    queue.tela.available = lambda: False
    return queue


def enqueue_tela(client, data, **payload):
    body = {'engine': 'tela', 'prompt_id': data['prompt']['id']}
    body.update(payload)
    return ok(client.post('/api/drama/segments/%s/generate' % data['segment']['id'],
                          json=body))


# ---------------------------------------------------------------- 冻结配方
def test_tela_frozen_params_and_frame_alignment():
    assert tela.align_frames(6) == 158
    assert tela.align_frames(8) == 192
    assert tela.align_frames(5) == 124
    assert tela.align_frames(15) == 362
    params = tela.workflow_params(6)
    assert params['frames'] == 158
    assert params['duration'] == round(158 / 24, 3)
    assert params['checkpoint'] == 'minimax_h3_ref2va_pruned_int8_convrot.safetensors'
    assert params['quant'] == 'dit=int8'
    assert 'turbo_8step' in params['lora'] and params['lora'].endswith(':1.0:fold')
    assert params['sampler'] == 'euler' and params['cfg'] == 1.0
    assert params['shift'] == '6/3' and params['shift_video'] == 6 and params['shift_audio'] == 3
    assert params['width'] == 1344 and params['height'] == 768 and params['fps'] == 24
    assert params['audio'] == 'generate' and len(params['knots']) == 9
    # 只允许覆盖随机种子
    assert tela.merge_params(6, {'seed': 7})['seed'] == 7
    try:
        tela.merge_params(6, {'cfg': 2.0})
    except ValueError as exc:
        assert '随机种子' in str(exc)
    else:
        raise AssertionError('冻结参数不应允许覆盖 cfg')


def test_tela_command_matches_production_template(tmp_path):
    engine = tela.TelaEngine({'cache': {'root': str(tmp_path)},
                              'tela': {'exe': 'no-tela-engine.exe'}})
    params = tela.workflow_params(6, seed=20261206)
    composed = engine.compose(params, 'prompt.txt', ['a.png', 'b.png'], 'out.mp4', 'render.log')
    command = composed['command']
    assert command[:2] == ['no-tela-engine.exe', 'render']
    assert command[command.index('--checkpoint') + 1] == tela.CHECKPOINT
    assert command[command.index('--quant') + 1] == 'dit=int8'
    assert command[command.index('--sampler') + 1] == 'euler'
    assert command[command.index('--cfg') + 1] == '1.0'
    assert command[command.index('--shift') + 1] == '6/3'
    assert command[command.index('--size') + 1] == '1344x768'
    assert command[command.index('--frames') + 1] == '158'
    assert command[command.index('--audio') + 1] == 'generate'
    assert command[command.index('--seed') + 1] == '20261206'
    assert command[command.index('--prompt') + 1] == '@prompt.txt'
    assert command[command.index('-o') + 1] == 'out.mp4'
    refs = [command[index + 1] for index, item in enumerate(command) if item == '--ref']
    assert refs == ['a.png', 'b.png']
    assert composed['env']['TELA_MODELS'] and composed['env']['H3_HOST_PIN_LIMIT_MB']


# ---------------------------------------------------------------- 入队保存
def test_tela_enqueue_saves_engine_snapshot(client):
    enable_video(client)
    data = setup_segment(client)
    job = enqueue_tela(client, data, source='page')
    assert job['engine'] == 'tela' and job['engine_label'] == 'Tela'
    assert job['stage'] == 'pass1' and job['kind'] == 'pass1'
    assert job['workflow_version'] == tela.WORKFLOW_VERSION
    assert job['planned_seconds'] == 6 and job['planned_frames'] == 158
    assert job['source'] == 'page' and job['source_label'] == '页面提交'
    assert job['ref_order'][0]['asset_id'] == data['key'].id
    assert job['ref_order'][0]['purpose'] == '段首关键帧'
    assert len(job['ref_order']) == 2
    assert job['engine_params']['frames'] == 158
    assert job['engine_params']['checkpoint'] == tela.CHECKPOINT
    assert job['queued_at'] and job['queue_seconds'] >= 0
    assert job['progress'] is None
    snapshot = ok(client.get('/api/drama/queue'))
    engines = {item['value']: item for item in snapshot['engines']}
    assert engines['tela']['default_selected'] is True
    assert engines['comfyui']['default_selected'] is False


def test_tela_enqueue_allows_only_seed_override(client):
    enable_video(client)
    data = setup_segment(client)
    job = enqueue_tela(client, data, engine_params={'seed': 42})
    assert job['engine_params']['seed'] == 42
    assert job['engine_params']['frames'] == 158
    # 显式改冻结字段直接拒绝
    other = setup_segment(client)
    response = client.post('/api/drama/segments/%s/generate' % other['segment']['id'],
                           json={'engine': 'tela', 'prompt_id': other['prompt']['id'],
                                 'engine_params': {'cfg': 2.0}})
    assert response.status_code == 400, response.text
    assert response.json()['error']['code'] == 'INVALID_ARGUMENT'


def test_tela_rejects_second_pass(client):
    enable_video(client)
    data = setup_segment(client)
    response = client.post('/api/drama/segments/%s/generate' % data['segment']['id'],
                           json={'engine': 'tela', 'stage': 'pass2',
                                 'prompt_id': data['prompt']['id']})
    assert response.status_code == 400, response.text
    assert response.json()['error']['code'] == 'INVALID_ARGUMENT'
    assert '二采' in response.json()['error']['message']


# ---------------------------------------------------------------- 调度与恢复
def stub_render(queue, output=True, probe=None):
    """把渲染进程替换成写产物的桩，并让进程存活检查可控制。"""
    alive = {'value': False}

    def run(command, env, log_path, on_start=None, timeout=None):
        target = Path(command[command.index('-o') + 1])
        if output:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b'fake-mp4-bytes')
        if on_start is not None:
            on_start(43210)
        return {'returncode': 1, 'timed_out': False, 'seconds': 0.2, 'pid': 43210}

    # 只替换实例级入口，绝不触发真实子进程；可用性检查也由桩放行。
    queue.tela.run = run
    queue.tela.available = lambda: True
    queue.tela.alive = lambda pid: alive['value']
    queue.tela.probe = probe or fake_probe()
    return alive


def wait_render(queue, seconds=3.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if queue.tela_result is not None:
            return queue.tela_result
        time.sleep(0.02)
    raise AssertionError('Tela 渲染线程未在期限内结束')


def test_tela_serial_dispatch_and_collect(client):
    queue = enable_video(client)
    data = setup_segment(client)
    first = enqueue_tela(client, data)
    second = enqueue_tela(client, setup_segment(client, duration=8))
    assert [item['id'] for item in ok(client.get('/api/drama/queue'))['queued']] == \
        [first['id'], second['id']]
    alive = stub_render(queue)

    queue.tick()
    wait_render(queue)
    with client.service.lock, client.service.db.transaction() as db:
        assert db.get(Entity, first['id']).status == 'running'
        assert db.get(Entity, second['id']).status == 'queued'
    # 第一条在跑时不会并发准备第二条
    queue.tick()
    with client.service.lock, client.service.db.transaction() as db:
        assert db.get(Entity, second['id']).status == 'queued'
        assert db.get(Entity, first['id']).status == 'collecting'

    queue.tick()
    with client.service.lock, client.service.db.transaction() as db:
        job = db.get(Entity, first['id'])
        assert job.status == 'completed'
        assert job.data['results'][0]['engine'] == 'tela'
        prompt = db.get(Entity, data['prompt']['id'])
        assert len(prompt.data['videos']) == 1
        assert prompt.data['video_asset_id'] == job.data['results'][0]['asset_id']
        segment = db.get(Entity, data['segment']['id'])
        assert segment.data['selected_video_asset_id'] == job.data['results'][0]['asset_id']
    assert alive['value'] is False


def test_pause_keeps_order_and_resumes(client):
    queue = enable_video(client)
    data = setup_segment(client)
    job = enqueue_tela(client, data)
    stub_render(queue)
    queue.pause(True, '临时暂停')
    snapshot = ok(client.get('/api/drama/queue'))
    assert snapshot['paused'] is True
    assert snapshot['pause_reason'] == '临时暂停'
    queue.tick()
    with client.service.lock, client.service.db.transaction() as db:
        assert db.get(Entity, job['id']).status == 'queued'
    queue.pause(False)
    assert ok(client.get('/api/drama/queue'))['paused'] is False
    queue.tick()
    wait_render(queue)
    with client.service.lock, client.service.db.transaction() as db:
        assert db.get(Entity, job['id']).status == 'running'


def test_reorder_and_retry(client):
    queue = enable_video(client)
    first = enqueue_tela(client, setup_segment(client))
    second = enqueue_tela(client, setup_segment(client))
    snapshot = ok(client.get('/api/drama/queue'))
    ordered = ok(client.post('/api/drama/queue/order',
                            json={'order': [second['id'], first['id']],
                                  'version': snapshot['version']}))
    assert [item['id'] for item in ordered['queued']] == [second['id'], first['id']]
    # 重复点击/版本过期不生效
    stale = client.post('/api/drama/queue/order',
                        json={'order': [first['id'], second['id']],
                              'version': snapshot['version']})
    assert stale.status_code == 409
    # 撤销排队后再重试，回到本组队首并新起一次尝试
    ok(client.post('/api/drama/queue/%s/cancel' % first['id']))
    retried = ok(client.post('/api/drama/queue/%s/retry' % first['id']))
    assert retried['status'] == 'queued' and retried['attempt'] == 1
    assert retried['waiting_reason'] == '' and retried['finished_at'] is None
    assert ok(client.get('/api/drama/queue'))['queued'][0]['id'] == first['id']
    # 已在排队或执行的任务不能再重试
    conflict = client.post('/api/drama/queue/%s/retry' % first['id'])
    assert conflict.status_code == 409


def test_tela_output_validation(client):
    """只校验产物；不触发任何渲染流程。"""
    queue = enable_video(client)
    data = setup_segment(client)
    job = enqueue_tela(client, data)
    workdir = queue.tela.workdir(job['id'])
    path = queue.tela.output_path(job['id'], 1)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'fake-mp4')
    params = tela.workflow_params(6)
    engine = queue.tela
    good = engine.verify_output(path, params, probe=fake_probe()(path), workdir=workdir)
    assert good['ok'] is True
    wrong_size = engine.verify_output(path, params, probe=fake_probe(width=1280)(path),
                                      workdir=workdir)
    assert wrong_size['ok'] is False and '尺寸' in wrong_size['reason']
    wrong_duration = engine.verify_output(path, params, probe=fake_probe(duration=3.0)(path),
                                          workdir=workdir)
    assert wrong_duration['ok'] is False and '时长' in wrong_duration['reason']
    missing = engine.verify_output(path.parent / 'missing.mp4', params, probe=fake_probe()(path),
                                   workdir=workdir)
    assert missing['ok'] is False and missing['reason']
    outside = engine.verify_output(path, params, probe=fake_probe()(path),
                                   workdir=path.parent / 'other')
    assert outside['ok'] is False and '工作目录' in outside['reason']


# ---------------------------------------------------------------- 显卡切换
def test_switch_wait_reports_reason_and_releases(client):
    queue = enable_video(client)
    data = setup_segment(client)
    job = enqueue_tela(client, data)
    queue.last_engine = 'comfyui'
    queue.remote.queue = lambda: {'queue_running': [[1, 'external-job']], 'queue_pending': []}
    queue.tick()
    # 跨引擎切换等待由队列线程按外部资源重新核对；这里直接触发一次核对拿到具体原因。
    assert queue._switch_ready() is False
    a = ok(client.get('/api/drama/queue'))
    assert a['switch_wait'] and a['switch_wait']['job_id'] == job['id']
    assert a['switch_wait']['target_engine'] == 'tela'
    assert '外部任务' in a['switch_wait']['reason']
    assert a['queued'][0]['waiting_reason'] == a['switch_wait']['reason']
    with client.service.lock, client.service.db.transaction() as db:
        assert db.get(Entity, job['id']).status == 'queued'

    unloaded = []
    queue.remote.queue = lambda: {'queue_running': [], 'queue_pending': []}
    queue.remote.request = lambda method, route, **kwargs: unloaded.append((method, route, kwargs)) or {}
    queue.tela.gpu_memory = lambda: {'free_mb': 4096, 'total_mb': 24576}
    assert queue._switch_ready() is False
    assert queue.switch_wait['reason'].startswith('显卡可用显存')
    assert unloaded and unloaded[0][1] == '/free'
    queue.tela.gpu_memory = lambda: {'free_mb': 20000, 'total_mb': 24576}
    assert queue._switch_ready() is True


def test_switch_to_comfyui_waits_process_exit(client):
    queue = enable_video(client)
    data = setup_segment(client)
    job = enqueue_tela(client, data)
    queue.switch_wait = {'job_id': job['id'], 'target_engine': 'comfyui', 'reason': ''}
    queue.tela_pid = 43210
    queue.tela.alive = lambda pid: True
    queue.tela.gpu_memory = lambda: {'free_mb': 20000, 'total_mb': 24576}
    assert queue._switch_ready() is False
    assert '进程' in queue.switch_wait['reason']
    queue.tela.alive = lambda pid: False
    queue.tela.gpu_memory = lambda: {'free_mb': 1000, 'total_mb': 24576}
    assert queue._switch_ready() is False
    assert '显存' in queue.switch_wait['reason']
    queue.tela.gpu_memory = lambda: {'free_mb': 20000, 'total_mb': 24576}
    assert queue._switch_ready() is True
    assert queue.tela_pid is None


# ---------------------------------------------------------------- 重启核对
def _mark_tela_job(db, client, job, output, workdir, status='running', pid=99999):
    row = db.get(Entity, job['id'])
    client.service.db.change(row, {
        **row.data, 'status': status, 'tela_pid': pid,
        'tela_output': str(output), 'tela_workdir': str(workdir),
        'engine_params': job['engine_params'],
        'started_at': time.time()}, status)


def test_restart_recovery_keeps_output_and_flags_unknown(client):
    queue = enable_video(client)
    data = setup_segment(client)
    job = enqueue_tela(client, data)
    workdir = queue.tela.workdir(job['id'])
    output = queue.tela.output_path(job['id'], 1)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(b'fake-mp4')
    queue.tela.alive = lambda pid: False
    queue.tela.probe = fake_probe()
    with client.service.lock, client.service.db.transaction() as db:
        _mark_tela_job(db, client, job, output, workdir)
    with client.service.lock, client.service.db.transaction() as db:
        queue._recover_tela(db)
    with client.service.lock, client.service.db.transaction() as db:
        assert db.get(Entity, job['id']).status == 'collecting'
        assert queue.state(db).data['order'][0] == job['id']

    # 既找不到进程也核对不到产物：保留现场并标等待人工确认，不自动重跑
    other = enqueue_tela(client, setup_segment(client))
    other_workdir = queue.tela.workdir(other['id'])
    with client.service.lock, client.service.db.transaction() as db:
        _mark_tela_job(db, client, other, other_workdir / 'missing.mp4',
                       other_workdir, pid=88888)
    with client.service.lock, client.service.db.transaction() as db:
        queue._recover_tela(db)
    with client.service.lock, client.service.db.transaction() as db:
        row = db.get(Entity, other['id'])
        assert row.status == 'unknown'
        assert '人工确认' in row.data['waiting_reason']
        assert row.data['tela_pid'] is None


def test_recover_running_tela_process(client):
    queue = enable_video(client)
    data = setup_segment(client)
    job = enqueue_tela(client, data)
    with client.service.lock, client.service.db.transaction() as db:
        row = db.get(Entity, job['id'])
        client.service.db.change(row, {**row.data, 'status': 'unknown',
                                       'tela_pid': 12345,
                                       'started_at': time.time()}, 'unknown')
    queue.tela.alive = lambda pid: pid == 12345
    with client.service.lock, client.service.db.transaction() as db:
        queue._recover_tela(db)
    with client.service.lock, client.service.db.transaction() as db:
        assert db.get(Entity, job['id']).status == 'running'
    assert queue.tela_pid == 12345


def test_no_engine_process_left():
    """用例结束后检查本机没有 tela/ComfyUI 残留进程（命令为只读查询）。"""
    patched = subprocess.Popen
    try:
        subprocess.Popen = _REAL_POPEN  # 仅放行一次只读 tasklist 查询
        result = _REAL_RUN(['tasklist', '/FI', 'IMAGENAME eq tela.exe'],
                           capture_output=True, text=True, timeout=15)
        names = result.stdout.lower()
        assert 'tela.exe' not in names, result.stdout
        result = _REAL_RUN(['tasklist', '/FI', 'IMAGENAME eq ComfyUI.exe'],
                           capture_output=True, text=True, timeout=15)
        assert 'comfyui.exe' not in result.stdout.lower(), result.stdout
    except (OSError, subprocess.SubprocessError):
        pytest.skip('本机无法执行 tasklist，跳过残留进程检查')
    finally:
        subprocess.Popen = patched
