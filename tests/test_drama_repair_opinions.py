"""返修意见统一存储与合并查询：无成品保存、精确归属、幂等回读、版本与权限边界。"""
import io
import json

from PIL import Image
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from backend.database import Entity
from backend.drama import repair_opinions
from backend.drama.short_ids import ShortIds
from test_core import client  # noqa: F401  pytest 复用隔离客户端

OPINIONS = '/api/drama/repair-opinions'
PAGE_FIELDS = ('count', 'total', 'limit', 'offset', 'has_more', 'items')


def call(client, tool, payload):
    response = client.post('/api/drama-mcp/' + tool, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def ok(client, tool, payload):
    data = call(client, tool, payload)
    assert not data.get('isError'), data
    return data['data']


def http_ok(response):
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload.get('ok'), payload
    return payload['data']


def http_error(response, status, code):
    assert response.status_code == status, response.text
    payload = response.json()
    assert payload.get('ok') is False, payload
    assert payload['error']['code'] == code, payload
    return payload['error']


def submit(client, payload):
    return client.post(OPINIONS, json=payload)


def submit_ok(client, payload):
    return http_ok(submit(client, payload))


def list_opinions(client, **params):
    return client.get(OPINIONS, params=params)


def list_ok(client, **params):
    return http_ok(list_opinions(client, **params))


def plugin_query(client, payload):
    response = client.post('/api/drama-mcp/repair-opinions/query', json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def plugin_ok(client, payload):
    data = plugin_query(client, payload)
    assert data.get('ok') and not data.get('isError'), data
    return data['data']


def seed_episode(client, name='意见剧'):
    project = http_ok(client.post('/api/drama/projects', json={'name': name}))
    episode = http_ok(client.post('/api/drama/projects/%s/episodes' % project['id'],
                                  json={'no': 1, 'title': '第01集'}))
    scene = http_ok(client.post('/api/drama/episodes/%s/scenes' % episode['id'],
                                json={'title': '办公室', 'location': '办公室', 'time': '日'}))
    segment = http_ok(client.post('/api/drama/episodes/%s/segments' % episode['id'],
                                  json={'no': 1, 'duration': 5, 'intro': '第一段',
                                        'scene_id': scene['id'],
                                        'shot_coverage': [{'shot': 'S01', 'start': 0, 'end': 5}]}))
    return project, episode, segment


def add_segment(client, episode, no, shot):
    scenes = http_ok(client.get('/api/drama/episodes/%s/scenes' % episode['id']))
    scene_id = (scenes[0]['id'] if isinstance(scenes, list) else scenes['items'][0]['id']) if scenes else ''
    payload = {'no': no, 'duration': 5, 'intro': '第%s段' % no,
               'shot_coverage': [{'shot': shot, 'start': 0, 'end': 5}]}
    if scene_id:
        payload['scene_id'] = scene_id
    return http_ok(client.post('/api/drama/episodes/%s/segments' % episode['id'], json=payload))


def png_asset(client, project_id, name, color='blue'):
    buffer = io.BytesIO()
    Image.new('RGB', (4, 4), color).save(buffer, 'PNG')
    asset = http_ok(client.post('/api/drama/projects/%s/assets' % project_id,
                                json={'type': '场景', 'name': name, 'cat1': '场景图',
                                      'desc': '参照'}))
    response = client.post('/api/drama/assets/%s/file' % asset['id'],
                           files={'file': ('a.png', buffer.getvalue(), 'image/png')})
    assert response.status_code == 200, response.text
    return asset


def image_request_payload(image_no, shot='S01', frame=1):
    return {'slot': 'Picture 1', 'type': '场景', 'need': image_no, 'desc': '分镜图',
            'cat1': '场景', 'gen_prompt': '画面描述', 'gen_mode': 'text_to_image',
            'image_no': image_no, 'shot': shot, 'frame': frame}


def create_image_requests(client, project, segment, image_nos):
    requests = [image_request_payload(number) for number in image_nos]
    return ok(client, 'write', {'action': 'create_asset_request',
                                'project_id': project['id'],
                                'segment_id': segment['id'],
                                'requests': requests})['requests']


def publish_keyframe(client, segment, shot, frame, asset_id, references=None,
                     expected_keyframe_id=None):
    payload = {'action': 'publish_keyframe', 'segment_id': segment['id'],
               'shot': shot, 'frame': frame, 'asset_id': asset_id}
    if references is not None:
        payload['references'] = references
    if expected_keyframe_id:
        payload['expected_keyframe_id'] = expected_keyframe_id
    return ok(client, 'write', payload)


def entity_state(client, entity_id):
    with client.service.db.transaction() as db:
        row = db.get(Entity, entity_id)
        return row.version, json.loads(json.dumps(row.data, ensure_ascii=False))


def request_state(client, request_id):
    return entity_state(client, request_id)


def business_snapshot(client):
    """业务快照：除意见与短编号登记表外的全部实体，用于证明纯意见不改业务数据。"""
    with client.service.db.transaction() as db:
        rows = db.scalars(select(Entity).order_by(Entity.id)).all()
        return [(row.id, row.kind, row.parent, row.status, row.version,
                 json.dumps(row.data, ensure_ascii=False, sort_keys=True))
                for row in rows
                if row.kind not in ('drama_repair_opinion', 'drama_short_code')]


def job_snapshot(client):
    """生成任务快照：证明提交意见和打回都不创建生成任务。"""
    with client.service.db.transaction() as db:
        rows = db.scalars(select(Entity).where(Entity.kind == 'drama_job')
                          .order_by(Entity.id)).all()
        return [(row.id, row.parent, row.status, row.version,
                 json.dumps(row.data, ensure_ascii=False, sort_keys=True)) for row in rows]


def seed_plan(client, episode, revision=5, rows=None):
    rows = rows or [{'镜头': 'S01', '用途': '场景', '图片记录': {'pic-1': {}}}]
    doc_id = 'plan-' + episode['id']
    with client.service.db.transaction() as db:
        client.service.db.add(
            db, 'drama_document',
            {'episode_id': episode['id'], 'type': 'handover', 'pipeline_stage': 'image_plan',
             'scope': 'episode', 'title': '本集素材规划表', 'revision': revision,
             'draft': json.dumps({'本集素材规划表': rows}, ensure_ascii=False),
             'adopted_storyboard': {'document_id': 'sb-none', 'revision': 1}},
            parent=episode['id'], id=doc_id)
    return doc_id


def opinion_ids(envelope):
    return [item.get('opinion_id') or item.get('repair_id') for item in envelope['items']]


# --------------------------------------------------------------------------- 1 无成品保存与回读
def test_opinion_saved_without_keyframe_and_read_back(client):
    """无关键帧也能保存需求/镜头意见；不建空关键帧；未填状态能查到刚提交的意见。"""
    project, episode, segment = seed_episode(client, '无成品意见剧')
    requests = create_image_requests(client, project, segment, ['R1'])
    request_id = requests[0]['id']
    before = business_snapshot(client)

    created = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'request',
        'target': {'request_id': request_id, 'image_no': 'R1', 'shot': 'S01', 'frame': 1},
        'base_revision': 1, 'text': '第二张图的眼睛方向不对',
        'client_request_id': 'cid-request-1', 'operator': '验收员',
    })
    assert created['created'] is True and created['reused'] is False
    assert created['opinion_code'] == 'OP-000001'
    assert created['opinion_id'].startswith('op-')
    assert created['target_type'] == 'request'
    assert created['target']['request_id'] == request_id
    assert created['position']['shot'] == 'S01' and created['position']['frame'] == 1
    assert created['position']['segment_ids'] == [segment['id']]
    assert created['text'] == '第二张图的眼睛方向不对'
    assert created['submitted_by'] == '验收员'
    assert created['status'] == '待处理' and created['state'] == 'open'
    assert created['base_revision'] == 1
    assert created['snapshot']['request']['request_id'] == request_id
    assert created['readback']['verified'] is True
    assert created['readback']['opinion_id'] == created['opinion_id']
    assert created['linked_review'] is None

    shot = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'shot', 'target': {'shot': 'S01', 'segment_ids': [segment['id']]},
        'text': '这个镜头的拍法需要再想一下',
    })
    assert shot['opinion_code'] == 'OP-000002' and shot['state'] == 'open'
    assert shot['position']['shot'] == 'S01'
    assert shot['base_revision'] is None
    assert shot['snapshot']['shot'] == 'S01'

    # 纯意见不改业务数据：没有新关键帧、新需求、新任务或空素材。
    assert business_snapshot(client) == before

    # 未填状态：能查到刚提交的两条待处理意见，按最新在前。
    unfiltered = list_ok(client, project_id=project['id'])
    assert unfiltered['total'] == 2 and unfiltered['count'] == 2
    assert unfiltered['items'][0]['opinion_code'] == 'OP-000002'
    assert unfiltered['items'][1]['opinion_code'] == 'OP-000001'
    assert 'readback' not in unfiltered['items'][1]
    assert unfiltered['sources'] == {'opinion': 2}
    assert '新提交' in unfiltered['note']

    # 按集、意见编号、内部编号、请求编号回读同一条原文与位置。
    by_episode = list_ok(client, episode_id=episode['id'])
    assert by_episode['total'] == 2
    by_code = list_ok(client, opinion_code='OP-000001')
    assert by_code['total'] == 1
    first = by_code['items'][0]
    assert first['opinion_id'] == created['opinion_id']
    assert first['text'] == '第二张图的眼睛方向不对'
    assert first['target']['request_id'] == request_id
    assert first['status'] == '待处理' and first['state'] == 'open'
    assert first['request_id'] == request_id
    assert first['image_nos'] == ['R1']
    assert first['segment_id'] == segment['id']
    assert first['adopted_version'] is None and first['effective'] is None
    assert first['user_seen_version']['kind'] == 'request'
    assert first['user_seen_version']['asset_id'] == ''
    assert first['notes'][0]['text'] == '第二张图的眼睛方向不对'
    assert first['notes'][0]['opinion_id'] == created['opinion_id']
    assert first['history_executor'] == []
    assert '无法核实' in first['history_executor_note']
    assert first['user_seen_version']['revision'] == 1
    assert first['target_missing'] is False and first['target_changed'] is False

    by_internal = http_ok(client.get(OPINIONS + '/' + created['opinion_id']))
    assert by_internal['count'] == 1 and by_internal['items'][0]['opinion_id'] == created['opinion_id']
    assert by_internal['item']['opinion_code'] == 'OP-000001'
    by_code_path = http_ok(client.get(OPINIONS + '/OP-000001'))
    assert by_code_path['item']['opinion_id'] == created['opinion_id']

    by_client = list_ok(client, project_id=project['id'], client_request_id='cid-request-1')
    assert by_client['total'] == 1
    assert by_client['items'][0]['opinion_id'] == created['opinion_id']
    assert by_client['scope']['scope'] == 'opinion'

    missing = list_ok(client, project_id=project['id'], client_request_id='cid-never')
    assert missing['total'] == 0 and missing['items'] == []
    assert '没有找到该请求编号' in missing['note']
    assert list_ok(client, episode_id=episode['id'], shot='S99')['total'] == 0


