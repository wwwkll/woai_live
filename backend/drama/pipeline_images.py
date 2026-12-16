"""Record adopted images, affected routes and material-plan rows."""

import base64
import hashlib
import json
import re

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from ..database import Entity, dump, uid
from . import adoption
from .pipeline_camera import attach_camera_image, camera_history, invalidate_camera_image
from .image_workflow import ImageWorkflowError, image_repaint_base_slot, standard_image_workflow
from .service import DramaError, now_iso, segment_order_key

CAMERA_FIELDS = ('profile_id', 'state_id', 'camera_id')
PLAN_KIND = 'image_plan'
# 图片需求视图建立任务索引的查询上限；超时转成可读错误，避免客户端无限等待。
JOB_INDEX_TIMEOUT_MS = 5000
GENERATION_MODES = {'text_to_image': '文生图', 'image_to_image': '重绘', 'reference_to_image': '参考生图'}


def image_batch_delivery(run, data, image_requests, waiting):
    name = f'生图批次-{run.id}'
    manifest = {'project_id': run.parent, 'episode_id': data['request']['episode_id'],
                'conversation': data['conversation'], 'image_preparation_run_id': run.id,
                'expected_request_ids': image_requests}
    frozen = base64.b64encode(json.dumps(manifest, ensure_ascii=False).encode()).decode('ascii')
    script = f"""param([ValidateRange(1,65535)][int]$Port = 8765, [switch]$Submit)
$ErrorActionPreference = 'Stop'
$batch = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{frozen}'))
if (-not $Submit) {{
    $batch
    return
}}
$base = "http://127.0.0.1:$Port"
$bootstrap = Invoke-RestMethod -Uri "$base/api/bootstrap" -MaximumRedirection 0
if (-not $bootstrap.token) {{ throw 'The local platform did not return a control token.' }}
$receipt = Invoke-RestMethod -Method Post -Uri "$base/api/drama-mcp/director-image-jobs" `
    -Headers @{{ 'x-control-token' = $bootstrap.token }} -ContentType 'application/json; charset=utf-8' `
    -Body ([Text.Encoding]::UTF8.GetBytes($batch)) -MaximumRedirection 0
if (-not $receipt.ok) {{ throw $receipt.error.message }}
$receipt.data | ConvertTo-Json -Depth 16
"""
    items = '\n'.join(f'- `{key}`' for key in image_requests) or '本批没有新生成需求。'
    instructions = f"""# 生图批次运行说明

批次 `{run.id}`，项目 `{run.parent}`，所属集 `{data['request']['episode_id']}`。

## 生图需求清单

{items}

备图提交时有 {len(waiting)} 项等待补料。补齐后在原 Harness 对话继续，取得更新后的批次。

## 运行

在 PowerShell 执行 `& '.\\{name}.ps1'` 可离线查看批次和需求编号。

允许生图后，启动本机短剧平台，再执行 `& '.\\{name}.ps1' -Submit`。平台端口变更时传 `-Port`。

平台按采用版本核对生图条件，返回本次提交、等待和已可审核的结果。生成完成的任务保留原记录。成品审核、原作者自检和用户确认沿用原工作流。
"""
    return {'name': name, 'script': script, 'instructions': instructions}


def camera_key(camera):
    return tuple(camera.get(key) for key in CAMERA_FIELDS) if isinstance(camera, dict) else None


def camera_view(db, reference):
    key = camera_key(reference)
    if not key or not all(isinstance(value, str) and value for value in key):
        return None
    profile = db.get(Entity, reference.get('profile_id'))
    camera = (profile.data.get('cameras') or {}).get(reference.get('camera_id')) if profile else None
    if not camera or camera.get('status') == '已失效' or camera['state_id'] != reference.get('state_id'):
        return None
    return (profile.id, camera['state_id'], camera['angle_group'], camera['direction'])


def update_image_plan(drama, db, plan_id, request, status, *, image=None, reused=False):
    if not plan_id:
        return
    from .pipeline_production import document_body, structured

    plan = db.scalar(select(Entity).where(Entity.id == plan_id).with_for_update())
    if (not plan or plan.kind != 'drama_document' or plan.status == 'deleted'
            or plan.data.get('pipeline_stage') != PLAN_KIND):
        return
    body = structured(plan.data['draft'])
    if not isinstance(body, dict):
        return
    camera = request.get('camera')
    camera_match = camera_key(camera)
    shot = request.get('shot')
    image_no = request.get('image_no') or request.get('request_id')
    kind = request.get('purpose') or ('关键帧' if shot else '')
    if not image_no:
        return
    material = {'状态': status, '用途': kind, '镜号': shot or '', '帧序': request.get('frame')}
    if camera_match:
        material['机位'] = camera
    if image:
        material.update({'素材编号': image['asset_id'], '采用版本': image['version']})
    if reused:
        material['方式'] = '复用'
    if request.get('reason'):
        material['依据'] = request['reason']
    if request.get('checked_at'):
        material['最近回判时间'] = request['checked_at']
    refs = request.get('bindings')
    if refs is not None:
        material['所需参考图'] = [{key: binding[key] for key in ('asset_id', 'purpose', 'version')} for binding in refs]

    shots = {shot} if shot else set()
    view = camera_view(db, camera)
    if view and kind == '空景底图':
        alternatives = {camera_view(db, reference) for reference in plan.data.get('cameras', [])}
        unique_group = all(other is None or other[2] != view[2] or other == view for other in alternatives)
        for record in body.get('复用关系', []):
            if (isinstance(record, dict) and record.get('角度组') == view[2] and record.get('类型') == '空景底图复用'
                    and (camera_view(db, record['camera']) == view if 'camera' in record else unique_group)):
                shots.update(record.get('共用镜头') or [])
                if image:
                    record.update({'素材编号': image['asset_id'], '采用版本': image['version'], '状态': status})

    for row in body.get('本集素材规划表', []):
        match = re.match(r'\s*(S\d+)(?!\d)', str(row.get('镜头', row.get('镜号', ''))))
        if not match or (match[1] not in shots and not (kind == '空景底图' and view
                                                        and camera_view(db, row.get('camera')) == view)):
            continue
        images = row.setdefault('图片记录', {})
        images[image_no] = {**images.get(image_no, {}), **material}
        if kind == '空景底图':
            row['空机位'] = '已有可复用' if reused and image else status
        if image and reused:
            row['历史可复用图'] = image['asset_id']
            if kind == '关键帧':
                row['是否生成'] = '复用'
        if image:
            existing = row.get('已有实图')
            adopted = existing if isinstance(existing, list) else [existing] if existing and existing != '无' else []
            row['已有实图'] = adopted if image['asset_id'] in adopted else [*adopted, image['asset_id']]
        if status == '待回判':
            row['路线状态'] = '待回判'
        elif request.get('route') or reused:
            if request.get('route'):
                previous_route = row.get('路线')
                route = request['route']
                row['路线'] = {**(previous_route if isinstance(previous_route, dict) else {}), **route}
                if kind == '关键帧':
                    row.update({'档位': route['world_tier'], '是否生成': GENERATION_MODES.get(request.get('gen_mode'), route['skill'])})
            if not any(record.get('状态') == '待回判' for record in row['图片记录'].values()):
                row.pop('路线状态', None)
    records = body.setdefault('待生成素材', [])
    entry = next((item for item in records if isinstance(item, dict) and item.get('id') == image_no), None)
    if entry is None and not reused:
        entry = {'id': image_no}
        records.append(entry)
    if entry is not None:
        entry.update(material)
    if reused and image:
        relations = body.setdefault('复用关系', [])
        relation = {'类型': f'{kind}复用', '素材编号': image['asset_id'], '采用版本': image['version'],
                    '共用镜头': sorted(shots), '依据': request['reason'], '生成段': request['segment_id'], '帧序': request['frame']}
        if relation not in relations:
            relations.append(relation)
    draft = document_body(plan.data.get('title') or '本集素材规划表', body)
    if draft != plan.data['draft']:
        # Production status is an update to the adopted plan, not an author revision.
        drama.db.change(plan, {**plan.data, 'draft': draft})


def request_plan_fields(row):
    data = row.data
    return {'request_id': row.id, 'image_no': data.get('image_no'), 'camera': data.get('pipeline_camera'),
            'shot': data.get('shot'), 'frame': data.get('frame'), 'purpose': data.get('asset_purpose'),
            'gen_mode': data.get('gen_mode')}


def flag_image_routes(drama, db, project_id, asset, previous_key='', *, camera=None, destination=None, exclude=None):
    if previous_key and previous_key != asset.data.get('media_key'):
        invalidate_camera_image(drama, db, project_id, asset.id, previous_key)
    scope = camera_view(db, camera)
    requests = select(Entity).where(Entity.kind == 'drama_asset_request', Entity.status != 'deleted',
                                    Entity.data['project_id'].as_string() == project_id)
    for row in db.scalars(requests):
        data = row.data
        approved = data.get('pipeline_preflight')
        if row.id == exclude or not approved or data.get('pipeline_reused'):
            continue
        bindings = approved['图号绑定表']
        replaced = previous_key and any(ref['asset_id'] == asset.id and ref['version'] != asset.version for ref in bindings)
        same_camera = scope and camera_view(db, data.get('pipeline_camera')) == scope
        in_scope = same_camera or (destination and uses_asset_scope(drama, db, data, asset, destination, bindings))
        newly_available = (row.status == 'pending' and in_scope
                           and not any(ref['asset_id'] == asset.id for ref in bindings))
        if not replaced and not newly_available:
            continue
        mark_route_pending(drama, db, row, {'素材编号': asset.id, '采用版本': asset.version})


def uses_asset_scope(drama, db, data, asset, destination, bindings):
    def same_state(record):
        return all(record.get(key) == destination[key] for key in ('profile_id', 'state_id'))

    if same_state(data.get('pipeline_camera') or {}):
        return True
    profile = db.get(Entity, destination['profile_id'])
    state = next((state for state in profile.data.get('states', {}).values()
                  if state['id'] == destination['state_id']), {}) if profile else {}
    state_images = {ref['asset_id'] for ref in state.get('images', [])}
    for binding in bindings:
        reference = db.get(Entity, binding['asset_id'])
        if binding['asset_id'] in state_images or (reference and same_state(reference.data)):
            return True
    segment_id = next(iter(data.get('segment_ids') or []), None)
    if segment_id and (segment := db.get(Entity, segment_id)) and segment.status != 'deleted':
        try:
            _, required = drama.image_handoff_requirements(db, data, segment, data.get('document_id'))
        except DramaError as exc:
            if exc.code not in ('NOT_FOUND', 'INVALID_ARGUMENT', 'PRODUCTION_HANDOFF_MISSING'):
                raise
            return False
        return any(item['asset_id'] == asset.id for item in required.values())
    return False


def flag_capture_routes(drama, db, project_id, capture):
    requests = select(Entity).where(Entity.kind == 'drama_asset_request', Entity.status == 'pending',
                                    Entity.data['project_id'].as_string() == project_id)
    for row in db.scalars(requests):
        data = row.data
        if (data.get('pipeline_preflight') and capture['segment_id'] in (data.get('segment_ids') or [])
                and (not data.get('shot') or (data['shot'], data.get('frame') or 1) == (capture['shot'], capture['frame']))
                and data.get('document_id') == capture['storyboard_id']):
            mark_route_pending(drama, db, row, {'白模截图': capture['id']})


def flag_camera_routes(drama, db, project_id, scope, reason):
    requests = select(Entity).where(Entity.kind == 'drama_asset_request', Entity.status == 'pending',
                                    Entity.data['project_id'].as_string() == project_id)
    for row in db.scalars(requests):
        camera = row.data.get('pipeline_camera') or {}
        if row.data.get('pipeline_preflight') and all(camera.get(key) == value for key, value in scope.items()):
            mark_route_pending(drama, db, row, {'机位': camera.get('camera_id'), '原因': reason})


def mark_route_pending(drama, db, row, change):
    if row.status == 'pending':
        drama.db.change(row, {**row.data, 'pipeline_route_recheck': {**change, '变更时间': now_iso()}})
    update_image_plan(drama, db, row.data.get('pipeline_image_plan_id'), request_plan_fields(row), '待回判')


