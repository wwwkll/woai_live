"""生图交接离线验收：模板、只读预检、正式登记回执、按集回读、入口拦截、
规划占位汇总与提交校验。

全部使用内存 SQLite 和本地临时存储；入队用桩函数，不启动服务、不连 MySQL、
不调 ComfyUI、不读真实项目数据。
"""
import io
import threading
from collections import Counter
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, Database, Entity
from backend.drama import image_handoff
from backend.drama import pipeline_images as images
from backend.drama.api import create_router
from backend.drama.mcp_api import DramaMcp
from backend.drama.pipeline_production import IMAGE_CHECKS, document_body
from backend.drama.service import DramaError, DramaService
from backend.storage import LocalStore

DEFAULT_PLAN = {
    '本集素材规划表': [
        {'镜头': 'S01', '图片记录': {'pic-1': {'用途': '关键帧', '帧序': 1}}},
        {'镜头': 'S02', '图片记录': {'pic-2': {'用途': '关键帧', '帧序': 1}}},
    ],
    '复用关系': [],
    '待生成素材': [],
}
SUMMARY_PLAN = {
    '本集素材规划表': [
        {'镜头': 'S01', '图片记录': {'pic-1': {'用途': '关键帧', '帧序': 1}}},
        {'镜头': 'S02', '图片记录': {'pic-2': {'用途': '关键帧', '帧序': 1}}},
        {'镜头': 'S03', '图片记录': {'pic-3': {'用途': '关键帧', '帧序': 1}}},
        {'镜头': 'S04', '图片记录': {'pic-4': {'用途': '关键帧', '帧序': 1}}},
        {'镜头': 'S99', '图片记录': {'pic-99': {'用途': '关键帧', '帧序': 1}}},
    ],
    '复用关系': [{'素材编号': 'reuse-asset', '采用版本': 1, '共用镜头': ['S03'],
                '类型': '关键帧复用'}],
    '待生成素材': [],
}


@pytest.fixture(autouse=True)
def no_real_process_or_network(monkeypatch):
    """隔离护栏：真实进程启动、外部网络连接直接失败；本地回环放行。"""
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


def build_env(tmp_path, *, with_plan=True, with_segments=True, plan_body=None,
              handoff_waiting=None, handoff_reused=None):
    """构造隔离环境：项目、集、场、生成段、采用分镜与采用素材规划表。"""
    engine = create_engine('sqlite://', poolclass=StaticPool,
                           connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    store = LocalStore(tmp_path / 'objects')
    service = SimpleNamespace(db=database, store=store, lock=threading.RLock(), config={})
    drama = DramaService(service)
    enqueued = []
    queue = SimpleNamespace(
        enqueue_image=lambda request_id, options: enqueued.append(request_id)
        or {'id': 'job-' + request_id},
        submit_images=lambda **kwargs: {'submitted': sorted(kwargs.get('request_ids') or [])})
    mcp = DramaMcp(service, queue=queue)
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '测试项目'}, id='project')
        database.add(db, 'drama_episode', {'no': 1}, parent='project', id='episode')
        database.add(db, 'drama_scene', {'no': 1, 'title': '场01'}, parent='episode',
                     id='scene')
        if with_segments:
            for number, segment_id, shots in (
                    (1, 'seg1', ('S01', 'S02')), (2, 'seg2', ('S03', 'S04'))):
                database.add(db, 'drama_segment', {
                    'no': number, 'order': number, 'duration': 6, 'scene_id': 'scene',
                    'shot_coverage': [{'shot': shot, 'start': 0, 'end': 3000}
                                      for shot in shots],
                    'keyframes': []}, parent='episode', id=segment_id)
        database.add(db, 'drama_document', {
            'project_id': 'project', 'episode_id': 'episode', 'type': 'storyboard',
            'revision': 1, 'draft': document_body('分镜稿', {'二_制作交接': []})},
            id='storyboard', parent='episode')
        if with_plan:
            data = {'project_id': 'project', 'episode_id': 'episode', 'type': 'handover',
                    'revision': 1, 'pipeline_stage': 'image_plan',
                    'adopted_storyboard': {'document_id': 'storyboard', 'revision': 1},
                    'draft': document_body('本集素材规划表', plan_body or DEFAULT_PLAN)}
            if handoff_waiting is not None:
                data['handoff_waiting'] = handoff_waiting
            if handoff_reused is not None:
                data['handoff_reused'] = handoff_reused
            database.add(db, 'drama_document', data, id='plan', parent='episode')
    return SimpleNamespace(engine=engine, db=database, store=store, service=service,
                           drama=drama, mcp=mcp, queue=queue, enqueued=enqueued,
                           ids={'project': 'project', 'episode': 'episode', 'scene': 'scene',
                                'seg1': 'seg1', 'seg2': 'seg2'})


@pytest.fixture()
def env(tmp_path):
    built = build_env(tmp_path)
    yield built
    built.engine.dispose()


def entity_count(env, kind):
    with env.db.transaction() as db:
        return len(list(db.scalars(select(Entity).where(Entity.kind == kind))))


def entity_ids(env, kind):
    with env.db.transaction() as db:
        return {row.id for row in db.scalars(select(Entity).where(Entity.kind == kind))}


def request_payload(image_no, *, segment_id='seg1', shot='S01', frame=1, **extra):
    """一条结构完整、默认可登记的生图需求。"""
    value = {
        'segment_id': segment_id, 'shot': shot, 'frame': frame, 'image_no': image_no,
        'type': '场景', 'cat1': '场景', 'need': '峰顶远景', 'desc': '峰顶远景',
        'gen_prompt': '峰顶远景', 'gen_mode': 'text_to_image',
        '图号绑定表': [],
        '路线记录': {'category': 'G', 'world_tier': '四档', 'skill': '文生图',
                     'reason': '空场'},
        '生成前检查表': {name: {'result': 'passed', 'evidence': '已核对'}
                        for name in IMAGE_CHECKS},
    }
    value.update(extra)
    return value


def precheck(env, payload):
    with env.db.transaction() as db:
        return env.mcp.precheck_image_requests(db, {
            'project_id': 'project', 'episode_id': 'episode', **payload})


def precheck_report(env, payload, run=None):
    """直接取备图校验报告（含模式、待补料、别名记录与问题项字段）。"""
    with env.db.transaction() as db:
        return image_handoff.validate_submission(env.mcp, db, 'episode', payload, run=run)


def register(env, payload):
    with env.db.transaction() as db:
        return env.mcp.create_asset_request(db, {
            'project_id': 'project', 'episode_id': 'episode', **payload})


def register_error(env, payload):
    with pytest.raises(DramaError) as error:
        register(env, payload)
    return error.value


def add_formal_request(env, request_id, image_no, *, shot='S02', frame=1,
                       segment_id='seg1', gen_prompt='画面', status='pending'):
    """直接落一条正式生图需求，供规划占位汇总与提交校验使用。"""
    with env.db.transaction() as db:
        env.db.add(db, 'drama_asset_request', {
            'project_id': 'project', 'episode_id': 'episode',
            'segment_ids': [segment_id], 'type': '场景', 'cat1': '场景',
            'name': request_id, 'need': '画面', 'desc': '画面',
            'gen_prompt': gen_prompt, 'gen_mode': 'text_to_image',
            'negative_prompt': '', 'source_prompt': '', 'image_no': image_no,
            'shot': shot, 'frame': frame, 'asset_id': '', 'references': [],
            'image_workflow_id': '', 'image_width': 1920, 'image_height': 1080,
            'asset_purpose': ''}, status, parent=segment_id, id=request_id)


