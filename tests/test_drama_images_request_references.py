"""隔离回归：分镜台参考图占位的来源需求核对与未生成母版的输入判等。

只使用内存 SQLite 和本地临时存储；入队用桩函数模拟，不调用 ComfyUI、
不发起真实 HTTP、不连接真实后端、不写生产库。
"""
import io
import threading
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, Database, Entity
from backend.drama import pipeline_images as images
from backend.drama.service import DramaService
from backend.storage import LocalStore

PNG = b'\x89PNG\r\n\x1a\n' + b'fake-image-bytes'
# 第一集 12 个图位：3 张母版 + 9 张关键帧；分镜段按播放顺序覆盖这些镜号。
EPISODE_ONE_SEGMENTS = [
    ('seg-1', ['S01', 'S02']), ('seg-2', ['S03']), ('seg-3', ['S04', 'S05']),
    ('seg-4', ['S06', 'S07']), ('seg-5', ['S08']), ('seg-6', ['S09', 'S10']),
    ('seg-7', ['S11']), ('seg-8', ['S12']),
]
MASTERS = {'S01': 'S01-M1', 'S06': 'S06-M1', 'S09': 'S09-M1'}
FRAMES = ['S02', 'S03', 'S04', 'S05', 'S07', 'S08', 'S10', 'S11', 'S12']


@pytest.fixture(autouse=True)
def no_real_process_or_network(monkeypatch):
    """隔离护栏：真实进程启动、外部网络连接直接失败。"""
    import socket
    import subprocess

    def blocked(*args, **kwargs):
        raise AssertionError('隔离测试禁止启动真实进程或连接外部网络')

    original_connect = socket.socket.connect
    loopback = ('127.0.0.1', '::1', 'localhost')

    def guarded_connect(self, address):
        host = address[0] if isinstance(address, tuple) and address else None
        if host not in loopback:
            raise AssertionError('隔离测试禁止连接外部网络：%r' % (address,))
        return original_connect(self, address)

    monkeypatch.setattr(subprocess, 'Popen', blocked)
    monkeypatch.setattr(subprocess, 'run', blocked)
    monkeypatch.setattr(socket, 'create_connection', blocked)
    monkeypatch.setattr(socket.socket, 'connect', guarded_connect)
    yield


@pytest.fixture()
def env(tmp_path):
    engine = create_engine('sqlite://', poolclass=StaticPool,
                           connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    store = LocalStore(tmp_path / 'objects')
    service = SimpleNamespace(db=database, store=store, lock=threading.RLock(), config={})
    drama = DramaService(service)
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '测试项目'}, id='project')
        database.add(db, 'drama_project', {'name': '另一项目'}, id='other')
        database.add(db, 'drama_episode', {'no': 1}, parent='project', id='episode')
        database.add(db, 'drama_episode', {'no': 2}, parent='project', id='episode2')
        database.add(db, 'drama_scene', {'no': 1, 'title': '场01'}, parent='episode', id='scene')
        for index, (segment_id, shots) in enumerate(EPISODE_ONE_SEGMENTS, 1):
            coverage = [{'shot': shot, 'start': position * 3000,
                         'end': (position + 1) * 3000, 'source_duration': 3000}
                        for position, shot in enumerate(shots)]
            database.add(db, 'drama_segment', {
                'no': index, 'order': index, 'duration': len(shots) * 3, 'scene_id': 'scene',
                'shot_coverage': coverage, 'keyframes': [],
            }, parent='episode', id=segment_id)
        database.add(db, 'drama_segment', {
            'no': 1, 'order': 1, 'duration': 3, 'scene_id': 'scene',
            'shot_coverage': [{'shot': 'S01', 'start': 0, 'end': 3000,
                               'source_duration': 3000}],
            'keyframes': [],
        }, parent='episode2', id='seg-9')
    yield SimpleNamespace(engine=engine, db=database, store=store, service=service, drama=drama)
    engine.dispose()


def add_file(env, raw=PNG):
    return env.store.put(io.BytesIO(raw), 10 * 1024 * 1024)


def segment_for(shot):
    for segment_id, shots in EPISODE_ONE_SEGMENTS:
        if shot in shots:
            return segment_id
    return 'seg-1'