def publish_reused_images(mcp, db, project_id, inputs, candidate):
    drama = mcp.drama
    entries = candidate.get('reused', [])
    if not entries:
        return []
    from .pipeline_production import waiting_scope_matches

    # Camera registrations and material versions can change while the author is working.
    profiles = []
    for item in inputs.get('scene_profiles', []):
        if item.get('cameras'):
            profile = db.get(Entity, item['profile_id'])
            if profile and profile.parent == project_id and profile.status == 'active':
                profiles.append({'profile_id': profile.id, 'cameras': profile.data.get('cameras', {})})
    history = camera_history(db, profiles)
    frames, seen = [], set()
    registered = {(item['segment_id'], item['shot'], item['frame']) for item in
                  [*inputs.get('registered_images', []), *inputs.get('prior_reused_keyframes', [])]}
    pending = inputs.get('pending_preparation', [])
    scoped = pending and all(isinstance(item, dict) and item.get('segment_id') for item in pending)
    for item in entries:
        camera_ref = item.get('camera')
        scope = (item.get('segment_id'), item.get('shot'), item.get('frame', 1))
        segment_id, shot, frame_number = scope
        if (camera_ref not in inputs['cameras'] or not isinstance(segment_id, str) or not isinstance(shot, str)
                or not shot or type(frame_number) is not int or frame_number < 1):
            raise DramaError('INVALID_ARGUMENT', '复用须关联采用机位、生成段、镜号和帧序')
        planned = next((segment for segment in inputs['segments'] if segment['id'] == segment_id), None)
        if not planned or shot not in {cell['shot'] for cell in planned.get('shot_coverage', [])}:
            raise DramaError('INVALID_ARGUMENT', '复用范围须属于本次采用生成段')
        used = {'segment_id': segment_id, 'shot': shot, 'frame': frame_number}
        if scoped and not any(waiting_scope_matches(wait, {**item, **used}) for wait in pending):
            raise DramaError('INVALID_ARGUMENT', '补料续作只能复用到原等待镜帧')
        if item.get('image_no'):
            recheck = inputs.get('recheck_requests', {}).get(item['image_no'])
            request = db.get(Entity, recheck['id']) if recheck else None
            if (not request or request_plan_fields(request)['purpose'] not in (None, '', item['kind'])
                    or (not request.data.get('asset_purpose') and item['kind'] != '关键帧')):
                raise DramaError('INVALID_ARGUMENT', '复用须使用对应用途的待回判编号')
        profile = db.get(Entity, camera_ref['profile_id'])
        camera = (profile.data.get('cameras') or {}).get(camera_ref['camera_id']) if profile and profile.status == 'active' else None
        if not camera or camera['state_id'] != camera_ref['state_id'] or camera.get('status') == '已失效':
            raise DramaError('CONFLICT', '复用机位已变化，请按当前场地状态重新判定', 409)
        source = next((entry for entry in history if entry['asset_id'] == item['asset_id']
                       and entry['version'] == item['version'] and entry['kind'] == item['kind']
                       and entry['profile_id'] == camera_ref['profile_id'] and entry['state_id'] == camera_ref['state_id']
                       and (entry['camera_id'] == camera_ref['camera_id'] if item['kind'] == '关键帧'
                            else entry['angle_group'] == camera['angle_group'] and entry['direction'] == camera['direction'])), None)
        if source is None or db.get(Entity, source['asset_id']).parent != project_id:
            raise DramaError('CONFLICT', '历史图片的采用版本、机位或场地状态与本镜不符', 409)
        try:
            with mcp.service.store.get(source['media_key']) as stream:
                if not stream.read(1):
                    raise OSError('empty file')
        except OSError as exc:
            raise DramaError('NOT_FOUND', '历史图片文件缺失或为空', 404) from exc
        reuse_key = (item['kind'], *scope)
        if reuse_key in seen or (item['kind'] == '关键帧' and scope in registered):
            raise DramaError('INVALID_ARGUMENT', '该镜帧已登记，请沿用已有交付')
        seen.add(reuse_key)
        record = {**used, 'purpose': item['kind'], 'camera': camera_ref, 'reason': item['reason'],
                  'image_no': item.get('image_no') or f"{item['kind']}:{segment_id}:{shot}:{frame_number}"}
        if item.get('image_no'):
            record['checked_at'] = now_iso()
        new_frame = None
        if item['kind'] == '关键帧':
            new_frame = drama.publish_keyframe(db, segment_id, {**used, 'asset_id': item['asset_id'],
                'document_id': inputs['adopted']['document_id']}, reuse_source=source['source_frame'])
            frames.append(new_frame)
        actual = {key: source[key] for key in ('asset_id', 'media_key', 'mime', 'version')}
        origin = source.get('source') or {}
        attach_camera_image(drama, db, project_id, camera_ref, {'image': actual, 'purpose': item['kind'],
                            'job_id': origin.get('job_id'), 'prompt': origin.get('prompt')}, new_frame, uses=[used])
        update_image_plan(drama, db, inputs['image_plan_adopted']['document_id'], record, '已完成', image=source, reused=True)
    return frames


# ---------------------------------------------------------------- 图片需求查询、分层与返修
IMAGE_ACTIVE_JOB_STATES = ('queued', 'preparing', 'submitting', 'running', 'unknown', 'collecting')
IMAGE_STATUS_LABELS = {
    'draft': '提示词未提交',
    'blocked': '参考未就绪',
    'ready': '待生成',
    'generating': '生成中',
    'review': '待确认',
    'adopted': '已生效',
    'reused': '同图复用',
    'failed': '生成失败',
    'stale': '结果待重做',
    'rework': '待返修',
    'removed': '已撤出时间轴',
}
IMAGE_POSITION_OPS = ('insert', 'reorder', 'split', 'merge', 'delete')
# 生成记录里保存的输入快照：提示词、生成参数和按顺序排列的实际参考图。
GENERATION_SNAPSHOT_FIELDS = ('gen_prompt', 'negative_prompt', 'gen_mode', 'source_prompt',
                              'image_workflow_id', 'image_width', 'image_height', 'asset_purpose')
REQUEST_DONE_STATES = ('applied', 'resolved')
HIDDEN_REQUEST_STATES = ('deleted', 'ignored')


def _iso(epoch):
    """把任务记录里的时间戳转成可读时间；缺失时返回空串。"""
    if not epoch:
        return ''
    from datetime import datetime, timedelta, timezone
    return datetime.fromtimestamp(epoch, timezone(timedelta(hours=8))).isoformat()


def _episode_scope(db, episode_id):
    """返回集、段和本集图片需求；已删除或已取消的需求不出现在时间轴。"""
    episode = db.get(Entity, episode_id)
    if episode is None or episode.kind != 'drama_episode' or episode.status == 'deleted':
        raise DramaError('NOT_FOUND', '集不存在或已移除', 404)
    segments = [row for row in db.scalars(select(Entity).where(
        Entity.kind == 'drama_segment', Entity.parent == episode_id)) if row.status != 'deleted']
    segment_ids = {row.id for row in segments}
    rows = []
    for row in db.scalars(select(Entity).where(Entity.kind == 'drama_asset_request')):
        if row.status in HIDDEN_REQUEST_STATES:
            continue
        data = row.data
        if data.get('timeline_removed'):
            continue
        if data.get('episode_id') != episode_id and not (set(data.get('segment_ids') or []) & segment_ids):
            continue
        rows.append(row)
    return episode, segments, rows


def _request_position(request):
    data = request.data
    segment_ids = data.get('segment_ids') or []
    shot = data.get('shot')
    frame = data.get('frame')
    if frame is None and shot:
        frame = 1
    return (segment_ids[0] if segment_ids else None, shot or '', frame or 1)


def _adopted_frames(segments):
    """当前采用的关键帧：按生成段+镜号+帧序索引。"""
    result = {}
    for segment in segments:
        for frame in segment.data.get('keyframes') or []:
            if frame.get('current'):
                result[(segment.id, frame.get('shot') or '', frame.get('frame') or 1)] = frame
    return result


def _segment_order(segments):
    return {row.id: index for index, row in enumerate(segments)}


def _shot_key(shot):
    match = re.fullmatch(r'S(\d+)', shot or '')
    return (0, int(match[1])) if match else (1, shot or '')


def _request_sort_key(request, order):
    segment_id, shot, frame = _request_position(request)
    data = request.data
    return (order.get(segment_id, len(order)), _shot_key(shot), frame, data.get('image_no') or '', request.id)


def _job_index_rows(db, request_ids):
    """一次查出这些需求关联的任务编号与时间，不读取生成记录正文。"""
    key = Entity.data['request_id'].as_string()
    statement = (select(Entity.id, key, Entity.created, Entity.status)
                 .where(Entity.kind == 'drama_job', key.in_(request_ids)))
    if db.get_bind().dialect.name == 'mysql':
        statement = statement.prefix_with(
            '/*+ MAX_EXECUTION_TIME(%d) */' % JOB_INDEX_TIMEOUT_MS, dialect='mysql')
    return db.execute(statement).all()


class _JobIndex:
    """按集一次轻量查询本集需求关联的生成任务，供状态、成品和历史判断复用。

    任务表里保存着成段的生成记录，同一条需求在视图里会被反复判断最新任务和活跃任务；
    逐条需求扫描整类任务会把查询放大到分钟级。这里只取任务编号、所属需求、状态和
    创建时间，不读生成记录正文；命中本集需求的任务再按编号读取整行。查询失败或
    MySQL 执行时间上限触发时转成可读错误，不让请求一直挂着。
    """

    def __init__(self, db, request_ids):
        self.db = db
        self._rows = {}
        self._full = {}
        ids = [request_id for request_id in request_ids if request_id]
        for request_id in ids:
            self._rows[request_id] = []
        if not ids:
            return
        try:
            rows = _job_index_rows(db, ids)
        except SQLAlchemyError as error:
            raise DramaError(
                'IMAGE_VIEW_FAILED', '读取图片需求的生成任务失败或超时，请稍后重试；'
                '持续出现时请联系维护人员', 503) from error
        for job_id, request_id, created, status in rows:
            if request_id in self._rows:
                self._rows[request_id].append({'id': job_id, 'created': created or 0,
                                               'status': status})

    def get(self, job_id):
        if job_id not in self._full:
            self._full[job_id] = self.db.get(Entity, job_id) if job_id else None
        return self._full[job_id]

    def _summaries(self, request, statuses=None):
        # 同一需求的多次生成按创建时间倒序；时间相同时用编号保证结果稳定。
        rows = [row for row in self._rows.get(request.id, [])
                if row['status'] != 'deleted'
                and (statuses is None or row['status'] in statuses)]
        rows.sort(key=lambda row: (row['created'], row['id']), reverse=True)
        return rows

    def latest(self, request):
        job_id = request.data.get('generation_job_id')
        job = self.get(job_id)
        if job is not None and job.kind == 'drama_job' \
                and job.data.get('request_id') == request.id:
            return job
        rows = self._summaries(request)
        return self.get(rows[0]['id']) if rows else None

    def active(self, request):
        job_id = request.data.get('generation_job_id')
        job = self.get(job_id)
        if job is not None and job.kind == 'drama_job' \
                and job.status in IMAGE_ACTIVE_JOB_STATES:
            return job
        rows = self._summaries(request, IMAGE_ACTIVE_JOB_STATES)
        return self.get(rows[0]['id']) if rows else None

    def history(self, request, latest):
        latest_id = latest.id if latest is not None else None
        return [self.get(row['id']) for row in self._summaries(request)
                if row['id'] != latest_id]


class _ImageViewCache:
    """同一份图片需求视图内复用引用解析、素材文件可读性与生成任务查询结果。

    按集回读时同一条需求会被引用、缺项、可选状态和历史入口多次读取；缓存只在本次
    只读视图内生效，不跨请求、不写库，也不改变返回字段。
    """

    def __init__(self, drama, db, request_ids):
        self.drama = drama
        self.db = db
        self._references = {}
        self._readable = {}
        self.jobs = _JobIndex(db, request_ids)

    def references(self, request):
        rows = self._references.get(request.id)
        if rows is None:
            rows = _resolve_reference_rows(self.db, request)
            self._references[request.id] = rows
        return rows

    def readable(self, media_key):
        if media_key not in self._readable:
            self._readable[media_key] = _readable(self.drama, media_key)
        return self._readable[media_key]


def _reference_asset(db, ref):
    asset = db.get(Entity, ref.get('asset_id')) if ref.get('asset_id') else None
    if asset is None and ref.get('request_id'):
        dependency = db.get(Entity, ref['request_id'])
        if dependency is not None:
            asset_id = dependency.data.get('resolved_asset_id') or dependency.data.get('candidate_asset_id')
            asset = db.get(Entity, asset_id) if asset_id else None
    return asset


def _reference_rows(db, request, cache=None):
    """按顺序列出需求实际传入的参考图；优先读取审核放行的图号绑定表。"""
    if cache is not None:
        return cache.references(request)
    return _resolve_reference_rows(db, request)


def _resolve_reference_rows(db, request):
    data = request.data
    preflight = data.get('pipeline_preflight') or {}
    bindings = preflight.get('图号绑定表') or []
    rows = []
    if bindings:
        declarations = data.get('references') or []
        for index, binding in enumerate(bindings, 1):
            declared = declarations[index - 1] if index <= len(declarations) else {}
            rows.append({'order': index, 'asset_id': binding.get('asset_id') or '',
                         'version': binding.get('version'),
                         'purpose': binding.get('purpose') or '',
                         'media_key': binding.get('media_key') or '',
                         'request_id': binding.get('request_id') or '',
                         **({'repaint_base': declared['repaint_base']} if 'repaint_base' in declared else {})})
        return rows
    for index, ref in enumerate(data.get('references') or [], 1):
        if not isinstance(ref, dict):
            continue
        asset = _reference_asset(db, ref)
        rows.append({'order': index,
                     'asset_id': asset.id if asset is not None else (ref.get('asset_id') or ''),
                     'version': asset.version if asset is not None else None,
                     'purpose': ref.get('purpose') or '',
                     'media_key': (asset.data.get('media_key') if asset is not None else '') or '',
                     'request_id': ref.get('request_id') or '',
                     **({'repaint_base': ref['repaint_base']} if 'repaint_base' in ref else {})})
    return rows


def _producer_map(requests):
    """成品图片或占位素材反查所属生图需求，用于按引用建边。"""
    mapping = {}
    for request in requests:
        for key in ('candidate_asset_id', 'resolved_asset_id', 'asset_id'):
            asset_id = request.data.get(key)
            if asset_id:
                mapping.setdefault(asset_id, request.id)
    return mapping


# 参考项对来源需求的核对结果：已解析可用，或分别说明卡在哪一步。
REFERENCE_RESOLVED = 'resolved'
REFERENCE_PENDING = 'pending'
REFERENCE_MISSING = 'missing'
REFERENCE_INVALID = 'invalid'
REFERENCE_CYCLE = 'cycle'