def add_active_run(env, *, pending=None, state='running'):
    """构造同集进行中的插件备图轮次与任务，用于入口冲突拦截。"""
    with env.db.transaction() as db:
        env.db.add(db, 'drama_pipeline_run', {
            'production_stage': 'image_prepare', 'conversation': 'chat-a',
            'request': {'episode_id': 'episode', 'project_id': 'project'},
            'tasks': [{'id': 'task-1', 'phase': 'production', 'state': 'running',
                       'agent': 'agent-a'}],
            'inputs': {'segments': [{'id': 'seg1'}],
                       'pending_preparation': pending if pending is not None else [
                           {'segment_id': 'seg1', 'shot': 'S01', 'frame': 1}]},
        }, state, parent='project', id='run-active')


def add_readable_asset(env, asset_id):
    stored = env.store.put(io.BytesIO(b'image-bytes'), 1024 * 1024)
    with env.db.transaction() as db:
        env.db.add(db, 'drama_asset', {
            'type': '场景', 'name': asset_id, 'mime': 'image/png',
            'media_key': stored['key'], 'checksum': stored['checksum'],
            'image_no': asset_id}, 'active', parent='project', id=asset_id)
    return stored


# ---------------------------------------------------------------- 1) 模板
def test_precheck_without_requests_returns_blank_template(env):
    """不带 requests 的预检只返回空白模板、检查清单、已采用版本与图位。"""
    report = precheck(env, {})
    template = report['template']
    assert report['valid'] is None and report['received'] is False
    assert report['receipt'] is None
    assert template['adopted']['storyboard'] == {'document_id': 'storyboard',
                                                 'revision': 1}
    assert template['adopted']['image_plan'] == {'document_id': 'plan', 'revision': 1}
    assert list(template['checks']) == list(IMAGE_CHECKS)
    request_template = template['request_template']
    assert {'图号绑定表', '路线记录', '生成前检查表', 'image_workflow_id'} <= set(request_template)
    choices = {item['id']: item for item in template['image_workflows']}
    assert choices['v162-qwen-camera-edit']['routes'] == ['H']
    assert choices['v162-h3-master']['gen_mode'] == 'text_to_image'
    assert set(request_template['生成前检查表']) == set(IMAGE_CHECKS)
    assert request_template['路线记录'] == {'category': '', 'world_tier': '', 'skill': '',
                                            'reason': ''}
    assert {'segment_id', 'shot', 'frame'} <= set(template['waiting_template'])
    assert [item['plan_key'] for item in template['positions']] == ['S01:pic-1', 'S02:pic-2']
    assert [segment['segment_id'] for segment in template['segments']] == ['seg1', 'seg2']
    assert template['segments'][0]['shots'] == [{'shot': 'S01', 'frame_count': 1},
                                                {'shot': 'S02', 'frame_count': 1}]


# ---------------------------------------------------------------- 2) 一次报全
def test_precheck_reports_all_determinable_errors_at_once(env):
    """7 条需求 + 11 条等待里的可判定问题一次返回，错误数量和关键 code 齐全。"""
    bad_requests = [
        request_payload('bad-1', frame=0),
        {key: value for key, value in request_payload('bad-2').items()
         if key != '图号绑定表'},
        {key: value for key, value in request_payload('bad-3').items()
         if key != '路线记录'},
        {key: value for key, value in request_payload('bad-4').items()
         if key != '生成前检查表'},
        request_payload('bad-5', type='声音', cat1='配音'),
        request_payload('bad-6', shot='S99'),
        request_payload('bad-7'),
        request_payload('bad-7'),
    ]
    bad_waiting = [
        {'shot': 'S01', 'reason': '缺白模'},
        {'shot': 'S02', 'reason': '缺参考'},
        {'segment_id': 'nope', 'reason': '段不存在'},
        {'segment_id': 'seg1', 'shot': 'S01'},
        {'segment_id': 'seg1', 'shot': 'S02'},
        {'segment_id': 'seg1', 'shot': 'S99', 'reason': '镜号不对'},
        {'segment_id': 'seg1', 'shot': 'S99', 'reason': '镜号不对2'},
        {'segment_id': 'seg1', 'frame': 0, 'reason': '帧序错'},
        {'segment_id': 'seg1', 'frame': 0, 'reason': '帧序错2'},
        {'segment_id': 'seg1', 'shot': 'S01', 'frame': 1, 'reason': '位置冲突'},
        {'segment_id': 'seg1', 'shot': 'S02', 'frame': 1, 'reason': '位置冲突2'},
    ]
    report = precheck(env, {'requests': bad_requests, 'waiting': bad_waiting})
    codes = Counter(item['code'] for item in report['errors'])
    assert report['valid'] is False
    assert len(report['errors']) >= 20
    assert {'FRAME_INVALID', 'BINDING_TABLE_MISSING', 'ROUTE_MISSING',
            'CHECKLIST_MISSING', 'SOUND_NOT_ALLOWED', 'SHOT_NOT_IN_SEGMENT',
            'DUPLICATE_IMAGE_NO', 'WAITING_SEGMENT', 'WAITING_REASON', 'WAITING_SHOT',
            'WAITING_FRAME'} <= set(codes)
    assert codes['WAITING_SEGMENT'] == 3 and codes['WAITING_REASON'] == 2
    assert codes['WAITING_SHOT'] == 2 and codes['WAITING_FRAME'] == 2


def test_precheck_does_not_change_entity_counts(env):
    """同一批可报错候选预检后，需求、素材、任务三类实体数量都不变。"""
    bad_requests = [request_payload('bad-1', frame=0),
                    request_payload('bad-2', type='声音', cat1='配音')]
    before = {kind: entity_ids(env, kind)
              for kind in ('drama_asset_request', 'drama_asset', 'drama_job')}
    precheck(env, {'requests': bad_requests})
    after = {kind: entity_ids(env, kind)
             for kind in ('drama_asset_request', 'drama_asset', 'drama_job')}
    assert before == after


# ---------------------------------------------------------------- 3) 预检无写入
def test_precheck_success_writes_nothing_and_issues_no_receipt(env):
    """预检成功也只返回 received=False、receipt=None，不产生需求、不签回执。"""
    before = entity_count(env, 'drama_asset_request')
    report = precheck(env, {'requests': [request_payload('pic-a')]})
    assert report['valid'] is True and report['errors'] == []
    assert report['received'] is False and report['receipt'] is None
    assert entity_count(env, 'drama_asset_request') == before


# ---------------------------------------------------------------- 4) 正式登记回执
def test_registration_receipt_lists_positions_and_zero_generation_tasks(env):
    """正式登记返回回执：登记位置含段/镜/帧/图号/需求编号，未创建推理任务。"""
    result = register(env, {'submission': 'image_prepare',
                            'requests': [request_payload('pic-a')]})
    receipt = result['receipt']
    assert result['requests'][0]['image_no'] == 'pic-a'
    assert result['requests'][0]['image_workflow_id'] == 'v162-h3-master'
    assert receipt['stage'] == 'image_prepare'
    assert receipt['registered'][0]['segment_id'] == 'seg1'
    assert receipt['registered'][0]['shot'] == 'S01'
    assert receipt['registered'][0]['frame'] == 1
    assert receipt['registered'][0]['image_no'] == 'pic-a'
    assert receipt['registered'][0]['request_id']
    assert receipt['registered'][0]['location']
    assert receipt['resumed'] == [] and receipt['reused'] == [] and receipt['waiting'] == []
    assert receipt['new_generation_tasks'] == 0
    assert entity_count(env, 'drama_job') == 0 and env.enqueued == []


def test_query_image_requests_verify_reads_back_registered_request(env):
    """按需求编号带 verify 回读，verified.ok=True 且命中刚登记的需求。"""
    result = register(env, {'submission': 'image_prepare',
                            'requests': [request_payload('pic-a')]})
    request_id = result['receipt']['registered'][0]['request_id']
    with env.db.transaction() as db:
        read = env.mcp.image_requests(db, {'episode_id': 'episode', 'verify': True,
                                           'request_id': request_id})
    assert read['count'] == 1 and read['items'][0]['request_id'] == request_id
    assert read['verified'] == {'ok': True, 'checked': 1, 'mismatches': []}
    assert read['read_back']['count'] == 1 and read['read_back']['missing'] == []