# --------------------------------------------------------------------------- 2 规划占位与版本
def test_plan_placeholder_opinion_and_revision_conflict(client):
    """规划占位可提意见，不生图、不建需求；规划换版后按旧修订提交返回可核对冲突。"""
    project, episode, segment = seed_episode(client, '规划占位剧')
    plan_id = seed_plan(client, episode, revision=5)
    before = business_snapshot(client)

    no_base = submit(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'plan', 'target': {'plan_key': 'S01:pic-1'},
        'text': '这个位置应该用远景',
    })
    error = http_error(no_base, 400, 'INVALID_ARGUMENT')
    assert error['field'] == 'base_revision'

    created = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'plan', 'target': {'plan_key': 'S01:pic-1'},
        'base_revision': 5, 'text': '这个位置应该用远景', 'client_request_id': 'cid-plan-1',
    })
    assert created['created'] is True and created['target_type'] == 'plan'
    assert created['target']['plan_key'] == 'S01:pic-1'
    assert created['target']['plan_document_id'] == plan_id
    assert created['target']['plan_revision'] == 5
    assert created['position']['segment_ids'] == [segment['id']]
    assert created['position']['shot'] == 'S01' and created['position']['plan_key'] == 'S01:pic-1'
    assert created['snapshot']['plan']['document_id'] == plan_id
    assert created['snapshot']['plan']['revision'] == 5
    assert created['snapshot']['plan']['plan_item']['plan_key'] == 'S01:pic-1'
    assert created['adopted_version']['kind'] == 'plan'
    assert created['adopted_version']['revision'] == 5
    assert created['adopted_version']['request_id'] == ''
    assert created['user_seen_version']['kind'] == 'plan'
    assert business_snapshot(client) == before

    found = list_ok(client, episode_id=episode['id'], plan_key='S01:pic-1')
    assert found['total'] == 1 and found['items'][0]['opinion_id'] == created['opinion_id']
    assert found['items'][0]['plan_keys'] == ['S01:pic-1']
    assert list_ok(client, episode_id=episode['id'], plan_key='S01:pic-9')['total'] == 0

    # 规划换版：原意见仍可按编号回读并提示目标已变化；旧修订不能再提交。
    with client.service.db.transaction() as db:
        row = db.get(Entity, plan_id)
        client.service.db.change(row, {**row.data, 'revision': 6})
    old = http_ok(client.get(OPINIONS + '/' + created['opinion_id']))['item']
    assert old['target_changed'] is True
    assert old['current']['plan_revision'] == 6
    assert old['adopted_version']['kind'] == 'plan'
    assert old['adopted_version']['revision'] == 6
    assert old['user_seen_version']['revision'] == 5

    conflict = submit(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'plan', 'target': {'plan_key': 'S01:pic-1'},
        'base_revision': 5, 'text': '刷新前提交的意见',
    })
    error = http_error(conflict, 409, 'VERSION_CONFLICT')
    assert error['field'] == 'base_revision'
    assert '修订 6' in error['message'] and '修订 5' in error['message']
    assert error['current']['plan_revision'] == 6
    assert error['expected']['base_revision'] == 5

    refreshed = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'plan', 'target': {'plan_key': 'S01:pic-1'},
        'base_revision': 6, 'text': '刷新后重新提交', 'client_request_id': 'cid-plan-2',
    })
    assert refreshed['created'] is True and refreshed['opinion_code'] == 'OP-000002'


