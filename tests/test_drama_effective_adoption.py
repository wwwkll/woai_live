"""取消采用后的默认生效验收：图片/素材/规划读时生效推导、无需 apply、打回与预览版本。

全部使用内存 SQLite 与本地临时存储；不启动服务、不连生产库、不调用 ComfyUI/Tela。
"""
import threading
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, Database, Entity
from backend.drama import adoption, image_handoff
from backend.drama import pipeline_images as images
from backend.drama import pipeline_runs as runs_module
from backend.drama.mcp_api import DramaMcp
from backend.drama.pipeline_production import IMAGE_CHECKS
from backend.drama.service import DramaService
from backend.storage import LocalStore


def memory_database():
    engine = create_engine('sqlite://', poolclass=StaticPool,
                          connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    return engine, database


def build_env(tmp_path):
    """项目、集、场、生成段、采用分镜与一份未放行的素材规划表。"""
    engine, database = memory_database()
    store = LocalStore(tmp_path / 'objects')
    service = SimpleNamespace(db=database, store=store, lock=threading.RLock(), config={})
    drama = DramaService(service)
    queue = SimpleNamespace()
    mcp = DramaMcp(service, queue=queue)
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '测试项目'}, id='project')
        database.add(db, 'drama_episode', {'no': 1}, parent='project', id='episode')
        database.add(db, 'drama_scene', {'no': 1, 'title': '场01'}, parent='episode', id='scene')
        database.add(db, 'drama_segment', {
            'no': 1, 'order': 1, 'duration': 6, 'scene_id': 'scene',
            'shot_coverage': [{'shot': 'S01', 'start': 0, 'end': 3000}],
            'keyframes': []}, parent='episode', id='seg1')
        database.add(db, 'drama_document', {
            'project_id': 'project', 'episode_id': 'episode', 'type': 'storyboard',
            'revision': 1, 'draft': '# 分镜稿\n\n正文'}, id='storyboard', parent='episode')
        database.add(db, 'drama_asset', {'type': '场景', 'name': '成品图',
                                         'media_key': 'images/pic-01.png',
                                         'mime': 'image/png'}, 'active', parent='project',
                     id='asset-01')
    return SimpleNamespace(engine=engine, db=database, store=store, service=service,
                           drama=drama, mcp=mcp)


@pytest.fixture()
def env(tmp_path):
    built = build_env(tmp_path)
    yield built
    built.engine.dispose()


def add_plan(env, plan_id, *, created=1.0, released=False, revision=1, rejected=False,
             adopted_storyboard=True):
    data = {'project_id': 'project', 'episode_id': 'episode', 'type': 'handover',
            'pipeline_stage': 'image_plan', 'revision': revision,
            'draft': '# 本集素材规划表\n\n```json\n{"本集素材规划表": []}\n```\n'}
    if adopted_storyboard:
        data['adopted_storyboard'] = {'document_id': 'storyboard', 'revision': 1}
    if rejected:
        data['pipeline_rejections'] = [{'revision': revision, 'reason': '这张不行',
                                        'operator': '用户', 'at': '2026-12-13T23:00:00+08:00'}]
    with env.db.transaction() as db:
        row = env.db.add(db, 'drama_document', data, id=plan_id, parent='episode')
        row.created = created
        if released:
            env.db.add(db, 'drama_pipeline_run', {
                'production_stage': 'image_plan', 'conversation': 'chat',
                'request': {'episode_id': 'episode', 'project_id': 'project'},
                'adopted': {'document_id': 'storyboard', 'revision': 1},
                'documents': {'image_plan': {'id': plan_id, 'revision': 1}},
                'inputs': {}, 'tasks': []},
                'released', parent='project', id='run-' + plan_id)


def add_request(env, request_id, *, status='pending', asset_id='', **extra):
    data = {'project_id': 'project', 'episode_id': 'episode', 'segment_ids': ['seg1'],
            'type': '场景', 'cat1': '场景', 'name': request_id, 'need': '画面', 'desc': '画面',
            'gen_prompt': '峰顶远景', 'gen_mode': 'text_to_image', 'image_no': request_id,
            'shot': 'S01', 'frame': 1, 'asset_id': asset_id, 'references': []}
    data.update(extra)
    with env.db.transaction() as db:
        env.db.add(db, 'drama_asset_request', data, status, parent='seg1', id=request_id)


def test_released_latest_plan_is_effective_without_adoption(env):
    """没有采用记录时按已放行的最新一版规划推导生效版本；旧版本保留可查。"""
    add_plan(env, 'plan-v1', created=1, released=True)
    add_plan(env, 'plan-v2', created=2, released=True)
    with env.db.transaction() as db:
        assert adoption.latest_released_plan(db, 'project', 'episode').id == 'plan-v2'
        view = images.image_adoption(env.drama, db, 'episode')
        assert view['image_plan_adoption'] == {'document_id': 'plan-v2', 'revision': 1}
        assert db.get(Entity, 'plan-v1') is not None