def _reference_source_index(db, project_id, requests, cache):
    """一次批量取出被引用、但不属于本集的图片需求，用于补来源图号与当前状态。

    本集需求已按集加载成索引；跨集引用只做一次按编号查询，并按项目过滤，
    不逐条读库、不建立定时查询，也不把其他项目的图号带进本集视图。
    """
    by_id = {row.id: row for row in requests}
    extra_ids = set()
    for row in requests:
        for ref in _reference_rows(db, row, cache):
            request_id = ref.get('request_id') or ''
            if request_id and request_id not in by_id:
                extra_ids.add(request_id)
    if not extra_ids:
        return {}
    rows = db.scalars(select(Entity).where(
        Entity.kind == 'drama_asset_request', Entity.id.in_(sorted(extra_ids))))
    return {row.id: row for row in rows
            if row.data.get('project_id') == project_id}


def _reference_source_code(source):
    """跨集来源需求只按自身记录判断是否已生效，不额外查任务表。"""
    data = source.data
    if data.get('timeline_removed'):
        return 'removed'
    if adoption.request_effective(data, source.status):
        return 'reused' if data.get('pipeline_reused') else 'adopted'
    return 'ready'


def _reference_replaced(row, source):
    """来源需求已换成新版本时，旧参考按失效处理，避免页面继续当作可用输入。"""
    current = adoption.request_image(source.data) or {}
    version = current.get('version')
    if version is None or row.get('version') is None:
        return False
    return str(version) != str(row['version'])


def _reference_detail(ref, source, source_status, cycle_nodes, cache):
    """把一条参考补上来源图号、当前状态和可读原因。

    未出图时素材、版本和文件键允许为空；是否可用按来源需求当前状态判断，
    缺失、失效、循环依赖和未就绪分别给出说明，不再统一成“参考图没有可用文件”。
    """
    row = {key: ref.get(key) for key in
           ('order', 'request_id', 'asset_id', 'version', 'purpose', 'media_key')}
    request_id = str(row.get('request_id') or '')
    media_key = str(row.get('media_key') or '')
    state, reason, code, label = REFERENCE_MISSING, '', '', '来源未记录'
    source_image_no = ''
    if source is not None:
        data = source.data
        source_image_no = str(data.get('image_no') or '')
        if source.status in HIDDEN_REQUEST_STATES or data.get('timeline_removed'):
            state, reason, label = REFERENCE_INVALID, '来源需求已失效（已删除或撤出时间轴）', '已失效'
            code = 'removed'
        elif request_id in cycle_nodes:
            state, reason = REFERENCE_CYCLE, '来源需求在循环引用中，涉及的图片不能开工'
            code = source_status or 'blocked'
            label = IMAGE_STATUS_LABELS.get(code, code)
        else:
            code = source_status or _reference_source_code(source)
            label = IMAGE_STATUS_LABELS.get(code, code)
            if code in ('adopted', 'reused'):
                if not media_key:
                    state, reason = REFERENCE_MISSING, '来源需求已生效但没有可用素材文件'
                elif not cache.readable(media_key):
                    state, reason = REFERENCE_INVALID, '参考图文件缺失或为空'
                elif _reference_replaced(row, source):
                    state = REFERENCE_INVALID
                    reason = '来源需求已换成新版本，原参考已失效，需要按新版本重做'
                    code, label = 'stale', IMAGE_STATUS_LABELS['stale']
                else:
                    state = REFERENCE_RESOLVED
                    label = '已生效'
            else:
                state = REFERENCE_PENDING
                reason = '等待来源需求' + ((' ' + source_image_no) if source_image_no else '') + \
                    ' 生成生效（当前：' + label + '）'
    elif request_id:
        state = REFERENCE_MISSING
        reason = '来源需求不在本集且无法核对（可能属于其他项目、已删除或编号无效）'
    elif not media_key:
        state = REFERENCE_MISSING
        reason = '参考项没有可用素材或来源需求编号'
    elif row.get('version') is None:
        state, reason = REFERENCE_MISSING, '参考图缺少采用版本记录'
    elif not cache.readable(media_key):
        state, reason = REFERENCE_INVALID, '参考图文件缺失或为空'
    else:
        state, label, code = REFERENCE_RESOLVED, '已生效', 'adopted'
    row.update({'source_image_no': source_image_no, 'state': state,
                'status': code, 'status_label': label, 'reason': reason})
    return row


def _reference_details(db, request, references, by_id, statuses, source_extra, graph, cache):
    """按引用顺序逐条补来源信息；同一来源需求的状态取自同一份视图结果。"""
    details = []
    for ref in references:
        request_id = str(ref.get('request_id') or '')
        source = by_id.get(request_id) or source_extra.get(request_id)
        details.append(_reference_detail(ref, source, statuses.get(request_id),
                                        graph['blocked'], cache))
    return details


def _build_graph(db, requests, cache=None):
    by_id = {row.id: row for row in requests}
    producer = _producer_map(requests)
    upstream, edges = {}, []
    for row in requests:
        links = []
        for ref in _reference_rows(db, row, cache):
            source, kind = None, ''
            if ref.get('request_id') and ref['request_id'] in by_id:
                source, kind = ref['request_id'], 'request'
            elif ref.get('asset_id') and producer.get(ref['asset_id']) in by_id:
                source, kind = producer[ref['asset_id']], 'image'
            if source is None or source == row.id:
                continue
            links.append((source, ref))
            edges.append({'from': source, 'to': row.id, 'order': ref['order'],
                          'purpose': ref['purpose'], 'kind': kind})
        upstream[row.id] = links

    colors, stack, cycles, cyclic = {}, [], [], set()
    for start in sorted(by_id):
        if colors.get(start):
            continue
        colors[start] = 1
        stack.append(start)
        while stack:
            node = stack[-1]
            pending = next((src for src, _ in upstream.get(node, [])
                            if colors.get(src) == 1 or not colors.get(src)), None)
            if pending is None:
                colors[node] = 2
                stack.pop()
                continue
            if colors.get(pending) == 1:
                path = [*stack[stack.index(pending):], pending]
                key = tuple(sorted(set(path)))
                if key not in cyclic:
                    cyclic.add(key)
                    cycles.append({'path': path,
                                   'message': '循环引用：' + ' → '.join(path) + '，涉及的图片不能开工'})
                upstream[node] = [(src, ref) for src, ref in upstream.get(node, []) if src != pending]
            else:
                colors[pending] = 1
                stack.append(pending)

    blocked = {node for cycle in cycles for node in cycle['path']}
    levels, remaining = {}, set(by_id) - blocked
    while remaining:
        progressed = False
        for node in sorted(remaining):
            dependencies = [src for src, _ in upstream.get(node, []) if src in by_id]
            if any(src in blocked for src in dependencies):
                blocked.add(node)
                remaining.discard(node)
                progressed = True
                continue
            pending = [src for src in dependencies if src not in levels]
            if pending:
                continue
            levels[node] = max([levels[src] for src in dependencies] or [0]) + 1
            remaining.discard(node)
            progressed = True
        if not progressed:
            break
    for node in remaining:
        blocked.add(node)
        levels.pop(node, None)
    children = {node: [] for node in by_id}
    for node in by_id:
        for src, _ in upstream.get(node, []):
            if src in children:
                children[src].append(node)
    return {'upstream': upstream, 'children': children, 'edges': edges,
            'levels': levels, 'cycles': cycles, 'blocked': blocked}


def _level_groups(nodes, levels):
    groups = []
    for node in sorted(levels, key=lambda item: levels[item]):
        index = levels[node] - 1
        while len(groups) <= index:
            groups.append([])
        groups[index].append(node)
    return groups


def _active_job(db, request, jobs=None):
    if jobs is not None:
        return jobs.active(request)
    job_id = request.data.get('generation_job_id')
    job = db.get(Entity, job_id) if job_id else None
    if job is not None and job.kind == 'drama_job' and job.status in IMAGE_ACTIVE_JOB_STATES:
        return job
    for row in db.scalars(select(Entity).where(Entity.kind == 'drama_job')):
        data = row.data
        if data.get('request_id') == request.id and row.status in IMAGE_ACTIVE_JOB_STATES:
            return row
    return None


def _latest_job(db, request, jobs=None):
    if jobs is not None:
        return jobs.latest(request)
    job_id = request.data.get('generation_job_id')
    job = db.get(Entity, job_id) if job_id else None
    if job is not None and job.kind == 'drama_job' and job.data.get('request_id') == request.id:
        return job
    candidates = [row for row in db.scalars(select(Entity).where(Entity.kind == 'drama_job'))
                  if row.data.get('request_id') == request.id and row.status != 'deleted']
    return max(candidates, key=lambda row: row.created) if candidates else None


def _job_image(job):
    if job is None:
        return None
    for result in job.data.get('results') or []:
        if result.get('asset_id') and result.get('media_key'):
            return result
    return None


def _candidate_image(db, request, jobs=None):
    """需求当前可展示的成品：生成结果、复用来源或历史采用记录。"""
    data = request.data
    for key in ('resolved_asset_id', 'candidate_asset_id'):
        asset = db.get(Entity, data.get(key)) if data.get(key) else None
        if asset is not None:
            media_key = data.get('candidate_media_key') or asset.data.get('media_key')
            if media_key:
                return {'asset_id': asset.id, 'version': asset.version, 'media_key': media_key,
                        'mime': data.get('candidate_mime') or asset.data.get('mime') or ''}
    job = _latest_job(db, request, jobs)
    result = _job_image(job)
    if result:
        asset = db.get(Entity, result['asset_id'])
        return {'asset_id': result['asset_id'], 'version': asset.version if asset else None,
                'media_key': result['media_key'],
                'mime': (asset.data.get('mime') if asset else None) or ''}
    return None


def _is_adopted(request, adopted_frame):
    """需求是否已生效：上传、生成、复用成功即默认生效，不需要人工确认或 apply。"""
    data = request.data
    if adoption.request_rejection(data) is not None:
        return False
    if adoption.request_effective(data, request.status):
        return True
    if adopted_frame is None:
        return False
    media_key = ((_candidate_image_safe(data)) or {}).get('media_key')
    return bool(media_key) and media_key == adopted_frame['image'].get('media_key')


def _candidate_image_safe(data):
    asset_id = data.get('resolved_asset_id') or data.get('candidate_asset_id')
    media_key = data.get('candidate_media_key')
    if not (asset_id and media_key):
        return None
    return {'asset_id': asset_id, 'media_key': media_key}


def _generation_late(db, request, job):
    """完成后核对当前修订：结果来自旧修订时归入历史，不覆盖当前图位。"""
    revision = request.data.get('generation_request_version')
    return (job is not None and job.status == 'completed'
            and revision is not None and revision != request.version)


def _request_missing(drama, db, request, reference_rows, cache=None):
    missing = []
    for ref in reference_rows:
        # 参考项已在视图里核对过来源需求：缺失、失效、循环依赖和未就绪按各自原因输出。
        reason = str(ref.get('reason') or '')
        if not reason:
            if not ref.get('asset_id') or not ref.get('media_key'):
                reason = '参考图没有可用文件'
            elif ref.get('version') is None:
                reason = '参考图缺少采用版本记录'
            elif not _readable(drama, ref['media_key'], cache):
                reason = '参考图文件缺失或为空'
        if reason:
            missing.append({'order': ref['order'], 'asset_id': ref.get('asset_id') or '',
                            'request_id': ref.get('request_id') or '',
                            'purpose': ref.get('purpose') or '', 'reason': reason,
                            'source_image_no': ref.get('source_image_no') or '',
                            'state': ref.get('state') or ''})
    if not str(request.data.get('gen_prompt') or '').strip() and request.data.get('type') != '声音':
        missing.append({'order': 0, 'asset_id': '', 'request_id': '',
                        'purpose': '提示词', 'reason': '生图提示词尚未提交'})
    return missing


def _readable(drama, media_key, cache=None):
    if cache is not None:
        return cache.readable(media_key)
    try:
        with drama.service.store.get(media_key) as stream:
            return bool(stream.read(1))
    except (OSError, ValueError):
        return False


def _request_status(drama, db, request, adopted_frame, job, missing, blocked, jobs=None):
    data = request.data
    if data.get('timeline_removed'):
        return 'removed'
    if adoption.request_rejection(data) is not None:
        return 'rework'
    if data.get('pipeline_reused'):
        return 'reused'
    if _is_adopted(request, adopted_frame):
        return 'adopted'
    if _generation_late(db, request, job):
        return 'stale'
    if blocked:
        return 'blocked'
    if data.get('generation_status') == 'failed':
        return 'failed'
    if job is not None and job.status in IMAGE_ACTIVE_JOB_STATES:
        return 'generating'
    if _candidate_image(db, request, jobs) is not None:
        # 生成/上传成功的成品即默认生效，不再停在“待确认”等人工点头。
        return 'adopted'
    if not str(data.get('gen_prompt') or '').strip() and data.get('type') != '声音':
        return 'draft'
    if missing:
        return 'blocked'
    return 'ready'