# ---------------------------------------------------------------- 5) 断点续作
def test_repeated_same_submission_resumes_without_new_request(env):
    """同内容重复提交返回 resumed：需求编号不变、登记数为 0、总数不增。"""
    first = register(env, {'submission': 'image_prepare',
                           'requests': [request_payload('pic-a')]})
    request_id = first['receipt']['registered'][0]['request_id']
    repeat = register(env, {'submission': 'image_prepare',
                            'requests': [request_payload('pic-a')]})
    assert repeat['receipt']['registered'] == []
    assert repeat['receipt']['resumed'][0]['request_id'] == request_id
    assert repeat['receipt']['resumed'][0]['matched_by'] == '相同内容'
    assert entity_count(env, 'drama_asset_request') == 1


def test_changed_content_for_same_image_no_returns_request_exists(env):
    """同一图号内容不同时返回 REQUEST_EXISTS，并给出按原需求修订的修正动作。"""
    register(env, {'submission': 'image_prepare',
                   'requests': [request_payload('pic-a')]})
    error = register_error(env, {'submission': 'image_prepare',
                                 'requests': [request_payload('pic-a',
                                                              gen_prompt='改过的峰顶远景')]})
    assert error.code == 'REQUEST_EXISTS'
    assert '已有内容不同' in error.message
    assert entity_count(env, 'drama_asset_request') == 1


def test_failed_registration_rolls_back_without_partial_write(env):
    """整单校验不过时整体回滚：合法那条也不落库，素材和任务数量不变。"""
    before = {kind: entity_count(env, kind)
              for kind in ('drama_asset_request', 'drama_asset', 'drama_job')}
    error = register_error(env, {'submission': 'image_prepare', 'requests': [
        request_payload('pic-ok'),
        request_payload('pic-bad', type='声音', cat1='配音')]})
    assert error.code in ('SOUND_NOT_ALLOWED', 'TYPE_INVALID')
    after = {kind: entity_count(env, kind)
             for kind in ('drama_asset_request', 'drama_asset', 'drama_job')}
    assert before == after


def test_same_submit_request_no_and_same_body_is_idempotent(env):
    """同一提交请求号与同一正文再次提交时只回读，不新增需求。"""
    first = register(env, {'submission': 'image_prepare', 'submit_request_no': 'submit-1',
                           'requests': [request_payload('pic-a')]})
    request_id = first['receipt']['registered'][0]['request_id']
    repeat = register(env, {'submission': 'image_prepare', 'submit_request_no': 'submit-1',
                            'requests': [request_payload('pic-a')]})
    assert repeat['receipt']['registered'] == []
    assert repeat['receipt']['resumed'][0]['request_id'] == request_id
    assert repeat['receipt']['submit_request_no'] == 'submit-1'
    assert entity_count(env, 'drama_asset_request') == 1


def test_same_submit_request_no_with_changed_body_is_not_silently_reused(env):
    """同一提交请求号再次提交但正文不同时拒绝登记，不覆盖已登记需求。"""
    first = register(env, {'submission': 'image_prepare', 'submit_request_no': 'submit-1',
                           'requests': [request_payload('pic-a')]})
    assert first['receipt']['submit_request_no'] == 'submit-1'
    error = register_error(env, {'submission': 'image_prepare',
                                 'submit_request_no': 'submit-1',
                                 'requests': [request_payload('pic-a',
                                                              gen_prompt='改过的峰顶远景')]})
    # 先命中同图号/同图位的已登记判断（REQUEST_EXISTS）；两者都要求按原需求修订，
    # 不会把不同正文当成同一提交静默复用。
    assert error.code in ('REQUEST_EXISTS', 'SUBMIT_NO_CONFLICT')
    assert '已有内容不同' in error.message
    assert entity_count(env, 'drama_asset_request') == 1


# ---------------------------------------------------------------- 6) 入口拦截
def test_overlapping_registration_blocked_with_resume_or_takeover_actions(env):
    """同集进行中备图任务重叠图位时，正式登记被 ENTRY_CONFLICT 拦截。"""
    add_active_run(env)
    error = register_error(env, {'submission': 'image_prepare',
                                 'requests': [request_payload('pic-a')]})
    assert error.code == 'ENTRY_CONFLICT'
    assert [item['code'] for item in error.extra['actions']] == ['RESUME_TASK', 'TAKEOVER']
    assert error.extra['overlaps'][0]['task_id'] == 'task-1'
    assert entity_count(env, 'drama_asset_request') == 0


def test_ordinary_create_request_blocked_for_overlapping_segment(env):
    """普通 create_asset_request 落在进行中任务覆盖的段上也按入口冲突拦截。"""
    add_active_run(env)
    error = register_error(env, {
        'segment_id': 'seg1', 'type': '场景', 'need': '峰顶远景', 'desc': '峰顶远景',
        'gen_prompt': '峰顶远景', 'gen_mode': 'text_to_image'})
    assert error.code == 'ENTRY_CONFLICT'
    assert '续作' in error.message and '移交' in error.message


def test_non_overlapping_segment_registration_is_allowed(env):
    """不在进行中任务图位上的另一段仍可正常登记。"""
    add_active_run(env)
    result = register(env, {'submission': 'image_prepare',
                            'requests': [request_payload('pic-b', segment_id='seg2',
                                                         shot='S03', frame=1)]})
    assert [item['image_no'] for item in result['receipt']['registered']] == ['pic-b']


def test_registration_allows_other_shot_in_same_segment(env):
    """进行中任务只占 S01 帧1 时，正式登记同生成段 S02 帧1 放行并签发回执。"""
    add_active_run(env)
    result = register(env, {'submission': 'image_prepare',
                            'requests': [request_payload('pic-s02', shot='S02',
                                                         frame=1)]})
    registered = result['receipt']['registered']
    assert [item['image_no'] for item in registered] == ['pic-s02']
    assert registered[0]['segment_id'] == 'seg1' and registered[0]['shot'] == 'S02'
    assert registered[0]['frame'] == 1
    assert entity_count(env, 'drama_asset_request') == 1


def test_registration_blocks_same_segment_same_shot_frame_with_positions(env):
    """同生成段同镜帧仍按图位重叠拦截，overlaps 带上完整段/镜/帧。"""
    add_active_run(env)
    error = register_error(env, {'submission': 'image_prepare',
                                 'requests': [request_payload('pic-s01', shot='S01',
                                                              frame=1)]})
    assert error.code == 'ENTRY_CONFLICT'
    overlap = error.extra['overlaps'][0]
    assert overlap['task_id'] == 'task-1'
    assert overlap['segments'] == ['seg1']
    assert overlap['positions'] == [{'segment_id': 'seg1', 'shot': 'S01', 'frame': 1}]
    assert [item['code'] for item in error.extra['actions']] == ['RESUME_TASK', 'TAKEOVER']
    assert entity_count(env, 'drama_asset_request') == 0


def test_entry_guard_submit_without_request_ids_asks_to_register(env):
    """提交动作没有有效需求编号时拦截并给出先登记动作。"""
    with env.db.transaction() as db:
        guard = image_handoff.entry_guard(env.mcp, db, 'episode', action='submit')
    assert guard['blocked'] is True
    assert [item['code'] for item in guard['actions']] == ['REGISTER_REQUESTS']


# ---------------------------------------------------------------- 7) 提交校验
def test_submit_rejects_missing_and_unknown_request_ids_without_jobs(env):
    """缺号与坏号整单拒绝，不新增推理任务，也不改需求状态。"""
    before = entity_ids(env, 'drama_asset_request')
    with env.db.transaction() as db:
        with pytest.raises(DramaError) as error:
            env.mcp.batch_submit_images_action({'episode_id': 'episode', 'items': [
                {'request_id': ''}, {'request_id': 'missing-id'}]})
    assert error.value.code == 'IMAGE_REQUEST_REQUIRED'
    assert {item['code'] for item in error.value.extra['errors']} == {
        'IMAGE_REQUEST_REQUIRED', 'IMAGE_REQUEST_NOT_FOUND'}
    assert env.enqueued == [] and entity_count(env, 'drama_job') == 0
    assert entity_ids(env, 'drama_asset_request') == before