# --------------------------------------------------------------------------- 3 同镜多图精确归属
def test_same_shot_two_images_exact_request_and_reject(client):
    """同段同镜两张图：无法唯一定位时返回候选，不落到第一张；显式选择第二张只打回第二张。"""
    project, episode, segment = seed_episode(client, '同镜多图剧')
    requests = create_image_requests(client, project, segment, ['A', 'B'])
    first, second = requests[0]['id'], requests[1]['id']
    frame_asset = png_asset(client, project['id'], '帧图')
    frame = publish_keyframe(client, segment, 'S01', 1, frame_asset['id'])
    first_revision, _ = request_state(client, first)
    second_revision, _ = request_state(client, second)
    assert first_revision == second_revision == 2
    jobs_before = job_snapshot(client)

    # 发布后两张需求都带上了当前生效图：不指定图号/需求时无法唯一定位，返回候选供核对，
    # 不猜第一张，也不写入；直接打回同样被拒绝。
    for extra in ({'text': '画面整体偏暗'},
                  {'text': '不指定图位直接打回', 'reject': True}):
        ambiguous = submit(client, {
            'project_id': project['id'], 'episode_id': episode['id'],
            'target_type': 'keyframe', 'target': {'keyframe_id': frame['id']},
            **extra,
        })
        error = http_error(ambiguous, 409, 'TARGET_CONFLICT')
        candidates = error['current']['candidates']
        assert {item['request_id'] for item in candidates} == {first, second}
        assert {item['image_no'] for item in candidates} == {'A', 'B'}
        assert '镜头 S01' in error['message'] and '第 1 帧' in error['message']
        assert '多张图片需求' in error['message']

    # 明确选择第二张（图位 B、需求编号、图号都带上）并打回：只关联第二张。
    rejected = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'keyframe',
        'target': {'keyframe_id': frame['id'], 'request_id': second,
                   'image_no': 'B', 'shot': 'S01', 'frame': 1},
        'text': '第二张图的人物表情不对', 'client_request_id': 'cid-second-image',
        'reject': True,
    })
    assert rejected['created'] is True and rejected['state'] == 'rework'
    assert rejected['status'] == '待返修'
    assert rejected['target']['request_id'] == second
    assert rejected['target']['image_no'] == 'B'
    assert rejected['target']['request_link'] == 'explicit_request'
    assert rejected['linked_review']['type'] == 'keyframe'
    assert rejected['linked_review']['opinion_id'] == rejected['opinion_id']
    assert rejected['linked_review']['request_id'] == second
    assert rejected['linked_review']['image_no'] == 'B'

    _, first_data = request_state(client, first)
    _, second_data = request_state(client, second)
    assert not first_data.get('rejection')
    assert len(second_data.get('rejection') or []) == 1
    assert second_data['rejection'][0]['opinion_id'] == rejected['opinion_id']
    assert second_data['rework_status'] == '待返修'

    for request_id in (first, second):
        _, request_data = request_state(client, request_id)
        assert request_data.get('effective', {}).get('asset_id') == frame_asset['id']

    # 按需求、图号、关键帧筛选：只命中第二张这条，不误挂第一张。
    by_second = list_ok(client, episode_id=episode['id'], request_id=second)
    assert by_second['total'] == 1 and by_second['items'][0]['opinion_id'] == rejected['opinion_id']
    assert list_ok(client, episode_id=episode['id'], request_id=first)['total'] == 0
    assert list_ok(client, episode_id=episode['id'], image_no='B')['total'] == 1
    assert list_ok(client, episode_id=episode['id'], image_no='A')['total'] == 0
    by_frame = list_ok(client, episode_id=episode['id'], keyframe_id=frame['id'])
    assert by_frame['total'] == 1
    assert by_frame['items'][0]['strict_request'] is True
    assert by_frame['items'][0]['opinion_id'] == rejected['opinion_id']

    # 修正确实指向第二张的生效记录后，不指定需求也能按图片精确保匹配到第二张。
    with client.service.db.transaction() as db:
        row = db.get(Entity, first)
        data = {**row.data, 'effective': None, 'candidate_asset_id': '',
                'candidate_media_key': ''}
        client.service.db.change(row, data)
    exact = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'keyframe', 'target': {'keyframe_id': frame['id']},
        'text': '精确匹配到第二张图', 'client_request_id': 'cid-exact-image',
    })
    assert exact['target']['request_id'] == second
    assert exact['target']['image_no'] == 'B'
    assert exact['target']['request_link'] == 'exact_image'
    assert exact['state'] == 'open'
    by_second = list_ok(client, episode_id=episode['id'], request_id=second)
    assert by_second['total'] == 2
    assert list_ok(client, episode_id=episode['id'], request_id=first)['total'] == 0
    assert job_snapshot(client) == jobs_before


# --------------------------------------------------------------------------- 4 共享参考图
def test_shared_reference_source_locations_reject_and_version_change(client):
    """共享参考图展示来源与全部引用位置；同一条不重复计数；打回与换版保留提交时版本。"""
    project, episode, segment = seed_episode(client, '共享参考剧')
    second_segment = add_segment(client, episode, 2, 'S02')
    shared = png_asset(client, project['id'], '共享参考图')
    scene_asset = png_asset(client, project['id'], '场景图甲')
    second_asset = png_asset(client, project['id'], '场景图乙')
    frame_one = publish_keyframe(client, segment, 'S01', 1, scene_asset['id'],
                                 [{'asset_id': shared['id'], 'purpose': '人物参考'}])
    frame_two = publish_keyframe(client, second_segment, 'S02', 1, second_asset['id'],
                                 [{'asset_id': shared['id'], 'purpose': '人物参考'}])
    shared_version, shared_data = entity_state(client, shared['id'])
    shared_key = shared_data['media_key']
    assert shared_key
    jobs_before = job_snapshot(client)

    shared_opinion = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'reference',
        'target': {'reference_asset_id': shared['id'], 'reference_scope': 'shared'},
        'text': '这张共享参考图的人物朝向反了', 'client_request_id': 'cid-shared-ref',
        'reject': True,
    })
    assert shared_opinion['created'] is True
    assert shared_opinion['target']['reference_asset_id'] == shared['id']
    assert shared_opinion['target']['reference_scope'] == 'shared'
    assert shared_opinion['target']['reference_version'] == shared_version
    assert shared_opinion['target']['reference_media_key'] == shared_key
    assert shared_opinion['state'] == 'rework' and shared_opinion['status'] == '待返修'
    assert shared_opinion['linked_review']['type'] == 'reference'
    assert shared_opinion['linked_review']['direct_feedback'] is True
    assert shared_opinion['linked_review']['opinion_id'] == shared_opinion['opinion_id']

    # 共享参考反馈写回素材；位置同时出现在两张关键帧，但意见只计一条。
    _, asset_data = entity_state(client, shared['id'])
    feedback = asset_data['image_feedback'][shared_key]
    assert feedback['rework_status'] == '待返修'
    assert len(feedback['rejections']) == 1
    assert feedback['rejections'][0]['opinion_id'] == shared_opinion['opinion_id']
    assert len(feedback['notes']) == 1
    assert feedback['opinion_id'] == shared_opinion['opinion_id']

    listed = list_ok(client, episode_id=episode['id'])
    assert listed['total'] == 1 and listed['count'] == 1
    item = listed['items'][0]
    assert item['opinion_id'] == shared_opinion['opinion_id']
    assert item['target_type'] == 'reference'
    assert item['reference_asset_id'] == shared['id']
    locations = item['reference_locations']
    assert len(locations) == 2
    assert {loc['segment_id'] for loc in locations} == {segment['id'], second_segment['id']}
    assert {loc['keyframe_id'] for loc in locations} == {frame_one['id'], frame_two['id']}
    assert all(loc['media_key'] == shared_key for loc in locations)
    source = item['reference_source']
    assert source['asset_id'] == shared['id'] and source['name'] == '共享参考图'
    assert source['location_count'] == 2 and source['keyframe_location_count'] == 2
    assert source['request_location_count'] == 0
    assert source['current_version'] > shared_version  # 打回写回反馈会升高素材版本，文件未变
    assert source['current_media_key'] == shared_key
    assert source['is_current'] is True
    assert item['reference_assets'][0]['reference_locations'] == locations
    assert item['user_seen_version']['kind'] == 'reference'
    assert item['user_seen_version']['version'] == shared_version
    assert item['adopted_version']['version'] > shared_version
    assert item['current']['is_current'] is True
    assert item['current']['version_changed'] is True
    assert item['current']['media_key_changed'] is False
    assert item['target_changed'] is False
    assert item['status'] == '待返修' and item['state'] == 'rework'

    # 按参考素材、任意引用关键帧和段都能查到同一条，不按位置重复。
    for params in ({'reference_asset_id': shared['id']},
                   {'keyframe_id': frame_one['id']},
                   {'keyframe_id': frame_two['id']},
                   {'segment_id': second_segment['id']},
                   {'shot': 'S02'}):
        found = list_ok(client, episode_id=episode['id'], **params)
        assert found['total'] == 1, params
        assert found['items'][0]['opinion_id'] == shared_opinion['opinion_id']

    # 从第一个关键帧的“只改本镜”上下文再提一条参考图意见并打回：走既有参考图打回路径。
    scoped = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'reference',
        'target': {'reference_asset_id': shared['id'], 'keyframe_id': frame_one['id'],
                   'reference_scope': 'shot'},
        'text': '只改本镜这处参考图的用途', 'client_request_id': 'cid-shot-ref',
        'reject': True,
    })
    assert scoped['target']['reference_scope'] == 'shot'
    assert scoped['target']['keyframe_id'] == frame_one['id']
    assert scoped['linked_review']['type'] == 'reference'
    assert scoped['linked_review']['keyframe_id'] == frame_one['id']
    assert scoped['linked_review']['reference_scope'] == 'shot'
    assert 'direct_feedback' not in scoped['linked_review']
    listed = list_ok(client, episode_id=episode['id'])
    assert listed['total'] == 2
    assert {entry['opinion_id'] for entry in listed['items']} == {
        shared_opinion['opinion_id'], scoped['opinion_id']}
    assert all(len(entry['reference_locations']) == 2 for entry in listed['items'])

    # 调整段顺序不改变已提交意见的位置与引用位置，也不产生重复。
    http_ok(client.post('/api/drama/episodes/%s/segments/reorder' % episode['id'],
                        json={'ordered_ids': [second_segment['id'], segment['id']]}))
    reordered = http_ok(client.get(OPINIONS + '/' + scoped['opinion_id']))['item']
    assert reordered['position']['segment_ids'] == [segment['id']]
    assert len(reordered['reference_locations']) == 2
    assert list_ok(client, episode_id=episode['id'])['total'] == 2

    # 共享参考图换版：仍可按编号回读提交时版本，并提示当前已变化。
    with client.service.db.transaction() as db:
        row = db.get(Entity, shared['id'])
        client.service.db.change(row, {**row.data, 'media_key': shared_key + '.v2'})
    new_version, new_data = entity_state(client, shared['id'])
    assert new_version > shared_version
    readback = http_ok(client.get(OPINIONS + '/' + shared_opinion['opinion_id']))['item']
    assert readback['target_changed'] is True
    assert readback['user_seen_version']['version'] == shared_version
    assert readback['user_seen_version']['media_key'] == shared_key
    assert readback['adopted_version']['version'] == new_version
    assert readback['adopted_version']['media_key'] == new_data['media_key']
    assert readback['current']['is_current'] is False
    assert readback['rolled_back'] is True
    assert len(readback['reference_locations']) == 2
    assert list_ok(client, episode_id=episode['id'])['total'] == 2

    stale = submit(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'reference',
        'target': {'reference_asset_id': shared['id'], 'reference_scope': 'shared',
                   'reference_version': shared_version, 'reference_media_key': shared_key},
        'text': '按旧版参考图再提一条',
    })
    error = http_error(stale, 409, 'VERSION_CONFLICT')
    assert error['field'] == 'base_revision' or error['field'] == 'target.reference_version'
    assert error['current']['current_version'] == new_version
    assert error['current']['current_media_key'] == new_data['media_key']
    assert '版本' in error['message']
    assert job_snapshot(client) == jobs_before