def _image_actual(drama, db, request, adopted_frame, job, cache=None):
    jobs = cache.jobs if cache is not None else None
    image = _candidate_image(db, request, jobs)
    if image is None:
        return None
    data = request.data
    rows = _reference_rows(db, request, cache)
    actual_references = []
    job_refs = (job.data.get('references') if job is not None else None) or []
    for index, ref in enumerate(job_refs or rows, 1):
        asset = db.get(Entity, ref.get('asset_id')) if ref.get('asset_id') else None
        actual_references.append({'order': index, 'asset_id': ref.get('asset_id') or '',
                                  'version': (asset.version if asset is not None else None),
                                  'purpose': ref.get('purpose') or '',
                                  'media_key': ref.get('media_key') or ''})
    return {
        'task_id': job.id if job is not None else (data.get('generation_job_id') or ''),
        'job_id': job.id if job is not None else (data.get('generation_job_id') or ''),
        'asset_id': image['asset_id'], 'version': image['version'],
        'media_key': image['media_key'], 'mime': image.get('mime') or '',
        'adopted': _is_adopted(request, adopted_frame),
        'status': job.status if job is not None else data.get('generation_status') or '',
        'generated_at': data.get('generated_at') or _iso(job.created if job is not None else None),
        'prompt': (job.data.get('prompt_text') if job is not None else None) or data.get('gen_prompt') or '',
        'negative_prompt': data.get('negative_prompt') or '',
        'gen_mode': data.get('gen_mode') or '',
        'width': (job.data.get('params') or {}).get('width') if job is not None else data.get('image_width'),
        'workflow_version': job.data.get('image_workflow_version') if job is not None else None,
        'height': (job.data.get('params') or {}).get('height') if job is not None else data.get('image_height'),
        'image_workflow_id': data.get('image_workflow_id') or (job.data.get('image_workflow_id') if job else ''),
        'references': actual_references,
    }


def _image_history(db, request, segment, jobs=None):
    data = request.data
    entries = []
    for item in data.get('image_history') or []:
        if not isinstance(item, dict):
            continue
        if item.get('media_key') or item.get('kind') in ('removed', 'merged'):
            entries.append({**item, 'kind': item.get('kind') or 'replaced',
                            'created': item.get('created') or '',
                            'created_at': item.get('created_at') or 0})
    latest = _latest_job(db, request, jobs)
    if jobs is not None:
        candidates = jobs.history(request, latest)
    else:
        candidates = sorted([row for row in db.scalars(select(Entity).where(Entity.kind == 'drama_job'))
                             if row.data.get('request_id') == request.id and row.status != 'deleted'],
                            key=lambda row: row.created, reverse=True)
        candidates = [job for job in candidates
                      if job.id != (latest.id if latest is not None else None)]
    for job in candidates:
        if job is None:
            continue
        result = _job_image(job)
        if result is None:
            continue
        asset = db.get(Entity, result['asset_id'])
        entries.append({'kind': 'generated', 'job_id': job.id, 'asset_id': result['asset_id'],
                        'version': asset.version if asset is not None else None,
                        'media_key': result['media_key'], 'mime': (asset.data.get('mime') if asset else '') or '',
                        'status': job.status, 'adopted': False,
                        'created': _iso(job.created), 'created_at': job.created})
    if segment is not None:
        shot, frame = request.data.get('shot') or '', request.data.get('frame') or 1
        for entry in segment.data.get('keyframes') or []:
            if entry.get('current') or (entry.get('shot') or '', entry.get('frame') or 1) != (shot, frame):
                continue
            image = entry.get('image') or {}
            if image.get('media_key'):
                entries.append({'kind': 'revised', 'keyframe_id': entry.get('id'),
                                'asset_id': image.get('asset_id'), 'version': None,
                                'media_key': image.get('media_key'), 'mime': image.get('mime') or '',
                                'status': entry.get('status') or '', 'adopted': False,
                                'created': entry.get('created') or '', 'created_at': 0})
    seen, unique = set(), []
    for entry in entries:
        key = entry.get('media_key') or (str(entry.get('kind')) + '@' + str(entry.get('created')))
        if key in seen:
            continue
        seen.add(key)
        unique.append(entry)
    return unique


def _selectable(drama, db, request, status, blocked, upstream, by_id, adopted_map, cache=None,
                missing=None):
    if blocked:
        return False, '存在循环引用，涉及的图片不能开工'
    if status == 'rework':
        return False, '用户已明确打回，待返修后再处理'
    if status in ('adopted', 'reused', 'generating', 'review', 'stale'):
        return False, IMAGE_STATUS_LABELS[status] + '，无需重复提交'
    if status == 'draft':
        return False, '生图提示词尚未提交'
    waiting = [source for source, _ in upstream.get(request.id, [])
               if source in by_id
               and not _is_adopted(by_id[source], adopted_map.get(_request_position(by_id[source])))
               and not by_id[source].data.get('pipeline_reused')]
    if waiting:
        names = '、'.join(by_id[source].data.get('image_no') or source for source in waiting)
        return False, '等待上游图片生成并生效：' + names
    if missing is None:
        missing = _request_missing(drama, db, request, _reference_rows(db, request, cache), cache)
    if missing:
        return False, missing[0]['reason']
    if not (request.data.get('pipeline_preflight') or request.data.get('image_delivery')):
        try:
            drama.check_unreviewed_image_references(request.data)
        except DramaError as exc:
            return False, exc.message
    template = standard_image_workflow(request.data.get('image_workflow_id'))
    if template:
        try:
            image_repaint_base_slot(template.data['workflow'], request.data.get('references') or [])
        except ImageWorkflowError as exc:
            return False, str(exc)
    return True, ''


def _image_request_item(drama, db, request, adopted_frame, level, blocked, upstream, by_id,
                        adopted_map, cache=None, prepared=None, statuses=None, source_extra=None,
                        graph=None):
    data = request.data
    jobs = cache.jobs if cache is not None else None
    state = prepared or {}
    references = state.get('references')
    if references is None:
        references = _reference_rows(db, request, cache)
    job = state.get('job')
    if job is None and 'job' not in state:
        job = _latest_job(db, request, jobs)
    status = state.get('status')
    if status is None:
        raw_missing = _request_missing(drama, db, request, references, cache)
        status = _request_status(drama, db, request, adopted_frame, job, raw_missing, blocked, jobs)
    detail_references = _reference_details(
        db, request, references, by_id, statuses or {}, source_extra or {},
        graph or {'blocked': set()}, cache) if cache is not None else references
    missing = _request_missing(drama, db, request, detail_references, cache)
    if status in ('ready',) and missing:
        status = 'blocked'
    selectable, reason = _selectable(drama, db, request, status, blocked, upstream, by_id,
                                     adopted_map, cache, missing=missing)
    reuse_source = None
    if data.get('pipeline_reused') or data.get('resolved_asset_id'):
        source_asset = db.get(Entity, data.get('resolved_asset_id') or '')
        if source_asset is not None:
            reuse_source = {'asset_id': source_asset.id, 'version': source_asset.version,
                            'media_key': source_asset.data.get('media_key') or '',
                            'source_request_id': data.get('reuse_request_id') or ''}
    late = _generation_late(db, request, job)
    if late:
        missing = [*missing, {'order': 0, 'asset_id': '', 'request_id': '',
                              'purpose': '修订', 'reason': '生成结果来自旧修订，已归入历史',
                              'source_image_no': '', 'state': ''}]
    return {
        'request_id': request.id,
        'image_no': data.get('image_no') or '',
        'shot': data.get('shot') or '',
        'frame': data.get('frame') if data.get('frame') is not None else (1 if data.get('shot') else None),
        'segment_ids': list(data.get('segment_ids') or []),
        'purpose': data.get('asset_purpose') or data.get('cat1') or '',
        'status': status,
        'status_label': IMAGE_STATUS_LABELS.get(status, status),
        'revision': request.version,
        'prompt': {key: data.get(key) for key in GENERATION_SNAPSHOT_FIELDS},
        'references': detail_references,
        'missing': missing,
        'level': level,
        'selectable': selectable,
        'selectable_reason': reason,
        'reuse_source': reuse_source,
        'effective': (data.get('effective') if isinstance(data.get('effective'), dict) else None),
        'rejection': adoption.request_rejection(data),
        'actual': _image_actual(drama, db, request, adopted_frame, job, cache),
        'history': _image_history(db, request, _segment_of(db, request), jobs),
    }


def _segment_of(db, request):
    segment_ids = request.data.get('segment_ids') or []
    return db.get(Entity, segment_ids[0]) if segment_ids else None


def image_view(drama, db, episode_id):
    """图片需求视图与依赖分层一次算好，供查询和批量提交共用。"""
    episode, segments, requests = _episode_scope(db, episode_id)
    adopted = _adopted_frames(segments)
    order = _segment_order(segments)
    requests = sorted(requests, key=lambda row: _request_sort_key(row, order))
    by_id = {row.id: row for row in requests}
    cache = _ImageViewCache(drama, db, [row.id for row in requests])
    graph = _build_graph(db, requests, cache)
    source_extra = _reference_source_index(db, episode.parent, requests, cache)
    # 先算出每条需求的状态，再回头给参考项补来源状态；两步都复用同一份引用与任务索引。
    prepared, statuses = {}, {}
    for row in requests:
        references = _reference_rows(db, row, cache)
        job = _latest_job(db, row, cache.jobs)
        position = _request_position(row)
        missing = _request_missing(drama, db, row, references, cache)
        status = _request_status(drama, db, row, adopted.get(position), job, missing,
                                 row.id in graph['blocked'], cache.jobs)
        prepared[row.id] = {'references': references, 'job': job, 'missing': missing,
                            'status': status}
        statuses[row.id] = status
    levels = graph['levels']
    items = []
    for row in requests:
        items.append(_image_request_item(drama, db, row, adopted.get(_request_position(row)),
                                         levels.get(row.id), row.id in graph['blocked'],
                                         graph['upstream'], by_id, adopted, cache,
                                         prepared=prepared[row.id], statuses=statuses,
                                         source_extra=source_extra, graph=graph))
    nodes = [{'request_id': item['request_id'], 'image_no': item['image_no'],
              'shot': item['shot'], 'frame': item['frame'], 'level': item['level'],
              'status': item['status'], 'selectable': item['selectable'],
              'missing': item['missing']} for item in items]
    dependencies = {
        'nodes': nodes,
        'edges': graph['edges'],
        'levels': _level_groups(nodes, levels),
        'cycles': graph['cycles'],
        'blocked': sorted(graph['blocked']),
    }
    return {'items': items, 'dependencies': dependencies,
            'by_id': by_id, 'graph': graph, 'adopted': adopted}


def image_request_view(drama, db, episode_id):
    return image_view(drama, db, episode_id)['items']


def image_dependencies(drama, db, episode_id):
    return image_view(drama, db, episode_id)['dependencies']


# 图片审核归属：审核轮次保存在工作流轮次实体里，只按项目和集的有效轮次沿革计算归属。
REVIEW_ROUND_KIND = 'drama_pipeline_run'
REVIEW_ROUND_STATUSES = ('running', 'paused', 'released')
REVIEW_VOID_STATUSES = ('deleted', 'abandoned')
REVIEW_OWNER_BATCH = 50


def _ordered_rows(db, statement, batch_size=REVIEW_OWNER_BATCH):
    """先按只含编号和时间的窄列取排序结果，再按主键分批取整行，顺序保持不变。

    审核轮次里可能带很长的任务正文，直接在整行上排序会让 MySQL 对长字段排序；
    分批取行还能把一次查询的返回量控制住，与恢复查询的读取口径一致。
    """
    ordered = list(db.scalars(statement))
    rows = []
    for start in range(0, len(ordered), batch_size):
        chunk = ordered[start:start + batch_size]
        found = {row.id: row for row in db.scalars(select(Entity).where(Entity.id.in_(chunk)))}
        rows.extend(found[row_id] for row_id in chunk if row_id in found)
    return rows


def review_round_effective(data):
    """这条审核轮次是否仍有效占用审核归属。

    废弃、删除和被重跑替代的轮次都不再占用归属：旧轮次不能挡住新审核，也不能在
    换算归属时盖过之后的有效轮次。是否仍有效只看轮次自身的失效留痕，不看图片内容，
    返修与自检口径保持不变。
    """
    data = data or {}
    return not (data.get('abandoned') or data.get('superseded_by'))


def image_review_owners(db, project_id, episode_id, conversation=None):
    """按项目、集和图片需求给出图片审核归属，每张图取最新有效审核轮次。

    归属只按业务对象（项目、集、图片需求）和有效轮次沿革确定，不按会话过滤：同一张
    图换司机、单张与整批切换、返修换图都沿用已有有效审核，不重复创建审核轮次。
    废弃、删除和已被重跑替代的轮次不占归属；同一需求有多轮有效记录时取最新一轮。
    查询只返回轮次行，不返回任务正文；能否查看和操作仍由各入口按轮次登记的会话与
    任务责任人核对，本函数不扩大权限范围。conversation 只为与既有调用保持同一签名
    保留，归属不按会话过滤。
    """
    statement = select(Entity.id).where(
        Entity.kind == REVIEW_ROUND_KIND, Entity.parent == project_id,
        Entity.status.in_(REVIEW_ROUND_STATUSES),
        Entity.data['production_stage'].as_string() == 'image_review',
        Entity.data['request']['episode_id'].as_string() == episode_id,
    ).order_by(Entity.created.desc(), Entity.id.desc())
    owners = {}
    for row in _ordered_rows(db, statement):
        data = row.data or {}
        if not review_round_effective(data):
            continue
        for item in (data.get('inputs') or {}).get('images') or []:
            request_id = item.get('request_id') if isinstance(item, dict) else None
            if isinstance(request_id, str) and request_id and request_id not in owners:
                owners[request_id] = row
    return owners


def fresh_review_run_id(db, run_id):
    """按图片需求内容派生的审核轮次编号若仍被失效轮次占用，另起一个新编号。

    叫停或删除的旧审核轮次已经不占归属，但内容派生的编号会和它相同；直接复用会让
    新审核撞上主键。这里只在撞到失效轮次时换新编号，让重新发审能建新轮；同一内容
    之后的开工按归属复用这一轮，不会重复创建。
    """
    row = db.get(Entity, run_id)
    if row is None or row.kind != REVIEW_ROUND_KIND:
        return run_id
    if row.status in REVIEW_VOID_STATUSES or not review_round_effective(row.data or {}):
        return f'drama-pipeline-{uid()}'
    return run_id


