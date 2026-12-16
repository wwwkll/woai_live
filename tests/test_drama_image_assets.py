"""隔离回归：分镜台图片依赖、替换/恢复、批量去重与素材库模型预览。

只使用内存 SQLite 和本地临时存储；入队用桩函数模拟，
不调用 ComfyUI、不发起 HTTP 真提交、不连接真实后端、不写生产库。
"""
import io
import json
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, Database, Entity
from backend.drama import pipeline_images as images
from backend.drama.api import create_router
from backend.drama.service import DramaError, DramaService
from backend.storage import LocalStore

PNG = b'\x89PNG\r\n\x1a\n' + b'fake-image-bytes'
GLB = b'glTF\x02\x00\x00\x00' + b'\x00' * 64


@pytest.fixture(autouse=True)
def no_real_process_or_network(monkeypatch):
    """隔离护栏：真实进程启动、外部网络连接直接失败；事件循环的本地自管道放行。"""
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
        database.add(db, 'drama_scene', {'no': 1, 'title': '场01'}, parent='episode', id='scene')
        database.add(db, 'drama_segment', {
            'no': 1, 'order': 1, 'duration': 6, 'scene_id': 'scene',
            'shot_coverage': [{'shot': 'S01', 'start': 0, 'end': 3000, 'source_duration': 3000},
                              {'shot': 'S02', 'start': 3000, 'end': 6000, 'source_duration': 3000}],
            'keyframes': [],
        }, parent='episode', id='seg')
    yield SimpleNamespace(engine=engine, db=database, store=store, service=service, drama=drama)
    engine.dispose()


def add_file(env, raw=PNG):
    return env.store.put(io.BytesIO(raw), 10 * 1024 * 1024)


def add_asset(env, asset_id, media_key, *, version=1, name='图片', mime='image/png'):
    with env.db.transaction() as db:
        env.db.add(db, 'drama_asset', {
            'type': '场景', 'name': name, 'mime': mime, 'media_key': media_key,
            'checksum': '', 'image_no': asset_id, 'cat1': '场景', 'desc': '',
            'owner': '', 'use': '', 'gen_prompt': ''}, 'active', parent='project', id=asset_id)


def add_request(env, request_id, *, shot='S01', frame=1, prompt='镜头提示词',
                gen_mode='text_to_image', references=None, status='pending', extra=None,
                image_no=None):
    with env.db.transaction() as db:
        env.db.add(db, 'drama_asset', {
            'type': '场景', 'name': request_id, 'mime': '', 'media_key': '', 'image_no': image_no or request_id,
            'cat1': '场景', 'desc': '', 'owner': '', 'use': '', 'gen_prompt': ''},
            'pending', parent='project', id='placeholder-' + request_id)
        data = {'project_id': 'project', 'episode_id': 'episode', 'segment_ids': ['seg'],
                'type': '场景', 'cat1': '场景', 'name': request_id, 'need': '需要图片',
                'desc': '说明', 'gen_prompt': prompt, 'gen_mode': gen_mode,
                'negative_prompt': '', 'source_prompt': '', 'image_no': image_no or request_id,
                'shot': shot, 'frame': frame, 'asset_id': 'placeholder-' + request_id,
                'references': references or [], 'image_workflow_id': '', 'image_width': 1920,
                'image_height': 1080, 'asset_purpose': ''}
        data.update(extra or {})
        env.db.add(db, 'drama_asset_request', data, status, parent='seg', id=request_id)


def mark_candidate(env, request_id, *, adopted=False, shot='S01', frame=1):
    stored = add_file(env)
    with env.db.transaction() as db:
        row = db.get(Entity, request_id)
        asset = db.get(Entity, row.data['asset_id'])
        env.db.change(asset, {**asset.data, 'media_key': stored['key'], 'mime': 'image/png',
                              'checksum': stored['checksum']}, 'active')
        data = {**row.data, 'candidate_asset_id': asset.id,
                'candidate_media_key': stored['key'], 'candidate_mime': 'image/png',
                'generation_status': 'uploaded',
                'generated_at': '2026-12-13T10:00:00+08:00'}
        if adopted:
            data.update(resolved_asset_id=asset.id, generation_status='generated')
            segment = db.get(Entity, 'seg')
            frames = [entry for entry in segment.data.get('keyframes') or []
                      if not (entry.get('current')
                              and (entry.get('shot') or '', entry.get('frame') or 1) == (shot, frame))]
            frames.append({'id': 'kf-' + request_id, 'segment_id': 'seg', 'shot': shot,
                           'frame': frame, 'current': True, 'status': 'confirmed',
                           'image': {'asset_id': asset.id, 'media_key': stored['key'],
                                     'mime': 'image/png'},
                           'references': [], 'notes': [], 'created': '2026-12-13T10:00:00+08:00'})
            env.db.change(segment, {**segment.data, 'keyframes': frames})
        env.db.change(row, data, status='resolved' if adopted else 'pending')
    return stored['key']