# --------------------------------------------------------------------------- 5 幂等与同文独立
def test_idempotency_same_text_conflict_and_readback(client):
    """同一请求重试返回原记录；同编号不同内容 409；同文另一次提交独立保存。"""
    project, episode, segment = seed_episode(client, '幂等意见剧')
    request_id = create_image_requests(client, project, segment, ['I1'])[0]['id']
    body = {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'request',
        'target': {'request_id': request_id, 'image_no': 'I1', 'shot': 'S01', 'frame': 1},
        'base_revision': 1, 'text': '同一段意见文字', 'client_request_id': 'cid-double',
    }
    first = submit_ok(client, body)
    assert first['created'] is True and first['reused'] is False
    assert first['deduplicated'] is False and first['opinion_code'] == 'OP-000001'
    assert first['readback']['verified'] is True

    replay = submit_ok(client, dict(body))
    assert replay['opinion_id'] == first['opinion_id']
    assert replay['opinion_code'] == first['opinion_code']
    assert replay['created'] is False and replay['reused'] is True
    assert replay['deduplicated'] is True
    assert replay['readback']['verified'] is True
    assert replay['readback']['opinion_id'] == first['opinion_id']
    assert replay['text'] == '同一段意见文字'
    assert replay['target']['request_id'] == request_id
    assert replay['base_revision'] == 1
    assert list_ok(client, project_id=project['id'])['total'] == 1

    conflict = submit(client, {**body, 'text': '同一请求编号却换了内容'})
    error = http_error(conflict, 409, 'IDEMPOTENCY_CONFLICT')
    assert error['field'] == 'client_request_id'
    assert error['existing_opinion_id'] == first['opinion_id']
    assert error['existing_opinion_code'] == 'OP-000001'
    assert error['existing_target_type'] == 'request'
    assert '另一条意见' in error['message'] and 'OP-000001' in error['message']
    assert list_ok(client, project_id=project['id'])['total'] == 1

    # 同文另一次主动提交（换请求编号）独立成条，不按文本相似合并。
    second = submit_ok(client, {**body, 'client_request_id': 'cid-second'})
    assert second['created'] is True and second['reused'] is False
    assert second['opinion_id'] != first['opinion_id']
    assert second['opinion_code'] == 'OP-000002'
    assert second['text'] == first['text']
    third = submit_ok(client, {**body, 'client_request_id': 'cid-third'})
    assert third['opinion_code'] == 'OP-000003'
    assert list_ok(client, project_id=project['id'])['total'] == 3

    by_client = list_ok(client, project_id=project['id'], client_request_id='cid-double')
    assert by_client['total'] == 1
    assert by_client['items'][0]['opinion_id'] == first['opinion_id']
    by_client_episode = list_ok(client, episode_id=episode['id'], client_request_id='cid-second')
    assert by_client_episode['total'] == 1
    assert by_client_episode['items'][0]['opinion_code'] == 'OP-000002'


