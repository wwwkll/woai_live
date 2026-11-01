"""ComfyUI后端使用HTTP/进程替身；绝不向本机ComfyUI提交生成任务。"""
import copy
import io
import threading
import time

import httpx
import pytest

from backend.comfy_queue import Enqueue, QueueControl, QueueEdit
from backend.comfy_runtime import DEFAULTS, GpuWindow, ComfyClient, safe_file, settings
from backend.comfy_workflow import compile_workflow, render_workflow
from backend.database import Entity, Event
from test_core import client
from test_planning import confirmed, action


def template():
    return {'input_node': '185', 'output_node': '207', 'batch_mode': 'serial_workflows',
            'disabled_lora_nodes': ['267', '268', '269', '270'], 'graph': {
                '185': {'class_type': 'MiniMaxH3IntegrationGH', 'inputs': {
                    'prompt': '', 'duration_seconds': 5, 'first_frame': '', 'last_frame': '',
                    'gh_state_json': '', 'megapixels': .4, 'ref_image_size': 'match'}},
                '9': {'class_type': 'RandomNoise', 'inputs': {'noise_seed': 42}},
                '207': {'class_type': 'VHS_VideoCombine', 'inputs': {'images': ['185', 0]}}}}


class Remote:
    def __init__(self):
        self.submissions, self.uploads, self.downloads, self.cancels = [], [], [], []
        self.current = None
        self.histories = {}
        self.submit_error = False
        self.download_error = False
        self.foreign = False
        self.ignore_cancel = False

    def queue(self):
        return {'queue_running': [[0, self.current]] if self.current else [],
                'queue_pending': [[1, 'foreign']] if self.foreign else []}

    def request(self, method, path, **kwargs):
        assert method == 'GET'
        return {}

    def upload(self, source, name):
        self.uploads.append((source.read(), name))
        return 'input/' + name

    def submit(self, graph, id):
        self.submissions.append((copy.deepcopy(graph), id))
        self.current = id
        if self.submit_error:
            raise httpx.ReadTimeout('accepted but response lost')
        return {'prompt_id': id}

    def history(self, id):
        return self.histories.get(id)

    def complete(self):
        self.histories[self.current] = {'status': {'completed': True, 'status_str': 'success'},
            'outputs': {'12': {'gifs': [{'filename': 'preview.mp4', 'type': 'output'}]},
                        '207': {'gifs': [{'filename': 'final.mp4', 'subfolder': 'MiniMaxH3', 'type': 'output'}]}}}
        self.current = None

    def cancel(self, id):
        self.cancels.append(id)
        if not self.ignore_cancel:
            self.current = None

    def download(self, file, limit):
        self.downloads.append(file['filename'])
        if self.download_error:
            raise httpx.ReadError('download')
        return io.BytesIO(b'video')


@pytest.fixture
def queue(client, monkeypatch):
    queue = client.app.state.comfy_queue
    queue.config['enabled'] = True
    queue.remote = Remote()
    monkeypatch.setattr('backend.comfy_queue.load_workflow', lambda _: ({}, 'workflow_hash'))
    monkeypatch.setattr('backend.comfy_queue.compile_workflow', lambda *_: template())
    monkeypatch.setattr('backend.comfy_queue.sample_gpu', lambda _: None)
    # 导入端替身记录版本/规则；真实媒体链路已由既有planning测试覆盖。
    monkeypatch.setattr(queue.service, 'import_item', lambda batch, item, stream, name:
                        {'id': item, 'status': 'incomplete', 'enabled': False})
    return queue


def add(queue, card, key='key', batch_size=2):
    return queue.enqueue(card['id'], Enqueue(version=card['version'], batch_size=batch_size), key)['job_id']


def finish_one(queue):
    queue.remote.complete()
    queue.tick()  # history -> collecting
    queue.tick()  # download/import -> next run or completed


