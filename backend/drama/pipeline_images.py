"""Record adopted images, affected routes and material-plan rows."""

import base64
import json
import re

from sqlalchemy import select

from ..database import Entity
from .pipeline_camera import attach_camera_image, camera_history, invalidate_camera_image
from .service import DramaError, now_iso

CAMERA_FIELDS = ('profile_id', 'state_id', 'camera_id')
PLAN_KIND = 'image_plan'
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
