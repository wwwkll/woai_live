"""Keep the scene camera and image references alongside the asset profile."""

from sqlalchemy import select

from ..database import Entity
from .pipeline_world import nonempty_text
from .service import ASSET_PROFILE_KIND, DramaError

CAMERA_DEFINITION = ('state_id', 'position', 'view', 'direction', 'angle_group')
# 用户明确打回或返修中的关键帧不可复用；其余状态（含待确认）按有图即可用处理。
FRAME_REWORK_STATES = ('changes_requested', 'in_progress')


def camera_profile(db, project_id, profile_id):
    row = db.scalar(select(Entity).where(Entity.id == profile_id).with_for_update()) if profile_id else None
    if (not row or row.kind != ASSET_PROFILE_KIND or row.parent != project_id or row.status != 'active'
            or row.data.get('abstract') or row.data.get('type') not in ('场地', '场景')):
        raise DramaError('INVALID_ARGUMENT', '机位须关联本项目的有效场地档案')
    return row


def save_camera_plan(drama, db, project_id, records):
    if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
        raise DramaError('INVALID_ARGUMENT', '机位档案须逐条登记')
    references = []
    for item in records:
        fields = ('camera_id', 'profile_id', *CAMERA_DEFINITION)
        if any(not nonempty_text(item.get(key)) for key in fields):
            raise DramaError('INVALID_ARGUMENT', '机位须填写场地、采用状态、编号、位置、视角、朝向与角度组')
        row = camera_profile(db, project_id, item['profile_id'])
        valid_states = {state['id'] for state in row.data.get('states', {}).values()}
        if item['state_id'] not in valid_states:
            raise DramaError('INVALID_ARGUMENT', '机位采用的场地状态不存在')
        cameras = dict(row.data.get('cameras') or {})
        key = item['camera_id']
        definition = {field: item[field] for field in ('camera_id', *CAMERA_DEFINITION)}
        existing = cameras.get(key)
        if existing and (existing.get('status') == '已失效' or any(existing.get(field) != value for field, value in definition.items())):
            raise DramaError('CONFLICT', '同一机位编号的场地状态或观察方向发生变化，请用对应的新机位', 409)
        if not existing:
            cameras[key] = {**definition, 'status': '待出图', 'images': []}
            drama.db.change(row, {**row.data, 'cameras': cameras})
        reference = {'profile_id': row.id, 'camera_id': key, 'state_id': item['state_id']}
        if reference not in references:
            references.append(reference)
    return references


def maintain_camera(drama, db, project_id, payload, *, retire=False):
    from .pipeline_images import flag_camera_routes

    if 'camera_position' in payload:
        payload = {**payload, 'position': payload['camera_position']}
    row = camera_profile(db, project_id, payload.get('profile_id'))
    drama._check_version(row, payload)
    key = payload.get('camera_id')
    if not nonempty_text(key):
        raise DramaError('INVALID_ARGUMENT', '请填写机位编号')
    cameras = dict(row.data.get('cameras') or {})
    original = cameras.get(key)
    if not original:
        if retire:
            raise DramaError('NOT_FOUND', '机位未登记', 404)
        save_camera_plan(drama, db, project_id, [payload])
        return row.data['cameras'][key]
    if original['status'] == '已失效':
        if retire:
            return original
        raise DramaError('CONFLICT', '已失效机位保留历史，请为新机位使用新编号', 409)
    definition = {field: payload.get(field, original[field]) for field in CAMERA_DEFINITION}
    if not all(nonempty_text(value) for value in definition.values()) or definition['state_id'] != original['state_id']:
        raise DramaError('INVALID_ARGUMENT', '机位修改须保留原场地状态并填写完整相机资料')
    if not retire and all(original[key] == value for key, value in definition.items()):
        return original
    reason = payload.get('invalid_reason') or ('' if retire else '机位已调整')
    if not nonempty_text(reason):
        raise DramaError('INVALID_ARGUMENT', '请填写机位失效原因')
    pictures = [{**image, 'status': '已失效', 'invalid_reason': reason}
                if image.get('status') != '已失效' else image for image in original.get('images', [])]
    result = {**original, **definition, 'status': '已失效' if retire else '待出图',
              'images': pictures, 'invalid_reason': reason}
    cameras[key] = result
    drama.db.change(row, {**row.data, 'cameras': cameras})
    flag_camera_routes(drama, db, project_id, {'profile_id': row.id, 'camera_id': key}, reason)
    return result