def add_job(env, request_id, *, job_id=None, status='completed', results=None, prompt='镜头提示词',
            references=None):
    with env.db.transaction() as db:
        env.db.add(db, 'drama_job', {
            'request_id': request_id, 'kind': 'image', 'prompt_text': prompt,
            'gen_mode': 'text_to_image', 'references': references or [],
            'results': results or [], 'params': {'width': 1920, 'height': 1080}},
            status, parent='project', id=job_id or ('job-' + request_id))


def view(env):
    with env.db.transaction() as db:
        return {item['request_id']: item for item in
                images.image_request_view(env.drama, db, 'episode')}


def test_image_dependencies_levels_and_cycle(env):
    add_request(env, 'A')
    add_request(env, 'B', shot='S02', references=[{'request_id': 'A', 'purpose': '构图参考'}])
    add_request(env, 'D', frame=2, references=[{'request_id': 'E', 'purpose': '参考'}])
    add_request(env, 'E', shot='S02', frame=2, references=[{'request_id': 'D', 'purpose': '参考'}])
    items = view(env)
    with env.db.transaction() as db:
        dependencies = images.image_dependencies(env.drama, db, 'episode')
    assert items['A']['level'] == 1 and items['A']['selectable'] is True
    assert items['B']['level'] == 2 and items['B']['selectable'] is False
    assert '等待上游' in items['B']['selectable_reason']
    edge = next(item for item in dependencies['edges'] if item['to'] == 'B')
    assert (edge['from'], edge['order'], edge['kind'], edge['purpose']) == ('A', 1, 'request', '构图参考')
    assert dependencies['levels'][0] == ['A'] and dependencies['levels'][1] == ['B']
    cycle = dependencies['cycles'][0]
    assert set(cycle['path']) == {'D', 'E'}
    assert '循环引用' in cycle['message']
    assert {'D', 'E'} <= set(dependencies['blocked'])
    assert items['D']['level'] is None and items['D']['selectable'] is False


def test_upstream_candidate_is_effective_and_unlocks_downstream(env):
    """候选图生成即生效：上游一有成品，下游立刻可选，不需要再点采用。"""
    add_request(env, 'A')
    add_request(env, 'B', shot='S02', references=[{'request_id': 'A', 'purpose': '构图参考'}])
    mark_candidate(env, 'A')
    items = view(env)
    assert items['A']['status'] == 'adopted'
    assert items['A']['status_label'] == '已生效'
    assert items['B']['selectable'] is True
    references = items['B']['references']
    assert references[0]['purpose'] == '构图参考' and references[0]['media_key']


def test_batch_dedupes_same_requirement_and_counts_unique_tasks(env):
    add_request(env, 'R1')
    add_request(env, 'R2', shot='S02')
    calls = []

    def enqueue(request_id, options):
        calls.append((request_id, options))
        return {'id': 'job-' + request_id}

    result = images.batch_submit_images(
        env.drama, 'episode',
        {'items': [{'request_id': 'R1'}, {'request_id': 'R2'}], 'engine': 'comfyui',
         'dedupe_key': 'batch-1'}, enqueue)
    assert result['total'] == 1 and result['accepted'] == 1
    assert calls == [('R1', {'rerun': False, 'batch': True})]
    assert result['tasks'][0]['covers'] == ['R1', 'R2']
    assert result['tasks'][0]['revision'] is not None
    assert result['reused'] == [] and result['skipped'] == []


def test_batch_reuses_adopted_identical_image(env):
    add_request(env, 'R1')
    adopted_key = mark_candidate(env, 'R1', adopted=True)
    add_request(env, 'R2', shot='S02')
    calls = []
    result = images.batch_submit_images(
        env.drama, 'episode', {'items': [{'request_id': 'R2'}], 'engine': 'comfyui'},
        lambda request_id, options: calls.append(request_id) or {'id': 'job'})
    assert calls == [] and result['total'] == 0
    assert result['reused'][0]['request_id'] == 'R2'
    assert result['reused'][0]['source']['media_key'] == adopted_key