def add_request(env, request_id, *, shot='S01', frame=1, prompt='镜头提示词',
                references=None, status='pending', image_no=None, extra=None,
                episode_id='episode'):
    segment_id = 'seg-9' if episode_id == 'episode2' else segment_for(shot)
    with env.db.transaction() as db:
        env.db.add(db, 'drama_asset', {
            'type': '场景', 'name': request_id, 'mime': '', 'media_key': '',
            'image_no': image_no or request_id, 'cat1': '场景', 'desc': '',
            'owner': '', 'use': '', 'gen_prompt': ''},
            'pending', parent='project', id='placeholder-' + request_id)
        data = {'project_id': 'project', 'episode_id': episode_id,
                'segment_ids': [segment_id], 'type': '场景', 'cat1': '场景',
                'name': request_id, 'need': '需要图片', 'desc': '说明',
                'gen_prompt': prompt, 'gen_mode': 'text_to_image',
                'negative_prompt': '', 'source_prompt': '',
                'image_no': image_no or request_id, 'shot': shot, 'frame': frame,
                'asset_id': 'placeholder-' + request_id, 'references': references or [],
                'image_workflow_id': '', 'image_width': 1920, 'image_height': 1080,
                'asset_purpose': ''}
        data.update(extra or {})
        env.db.add(db, 'drama_asset_request', data, status, parent=segment_id, id=request_id)


def mark_candidate(env, request_id, *, adopted=False, effective_version=None):
    stored = add_file(env)
    with env.db.transaction() as db:
        row = db.get(Entity, request_id)
        asset_id = row.data.get('asset_id')
        asset = db.get(Entity, asset_id) if asset_id else None
        if asset is None:
            env.db.add(db, 'drama_asset', {
                'type': '场景', 'name': request_id, 'mime': 'image/png',
                'media_key': stored['key'], 'checksum': stored['checksum'],
                'image_no': request_id, 'cat1': '场景'}, 'active',
                parent='project', id='asset-' + request_id)
            asset_id = 'asset-' + request_id
            asset = db.get(Entity, asset_id)
        env.db.change(asset, {**asset.data, 'media_key': stored['key'], 'mime': 'image/png',
                              'checksum': stored['checksum']}, 'active')
        data = {**row.data, 'candidate_asset_id': asset.id,
                'candidate_media_key': stored['key'], 'candidate_mime': 'image/png',
                'generation_status': 'uploaded',
                'generated_at': '2026-12-13T10:00:00+08:00'}
        if effective_version is not None:
            data['effective_version'] = effective_version
        if adopted:
            data.update(resolved_asset_id=asset.id, generation_status='generated')
            segment_id = (row.data.get('segment_ids') or ['seg-1'])[0]
            segment = db.get(Entity, segment_id)
            shot, frame = row.data.get('shot') or 'S01', row.data.get('frame') or 1
            frames = [entry for entry in segment.data.get('keyframes') or []
                      if not (entry.get('current')
                              and (entry.get('shot') or '', entry.get('frame') or 1) == (shot, frame))]
            frames.append({'id': 'kf-' + request_id, 'segment_id': segment_id, 'shot': shot,
                           'frame': frame, 'current': True, 'status': 'confirmed',
                           'image': {'asset_id': asset.id, 'media_key': stored['key'],
                                     'mime': 'image/png'},
                           'references': [], 'notes': [],
                           'created': '2026-12-13T10:00:00+08:00'})
            env.db.change(segment, {**segment.data, 'keyframes': frames})
        env.db.change(row, data, status='resolved' if adopted else 'pending')
    return {'asset_id': asset_id, 'media_key': stored['key']}


def add_job(env, request_id, *, job_id=None, prompt='镜头提示词', references=None):
    with env.db.transaction() as db:
        env.db.add(db, 'drama_job', {
            'request_id': request_id, 'kind': 'image', 'prompt_text': prompt,
            'gen_mode': 'text_to_image', 'references': references or [],
            'results': [], 'params': {'width': 1920, 'height': 1080}},
            'completed', parent='project', id=job_id or ('job-' + request_id))


def view(env, episode_id='episode'):
    with env.db.transaction() as db:
        rows = images.image_request_view(env.drama, db, episode_id)
    return {item['request_id']: item for item in rows}


def dependency(env, request_id, purpose='母版参考', order=1):
    return {'request_id': request_id, 'purpose': purpose, 'order': order}