def test_default_count_serial_cache_and_output_selection(client, queue, monkeypatch):
    seeds = iter([123456789, 987654321])
    monkeypatch.setattr('backend.comfy_workflow.secrets.randbits', lambda bits: next(seeds))
    _, card = confirmed(client)
    id = add(queue, card)
    assert queue.snapshot()['queued'][0]['batch_size'] == 2
    assert queue.remote.submissions == []
    queue.tick()
    assert len(queue.remote.submissions) == 1
    assert len(queue.remote.uploads) == 2
    assert queue.snapshot()['current']['status'] == 'running'
    queue.tick()
    assert len(queue.remote.submissions) == 1
    finish_one(queue)
    assert len(queue.remote.submissions) == 2
    assert len(queue.remote.uploads) == 2
    a, b = (s[0] for s in queue.remote.submissions)
    assert a['185'] == b['185']  # text encoder及参考输入缓存保持一致
    assert a['9']['inputs']['noise_seed'] == 123456789
    assert b['9']['inputs']['noise_seed'] == 987654321
    finish_one(queue)
    job = queue.current_data(id)
    assert job['status'] == 'completed' and job['finished'] == 2
    assert [r['noise_seeds'] for r in job['results']] == [{'9': 123456789}, {'9': 987654321}]
    assert len(job['asset_ids']) == 2
    assert queue.remote.downloads == ['final.mp4', 'final.mp4']
    assert 'template' not in queue.snapshot()['history'][0]


def test_enqueue_idempotency_and_validation(client, queue):
    _, card = confirmed(client)
    id = add(queue, card)
    assert add(queue, card) == id
    with pytest.raises(ValueError, match='幂等'):
        add(queue, card, batch_size=3)
    with pytest.raises(ValueError, match='已在队列'):
        add(queue, card, key='second')
    with pytest.raises(ValueError, match='刷新'):
        queue.enqueue(card['id'], Enqueue(version=card['version']-1), 'stale')


def test_queue_atomic_edit_delete_reorder_and_active_lock(client, queue):
    _, a = confirmed(client)
    first = add(queue, a, 'one')
    _, b = confirmed(client)
    second = add(queue, b, 'two')
    snapshot = queue.snapshot()
    queue.edit(QueueEdit(version=snapshot['version'], updates=[{
        'id': first, 'version': snapshot['queued'][0]['version'], 'batch_size': 3}], order=[second, first]))
    assert [r['id'] for r in queue.snapshot()['queued']] == [second, first]
    with pytest.raises(ValueError, match='完整'):
        queue.edit(QueueEdit(version=queue.snapshot()['version'], delete_ids=[first], order=[]))
    assert len(queue.snapshot()['queued']) == 2  # 整次回滚
    queue.tick()
    with pytest.raises(ValueError, match='尚未开始'):
        queue.edit(QueueEdit(version=queue.snapshot()['version'], delete_ids=[second]))
    with queue.service.db.transaction() as db:
        current = db.get(Entity, b['id'])
        version = current.version
    r = client.put('/api/planning/cards/'+b['id'], json={'version': version, 'script': b['script']})
    assert r.status_code == 409 and '正在生成' in r.text
    r = client.post('/api/planning/cards/'+b['id']+'/state', json={'version': version, 'action': 'discard'})
    assert r.status_code == 409
    queue.edit(QueueEdit(version=queue.snapshot()['version'], delete_ids=[first]))
    assert not queue.snapshot()['queued']


def test_queued_script_revision_is_rechecked(client, queue):
    _, card = confirmed(client)
    id = add(queue, card)
    r = client.put('/api/planning/cards/'+card['id'], json={'version': card['version'], 'script': card['script']})
    assert r.status_code == 200
    queue.tick()
    assert queue.current_data(id)['status'] == 'failed'
    assert not queue.remote.submissions