# --------------------------------------------------------------------------- 6 旧版本、跨项目与同名镜头
def test_old_versions_cross_project_and_same_named_shot(client):
    """旧需求/旧关键帧提交 409 并给当前值；跨项目读写均拒绝；同名新镜头不自动承接旧意见。"""
    project, episode, segment = seed_episode(client, '版本与边界剧')
    request_id = create_image_requests(client, project, segment, ['A'])[0]['id']
    first = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'request', 'target': {'request_id': request_id, 'image_no': 'A'},
        'base_revision': 1, 'text': '需求第一版上的意见', 'client_request_id': 'cid-same',
    })
    assert first['opinion_code'] == 'OP-000001'

    frame_asset = png_asset(client, project['id'], '第一版帧图')
    frame = publish_keyframe(client, segment, 'S01', 1, frame_asset['id'])
    revision, _ = request_state(client, request_id)
    assert revision == 2
    old_request = http_ok(client.get(OPINIONS + '/' + first['opinion_id']))['item']
    assert old_request['target_changed'] is True
    assert old_request['current']['revision'] == 2
    assert old_request['adopted_version']['asset_id'] == frame_asset['id']
    assert old_request['user_seen_version']['revision'] == 1

    stale_request = submit(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'request', 'target': {'request_id': request_id, 'image_no': 'A'},
        'base_revision': 1, 'text': '按旧修订再提一条',
    })
    error = http_error(stale_request, 409, 'VERSION_CONFLICT')
    assert error['field'] == 'base_revision'
    assert error['current']['revision'] == 2
    assert error['expected']['base_revision'] == 1
    assert '修订 2' in error['message'] and '修订 1' in error['message']
    refreshed = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'request', 'target': {'request_id': request_id, 'image_no': 'A'},
        'base_revision': 2, 'text': '刷新后按当前修订提交', 'client_request_id': 'cid-new-rev',
    })
    assert refreshed['created'] is True and refreshed['opinion_code'] == 'OP-000002'

    # 关键帧意见：先对第一版提意见，再换版；旧意见可读、旧目标不能写。
    first_frame_opinion = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'keyframe',
        'target': {'keyframe_id': frame['id'], 'request_id': request_id, 'image_no': 'A'},
        'text': '第一版帧图的意见', 'client_request_id': 'cid-frame-old',
    })
    assert first_frame_opinion['state'] == 'open'
    new_asset = png_asset(client, project['id'], '第二版帧图', 'red')
    new_frame = publish_keyframe(client, segment, 'S01', 1, new_asset['id'],
                                 expected_keyframe_id=frame['id'])
    assert new_frame['id'] != frame['id']
    new_revision, _ = request_state(client, request_id)
    assert new_revision == 3

    old_frame = http_ok(client.get(OPINIONS + '/' + first_frame_opinion['opinion_id']))['item']
    assert old_frame['target_changed'] is True
    assert old_frame['current']['current'] is False
    assert old_frame['current']['current_keyframe_id'] == new_frame['id']
    assert old_frame['current']['keyframe_id'] == frame['id']
    assert old_frame['target']['keyframe_id'] == frame['id']
    old_frame_list = list_ok(client, episode_id=episode['id'], keyframe_id=frame['id'])
    assert old_frame_list['total'] == 1
    assert old_frame_list['items'][0]['opinion_id'] == first_frame_opinion['opinion_id']
    # 按当前帧查询会看到该位置的全部意见，但旧意见仍明确指向原帧，不表示已改挂。
    new_frame_list = list_ok(client, episode_id=episode['id'], keyframe_id=new_frame['id'])
    assert new_frame_list['total'] == 3
    old_in_new = next(item for item in new_frame_list['items']
                      if item['opinion_id'] == first_frame_opinion['opinion_id'])
    assert old_in_new['target']['keyframe_id'] == frame['id']
    assert old_in_new['current']['keyframe_id'] == frame['id']
    assert old_in_new['current']['current_keyframe_id'] == new_frame['id']

    stale_frame = submit(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'keyframe', 'target': {'keyframe_id': frame['id']},
        'text': '对已替换的旧关键帧再提意见', 'reject': True,
    })
    error = http_error(stale_frame, 409, 'TARGET_CONFLICT')
    assert error['field'] == 'target.keyframe_id'
    assert error['current']['current'] is False
    assert error['current']['current_keyframe_id'] == new_frame['id']
    assert '已不是当前版本' in error['message']
    refreshed_frame = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'keyframe',
        'target': {'keyframe_id': new_frame['id'], 'request_id': request_id, 'image_no': 'A'},
        'base_revision': new_revision, 'text': '按新版本帧图重新提交',
        'client_request_id': 'cid-frame-new',
    })
    assert refreshed_frame['created'] is True and refreshed_frame['state'] == 'open'

    # 跨项目：同请求编号在另一项目独立保存；按另一项目读不到本项目意见。
    other_project, other_episode, other_segment = seed_episode(client, '另一项目')
    other_request = create_image_requests(client, other_project, other_segment, ['X'])[0]['id']
    other = submit_ok(client, {
        'project_id': other_project['id'], 'episode_id': other_episode['id'],
        'target_type': 'request',
        'target': {'request_id': other_request, 'image_no': 'X'},
        'base_revision': 1, 'text': '另一项目里的同名请求编号',
        'client_request_id': 'cid-same',
    })
    assert other['opinion_id'] != first['opinion_id']
    assert other['opinion_code'] != first['opinion_code']
    assert list_ok(client, project_id=other_project['id'])['total'] == 1
    assert list_ok(client, project_id=other_project['id'], client_request_id='cid-same')['items'][0][
        'opinion_id'] == other['opinion_id']
    assert http_ok(client.get(OPINIONS + '/' + first['opinion_id']))['item'][
        'opinion_id'] == first['opinion_id']

    cross_write = submit(client, {
        'project_id': other_project['id'], 'episode_id': other_episode['id'],
        'target_type': 'request', 'target': {'request_id': request_id, 'image_no': 'A'},
        'base_revision': 2, 'text': '拿本项目意见去写另一个项目的需求',
    })
    error = http_error(cross_write, 404, 'NOT_FOUND')
    assert error['field'] == 'target.request_id'
    assert list_ok(client, project_id=other_project['id'])['total'] == 1

    scope_write = submit(client, {
        'project_id': other_project['id'], 'episode_id': episode['id'],
        'target_type': 'shot', 'target': {'shot': 'S01'}, 'text': '项目与集不匹配',
    })
    error = http_error(scope_write, 409, 'SCOPE_MISMATCH')
    assert error['field'] == 'episode_id'
    assert list_ok(client, project_id=other_project['id'])['total'] == 1

    for response in (
        list_opinions(client, project_id=other_project['id'], opinion_id=first['opinion_id']),
        list_opinions(client, project_id=other_project['id'], opinion_code='OP-000001'),
        client.get(OPINIONS + '/' + first['opinion_id'], params={'project_id': other_project['id']}),
    ):
        error = http_error(response, 404, 'NOT_FOUND')
        assert error['field'] == 'opinion_id'
        assert '不存在或已移除' in error['message']

    mismatch_episode = list_opinions(client, project_id=other_project['id'], episode_id=episode['id'])
    error = http_error(mismatch_episode, 409, 'SCOPE_MISMATCH')
    assert error['field'] == 'episode_id'

    plugin_cross = plugin_query(client, {'project_id': other_project['id'],
                                        'opinion_id': first['opinion_id']})
    assert plugin_cross.get('isError') is True
    assert plugin_cross['error']['code'] == 'NOT_FOUND'
    assert 'data' not in plugin_cross
    mcp_cross = call(client, 'query', {'action': 'repair_opinions',
                                       'project_id': other_project['id'],
                                       'opinion_id': first['opinion_id']})
    assert mcp_cross.get('isError') is True and mcp_cross['error']['code'] == 'NOT_FOUND'

    # 同名新镜头：原段被替换后，旧镜头意见标记目标缺失并列出同名位置，但不自动改挂。
    shot_opinion = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'shot',
        'target': {'shot': 'S01', 'segment_ids': [segment['id']]},
        'text': '原段镜头 S01 的拍法意见', 'client_request_id': 'cid-shot-old',
    })
    with client.service.db.transaction() as db:
        old_segment = db.get(Entity, segment['id'])
        client.service.db.change(old_segment, old_segment.data, status='deleted')
        client.service.db.add(
            db, 'drama_segment',
            {'no': 1, 'order': 1, 'duration': 5, 'intro': '同名镜头新段',
             'shot_coverage': [{'shot': 'S01', 'start': 0, 'end': 5}],
             'scene_id': old_segment.data.get('scene_id') or '', 'keyframes': []},
            parent=episode['id'], id='seg-same-shot-new', status='active')
    moved = http_ok(client.get(OPINIONS + '/' + shot_opinion['opinion_id']))['item']
    assert moved['target_missing'] is True
    assert moved['target_changed'] is True
    assert moved['position']['segment_ids'] == [segment['id']]
    assert moved['current']['segment_ids'] == []
    assert moved['current']['same_name_elsewhere'] == [{'segment_id': 'seg-same-shot-new',
                                                        'segment_no': 1}]
    assert '不自动' in ' '.join(moved['missing_links'])
    in_new_segment = list_ok(client, episode_id=episode['id'], segment_id='seg-same-shot-new')
    assert shot_opinion['opinion_id'] not in opinion_ids(in_new_segment)
    in_old_segment = list_ok(client, episode_id=episode['id'], segment_id=segment['id'])
    assert shot_opinion['opinion_id'] in opinion_ids(in_old_segment)
    rebound = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'shot',
        'target': {'shot': 'S01', 'segment_ids': ['seg-same-shot-new']},
        'text': '在新段里明确选择同名镜头重新提交',
    })
    assert rebound['position']['segment_ids'] == ['seg-same-shot-new']
    assert rebound['opinion_id'] != shot_opinion['opinion_id']
    new_list = list_ok(client, episode_id=episode['id'], segment_id='seg-same-shot-new')
    new_ids = set(opinion_ids(new_list))
    assert rebound['opinion_id'] in new_ids and shot_opinion['opinion_id'] not in new_ids