def maintain_camera_image(drama, db, project_id, payload, *, retire=False):
    from .pipeline_images import flag_camera_routes, flag_image_routes

    row = camera_profile(db, project_id, payload.get('profile_id'))
    drama._check_version(row, payload)
    key = payload.get('camera_id')
    camera = row.data.get('cameras', {}).get(key) if isinstance(key, str) else None
    if not camera or camera['status'] == '已失效':
        raise DramaError('NOT_FOUND', '没有有效的对应机位', 404)
    purpose = payload.get('image_kind')
    if purpose not in ('空景底图', '白模截图', '深度图', '关键帧'):
        raise DramaError('INVALID_ARGUMENT', '请填写机位图片用途')
    asset_id = payload.get('asset_id')
    camera_ref = {'profile_id': row.id, 'camera_id': key, 'state_id': camera['state_id']}
    if not retire:
        if (payload.get('image_source') is not None and not isinstance(payload['image_source'], dict)
                or payload.get('description') is not None and not nonempty_text(payload['description'])):
            raise DramaError('INVALID_ARGUMENT', '机位图片须填写有效的来源和画面描述')
        image = drama._keyframe_asset(db, asset_id, project_id)
        was_active = any(record['asset_id'] == asset_id and record['kind'] == purpose
                         and record['media_key'] == image['media_key'] and record['status'] == '已出图'
                         for record in camera.get('images', []))
        attach_camera_image(drama, db, project_id, camera_ref, {'image': image, 'purpose': purpose,
                            'job_id': None, 'prompt': payload.get('prompt'), 'description': payload.get('description'),
                            'source': payload.get('image_source')})
        if purpose == '空景底图' and not was_active:
            flag_image_routes(drama, db, project_id, db.get(Entity, asset_id), camera=camera_ref)
        return row.data['cameras'][key]
    reason = payload.get('invalid_reason')
    if not nonempty_text(reason):
        raise DramaError('INVALID_ARGUMENT', '请填写机位图片失效原因')
    records = camera['images']
    matches = [image for image in records if image['asset_id'] == asset_id and image['kind'] == purpose
               and image['status'] != '已失效']
    if not matches:
        if any(image['asset_id'] == asset_id and image['kind'] == purpose for image in records):
            return camera
        raise DramaError('NOT_FOUND', '机位当前没有这张采用图片', 404)
    images = [{**image, 'status': '已失效', 'invalid_reason': reason} if image in matches else image for image in records]
    result = {**camera, 'images': images, 'status': '已出图' if any(item['status'] == '已出图' for item in images) else '待出图'}
    drama.db.change(row, {**row.data, 'cameras': {**row.data['cameras'], key: result}})
    flag_camera_routes(drama, db, project_id, {'profile_id': row.id, 'camera_id': key}, reason)
    return result


def camera_history(db, profiles):
    history = []
    for profile in profiles:
        for camera_id, camera in profile.get('cameras', {}).items():
            if camera.get('status') == '已失效':
                continue
            for image in camera.get('images', []):
                if image.get('kind') not in ('空景底图', '关键帧') or image.get('status') != '已出图':
                    continue
                asset = db.get(Entity, image['asset_id'])
                if not asset or asset.kind != 'drama_asset' or asset.status != 'active' or asset.data.get('media_key') != image['media_key']:
                    continue
                source = None
                if image['kind'] == '关键帧':
                    for use in image.get('used_by', []):
                        segment = db.get(Entity, use['segment_id'])
                        if not segment or segment.status == 'deleted':
                            continue
                        # 默认生效口径：当前帧有图即可复位用，只有用户打回或返修中的帧排除。
                        source = next((frame for frame in segment.data.get('keyframes', []) if
                            frame['current'] and (frame.get('status') or '') not in FRAME_REWORK_STATES
                            and frame['shot'] == use['shot']
                            and frame['frame'] == use['frame'] and frame['image']['media_key'] == image['media_key']
                            and all(reference_is_current(db, ref) for ref in
                                    [*frame.get('references', []), *frame.get('source_references', [])])), None)
                        if source:
                            break
                    if not source:
                        continue
                history.append({**image, 'version': asset.version, 'profile_id': profile['profile_id'],
                                'state_id': camera['state_id'], 'camera_id': camera_id,
                                'angle_group': camera['angle_group'], 'direction': camera['direction'],
                                'source_frame': source})
    return history