def add_episode_one(env):
    """按第一集实际登记补齐 3 张母版与 9 张关键帧。"""
    for shot, image_no in MASTERS.items():
        add_request(env, 'master-' + shot, shot=shot, image_no=image_no,
                    extra={'asset_purpose': '母版'})
    for shot in FRAMES:
        master_shot = 'S01' if shot < 'S06' else ('S06' if shot < 'S09' else 'S09')
        add_request(env, 'frame-' + shot, image_no=shot + '-K1', shot=shot,
                    references=[dependency(env, 'master-' + master_shot)])
    # 一张关键帧同时依赖两张母版，顺序与用途原样保留。
    with env.db.transaction() as db:
        row = db.get(Entity, 'frame-S03')
        refs = [dependency(env, 'master-S01', '母版参考', 1),
                dependency(env, 'master-S06', '构图参考', 2)]
        env.db.change(row, {**row.data, 'references': refs})


def test_episode_one_references_keep_source_and_explain_what_is_awaited(env):
    add_episode_one(env)
    items = view(env)
    assert len(items) == 12
    for shot, image_no in MASTERS.items():
        master = items['master-' + shot]
        assert master['image_no'] == image_no
        assert master['references'] == []
        assert master['selectable'] is True
    frames = [items['frame-' + shot] for shot in FRAMES]
    assert len(frames) == 9
    for shot in FRAMES:
        item = items['frame-' + shot]
        master_shot = 'S01' if shot < 'S06' else ('S06' if shot < 'S09' else 'S09')
        expected = MASTERS[master_shot]
        assert item['status'] == 'blocked'
        assert item['selectable'] is False
        assert expected in item['selectable_reason']
        allowed = {'S01-M1', 'S06-M1'} if shot == 'S03' else {expected}
        for reference in item['references']:
            assert reference['request_id'].startswith('master-')
            assert reference['state'] == 'pending'
            assert reference['source_image_no'] in allowed
            assert reference['status_label'] == '待生成'
            assert reference['source_image_no'] in reference['reason']
            # 未出图时允许素材为空，来源需求身份仍然保留。
            assert reference['asset_id'] == '' and not reference['media_key']
    multi = items['frame-S03']['references']
    assert [row['request_id'] for row in multi] == ['master-S01', 'master-S06']
    assert [row['order'] for row in multi] == [1, 2]
    assert [row['purpose'] for row in multi] == ['母版参考', '构图参考']
    assert 'S01-M1' in items['frame-S03']['selectable_reason']
    assert 'S06-M1' in items['frame-S03']['selectable_reason']


def test_reference_states_explain_missing_invalid_cycle_pending_and_replaced(env):
    add_request(env, 'generated', shot='S01', image_no='S01-M1')
    mark_candidate(env, 'generated', adopted=True)
    add_request(env, 'pending-master', shot='S06', image_no='S06-M1')
    add_request(env, 'deleted-master', status='deleted', image_no='S07-M1')
    add_request(env, 'removed-master', status='merged', image_no='S08-M1',
                extra={'timeline_removed': True})
    add_request(env, 'cycle-a', shot='S09', image_no='S09-M1',
                references=[dependency(env, 'cycle-b')])
    add_request(env, 'cycle-b', shot='S10', image_no='S10-M1',
                references=[dependency(env, 'cycle-a')])
    add_request(env, 'replaced-master', shot='S01', frame=2, image_no='S01-M2')
    old = mark_candidate(env, 'replaced-master', adopted=True)
    with env.db.transaction() as db:
        row = db.get(Entity, 'replaced-master')
        old_asset = db.get(Entity, old['asset_id'])
        # 来源需求换成新版本：当前生效版本高于参考记录里的版本。
        env.db.change(row, {**row.data,
                            'effective_version': int(old_asset.version) + 1}, row.status)
    add_request(env, 'ref-ok', shot='S02', references=[dependency(env, 'generated')])
    add_request(env, 'ref-pending', shot='S03', references=[dependency(env, 'pending-master')])
    add_request(env, 'ref-deleted', shot='S04', references=[dependency(env, 'deleted-master')])
    add_request(env, 'ref-removed', shot='S05', references=[dependency(env, 'removed-master')])
    add_request(env, 'ref-cycle', shot='S11', references=[dependency(env, 'cycle-a')])
    add_request(env, 'ref-replaced', shot='S12', references=[
        {'request_id': 'replaced-master', 'asset_id': old['asset_id'],
         'purpose': '旧版本母版'}])
    add_request(env, 'ref-no-source', shot='S01', frame=3, references=[
        {'request_id': 'no-such-request', 'purpose': '缺失来源'},
        {'asset_id': 'no-such-asset', 'purpose': '不存在素材'}])

    items = view(env)
    by_state = {}
    for request_id in ('ref-ok', 'ref-pending', 'ref-deleted', 'ref-removed',
                       'ref-cycle', 'ref-replaced', 'ref-no-source'):
        for reference in items[request_id]['references']:
            by_state.setdefault(reference['state'], []).append(reference)
    assert set(by_state) == {'resolved', 'pending', 'invalid', 'cycle', 'missing'}
    resolved = by_state['resolved'][0]
    assert resolved['asset_id'] == old['asset_id'] or resolved['asset_id']
    assert resolved['media_key'] and resolved['version'] is not None
    assert resolved['status_label'] == '已生效'
    invalid_reasons = '；'.join(row['reason'] for row in by_state['invalid'])
    assert '已删除或撤出时间轴' in invalid_reasons
    assert '换成新版本' in invalid_reasons
    assert any('循环引用' in row['reason'] for row in by_state['cycle'])
    assert any('生成生效' in row['reason'] for row in by_state['pending'])
    missing_reasons = '；'.join(row['reason'] for row in by_state['missing'])
    assert '无法核对' in missing_reasons and '没有可用素材' in missing_reasons
    assert items['ref-ok']['selectable'] is True
    assert items['ref-pending']['selectable'] is False
    assert items['ref-cycle']['selectable'] is False
    assert '循环引用' in items['ref-cycle']['selectable_reason']
    assert items['ref-replaced']['selectable'] is False
    assert '换成新版本' in items['ref-replaced']['selectable_reason']