# --------------------------------------------------------------------------- 7 合并查询、旧记录与同源
def test_merged_query_legacy_records_filters_and_same_source(client):
    """关键帧/参考图存量备注与打回并入合并查询；不重复计数；MCP 与插件同源、可筛选分页。"""
    project, episode, segment = seed_episode(client, '合并查询剧')
    request_id = create_image_requests(client, project, segment, ['A'])[0]['id']
    frame_asset = png_asset(client, project['id'], '帧图')
    ref_asset = png_asset(client, project['id'], '参考图')
    frame = publish_keyframe(client, segment, 'S01', 1, frame_asset['id'],
                             [{'asset_id': ref_asset['id'], 'purpose': '人物参考'}])

    # 旧入口写下的关键帧备注与参考图备注（不带意见编号）。
    http_ok(client.post('/api/drama/segments/%s/keyframes/review' % segment['id'],
                        json={'keyframe_id': frame['id'], 'status': 'changes_requested',
                              'note': '旧关键帧备注：构图太满'}))
    http_ok(client.post('/api/drama/segments/%s/keyframes/review' % segment['id'],
                        json={'keyframe_id': frame['id'], 'reference_id': ref_asset['id'],
                              'status': 'changes_requested',
                              'note': '旧参考图备注：人物服装不对'}))

    legacy_only = list_ok(client, episode_id=episode['id'])
    assert legacy_only['total'] == 1 and legacy_only['count'] == 1
    legacy = legacy_only['items'][0]
    assert legacy['legacy'] is True and legacy['source'] in ('keyframe_note', 'reference_note')
    assert set(legacy['sources']) == {'keyframe_note', 'reference_note'}
    assert legacy['repair_id'] == 'repair:' + frame['id']
    assert legacy['opinion_code'] == ''
    assert legacy['request_id'] == request_id and legacy['image_no'] == 'A'
    assert [note['text'] for note in legacy['notes']] == [
        '旧关键帧备注：构图太满', '旧参考图备注：人物服装不对']
    assert len(legacy['rejections']) == 1
    assert legacy['rejections'][0]['reason'] == '旧关键帧备注：构图太满'
    assert {ref['asset_id'] for ref in legacy['reference_assets']} == {ref_asset['id']}
    assert legacy['state'] == 'rework' and legacy['status'] == '待处理'
    assert legacy['status_raw'] == 'changes_requested'
    assert legacy['rework_status'] == '待返修'
    assert legacy_only['sources'] == {'keyframe_note': 1, 'reference_note': 1}
    legacy_readback = http_ok(client.get(OPINIONS + '/' + legacy['opinion_id']))
    assert legacy_readback['count'] == 1
    assert legacy_readback['item']['repair_id'] == legacy['repair_id']
    assert legacy_readback['scope']['scope'] == 'legacy'
    assert list_ok(client, episode_id=episode['id'], status='待返修')['total'] == 1

    revision, _ = request_state(client, request_id)
    shot_op = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'shot', 'target': {'shot': 'S01'},
        'text': '镜头层面补充意见', 'client_request_id': 'cid-legacy-shot',
    })
    request_op = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'request',
        'target': {'request_id': request_id, 'image_no': 'A', 'shot': 'S01', 'frame': 1},
        'base_revision': revision, 'text': '需求层面补充意见',
        'client_request_id': 'cid-legacy-request',
    })
    keyframe_op = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'keyframe',
        'target': {'keyframe_id': frame['id'], 'request_id': request_id, 'image_no': 'A'},
        'text': '关键帧层面补充意见', 'client_request_id': 'cid-legacy-keyframe',
    })
    assert all(op['created'] for op in (shot_op, request_op, keyframe_op))

    merged = list_ok(client, episode_id=episode['id'])
    assert merged['total'] == 4 and merged['count'] == 4
    assert merged['sources'] == {'opinion': 3, 'keyframe_note': 1, 'reference_note': 1}
    assert merged['scope']['legacy_merged'] is True and merged['scope']['stored_only'] is False
    ids = opinion_ids(merged)
    assert len(set(ids)) == 4
    assert set(ids) == {legacy['opinion_id'], shot_op['opinion_id'],
                        request_op['opinion_id'], keyframe_op['opinion_id']}
    assert all(item['opinion_code'].startswith('OP-') for item in merged['items']
               if item['source'] == 'opinion')
    assert any(entry['legacy'] for entry in merged['items'])

    # 未填状态能找到刚提交的待处理意见；状态别名与组合筛选。
    assert all(entry['state'] != 'resolved' for entry in merged['items'])
    assert list_ok(client, episode_id=episode['id'], status='待处理')['total'] == 4
    assert list_ok(client, episode_id=episode['id'], status='待返修')['total'] == 1
    assert list_ok(client, episode_id=episode['id'], status='已处理')['total'] == 0
    assert list_ok(client, episode_id=episode['id'], status='open')['total'] == 4
    assert list_ok(client, episode_id=episode['id'], status='all')['total'] == 4
    combo = list_ok(client, episode_id=episode['id'], status=['待返修', '已处理'])
    assert combo['total'] == 1 and combo['items'][0]['legacy'] is True
    comma = list_ok(client, episode_id=episode['id'], status='待返修,已处理')
    assert comma['total'] == 1

    by_type = list_ok(client, episode_id=episode['id'], target_type='request')
    assert by_type['total'] == 1 and by_type['items'][0]['opinion_id'] == request_op['opinion_id']
    by_kf_type = list_ok(client, episode_id=episode['id'], target_type='keyframe')
    assert by_kf_type['total'] == 2
    assert {entry['opinion_id'] for entry in by_kf_type['items']} == {
        keyframe_op['opinion_id'], legacy['opinion_id']}
    assert list_ok(client, episode_id=episode['id'], target_type='plan')['total'] == 0
    assert list_ok(client, episode_id=episode['id'], target_type='shot')['items'][0][
        'opinion_id'] == shot_op['opinion_id']

    by_request = list_ok(client, episode_id=episode['id'], target_type='keyframe',
                         request_id=request_id)
    assert by_request['total'] == 2
    assert {entry['opinion_id'] for entry in by_request['items']} == {
        keyframe_op['opinion_id'], legacy['opinion_id']}
    assert list_ok(client, episode_id=episode['id'], target_type='keyframe',
                   request_id='missing-request')['total'] == 0
    by_code = list_ok(client, episode_id=episode['id'], opinion_code=shot_op['opinion_code'])
    assert by_code['total'] == 1 and by_code['items'][0]['opinion_id'] == shot_op['opinion_id']
    by_client = list_ok(client, project_id=project['id'], client_request_id='cid-legacy-request')
    assert by_client['total'] == 1
    assert by_client['items'][0]['opinion_id'] == request_op['opinion_id']
    by_image = list_ok(client, episode_id=episode['id'], image_no='A')
    assert by_image['total'] == 4

    # 分页：total 表示筛后总数，页内不重复。
    page_one = list_ok(client, episode_id=episode['id'], limit=2, offset=0)
    page_two = list_ok(client, episode_id=episode['id'], limit=2, offset=2)
    assert page_one['total'] == page_two['total'] == 4
    assert page_one['count'] == 2 and page_two['count'] == 2
    assert page_one['has_more'] is True and page_two['has_more'] is False
    assert page_one['offset'] == 0 and page_two['offset'] == 2
    assert len(set(opinion_ids(page_one)) | set(opinion_ids(page_two))) == 4
    assert not (set(opinion_ids(page_one)) & set(opinion_ids(page_two)))
    assert list_ok(client, episode_id=episode['id'], limit=2, offset=99)['count'] == 0

    # 插件、MCP 同一份结果；六位短编号解析后结果一致。
    plugin_all = plugin_ok(client, {'project_id': project['id'], 'episode_id': episode['id']})
    mcp_all = ok(client, 'query', {'action': 'repair_opinions', 'project_id': project['id'],
                                   'episode_id': episode['id']})
    for field in ('count', 'total', 'limit', 'offset', 'has_more', 'sources'):
        assert plugin_all[field] == mcp_all[field] == merged[field], field
    assert opinion_ids(plugin_all) == opinion_ids(mcp_all) == opinion_ids(merged)
    assert plugin_all['scope'] == mcp_all['scope']
    plugin_page = plugin_ok(client, {'episode_id': episode['id'], 'status': '待返修',
                                     'limit': 1, 'offset': 0})
    mcp_page = ok(client, 'query', {'action': 'repair_opinions',
                                    'episode_id': episode['id'], 'status': '待返修',
                                    'limit': 1, 'offset': 0})
    assert opinion_ids(plugin_page) == opinion_ids(mcp_page) == [legacy['opinion_id']]
    assert plugin_page['total'] == mcp_page['total'] == 1

    short = ShortIds(client.service.db)
    with client.service.db.transaction() as db:
        project_code = short.code_for(db, 'project', project['id'])
        episode_code = short.code_for(db, 'episode', episode['id'], scope=project['id'])
        request_code = short.code_for(db, 'asset_request', request_id, scope=project['id'])
        legacy_code = short.code_for(db, 'opinion', legacy['repair_id'], scope=project['id'])
    assert all(code and len(code) == 6 for code in
               (project_code, episode_code, request_code, legacy_code))
    by_short_plugin = plugin_ok(client, {'project_id': project_code, 'episode_id': episode_code})
    by_short_mcp = ok(client, 'query', {'action': 'repair_opinions', 'project_id': project_code,
                                        'episode_id': episode_code})
    assert by_short_plugin['total'] == by_short_mcp['total'] == 4
    assert opinion_ids(by_short_plugin) == opinion_ids(mcp_all)
    by_short_request = plugin_ok(client, {'project_id': project_code, 'episode_id': episode_code,
                                          'target_type': 'keyframe', 'request_id': request_code})
    by_short_request_mcp = ok(client, 'query', {
        'action': 'repair_opinions', 'project_id': project_code,
        'episode_id': episode_code, 'target_type': 'keyframe', 'request_id': request_code})
    assert by_short_request['total'] == by_short_request_mcp['total'] == 2
    by_legacy_code = list_ok(client, opinion_id=legacy_code)
    assert by_legacy_code['total'] == 1 and by_legacy_code['items'][0]['repair_id'] == legacy['repair_id']

    # 改成只看意见（按请求编号回读）时不混入存量；旧记录仍可用 repair_id 回读。
    stored_only = list_ok(client, project_id=project['id'], client_request_id='cid-legacy-shot')
    assert stored_only['total'] == 1 and stored_only['scope']['stored_only'] is True
    legacy_again = list_ok(client, opinion_id=legacy['repair_id'])
    assert legacy_again['total'] == 1 and legacy_again['items'][0]['legacy'] is True