@pytest.mark.parametrize('replace_after_enqueue', [False, True])
def test_generation_uses_latest_reference_and_freezes_started_job(client, queue, replace_after_enqueue):
    _, card = confirmed(client)
    if replace_after_enqueue:
        id = add(queue, card)
    obj = client.service.store.put(io.BytesIO(b'new-first-last-picture'), 100)
    with client.service.db.transaction() as db:
        pose = db.get(Entity, 'A')
        client.service.db.change(pose, {**pose.data, 'reference': obj})
    if not replace_after_enqueue:
        id = add(queue, card)
    queue.tick()
    job = queue.current_data(id)
    assert job['status'] == 'running'
    assert job['script_revision'] == card['script_revision']
    assert queue.remote.uploads == [(b'new-first-last-picture', obj['checksum']+'.png')] * 2
    assert next(r for r in job['snapshot']['references'] if r['id'] == 'A')['reference'] == obj
    frozen = copy.deepcopy(job['snapshot'])
    with client.service.db.transaction() as db:
        pose = db.get(Entity, 'A')
        client.service.db.change(pose, {**pose.data, 'reference': {**obj, 'checksum': 'different'}})
    queue.tick()
    assert queue.current_data(id)['snapshot'] == frozen
    assert len(queue.remote.submissions) == 1


def test_response_lost_reconcile_without_resubmit_and_restart(client, queue):
    _, card = confirmed(client)
    id = add(queue, card, batch_size=1)
    queue.remote.submit_error = True
    queue.tick()
    assert queue.current_data(id)['status'] == 'unknown'
    queue.initialize(background=False)
    queue.tick()
    assert len(queue.remote.submissions) == 1
    queue.remote.complete()
    queue.tick()
    queue.tick()
    assert queue.current_data(id)['status'] == 'completed'


def test_unknown_absent_never_auto_reposts(client, queue):
    _, card = confirmed(client)
    id = add(queue, card)
    queue.remote.submit_error = True
    queue.tick()
    queue.remote.current = None
    for _ in range(3):
        queue.tick()
    assert queue.current_data(id)['status'] == 'unknown'
    assert len(queue.remote.submissions) == 1
    queue.skip_unknown(id)
    assert queue.current_data(id)['status'] == 'failed'


def test_recovery_download_retry_does_not_regenerate(client, queue):
    _, card = confirmed(client)
    id = add(queue, card, batch_size=1)
    queue.tick()
    queue.remote.download_error = True
    finish_one(queue)
    assert queue.current_data(id)['status'] == 'download_failed'
    queue.remote.download_error = False
    queue.retry_download(id)
    queue.tick()
    assert queue.current_data(id)['status'] == 'completed'
    assert len(queue.remote.submissions) == 1


def test_remote_oom_skips_remaining_runs_and_continues(client, queue):
    _, first = confirmed(client)
    a = add(queue, first, 'a', batch_size=3)
    _, second = confirmed(client)
    b = add(queue, second, 'b')
    queue.tick()
    prompt = queue.remote.current
    queue.remote.histories[prompt] = {'status': {'status_str': 'error', 'messages': [
        ['execution_error', {'exception_type': 'torch.OutOfMemoryError'}]]}}
    queue.tick()
    assert queue.current_data(a)['status'] == 'recovering'
    queue.tick()  # targeted cancel
    assert queue.remote.cancels == [prompt]
    queue.tick()  # confirm cancellation -> skip this script
    assert queue.current_data(a)['status'] == 'oom'
    assert queue.current_data(a)['oom']['kind'] == 'confirmed_oom'
    queue.tick()
    assert queue.snapshot()['current']['id'] == b
    assert len(queue.remote.submissions) == 2
    assert any(item['kind'] == 'comfy.confirmed_oom'
               for item in queue.service.db.runtime.query(kind='comfy.confirmed_oom'))