def test_reference_source_outside_episode_loaded_once_and_filtered_by_project(env):
    add_request(env, 'master-next', shot='S01', episode_id='episode2', image_no='EP2-S01-M1')
    add_request(env, 'master-other', shot='S01', episode_id='episode2', image_no='OTHER-M1',
                extra={'project_id': 'other'})
    add_request(env, 'local', shot='S02', references=[
        dependency(env, 'master-next'), dependency(env, 'master-other')])

    calls = []
    original = images._reference_source_index

    def counting(db, project_id, requests, cache):
        calls.append((project_id, [row.id for row in requests]))
        return original(db, project_id, requests, cache)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(images, '_reference_source_index', counting)
        items = view(env)
    # 跨集来源只按项目批量核对一次，不逐条查库。
    assert len(calls) == 1 and calls[0][0] == 'project'
    assert calls[0][1] == ['local']
    cross, hidden = items['local']['references']
    assert cross['state'] == 'pending' and cross['source_image_no'] == 'EP2-S01-M1'
    assert 'EP2-S01-M1' in cross['reason']
    assert hidden['source_image_no'] == ''
    assert '无法核对' in hidden['reason']


def test_two_ungenerated_masters_are_not_treated_as_same_input(env):
    add_request(env, 'master-a', shot='S01', image_no='S01-M1')
    add_request(env, 'master-b', shot='S06', image_no='S06-M1')
    add_request(env, 'A', shot='S02', references=[dependency(env, 'master-a')])
    add_request(env, 'B', shot='S03', references=[dependency(env, 'master-b')])
    mark_candidate(env, 'A', adopted=True)

    with env.db.transaction() as db:
        signature_a = images.image_signature(db, db.get(Entity, 'A'))
        signature_b = images.image_signature(db, db.get(Entity, 'B'))
    assert signature_a != signature_b

    result = images.batch_submit_images(
        env.drama, 'episode', {'items': [{'request_id': 'B'}], 'engine': 'comfyui'},
        lambda request_id, options: {'id': 'job-' + request_id})
    # 不能把等待另一张母版的图当作 A 的复用结果。
    assert result['reused'] == []
    assert result['tasks'] == []
    skipped = {item['request_id']: item for item in result['skipped']}
    assert skipped['B']['code'] == 'DEPENDENCY_BLOCKED'
    assert 'S06-M1' in skipped['B']['reason']