def test_batch_defers_downstream_and_rejects_changed_revision(env):
    add_request(env, 'A')
    add_request(env, 'B', shot='S02', references=[{'request_id': 'A', 'purpose': '构图参考'}])
    add_request(env, 'C', shot='S01', frame=2)
    calls = []
    result = images.batch_submit_images(
        env.drama, 'episode',
        {'items': [{'request_id': 'A'}, {'request_id': 'B'},
                   {'request_id': 'C', 'revision': 999}], 'engine': 'comfyui'},
        lambda request_id, options: calls.append(request_id) or {'id': 'job-' + request_id})
    assert calls == ['A']
    assert result['total'] == 1 and result['tasks'][0]['covers'] == ['A']
    assert result['deferred'][0]['request_id'] == 'B'
    assert result['deferred'][0]['code'] == 'WAITING_UPSTREAM'
    assert result['skipped'][0]['code'] == 'REVISION_CHANGED'
    with pytest.raises(DramaError) as error:
        images.batch_submit_images(env.drama, 'episode',
                                   {'items': [{'request_id': 'A'}], 'engine': 'tela'},
                                   lambda request_id, options: {'id': 'job'})
    assert error.value.code == 'INVALID_ARGUMENT'


def test_batch_endpoint_uses_queue_and_dedupes(env):
    add_request(env, 'R1')
    add_request(env, 'R2', shot='S02')
    calls = []
    app = FastAPI()
    app.include_router(create_router(env.service))
    app.state.drama_queue = SimpleNamespace(
        enqueue_image=lambda request_id, options: calls.append(request_id) or {'id': 'job-'})
    with TestClient(app) as client:
        response = client.post('/api/drama/episodes/episode/image-requests/batch-submit',
                               json={'items': [{'request_id': 'R1'}, {'request_id': 'R2'}],
                                     'engine': 'comfyui', 'dedupe_key': 'k'})
    assert response.status_code == 200, response.text
    data = response.json()['data']
    assert data['total'] == 1 and calls == ['R1']


def test_replace_keeps_old_image_in_history_and_resets_position(env):
    add_request(env, 'R1')
    old_key = mark_candidate(env, 'R1', adopted=True)
    with env.db.transaction() as db:
        row = db.get(Entity, 'R1')
        revision = row.version
        result = images.replace_image_request(env.drama, db, 'R1', {
            'revision': revision, 'gen_prompt': '新的光影提示词', 'reason': '用户指出光影不对'})
        assert result['old_image']['media_key'] == old_key
        assert result['request']['status'] == 'ready'
        assert result['request']['actual'] is None
        assert old_key in [item['media_key'] for item in result['history']]
        row = db.get(Entity, 'R1')
        assert row.status == 'pending' and row.data['gen_prompt'] == '新的光影提示词'
        assert 'pipeline_preflight' not in row.data
        placeholder = db.get(Entity, row.data['asset_id'])
        assert placeholder.status == 'pending'
        segment = db.get(Entity, 'seg')
        current = next(item for item in segment.data['keyframes'] if item['current'])
        assert current['image']['media_key'] == old_key
        assert current['status'] == 'pending'
        with pytest.raises(DramaError) as error:
            images.replace_image_request(env.drama, db, 'R1', {
                'revision': revision, 'gen_prompt': '再次替换'})
        assert error.value.code == 'VERSION_CONFLICT'


def test_simple_restore_switches_adopted_reference(env):
    add_request(env, 'R1')
    old_stored = add_file(env, b'old-image-version')
    add_asset(env, 'old-image', old_stored['key'], name='旧图')
    inputs = {'gen_prompt': '镜头提示词', 'negative_prompt': '', 'gen_mode': 'text_to_image',
              'source_prompt': '', 'references': []}
    with env.db.transaction() as db:
        row = db.get(Entity, 'R1')
        env.db.change(row, {**row.data, 'image_history': [{
            'kind': 'replaced', 'asset_id': 'old-image', 'version': 1,
            'media_key': old_stored['key'], 'mime': 'image/png', 'purpose': '关键帧',
            'reason': '旧图', 'created': '2026-12-12T10:00:00+08:00', 'inputs': inputs}]})
    current_key = mark_candidate(env, 'R1', adopted=True)
    with env.db.transaction() as db:
        result = images.restore_image_request(env.drama, db, 'R1',
                                              {'mode': 'simple', 'asset_id': 'old-image'})
        assert result['mode'] == 'simple'
        assert result['restored']['media_key'] == old_stored['key']
        row = db.get(Entity, 'R1')
        assert row.data['candidate_media_key'] == old_stored['key']
        assert current_key in [item['media_key'] for item in row.data['image_history']]
        segment = db.get(Entity, 'seg')
        current = next(item for item in segment.data['keyframes'] if item['current'])
        assert current['image']['media_key'] == old_stored['key']