def test_stuck_cancel_restart_is_scoped_and_waits_for_ready(client, queue, monkeypatch):
    _, card = confirmed(client)
    id = add(queue, card)
    queue.tick()
    job = queue.current_data(id)
    queue.remote.ignore_cancel = True
    queue.begin_recovery(job, {'reason': 'test'}, suspected=True)
    queue.tick()
    job = queue.current_data(id)
    queue.change(id, recovery={**job['recovery'], 'cancelled_at': time.time()-60})
    restarts = []
    monkeypatch.setattr(queue.recovery, 'restart', lambda: restarts.append(True) or {'pid': 100})
    queue.remote.foreign = True
    queue.tick()
    assert queue.snapshot()['paused'] and not restarts
    queue.remote.foreign = False
    queue.control(QueueControl(paused=False))
    queue.tick()
    assert restarts == [True]
    assert queue.current_data(id)['status'] == 'recovering'
    queue.remote.current = None
    queue.tick()
    assert queue.current_data(id)['status'] == 'oom'


def test_waits_for_foreign_queue_and_paused_state(client, queue):
    _, card = confirmed(client)
    add(queue, card)
    queue.remote.foreign = True
    queue.tick()
    assert not queue.remote.submissions and queue.snapshot()['queued']
    queue.remote.foreign = False
    queue.control(QueueControl(paused=True))
    queue.tick()
    assert not queue.remote.submissions


def test_gpu_window_excludes_idle_normal_missing_and_gaps():
    config = {**DEFAULTS, 'gpu_warmup_seconds': 2, 'gpu_window_seconds': 6, 'poll_seconds': 2}
    monitor = GpuWindow(config)
    abnormal = {'utilization': 99., 'power_w': 80., 'memory_used_mb': 16000}
    assert monitor.observe(0, abnormal, False) is None
    for now in (20, 22, 24):
        assert monitor.observe(now, abnormal, True) is None
    assert monitor.observe(26, None, True) is None
    assert monitor.observe(28, abnormal, True) is None
    assert monitor.observe(30, {**abnormal, 'power_w': 150}, True) is None
    for now in (32, 34, 36):
        assert monitor.observe(now, abnormal, True) is None
    evidence = monitor.observe(38, abnormal, True)
    assert evidence and evidence['duration_seconds'] == 6
    assert evidence['mean_utilization'] == 99
    assert monitor.observe(50, abnormal, True) is None  # 采样中断不能拼接
    assert monitor.observe(52, abnormal, False) is None
    assert not monitor.samples


def test_render_preserves_parameters_and_rejects_duration(monkeypatch):
    seeds = iter([0, 2**64 - 1])
    def random_seed(bits):
        assert bits == 64
        return next(seeds)
    monkeypatch.setattr('backend.comfy_workflow.secrets.randbits', random_seed)
    t = template()
    script = {'prompt': 'new prompt', 'target_seconds': 5}
    a = render_workflow(t, script, 'first.png', 'last.png')
    b = render_workflow(t, script, 'first.png', 'last.png')
    assert a['9']['inputs']['noise_seed'] == 0
    assert b['9']['inputs']['noise_seed'] == 2**64 - 1
    assert t['graph']['9']['inputs']['noise_seed'] == 42
    assert a['185'] == b['185'] and a['185']['inputs']['megapixels'] == .4
    assert a['185']['inputs']['first_frame'] == 'first.png'
    assert a['185']['inputs']['last_frame'] == 'last.png'
    assert a['185']['inputs']['main_mode'] == 'text_keyframes'
    assert t['graph']['185']['inputs']['prompt'] == ''
    for seconds in (1, 2.5, 31):
        with pytest.raises(ValueError, match='整数'):
            render_workflow(t, {**script, 'target_seconds': seconds}, '', '')