def _signature_references(db, request):
    """输入判等用的参考项：已解析保留实际素材和版本，未解析补来源需求身份。

    只引用来源需求、母版尚未出图时，素材、版本和文件键都是空的；如果只按这五项比较，
    分别引用两张未生成母版的图会得到同一签名，批量提交就可能把它们当成同一张图复用。
    因此未解析分支补来源需求编号；已解析分支保持原字段，不改变历史成品的判等结果。
    """
    rows = []
    for ref in _reference_rows(db, request):
        item = {key: ref.get(key) for key in ('order', 'asset_id', 'version', 'purpose', 'media_key')}
        if not (ref.get('asset_id') and ref.get('media_key')):
            item['source_request_id'] = ref.get('request_id') or ''
        rows.append(item)
    return rows


def image_signature(db, request):
    """相同需求的判定依据：提示词、生成参数和按顺序的实际参考图版本。"""
    data = request.data
    payload = {key: data.get(key) for key in GENERATION_SNAPSHOT_FIELDS}
    payload['references'] = _signature_references(db, request)
    repaint_declarations = [ref.get('repaint_base') for ref in data.get('references') or []]
    if any(flag is not None for flag in repaint_declarations):
        payload['repaint_declarations'] = repaint_declarations
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def image_impact(db, episode_id, request_ids):
    """输入变化后的下游影响：仍相同沿用、有变化标重做、缺依据交用户核对。"""
    _, segments, requests = _episode_scope(db, episode_id)
    order = _segment_order(segments)
    requests = sorted(requests, key=lambda row: _request_sort_key(row, order))
    by_id = {row.id: row for row in requests}
    graph = _build_graph(db, requests)
    changed = [request_id for request_id in request_ids if request_id in by_id]
    reached, stack = [], list(changed)
    seen = set(changed)
    while stack:
        node = stack.pop()
        for child in graph['children'].get(node, []):
            if child in seen:
                continue
            seen.add(child)
            reached.append(child)
            stack.append(child)
    affected = []
    for request_id in reached:
        row = by_id[request_id]
        decision, reason = _compare_generation(db, row)
        affected.append({'request_id': request_id,
                         'image_no': row.data.get('image_no') or '',
                         'shot': row.data.get('shot') or '',
                         'frame': row.data.get('frame'),
                         'level': graph['levels'].get(request_id),
                         'decision': decision, 'reason': reason})
    return {'changed': changed, 'affected': affected,
            'reuse': [item for item in affected if item['decision'] == 'reuse'],
            'redo': [item for item in affected if item['decision'] == 'redo'],
            'needs_review': [item for item in affected if item['decision'] == 'needs_review']}


def _reference_compare_key(ref):
    """沿用判断时的参考项身份：已解析比实际素材与版本，未解析比来源需求。"""
    media_key = ref.get('media_key') or ''
    if media_key:
        version = ref.get('version')
        return ('media', media_key, '' if version is None else str(version))
    return ('request', ref.get('request_id') or '')


def _compare_generation(db, request):
    job = _latest_job(db, request)
    if job is None:
        return 'needs_review', '缺少实际生成记录，无法判断是否仍可沿用'
    data = request.data
    if (job.data.get('prompt_text') or '') != (data.get('gen_prompt') or ''):
        return 'redo', '提示词已变化，需要重做'
    if (job.data.get('gen_mode') or '') != (data.get('gen_mode') or ''):
        return 'redo', '生成形式已变化，需要重做'
    actual_rows = [ref for ref in job.data.get('references') or [] if isinstance(ref, dict)]
    current_rows = _reference_rows(db, request)
    if not actual_rows and current_rows:
        # 旧记录没留参考依据：不据此批量作废历史成品，只标需复核。
        return 'needs_review', '旧生成记录缺少参考图依据，需人工核对是否仍可沿用'
    actual = [_reference_compare_key(ref) for ref in actual_rows]
    current = [_reference_compare_key(ref) for ref in current_rows]
    if actual != current:
        return 'redo', '实际参考图顺序或采用版本已变化，需要重做'
    return 'reuse', '实际输入未变化，可以沿用'


def _image_history_entry(db, request, adopted_frame, kind, reason):
    actual = _candidate_image(db, request)
    if actual is None:
        return None
    return {'kind': kind, 'asset_id': actual['asset_id'], 'version': actual['version'],
            'media_key': actual['media_key'], 'mime': actual.get('mime') or '',
            'job_id': request.data.get('generation_job_id') or '',
            'adopted': _is_adopted(request, adopted_frame),
            'reason': reason, 'created': now_iso(), 'created_at': 0,
            'inputs': _capture_inputs(db, request)}


def _capture_inputs(db, request):
    data = request.data
    snapshot = {key: data.get(key) for key in GENERATION_SNAPSHOT_FIELDS}
    snapshot['references'] = _reference_rows(db, request)
    snapshot['revision'] = request.version
    return snapshot


def replace_image_request(drama, db, request_id, payload):
    """替换旧图：保留原采用记录，切到新需求并把主位置变为待生成占位。"""
    request = drama._row(db, request_id, 'drama_asset_request')
    expected = payload.get('revision', payload.get('expected_revision'))
    if expected is not None and expected != request.version:
        raise DramaError('VERSION_CONFLICT', '图片需求已变化，请刷新后再提交替换', 409,
                         extra={'current_version': request.version})
    if request.status == 'deleted':
        raise DramaError('NOT_FOUND', '图片需求已删除', 404)
    _, segments, _ = _episode_scope(db, request.data.get('episode_id'))
    adopted = _adopted_frames(segments)
    segment = _segment_of(db, request)
    position = _request_position(request)
    previous = _image_history_entry(db, request, adopted.get(position), 'replaced',
                                    payload.get('reason') or '替换旧图')
    history = list(request.data.get('image_history') or [])
    if previous is not None and not any(item.get('media_key') == previous['media_key'] for item in history):
        history.insert(0, previous)
    data = {**request.data}
    for key in GENERATION_SNAPSHOT_FIELDS + ('references', 'image_workflow_id', 'image_width', 'image_height'):
        if key not in payload:
            continue
        if key == 'references':
            data['references'] = drama._image_references(payload.get('references') or [],
                                                         data.get('main_image'), data.get('gen_mode'))
        elif key == 'gen_mode':
            from .service import _gen_mode
            data['gen_mode'] = _gen_mode(payload.get('gen_mode'))
        else:
            data[key] = payload[key]
    if ('references' in payload or 'main_image' in payload) and (
            (data.get('references') or []) != (request.data.get('references') or [])
            or (data.get('main_image') or '') != (request.data.get('main_image') or '')):
        if 'gen_prompt' not in payload:
            raise DramaError('IMAGE_REFERENCE_BINDING_MISMATCH',
                             '参考图已变更，请同时提交已重新核对图号和用途的生成提示词',
                             409, field='gen_prompt')
    if 'references' in payload or 'main_image' in payload or 'gen_prompt' in payload:
        drama.check_unreviewed_image_references(data)
        data.pop('image_delivery', None)
    for key in ('candidate_asset_id', 'candidate_media_key', 'candidate_mime', 'resolved_asset_id',
                'resolved_media_key', 'generation_job_id', 'generation_status', 'generation_error',
                'generated_at', 'generation_request_version', 'pipeline_preflight',
                'pipeline_route_recheck', 'pipeline_reused'):
        data.pop(key, None)
    data['generation_request_version'] = None
    data['pipeline_replace_pending'] = True
    data['image_history'] = history
    placeholder = db.get(Entity, data.get('asset_id')) if data.get('asset_id') else None
    if placeholder is not None:
        previous_key = placeholder.data.get('media_key') or ''
        drama.db.change(placeholder, {**placeholder.data, 'previous_media_key': previous_key,
                                      'status': 'pending'}, 'pending')
    if segment is not None:
        # JSON 列按值比较，必须先复制再改，避免原地改字典被判定为未变化而不落库。
        frames = [dict(entry) for entry in segment.data.get('keyframes') or []]
        shot, frame = position[1], position[2]
        for index, entry in enumerate(frames):
            if entry.get('current') and (entry.get('shot') or '', entry.get('frame') or 1) == (shot, frame):
                frames[index] = {**entry, 'status': 'pending', 'replace_pending': True}
        drama.db.change(segment, {**segment.data, 'keyframes': frames})
    drama.db.change(request, data, status='pending')
    view = image_view(drama, db, request.data.get('episode_id'))
    item = next((entry for entry in view['items'] if entry['request_id'] == request.id), None)
    return {'request': item, 'old_image': previous,
            'history': (item or {}).get('history') or [],
            'impact': image_impact(db, request.data.get('episode_id'), [request.id])}


def _history_lookup(db, request, adopted_frame):
    segment = _segment_of(db, request)
    return _image_history(db, request, segment)


def _active_request_job(db, request):
    return _active_job(db, request)


def restore_image_request(drama, db, request_id, payload):
    """恢复旧图：简单恢复只切采用引用；复杂恢复先返回拟恢复版本与受影响任务。"""
    request = drama._row(db, request_id, 'drama_asset_request')
    expected = payload.get('revision', payload.get('expected_revision'))
    if expected is not None and expected != request.version:
        raise DramaError('VERSION_CONFLICT', '图片需求已变化，请刷新后再提交恢复', 409,
                         extra={'current_version': request.version})
    _, segments, _ = _episode_scope(db, request.data.get('episode_id'))
    adopted = _adopted_frames(segments)
    position = _request_position(request)
    adopted_frame = adopted.get(position)
    history = _history_lookup(db, request, adopted_frame)
    if not history:
        raise DramaError('NOT_FOUND', '该图片需求还没有可恢复的历史版本', 404)
    target = _pick_history(db, history, payload)
    mode = payload.get('mode') or 'auto'
    active = _active_request_job(db, request)
    impact = image_impact(db, request.data.get('episode_id'), [request.id])
    reasons = []
    if active is not None:
        reasons.append('该图片仍有在途生成任务')
    if impact['affected']:
        reasons.append('已有下游图片引用了当前版本')
    inputs_match = _inputs_match_target(db, request, target)
    if not inputs_match:
        reasons.append('当前需求的输入与历史版本不一致')
    simple = mode != 'complex' and not reasons
    proposed = {'mode': 'simple' if simple else 'complex', 'target': target,
                'reasons': reasons, 'impact': impact,
                'affected_tasks': [item for item in impact['affected']]}
    if not simple and mode != 'complex':
        return {'mode': 'complex', 'requires_confirmation': True, 'proposed': proposed,
                'affected_tasks': proposed['affected_tasks']}
    confirmed = payload.get('confirm') is True or payload.get('mode') == 'simple'
    if not simple and not confirmed:
        return {'mode': 'complex', 'requires_confirmation': True, 'proposed': proposed,
                'affected_tasks': proposed['affected_tasks']}
    if not simple and payload.get('mode') == 'complex' and not payload.get('confirm'):
        return {'mode': 'complex', 'requires_confirmation': True, 'proposed': proposed,
                'affected_tasks': proposed['affected_tasks']}
    current = _image_history_entry(db, request, adopted_frame, 'restored_from',
                                   '恢复旧图前保留当前版本')
    data = {**request.data}
    history = list(data.get('image_history') or [])
    if current is not None and not any(item.get('media_key') == current['media_key'] for item in history):
        history.insert(0, current)
    data['image_history'] = [item for item in history
                             if item.get('media_key') != target.get('media_key')]
    data['resolved_asset_id'] = target.get('asset_id') or ''
    data['candidate_asset_id'] = target.get('asset_id') or ''
    data['candidate_media_key'] = target.get('media_key') or ''
    data['generation_status'] = 'generated'
    data['generation_error'] = ''
    data['generation_job_id'] = target.get('job_id') or ''
    data['generation_request_version'] = None
    data['restored_at'] = now_iso()
    data['restored_mode'] = 'simple' if simple else 'complex'
    if payload.get('confirmation'):
        data['restoration_confirmation'] = payload['confirmation']
    if request.data.get('pipeline_reused'):
        data['pipeline_reused'] = False
    drama.db.change(request, data, status='uploaded')
    _restore_keyframe(drama, db, request, adopted_frame, target)
    placeholder = db.get(Entity, data.get('asset_id')) if data.get('asset_id') else None
    if placeholder is not None and target.get('media_key'):
        drama.db.change(placeholder, {**placeholder.data, 'media_key': target['media_key'],
                                      'mime': target.get('mime') or placeholder.data.get('mime') or '',
                                      'checksum': placeholder.data.get('checksum') or '',
                                      'restored_version': target.get('version')}, 'active')
    if not simple:
        _mark_impacted(drama, db, impact)
    view = image_view(drama, db, request.data.get('episode_id'))
    item = next((entry for entry in view['items'] if entry['request_id'] == request.id), None)
    return {'mode': 'simple' if simple else 'complex', 'requires_confirmation': False,
            'restored': target, 'request': item, 'affected_tasks': proposed['affected_tasks'],
            'impact': impact}


def _pick_history(db, history, payload):
    asset_id = payload.get('asset_id') or payload.get('history_asset_id')
    media_key = payload.get('media_key')
    version = payload.get('version')
    index = payload.get('index')
    for entry in history:
        if asset_id and entry.get('asset_id') == asset_id:
            return entry
        if media_key and entry.get('media_key') == media_key:
            return entry
        if version is not None and entry.get('version') == version:
            return entry
    if type(index) is int and 0 <= index < len(history):
        return history[index]
    raise DramaError('INVALID_ARGUMENT', '请选择该图位历史中实际存在的版本',
                     field='asset_id', reason='历史版本不存在')