def test_explicit_adoption_still_wins_over_newer_release(env):
    """有显式采用关系时继续以采用版本为准，不会被后来放行、但没记采用的新版顶替。"""
    add_plan(env, 'plan-v1', created=1, released=True)
    add_plan(env, 'plan-v2', created=2, released=True, adopted_storyboard=False)
    with env.db.transaction() as db:
        segment = db.get(Entity, 'seg1')
        env.db.change(segment, {**segment.data,
                                'pipeline_image_plan': {'document_id': 'plan-v1', 'revision': 1}})
        view = images.image_adoption(env.drama, db, 'episode')
        assert view['image_plan_adoption']['document_id'] == 'plan-v1'


def test_user_rejected_plan_version_is_skipped(env):
    """用户明确打回的规划版本不再作为生效版本，自动回退到上一版。"""
    add_plan(env, 'plan-v1', created=1, released=True)
    add_plan(env, 'plan-v2', created=2, released=True, rejected=True)
    with env.db.transaction() as db:
        assert adoption.latest_released_plan(db, 'project', 'episode').id == 'plan-v1'
        assert adoption.revisions(db.get(Entity, 'plan-v2'))


def test_request_effectiveness_needs_real_image_not_placeholder(env):
    """登记时的占位素材不算成品；上传/生成/复用才有可用成品，apply 不是前置。"""
    add_request(env, 'placeholder', status='pending', asset_id='asset-01')
    add_request(env, 'uploaded', status='pending',
                effective={'status': 'effective', 'source': 'uploaded', 'at': '2026-12-13T23:00:00+08:00',
                           'asset_id': 'asset-01', 'media_key': 'images/pic-01.png', 'version': 1})
    add_request(env, 'generated', status='pending', resolved_asset_id='asset-01',
                candidate_media_key='images/pic-01.png')
    with env.db.transaction() as db:
        placeholder = db.get(Entity, 'placeholder').data
        uploaded = db.get(Entity, 'uploaded').data
        generated = db.get(Entity, 'generated').data
    assert adoption.request_effective(placeholder) is False
    assert adoption.request_effective(uploaded) is True
    assert adoption.request_effective(generated) is True


def test_user_rejection_turns_image_to_rework_and_keeps_original(env):
    """用户明确打回后该图转待返修，原因、操作人和时间可查，原内容仍在。"""
    add_request(env, 'pic-01', status='pending', resolved_asset_id='asset-01',
                candidate_media_key='images/pic-01.png',
                rejection=[{'reason': '手部畸形，重做', 'operator': '用户',
                            'at': '2026-12-13T22:59:00+08:00', 'asset_id': 'asset-01',
                            'media_key': 'images/pic-01.png', 'version': 1, 'scope': 'image'}])
    with env.db.transaction() as db:
        data = db.get(Entity, 'pic-01').data
        assert adoption.request_effective(data) is False
        assert adoption.request_rejection(data)['reason'] == '手部畸形，重做'
        assert data['resolved_asset_id'] == 'asset-01'
        view = {item['request_id']: item for item in
                images.image_request_view(env.drama, db, 'episode')}
        assert view['pic-01']['status'] == 'rework'
        assert view['pic-01']['status_label'] == '待返修'
        assert view['pic-01']['rejection']['operator'] == '用户'


def test_generated_image_is_effective_without_confirmation(env):
    """生成成功的图片直接按已生效展示，不再停在待确认或要求 apply。"""
    add_request(env, 'pic-02', status='pending', resolved_asset_id='asset-01',
                candidate_media_key='images/pic-01.png')
    with env.db.transaction() as db:
        view = {item['request_id']: item for item in
                images.image_request_view(env.drama, db, 'episode')}
        assert view['pic-02']['status'] == 'adopted'
        assert view['pic-02']['status_label'] == '已生效'
        assert view['pic-02']['selectable'] is False


def test_keyframe_is_usable_without_confirmation_but_rejected_is_not(env):
    """关键帧有图即可用于下游；用户打回或返修中的帧不算可用。"""
    with env.db.transaction() as db:
        segment = db.get(Entity, 'seg1')
        env.db.change(segment, {**segment.data, 'keyframes': [{
            'id': 'kf-1', 'segment_id': 'seg1', 'shot': 'S01', 'frame': 1, 'current': True,
            'status': 'pending', 'adopted_storyboard': {'document_id': 'storyboard', 'revision': 1},
            'image': {'asset_id': 'asset-01', 'media_key': 'images/pic-01.png',
                      'mime': 'image/png'},
            'references': [], 'notes': [], 'created': '2026-12-13T10:00:00+08:00'}]})
    with env.db.transaction() as db:
        frames = env.drama.list_keyframes(db, 'episode', 'project')
        assert adoption.keyframe_usable(frames[0]) is True
    with env.db.transaction() as db:
        segment = db.get(Entity, 'seg1')
        frames = list(segment.data['keyframes'])
        frames[0] = {**frames[0], 'status': 'changes_requested'}
        env.db.change(segment, {**segment.data, 'keyframes': frames})
    with env.db.transaction() as db:
        assert adoption.keyframe_usable(env.drama.list_keyframes(db, 'episode', 'project')[0]) is False