def test_file_paths_and_configuration_are_bounded():
    assert safe_file({'filename': 'a.mp4', 'subfolder': 'MiniMaxH3', 'type': 'output'}) == 'MiniMaxH3/a.mp4'
    assert safe_file({'filename': 'a.mp4', 'subfolder': '第一集\\段01', 'type': 'output'}) == '第一集/段01/a.mp4'
    for file in ({'filename': '../a'}, {'filename': 'a', 'subfolder': '../x'}, {'filename': 'C:\\x'},
                 {'filename': 'a.mp4', 'subfolder': '..\\x', 'type': 'output'}):
        with pytest.raises(ValueError):
            safe_file(file)
    with pytest.raises(ValueError):
        settings({'comfyui': {'endpoint': 'http://example.com:8190'}})
    with pytest.raises(ValueError):
        settings({'comfyui': {'gpu_window_seconds': 1}})


def test_api_default_count_and_control_security(client, queue):
    _, card = confirmed(client)
    r = client.post('/api/comfyui/cards/'+card['id']+'/generate',
                    json={'version': card['version']}, headers={'Idempotency-Key': 'api'})
    assert r.status_code == 200 and r.json()['batch_size'] == 2
    r = client.post('/api/comfyui/cards/'+card['id']+'/generate',
                    json={'version': card['version'], 'batch_size': True}, headers={'Idempotency-Key': 'bool'})
    assert r.status_code == 422
    r = client.put('/api/comfyui/queue/control', json={'paused': True}, headers={'x-control-token': 'wrong'})
    assert r.status_code == 403


def test_compiler_resolves_virtual_links_bypasses_combat_and_strips_old_state():
    def node(id, type, widgets=None, inputs=None, outputs=None):
        return {'id': id, 'type': type, 'mode': 0, 'widgets_values_named': widgets or {},
                'inputs': inputs or [], 'outputs': outputs or [{'type': 'MODEL'}]}
    combat_names = ['Motion_Repair_V2.safetensors', 'H3_Combat_V2.safetensors',
                    'H3_Fight_Flow_V1.safetensors', 'motion_speed_slider_mmh3_v1.1.safetensors']
    nodes = [node(185, 'MiniMaxH3IntegrationGH', {'prompt': 'old', 'gh_state_json': 'old media',
                  'first_frame': 'old.png', 'last_frame': '', 'ref_image_size': 'match', 'megapixels': .4}),
             node(78, 'UNETLoader', {'unet_name': 'user-model'}),
             node(275, 'LoraLoaderModelOnly', {'lora_name': 'deoil', 'strength_model': .45}, [{'name': 'model', 'link': 1}]),
             node(117, 'SetNode', {'Constant': 'input'}, [{'name': 'any', 'link': 6}]),
             node(118, 'GetNode', {'Constant': 'input'}),
             node(12, 'VHS_VideoCombine', {'crf': 19}, [{'name': 'images', 'link': 7}]),
             node(207, 'VHS_VideoCombine', {'crf': 19}, [{'name': 'images', 'link': 8}, {'name': 'model', 'link': 9}])]
    links = [[1, 78, 0, 275, 0, 'MODEL'], [6, 185, 0, 117, 0, 'MiniMax'],
             [7, 118, 0, 12, 0, 'IMAGE'], [8, 118, 0, 207, 0, 'IMAGE'], [9, 270, 0, 207, 1, 'MODEL']]
    previous = 275
    for index, name in enumerate(combat_names, 267):
        link = index + 100
        nodes.append(node(index, 'LoraLoaderModelOnly', {'lora_name': name, 'strength_model': .5},
                          [{'name': 'model', 'link': link, 'type': 'MODEL'}]))
        links.append([link, previous, 0, index, 0, 'MODEL'])
        previous = index
    info = {kind: {'input': {'required': {}, 'optional': {}}} for kind in (
        'MiniMaxH3IntegrationGH', 'UNETLoader', 'LoraLoaderModelOnly', 'VHS_VideoCombine')}
    info['MiniMaxH3IntegrationGH']['input']['required'] = {k: ['STRING', {'default': ''}]
        for k in ('prompt', 'gh_state_json', 'first_frame', 'last_frame', 'ref_image_size', 'megapixels')}
    info['UNETLoader']['input']['required'] = {'unet_name': ['STRING']}
    info['LoraLoaderModelOnly']['input']['required'] = {'model': ['MODEL'], 'lora_name': ['STRING'], 'strength_model': ['FLOAT']}
    workflow = {'nodes': nodes, 'links': links}
    frozen = copy.deepcopy(workflow)
    compiled = compile_workflow(workflow, info)
    graph = compiled['graph']
    assert not set(graph) & {'267', '268', '269', '270', '117', '118'}
    assert graph['207']['inputs']['model'] == ['275', 0]
    assert graph['275']['inputs']['strength_model'] == .45
    assert graph['185']['inputs']['ref_image_size'] == 'match'
    assert graph['185']['inputs']['gh_state_json'] == graph['185']['inputs']['first_frame'] == ''
    assert graph['207']['inputs']['crf'] == 19
    assert workflow == frozen