def _inputs_match_target(db, request, target):
    snapshot = target.get('inputs') or {}
    current = _capture_inputs(db, request)
    if not snapshot:
        return True
    for key in ('gen_prompt', 'negative_prompt', 'gen_mode', 'source_prompt'):
        if (snapshot.get(key) or '') != (current.get(key) or ''):
            return False
    left = [(item.get('asset_id'), item.get('media_key'), item.get('purpose'))
            for item in snapshot.get('references') or []]
    right = [(item.get('asset_id'), item.get('media_key'), item.get('purpose'))
             for item in current.get('references') or []]
    return left == right


def _restore_keyframe(drama, db, request, adopted_frame, target):
    segment = _segment_of(db, request)
    if segment is None or not target.get('media_key'):
        return
    frames = list(segment.data.get('keyframes') or [])
    shot = request.data.get('shot') or ''
    frame_no = request.data.get('frame') or 1
    for index, entry in enumerate(frames):
        if not entry.get('current') or (entry.get('shot') or '', entry.get('frame') or 1) != (shot, frame_no):
            continue
        if entry.get('image', {}).get('media_key') == target['media_key']:
            frames[index] = {**entry, 'status': 'confirmed', 'replace_pending': False}
            drama.db.change(segment, {**segment.data, 'keyframes': frames})
            return
        previous = {**entry, 'current': False, 'status': 'revised'}
        frames[index] = previous
        frames.append({'id': uid(), 'segment_id': segment.id, 'shot': entry.get('shot') or '',
                       'frame': entry.get('frame') or 1, 'current': True, 'status': 'confirmed',
                       'image': {'asset_id': target.get('asset_id') or '',
                                 'media_key': target['media_key'],
                                 'mime': target.get('mime') or ''},
                       'references': entry.get('references') or [],
                       'source_references': entry.get('source_references') or [],
                       'notes': [], 'replaces': entry.get('id') or '',
                       'restored_from': target.get('asset_id') or '',
                       'created': now_iso()})
        drama.db.change(segment, {**segment.data, 'keyframes': frames})
        return


def _mark_impacted(drama, db, impact):
    for item in impact['affected']:
        row = db.get(Entity, item['request_id'])
        if row is None or row.kind != 'drama_asset_request' or row.status in HIDDEN_REQUEST_STATES:
            continue
        drama.db.change(row, {**row.data, 'rebuild_required': item['decision'] != 'reuse',
                        'rebuild_reason': item['reason'],
                        'rebuild_checked_at': now_iso()})


def change_image_positions(drama, db, episode_id, payload):
    """插镜、重排、拆合与删镜：稳定需求标识不变，受影响的历史仍可查看。"""
    op = payload.get('op') or payload.get('operation')
    if op not in IMAGE_POSITION_OPS:
        raise DramaError('INVALID_ARGUMENT', '位置操作只能是插入、重排、拆分、合并或删除',
                         field='op', reason='不支持的位置操作',
                         allowed_values=list(IMAGE_POSITION_OPS))
    episode, segments, requests = _episode_scope(db, episode_id)
    by_id = {row.id: row for row in requests}
    segment_ids = {row.id for row in segments}
    if op == 'reorder':
        orders = payload.get('orders') or payload.get('positions') or []
        if not isinstance(orders, list) or not orders:
            raise DramaError('INVALID_ARGUMENT', '重排须给出图位与新位置',
                             field='orders', reason='不能为空', allowed_values=[])
        for item in orders:
            request = _position_request(db, by_id, item.get('request_id'))
            segment_id = item.get('segment_id') or (request.data.get('segment_ids') or [None])[0]
            if segment_id not in segment_ids:
                raise DramaError('SCOPE_MISMATCH', '图位不属于本集生成段')
            shot = _position_shot(item.get('shot'))
            frame = _position_frame(item.get('frame'), shot)
            data = {**request.data, 'segment_ids': [segment_id], 'shot': shot, 'frame': frame}
            drama.db.change(request, data)
        return {'op': op, 'changed': [item.get('request_id') for item in orders]}
    if op == 'insert':
        segment_id = payload.get('segment_id') or (payload.get('segment_ids') or [None])[0]
        if segment_id not in segment_ids:
            raise DramaError('SCOPE_MISMATCH', '插入位置须属于本集生成段')
        shot = _position_shot(payload.get('shot'))
        frame = _position_frame(payload.get('frame'), shot)
        if not shot:
            raise DramaError('INVALID_ARGUMENT', '插入图位须填写镜号', field='shot',
                             reason='不能为空', allowed_values=[])
        created = drama.create_asset_request(db, segment_id, {
            'project_id': episode.parent, 'type': payload.get('type') or '场景',
            'cat1': payload.get('cat1') or '场景', 'need': payload.get('need') or '插入图位',
            'desc': payload.get('desc') or '插入图位', 'name': payload.get('name') or '',
            'gen_prompt': payload.get('gen_prompt') or '待补充',
            'gen_mode': payload.get('gen_mode') or 'text_to_image',
            'image_no': payload.get('image_no') or drama._next_image_no(db, episode.parent),
            'shot': shot, 'frame': frame,
            'asset_purpose': payload.get('asset_purpose') or payload.get('purpose') or '',
            'references': payload.get('references') or [],
            'status': 'pending'})
        return {'op': op, 'request': created}
    if op == 'split':
        source = _position_request(db, by_id, payload.get('request_id'))
        targets = payload.get('targets') or payload.get('into') or []
        if not isinstance(targets, list) or len(targets) < 1:
            raise DramaError('INVALID_ARGUMENT', '拆分须给出拆分后的图位',
                             field='targets', reason='不能为空', allowed_values=[])
        created = []
        for index, item in enumerate(targets):
            if index == 0:
                segment_id = item.get('segment_id') or (source.data.get('segment_ids') or [None])[0]
                shot = _position_shot(item.get('shot'))
                frame = _position_frame(item.get('frame'), shot)
                drama.db.change(source, {**source.data, 'segment_ids': [segment_id],
                                         'shot': shot, 'frame': frame})
                created.append({'request_id': source.id})
                continue
            created.append(_clone_position(drama, db, episode, source, item))
        return {'op': op, 'source': source.id, 'created': created}
    if op == 'merge':
        request_ids = payload.get('request_ids') or payload.get('items') or []
        if not isinstance(request_ids, list) or len(request_ids) < 2:
            raise DramaError('INVALID_ARGUMENT', '合并须选择两张以上图片需求',
                             field='request_ids', reason='至少两张', allowed_values=[])
        rows = [_position_request(db, by_id, request_id) for request_id in request_ids]
        target = payload.get('target') or {}
        keep = _position_request(db, by_id, target.get('request_id')) if target.get('request_id') else rows[0]
        data = {**keep.data}
        if target.get('shot'):
            data['shot'] = _position_shot(target['shot'])
        if target.get('frame') is not None:
            data['frame'] = _position_frame(target['frame'], data.get('shot') or '')
        if target.get('segment_id'):
            data['segment_ids'] = [target['segment_id']]
        merged = []
        for row in rows:
            if row.id == keep.id:
                continue
            history = list(row.data.get('image_history') or [])
            entry = _image_history_entry(db, row, None, 'merged', '合并到图位 ' + keep.id)
            if entry is None:
                entry = {'kind': 'merged', 'reason': '合并到图位 ' + keep.id,
                         'created': now_iso(), 'created_at': 0}
            history.insert(0, entry)
            drama.db.change(row, {**row.data, 'image_history': history,
                                  'timeline_removed': True, 'merged_into': keep.id}, 'merged')
            merged.append(row.id)
        drama.db.change(keep, data)
        return {'op': op, 'target': keep.id, 'merged': merged}
    request = _position_request(db, by_id, payload.get('request_id'))
    history = list(request.data.get('image_history') or [])
    entry = _image_history_entry(db, request, None, 'removed', payload.get('reason') or '删镜撤出时间轴')
    if entry is None:
        entry = {'kind': 'removed', 'reason': payload.get('reason') or '删镜撤出时间轴',
                 'created': now_iso(), 'created_at': 0}
    history.insert(0, entry)
    drama.db.change(request, {**request.data, 'image_history': history, 'timeline_removed': True},
                    'merged')
    return {'op': 'delete', 'request': request.id, 'history': history}


def _position_request(db, by_id, request_id):
    request = by_id.get(request_id)
    if request is None:
        raise DramaError('NOT_FOUND', '图片需求不存在或不属于本集', 404)
    return request


def _position_shot(shot):
    value = shot if isinstance(shot, str) else ''
    return value.strip()


def _position_frame(frame, shot):
    if frame is None:
        return 1 if shot else None
    if type(frame) is not int or frame < 1:
        raise DramaError('INVALID_ARGUMENT', '帧序须为正整数', field='frame',
                         reason='须为正整数', allowed_values=[])
    return frame


def _clone_position(drama, db, episode, source, item):
    segment_id = item.get('segment_id') or (source.data.get('segment_ids') or [None])[0]
    shot = _position_shot(item.get('shot'))
    frame = _position_frame(item.get('frame'), shot)
    payload = {'project_id': episode.parent, 'type': source.data.get('type') or '场景',
               'cat1': source.data.get('cat1') or '场景',
               'need': source.data.get('need') or '拆分图位',
               'desc': source.data.get('desc') or '拆分图位',
               'name': source.data.get('name') or '',
               'gen_prompt': source.data.get('gen_prompt') or '待补充',
               'gen_mode': source.data.get('gen_mode') or 'text_to_image',
               'negative_prompt': source.data.get('negative_prompt') or '',
               'source_prompt': source.data.get('source_prompt') or '',
               'image_no': item.get('image_no') or drama._next_image_no(db, episode.parent),
               'shot': shot, 'frame': frame,
               'asset_purpose': source.data.get('asset_purpose') or '',
               'references': source.data.get('references') or [],
               'image_workflow_id': source.data.get('image_workflow_id') or '',
               'status': 'pending'}
    request = drama.create_asset_request(db, segment_id, payload)
    return {'request_id': request.get('id'), 'image_no': request.get('image_no')}


def batch_submit_images(drama, episode_id, payload, enqueue):
    """批量提交：只提交可执行的唯一图片，按唯一任务计数并列出跳过与复用原因。"""
    engine = payload.get('engine') or 'comfyui'
    if engine != 'comfyui':
        raise DramaError('INVALID_ARGUMENT', '图片生成只支持 ComfyUI 引擎',
                         field='engine', reason='图片只能用 ComfyUI',
                         allowed_values=['comfyui'])
    items = payload.get('items')
    if not isinstance(items, list) or not items:
        raise DramaError('INVALID_ARGUMENT', '请选择要提交的图片',
                         field='items', reason='不能为空', allowed_values=[])
    rerun = bool(payload.get('rerun'))
    dedupe_key = payload.get('dedupe_key') or payload.get('batch_key') or ''
    # 先在同一事务内核对修订、依赖层级和重复项；真正入队放在事务外，避免占用数据库事务。
    with drama.db.transaction() as db:
        view = image_view(drama, db, episode_id)
        by_id = view['by_id']
        graph = view['graph']
        node_status = {item['request_id']: item for item in view['items']}
        ordered, skipped, seen = [], [], set()
        for item in items:
            request_id = item.get('request_id')
            if not request_id:
                skipped.append({'request_id': '', 'image_no': '', 'reason': '缺少图片需求编号',
                                'code': 'INVALID_ARGUMENT'})
                continue
            request = by_id.get(request_id)
            if request is None:
                skipped.append({'request_id': request_id, 'image_no': '', 'reason': '图片需求不存在或不属于本集',
                                'code': 'NOT_FOUND'})
                continue
            expected = item.get('revision')
            if expected is not None and expected != request.version:
                skipped.append({'request_id': request_id, 'image_no': request.data.get('image_no') or '',
                                'reason': '图片需求已变化，请刷新后重试', 'code': 'REVISION_CHANGED'})
                continue
            if request_id in seen:
                skipped.append({'request_id': request_id, 'image_no': request.data.get('image_no') or '',
                                'reason': '同一批中有重复选择', 'code': 'DUPLICATE'})
                continue
            seen.add(request_id)
            if rerun and request.data.get('generation_status') in IMAGE_ACTIVE_JOB_STATES:
                skipped.append({'request_id': request_id, 'image_no': request.data.get('image_no') or '',
                                'reason': '该图片已有在途任务', 'code': 'DUPLICATE_JOB'})
                continue
            ordered.append(request_id)
        groups, group_order = {}, []
        for request_id in ordered:
            signature = image_signature(db, by_id[request_id])
            if signature not in groups:
                groups[signature] = []
                group_order.append(signature)
            groups[signature].append(request_id)
        all_signatures = {request_id: image_signature(db, row) for request_id, row in by_id.items()}
        adopted_by_signature = {}
        for request_id, row in by_id.items():
            if node_status[request_id]['status'] == 'adopted':
                template = standard_image_workflow(row.data.get('image_workflow_id'))
                actual = node_status[request_id].get('actual') or {}
                # 旧成品仍保留，但不能把旧配方的成品当作新版默认尺寸或新版重绘的结果。
                if template and template.version > 1 and actual.get('workflow_version') != template.version:
                    continue
                adopted_by_signature.setdefault(all_signatures[request_id], request_id)
        plans = []
        for signature in group_order:
            members = groups[signature]
            plans.append((members, adopted_by_signature.get(signature)))
    tasks, reused, deferred = [], [], []
    for members, source in plans:
        if source is not None:
            actual = node_status[source].get('actual') or {}
            for request_id in members:
                if request_id == source:
                    skipped.append({'request_id': request_id,
                                    'image_no': node_status[source]['image_no'],
                                    'reason': '该图已采用，无需重新生成',
                                    'code': 'ALREADY_ADOPTED'})
                    continue
                if not node_status[request_id]['selectable']:
                    skipped.append({'request_id': request_id, 'image_no': node_status[request_id]['image_no'],
                                    'reason': node_status[request_id]['selectable_reason'] or '当前不可提交',
                                    'code': _skip_code(node_status[request_id]['status'])})
                    continue
                reused.append({'request_id': request_id, 'image_no': node_status[request_id]['image_no'],
                               'source': {'request_id': source, 'asset_id': actual.get('asset_id'),
                                          'media_key': actual.get('media_key'),
                                          'version': actual.get('version')}})
            continue
        executable = [request_id for request_id in members if node_status[request_id]['selectable']]
        waiting = [request_id for request_id in members if not node_status[request_id]['selectable']]
        for request_id in waiting:
            upstream = [src for src, _ in graph['upstream'].get(request_id, [])]
            if any(src in ordered for src in upstream):
                deferred.append({'request_id': request_id,
                                 'image_no': node_status[request_id]['image_no'],
                                 'reason': '等待本批上游图片生成并生效',
                                 'code': 'WAITING_UPSTREAM'})
            else:
                skipped.append({'request_id': request_id,
                                'image_no': node_status[request_id]['image_no'],
                                'reason': node_status[request_id]['selectable_reason'] or '当前不可提交',
                                'code': _skip_code(node_status[request_id]['status'])})
        if not executable:
            continue
        primary = executable[0]
        covers = list(dict.fromkeys([*executable, *waiting]))
        try:
            job = enqueue(primary, {'rerun': rerun, 'batch': True})
        except DramaError as exc:
            for request_id in covers:
                skipped.append({'request_id': request_id,
                                'image_no': node_status[request_id]['image_no'],
                                'reason': exc.message, 'code': exc.code})
            continue
        task_id = (job or {}).get('id') or (job or {}).get('task_id') or primary
        with drama.db.transaction() as db:
            row = db.get(Entity, primary)
            revision = row.version if row is not None else None
            for request_id in covers:
                covered = db.get(Entity, request_id)
                if covered is None:
                    continue
                drama.db.change(covered, {**covered.data, 'batch_dedupe_key': dedupe_key,
                                          'generation_request_version': revision,
                                          'batch_covered_requests': covers,
                                          'generation_status': 'queued',
                                          'generation_error': ''})
        tasks.append({'task_id': task_id, 'job_id': (job or {}).get('id') or task_id,
                      'request_id': primary, 'image_no': node_status[primary]['image_no'],
                      'revision': revision, 'covers': covers})
    return {'total': len(tasks), 'accepted': len(tasks), 'tasks': tasks,
            'reused': reused, 'skipped': skipped, 'deferred': deferred}