def test_complex_restore_requires_confirmation_and_marks_downstream(env):
    add_request(env, 'R1')
    old_stored = add_file(env, b'old-image-version')
    add_asset(env, 'old-image', old_stored['key'], name='旧图')
    inputs = {'gen_prompt': '镜头提示词', 'negative_prompt': '', 'gen_mode': 'text_to_image',
              'source_prompt': '', 'references': []}
    with env.db.transaction() as db:
        row = db.get(Entity, 'R1')
        env.db.change(row, {**row.data, 'image_history': [{
            'kind': 'replaced', 'asset_id': 'old-image', 'version': 1,
            'media_key': old_stored['key'], 'mime': 'image/png', 'purpose': '关键帧',
            'reason': '旧图', 'created': '2026-12-12T10:00:00+08:00', 'inputs': inputs}]})
    current_key = mark_candidate(env, 'R1', adopted=True)
    add_request(env, 'B', shot='S02', references=[{'request_id': 'R1', 'purpose': '构图参考'}])
    with env.db.transaction() as db:
        proposal = images.restore_image_request(env.drama, db, 'R1',
                                                {'mode': 'complex', 'asset_id': 'old-image'})
        assert proposal['requires_confirmation'] is True
        assert proposal['affected_tasks'][0]['request_id'] == 'B'
        row = db.get(Entity, 'R1')
        assert row.data['candidate_media_key'] == current_key
        done = images.restore_image_request(env.drama, db, 'R1', {
            'mode': 'complex', 'asset_id': 'old-image', 'confirm': True,
            'confirmation': {'by': 'user', 'at': '2026-12-13T10:00:00+08:00'}})
        assert done['mode'] == 'complex' and done['requires_confirmation'] is False
        downstream = db.get(Entity, 'B')
        assert downstream.data['rebuild_required'] is True
        assert downstream.data['rebuild_reason']


def test_image_positions_insert_reorder_and_delete(env):
    add_request(env, 'R1')
    with env.db.transaction() as db:
        inserted = images.change_image_positions(env.drama, db, 'episode', {
            'op': 'insert', 'segment_id': 'seg', 'shot': 'S02', 'frame': 1,
            'gen_prompt': '插入镜头提示词'})
        new_id = inserted['request']['id']
        assert db.get(Entity, new_id).kind == 'drama_asset_request'
        images.change_image_positions(env.drama, db, 'episode', {
            'op': 'reorder', 'orders': [{'request_id': 'R1', 'shot': 'S02', 'frame': 2}]})
        assert db.get(Entity, 'R1').data['shot'] == 'S02'
        removed = images.change_image_positions(env.drama, db, 'episode', {
            'op': 'delete', 'request_id': new_id, 'reason': '删镜'})
        row = db.get(Entity, new_id)
        assert removed['op'] == 'delete' and row.data['timeline_removed'] is True
        assert any(item['kind'] == 'removed' for item in row.data['image_history'])
        assert row.id not in {item['request_id'] for item in
                              images.image_request_view(env.drama, db, 'episode')}


def test_image_request_and_dependency_endpoints_keep_contract_fields(env):
    add_request(env, 'A')
    add_request(env, 'B', shot='S02', references=[{'request_id': 'A', 'purpose': '构图参考'}])
    with _client(env) as client:
        listed = client.get('/api/drama/episodes/episode/image-requests')
        assert listed.status_code == 200, listed.text
        items = listed.json()['data']
        fields = {'request_id', 'image_no', 'shot', 'frame', 'segment_ids', 'purpose',
                  'status', 'status_label', 'revision', 'prompt', 'references', 'missing',
                  'level', 'selectable', 'selectable_reason', 'reuse_source', 'actual', 'history'}
        assert fields <= set(items[0])
        assert set(items[0]['prompt']) >= {'gen_prompt', 'negative_prompt', 'gen_mode',
                                           'source_prompt', 'image_width', 'image_height',
                                           'image_workflow_id'}
        dependencies = client.get('/api/drama/episodes/episode/image-dependencies').json()['data']
        assert set(dependencies) == {'nodes', 'edges', 'levels', 'cycles', 'blocked'}
        node_fields = {'request_id', 'image_no', 'shot', 'frame', 'level', 'status',
                       'selectable', 'missing'}
        assert node_fields <= set(dependencies['nodes'][0])
        edge = dependencies['edges'][0]
        assert set(edge) == {'from', 'to', 'order', 'purpose', 'kind'}