def test_gpu_monitor_can_trigger_without_any_comfy_http(client, queue, monkeypatch):
    _, card = confirmed(client)
    id = add(queue, card)
    queue.tick()
    job = queue.current_data(id)
    queue.running_target = (id, job['prompt_id'])
    monkeypatch.setattr('backend.comfy_queue.sample_gpu', lambda _: {'utilization': 99, 'power_w': 80})
    monkeypatch.setattr(queue.gpu, 'observe', lambda *_: {'reason': 'test_window'})
    captured = []
    def recovery(job, evidence, suspected):
        captured.append((job['id'], evidence, suspected))
        queue.stop.set()
    monkeypatch.setattr(queue, 'begin_recovery', recovery)
    # 若监控依赖HTTP，这里会立刻失败。
    monkeypatch.setattr(queue.remote, 'queue', lambda: pytest.fail('GPU monitor called HTTP'))
    thread = threading.Thread(target=queue.monitor_loop)
    thread.start()
    thread.join(timeout=2)
    assert not thread.is_alive() and captured == [(id, {'reason': 'test_window'}, True)]


def test_http_hang_after_suspected_oom_restarts_using_last_exclusive_queue(client, queue, monkeypatch):
    _, card = confirmed(client)
    id = add(queue, card)
    queue.tick()
    queue.tick()  # 保存远端正在执行的独占队列快照
    queue.begin_recovery(queue.current_data(id), {'reason': 'test_window'}, suspected=True)
    job = queue.current_data(id)
    queue.change(id, recovery={**job['recovery'], 'started_at': time.time()-60})
    def unavailable():
        raise httpx.ConnectTimeout('comfy hung')
    monkeypatch.setattr(queue.remote, 'queue', unavailable)
    restarted = []
    monkeypatch.setattr(queue.recovery, 'restart', lambda: restarted.append(True) or {'pid': 100})
    queue.tick()
    assert restarted == [True]
    assert queue.current_data(id)['recovery']['stage'] == 'restarting'


def test_recovery_failure_pauses_and_never_starts_next(client, queue, monkeypatch):
    _, card = confirmed(client)
    id = add(queue, card)
    queue.tick()
    queue.remote.ignore_cancel = True
    queue.begin_recovery(queue.current_data(id), {'reason': 'test'}, suspected=True)
    queue.tick()
    job = queue.current_data(id)
    queue.change(id, recovery={**job['recovery'], 'cancelled_at': time.time()-60})
    def fail():
        raise ValueError('wrong process')
    monkeypatch.setattr(queue.recovery, 'restart', fail)
    queue.tick()
    assert queue.snapshot()['paused']
    assert queue.current_data(id)['status'] == 'recovering'
    queue.tick()
    assert len(queue.remote.submissions) == 1