def test_submit_known_but_not_submittable_request_is_skipped(env):
    """已有需求但提示词未提交时按 skipped 返回原因，不创建推理任务。"""
    add_formal_request(env, 'draft-request', 'draft-1', shot='S01', gen_prompt='')
    with env.db.transaction() as db:
        result = env.mcp.batch_submit_images_action(
            {'episode_id': 'episode', 'items': [{'request_id': 'draft-request'}]})
    assert result['total'] == 0 and result['tasks'] == []
    assert result['skipped'][0]['request_id'] == 'draft-request'
    assert result['skipped'][0]['code'] == 'PROMPT_MISSING'
    assert env.enqueued == [] and entity_count(env, 'drama_job') == 0


# ---------------------------------------------------------------- 8) 规划占位汇总
def _summary_env(tmp_path):
    return build_env(
        tmp_path, plan_body=SUMMARY_PLAN,
        handoff_waiting=[{'segment_id': 'seg2', 'shot': 'S04', 'frame': 1,
                          'reason': '缺本镜帧白模截图'}],
        handoff_reused=[{'segment_id': 'seg2', 'shot': 'S03', 'frame': 1,
                         'asset_id': 'reuse-asset', 'version': 1,
                         'kind': '关键帧', 'reason': '机位与状态相符'}])


def test_image_summary_plan_item_statuses(tmp_path):
    """规划项状态按正式需求、等待、复用分别回填为待生成/待补料/已复用/待备图。"""
    env = _summary_env(tmp_path)
    try:
        add_formal_request(env, 'request-s02', 'pic-2', shot='S02', segment_id='seg1')
        with env.db.transaction() as db:
            summary = images.image_summary(env.drama, db, 'episode')
        statuses = {item['plan_key']: item['status'] for item in summary['plan_items']}
        labels = {item['plan_key']: item['status_label'] for item in summary['plan_items']}
        assert statuses == {'S01:pic-1': 'to_prepare', 'S02:pic-2': 'to_generate',
                            'S03:pic-3': 'reused', 'S04:pic-4': 'to_supply'}
        assert labels == {'S01:pic-1': '待备图', 'S02:pic-2': '待生成',
                          'S03:pic-3': '已复用', 'S04:pic-4': '待补料'}
    finally:
        env.engine.dispose()


def test_image_summary_counts_are_independent_not_summed(tmp_path):
    """counts 按规划、需求、复用关系、已复用成品与等待各自计数，不强制相加。"""
    env = _summary_env(tmp_path)
    try:
        add_formal_request(env, 'request-s02', 'pic-2', shot='S02', segment_id='seg1')
        with env.db.transaction() as db:
            counts = images.image_summary(env.drama, db, 'episode')['counts']
        assert counts == {'positions': 4, 'planned': 4, 'registered': 1,
                          'reuse_relations': 1, 'reused': 0, 'waiting': 1, 'ready': 1}
        assert counts['positions'] != (counts['planned'] + counts['registered'])
        assert counts['reuse_relations'] != counts['reused']
    finally:
        env.engine.dispose()


def test_image_summary_unmatched_is_not_hung_on_first_shot(tmp_path):
    """对不上生成段的规划项进 unmatched 并写原因，不硬挂到第一镜。"""
    env = _summary_env(tmp_path)
    try:
        with env.db.transaction() as db:
            summary = images.image_summary(env.drama, db, 'episode')
        assert 'S99:pic-99' not in {item['plan_key'] for item in summary['plan_items']}
        unmatched = {item['plan_key']: item for item in summary['unmatched']}
        assert set(unmatched) == {'S99:pic-99'}
        assert '无法定位' in unmatched['S99:pic-99']['reason']
        assert all(item['segment_ids'] for item in summary['plan_items'])
    finally:
        env.engine.dispose()


def test_image_summary_rest_route_returns_same_structure(tmp_path):
    """REST 按集汇总路由返回与只读汇总相同的 counts、规划项与 unmatched 结构。"""
    env = _summary_env(tmp_path)
    try:
        add_formal_request(env, 'request-s02', 'pic-2', shot='S02', segment_id='seg1')
        app = FastAPI()
        app.include_router(create_router(env.service))

        async def handler(request, exc):
            return JSONResponse(status_code=exc.status, content={
                'ok': False, 'error': {'code': exc.code, 'message': exc.message}})

        app.add_exception_handler(DramaError, handler)
        with TestClient(app) as client:
            response = client.get('/api/drama/episodes/episode/image-summary')
            assert response.status_code == 200, response.text
            data = response.json()['data']
        assert data['counts'] == {'positions': 4, 'planned': 4, 'registered': 1,
                                  'reuse_relations': 1, 'reused': 0, 'waiting': 1,
                                  'ready': 1}
        assert [item['status_label'] for item in data['plan_items']] == [
            '待备图', '待生成', '已复用', '待补料']
        assert [item['plan_key'] for item in data['unmatched']] == ['S99:pic-99']
    finally:
        env.engine.dispose()


# ---------------------------------------------------------------- 登记不以规划为前置
def test_precheck_allows_registration_without_image_plan(tmp_path):
    """没有已放行素材规划表时登记照常通过，只给补料提示，不再报 IMAGE_PLAN_REQUIRED。"""
    env = build_env(tmp_path, with_plan=False)
    try:
        report = precheck(env, {'requests': [request_payload('pic-a')]})
        assert report['valid'] is True
        assert report['hints'] and '生成阶段' in report['hints'][0]
        registered = register(env, {'requests': [request_payload('pic-a')]})
        assert [item['image_no'] for item in registered['requests']] == ['pic-a']
        assert registered['receipt']['adopted']['image_plan'] is None
        with env.db.transaction() as db:
            rows = [row for row in db.scalars(select(Entity).where(
                Entity.kind == 'drama_asset_request')) if row.status != 'deleted']
        assert len(rows) == 1
    finally:
        env.engine.dispose()


def test_precheck_requires_segments(tmp_path):
    """没有生成段时预检报 SEGMENTS_REQUIRED；这与规划是否放行分开。"""
    env = build_env(tmp_path, with_segments=False)
    try:
        report = precheck(env, {'requests': [request_payload('pic-a')]})
        assert report['valid'] is False
        assert 'SEGMENTS_REQUIRED' in {item['code'] for item in report['errors']}
    finally:
        env.engine.dispose()


def test_precheck_three_delivery_tables_missing_are_listed_together(env):
    """三张表都缺时一次列全：绑定表、路线记录、生成前检查表各一条。"""
    item = {key: value for key, value in request_payload('pic-a').items()
            if key not in ('图号绑定表', '路线记录', '生成前检查表')}
    report = precheck(env, {'requests': [item]})
    codes = [error['code'] for error in report['errors']]
    assert {'BINDING_TABLE_MISSING', 'ROUTE_MISSING', 'CHECKLIST_MISSING'} <= set(codes)


def test_precheck_request_owner_rules_for_character_and_prop(env):
    """人物参考和道具必须填写本项目已有角色；场景不设所属。"""
    with env.db.transaction() as db:
        env.db.add(db, 'drama_role', {'name': '主角'}, 'active', parent='project',
                   id='role-main')
    report = precheck(env, {'requests': [
        request_payload('char-1', type='人物参考', cat1='角色定妆'),
        request_payload('prop-1', type='道具', cat1='角色道具', owner='不存在角色'),
        request_payload('scene-1', type='场景', cat1='场景', owner='主角'),
    ]})
    codes = {item['code'] for item in report['errors']}
    assert {'OWNER_REQUIRED', 'OWNER_UNKNOWN', 'OWNER_NOT_ALLOWED'} <= codes
    assert 'TYPE_INVALID' not in codes