def _client(env):
    app = FastAPI()
    app.include_router(create_router(env.service))

    async def handler(request, exc):
        return JSONResponse(status_code=exc.status, content={
            'ok': False, 'error': {'code': exc.code, 'message': exc.message}})

    app.add_exception_handler(DramaError, handler)
    return TestClient(app)


def _upload(client, *, filename='model.glb', raw=GLB, mime='model/gltf-binary',
            related=(), name='桌.点', project='project'):
    files = [('file', (filename, raw, mime))]
    for item in related:
        files.append(('related_files', item))
    return client.post('/api/drama/projects/%s/model-assets' % project,
                       files=files, data={'name': name, 'desc': '课桌模型'})


def test_model_asset_upload_preview_and_read_file(env):
    with _client(env) as client:
        response = _upload(client)
        assert response.status_code == 200, response.text
        data = response.json()['data']
        assert data['format'] == 'glb' and data['readable'] is True
        asset_id = data['asset_id']
        file_id = data['model']['file_id']
        preview = client.get('/api/drama/assets/%s/model-preview' % asset_id).json()
        assert preview['ok'] and preview['data']['files'][0]['file_id'] == file_id
        assert client.get('/api/drama/assets/%s/model-preview?project_id=project' % asset_id).status_code == 200
        downloaded = client.get('/api/drama/assets/%s/model-files/%s' % (asset_id, file_id))
        assert downloaded.status_code == 200 and downloaded.content == GLB


def test_model_preview_reports_missing_permission_and_format(env):
    with _client(env) as client:
        data = _upload(client).json()['data']
        asset_id, media_key = data['asset_id'], data['model']['media_key']
        assert client.get('/api/drama/assets/%s/model-preview?project_id=other' % asset_id
                          ).json()['error']['code'] == 'PERMISSION_DENIED'
        assert client.get('/api/drama/assets/%s/model-preview?version=2' % asset_id
                          ).json()['error']['code'] == 'MODEL_VERSION_CHANGED'
        unsupported = _upload(client, filename='model.xyz', raw=b'abc',
                              mime='application/octet-stream')
        assert unsupported.json()['error']['code'] == 'MODEL_FORMAT_UNSUPPORTED'
        env.store.delete(media_key)
        missing = client.get('/api/drama/assets/%s/model-preview' % asset_id)
        assert missing.json()['error']['code'] == 'MODEL_FILE_MISSING'
        add_asset(env, 'plain-image', add_file(env)['key'])
        not_model = client.get('/api/drama/assets/plain-image/model-preview')
        assert not_model.json()['error']['code'] == 'ASSET_NOT_MODEL'


def test_model_asset_missing_texture_is_reported(env):
    document = json.dumps({'asset': {'version': '2.0'},
                           'images': [{'uri': 'tex.png'}]}).encode('utf-8')
    with _client(env) as client:
        rejected = _upload(client, filename='model.gltf', raw=document,
                           mime='model/gltf+json')
        assert rejected.json()['error']['code'] == 'MODEL_TEXTURE_MISSING'
        uploaded = _upload(client, filename='model.gltf', raw=document,
                           mime='model/gltf+json',
                           related=[('tex.png', PNG, 'image/png')])
        assert uploaded.status_code == 200, uploaded.text
        data = uploaded.json()['data']
        asset_id = data['asset_id']
        texture = next(item for item in data['files'] if item['role'] == 'texture')
        env.store.delete(texture['media_key'])
        preview = client.get('/api/drama/assets/%s/model-preview' % asset_id)
        assert preview.json()['error']['code'] == 'MODEL_TEXTURE_MISSING'


# ---------------------------------------------------------- 按集回读：引用解析与耗时回归


def add_bulk_jobs(env, count=150, pad=40000):
    """写入大量带大段生成记录的任务：旧实现每次判断最新任务都会整类扫描一次。"""
    with env.db.transaction() as db:
        for index in range(count):
            env.db.add(db, 'drama_job', {
                'request_id': 'other-job-%d' % index, 'kind': 'image',
                'prompt_text': '不是本集需求的生成提示词' * 200,
                'results': [{'asset_id': 'other-asset-%d' % index,
                             'media_key': 'sha256/other-%d' % index}],
                'references': [{'asset_id': 'other-asset-%d' % index, 'media_key': 'sha256/other'}],
                'params': {'width': 1920, 'height': 1080},
                'record': 'x' * pad}, 'completed', parent='project',
                id='job-%03d' % index)


def measure_view(env):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(env.engine, 'before_cursor_execute', record)
    try:
        start = time.perf_counter()
        with env.db.transaction() as db:
            items = images.image_request_view(env.drama, db, 'episode')
        elapsed = time.perf_counter() - start
    finally:
        event.remove(env.engine, 'before_cursor_execute', record)
    return items, elapsed, statements