@pytest.mark.parametrize('status', ['preparing', 'submitting', 'unknown', 'running', 'recovering', 'collecting', 'download_failed'])
def test_offline_generation_never_blocks_new_live_session(client, queue, monkeypatch, status):
    _, card = confirmed(client)
    id = add(queue, card)
    queue.tick()
    queue.change(id, status)
    r = client.post('/api/sessions/start', headers={'Idempotency-Key': 'live-during-offline'})
    assert r.status_code == 200, r.text
    assert r.json()['status'] == 'running'
    assert queue.snapshot()['deferred_for_live'] and not queue.snapshot()['paused']
    before = queue.current_data(id)
    monkeypatch.setattr(queue.remote, 'queue', lambda: (_ for _ in ()).throw(AssertionError('直播期间不推进远端任务')))
    queue.tick()
    queue.begin_recovery(before, {'reason': 'test'}, suspected=True)
    queue.restart_process(before, {})
    assert queue.current_data(id)['status'] == status
    assert not queue.remote.cancels
    assert len(queue.remote.submissions) == 1


def test_live_session_defers_collection_and_next_run_until_end(client, queue):
    _, card = confirmed(client)
    id = add(queue, card)
    queue.tick()
    queue.remote.complete()
    queue.tick()
    assert queue.current_data(id)['status'] == 'collecting'
    session = client.service.start('defer-collection')
    for _ in range(3):
        queue.tick()
    assert not queue.remote.downloads and len(queue.remote.submissions) == 1
    assert queue.current_data(id)['asset_ids'] == []
    with client.service.db.transaction() as db:
        live = db.get(Entity, session['id'])
        assert live.data['speaking_pool'] == session['speaking_pool']
    client.service.command('end')
    assert not queue.snapshot()['deferred_for_live']
    queue.tick()
    assert queue.current_data(id)['finished'] == 1
    assert len(queue.remote.downloads) == 1 and len(queue.remote.submissions) == 2
    finish_one(queue)
    assert queue.current_data(id)['status'] == 'completed'


def test_session_started_during_download_keeps_result_for_later(client, queue, monkeypatch):
    _, card = confirmed(client)
    id = add(queue, card, batch_size=1)
    queue.tick()
    queue.remote.complete()
    queue.tick()
    original = queue.remote.download
    def start_during_download(*args):
        client.service.start('download-race')
        return original(*args)
    monkeypatch.setattr(queue.remote, 'download', start_during_download)
    queue.tick()
    assert queue.current_data(id)['status'] == 'collecting'
    assert not queue.current_data(id)['asset_ids']
    assert not queue.current_data(id).get('error')
    client.service.command('end')
    monkeypatch.setattr(queue.remote, 'download', original)
    queue.tick()
    assert queue.current_data(id)['status'] == 'completed'


def test_live_session_keeps_queued_job_waiting(client, queue):
    _, card = confirmed(client)
    id = add(queue, card)
    client.service.start('queued-during-live')
    queue.tick()
    assert queue.current_data(id)['status'] == 'queued' and not queue.remote.submissions
    client.service.command('end')
    queue.tick()
    assert queue.current_data(id)['status'] == 'running' and len(queue.remote.submissions) == 1


def test_removed_waiting_job_never_dispatches_even_during_remote_idle_check(client, queue, monkeypatch):
    _, card = confirmed(client)
    job_id = add(queue, card)

    def idle_after_remove():
        queue.edit(QueueEdit(version=queue.snapshot()['version'], delete_ids=[job_id]))
        return {'queue_running': [], 'queue_pending': []}

    monkeypatch.setattr(queue.remote, 'queue', idle_after_remove)
    queue.tick()  # 已选中候选，但等待远端空闲响应时被用户移除。
    queue.tick()
    assert queue.current_data(job_id)['status'] == 'cancelled'
    assert queue.snapshot()['queued'] == []
    assert queue.snapshot()['current'] is None
    assert queue.remote.uploads == []
    assert queue.remote.submissions == []