def test_generated_master_reference_still_dedupes_identical_requirements(env):
    add_request(env, 'master', shot='S01', image_no='S01-M1')
    mark_candidate(env, 'master', adopted=True)
    add_request(env, 'C', shot='S02', references=[dependency(env, 'master')])
    add_request(env, 'D', shot='S03', references=[
        dependency(env, 'master', '母版参考', 1), dependency(env, 'master', '重复引用', 2)])
    with env.db.transaction() as db:
        signature_c = images.image_signature(db, db.get(Entity, 'C'))
        signature_d = images.image_signature(db, db.get(Entity, 'D'))
    # 已解析分支仍按实际素材+版本判等；重复登记的引用不被悄悄合并。
    assert signature_c != signature_d
    add_request(env, 'E', shot='S04', references=[dependency(env, 'master')])
    calls = []

    def enqueue(request_id, options):
        calls.append((request_id, options))
        return {'id': 'job-' + request_id}

    result = images.batch_submit_images(
        env.drama, 'episode', {'items': [{'request_id': 'C'}, {'request_id': 'E'}],
                               'engine': 'comfyui', 'dedupe_key': 'batch-1'}, enqueue)
    assert result['total'] == 1 and calls == [('C', {'rerun': False, 'batch': True})]
    assert result['tasks'][0]['covers'] == ['C', 'E']
    assert result['reused'] == [] and result['skipped'] == []


def test_old_generation_record_without_reference_basis_only_needs_review(env):
    add_request(env, 'old', shot='S01', image_no='S01-M1')
    mark_candidate(env, 'old', adopted=True)
    add_request(env, 'downstream', shot='S02', references=[dependency(env, 'old')])
    # 旧生成记录只存了提示词，没留参考依据。
    add_job(env, 'downstream')
    with env.db.transaction() as db:
        decision, reason = images._compare_generation(db, db.get(Entity, 'downstream'))
    assert decision == 'needs_review'
    assert '缺少参考图依据' in reason
    # 不据此批量作废历史成品：原成品与生效状态保持不变。
    items = view(env)
    assert items['old']['status'] == 'adopted'
    assert items['old']['actual'] and items['old']['actual']['media_key']


def test_changed_generation_record_is_marked_redo(env):
    add_request(env, 'same', shot='S01')
    add_job(env, 'same')
    add_request(env, 'changed', shot='S02')
    add_job(env, 'changed', prompt='已经改过的提示词')
    with env.db.transaction() as db:
        assert images._compare_generation(db, db.get(Entity, 'same'))[0] == 'reuse'
        decision, reason = images._compare_generation(db, db.get(Entity, 'changed'))
    assert decision == 'redo' and '提示词' in reason


def _coast_reference_inputs(env):
    from PIL import Image
    refs, originals = [], []
    for name, color in [('夏海', 'navy'), ('未晴', 'red'), ('海岸', 'teal')]:
        stream = io.BytesIO()
        Image.new('RGB', (32, 16), color).save(stream, 'PNG')
        original = stream.getvalue()
        file = add_file(env, original)
        with env.db.transaction() as db:
            env.db.add(db, 'drama_asset', {
                'type': '场景', 'name': name, 'mime': 'image/png',
                'media_key': file['key'], 'checksum': file['checksum'], 'input_name': name + '.png',
            }, 'active', parent='project', id='asset-' + name)
        refs.append({'asset_id': 'asset-' + name, 'purpose': name, **(
            {'repaint_base': True} if name == '海岸' else {})})
        originals.append(original)
    return refs, originals


def test_ordinary_registration_and_edit_recheck_actual_order(env):
    from backend.drama.service import DramaError

    refs, _ = _coast_reference_inputs(env)
    payload = {'type': '场景', 'cat1': '场景', 'need': '双人镜', 'desc': '海岸',
               'image_no': 'S12-K1', 'shot': 'S12', 'gen_mode': 'reference_to_image',
               'gen_prompt': '图1：海岸\n图2：夏海\n图3：未晴', 'references': refs}
    with pytest.raises(DramaError, match='按实际参考顺序逐行声明') as error:
        with env.db.transaction() as db:
            env.drama.create_asset_request(db, 'seg-8', payload)
    assert error.value.extra['reference_slots'][0]['asset_id'] == 'asset-夏海'
    with env.db.transaction() as db:
        pending = env.drama.create_asset_request(db, 'seg-8', {
            **payload, 'gen_prompt': '图1：夏海\n图2：未晴\n图3：海岸\n两人站在岸边。'})
    with pytest.raises(DramaError, match='同时提交'):
        with env.db.transaction() as db:
            env.drama.update_asset_request(db, pending['id'], {'references': refs[::-1]})
    with pytest.raises(DramaError, match='按实际参考顺序逐行声明'):
        with env.db.transaction() as db:
            env.drama.update_asset_request(db, pending['id'], {
                'references': refs[::-1], 'gen_prompt': pending['gen_prompt']})
    with env.db.transaction() as db:
        edited = env.drama.update_asset_request(db, pending['id'], {
            'references': refs[::-1], 'gen_prompt': '图1：海岸\n图2：未晴\n图3：夏海\n两人在岸边。'})
    assert edited['references'][0]['repaint_base'] is True