def test_episode_view_with_mixed_references_returns_quickly(env):
    """EP1 现场形状：12 条正式需求，9 条同时引用母版需求与素材，仍须在 2 秒内回读。"""
    stored = add_file(env)
    add_asset(env, 'asset-ref', stored['key'], name='夏海定妆')
    add_request(env, 'master', shot='S00', frame=1)
    # 9 条带 request_id 依赖引用 + asset_id 素材引用，2 条无引用；加母版共 12 条。
    for index in range(11):
        references = []
        if index < 9:
            references = [{'request_id': 'master', 'purpose': '构图参考'},
                          {'asset_id': 'asset-ref', 'purpose': '人物定妆'}]
        add_request(env, 'req%02d' % index, shot='S%02d' % (index + 1),
                    frame=1, references=references)
    add_bulk_jobs(env)

    items, elapsed, statements = measure_view(env)
    by_id = {item['request_id']: item for item in items}

    assert len(items) == 12
    assert elapsed < 2.0, '单集 12 条需求回读耗时 %.2f 秒' % elapsed
    # 旧实现按需求逐条整类扫描任务表；修复后只能有一条轻量任务索引查询。
    job_statements = [row for row in statements if 'drama_job' in row]
    assert len(job_statements) <= 2, job_statements
    assert not any('entities.data' in row for row in job_statements), job_statements
    # 引用信息不删：9 条需求都保留两条按顺序的参考，素材版本与文件都在。
    for index in range(9):
        references = by_id['req%02d' % index]['references']
        assert [ref['order'] for ref in references] == [1, 2]
        assert references[1]['asset_id'] == 'asset-ref'
        assert references[1]['media_key'] == stored['key']
        assert references[1]['purpose'] == '人物定妆'
    for index in range(9, 11):
        assert by_id['req%02d' % index]['references'] == []
    # 单条无引用需求同样正常回读。
    assert by_id['master']['references'] == []
    assert by_id['master']['status'] == 'ready'


def test_single_request_without_references_is_fast(env):
    add_request(env, 'only', shot='S01', frame=1)
    items, elapsed, _ = measure_view(env)
    assert elapsed < 2.0
    assert len(items) == 1 and items[0]['references'] == []
    assert items[0]['selectable'] is True


def test_reference_cycle_self_reference_and_duplicates(env):
    add_request(env, 'A', references=[{'request_id': 'A', 'purpose': '自引用'}])
    add_request(env, 'B', shot='S02', references=[
        {'request_id': 'C', 'purpose': '构图参考'},
        {'request_id': 'C', 'purpose': '同一参考再登记'}])
    add_request(env, 'C', references=[{'request_id': 'B', 'purpose': '构图参考'}])

    items, _, _ = measure_view(env)
    by_id = {item['request_id']: item for item in items}
    with env.db.transaction() as db:
        dependencies = images.image_dependencies(env.drama, db, 'episode')

    # 自引用不参与依赖建边、不算环：层级为根层；引用指向自己时说明在等哪张图就绪。
    assert by_id['A']['level'] == 1 and 'A' not in dependencies['blocked']
    assert by_id['A']['selectable'] is False
    assert '等待来源需求 A' in by_id['A']['selectable_reason']
    assert '生成生效' in by_id['A']['selectable_reason']
    # 互引用成环，涉及图位被标记受阻且给出可读原因。
    assert by_id['B']['level'] is None and by_id['C']['level'] is None
    assert {'B', 'C'} <= set(dependencies['blocked'])
    assert '循环引用' in by_id['B']['selectable_reason']
    # 重复登记的引用原样保留，不被删减。
    assert len(by_id['B']['references']) == 2
    assert all(ref['purpose'] for ref in by_id['B']['references'])