def test_precheck_position_lists_are_mutually_exclusive(env):
    """同一图位同时写进需求、等待、复用三类清单时报 POSITION_CONFLICT。"""
    add_readable_asset(env, 'reuse-image')
    report = precheck(env, {
        'requests': [request_payload('pic-a', shot='S01', frame=1)],
        'waiting': [{'segment_id': 'seg1', 'shot': 'S01', 'frame': 1, 'reason': '缺料'}],
        'reused': [{'segment_id': 'seg1', 'shot': 'S01', 'frame': 1,
                    'kind': '关键帧', 'asset_id': 'reuse-image', 'version': 1,
                    'reason': '机位与状态相符'}],
    })
    assert 'POSITION_CONFLICT' in {item['code'] for item in report['errors']}


def test_precheck_reference_request_id_must_exist(env):
    """参考图引用不存在的生图需求编号时报 REFERENCE_REQUEST_MISSING。"""
    report = precheck(env, {'requests': [request_payload(
        'pic-a', gen_mode='reference_to_image', gen_prompt='按图1参考',
        references=[{'request_id': 'no-such-request', 'purpose': '构图参考'}],
        图号绑定表=[{'number': 1, 'order': 1, 'asset_id': 'reuse-image',
                    'purpose': '构图参考', 'version': 1}])]})
    assert 'REFERENCE_REQUEST_MISSING' in {item['code'] for item in report['errors']}


# ---------------------------------------------------------------- 9) 待补料与别名口径
def delivery_run(env, *, pending_preparation=None, task_code='KH4TDU'):
    """构造备图交稿轮次的冻结输入，用于交付阶段只读预检。"""
    with env.db.transaction() as db:
        segments = [{'id': row.id, **(row.data or {})}
                    for row in db.scalars(select(Entity).where(Entity.kind == 'drama_segment'))]
        assets = [{'id': row.id, 'version': row.version,
                   'media_key': (row.data or {}).get('media_key'),
                   'mime': (row.data or {}).get('mime'),
                   'image_no': (row.data or {}).get('image_no')}
                  for row in db.scalars(select(Entity).where(Entity.kind == 'drama_asset'))
                  if row.status == 'active']
    return {'production_stage': 'image_prepare',
            'request': {'episode_id': 'episode', 'project_id': 'project'},
            'tasks': [{'id': 'task-1', 'phase': 'production_evidence_release',
                       'state': 'running',
                       'dispatch_binding': {'task_code': task_code}}],
            'inputs': {'segments': segments, 'available_assets': assets,
                       'adopted': {'document_id': 'storyboard', 'revision': 1},
                       'image_plan_adopted': {'document_id': 'plan', 'revision': 1},
                       'historical_images': [], 'white_model_captures': [],
                       'registered_images': [],
                       'pending_preparation': pending_preparation or []}}


def precheck_delivery(env, payload, run):
    return precheck_report(env, payload, run)


def master_reference_payload(image_no):
    """引用了尚未出图母版需求的一条参考生图需求。"""
    return request_payload(
        image_no, gen_mode='reference_to_image', gen_prompt='按图1参考母版',
        references=[{'request_id': 'master-req', 'purpose': '构图参考'}], 图号绑定表=[])


def test_registration_allows_ungenerated_master_reference(env):
    """登记阶段允许引用未生成母版：预检通过、保留来源需求编号并提示交付转待补料。"""
    add_formal_request(env, 'master-req', 'pic-master', shot='S02')
    report = precheck_report(env, {'requests': [master_reference_payload('pic-a')]})
    assert report['ok'] is True, report['errors']
    assert {'REFERENCE_NOT_READY', 'BINDING_TABLE_MISSING'} & {
        item['code'] for item in report['errors']} == set()
    assert report['mode'] == 'registration'
    normalized = report['normalized']['requests'][0]
    assert normalized['references'][0]['request_id'] == 'master-req'
    assert normalized['references'][0]['asset_id'] == ''
    assert normalized['pending_material'][0]['source_image_no'] == 'pic-master'
    assert any('待补料' in hint for hint in report['hints'])
    registered = register(env, {'requests': [master_reference_payload('pic-a')]})
    item = registered['receipt']['registered'][0]
    assert item['image_no'] == 'pic-a' and item['material_status'] == '待补料'
    assert item['pending_material'][0]['missing']


def test_delivery_lists_ungenerated_master_as_pending_material(env):
    """交付阶段把来源未出图的项列为待补料：点名来源图号与缺项，不判整篇结构错误。"""
    add_formal_request(env, 'master-req', 'pic-master', shot='S02')
    run = delivery_run(env)
    report = precheck_delivery(env, {'requests': [master_reference_payload('pic-a')]}, run)
    codes = [item['code'] for item in report['errors']]
    assert codes == ['PENDING_MATERIAL'], codes
    assert report['mode'] == 'delivery' and report['task']['task_code'] == 'KH4TDU'
    issue = report['issues'][0]
    assert issue['status'] == 409 and issue['image_no'] == 'pic-a'
    assert 'pic-master' in issue['reason'] and '母版' in issue['reason']
    assert issue['next_action'] and issue['reopen_round'] is False
    assert issue['auto_retry'] is False
    assert report['normalized']['requests'] == []
    waiting = report['normalized']['waiting'][0]
    assert waiting['pending_material'] is True and waiting['image_no'] == 'pic-a'
    assert waiting['sources'][0]['source_request_id'] == 'master-req'
    assert waiting['sources'][0]['missing']
    assert 'REFERENCE_NOT_READY' not in codes
    assert report['pending_material'][0]['image_no'] == 'pic-a'
    assert report['pending_material'][0]['sources'][0]['source_image_no'] == 'pic-master'


def test_delivery_ready_references_pass_gate(env):
    """来源母版已出图（有实际素材和采用版本）时，交付校验通过。"""
    add_readable_asset(env, 'ready-image')
    run = delivery_run(env)
    payload = {'requests': [request_payload(
        'pic-a', gen_mode='reference_to_image', gen_prompt='按图1参考',
        references=[{'asset_id': 'ready-image', 'purpose': '构图参考'}],
        图号绑定表=[{'number': 1, 'order': 1, 'asset_id': 'ready-image',
                    'purpose': '构图参考', 'version': 1}])]}
    report = precheck_delivery(env, payload, run)
    assert report['ok'] is True, report['errors']
    assert report['errors'] == [] and report['normalized']['requests']


def test_english_aliases_normalize_without_rejecting(env):
    """只用英文别名不再整篇拒绝：按别名内容校验，归一记录保留原字段供核对。"""
    item = request_payload('pic-a', gen_mode='reference_to_image', gen_prompt='按 image 1 参考')
    add_readable_asset(env, 'ready-image')
    item.update(references=[{'assetId': 'ready-image', 'purpose': '构图参考'}],
                binding_table=[{'number': 1, 'order': 1, 'assetId': 'ready-image',
                                'purpose': '构图参考', 'version': 1}])
    item.pop('图号绑定表')
    item['checklist'] = item.pop('生成前检查表')
    item['route_record'] = item.pop('路线记录')
    report = precheck_report(env, {'requests': [item]})
    assert report['ok'] is True, report['errors']
    assert report['alias_fields']
    assert {note['field'] for note in report['alias_fields']} >= {'图号绑定表', '路线记录',
                                                                 '生成前检查表',
                                                                 'asset_id'}
    normalized = report['normalized']['requests'][0]
    assert normalized['图号绑定表'] and normalized['路线记录'] and normalized['生成前检查表']