def test_registration_without_plan_registers_and_shows_placeholder(env):
    """没有放行规划时登记照常成功，分镜台仍能定位图位，规划缺失只作补料提示。"""
    with env.db.transaction() as db:
        report = image_handoff.validate_submission(env.mcp, db, 'episode', {'requests': [{
            'segment_id': 'seg1', 'shot': 'S01', 'frame': 1, 'image_no': 'pic-a',
            'type': '场景', 'cat1': '场景', 'need': '峰顶远景', 'desc': '峰顶远景',
            'gen_prompt': '峰顶远景', 'gen_mode': 'text_to_image',
            '图号绑定表': [], '路线记录': {'category': 'G', 'world_tier': '四档',
                                          'skill': '文生图', 'reason': '空场'},
            '生成前检查表': {name: {'result': 'passed', 'evidence': '已核对'}
                                for name in IMAGE_CHECKS}}]})
        assert report['ok'] is True, report['errors']
        assert any('规划' in hint for hint in report['hints'])
        registered = image_handoff.register_submission(env.mcp, db, 'episode', {'requests': [{
            'segment_id': 'seg1', 'shot': 'S01', 'frame': 1, 'image_no': 'pic-a',
            'type': '场景', 'cat1': '场景', 'need': '峰顶远景', 'desc': '峰顶远景',
            'gen_prompt': '峰顶远景', 'gen_mode': 'text_to_image',
            '图号绑定表': [], '路线记录': {'category': 'G', 'world_tier': '四档',
                                          'skill': '文生图', 'reason': '空场'},
            '生成前检查表': {name: {'result': 'passed', 'evidence': '已核对'}
                                for name in IMAGE_CHECKS}}]})
        assert registered['receipt']['adopted']['image_plan'] is None
        requests = images.image_request_view(env.drama, db, 'episode')
        assert [item['image_no'] for item in requests] == ['pic-a']


def test_pending_keyframe_can_be_reused_and_published(env):
    """待确认关键帧也可被复用：相机历史与发布复用不再要求事先人工确认。"""
    from backend.drama import pipeline_camera

    with env.db.transaction() as db:
        segment = db.get(Entity, 'seg1')
        env.db.change(segment, {**segment.data, 'keyframes': [{
            'id': 'kf-1', 'segment_id': 'seg1', 'shot': 'S01', 'frame': 1, 'current': True,
            'status': 'pending', 'adopted_storyboard': {'document_id': 'storyboard', 'revision': 1},
            'image': {'asset_id': 'asset-01', 'media_key': 'images/pic-01.png',
                      'mime': 'image/png', 'asset_version': 1},
            'references': [], 'source_references': [], 'notes': [],
            'created': '2026-12-13T10:00:00+08:00'}]})
    profiles = [{'profile_id': 'site', 'cameras': {'cam-1': {
        'state_id': 'state-1', 'angle_group': '峰顶远景', 'direction': '朝山顶',
        'images': [{'kind': '关键帧', 'asset_id': 'asset-01', 'media_key': 'images/pic-01.png',
                    'status': '已出图', 'used_by': [{'segment_id': 'seg1', 'shot': 'S01',
                                                    'frame': 1}]}]}}}]
    with env.db.transaction() as db:
        history = pipeline_camera.camera_history(db, profiles)
        assert [item['asset_id'] for item in history] == ['asset-01']
        frame = env.drama.publish_keyframe(db, 'seg1', {
            'shot': 'S01', 'frame': 1, 'asset_id': 'asset-01', 'document_id': 'storyboard'},
            reuse_source=history[0]['source_frame'])
        assert frame['image']['media_key'] == 'images/pic-01.png'


def test_preview_start_fills_missing_adopted_revision(env, monkeypatch):
    """开工预览的采用版本必须带修订号：没传 revision 时按稿件当前修订补齐，不显示 null。"""
    monkeypatch.setattr(runs_module, 'production_inputs',
                        lambda *args, **kwargs: {'missing': [], 'adopted': None})
    definition = {'production': {'storyboard': {'step': 'storyboard'}},
                  'steps': [{'id': 'storyboard', 'name': '分镜'}],
                  'chain': ['storyboard'], 'dispatch': {}, 'review': {}}
    runs = runs_module.DirectorRuns(env.mcp, definition)
    with env.db.transaction() as db:
        preview = runs._preview_start(db, 'chat', {
            'stage': 'storyboard', 'project_id': 'project', 'episode_id': 'episode',
            'storyboard_document_id': 'storyboard'})
    assert preview['adopted'] is not None
    assert preview['adopted']['revision'] == 1
    assert preview['adopted']['document_id'] == 'storyboard'