def test_references_to_deleted_and_other_episode_objects(env):
    with env.db.transaction() as db:
        env.db.add(db, 'drama_episode', {'no': 2}, parent='project', id='episode2')
        env.db.add(db, 'drama_segment', {
            'no': 1, 'order': 1, 'duration': 3, 'scene_id': 'scene',
            'shot_coverage': [{'shot': 'S09', 'start': 0, 'end': 3000,
                               'source_duration': 3000}], 'keyframes': []},
            parent='episode2', id='seg2')
    add_request(env, 'deleted-req', status='deleted')
    add_request(env, 'other-episode-req', shot='S09',
                extra={'episode_id': 'episode2', 'segment_ids': ['seg2']})
    add_request(env, 'X', shot='S01', frame=2, references=[
        {'request_id': 'deleted-req', 'purpose': '已删除需求'},
        {'request_id': 'other-episode-req', 'purpose': '跨集需求'},
        {'asset_id': 'no-such-asset', 'purpose': '不存在的素材'}])

    items, elapsed, _ = measure_view(env)
    by_id = {item['request_id']: item for item in items}
    assert elapsed < 2.0
    assert set(by_id) == {'X'}
    assert len(by_id['X']['references']) == 3
    reasons = [item['reason'] for item in by_id['X']['missing']]
    # 已删除、跨集未出图和编号无效分别说明原因，不统一成同一句“没有可用文件”。
    assert any('已失效' in reason for reason in reasons)
    assert any('生成生效' in reason for reason in reasons)
    assert any('没有可用素材' in reason for reason in reasons)
    states = {item['state'] for item in by_id['X']['references']}
    assert states == {'invalid', 'pending', 'missing'}
    assert by_id['X']['selectable'] is False
    with env.db.transaction() as db:
        dependencies = images.image_dependencies(env.drama, db, 'episode')
    assert dependencies['edges'] == []


def test_reference_resolution_runs_once_per_request(env, monkeypatch):
    stored = add_file(env)
    add_asset(env, 'asset-ref', stored['key'])
    add_request(env, 'A')
    add_request(env, 'B', shot='S02', references=[
        {'request_id': 'A', 'purpose': '构图参考'},
        {'asset_id': 'asset-ref', 'purpose': '人物定妆'},
        {'asset_id': 'asset-ref', 'purpose': '重复引用'}])
    calls = []
    original = images._resolve_reference_rows

    def counting(db, request):
        calls.append(request.id)
        return original(db, request)

    monkeypatch.setattr(images, '_resolve_reference_rows', counting)
    items, _, _ = measure_view(env)
    by_id = {item['request_id']: item for item in items}
    assert calls.count('A') == 1 and calls.count('B') == 1
    assert len(by_id['B']['references']) == 3


def test_image_view_reports_readable_error_when_job_query_fails(env, monkeypatch):
    add_request(env, 'A')

    def failing(db, request_ids):
        raise OperationalError('SELECT entities.id FROM entities',
                               {}, Exception('max_execution_time exceeded'))

    monkeypatch.setattr(images, '_job_index_rows', failing)
    start = time.perf_counter()
    with env.db.transaction() as db:
        with pytest.raises(DramaError) as error:
            images.image_request_view(env.drama, db, 'episode')
    assert time.perf_counter() - start < 2.0
    assert error.value.code == 'IMAGE_VIEW_FAILED'
    assert '稍后重试' in error.value.message


# ---------------------------------------------------------------- 默认生效与打回留存
def test_uploaded_image_is_effective_without_confirmation(env):
    """上传成功即默认生效：系统自动写生效记录，不需要再点确认或应用。"""
    add_request(env, 'UP1')
    stored = add_file(env)
    with env.db.transaction() as db:
        env.drama.respond_asset_request_file(db, 'UP1', stored, 'image/png', 'up.png')
    with env.db.transaction() as db:
        request = db.get(Entity, 'UP1')
        effective = request.data['effective']
        assert effective['status'] == 'effective'
        assert effective['source'] == 'uploaded'
        assert effective['media_key'] == stored['key']
        assert effective['asset_id'] == request.data['asset_id']
        assert request.data['effective_at'] == effective['at']
        assert request.status in ('applied', 'resolved')
        assert request.data['effective_history'][-1]['source'] == 'uploaded'


def test_bound_asset_enters_flow_and_apply_stays_compatible(env):
    """绑定成功即进入流程；应用动作保留兼容，不再是可用的前置条件。"""
    add_request(env, 'BIND1')
    stored = add_file(env)
    add_asset(env, 'bound-img', stored['key'])
    with env.db.transaction() as db:
        env.drama.bind_asset(db, 'BIND1', {'asset_id': 'bound-img'})
        request = db.get(Entity, 'BIND1')
        assert request.status == 'uploaded'
        assert request.data['effective']['source'] == 'uploaded'
        assert request.data['effective']['asset_id'] == 'bound-img'
    with env.db.transaction() as db:
        applied = env.drama.apply_asset_request(db, 'BIND1', {})
        assert applied['effective']['source'] == 'uploaded'
        assert applied['request']['status'] in ('applied', 'resolved')