def test_alias_conflict_is_reported_with_both_values(env):
    """中英同现且内容不同才报 ALIAS_CONFLICT，不静默取其中一份。"""
    item = request_payload('pic-a')
    item['binding_table'] = [{'number': 1, 'order': 1, 'asset_id': 'ready-image',
                              'purpose': '构图参考', 'version': 1}]
    report = precheck_report(env, {'requests': [item]})
    codes = {error['code'] for error in report['errors']}
    assert 'ALIAS_CONFLICT' in codes
    conflict = next(error for error in report['errors']
                    if error['code'] == 'ALIAS_CONFLICT')
    assert conflict['location'] == '第 1 条生图需求（图号 pic-a）'
    assert set(conflict['current']) == {'binding_table', '图号绑定表'}
    assert 'ALIAS_CONFLICT' in {issue['code'] for issue in report['issues']}


def test_summary_table_only_is_rejected_naming_image_numbers(env):
    """顶层汇总表不能替代逐项表：报 SUMMARY_TABLE 并点名缺少逐项表的图号。"""
    item = {key: value for key, value in request_payload('pic-a').items()
            if key != '图号绑定表'}
    report = precheck_report(env, {'汇总表': [{'图号': 'pic-a', '素材编号': 'ready-image'}],
                                   'requests': [item]})
    codes = [error['code'] for error in report['errors']]
    assert 'SUMMARY_TABLE' in codes and 'BINDING_TABLE_MISSING' in codes
    summary = next(error for error in report['errors'] if error['code'] == 'SUMMARY_TABLE')
    assert summary['current']['缺少逐项表的图号'] == ['pic-a']
    missing = next(error for error in report['errors']
                   if error['code'] == 'BINDING_TABLE_MISSING')
    assert 'pic-a' in missing['location']


def test_empty_binding_table_cannot_bypass_reference_requirement(env):
    """实际传了参考图却交空绑定表不能绕过：报数量不一致；空交稿仍报 SUBMISSION_EMPTY。"""
    add_readable_asset(env, 'ready-image')
    report = precheck(env, {'requests': [request_payload(
        'pic-a', gen_mode='reference_to_image', gen_prompt='按图1参考',
        references=[{'asset_id': 'ready-image', 'purpose': '构图参考'}],
        图号绑定表=[])]})
    assert 'BINDING_COUNT' in {item['code'] for item in report['errors']}
    empty = precheck_report(env, {'requests': [], 'waiting': [], 'reused': []})
    assert 'SUBMISSION_EMPTY' in {item['code'] for item in empty['errors']}


def test_prompt_numbers_accept_chinese_and_english_styles(env):
    """提示词图号同时接受「图1」「image 1」「Picture 1」，都能对上逐图表。"""
    add_readable_asset(env, 'ready-image')
    binding = [{'number': 1, 'order': 1, 'asset_id': 'ready-image',
                'purpose': '构图参考', 'version': 1}]
    reference = [{'asset_id': 'ready-image', 'purpose': '构图参考'}]
    requests = [
        request_payload('pic-a', gen_mode='reference_to_image', gen_prompt='按图1参考',
                        references=reference, 图号绑定表=binding),
        request_payload('pic-b', shot='S02', gen_mode='reference_to_image',
                        gen_prompt='按 image 1 参考', references=reference, 图号绑定表=binding),
        request_payload('pic-c', segment_id='seg2', shot='S03',
                        gen_mode='reference_to_image', gen_prompt='按 Picture 1 参考',
                        references=reference, 图号绑定表=binding),
    ]
    report = precheck(env, {'requests': requests})
    assert report['valid'] is True, report['errors']


def test_issue_fields_carry_location_image_no_and_next_action(env):
    """问题项带具体位置、图号、原因和下一步，格式问题不重开轮次、不自动重试。"""
    item = {key: value for key, value in request_payload('pic-a').items()
            if key != '路线记录'}
    report = precheck_report(env, {'requests': [item]})
    assert report['ok'] is False and report['guidance']
    error = next(item for item in report['errors'] if item['code'] == 'ROUTE_MISSING')
    for key in ('location', 'image_no', 'current', 'expected', 'reason', 'fix',
                'next_action', 'status'):
        assert key in error
    assert error['image_no'] == 'pic-a' and 'pic-a' in error['location']
    issue = next(item for item in report['issues'] if item['code'] == 'ROUTE_MISSING')
    assert issue['location'] == error['location'] and issue['reopen_round'] is False
    assert issue['auto_retry'] is False and issue['next_action']


def test_production_batch_no_longer_rejects_before_image_handoff(env):
    """旧硬拒绝已退位：英文别名与空绑定表的交稿由备图校验器出清单，不再一句话整篇驳回。"""
    payload = {'requests': [{'segment_id': 'seg1', 'shot': 'S01', 'frame': 1,
                             'image_no': 'pic-a', 'type': '场景', 'cat1': '场景',
                             'need': '峰顶远景', 'desc': '峰顶远景',
                             'gen_prompt': '峰顶远景', 'gen_mode': 'text_to_image',
                             'binding_table': [], 'references': []}],
               'waiting': [], 'reused': []}
    from backend.drama.pipeline_production import production_batch
    assert production_batch('image_prepare', payload, {}) is payload
    report = precheck(env, payload)
    assert {item['code'] for item in report['errors']} >= {'ROUTE_MISSING',
                                                           'CHECKLIST_MISSING'}


# ---------------------------------------------------------------- 10) 段号精确匹配与整稿预检
# 第三集现场：第 11 段完整编号 32 位，实交 31 位（末尾少一个 3）；最后两条都写 S16。
LONG_SEG_11 = '12bc0df9fc0e4f38866f72bfbd6fb3d3'
LONG_SEG_12 = 'f8ac21d34e7b4c2a9d1e5f6a7b8c9d0e'
LONG_SEG_13 = 'a1b2c3d4e5f60718293a4b5c6d7e8f90'


def add_segment(env, segment_id, number, shots, *, order=None, start=0, end=3000,
                status='active', parent='episode'):
    """补一条生成段；shots 是镜号列表，按同一个起止秒登记覆盖。"""
    with env.db.transaction() as db:
        env.db.add(db, 'drama_segment', {
            'no': number, 'order': order if order is not None else number, 'duration': 6,
            'scene_id': 'scene',
            'shot_coverage': [{'shot': shot, 'start': start, 'end': end} for shot in shots],
            'keyframes': []}, status, parent=parent, id=segment_id)


def long_segment_env(env):
    """在默认两段后补到第 13 段：第 11 段覆盖 S15，第 12、13 段都覆盖 S16。"""
    for number in range(3, 11):
        add_segment(env, f'seg{number}', number, [f'S{number:02d}'])
    add_segment(env, LONG_SEG_11, 11, ['S15'])
    add_segment(env, LONG_SEG_12, 12, ['S16'], start=0, end=2000)
    add_segment(env, LONG_SEG_13, 13, ['S16'], start=2000, end=4000)
    return env


def frozen_delivery_run(env, *, version=None, segments=None, task_code='KH4TDU'):
    """构造真实轮次行（带内部编号）与冻结段清单，短编号按轮次+清单版本登记。"""
    with env.db.transaction() as db:
        if segments is None:
            segments = [{'id': row['id'], **row}
                        for row in env.drama.list_segments(db, 'episode')]
        version = version or image_handoff.segment_list_version(segments)
        env.db.add(db, 'drama_pipeline_run', {
            'production_stage': 'image_prepare',
            'request': {'episode_id': 'episode', 'project_id': 'project'},
            'tasks': [{'id': 'task-1', 'phase': 'production_evidence_release',
                       'state': 'running',
                       'dispatch_binding': {'task_code': task_code}}],
            'inputs': {'segments': segments, 'segment_list_version': version,
                       'available_assets': [],
                       'adopted': {'document_id': 'storyboard', 'revision': 1},
                       'image_plan_adopted': {'document_id': 'plan', 'revision': 1},
                       'historical_images': [], 'white_model_captures': [],
                       'registered_images': [], 'pending_preparation': []}},
            'running', parent='project', id='run-seg')
        return db.get(Entity, 'run-seg'), version