# --------------------------------------------------------------------------- 8 打回关联与去重
def test_review_with_opinion_id_links_once_and_keeps_legacy_separate(client):
    """review 接收 opinion_id 只关联同一条，重复确认不重复写；同文旧备注独立保留，不按文本合并。"""
    project, episode, segment = seed_episode(client, '打回关联剧')
    request_id = create_image_requests(client, project, segment, ['A'])[0]['id']
    frame_asset = png_asset(client, project['id'], '帧图')
    frame = publish_keyframe(client, segment, 'S01', 1, frame_asset['id'])
    revision, _ = request_state(client, request_id)
    assert revision == 2

    keyframe_op = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'keyframe',
        'target': {'keyframe_id': frame['id'], 'request_id': request_id, 'image_no': 'A'},
        'text': '人物表情需要更自然', 'client_request_id': 'cid-review-keyframe',
    })
    request_op = submit_ok(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'request',
        'target': {'request_id': request_id, 'image_no': 'A'},
        'base_revision': revision, 'text': '需求层面的意见，不能合并进关键帧打回',
        'client_request_id': 'cid-review-request',
    })
    review_url = '/api/drama/segments/%s/keyframes/review' % segment['id']
    jobs_before = job_snapshot(client)

    wrong = client.post(review_url, json={
        'keyframe_id': frame['id'], 'status': 'changes_requested',
        'note': '拿需求意见来关联关键帧打回', 'opinion_id': request_op['opinion_id']})
    error = http_error(wrong, 409, 'OPINION_CONFLICT')
    assert error['field'] == 'opinion_id'
    assert error['opinion_target_type'] == 'request'
    assert error['expected']['opinion_target_type'] == 'keyframe'
    assert error['opinion_id'] == request_op['opinion_id']
    _, segment_data = entity_state(client, segment['id'])
    assert segment_data['keyframes'][0]['notes'] == []
    assert not segment_data['keyframes'][0].get('rejections')

    reviewed = http_ok(client.post(review_url, json={
        'keyframe_id': frame['id'], 'status': 'changes_requested',
        'note': '人物表情需要更自然', 'opinion_id': keyframe_op['opinion_id'],
        'request_id': request_id, 'image_no': 'A'}))
    assert reviewed['status'] == 'changes_requested'
    linked = reviewed['linked_review']
    assert linked['opinion_id'] == keyframe_op['opinion_id']
    assert linked['opinion_code'] == keyframe_op['opinion_code']
    assert linked['type'] == 'keyframe' and linked['keyframe_id'] == frame['id']
    assert linked['request_id'] == request_id and linked['image_no'] == 'A'
    assert linked['note']['opinion_id'] == keyframe_op['opinion_id']
    assert linked['rejection']['opinion_id'] == keyframe_op['opinion_id']

    _, segment_data = entity_state(client, segment['id'])
    assert len(segment_data['keyframes'][0]['notes']) == 1
    assert len(segment_data['keyframes'][0]['rejections']) == 1
    _, request_data = request_state(client, request_id)
    assert len(request_data['rejection']) == 1
    assert request_data['rejection'][0]['opinion_id'] == keyframe_op['opinion_id']
    assert request_data['rework_status'] == '待返修'

    readback = http_ok(client.get(OPINIONS + '/' + keyframe_op['opinion_id']))['item']
    assert readback['state'] == 'rework' and readback['status'] == '待返修'
    assert readback['linked_review']['note']['text'] == '人物表情需要更自然'
    assert readback['linked_review']['opinion_id'] == keyframe_op['opinion_id']
    assert readback['rework_status'] == '待返修'
    assert readback['rejection']['opinion_id'] == keyframe_op['opinion_id']
    counted = list_ok(client, episode_id=episode['id'])
    assert counted['total'] == 2
    assert counted['sources'] == {'opinion': 2}
    assert {item['opinion_id'] for item in counted['items']} == {
        keyframe_op['opinion_id'], request_op['opinion_id']}

    repeated = http_ok(client.post(review_url, json={
        'keyframe_id': frame['id'], 'status': 'changes_requested',
        'note': '重复提交同一打回', 'opinion_id': keyframe_op['opinion_id'],
        'request_id': request_id, 'image_no': 'A'}))
    assert repeated.get('reused') is True
    assert repeated['opinion_id'] == keyframe_op['opinion_id']
    _, segment_data = entity_state(client, segment['id'])
    assert len(segment_data['keyframes'][0]['notes']) == 1
    _, request_data = request_state(client, request_id)
    assert len(request_data['rejection']) == 1
    assert list_ok(client, episode_id=episode['id'])['total'] == 2

    # 同文旧备注不带 opinion_id：作为独立存量记录保留，不按文本相似合并进意见。
    http_ok(client.post(review_url, json={
        'keyframe_id': frame['id'], 'status': 'changes_requested',
        'note': '人物表情需要更自然'}))
    after_legacy = list_ok(client, episode_id=episode['id'])
    assert after_legacy['total'] == 3
    assert after_legacy['sources'] == {'opinion': 2, 'keyframe_note': 1}
    legacy = next(item for item in after_legacy['items'] if item.get('legacy'))
    assert legacy['opinion_id'] == 'repair:' + frame['id']
    assert [note['text'] for note in legacy['notes']] == ['人物表情需要更自然']
    assert legacy['state'] == 'rework'
    stored = next(item for item in after_legacy['items']
                  if item['opinion_id'] == keyframe_op['opinion_id'])
    assert stored['state'] == 'rework'
    assert stored['linked_review']['review_count'] == 1
    _, request_data = request_state(client, request_id)
    assert len(request_data['rejection']) == 2
    assert request_data['rejection'][0]['opinion_id'] == keyframe_op['opinion_id']
    assert not request_data['rejection'][1].get('opinion_id')

    confirmed = http_ok(client.post(review_url, json={
        'keyframe_id': frame['id'], 'status': 'confirmed',
        'opinion_id': keyframe_op['opinion_id']}))
    assert confirmed['status'] == 'confirmed'
    assert confirmed['linked_review']['status'] == 'confirmed'
    done = http_ok(client.get(OPINIONS + '/' + keyframe_op['opinion_id']))['item']
    assert done['state'] == 'resolved' and done['status'] == '已处理'
    assert done['linked_review']['status'] == 'confirmed'
    assert done['linked_review']['review_count'] == 2
    assert done['rolled_back'] is False
    after_confirm = list_ok(client, episode_id=episode['id'])
    assert after_confirm['total'] == 3
    assert list_ok(client, episode_id=episode['id'], status='已处理')['total'] == 1
    legacy_after = next(item for item in after_confirm['items'] if item.get('legacy'))
    assert legacy_after['repair_id'] == 'repair:' + frame['id']
    assert legacy_after['state'] == 'rework'
    assert legacy_after['rejection']

    repeated_confirm = http_ok(client.post(review_url, json={
        'keyframe_id': frame['id'], 'status': 'confirmed',
        'opinion_id': keyframe_op['opinion_id']}))
    assert repeated_confirm.get('reused') is True
    assert repeated_confirm['opinion_id'] == keyframe_op['opinion_id']
    still = http_ok(client.get(OPINIONS + '/' + keyframe_op['opinion_id']))['item']
    assert still['linked_review']['review_count'] == 2
    assert list_ok(client, episode_id=episode['id'])['total'] == 3
    assert job_snapshot(client) == jobs_before