def _skip_code(status):
    return {'adopted': 'ALREADY_ADOPTED', 'reused': 'REUSE_AVAILABLE',
            'generating': 'DUPLICATE_JOB', 'review': 'ALREADY_GENERATED',
            'stale': 'REVISION_CHANGED', 'draft': 'PROMPT_MISSING',
            'blocked': 'DEPENDENCY_BLOCKED', 'removed': 'REMOVED',
            'failed': 'NOT_SELECTABLE'}.get(status, 'NOT_SELECTABLE')


# ---------------------------------------------------------------- 按集只读汇总：规划占位、正式需求、复用与等待
# 规划项占位与正式需求共用同一条时间轴：规划项按镜头和生成段对齐，正式需求、复用和等待
# 各自是独立实体，只按各自口径统计，不能相加。本段全部是只读查询，不写任何实体。
PLAN_STATUS_LABELS = {'to_prepare': '待备图', 'to_generate': '待生成', 'to_supply': '待补料',
                      'reused': '已复用', 'adopted': '已采用', 'generated': '已生成',
                      'generating': '生成中', 'removed': '已撤出时间轴'}
# 正式需求状态到规划占位的映射；正式需求优先于规划表里保存的旧状态。
PLAN_REQUEST_STATUS = {'ready': 'to_generate', 'blocked': 'to_supply', 'draft': 'to_supply',
                       'generating': 'generating', 'review': 'generated', 'adopted': 'adopted',
                       'reused': 'reused', 'failed': 'to_supply', 'stale': 'to_supply'}
# 规划表里保存的处理状态，仅在还没有正式需求时作为占位口径。
PLAN_STORED_STATUS = {'待回判': 'to_supply', '待生成': 'to_generate', '已完成': 'adopted',
                      '生成中': 'generating', '待备图': 'to_prepare', '已复用': 'reused',
                      '已采用': 'adopted', '已生成': 'generated', '待补料': 'to_supply'}
PLAN_SHOT = re.compile(r'\s*(S\d+)(?!\d)')
RUN_KIND = 'drama_pipeline_run'


def _episode_entity(db, episode_id):
    episode = db.get(Entity, episode_id)
    if episode is None or episode.kind != 'drama_episode' or episode.status == 'deleted':
        raise DramaError('NOT_FOUND', '集不存在或已移除', 404)
    return episode


def _episode_segments(drama, db, episode_id):
    """按播放顺序取本集未删除生成段；只读，不重编段号。"""
    rows = [row for row in drama.db.list(db, 'drama_segment', episode_id)
            if row.status != 'deleted']
    return [dump(row) for row in sorted(rows, key=segment_order_key)]


def _adopted_document(drama, db, episode_id, adoption, doc_type):
    """按采用版本取本集生产文档；只读，不占用写锁。"""
    from .pipeline_world import revision as _revision

    if not isinstance(adoption, dict) or not isinstance(adoption.get('document_id'), str):
        raise DramaError('CONFLICT', '采用版本记录不完整，请重新读取本集采用稿', 409)
    document = drama._production_document(db, episode_id, adoption['document_id'], doc_type)
    if _revision(document) != {'document_id': adoption['document_id'],
                               'revision': adoption.get('revision') or 1}:
        raise DramaError('CONFLICT', '采用稿已改版，请重新读取本集采用版本', 409)
    return document


def _segment_storyboard(segments):
    for segment in segments:
        for frame in segment.get('keyframes') or []:
            adoption = frame.get('adopted_storyboard') if frame.get('current') else None
            if isinstance(adoption, dict) and adoption.get('document_id'):
                return adoption
    return None


def _adopted_plan(drama, db, episode_id, segments):
    """本集当前生效的素材规划文档：显式采用优先，没有再按已放行的最新一版推导。"""
    references = {}
    for segment in segments:
        adoption_record = segment.get('pipeline_image_plan')
        if isinstance(adoption_record, dict) and adoption_record.get('document_id'):
            references[adoption_record['document_id']] = adoption_record.get('revision')
    candidates = [row for row in drama.db.list(db, 'drama_document', episode_id.id)
                  if row.status != 'deleted' and not row.data.get('archived')
                  and row.data.get('type') == 'handover'
                  and row.data.get('pipeline_stage') == 'image_plan'
                  and (row.data.get('draft') or '').strip()]
    if not candidates:
        return None
    explicit = []
    for row in candidates:
        record = row.data.get('adopted_storyboard')
        revision = row.data.get('revision') or 1
        if row.id in references:
            expected = references[row.id]
            if expected and expected != revision:
                continue
            explicit.append(row)
        elif isinstance(record, dict) and record.get('document_id'):
            explicit.append(row)
    if explicit:
        return max(explicit, key=lambda row: (row.created, row.id))
    # 取消“采用”后不再要求人工登记采用关系：已放行且未被用户打回的最新一版规划即为生效版本。
    return adoption.latest_released_plan(db, episode_id.parent, episode_id.id)


def image_adoption(drama, db, episode_id):
    """本集当前生效的分镜稿与素材规划文档；只读，不写任何实体。

    规划以显式采用关系优先；没有显式采用时按“已放行的最新一版”推导，兼容历史数据。
    分镜只认规划记录或生成段关键帧的显式采用版本（文字稿的采用仍在流程内单独决定）。
    """
    episode = _episode_entity(db, episode_id)
    segments = _episode_segments(drama, db, episode_id)
    plan = _adopted_plan(drama, db, episode, segments)
    storyboard = None
    image_plan = None
    if plan is not None:
        image_plan = {'document_id': plan.id, 'revision': plan.data.get('revision') or 1}
        adoption = plan.data.get('adopted_storyboard')
        if isinstance(adoption, dict) and adoption.get('document_id'):
            try:
                storyboard = _adopted_document(drama, db, episode_id, adoption, 'storyboard')
            except DramaError:
                storyboard = None
    if storyboard is None:
        adoption = _segment_storyboard(segments)
        if adoption:
            try:
                storyboard = _adopted_document(drama, db, episode_id, adoption, 'storyboard')
            except DramaError:
                storyboard = None
    storyboard_adoption = ({'document_id': storyboard.id,
                            'revision': storyboard.data.get('revision') or 1}
                           if storyboard is not None else None)
    return {'segments': segments, 'storyboard': storyboard, 'plan': plan,
            'storyboard_adoption': storyboard_adoption, 'image_plan_adoption': image_plan}


def _plan_body(plan):
    if plan is None:
        return {}
    from .pipeline_production import structured

    body = structured(plan.data.get('draft') or '')
    return body if isinstance(body, dict) else {}


def _released_waits(db, project_id, episode_id):
    """已放行备图轮次记录的等待事项；与开工等待校验同一口径，只读。"""
    rows = db.scalars(select(Entity).where(
        Entity.kind == RUN_KIND, Entity.parent == project_id, Entity.status == 'released',
        Entity.data['production_stage'].as_string() == 'image_prepare',
        Entity.data['request']['episode_id'].as_string() == episode_id))
    waits = []
    for row in rows:
        documents = (row.data or {}).get('documents') or {}
        for waiting in documents.get('waiting') or []:
            if isinstance(waiting, dict):
                waits.append({'segment_id': waiting.get('segment_id'),
                              'shot': waiting.get('shot') or '',
                              'frame': waiting.get('frame') if type(waiting.get('frame')) is int else None,
                              'image_no': waiting.get('image_no') or '',
                              'reason': waiting.get('reason') or waiting.get('need')
                              or '必需画面尚未齐备'})
            elif isinstance(waiting, str) and waiting.strip():
                waits.append({'segment_id': None, 'shot': '', 'frame': None,
                              'image_no': '', 'reason': waiting.strip()})
    return waits


def _handoff_waits(plan):
    """已采用规划文档上记录的本次交稿等待结论；只读。"""
    if plan is None:
        return []
    waits = []
    for item in plan.data.get('handoff_waiting') or []:
        if not isinstance(item, dict):
            continue
        waits.append({'segment_id': item.get('segment_id'),
                      'shot': item.get('shot') or '',
                      'frame': item.get('frame') if type(item.get('frame')) is int else None,
                      'image_no': item.get('image_no') or '',
                      'reason': item.get('reason') or '必需画面尚未齐备'})
    return waits


def _slot_position(segment_id, shot, frame):
    """统一图位口径：有镜号时帧序缺省为 1；无镜号表示段级拼图。"""
    segment_id = segment_id or ''
    shot = shot or ''
    if not shot:
        return (segment_id, '', None)
    return (segment_id, shot, frame if type(frame) is int and frame >= 1 else 1)


def _slot_overlap(left, right):
    """同一段内同镜帧重叠，或任一侧是段级拼图时按整段重叠。"""
    if left[0] != right[0] or not left[0]:
        return False
    if left[1] and right[1]:
        return left == right
    return True


def _wait_open(wait, by_no, by_position, adopted_positions):
    """等待是否仍未解决：已有正式需求或已采用图落在同一图位时视为已解决。"""
    number = wait.get('image_no')
    if number and number in by_no:
        return False
    position = _slot_position(wait.get('segment_id'), wait.get('shot'), wait.get('frame'))
    for key in by_position:
        if _slot_overlap(position, _slot_position(*key)):
            return False
    for key in adopted_positions:
        if _slot_overlap(position, _slot_position(*key)):
            return False
    return True


def _waiting_items(waits, segments=None, requests=None, adopted_positions=()):
    """合并并过滤等待事项：去掉已解决、无法定位到本集生成段和重复的项。"""
    segment_ids = {segment['id'] for segment in segments or [] if segment.get('id')}
    resolved = []
    for request in requests or []:
        for position in _item_positions(request):
            resolved.append(_slot_position(*position))
    resolved.extend(_slot_position(*position) for position in adopted_positions)
    items, seen = [], set()
    for wait in waits:
        segment_id = wait.get('segment_id')
        if segment_ids and (not segment_id or segment_id not in segment_ids):
            continue
        position = _slot_position(segment_id, wait.get('shot'), wait.get('frame'))
        if any(_slot_overlap(position, other) for other in resolved):
            continue
        key = (position[0], position[1], position[2], wait.get('reason'))
        if key in seen:
            continue
        seen.add(key)
        items.append({'segment_id': position[0], 'shot': position[1],
                      'frame': position[2],
                      'reason': wait.get('reason') or '必需画面尚未齐备'})
    return items


def _reuse_by_shot(body):
    by_shot = {}
    for relation in body.get('复用关系') or []:
        if not isinstance(relation, dict):
            continue
        for shot in relation.get('共用镜头') or []:
            if isinstance(shot, str) and shot:
                by_shot.setdefault(shot, []).append(relation)
    return by_shot


def _item_positions(item):
    positions = []
    frame = item.get('frame')
    for segment_id in item.get('segment_ids') or []:
        positions.append((segment_id, item.get('shot') or '', frame))
    return positions