def test_coast_request_only_uploads_noise_for_designated_base_and_generates_at_2k(env, monkeypatch):
    from backend.drama.queue import DramaQueue, WorkflowError
    from backend.drama.service import DramaError

    refs, originals = _coast_reference_inputs(env)
    template = 'v162-h3-scene-reference'
    payload = {'type': '场景', 'cat1': '场景', 'need': '双人镜', 'desc': '海岸',
               'image_no': 'S12-K1', 'shot': 'S12', 'gen_mode': 'reference_to_image',
               'gen_prompt': '图1：夏海\n图2：未晴\n图3：海岸\n两人在海岸对话。',
               'references': refs, 'image_workflow_id': template}
    with env.db.transaction() as db:
        project = db.get(Entity, 'project')
        env.db.change(project, {**project.data, 'format': '竖屏'})
        request = env.drama.create_asset_request(db, 'seg-8', payload)
    add_request(env, 'legacy-wrong', shot='S11', prompt='图1：海岸\n图2：夏海',
                references=refs, extra={'gen_mode': 'reference_to_image', 'image_workflow_id': template})

    uploaded, submits = [], []
    def upload(stream, name):
        uploaded.append((name, stream.read()))
        return 'fake/' + name

    queue = DramaQueue.__new__(DramaQueue)
    queue.service = env.service
    monkeypatch.setattr(env.db, 'event', lambda *args, **kwargs: None)
    env.service.active = lambda db: False
    queue.config = {'enabled': True}
    queue.wake = threading.Event()
    queue.wake_peers = lambda: None
    queue.live_active = lambda: False
    queue.dispatch_allowed = lambda db: (True, '')
    queue.image_output_prefix = lambda job: 'tests/no_real_render'
    queue.submit = submits.append
    queue.fail = lambda job_id, reason: pytest.fail(reason)
    queue.remote = SimpleNamespace(upload=upload, request=lambda method, path: {path.rsplit('/', 1)[-1]: {}})
    with pytest.raises(DramaError, match='按实际参考顺序逐行声明'):
        queue.enqueue_image('legacy-wrong')
    assert uploaded == []
    queued = queue.enqueue_image(request['id'])
    with env.db.transaction() as db:
        row = db.get(Entity, queued['id'])
        job = {**row.data, 'id': row.id}
    assert (job['params']['width'], job['params']['height']) == (2560, 1440)
    assert job['repaint_base_slot'] == 2
    with env.db.transaction() as db:
        current = db.get(Entity, request['id'])
        workflow = queue.image_workflow_row(db, 'reference_to_image', template)
        saved = dict(current.data)
        current.data = {**saved, 'gen_prompt': saved['gen_prompt'] + '\\n未入队的新描述。'}
        with pytest.raises(WorkflowError, match='在入队后已变化'):
            queue._check_queued_image(db, current, job, workflow)
        current.data = saved
    assert not uploaded
    queue.prepare_image(job)
    assert submits == [queued['id']]  # 桩回执，不连接任何生成服务。
    assert [record[1] for record in uploaded[:2]] == originals[:2]
    assert uploaded[2][0].endswith('-noise.png') and uploaded[2][1] != originals[2]
    with env.db.transaction() as db:
        row = db.get(Entity, queued['id'])
        keys = row.data['graph']['4']['inputs']
        assert (keys['width'], keys['height']) == (2560, 1440)
        assert [row.data['graph'][keys[f'images.image_{i}'][0]]['inputs']['image']
                for i in range(3)] == ['fake/' + rec[0] for rec in uploaded]
        coast = db.get(Entity, refs[2]['asset_id'])
        with env.store.get(coast.data['media_key']) as source:
            assert source.read() == originals[2]


def test_single_reference_rejects_out_of_range_picture_number(env):
    from backend.drama.service import DramaError
    refs, _ = _coast_reference_inputs(env)
    with pytest.raises(DramaError, match='图1：夏海'):
        env.drama.check_unreviewed_image_references({
            'gen_prompt': '使用图2里的角色', 'references': refs[:1]})
    env.drama.check_unreviewed_image_references({
        'gen_prompt': '使用图1里的角色', 'references': refs[:1]})