# --------------------------------------------------------------------------- 9 校验、失败与错误不透传为空
def test_validation_save_failure_unverified_and_query_errors(client, monkeypatch):
    """参数错误可定位；保存失败与结果未确认分开；查询失败不当空列表返回。"""
    project, episode, segment = seed_episode(client, '失败与校验剧')
    request_id = create_image_requests(client, project, segment, ['A'])[0]['id']
    base = {'project_id': project['id'], 'episode_id': episode['id'],
            'target_type': 'request',
            'target': {'request_id': request_id, 'image_no': 'A'},
            'base_revision': 1, 'text': '正常意见'}

    missing_text = submit(client, {key: value for key, value in base.items() if key != 'text'})
    error = http_error(missing_text, 400, 'INVALID_ARGUMENT')
    assert error['field'] == 'text'
    assert list_ok(client, project_id=project['id'])['total'] == 0

    too_long = submit(client, {**base, 'text': '字' * 4001})
    error = http_error(too_long, 400, 'INVALID_ARGUMENT')
    assert error['field'] == 'text' and '4000' in error['message']
    long_client = submit(client, {**base, 'client_request_id': 'c' * 129})
    error = http_error(long_client, 400, 'INVALID_ARGUMENT')
    assert error['field'] == 'client_request_id'

    bad_type = submit(client, {**base, 'target_type': 'storyboard'})
    error = http_error(bad_type, 400, 'INVALID_ARGUMENT')
    assert error['field'] == 'target_type'
    assert error['allowed_values'] == ['shot', 'request', 'plan', 'keyframe', 'reference']

    reject_request = submit(client, {**base, 'reject': True})
    error = http_error(reject_request, 400, 'INVALID_ARGUMENT')
    assert error['field'] == 'reject'
    assert error['allowed_values'] == ['keyframe', 'reference']

    no_base = submit(client, {key: value for key, value in base.items() if key != 'base_revision'})
    error = http_error(no_base, 400, 'INVALID_ARGUMENT')
    assert error['field'] == 'base_revision'
    bad_base = submit(client, {**base, 'base_revision': 0})
    error = http_error(bad_base, 400, 'INVALID_ARGUMENT')
    assert error['field'] == 'base_revision'

    missing_shot = submit(client, {
        'project_id': project['id'], 'episode_id': episode['id'],
        'target_type': 'shot', 'target': {'shot': 'S99'}, 'text': '不存在的镜头'})
    error = http_error(missing_shot, 409, 'TARGET_CONFLICT')
    assert error['field'] == 'target.shot'
    assert error['current']['available_shots'] == ['S01']

    error = http_error(list_opinions(client, project_id='missing-project'), 404, 'NOT_FOUND')
    assert error['field'] == 'project_id'
    error = http_error(list_opinions(client, episode_id='missing-episode'), 404, 'NOT_FOUND')
    assert error['field'] == 'episode_id'
    error = http_error(list_opinions(client, opinion_id='OP-999999'), 404, 'NOT_FOUND')
    assert error['field'] == 'opinion_id'
    no_scope = list_opinions(client)
    error = http_error(no_scope, 400, 'INVALID_ARGUMENT')
    assert error['field'] == 'project_id'

    # 保存失败：明确未写入、可重试，不返回伪成功。
    def fail_create(*args, **kwargs):
        raise SQLAlchemyError('模拟数据库写入失败')

    with monkeypatch.context() as patch:
        patch.setattr(repair_opinions, 'create_opinion', fail_create)
        failed = submit(client, {**base, 'client_request_id': 'cid-save-failed'})
    error = http_error(failed, 503, 'OPINION_SAVE_FAILED')
    assert error['committed'] is False and error['retryable'] is True
    assert '没有写入' in error['message'] and '重试' in error['message']
    assert list_ok(client, project_id=project['id'])['total'] == 0
    assert list_ok(client, project_id=project['id'],
                   client_request_id='cid-save-failed')['total'] == 0

    # 结果未确认：已保存但回读核对失败，返回 503 + 意见编号；按编号/请求编号能回读，重试不重复写。
    with monkeypatch.context() as patch:
        patch.setattr(repair_opinions, 'verify_opinion',
                      lambda *args, **kwargs: {'verified': False, 'opinion_id': '',
                                               'opinion_code': '', 'mismatches': ['target']})
        unverified = submit(client, {**base, 'client_request_id': 'cid-unverified'})
    error = http_error(unverified, 503, 'OPINION_UNVERIFIED')
    assert error['committed'] == 'unknown'
    assert error['opinion_code'].startswith('OP-')
    assert error['opinion_id']
    assert '回读' in error['message']
    found = list_ok(client, project_id=project['id'], client_request_id='cid-unverified')
    assert found['total'] == 1
    saved = found['items'][0]
    assert saved['opinion_id'] == error['opinion_id']
    assert saved['opinion_code'] == error['opinion_code']
    assert saved['text'] == '正常意见'
    replay = submit_ok(client, {**base, 'client_request_id': 'cid-unverified'})
    assert replay['created'] is False and replay['reused'] is True
    assert replay['opinion_id'] == saved['opinion_id']
    assert list_ok(client, project_id=project['id'])['total'] == 1

    # 插件错误：不存在/参数/内部错误都是 isError，不是空列表；REST 同样不伪装为空。
    unknown_project = plugin_query(client, {'project_id': 'missing-project'})
    assert unknown_project.get('isError') is True
    assert unknown_project['error']['code'] == 'NOT_FOUND'
    assert 'data' not in unknown_project
    bad_filter = plugin_query(client, {'project_id': project['id'], 'target_type': 'storyboard'})
    assert bad_filter.get('isError') is True
    assert bad_filter['error']['code'] == 'INVALID_ARGUMENT'
    with monkeypatch.context() as patch:
        def broken_query(*args, **kwargs):
            raise RuntimeError('模拟查询服务故障')

        patch.setattr(repair_opinions, 'query_opinions', broken_query)
        broken = plugin_query(client, {'project_id': project['id']})
        mcp_broken = call(client, 'query', {'action': 'repair_opinions',
                                            'project_id': project['id']})
    assert broken.get('isError') is True
    assert broken['error']['code'] == 'INTERNAL_ERROR'
    assert 'data' not in broken and 'items' not in broken.get('error', {})
    assert 'Traceback' not in json.dumps(broken, ensure_ascii=False)
    assert mcp_broken.get('isError') is True
    assert mcp_broken['error']['code'] == 'INTERNAL_ERROR'

    # 服务错误在 REST 也走错误状态，不返回 200 空列表。
    with monkeypatch.context() as patch:
        def broken_list(*args, **kwargs):
            raise RuntimeError('模拟查询服务故障')

        patch.setattr(repair_opinions, 'query_opinions', broken_list)
        response = list_opinions(client, project_id=project['id'])
    assert response.status_code == 500, response.text
    payload = response.json()
    assert payload.get('ok') is False
    assert payload['error']['code'] == 'INTERNAL_ERROR'


# --------------------------------------------------------------------------- 10 无关键帧的需求存量打回
def test_legacy_request_rejection_without_keyframe_and_plan_mapping(client):
    """没有关键帧也合并需求上的存量打回，并能按规划条目定位该需求。"""
    project, episode, segment = seed_episode(client, '无关键帧存量剧')
    request_id = create_image_requests(client, project, segment, ['A'])[0]['id']
    seed_plan(client, episode, revision=3,
              rows=[{'镜头': 'S01', '用途': '场景', '图片记录': {'A': {}}}])
    rejection = {
        'reason': '旧需求打回：人物服装不对', 'operator': '旧操作人',
        'at': '2026-12-15T10:00:00+08:00', 'asset_id': '', 'media_key': '',
        'version': None, 'scope': 'request', 'keyframe_id': '',
    }
    with client.service.db.transaction() as db:
        row = db.get(Entity, request_id)
        client.service.db.change(row, {**row.data, 'rejection': [rejection],
                                       'rework_status': '待返修'})

    listed = list_ok(client, episode_id=episode['id'])
    assert listed['total'] == 1 and listed['count'] == 1
    item = listed['items'][0]
    assert item['legacy'] is True and item['target_type'] == 'request'
    assert item['source'] == 'request_rejection'
    assert item['repair_id'] == 'repair:request:' + request_id
    assert item['request_id'] == request_id and item['image_no'] == 'A'
    assert item['position']['shot'] == 'S01' and item['position']['frame'] == 1
    assert item['state'] == 'rework' and item['status'] == '待处理'
    assert item['rejection']['reason'] == '旧需求打回：人物服装不对'
    assert list_ok(client, episode_id=episode['id'], request_id=request_id)['total'] == 1

    readback = http_ok(client.get(OPINIONS + '/' + item['repair_id']))
    assert readback['item']['target_type'] == 'request'
    assert readback['item']['repair_id'] == item['repair_id']

    by_plan = list_ok(client, episode_id=episode['id'], plan_key='S01:A')
    assert by_plan['total'] == 1
    assert by_plan['items'][0]['repair_id'] == item['repair_id']
    assert by_plan['items'][0]['plan_keys'] == ['S01:A']