def segment_error(report, code='WAITING_SEGMENT'):
    return next(item for item in report['errors'] if item['code'] == code)


def test_waiting_full_segment_id_matches_exactly(env):
    """完整段编号精确匹配：收下并保留完整编号，不靠前缀或镜号推断。"""
    long_segment_env(env)
    report = precheck_report(env, {'waiting': [
        {'segment_id': LONG_SEG_11, 'shot': 'S15', 'reason': '缺本镜白模截图'}]})
    assert report['ok'] is True, report['errors']
    waiting = report['normalized']['waiting'][0]
    assert waiting['segment_id'] == LONG_SEG_11
    assert waiting['segment_source'] == 'full'


def test_waiting_truncated_segment_reports_missing_last_digit(env):
    """缺末位：一次报出条目、镜号、实际位数、首个差异位置与本轮候选，不自动补位。"""
    long_segment_env(env)
    report = precheck_report(env, {'waiting': [
        {'segment_id': LONG_SEG_11[:-1], 'shot': 'S15', 'scope': 'S15握手',
         'reason': '待S10暂停S15'}]})
    error = segment_error(report)
    assert error['input_length'] == 31
    assert error['first_difference'] == {'position': 32, 'kind': 'missing',
                                         'received': '', 'expected': '3'}
    assert error['detail']['problem'] == 'truncated'
    assert '收到 31 位' in error['reason'] and '第 32 位缺失' in error['reason']
    assert '第 11 段' in error['reason']
    assert error['candidates'][0]['segment_id'] == LONG_SEG_11
    assert 'S15握手' in error['location']
    # 预检不补位、不写需求、不签回执：正常化结果里不会出现被补全的第 11 段。
    assert all(item['segment_id'] != LONG_SEG_11 for item in report['normalized']['waiting'])
    assert report['received'] is False


def test_request_with_truncated_segment_lists_all_errors_once(env):
    """生图需求里的段号缺位与其他问题在同一份预检里一次返回。"""
    long_segment_env(env)
    item = request_payload('pic-a', segment_id=LONG_SEG_11[:-1], shot='S15')
    item.pop('路线记录')
    report = precheck_report(env, {'requests': [item]})
    codes = [error['code'] for error in report['errors']]
    assert 'SEGMENT_NOT_FOUND' in codes and 'ROUTE_MISSING' in codes
    error = segment_error(report, 'SEGMENT_NOT_FOUND')
    assert error['detail']['problem'] == 'truncated'
    assert '第 32 位缺失' in error['reason']


def test_segment_from_other_episode_is_rejected_as_cross_episode(env):
    """跨集：编号属于另一集时点明所属集，不当作本集缺位或前缀补位。"""
    long_segment_env(env)
    with env.db.transaction() as db:
        env.db.add(db, 'drama_episode', {'no': 2}, parent='project', id='episode-2')
    add_segment(env, 'other-seg', 1, ['S01'], parent='episode-2')
    report = precheck_report(env, {'waiting': [
        {'segment_id': 'other-seg', 'shot': 'S01', 'reason': '缺料'}]})
    error = segment_error(report)
    assert error['detail']['problem'] == 'cross_episode'
    assert error['detail']['segment_episode']['no'] == 2
    assert '属于' in error['reason'] and '不是本集' in error['reason']


def test_removed_segment_is_rejected_and_marked_removed(env):
    """已移除：数据库里存在但状态为删除的段不能交，单列已移除原因。"""
    long_segment_env(env)
    add_segment(env, 'removed-seg', 20, ['S17'], status='deleted')
    report = precheck_report(env, {'waiting': [
        {'segment_id': 'removed-seg', 'shot': 'S17', 'reason': '缺料'}]})
    error = segment_error(report)
    assert error['detail']['problem'] == 'removed'
    assert '已移除' in error['reason']


def test_same_shot_in_multiple_segments_lists_each_coverage(env):
    """同一镜号跨多个段时列出各段覆盖范围；挂错段时指出另外的候选段。"""
    long_segment_env(env)
    accepted = precheck_report(env, {'waiting': [
        {'segment_id': LONG_SEG_12, 'shot': 'S16', 'reason': '缺料'}]})
    assert accepted['ok'] is True, accepted['errors']
    shared = accepted['segment_list']['shared_shots']['S16']
    assert {row['segment_id'] for row in shared} == {LONG_SEG_12, LONG_SEG_13}
    assert {(row['start'], row['end']) for row in shared} == {(0, 2000), (2000, 4000)}
    wrong = precheck_report(env, {'waiting': [
        {'segment_id': LONG_SEG_12, 'shot': 'S15', 'reason': '缺料'}]})
    shot_error = next(item for item in wrong['errors'] if item['code'] == 'WAITING_SHOT')
    assert shot_error['shot_segments'][0]['segment_id'] == LONG_SEG_11
    assert '第 11 段' in shot_error['reason']


def test_short_segment_code_resolves_to_full_id_with_run_scope(env):
    """可选短编号：按轮次与清单版本唯一解析并存完整编号，列表版本一并回显。"""
    long_segment_env(env)
    run, version = frozen_delivery_run(env)
    with env.db.transaction() as db:
        code = env.mcp.short_ids.code_for_segment(db, run.id, version, LONG_SEG_11)
    report = precheck_report(env, {'waiting': [
        {'segment_code': code, 'shot': 'S15', 'reason': '缺本镜白模截图'}]}, run)
    assert report['ok'] is True, report['errors']
    waiting = report['normalized']['waiting'][0]
    assert waiting['segment_id'] == LONG_SEG_11 and waiting['segment_source'] == 'short_code'
    assert report['segment_list']['opening']['version'] == version
    assert report['segment_list_version'] == version
    assert report['segment_list']['changed'] is False


def test_expired_short_segment_code_is_rejected_with_expected_version(env):
    """过期：短编号按旧清单版本登记时拒绝，并带出它实际所属的版本。"""
    long_segment_env(env)
    run, version = frozen_delivery_run(env)
    with env.db.transaction() as db:
        code = env.mcp.short_ids.code_for_segment(db, run.id, 'old-version-01', LONG_SEG_11)
    report = precheck_report(env, {'waiting': [
        {'segment_code': code, 'shot': 'S15', 'reason': '缺料'}]}, run)
    error = segment_error(report)
    assert error['detail']['problem'] == 'short_expired'
    assert error['detail']['code_segment_list_version'] == 'old-version-01'
    assert '过期' in error['reason']
    assert all(item['segment_id'] != LONG_SEG_11 for item in report['normalized']['waiting'])


def test_short_segment_code_conflict_returns_candidates(env):
    """短编号冲突：本轮清单里同一短编号对应多段时拒绝并列出各段。"""
    long_segment_env(env)
    with env.db.transaction() as db:
        segments = [{'id': row['id'], **row}
                    for row in env.drama.list_segments(db, 'episode')]
    for segment in segments:
        if segment['id'] in (LONG_SEG_12, LONG_SEG_13):
            segment['short_code'] = 'AB2345'
    run, _ = frozen_delivery_run(env, segments=segments)
    report = precheck_report(env, {'waiting': [
        {'segment_code': 'AB2345', 'shot': 'S16', 'reason': '缺料'}]}, run)
    error = segment_error(report)
    assert error['detail']['problem'] == 'short_conflict'
    assert {row['segment_id'] for row in error['candidates']} == {LONG_SEG_12, LONG_SEG_13}


def test_full_and_short_segment_code_must_agree(env):
    """与完整编号矛盾：完整编号与短编号指向不同段时拒绝，不静默取一侧。"""
    long_segment_env(env)
    run, version = frozen_delivery_run(env)
    with env.db.transaction() as db:
        code = env.mcp.short_ids.code_for_segment(db, run.id, version, LONG_SEG_12)
    report = precheck_report(env, {'waiting': [
        {'segment_id': LONG_SEG_11, 'segment_code': code, 'shot': 'S15',
         'reason': '缺料'}]}, run)
    error = segment_error(report)
    assert error['detail']['problem'] == 'short_mismatch'
    assert error['detail']['full_segment_id'] == LONG_SEG_11
    assert error['detail']['code_segment_id'] == LONG_SEG_12
    assert all(not item['segment_id'] for item in report['normalized']['waiting'])