def reference_is_current(db, reference):
    asset = db.get(Entity, reference['asset_id'])
    return (asset is not None and asset.kind == 'drama_asset' and asset.status == 'active'
            and asset.data.get('media_key') == reference.get('media_key'))


def attach_camera_image(drama, db, project_id, camera_ref, generated, frame=None, *, uses=None):
    row = camera_profile(db, project_id, camera_ref['profile_id'])
    cameras = dict(row.data.get('cameras') or {})
    key = camera_ref['camera_id']
    camera = cameras.get(key)
    if not camera or camera.get('state_id') != camera_ref['state_id'] or camera.get('status') == '已失效':
        raise DramaError('CONFLICT', '机位及其采用状态已变化，成品交付暂停', 409)
    image = generated['image']
    refs = list(camera.get('images') or [])
    uses = uses or ([{'segment_id': frame['segment_id'], 'shot': frame['shot'], 'frame': frame['frame']}] if frame else [])
    kind = '关键帧' if frame else generated.get('purpose')
    if kind not in ('空景底图', '白模截图', '深度图', '关键帧'):
        raise DramaError('INVALID_ARGUMENT', '机位图片须登记实际用途')
    index = next((i for i, item in enumerate(refs) if item['asset_id'] == image['asset_id']
                  and item['media_key'] == image['media_key'] and item.get('kind') == kind), None)
    if index is not None:
        item = refs[index]
        if item['status'] == '已失效':
            raise DramaError('CONFLICT', '该图在本机位已失效，请登记适用的新图', 409)
        used = item.get('used_by', [])
        refs[index] = {**item, 'used_by': [*used, *(use for use in uses if use not in used)]}
        if generated.get('description') is not None:
            refs[index]['description'] = generated['description']
        if generated.get('source') is not None:
            refs[index]['source'] = generated['source']
    else:
        if kind == '空景底图':
            for other in cameras.values():
                if other['state_id'] == camera['state_id'] and other['angle_group'] == camera['angle_group']:
                    if any(item['kind'] == kind and item['status'] != '已失效'
                           and (item['asset_id'], item['media_key']) != (image['asset_id'], image['media_key'])
                           for item in other.get('images', [])):
                        raise DramaError('CONFLICT', '同一角度组已有空景底图，请先核对复用关系', 409)
        refs.append({**image, 'kind': kind, 'status': '已出图', 'used_by': uses,
                     'description': generated.get('description'),
                     'source': generated.get('source') or {'job_id': generated['job_id'], 'prompt': generated['prompt']}})
    cameras[key] = {**camera, 'status': '已出图', 'images': refs}
    drama.db.change(row, {**row.data, 'cameras': cameras})


def invalidate_camera_image(drama, db, project_id, asset_id, previous_key):
    for profile in alive_profiles(drama, db, project_id):
        cameras = dict(profile.data.get('cameras') or {})
        changed = False
        for key, camera in cameras.items():
            images = camera.get('images', [])
            matches = [image for image in images if image['asset_id'] == asset_id and image['media_key'] == previous_key
                       and image.get('status') != '已失效']
            if not matches:
                continue
            changed = True
            revised = [{**image, 'status': '已失效', 'invalid_reason': '素材版本已更新'} if image in matches else image for image in images]
            status = camera['status']
            if status != '已失效' and not any(image['status'] == '已出图' for image in revised):
                status = '待出图'
            cameras[key] = {**camera, 'images': revised, 'status': status}
        if changed:
            drama.db.change(profile, {**profile.data, 'cameras': cameras})


def alive_profiles(drama, db, project_id):
    return [row for row in drama.db.list(db, ASSET_PROFILE_KIND, project_id)
            if row.status == 'active' and row.data.get('cameras')]