def test_generated_image_is_effective_without_confirmation(env, monkeypatch, tmp_path):
    """生成成功即默认生效：回收结果时自动写生效记录，任务与需求状态同步。"""
    from backend.drama import queue as drama_queue

    env.service.config = {'imports': {'max_file_mb': 10},
                          'cache': {'root': str(tmp_path)}}
    add_request(env, 'GEN1')
    queue = drama_queue.DramaQueue(env.service)
    monkeypatch.setattr(queue.remote, 'download',
                        lambda file, limit: io.BytesIO(PNG))
    job_data = {'request_id': 'GEN1', 'project_id': 'project', 'episode_id': 'episode',
                'segment_id': 'seg', 'kind': 'image', 'image_no': 'GEN1',
                'output_node': '9', 'remote_prompt_id': 'prompt-1',
                'output_history': {'9': {'images': [{'filename': 'gen.png'}]}},
                'results': []}
    with env.db.transaction() as db:
        env.db.add(db, 'drama_job', job_data, 'collecting', parent='project', id='job-gen')
    queue.collect_image({**job_data, 'id': 'job-gen'})
    with env.db.transaction() as db:
        request = db.get(Entity, 'GEN1')
        job = db.get(Entity, 'job-gen')
        effective = request.data['effective']
        assert job.status == 'completed'
        assert request.status == 'uploaded'
        assert request.data['generation_status'] == 'uploaded'
        assert effective['status'] == 'effective'
        assert effective['source'] == 'generated'
        assert effective['job_id'] == 'job-gen'
        assert effective['media_key'] == request.data['candidate_media_key']
        assert effective['asset_id'] == request.data['candidate_asset_id']
        assert request.data['effective_history'][-1]['source'] == 'generated'


def test_cancelled_generation_does_not_write_effective(env, tmp_path):
    """取消或失败不写生效记录；已有内容与状态保留可查。"""
    from backend.drama import queue as drama_queue

    env.service.config = {'imports': {'max_file_mb': 10},
                          'cache': {'root': str(tmp_path)}}
    add_request(env, 'GEN2')
    with env.db.transaction() as db:
        env.db.add(db, 'drama_job', {'request_id': 'GEN2', 'kind': 'image',
                                     'project_id': 'project', 'episode_id': 'episode',
                                     'segment_id': 'seg'}, 'queued', parent='project',
                   id='job-cancel')
    drama_queue.DramaQueue(env.service).cancel('job-cancel')
    with env.db.transaction() as db:
        request = db.get(Entity, 'GEN2')
        assert 'effective' not in request.data
        assert request.data['generation_status'] == 'cancelled'
        assert db.get(Entity, 'job-cancel').status == 'cancelled'


def test_publish_is_effective_and_user_rejection_keeps_original(env):
    """关键帧发布即生效；用户明确打回时转待返修并记录原因、操作人、时间，原图保留。"""
    add_request(env, 'REJ1')
    stored = add_file(env)
    add_asset(env, 'frame-img', stored['key'], name='成品帧图')
    with env.db.transaction() as db:
        frame = env.drama.publish_keyframe(db, 'seg', {
            'shot': 'S01', 'frame': 1, 'asset_id': 'frame-img'})
        request = db.get(Entity, 'REJ1')
        assert frame['effective']['status'] == 'effective'
        assert frame['effective']['source'] == 'published'
        assert frame['effective']['asset_id'] == 'frame-img'
        assert request.data['effective']['source'] == 'published'
    with env.db.transaction() as db:
        result = env.drama.review_keyframe(db, 'seg', {
            'keyframe_id': frame['id'], 'status': 'changes_requested',
            'note': '光线偏暗，人物朝向不对', 'operator': '用户甲'}, user_review=True)
        request = db.get(Entity, 'REJ1')
        assert result['status'] == 'changes_requested'
        assert result['rejected_by'] == '用户甲'
        rejection = result['rejections'][-1]
        assert rejection['reason'] == '光线偏暗，人物朝向不对'
        assert rejection['operator'] == '用户甲'
        assert rejection['at']
        assert request.data['rework_status'] == '待返修'
        assert request.data['rejection'][-1]['reason'] == '光线偏暗，人物朝向不对'
        assert request.data['rejection'][-1]['operator'] == '用户甲'
        assert request.data['rejection'][-1]['at']
        # 原图与发布时的生效记录都保留，历史可查。
        assert db.get(Entity, 'frame-img').status == 'active'
        assert request.data['effective']['asset_id'] == 'frame-img'
        segment = db.get(Entity, 'seg')
        kept = [item for item in segment.data['keyframes'] if item['id'] == frame['id']][0]
        assert kept['image']['asset_id'] == 'frame-img'
        assert kept['rejections'][-1]['reason'] == '光线偏暗，人物朝向不对'