def _request_index(requests):
    by_no, by_position = {}, {}
    for request in requests:
        number = request.get('image_no')
        if number:
            by_no.setdefault(number, request)
        for position in _item_positions(request):
            by_position.setdefault(position, request)
    return by_no, by_position


def _plan_item_request(item, by_no, by_position):
    if item.get('image_no') and item['image_no'] in by_no:
        return by_no[item['image_no']]
    for position in _item_positions(item):
        if position in by_position:
            return by_position[position]
    return None


def _plan_item_wait(item, waits):
    for wait in waits:
        segment_id = wait.get('segment_id')
        if segment_id and segment_id not in (item.get('segment_ids') or []):
            continue
        if not segment_id:
            continue
        number = wait.get('image_no')
        if number and item.get('image_no') and number != item['image_no']:
            continue
        shot = wait.get('shot') or ''
        if shot and shot != (item.get('shot') or ''):
            continue
        frame = wait.get('frame')
        if frame is not None and item.get('frame') is not None and frame != item['frame']:
            continue
        return wait
    return None


def _plan_item(plan_key, shot, frame, purpose, image_no, segment_ids, route, camera,
               status, missing, request_id):
    return {'plan_key': plan_key, 'shot': shot or '', 'frame': frame,
            'purpose': purpose or '', 'status': status,
            'status_label': PLAN_STATUS_LABELS.get(status, status),
            'segment_ids': list(segment_ids or []), 'image_no': image_no or '',
            'request_id': request_id or '', 'missing': [item for item in missing if item],
            'route': route if isinstance(route, dict) else None, 'camera': camera}


def plan_items(drama, db, episode_id):
    """按本集已采用规划表列出可定位的规划图位；只读，不写任何实体。

    规划表每行对应一个实际分镜镜号，行内「图片记录」或「待生成素材」按图号展开为
    多个图位。图位按镜号与当前生成段对齐；对不上生成段的图位保留并写清原因，绝不
    硬挂到第一镜。同名图号去重，正式需求、复用关系、等待事项只用于回填状态。
    """
    adoption = image_adoption(drama, db, episode_id)
    plan = adoption['plan']
    if plan is None:
        return []
    body = _plan_body(plan)
    if not body:
        return []
    segments = adoption['segments']
    order = {segment['id']: index for index, segment in enumerate(segments)}
    segments_by_shot = {}
    adopted_positions = set()
    route_by_shot = {}
    for segment in segments:
        for coverage in segment.get('shot_coverage') or []:
            shot = coverage.get('shot')
            if shot:
                segments_by_shot.setdefault(shot, []).append(segment['id'])
        for route in segment.get('shot_routes') or []:
            if isinstance(route, dict) and route.get('shot'):
                route_by_shot.setdefault(route['shot'], route)
        for frame in segment.get('keyframes') or []:
            if frame.get('current'):
                adopted_positions.add((segment['id'], frame.get('shot') or '',
                                       frame.get('frame') or 1))
    requests = image_request_view(drama, db, episode_id)
    by_no, by_position = _request_index(requests)
    # 等待事项按集查询：已放行轮次的等待 + 已采用规划上记录的交稿等待，只保留仍未解决的。
    project_id = _episode_entity(db, episode_id).parent
    waits = [*_released_waits(db, project_id, episode_id), *_handoff_waits(plan)]
    waits = [wait for wait in waits
             if _wait_open(wait, by_no, by_position, adopted_positions)]
    reuse_by_shot = _reuse_by_shot(body)
    for item in (plan.data.get('handoff_reused') or []):
        if isinstance(item, dict) and item.get('shot'):
            reuse_by_shot.setdefault(item['shot'], []).append(item)
    items, seen_keys = [], set()

    def plan_key_for(number, shot, frame, index):
        if number:
            return f'{shot}:{number}' if shot else str(number)
        base = shot or f'行{index + 1}'
        return f'{base}:{frame}' if frame is not None else base

    def build(plan_key, shot, frame, purpose, image_no, route, camera, stored_status):
        segment_ids = list(dict.fromkeys(segments_by_shot.get(shot, []))) if shot else []
        status, missing, request_id = 'to_prepare', [], ''
        if not segment_ids:
            missing.append('规划镜号未对应当前生成段，无法定位到时间轴位置')
            return _plan_item(plan_key, shot, frame, purpose, image_no, [], route, camera,
                              'to_supply', missing, '')
        candidate = _plan_item(plan_key, shot, frame, purpose, image_no, segment_ids, route, camera,
                               'to_prepare', [], '')
        request = _plan_item_request(candidate, by_no, by_position)
        if request is not None:
            request_id = request.get('request_id') or ''
            status = PLAN_REQUEST_STATUS.get(request.get('status'), 'to_generate')
            missing = list(dict.fromkeys(item.get('reason') for item in request.get('missing') or []
                                         if item.get('reason')))
            return _plan_item(plan_key, shot, frame, purpose, image_no, segment_ids, route, camera,
                              status, missing, request_id)
        wait = _plan_item_wait(candidate, waits)
        if wait is not None:
            return _plan_item(plan_key, shot, frame, purpose, image_no, segment_ids, route, camera,
                              'to_supply', [wait.get('reason') or '必需画面尚未齐备'], '')
        if shot and shot in reuse_by_shot:
            return _plan_item(plan_key, shot, frame, purpose, image_no, segment_ids, route, camera,
                              'reused', [], '')
        if any(position in adopted_positions for position in _item_positions(candidate)):
            return _plan_item(plan_key, shot, frame, purpose, image_no, segment_ids, route, camera,
                              'adopted', [], '')
        stored = PLAN_STORED_STATUS.get(str(stored_status or ''))
        if stored in ('adopted', 'generated'):
            return _plan_item(plan_key, shot, frame, purpose, image_no, segment_ids, route, camera,
                              'to_supply',
                              ['规划表标记为已完成或已生成，但当前镜帧没有正式需求或已采用图，'
                               '请核对后重新登记'], '')
        if stored == 'generating':
            return _plan_item(plan_key, shot, frame, purpose, image_no, segment_ids, route, camera,
                              'to_supply',
                              ['规划表标记为生成中，但当前没有对应正式需求，请核对'], '')
        if stored == 'to_supply':
            return _plan_item(plan_key, shot, frame, purpose, image_no, segment_ids, route, camera,
                              'to_supply', ['规划表标记为待回判，请核对参考图与路线'], '')
        return _plan_item(plan_key, shot, frame, purpose, image_no, segment_ids, route, camera,
                          'to_prepare', [], '')

    for row_index, row in enumerate(body.get('本集素材规划表') or []):
        if not isinstance(row, dict):
            continue
        value = row.get('镜头', row.get('镜号'))
        match = PLAN_SHOT.match(str(value)) if isinstance(value, str) else None
        shot = match[1] if match else ''
        route = row.get('路线') if isinstance(row.get('路线'), dict) else route_by_shot.get(shot)
        camera = row.get('机位')
        row_frame = row.get('帧序') if type(row.get('帧序')) is int and row['帧序'] >= 1 else None
        purpose = row.get('用途') or row.get('素材用途') or ''
        records = row.get('图片记录')
        if isinstance(records, dict) and records:
            for image_no, material in records.items():
                material = material if isinstance(material, dict) else {}
                number = str(image_no).strip()
                if not number:
                    continue
                frame = (material.get('帧序') if type(material.get('帧序')) is int
                         and material['帧序'] >= 1 else row_frame or (1 if shot else None))
                key = (number, shot, frame)
                if key in seen_keys:
                    continue
                seen_keys.add(key)
                items.append(build(plan_key_for(number, shot, frame, row_index), shot, frame,
                                   material.get('用途') or purpose, number, route,
                                   material.get('机位') or camera, material.get('状态')))
            continue
        number = row.get('图号') or row.get('图片编号') or row.get('image_no')
        number = str(number).strip() if number else ''
        frame = row_frame or (1 if shot else None)
        key = (number, shot, frame)
        if number and key in seen_keys:
            continue
        if number:
            seen_keys.add(key)
        items.append(build(plan_key_for(number, shot, frame, row_index), shot, frame, purpose,
                           number, route, camera, row.get('状态') or row.get('图片状态')))

    for entry in body.get('待生成素材') or []:
        if not isinstance(entry, dict):
            continue
        number = entry.get('id') or entry.get('image_no')
        number = str(number).strip() if number else ''
        if not number:
            continue
        match = PLAN_SHOT.match(str(entry.get('镜号') or entry.get('镜头') or ''))
        shot = match[1] if match else ''
        frame = entry.get('帧序') if type(entry.get('帧序')) is int and entry['帧序'] >= 1 else (
            1 if shot else None)
        key = (number, shot, frame)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        items.append(build(plan_key_for(number, shot, frame, len(items)), shot, frame,
                           entry.get('用途'), number, route_by_shot.get(shot),
                           entry.get('机位'), entry.get('状态')))

    def sort_key(item):
        positions = _item_positions(item)
        first = positions[0] if positions else (None, '', None)
        return (order.get(first[0], len(order)), _shot_key(first[1]),
                first[2] if first[2] is not None else 0, item['plan_key'])

    return sorted(items, key=sort_key)


def _summary_reused(body, requests, plan=None):
    """复用来源分成两本账：规划复用关系与已复用成品各自独立统计，不能相加。

    返回 {'items': 合并视图, 'relations': [...], 'products': [...]}；relations 是规划表
    复用关系和已登记复用结论，products 是已经命中复用的正式需求。
    """
    relations, products = {}, {}

    def merge(target, asset_id, version, kind, shots):
        if not asset_id:
            return
        key = (asset_id, version, kind)
        entry = target.setdefault(key, {'asset_id': asset_id, 'version': version,
                                        'kind': kind, 'shots': []})
        for shot in shots:
            if shot and shot not in entry['shots']:
                entry['shots'].append(shot)

    for relation in body.get('复用关系') or []:
        if not isinstance(relation, dict):
            continue
        kind = '空景底图' if '空景' in str(relation.get('类型') or '') else '关键帧'
        merge(relations, relation.get('素材编号') or relation.get('asset_id'),
              relation.get('采用版本'), kind, relation.get('共用镜头') or [])
    for item in (plan.data.get('handoff_reused') if plan is not None else []) or []:
        if isinstance(item, dict):
            merge(relations, item.get('asset_id'), item.get('version'),
                  item.get('kind') or '关键帧', [item.get('shot') or ''])
    for request in requests:
        if not request.get('reuse_source') or request.get('status') != 'reused':
            continue
        source = request['reuse_source']
        kind = request.get('purpose') or '关键帧'
        if '空景' in kind:
            kind = '空景底图'
        merge(products, source.get('asset_id'), source.get('version'), kind,
              [request.get('shot') or ''])
    merged = {}
    for source in (relations, products):
        for key, item in source.items():
            entry = merged.setdefault(key, {'asset_id': item['asset_id'],
                                            'version': item['version'],
                                            'kind': item['kind'], 'shots': []})
            for shot in item['shots']:
                if shot not in entry['shots']:
                    entry['shots'].append(shot)

    def finish(source):
        items = list(source.values())
        for item in items:
            item['shots'] = sorted(item['shots'], key=_shot_key)
        return sorted(items, key=lambda item: (item['asset_id'], item['version'] or 0))

    items = list(merged.values())
    for item in items:
        item['shots'] = sorted(item['shots'], key=_shot_key)
    items.sort(key=lambda item: (item['asset_id'], item['version'] or 0))
    return {'items': items, 'relations': finish(relations), 'products': finish(products)}


def image_summary(drama, db, episode_id):
    """按集只读汇总规划占位、正式需求、复用与等待；不写任何实体。

    规划项、正式需求、复用关系和等待事项是四类独立实体，按各自口径计数，不能相加。
    无法定位到生成段的规划项单独列出并写明原因，不硬挂到第一镜。
    """
    adoption = image_adoption(drama, db, episode_id)
    requests = image_request_view(drama, db, episode_id)
    items = plan_items(drama, db, episode_id)
    located = [item for item in items if item['segment_ids']]
    unmatched = [{'plan_key': item['plan_key'], 'shot': item['shot'],
                  'reason': (item['missing'] or ['规划镜号未对应当前生成段'])[0]}
                 for item in items if not item['segment_ids']]
    matched_requests = {item['request_id'] for item in located if item['request_id']}
    body = _plan_body(adoption['plan'])
    project_id = _episode_entity(db, episode_id).parent
    adopted_positions = []
    for item in located:
        if item['status'] in ('adopted', 'generated'):
            adopted_positions.extend(_item_positions(item))
    waits = _waiting_items([*_released_waits(db, project_id, episode_id),
                            *_handoff_waits(adoption['plan'])],
                           adoption['segments'], requests, adopted_positions)
    reuse = _summary_reused(body, requests, adoption['plan'])
    counts = {
        'positions': len(located) + len([item for item in requests
                                         if item['request_id'] not in matched_requests]),
        'planned': len(located),
        'registered': len(requests),
        'reuse_relations': len(reuse['relations']),
        'reused': len(reuse['products']),
        'waiting': len(waits),
        'ready': len([item for item in requests if item.get('selectable')]),
    }
    return {'project_id': project_id, 'episode_id': episode_id,
            'adopted': {'storyboard': adoption['storyboard_adoption'],
                        'image_plan': adoption['image_plan_adoption']},
            'counts': counts,
            'count_note': '规划、正式需求、复用关系与已复用成品按各自实体统计，不能相加；'
                          '复用关系数是规划/登记结论，不等于已复用成品数',
            'plan_items': located, 'unmatched': unmatched,
            'waiting_items': waits, 'reused_items': reuse['items']}