def test_unregistered_short_like_string_is_not_resolved(env):
    """普通字符串不得当短编号：不是本轮下发过的短编号就拒绝，不按前缀补位。"""
    long_segment_env(env)
    run, _ = frozen_delivery_run(env)
    report = precheck_report(env, {'waiting': [
        {'segment_code': 'AAA234', 'shot': 'S15', 'reason': '缺料'}]}, run)
    error = segment_error(report)
    assert error['detail']['problem'] == 'short_not_found'
    assert '不是本轮已下发' in error['reason']
    prefix = precheck_report(env, {'waiting': [
        {'segment_id': LONG_SEG_11[:8], 'shot': 'S15', 'reason': '缺料'}]}, run)
    prefix_error = segment_error(prefix)
    assert prefix_error['detail']['candidates'][0]['segment_id'] == LONG_SEG_11
    assert all(item['segment_id'] != LONG_SEG_11 for item in prefix['normalized']['waiting'])


def test_removed_after_start_blocks_formal_submit_with_changes(env):
    """开工后变化：预检记录两版权限版本，引用段被移除时预检报变化、正式提交退回。"""
    long_segment_env(env)
    run, version = frozen_delivery_run(env)
    payload = {'waiting': [{'segment_id': LONG_SEG_11, 'shot': 'S15', 'reason': '缺料'}]}
    first = precheck_report(env, payload, run)
    assert first['ok'] is True, first['errors']
    assert first['segment_list']['opening']['version'] == version
    assert first['segment_list']['checked']['version'] == version
    with env.db.transaction() as db:
        row = db.get(Entity, LONG_SEG_11)
        env.db.change(row, {**row.data, 'shot_coverage': [{'shot': 'S17', 'start': 0,
                                                           'end': 3000}]})
    second = precheck_report(env, payload, run)
    assert second['segment_list']['changed'] is True
    change = next(item for item in second['segment_list']['changes']
                  if item['segment_id'] == LONG_SEG_11)
    assert change['type'] == 'changed' and change['fields'][0]['field'] == 'shot_coverage'
    error = segment_error(second)
    assert error['problem'] == 'changed_after_start'
    with env.db.transaction() as db:
        with pytest.raises(DramaError) as error_info:
            image_handoff.register_submission(env.mcp, db, 'episode', payload, run=run)
    assert error_info.value.code == 'SEGMENT_LIST_CHANGED'
    assert error_info.value.extra['changes']
    # 段被移除时也按开工后变化列出，不按“编号不存在”笼统处理。
    with env.db.transaction() as db:
        row = db.get(Entity, LONG_SEG_11)
        db.delete(row)
    third = precheck_report(env, payload, run)
    removed = next(item for item in third['segment_list']['changes']
                   if item['segment_id'] == LONG_SEG_11)
    assert removed['type'] == 'removed'
    assert segment_error(third)['problem'] == 'removed_after_start'


def test_register_rejects_stale_precheck_segment_list_version(env):
    """正式提交复核预检版本：预检后清单变化时退回，并给出旧版本与当前版本。"""
    long_segment_env(env)
    payload = {'waiting': [{'segment_id': LONG_SEG_11, 'shot': 'S15', 'reason': '缺料'}],
               'segment_list_version': 'stale-version'}
    with env.db.transaction() as db:
        with pytest.raises(DramaError) as error_info:
            image_handoff.register_submission(env.mcp, db, 'episode', payload)
    assert error_info.value.code == 'SEGMENT_LIST_CHANGED'
    assert error_info.value.extra['expected_version'] == 'stale-version'
    assert error_info.value.extra['current_version']


def test_eighteen_waiting_items_report_only_the_bad_one_at_once(env):
    """第三集现场：18 条等待事项里只有第 16 条段号少一位，一次预检只报这一条并给出候选。"""
    long_segment_env(env)
    with env.db.transaction() as db:
        segments = env.drama.list_segments(db, 'episode')
    waiting = []
    for index, segment in enumerate(segments):
        shot = (segment.get('shot_coverage') or [{}])[0].get('shot') or f'S{index + 1:02d}'
        waiting.append({'segment_id': segment['id'], 'shot': shot, 'frame': 1,
                        'reason': f'缺 {shot} 白模截图'})
    for offset in range(18 - len(waiting)):
        segment = segments[offset]
        shot = (segment.get('shot_coverage') or [{}])[0].get('shot') or 'S01'
        waiting.append({'segment_id': segment['id'], 'shot': shot, 'frame': 2,
                        'reason': f'缺 {shot} 第 2 帧参考'})
    waiting[15] = {'segment_id': LONG_SEG_11[:-1], 'shot': 'S15', 'scope': 'S15握手',
                   'reason': '待S10暂停S15'}
    report = precheck_report(env, {'waiting': waiting})
    assert len(report['errors']) == 1
    error = report['errors'][0]
    assert error['code'] == 'WAITING_SEGMENT'
    assert error['location'].startswith('第 16 条')
    assert error['input_length'] == 31 and '第 32 位缺失' in error['reason']
    assert error['candidates'][0]['segment_id'] == LONG_SEG_11
    assert len(report['normalized']['waiting']) == 18
    assert report['normalized']['waiting'][15]['segment_id'] == ''
    assert report['normalized']['waiting'][15]['shot'] == 'S15'
    assert report['received'] is False
    assert report['segment_list']['changed'] is False


def test_frozen_subset_scope_does_not_block_on_other_segments(env):
    """按指定段重跑时冻结清单是子集：本集其他段只作新增提示，不当作开工后变化退回。"""
    long_segment_env(env)
    with env.db.transaction() as db:
        subset = [{'id': row['id'], **row}
                  for row in env.drama.list_segments(db, 'episode')
                  if row['id'] == LONG_SEG_11]
    run, version = frozen_delivery_run(env, segments=subset)
    payload = {'waiting': [{'segment_id': LONG_SEG_11, 'shot': 'S15', 'reason': '缺料'}]}
    report = precheck_report(env, payload, run)
    assert report['ok'] is True, report['errors']
    assert report['segment_list']['changed'] is False
    assert report['segment_list']['additions']
    assert all(item['type'] == 'added' for item in report['segment_list']['additions'])
    with env.db.transaction() as db:
        result = image_handoff.register_submission(env.mcp, db, 'episode', payload, run=run)
    assert result['receipt']['segment_list_version'] == version
    assert result['receipt']['segment_list']['changed'] is False




def test_workflow_choice_must_match_route_and_precheck_does_not_enqueue(env):
    report = precheck(env, {'requests': [request_payload(
        'pic-wrong', image_workflow_id='v162-h3-panorama-text')]})
    assert not report['valid']
    assert any(item['code'] == 'IMAGE_WORKFLOW_INVALID' for item in report['errors'])
    assert entity_ids(env, 'drama_job') == set()


def test_legacy_receipt_can_resume_without_implicitly_rebinding(env):
    first = register(env, {'submission': 'image_prepare', 'requests': [request_payload('pic-legacy')]})
    request_id = first['receipt']['registered'][0]['request_id']
    with env.db.transaction() as db:
        row = db.get(Entity, request_id)
        env.db.change(row, {**row.data, 'image_workflow_id': ''})
    second = register(env, {'submission': 'image_prepare', 'requests': [request_payload('pic-legacy')]})
    assert second['receipt']['resumed'][0]['request_id'] == request_id
    assert second['requests'][0]['image_workflow_id'] == ''
    assert entity_ids(env, 'drama_job') == set()
