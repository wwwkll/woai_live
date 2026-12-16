"""Freeze production inputs and publish the configured downstream work."""

import json
import re

from sqlalchemy import select

from ..database import Entity
from .pipeline_camera import attach_camera_image, camera_history, save_camera_plan
from . import adoption
from .pipeline_images import (camera_view, flag_image_routes, image_batch_delivery, publish_reused_images,
                              request_plan_fields, update_image_plan)
from .pipeline_materials import adopted_source
from .pipeline_world import current_document, nonempty_text, revision
from .service import ASSET_PROFILE_KIND, DramaError, alive, now_iso, raise_issues

IMAGE_CHECKS = ('路线与可用资产', '底图来源与复用', '参考图与用途', '白模颜色与人物', '主角完整入画',
                '朝向与方位', '入画人数', '道具与持物', '可见面与机位高度', '文字与白模冲突')
IMAGE_ROUTE_CATEGORIES = {'A', 'B', 'C', 'D', 'E', 'F', 'G', 'G2', 'H'}
IMAGE_NUMBERS = {character: index for index, character in enumerate('一二三四五六七八', 1)}
IMAGE_PREPARATION_FIELDS = ('segment_ids', 'document_id', 'image_no', 'shot', 'frame', 'gen_prompt', 'gen_mode',
                            'negative_prompt', 'source_prompt', 'references', 'main_image', 'depends_on',
                            'white_model_capture_id', 'image_workflow_id', 'image_width', 'image_height')


def invalid(message):
    raise DramaError('INVALID_ARGUMENT', message)


def storyboard_basis_missing(director, request):
    """转分镜附带的导演稿编号和修订只用于校对采用版本，返回需要用户核对的实际差异。"""
    missing = []
    offered = request.get('director_document_id')
    if offered and offered != director.id:
        missing.append('提供的导演稿与本集物理世界整理放行采用的导演稿不一致，请核对采用版本；'
                       '如确需改用新导演稿，请先重做物理世界整理并重新放行')
    expected = request.get('revision')
    current = revision(director)['revision']
    if expected is not None and expected != current:
        missing.append('导演稿修订已变化：放行采用修订 %s，本次请求为修订 %s；'
                       '请核对采用版本后重新预览' % (current, expected))
    return missing


def structured(body):
    match = re.fullmatch(r'\s*(?:#[^\n]*\n\s*)?```json\s*\n([\s\S]+)\n```\s*', body)
    try:
        return json.loads(match[1] if match else body)
    except ValueError:
        return None


def director_parts(director):
    parts = structured(director)
    if isinstance(parts, dict) and parts.get('结构版本') == '导演设计v1':
        scenes = parts.get('一_逐段连续拍法')
        if not isinstance(scenes, list):
            return []
        return [{'正式导演设计': {**parts, '一_逐段连续拍法': [scene]}}
                for scene in scenes]
    return parts


def director_units(director):
    parts = director_parts(director)
    if not isinstance(parts, list):
        return []
    return [[unit['单元编号'] for scene in part['正式导演设计']['一_逐段连续拍法']
             for unit in scene['设计单元'] if isinstance(unit.get('单元编号'), str)]
            for part in parts if isinstance(part, dict) and isinstance(part.get('正式导演设计'), dict)
            and isinstance(part['正式导演设计'].get('一_逐段连续拍法'), list)]


def storyboard_scope(inputs, scope=None):
    """旧轮次也从开工时固定的导演稿提取场段，不能按当前最新稿或单元尾号猜测。"""
    result = dict(scope) if scope else {'units': inputs.get('units') or [], 'whole_episode': True}
    if not isinstance(inputs.get('director'), str):
        return result
    parts = director_parts(inputs['director'])
    if not isinstance(parts, list):
        return result
    locations, sources = [], {}
    for index, part in enumerate(parts):
        design = part.get('正式导演设计') if isinstance(part, dict) else None
        if not isinstance(design, dict) or not isinstance(design.get('一_逐段连续拍法'), list):
            continue
        for scene in design['一_逐段连续拍法']:
            if not isinstance(scene, dict) or not isinstance(scene.get('设计单元'), list):
                continue
            segment = scene.get('场段')
            if not nonempty_text(segment):
                continue
            for unit in scene.get('设计单元') or []:
                number = unit.get('单元编号') if isinstance(unit, dict) else None
                if not nonempty_text(number):
                    continue
                sources.setdefault(number, set()).add(segment)
                if result.get('whole_episode') or index == result.get('batch'):
                    locations.append({'场段': segment, '单元编号': number})
    if locations:
        result['segment_units'] = locations
        result['ambiguous_units'] = sorted(no for no, seen in sources.items() if len(seen) > 1)
    return result


def _storyboard_coverage(flat, scope):
    refs = [shot['导演场段或单元原编号'] for _, shot in flat]
    required = scope.get('segment_units') or []
    if not required:
        missing = [unit for unit in scope.get('units') or []
                   if not any(re.search(re.escape(unit) + r'(?!\d)', text) for text in refs)]
    else:
        # “场01-段01-单元02，承单元01末态”只覆盖段01的单元02；
        # 不能因后半句提到单元01，就让段02两个同名单元一起通过。
        def compact(text):
            return re.sub(r'[\s:：/·_—–－-]+', '', text)
        labels = [compact(text) for text in refs]
        ambiguous = set(scope.get('ambiguous_units') or [])
        missing = []
        for item in required:
            segment, unit = item['场段'], item['单元编号']
            name = compact(unit)
            full = compact(segment) + name
            prefixes = [full] if unit in ambiguous else [full, name]
            if not any(re.search(re.escape(prefix) + r'(?!\d)', label)
                       for prefix in prefixes for label in labels):
                missing.append(f'{segment}-{unit}')
    if missing:
        invalid('尚未覆盖导演设计单元：' + '、'.join(missing)
                + '。请核对当前派发的场段和单元原编号；不同场段的同名单元不能互相替代')


def source_ranges(lines, first, count):
    if not lines:
        invalid('采用原文没有可分批的正文')
    count = min(count, len(lines))
    ranges, offset = [], 0
    remaining = sum(len(line) + 1 for line in lines)
    for left in range(count, 0, -1):
        start, size = offset, 0
        limit = len(lines) - left + 1
        while offset < limit and (left == 1 or size < remaining / left or offset == start):
            size += len(lines[offset]) + 1
            offset += 1
        ranges.append({'start': first + start, 'end': first + offset - 1})
        remaining -= size
    return ranges


def confirmed_inputs(drama, db, episode_id, project_id, segment_id, adopted):
    frames, missing = keyframe_readiness(drama, db, episode_id, project_id, segment_id, adopted)
    return frames if not missing else []


def keyframe_readiness(drama, db, episode_id, project_id, segment_id, adopted):
    """本段可用的当前关键帧：图片已上传/生成即生效，只有用户明确打回或返修中的帧排除。

    取消关键帧人工确认后不再要求 status == 'confirmed'；仍保留“段首帧”与规划等待校验。
    """
    segment = db.get(Entity, segment_id)
    storyboard = db.get(Entity, adopted['document_id'])
    if not segment or segment.status == 'deleted' or segment.parent != episode_id:
        return [], ['生成段不属于本集或已移除']
    if not storyboard or storyboard.status == 'deleted' or revision(storyboard) != adopted:
        return [], ['采用分镜已变化，请核对本段采用版本']
    shots = dict.fromkeys(item['shot'] for item in (segment.data.get('shot_coverage') or []))
    coverage = {shot: index for index, shot in enumerate(shots)}
    frames = [frame for frame in drama.list_keyframes(db, episode_id, project_id)
              if frame['segment_id'] == segment_id and frame['current']]
    usable = [frame for frame in frames if adoption.keyframe_usable(frame)
              and frame.get('adopted_storyboard', adopted) == adopted]
    ordered = sorted(usable, key=lambda frame: (bool(frame['shot']), coverage.get(frame['shot'], len(coverage)),
                                                frame['shot'], frame['frame']))
    missing = []
    for frame in frames:
        if frame in usable:
            continue
        if adoption.keyframe_status(frame):
            missing.append(f"{frame['shot'] or '段级格图'}第 {frame['frame']} 帧已被用户打回，待返修")
        elif not adoption.keyframe_usable(frame):
            missing.append(f"{frame['shot'] or '段级格图'}第 {frame['frame']} 帧缺少可用图片")
    if not ordered:
        missing.append('先在分镜台交付本段段首关键帧或包含段首镜头的格图')
    elif coverage:
        opening = ordered[0]
        first_shot = next(iter(coverage))
        grid = opening.get('grid') or {}
        if (opening['frame'] != 1 or (opening['shot'] != first_shot and
                (opening['shot'] or not any(cell['shot'] == first_shot for cell in grid.get('cells', []))))):
            missing.append(f'{first_shot} 的段首关键帧或格图尚未交付')
    missing.extend(planned_frame_waits(db, project_id, episode_id, segment, adopted, ordered))
    return ordered, list(dict.fromkeys(missing))


def planned_frame_waits(db, project_id, episode_id, segment, adopted, frames):
    runs = list(db.scalars(select(Entity).where(
        Entity.kind == 'drama_pipeline_run', Entity.parent == project_id, Entity.status == 'released',
        Entity.data['production_stage'].as_string() == 'image_prepare',
        Entity.data['request']['episode_id'].as_string() == episode_id,
        Entity.data['adopted']['document_id'].as_string() == adopted['document_id'],
        Entity.data['adopted']['revision'].as_integer() == adopted['revision'],
    )))
    selected_plan = segment.data.get('pipeline_image_plan')
    if selected_plan:
        runs = [run for run in runs if run.data['inputs'].get('image_plan_adopted') == selected_plan]
    ancestors = {key for run in runs for key in run.data['inputs'].get('preparation_ancestors', [])}
    confirmed = {(frame['shot'], frame['frame']): frame for frame in frames}
    shots = {entry['shot'] for entry in segment.data.get('shot_coverage', [])}
    needed, missing = {}, []
    for run in runs:
        if run.id in ancestors:
            continue
        documents = run.data['documents']
        for key in documents.get('image_requests', []):
            request = db.get(Entity, key)
            if request and request.status not in ('deleted', 'ignored'):
                item = request.data
                if segment.id in (item.get('segment_ids') or []) and (item.get('shot') or item.get('frame') is not None):
                    needed[(item.get('shot') or '', item.get('frame') or 1)] = item.get('pipeline_grid')
        scopes = {item['id'] for item in run.data['inputs'].get('segments', [])}
        for waiting in documents.get('waiting', []):
            if isinstance(waiting, dict) and waiting.get('segment_id'):
                if waiting['segment_id'] != segment.id:
                    continue
                shot, frame = waiting.get('shot'), waiting.get('frame')
                if (shot is not None or frame is not None) and (shot or '', frame or 1) in confirmed:
                    continue
                missing.append(f"{shot or waiting.get('scope') or '本段'}：{waiting.get('reason') or waiting.get('need') or '必需画面尚未齐备'}")
            elif segment.id in scopes:
                reason = str(waiting)
                named = set(re.findall(r'(?<![a-zA-Z0-9])S\d+(?!\d)', reason))
                if not named or named & shots:
                    missing.append(reason)
    split_shots = {entry['shot'] for entry in segment.data.get('shot_coverage', [])
                   if entry.get('start', 0) or entry.get('end') != entry.get('source_duration', entry.get('end'))}
    for route in segment.data.get('shot_routes') or []:
        count = route.get('frame_count', 1)
        shot = route['shot']
        if count > 1 and shot not in split_shots:
            first_missing = next((number for number in range(1, min(count, len(confirmed) + 1) + 1)
                                  if (shot, number) not in confirmed), None)
            if first_missing:
                needed.setdefault((shot, first_missing), None)
    for (shot, frame), grid in needed.items():
        actual = confirmed.get((shot, frame))
        if not actual or (grid and grid_cells(grid) != grid_cells(actual.get('grid') or {})):
            missing.append(f"{shot or '段级格图'}第 {frame} 帧尚未交付并确认")
    return missing


def grid_cells(grid):
    return {(cell['row'], cell['column'], cell['shot']) for cell in grid.get('cells', [])}


def asset_inputs(drama, db, project_id):
    return [{key: asset.get(key) for key in ('id', 'version', 'type', 'name', 'desc', 'media_key', 'mime', 'image_no')}
            for asset in drama.list_assets(db, project_id) if asset.get('media_key')]


def scene_profile_inputs(drama, db, project_id):
    profiles = []
    for row in drama.db.list(db, ASSET_PROFILE_KIND, project_id):
        if row.status == 'active' and not row.data.get('abstract') and row.data.get('type') in ('场地', '场景'):
            profiles.append({'profile_id': row.id, 'name': row.data['name'],
                             'states': row.data.get('states', {}), 'cameras': row.data.get('cameras', {})})
    return profiles


def white_capture_inputs(drama, db, segments, adopted, assets):
    segment_ids = {segment['id'] for segment in segments}
    media_keys = {item['id']: item['media_key'] for item in assets}
    captures = []
    for scene_id in sorted({segment['scene_id'] for segment in segments if segment.get('scene_id')}):
        for item in drama.white_model_library(db, scene_id)['captures']:
            image = item['image']
            if (item['segment_id'] not in segment_ids or item['storyboard_id'] != adopted['document_id']
                    or item['storyboard_revision'] != adopted['revision']
                    or media_keys.get(image['asset_id']) != image['media_key']):
                continue
            scope = {'scene_id': scene_id, 'segment_ids': [item['segment_id']], 'shot': item['shot'], 'frame': item['frame']}
            reference = {**image, 'white_model_capture_id': item['id']}
            try:
                records = drama.require_white_model_capture(db, scope, [reference], required=True)
            except DramaError as error:
                if error.code != 'WHITE_MODEL_CHECK_REQUIRED':
                    raise
                continue
            captures.extend({**record, 'scene_id': scene_id} for record in records if record['source_chain'])
    return captures


def prepared_requests(db, run_id, conversation, project_id, episode_id):
    run = db.get(Entity, run_id) if run_id else None
    if (not run or run.kind != 'drama_pipeline_run' or run.status != 'released' or run.parent != project_id
            or run.data.get('conversation') != conversation or run.data.get('production_stage') != 'image_prepare'
            or run.data['request']['episode_id'] != episode_id):
        invalid('请提供当前对话中已通过生图提示词审核的工作流')
    rows = [db.get(Entity, request_id) for request_id in run.data['documents']['image_requests']]
    if any(not row or row.kind != 'drama_asset_request' or row.status == 'deleted' for row in rows):
        raise DramaError('CONFLICT', '已审核生图需求发生变更，请复核现有版本', 409)
    owners = {run_id, *run.data.get('inputs', {}).get('preparation_ancestors', [])}
    if any(row.data.get('pipeline_image_run_id') not in owners or row.data.get('gen_prompt') != row.data.get('pipeline_prompt')
           for row in rows):
        raise DramaError('CONFLICT', '生图提示词已修改，请按采用版本开工', 409)
    if any(not row.data.get('pipeline_preflight') for row in rows):
        raise DramaError('CONFLICT', '已有生图需求须补齐三项生成前交付后重新开工', 409)
    return run, rows


def generated_candidates(db, requests, request_ids=None):
    images, waiting = [], []
    for request in requests:
        if request_ids is not None and request.id not in request_ids:
            continue
        data = request.data
        if data.get('pipeline_reused'):
            continue
        formal = bool(data.get('shot')) or data.get('frame') is not None
        if not formal and not data.get('pipeline_camera'):
            continue
        job = db.get(Entity, data.get('generation_job_id')) if data.get('generation_job_id') else None
        asset = db.get(Entity, data.get('candidate_asset_id')) if data.get('candidate_asset_id') else None
        if (not job or job.kind != 'drama_job' or job.status != 'completed' or not asset or
                not asset.data.get('media_key') or asset.data['media_key'] != data.get('candidate_media_key')):
            waiting.append(f"{data.get('image_no') or request.id} 尚未取得实际生成成品")
            continue
        image = {'asset_id': asset.id, 'media_key': asset.data['media_key'], 'mime': asset.data.get('mime')}
        images.append({'request_id': request.id, 'image': image, 'job_id': job.id,
                       'references': job.data.get('references') or [], 'prompt': data.get('gen_prompt'),
                       'segment_id': (data.get('segment_ids') or [None])[0], 'shot': data.get('shot') or '',
                       'frame': data.get('frame') or 1, 'grid': data.get('pipeline_grid'), 'formal': formal,
                       'purpose': data.get('asset_purpose'),
                       'camera': data.get('pipeline_camera')})
    return images, waiting


def image_review_candidates(db, data, project_id):
    inputs = data['inputs']
    _, requests = prepared_requests(db, inputs['image_preparation_run_id'], data['conversation'],
                                    project_id, data['request']['episode_id'])
    selected = set(data.get('image_remaining', [item['request_id'] for item in inputs['images']]))
    return generated_candidates(db, requests, selected)


def production_inputs(mcp, db, project, episode, stage, request, definition, plan, conversation):
    drama = mcp.drama
    project_id, episode_id = project.id, episode.id
    if stage == 'script':
        starting = mcp.prepare_workflow(db, {**request, 'document_id': request.get('source_document_id')}, definition)
        if starting['missing']:
            return {'missing': starting['missing']}
        adopted = starting['adopted']
        content = mcp.sources.read_range(db, adopted['document_id'], adopted['start'], adopted['end'], adopted['revision'])
        lines = content['content'].split('\n')
        return {'adopted': adopted, 'source': content, 'ranges': source_ranges(lines, adopted['start'], plan['batches'])}
    if stage == 'storyboard':
        director, world = drama.require_physical_world_release(db, episode_id)
        # 显式转分镜时附带的导演稿编号和修订只用于校对放行采用的版本，不改变开工阶段。
        missing = storyboard_basis_missing(director, request)
        if missing:
            return {'missing': missing}
        units = director_units(director.data['draft'])
        flat = [value for part in units for value in part]
        granularity = (request.get('write_granularity')
                       or (definition.get('dispatch') or {}).get('storyboard') or 'per_scene')
        if granularity == 'whole_episode' and flat:
            # 整集一次写：单个任务覆盖全部导演单元，仍保留 units 供覆盖校验。
            ranges = [{'batch': 0, 'units': flat, 'whole_episode': True}]
        else:
            ranges = [{'batch': i, 'units': items} for i, items in enumerate(units)] or [None]
        script_id = (director.data.get('adopted_script') or {}).get('document_id')
        return {'adopted': revision(director), 'world_adopted': revision(world), 'director': director.data['draft'],
                'source_adopted': adopted_source(db.get(Entity, script_id)) if script_id else None,
                'world': world.data['draft'], 'units': flat, 'ranges': ranges}
    if not request.get('storyboard_document_id'):
        return {'missing': ['请选择本集采用分镜稿']}
    storyboard = drama._production_document(db, episode_id, request['storyboard_document_id'], 'storyboard')
    director, world = drama.require_physical_world_release(db, episode_id)
    if storyboard.data.get('adopted_world', revision(world)) != revision(world):
        return {'missing': ['采用分镜稿与当前物理世界整理结果版本不配套']}
    adopted, assets = revision(storyboard), asset_inputs(drama, db, project_id)
    script_id = (director.data.get('adopted_script') or {}).get('document_id')
    common = {'adopted': adopted, 'world_adopted': revision(world), 'storyboard': storyboard.data['draft'],
              'world': world.data['draft'], 'available_assets': assets, 'ranges': [None],
              'source_adopted': adopted_source(db.get(Entity, script_id)) if script_id else None}
    if stage == 'image_plan':
        profile = request.get('workflow_profile_id') or ''
        if not profile:
            profiles = alive(drama.db.list(db, 'drama_workflow_profile'))
            if len(profiles) == 1:
                profile = profiles[0].id
        try:
            maximum = drama.segment_max_seconds(db, profile, required=True)
        except DramaError as exc:
            return {'missing': [exc.message]}
        profiles = scene_profile_inputs(drama, db, project_id)
        common.update(workflow_profile_id=profile, max_seconds=maximum,
                      existing_segments=drama.list_segments(db, episode_id),
                      existing_scenes=drama.list_scenes(db, episode_id),
                      scene_profiles=profiles, historical_images=camera_history(db, profiles))
        return common
    segment_id = request.get('segment_id')
    if stage == 'image_prepare':
        plan_doc = db.get(Entity, request.get('image_plan_document_id')) if request.get('image_plan_document_id') else None
        if (not plan_doc or plan_doc.kind != 'drama_document' or plan_doc.status == 'deleted'
                or plan_doc.data.get('episode_id') != episode_id or plan_doc.data.get('adopted_storyboard') != adopted
                or plan_doc.data.get('pipeline_stage') != 'image_plan'):
            return {'missing': ['先提交与采用分镜稿同版的本集素材规划表']}
        segments = [item for item in drama.list_segments(db, episode_id) if not segment_id or item['id'] == segment_id]
        if not segments:
            return {'missing': ['本次生图范围内没有可用生成段']}
        profiles = scene_profile_inputs(drama, db, project_id)
        from .image_workflow import image_workflow_choices
        common.update(image_plan=plan_doc.data['draft'], image_plan_adopted=revision(plan_doc),
                      image_workflows=image_workflow_choices(drama.list_image_workflows(db)),
                      segments=segments, cameras=plan_doc.data.get('cameras', []), director=director.data['draft'],
                      scene_profiles=profiles, historical_images=camera_history(db, profiles),
                      white_model_captures=white_capture_inputs(drama, db, segments, adopted, assets))
        return common
    if stage == 'image_review':
        run, requests = prepared_requests(db, request.get('image_preparation_run_id'), conversation, project_id, episode_id)
        if run.data['adopted'] != adopted:
            return {'missing': ['生图需求采用的分镜稿已变化']}
        selected = request.get('image_request_id')
        images, waiting = generated_candidates(db, requests, {selected} if selected else None)
        reused = run.data['documents'].get('reused_keyframes', []) if not selected else []
        if not images and not reused:
            return {'missing': waiting or ['没有已生成的正式关键帧可以审核']}
        if not selected:
            waiting.extend(f"{item.get('scope', '本批')}：{item.get('reason') or item.get('need') or '缺少素材'}"
                           if isinstance(item, dict) else str(item) for item in run.data['documents'].get('waiting', []))
        common.update(images=images, image_author=run.data['agents']['production'],
                      image_preparation_run_id=run.id, reused_keyframes=reused, batch_waiting=waiting)
        return common
    if not segment_id:
        return {'missing': ['请选择待写视频提示词的生成段']}
    segment = db.get(Entity, segment_id)
    if not segment or segment.kind != 'drama_segment' or segment.status == 'deleted' or segment.parent != episode_id:
        invalid('生成段不属于本集或已移除')
    frames, missing = keyframe_readiness(drama, db, episode_id, project_id, segment_id, adopted)
    if missing:
        return {'missing': missing}
    common.update(segment={'id': segment.id, 'version': segment.version, **segment.data},
                  confirmed_keyframes=frames, first_picture=frames[0]['image']['asset_id'])
    return common


def written(value, label):
    if not nonempty_text(value):
        invalid(f'请交{label}')
    return value


def image_checklist(item):
    checklist = item.get('生成前检查表')
    if not isinstance(checklist, dict):
        invalid('请交生成前检查表')
    for name in IMAGE_CHECKS:
        check = checklist.get(name)
        if not isinstance(check, dict) or check.get('result') not in ('passed', 'not_applicable'):
            invalid(f'生成前检查表「{name}」须完成检查；缺项或存在冲突时登记等待')
        written(check.get('evidence'), f'生成前检查表「{name}」的实际依据')
    route = item.get('路线记录')
    if (not isinstance(route, dict) or not isinstance(route.get('category'), str)
            or route['category'] not in IMAGE_ROUTE_CATEGORIES):
        invalid('请交采用实际场景档位和适用路线的路线记录')
    for key, label in (('world_tier', '场景档位'), ('skill', '适用 Skill'), ('reason', '路线判定依据')):
        written(route.get(key), f'路线记录中的{label}')


def image_binding_shape(item):
    refs = item.get('references', [])
    table = item.get('图号绑定表')
    if not isinstance(table, list) or len(table) > 8 or any(not isinstance(row, dict) for row in table):
        invalid('请交逐张图号绑定表；未使用参考图时交空列表')
    if item.get('main_image') and refs:
        invalid('主参考图片编号和逐张参考图只允许选择一种')
    if len(table) != (len(refs) if refs else int(bool(item.get('main_image')))):
        invalid('图号绑定表与实际传入参考图数量不同')
    for index, row in enumerate(table, 1):
        if any(type(row.get(key)) is not int or row[key] != index for key in ('number', 'order')):
            invalid('图号与实际传入顺序须从 1 开始逐张对应')
        if type(row.get('version')) is not int or row['version'] < 1:
            invalid('图号绑定表须填写参考图的实际采用版本')
        written(row.get('asset_id'), '图号绑定表的系统素材编号')
        written(row.get('purpose'), '图号绑定表的参考用途')
    mode = item.get('gen_mode')
    if mode not in ('text_to_image', 'image_to_image', 'reference_to_image') or bool(table) != (mode != 'text_to_image'):
        invalid('生图形式与实际采用参考图不一致')
    prompt = written(item.get('gen_prompt'), '生图提示词')
    mentions = re.findall(r'(?<!构)(?<!制)图\s*([0-9]+|[一二三四五六七八])', prompt)
    numbers = {int(value) if value.isascii() else IMAGE_NUMBERS[value] for value in mentions}
    if numbers != set(range(1, len(table) + 1)):
        invalid('生图提示词中的图号与图号绑定表不一致')


def production_batch(stage, result, scope):
    if stage == 'script':
        written(result.get('script'), '本批剧本正文')
        if type(result.get('start')) is not int or result.get('start') != scope['start'] or type(result.get('end')) is not int or not (
                result['start'] <= result['end'] <= scope['end']):
            invalid('正文消耗须从本批起始行开始，结束位置须在本批范围内')
        if type(result.get('episode_complete')) is not bool or (not result['episode_complete'] and result['end'] != scope['end']):
            invalid('请声明本集是否结束，尚未结束的批次必须覆盖到批尾')
        if isinstance(result.get('handoff'), str) and result['handoff'].strip():
            result = {**result, 'handoff': {'结束状态与后续接续': result['handoff'].strip()}}
        if not isinstance(result.get('handoff'), dict):
            invalid('请交结束状态与后续接续')
    elif stage == 'storyboard':
        flat = storyboard_shots(result)
        if scope:
            _storyboard_coverage(flat, scope)
    elif stage == 'image_plan':
        for field in ('本集素材规划表', '复用关系', '待生成素材', '生成段'):
            if not isinstance(result.get(field), list):
                invalid(f'请交{field}列表，空项用空列表')
        if not result['本集素材规划表'] or not result['生成段']:
            invalid('素材规划表和生成段须覆盖实际分镜')
    elif stage == 'image_prepare':
        if not isinstance(result.get('requests'), list) or not isinstance(result.get('waiting'), list):
            invalid('请分别交可登记的生图需求和等待资料的事项')
        reused = result.get('reused', [])
        if not isinstance(reused, list) or any(not isinstance(item, dict) or item.get('kind') not in ('关键帧', '空景底图')
                or not nonempty_text(item.get('asset_id')) or type(item.get('version')) is not int or item['version'] < 1
                or not nonempty_text(item.get('reason')) or ('image_no' in item and not nonempty_text(item['image_no'])) for item in reused):
            invalid('复用须填写图片用途、素材编号、采用版本和核对依据')
        if not result['requests'] and not result['waiting'] and not reused:
            invalid('没有可登记的生图需求时，请交具体等待事项')
        if any(not isinstance(item, dict) or not isinstance(item.get('references', []), list)
               or any(not isinstance(ref, dict) for ref in item.get('references', [])) for item in result['requests']):
            invalid('生图需求须按逐项对象填写')
        # 逐张图号绑定表、生成前检查表、路线记录、生图形式与提示词图号由备图交稿校验器
        # （image_handoff.validate_submission）一次性给出逐图号问题清单，这里不再硬拒绝。
    elif stage == 'image_review':
        if any(not isinstance(result.get(key), list) for key in ('approved', 'waiting')):
            invalid('请分别列出可交用户确认的生图需求以及尚需返修的图片')
    elif stage == 'adopted_review':
        written(result.get('body'), '原作者自检后的完整正文')
    else:
        written(result.get('prompt'), '本段视频提示词正文')
        if not isinstance(result.get('slots'), dict) or not isinstance(result.get('refs'), list):
            invalid('请按实际采用素材填写槽位和引用列表')
    return result


def objects(value, name, *, empty=False):
    if not isinstance(value, list) or (not value and not empty) or any(not isinstance(item, dict) for item in value):
        invalid(f'请按分镜交付结构填写{name}')
    return value


def seconds(value):
    if type(value) is int and value > 0:
        return value
    match = re.fullmatch(r'\s*([1-9]\d*)\s*秒(?:[，,、（(\s].*)?', str(value))
    if not match:
        invalid('镜头须填写一个明确的整数采用秒数')
    return int(match[1])


HANDOFF_KEYS = {'类别', '事项或实际编号', '状态', '影响场镜组及受限步骤', '下一步及验收证据'}


def storyboard_shots(result, *, batch_origins=None):
    if not isinstance(result.get('首部'), dict):
        invalid('请交分镜首部的采用资料与执行条件')
    pairs, seen, group_origins = [], {}, {}
    previous_origin = ''
    for scene in objects(result.get('场'), '场'):
        scene_number = written(scene.get('场号'), '场号')
        for position, group in enumerate(objects(scene.get('组'), '组')):
            group_number = written(group.get('组号'), '组号').strip()
            key = (scene_number.strip(), group_number)
            batch = batch_origins[scene['场号']][position] if batch_origins is not None else None
            origin = f'第{batch}批' if batch is not None else '当前稿'
            if key in group_origins:
                invalid(f'分批交付的同场组号重复：{scene_number} 的 {group_number} '
                        f'同时出现在{group_origins[key]}和{origin}，请保留每组唯一编号')
            group_origins[key] = origin
            for shot in objects(group.get('镜'), '镜'):
                no = written(shot.get('镜号'), '镜号')
                if not re.fullmatch(r'S\d{2,}', no) or no in seen or (pairs and int(no[1:]) <= int(pairs[-1][1]['镜号'][1:])):
                    previous = pairs[-1][1]['镜号'] if pairs else '无'
                    duplicate = f'，与{seen[no]}重复' if no in seen else ''
                    invalid(f'镜号须全稿唯一并按顺序排列，目前检查到 {no}（{origin}）{duplicate}，'
                            f'前一镜为 {previous}（{previous_origin or "无"}）')
                seen[no] = previous_origin = origin
                seconds(shot.get('采用秒数'))
                for key in ('导演场段或单元原编号', '画面摄影', '镜内过程'):
                    written(shot.get(key), key)
                pairs.append((scene_number, shot))
    for row in objects(result.get('二_制作交接'), '制作交接', empty=True):
        if set(row) != HANDOFF_KEYS or any(not isinstance(value, str) for value in row.values()):
            invalid('制作交接须保持五个约定字段')
    return pairs


def storyboard_locations(draft):
    return [{'场号': scene['场号'], '组': [{'组号': group['组号'], '镜号': [shot['镜号'] for shot in group['镜']]}
                                          for group in scene['组']]} for scene in draft['场']]


# ---------------------------------------------------------------- 正式稿完整性
# 上传、原作者自检和项目写入三处共用同一份完整性口径：必交章节、场段/单元编号、
# 关联资料和修改范围。字数变化只作辅助判断，不单独决定能否入库。
STAGE_REQUIRED_SECTIONS = {
    'script': ('剧本正文', '结束状态与后续接续'),
    'storyboard': ('首部', '场', '二_制作交接'),
    'director_design': ('一_逐段连续拍法', '设计单元'),
    'director_analysis': ('导演分析稿',),
}
# 删改达到以下任一口径又没说明修改范围时，先展示差异等作者确认，不直接写入。
LARGE_DELETE_CHARS = 0.5
LARGE_DELETE_UNITS = 3


def delivery_sections(body):
    """正稿的必交章节：markdown 标题行。"""
    return [match.group(1).strip() for match in
            re.finditer(r'^#{1,6}\s*(.+)$', body or '', re.M)]


def delivery_structured(dtype, body):
    """把结构化正稿解析成对象；分镜稿、导演设计按 JSON 结构交付。"""
    if dtype == 'storyboard':
        draft = structured(body)
        if not isinstance(draft, dict):
            raise DramaError('DELIVERY_INCOMPLETE',
                             '分镜稿须交包含首部、场和二_制作交接的结构化正文，不能用摘要代替',
                             400, field='file_path', reason='缺少必交结构')
        return draft
    if dtype == 'director_design':
        parts = structured(body)
        if isinstance(parts, (dict, list)):
            return parts
    return None


def delivery_units(dtype, body):
    """正稿的可核对单元：分镜镜号、导演单元编号或场段、剧本章节与场次。"""
    if dtype == 'storyboard':
        draft = delivery_structured(dtype, body)
        units = []
        for scene in draft.get('场') if isinstance(draft.get('场'), list) else []:
            scene_number = scene.get('场号') if isinstance(scene, dict) else None
            for group in scene.get('组') if isinstance(scene, dict) and isinstance(scene.get('组'), list) else []:
                if not isinstance(group, dict):
                    continue
                group_number = group.get('组号')
                for shot in group.get('镜') if isinstance(group.get('镜'), list) else []:
                    number = shot.get('镜号') if isinstance(shot, dict) else None
                    units.append({'kind': 'shot', 'no': number,
                                  'scene': scene_number, 'group': group_number})
        handoff = draft.get('二_制作交接')
        for index, item in enumerate(handoff if isinstance(handoff, list) else [], 1):
            units.append({'kind': 'handoff', 'no': str(index)})
        return units
    if dtype == 'director_design':
        parts = director_parts(body)
        units = []
        for part in parts if isinstance(parts, list) else []:
            design = part.get('正式导演设计') if isinstance(part, dict) else None
            scenes = design.get('一_逐段连续拍法') if isinstance(design, dict) else None
            for scene in scenes if isinstance(scenes, list) else []:
                if not isinstance(scene, dict):
                    continue
                segment = scene.get('场段') or ''
                for unit in scene.get('设计单元') if isinstance(scene.get('设计单元'), list) else []:
                    number = unit.get('单元编号') if isinstance(unit, dict) else None
                    units.append({'kind': 'unit', 'no': number, 'scene': segment})
        return units
    units = []
    for match in re.finditer(r'第\s*([0-9一二三四五六七八九十百]+)\s*场', body or ''):
        units.append({'kind': 'scene', 'no': '第%s场' % match.group(1)})
    for match in re.finditer(r'(?<![A-Za-z0-9])S(\d{2,})(?!\d)', body or ''):
        units.append({'kind': 'shot', 'no': 'S' + match.group(1)})
    return units


def delivery_related(body):
    """正稿声明过的关联资料编号，用于核对整篇替换是否漏掉关联。"""
    found = []
    for match in re.finditer(r'["“]?(?:关联资料|关联分析稿|采用资料|参考)["”]?\s*[:：]\s*([^\n,，;；]+)', body or ''):
        found.append(match.group(1).strip())
    return list(dict.fromkeys(found))


def delivery_unit_label(unit):
    if unit.get('kind') == 'handoff':
        return '制作交接第 %s 项' % unit.get('no')
    return str(unit.get('no') or '')


def delivery_integrity(dtype, body, *, previous=None, reason='', confirm=False,
                       strict_structure=True):
    """四阶段正式稿完整性检查；返回结构摘要，缺结构或未说明删改时抛错。

    - strict_structure 为真时缺必交章节或场段/单元编号直接退回（DELIVERY_INCOMPLETE）；
      采用评审自检回执复用既有采用稿正文，结构由采用稿自身保证，此时只做删改差异保护；
    - 整篇替换删掉单元或大幅缩短又没说明修改范围时，先返回差异等确认
      （DELIVERY_DIFF_CONFIRM），确认后带 reason 或 confirm 再写入；
    - 字数变化只作辅助，不单独决定退回。
    """
    dtype = str(dtype or '')
    text = body or ''
    if not text.strip():
        raise DramaError('DELIVERY_INCOMPLETE', '正稿正文不能为空，不能用摘要或占位代替',
                         400, field='file_path', reason='正文为空')
    sections = delivery_sections(text)
    required = STAGE_REQUIRED_SECTIONS.get(dtype, ())
    missing = [name for name in required if name not in sections and name not in text]
    structured_body = delivery_structured(dtype, text) if dtype in ('storyboard', 'director_design') else None
    if dtype == 'storyboard':
        # 分镜稿必须能按场/组/镜和制作交接定位；结构不成立时直接退回。
        try:
            storyboard_shots(structured_body)
        except DramaError as exc:
            if strict_structure:
                raise DramaError('DELIVERY_INCOMPLETE',
                                 '分镜稿缺少必交结构：' + exc.message, 400,
                                 field='file_path', reason=exc.message) from None
    units = delivery_units(dtype, text)
    if required and not units and not structured_body and dtype != 'director_analysis':
        missing.append('场段或单元编号')
    if missing and strict_structure:
        raise DramaError('DELIVERY_INCOMPLETE',
                         '正式稿缺少必交结构：' + '、'.join(missing),
                         400, field='file_path', reason='缺少必交结构',
                         extra={'missing': missing, 'dtype': dtype,
                                'required_sections': list(required)})
    result = {'dtype': dtype, 'sections': sections, 'units': [delivery_unit_label(unit) for unit in units],
              'unit_count': len(units), 'chars': len(text),
              'related': delivery_related(text), 'mode': 'create'}
    if missing:
        result['missing'] = missing
    if previous is None or not str(previous).strip():
        return result
    previous_text = str(previous)
    previous_units = delivery_units(dtype, previous_text)
    previous_labels = {delivery_unit_label(unit) for unit in previous_units}
    current_labels = {delivery_unit_label(unit) for unit in units}
    removed = sorted(previous_labels - current_labels)
    added = sorted(current_labels - previous_labels)
    previous_sections = set(delivery_sections(previous_text))
    removed_sections = sorted(previous_sections - set(sections))
    char_delta = len(text) - len(previous_text)
    diff = {'previous_chars': len(previous_text), 'chars': len(text), 'char_delta': char_delta,
            'removed_units': removed, 'added_units': added,
            'removed_sections': removed_sections, 'reason': reason}
    large = (len(removed) >= LARGE_DELETE_UNITS
             or (bool(previous_text) and len(text) < len(previous_text) * LARGE_DELETE_CHARS)
             or (bool(removed_sections) and not reason))
    if large and not reason and not confirm:
        raise DramaError('DELIVERY_DIFF_CONFIRM',
                         '本次整篇替换删改了原稿内容（删除 %d 处单元、%d 个章节），请说明修改范围并确认后再写入'
                         % (len(removed), len(removed_sections)), 409,
                         field='change_reason',
                         reason='删改范围未说明，先确认差异',
                         extra={'retryable': True, 'diff': diff})
    result.update({'mode': 'replace', 'diff': diff,
                   'confirmed': bool(reason or confirm), 'reason': reason})
    return result


def storyboard_edits(draft, edits):
    if not isinstance(edits, dict):
        invalid('分镜返修请按实际编号填写字段修订')
    targets = {'首部': (['首部'], draft['首部'])}
    for scene_index, scene in enumerate(draft['场']):
        scene_path = ['场', scene_index]
        targets[scene['场号']] = (scene_path, scene)
        for group_index, group in enumerate(scene['组']):
            group_path = [*scene_path, '组', group_index]
            group_key = group['组号']
            if group_key in targets:
                targets[group_key] = None
            else:
                targets[group_key] = (group_path, group)
            for shot_index, shot in enumerate(group['镜']):
                targets[shot['镜号']] = ([*group_path, '镜', shot_index], shot)
    for index, item in enumerate(draft['二_制作交接']):
        targets[f'交接{index}'] = (['二_制作交接', index], item)
    changes = []
    for target, fields in edits.items():
        match = targets.get(target)
        if match is None and not isinstance(fields, dict):
            qualified = re.fullmatch(r'([GS]\d{2,})([^\d].+)', target)
            if qualified and targets.get(qualified[1]):
                match, fields = targets[qualified[1]], {qualified[2]: fields}
        if match is None or not isinstance(fields, dict):
            invalid(f'分镜修订位置 {target} 在采用稿中不存在或不唯一')
        path, node = match
        for field, value in fields.items():
            if field not in node or field in {'场号', '组号', '镜号', '组', '镜'}:
                invalid(f'分镜修订位置 {target} 没有可直接更新的字段 {field}')
            changes.append({'batch': 1, 'path': [*path, field], 'value': value})
    return changes


def merge_storyboard(batches, *, batch_numbers=None):
    scenes, handoff, origins = {}, [], {}
    for index, batch in enumerate(batches):
        batch_number = batch_numbers[index] if batch_numbers is not None else index + 1
        for scene in batch['场']:
            number = scene['场号']
            scenes.setdefault(number, {**scene, '组': []})['组'].extend(scene['组'])
            origins.setdefault(number, []).extend([batch_number] * len(scene['组']))
        for item in batch['二_制作交接']:
            if item not in handoff:
                handoff.append(item)
    final = {**batches[0], '场': list(scenes.values()), '二_制作交接': handoff}
    storyboard_shots(final, batch_origins=origins)
    return final


def source_script(candidate, ranges):
    batches = objects(candidate, '剧本批次')
    if len(batches) > len(ranges):
        invalid('剧本批次超出已派发的原文范围')
    for index, batch in enumerate(batches):
        production_batch('script', batch, ranges[index])
        if batch['episode_complete'] and index != len(batches) - 1:
            invalid('本集结束后的原文应交给下一集')
    if not batches[-1]['episode_complete']:
        invalid('本集尚未结束，请提供可完成本集的连续原文范围')
    return '\n\n'.join(batch['script'].strip() for batch in batches), batches[-1]['end']


def save_stage_document(drama, db, row, title, dtype, body, fields):
    episode_id = row.data['request']['episode_id']
    # 工作流派工产出走平台结构化候选：正文由本模块按批拼接，必交结构由上游校验负责，
    # 这里只做删改差异保护，保留原文、修订关系和修改依据；整篇上传替换才做必交结构硬校验。
    integrity = delivery_integrity(dtype, body, strict_structure=False)
    doc = drama.create_document(db, {'project_id': row.parent, 'episode_id': episode_id,
                                     'type': dtype, 'title': title, 'draft': body})
    record = db.get(Entity, doc['id'])
    drama.db.change(record, {**record.data, **fields, 'pipeline_run_id': row.id,
                             'delivery_integrity': integrity})
    return {'id': record.id, 'revision': record.data['revision'],
            'delivery_integrity': integrity}


def document_body(title, candidate):
    return f'# {title}\n\n```json\n{json.dumps(candidate, ensure_ascii=False, indent=2)}\n```\n'


def generation_plan(drama, db, row, data, candidate):
    plan = objects(candidate['生成段'], '生成段')
    storyboard = structured(data['inputs']['storyboard'])
    if not isinstance(storyboard, dict):
        invalid('采用分镜稿需具备可定位镜号及采用秒数的结构')
    pairs = storyboard_shots(storyboard)
    source = {shot['镜号']: (scene, seconds(shot['采用秒数']), shot) for scene, shot in pairs}
    planned, routes = [], {}
    for item in objects(candidate['本集素材规划表'], '本集素材规划表'):
        value = item.get('镜头', item.get('镜号'))
        match = re.match(r'\s*(S\d+)(?!\d)', value) if isinstance(value, str) else None
        if not match:
            invalid('本集素材规划表每行须对应一个实际分镜镜号')
        planned.append(match[1])
        route = item.get('路线')
        if route is not None:
            if not isinstance(route, dict):
                invalid(f'{match[1]} 的路线须填写类别、技能及依据')
            routes[match[1]] = {**route, 'shot': match[1]}
        elif str(item.get('档位', '')).lstrip().startswith('一档'):
            invalid(f'{match[1]} 采用白模时须给出实际路线及对应技能')
    if planned != list(source):
        invalid('本集素材规划表须依次包含全部采用镜头，每镜一行')
    episode_id = data['request']['episode_id']
    existing = drama.list_segments(db, episode_id)
    prepared, shot_sequence = [], []
    for entry in plan:
        duration = entry.get('duration')
        if type(duration) is not int or not 1 <= duration <= data['inputs']['max_seconds']:
            invalid('生成段时长须符合采用的视频工作流')
        coverage = drama._shot_coverage(entry.get('shot_coverage'), duration)
        scene = entry.get('scene')
        for item in coverage:
            shot = item['shot']
            if shot not in source or source[shot][0] != scene:
                invalid('生成段须关联同场的真实分镜镜号')
            item['source_duration'] = source[shot][1]
            if not shot_sequence or shot_sequence[-1] != shot:
                shot_sequence.append(shot)
        prepared.append({'scene': scene, 'scene_id': scene, 'duration': duration, 'shot_coverage': coverage,
                         'workflow_profile_id': data['inputs']['workflow_profile_id'],
                         'shot_routes': [routes[shot] for shot in dict.fromkeys(item['shot'] for item in coverage)
                                         if shot in routes]})
    drama.validate_shot_sequence(prepared, complete=True)
    if shot_sequence != list(source):
        invalid('生成段须按分镜顺序完整覆盖各镜头')
    if existing:
        scene_ids = {f"场{scene['no']:02d}": scene['id'] for scene in drama.list_scenes(db, episode_id)}
        current = [(p['duration'], p.get('shot_coverage'), p.get('scene_id')) for p in existing]
        planned_segments = [(p['duration'], p['shot_coverage'], scene_ids.get(p['scene'])) for p in prepared]
        if current != planned_segments:
            raise DramaError('CONFLICT', '已有生成段与本集素材规划不一致，请沿用实际生成段的内容和顺序', 409)
        for original, proposed in zip(existing, prepared):
            if proposed['shot_routes']:
                segment = db.get(Entity, original['id'])
                adopted_routes = drama._shot_image_routes(proposed['shot_routes'], proposed['shot_coverage'])
                drama.db.change(segment, {**segment.data, 'shot_routes': adopted_routes})
        return [segment['id'] for segment in existing]
    current_scenes = {f"场{scene['no']:02d}": scene['id'] for scene in drama.list_scenes(db, episode_id)}
    created = []
    for segment in prepared:
        scene = segment.pop('scene')
        if scene not in current_scenes:
            if not re.fullmatch(r'场\d+', scene):
                invalid('新建的生成段须使用实际分镜场号')
            current_scenes[scene] = drama.create_scene(db, episode_id, {'no': int(scene[1:]), 'title': scene})['id']
        segment['scene_id'] = current_scenes[scene]
        segment['storyboard'] = '\n\n'.join(source[item['shot']][2]['镜内过程'] for item in segment['shot_coverage'])
        created.append(drama.create_segment(db, episode_id, segment)['id'])
    return created


def confirm_media(snapshot, actual):
    keys = ('id', 'shot', 'frame', 'image', 'grid')
    return [[frame.get(key) for key in keys] for frame in snapshot] == [
        [frame.get(key) for key in keys] for frame in actual]


def image_source_inputs(db, references, project_id):
    """Trace prior generation inputs from the exact files used as references."""
    keys = {(ref['asset_id'], ref.get('media_key')) for ref in references}
    sources = []
    for ref in references:
        asset = db.get(Entity, ref['asset_id'])
        job_id = asset.data.get('generation_job_id') if asset else None
        job = db.get(Entity, job_id) if job_id else None
        if (job is None or job.kind != 'drama_job' or job.status != 'completed'
                or job.parent != project_id or job.data.get('kind') != 'image'
                or not any((item.get('asset_id'), item.get('media_key')) ==
                           (ref['asset_id'], ref['media_key']) for item in job.data.get('results') or [])):
            continue
        captures = {item['image']['asset_id']: item['id'] for item in job.data.get('white_model') or []}
        for source in [*(job.data.get('references') or []), *(job.data.get('source_references') or [])]:
            key = (source['asset_id'], source.get('media_key'))
            if key not in keys:
                keys.add(key)
                sources.append({**source, 'white_model_capture_id':
                                source.get('white_model_capture_id') or captures.get(source['asset_id'], '')})
    return sources


def waiting_scope_matches(waiting, item):
    return all(waiting.get(key) in (None, '') or waiting[key] == item.get(key)
               for key in ('segment_id', 'shot', 'frame', 'image_no'))


def validate_image_preparation(mcp, db, data, candidate):
    """按备图交稿唯一口径复核，并冻结实际绑定的文件与白模证据。

    逐张图号绑定表、生成前检查表、路线记录、生图形式与提示词图号由 image_handoff
    校验器一次列全问题；未通过时按逐图号问题清单退回，通过后再冻结本次绑定快照。
    """
    from .image_handoff import resolve_aliases, validate_submission as validate_image_submission
    inputs, scope = data['inputs'], data['request']
    report = validate_image_submission(mcp, db, scope['episode_id'], candidate, run=data)
    if not report['ok']:
        raise_issues(report['issues'])
    normalized_workflows = {item['image_no']: item['image_workflow_id']
                            for item in report['normalized']['requests']}
    # 英文别名归一到中文口径，保留原名原值供回读核对；归一在内存副本上进行，不改原交稿。
    candidate, _alias_notes, _alias_conflicts = resolve_aliases(candidate)
    allowed_segments = {item['id'] for item in inputs['segments']}
    assets = {item['id']: item for item in inputs['available_assets']}
    captures = {item['id']: item for item in inputs.get('white_model_captures', [])}
    registered = inputs.get('registered_images', [])
    registered_numbers = {item['image_no'] for item in registered}
    registered_frames = {(item['segment_id'], item['shot'], item['frame']) for item in registered
                         if item['shot'] or item['frame'] is not None}
    registered_frames.update((item['segment_id'], item['shot'], item['frame'])
                             for item in inputs.get('prior_reused_keyframes', []))
    pending = inputs.get('pending_preparation', [])
    scoped = pending and all(isinstance(item, dict) and isinstance(item.get('segment_id'), str)
                             and item['segment_id'] in allowed_segments for item in pending)
    by_number, seen, readable = {}, set(), set()
    for item in candidate['requests']:
        number = written(item.get('image_no'), '实际生图需求的图片编号').strip()
        if number in seen:
            invalid('同一批生图需求的图片编号必须唯一')
        seen.add(number)
        segment_id = item.get('segment_id')
        if (not isinstance(segment_id, str) or segment_id not in allowed_segments
                or item.get('segment_ids') or item.get('type') == '声音'):
            invalid('请将生图需求绑定本集素材规划的具体生成段')
        segment = db.get(Entity, segment_id)
        if not segment or segment.kind != 'drama_segment' or segment.status == 'deleted':
            raise DramaError('CONFLICT', '素材规划的生成段已变化', 409)
        shot = item.get('shot') or ''
        frame = item.get('frame')
        if frame is None and shot:
            frame = 1
        coverage = segment.data.get('shot_coverage') or []
        if (shot and (not isinstance(shot, str) or shot not in {row['shot'] for row in coverage})
                or frame is not None and (type(frame) is not int or frame < 1)):
            invalid('请填写生成段覆盖的实际镜号及帧序')
        if not shot and frame is not None:
            mcp.drama._grid(item.get('grid'), coverage)
        if number in registered_numbers or (segment_id, shot, frame) in registered_frames:
            invalid('该图片或镜帧已有生图需求，补料续作只提交尚未登记的需求')
        if scoped and not any(waiting_scope_matches(waiting, {**item, 'image_no': number, 'shot': shot, 'frame': frame})
                              for waiting in pending):
            invalid('补料续作只能提交原等待范围内的生图需求')
        if item.get('asset_purpose') == '空景底图' and item.get('camera'):
            view = camera_view(db, item['camera'])
            if view and any((ref['profile_id'], ref['state_id'], ref['angle_group'], ref['direction']) == view
                            and ref['kind'] == '空景底图' for ref in inputs.get('historical_images', [])):
                invalid('本机位已有可复用的空景底图，请按实际版本复用')
        raw_references = item.get('references', [])
        legacy_main = item.get('main_image')
        binding_table = item.get('图号绑定表')
        binding_table = binding_table if isinstance(binding_table, list) else []
        if legacy_main:
            if not binding_table or not isinstance(binding_table[0], dict):
                raise DramaError('CONFLICT',
                                 '主参考缺少对应图号绑定行，请按逐张参考图重新交付', 409)
            raw_references = [{'asset_id': binding_table[0].get('asset_id'), 'purpose': '主参考',
                               'white_model_capture_id': item.get('white_model_capture_id')}]
        references, snapshots = [], []
        for ref, bound in zip(raw_references, binding_table):
            asset_id, dependency_id = ref.get('asset_id'), ref.get('request_id')
            if (bool(asset_id) == bool(dependency_id)
                    or any(value is not None and not isinstance(value, str) for value in (asset_id, dependency_id))):
                invalid('实际参考图须且只须填写素材编号或已完成的生图需求编号')
            if dependency_id:
                dependency = db.get(Entity, dependency_id)
                if (not dependency or dependency.kind != 'drama_asset_request' or dependency.status in ('deleted', 'ignored')
                        or dependency.data.get('project_id') != scope['project_id']):
                    invalid('参考图依赖不属于当前项目')
                asset_id = dependency.data.get('resolved_asset_id') or dependency.data.get('asset_id')
            asset = db.get(Entity, asset_id) if asset_id else None
            frozen = assets.get(asset_id)
            if (not asset or not frozen or asset.kind != 'drama_asset' or asset.status != 'active'
                    or asset.parent != scope['project_id'] or asset.version != bound['version'] or asset.version != frozen['version']
                    or asset.data.get('media_key') != frozen['media_key'] or not (asset.data.get('mime') or '').startswith('image/')):
                raise DramaError('CONFLICT', '图号绑定表所用图片缺失或采用版本已变化', 409)
            if (asset.id != bound['asset_id'] or ref.get('purpose') != bound['purpose']
                    or (legacy_main and asset.data.get('image_no') != legacy_main)):
                invalid('图号绑定表中的素材编号、用途或顺序与实际输入不一致')
            key = frozen['media_key']
            if key not in readable:
                try:
                    with mcp.service.store.get(key) as source:
                        if not source.read(1):
                            raise OSError('empty file')
                except OSError as exc:
                    raise DramaError('NOT_FOUND', '图号绑定表对应的采用图片文件缺失或为空', 404) from exc
                readable.add(key)
            capture_id = ref.get('white_model_capture_id') or ''
            if not isinstance(capture_id, str):
                invalid('请填写已登记的白模截图编号')
            snapshot = {**bound, 'media_key': frozen['media_key'], 'mime': frozen['mime']}
            references.append({'asset_id': asset.id, 'purpose': bound['purpose'], 'media_key': frozen['media_key'],
                               'white_model_capture_id': capture_id})
            snapshots.append(snapshot)
        view = {**item, 'shot': shot, 'frame': frame, 'segment_ids': [segment_id],
                'document_id': inputs['adopted']['document_id']}
        if view.get('white_model_capture_id') and not isinstance(view['white_model_capture_id'], str):
            invalid('请填写已登记的白模截图编号')
        route_record = item.get('路线记录') if isinstance(item.get('路线记录'), dict) else {}
        sources = image_source_inputs(db, references, scope['project_id'])
        new_route = route_record.get('category') if number in inputs.get('recheck_requests', {}) else None
        models = mcp.drama.check_image_handoff(db, view, segment, references, sources, route_override=new_route)[1]
        declared = {ref['white_model_capture_id'] for ref in references if ref['white_model_capture_id']}
        model_ids = {model['id'] for model in models}
        if not declared.issubset(model_ids) or model_ids - captures.keys():
            invalid('白模截图须为本镜帧及采用版本的已登记证据')
        if route_record.get('category') == 'A' and not models:
            invalid('白模出成片须填写本镜帧白模截图证据')
        by_number[number] = {'segment_id': segment_id, 'shot': shot, 'frame': frame,
                             'references': references, 'bindings': snapshots, 'captures': sorted(model_ids),
                             'image_workflow_id': normalized_workflows.get(number, '')}
    return by_number


def enforce_image_preflight(db, data, actual_references=None):
    if not data.get('pipeline_image_run_id'):
        delivery = data.get('image_delivery') or {}
        bindings = delivery.get('图号绑定表') or []
        if bindings and actual_references is not None:
            if len(bindings) != len(actual_references):
                raise DramaError('CONFLICT', '当前参考图数量与登记的图号绑定表不一致，请重新核对', 409)
            for binding, ref in zip(bindings, actual_references):
                asset = db.get(Entity, ref['asset_id'])
                if (not asset or asset.version != binding.get('version')
                        or any(ref.get(key) != binding.get(key) for key in ('asset_id', 'purpose'))):
                    raise DramaError('CONFLICT', '当前参考图的顺序、用途或版本与登记不一致，请重新核对', 409)
        return
    if data.get('pipeline_route_recheck'):
        raise DramaError('CONFLICT', '参考资料已更新，须对受影响镜帧重新判定路线后再生成', 409)
    approved = data.get('pipeline_preflight')
    if not approved or approved['request'] != {key: data.get(key) for key in IMAGE_PREPARATION_FIELDS}:
        raise DramaError('CONFLICT', '生图需求缺少完整的审核前交付，或审核后发生修改', 409)
    bindings = approved['图号绑定表']
    for item in bindings:
        asset = db.get(Entity, item['asset_id'])
        if (not asset or asset.kind != 'drama_asset' or asset.status != 'active' or asset.parent != data['project_id']
                or asset.version != item['version'] or asset.data.get('media_key') != item['media_key']):
            raise DramaError('CONFLICT', '图号绑定表对应的采用图片已变化，须更新交付后再生成', 409)
    fields = ('asset_id', 'media_key', 'purpose')
    if actual_references is not None and [[row.get(key) for key in fields] for row in actual_references] != [
            [row[key] for key in fields] for row in bindings]:
        raise DramaError('CONFLICT', '生成实际传入图组与审核确认的图号绑定表不一致', 409)
    return approved


def publish_production(mcp, db, row, data, candidate):
    drama = mcp.drama
    stage, inputs = data['production_stage'], data['inputs']
    episode_id = data['request']['episode_id']
    episode = db.scalar(select(Entity).where(Entity.id == episode_id).with_for_update())
    if not episode or episode.status == 'deleted' or episode.parent != row.parent:
        raise DramaError('SCOPE_MISMATCH', '工作流所属集已移除', 409)
    if stage == 'adopted_review':
        target = db.scalar(select(Entity).where(Entity.id == inputs['adopted']['document_id']).with_for_update()
                           .execution_options(populate_existing=True))
        field = inputs['body_field']
        if (not target or target.status == 'deleted' or target.data.get('revision') != inputs['adopted']['revision']
                or target.data.get(field) != inputs['original_body']):
            raise DramaError('CONFLICT', '审核对象已改版，请在原对话核对交接版本', 409)
        metadata = {}
        version = {'version': target.version, 'revision': target.data['revision']}
        if field == 'prompt':
            frames = confirmed_inputs(drama, db, episode_id, row.parent, target.parent, inputs['adopted_storyboard'])
            if not confirm_media(inputs['confirmed_keyframes'], frames):
                raise DramaError('CONFLICT', '采用关键帧已变化，请核对本轮采用资料', 409)
            opening = inputs['first_picture']
            if candidate['body'] != target.data[field] or (target.data.get('slots') or {}).get('ref_image_1') != opening:
                drama.update_prompt(db, target.id, {**version, 'prompt': candidate['body'], 'slots': {'ref_image_1': opening}})
            metadata = {'adopted_storyboard': inputs['adopted_storyboard'], 'confirmed_keyframes': frames, 'keyframe_updated': False}
        else:
            # 采用评审自检把修订后的正文写回采用稿：正文结构由采用稿自身保证，
            # 这里只做删改差异保护，避免把自检回执的简短正文误判成缺必交结构。
            dtype = str(target.data.get('type') or '')
            if dtype in STAGE_REQUIRED_SECTIONS:
                integrity = delivery_integrity(dtype, candidate['body'],
                                               previous=inputs.get('original_body'),
                                               reason='原作者自检修订',
                                               strict_structure=False)
                metadata['delivery_integrity'] = integrity
            if candidate['body'] != target.data[field]:
                drama.upload_document(db, target.id, version, candidate['body'])
        drama.db.change(target, {**target.data, **metadata, 'pipeline_run_id': row.id})
        return {'reviewed_work': {'id': target.id, 'revision': target.data['revision']}}
    if stage == 'script':
        source = mcp.sources._source(db, inputs['adopted']['document_id'])
        if not data.get('pinned_to') and revision(source)['revision'] != inputs['adopted']['revision']:
            raise DramaError('CONFLICT', '原文已更新，请按当前版本开工', 409)
        body, last = source_script(candidate, inputs['ranges'])
        last_handoff = candidate[-1]['handoff']
        if isinstance(last_handoff, str):
            last_handoff = {'结束状态与后续接续': last_handoff}
        handoff = '\n\n'.join(f'### {key}\n\n{value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}'
                               for key, value in last_handoff.items())
        doc = save_stage_document(drama, db, row, '改编剧本', 'script',
                                  f'# 改编剧本\n\n## 剧本正文\n\n{body}\n\n## 结束状态与后续接续\n\n{handoff}\n',
                                  {'adopted_source': {**inputs['adopted'], 'end': last}, 'source_next_start': last + 1,
                                   'episode_handoff': last_handoff})
        return {'script': doc}
    pinned = bool(data.get('pinned_to'))
    if not pinned:
        director, world = drama.require_physical_world_release(db, episode_id)
    if not pinned and revision(world) != inputs['world_adopted']:
        raise DramaError('CONFLICT', '物理世界整理的采用版本已更新，请重新开工', 409)
    if stage == 'storyboard':
        if not pinned and revision(director) != inputs['adopted']:
            raise DramaError('CONFLICT', '采用导演稿已更新，请重新开工', 409)
        production_batch(stage, candidate, storyboard_scope(inputs))
        fields = {'adopted_director': inputs['adopted'], 'adopted_world': inputs['world_adopted']}
        return {'storyboard': save_stage_document(drama, db, row, '分镜稿', 'storyboard',
                                                    document_body('分镜稿', candidate), fields)}
    if not pinned:
        current_document(drama, db, episode_id, inputs['adopted'], 'storyboard')
    else:
        drama._production_document(db, episode_id, inputs['adopted']['document_id'], 'storyboard')
    fields = {'adopted_storyboard': inputs['adopted'], 'adopted_world': inputs['world_adopted'], 'pipeline_stage': stage}
    if stage == 'image_plan':
        segments = generation_plan(drama, db, row, data, candidate)
        cameras = save_camera_plan(drama, db, row.parent, candidate.get('机位档案', []))
        doc = save_stage_document(drama, db, row, '本集素材规划表', 'handover',
                                  document_body('本集素材规划表', candidate), {**fields, 'cameras': cameras})
        for segment_id in segments:
            segment = db.get(Entity, segment_id)
            drama.db.change(segment, {**segment.data, 'pipeline_image_plan': {'document_id': doc['id'], 'revision': doc['revision']}})
        return {'image_plan': {**doc, 'segments': segments}}
    if stage == 'image_prepare':
        from .image_handoff import resolve_aliases
        # 英文别名先归一到中文口径再落库：交付字段、检查表与路线记录都按中文键读写。
        candidate, _alias_notes, _alias_conflicts = resolve_aliases(candidate)
        plan = current_document(drama, db, episode_id, inputs['image_plan_adopted'], 'handover')
        checked = validate_image_preparation(mcp, db, data, candidate)
        keyframe_reuses = [(item.get('segment_id'), item.get('shot'), item.get('frame', 1))
                           for item in candidate.get('reused', []) if item['kind'] == '关键帧']
        if any((item['segment_id'], item['shot'], item['frame']) in keyframe_reuses for item in checked.values()):
            invalid('同一镜帧须在复用和新生成之间选择一种方式')
        reused_frames = publish_reused_images(mcp, db, row.parent, inputs, candidate)
        for reused in candidate.get('reused', []):
            recheck = inputs.get('recheck_requests', {}).get(reused.get('image_no'))
            if recheck:
                request = db.get(Entity, recheck['id'])
                if (not request or request.status != 'pending'
                        or request.data.get('pipeline_route_recheck') != recheck['change']):
                    raise DramaError('CONFLICT', '待回判的生图需求已变化，请重新领取资料', 409)
                retained = {key: value for key, value in request.data.items() if key != 'pipeline_route_recheck'}
                drama.db.change(request, {**retained, 'pipeline_reused': True, 'resolved_asset_id': reused['asset_id']}, 'resolved')
        requests = [{**item, 'project_id': row.parent, 'document_id': inputs['adopted']['document_id'],
                     'image_workflow_id': checked[item['image_no'].strip()]['image_workflow_id'],
                     'status': 'pending'} for item in candidate['requests']]
        fresh = [item for item in requests if item['image_no'].strip() not in inputs.get('recheck_requests', {})]
        registered = (drama.create_asset_request(db, None, {'requests': fresh},
                                                verified_image_delivery=True)['requests'] if fresh else [])
        ids = {record['image_no']: record['id'] for record in registered}
        for item in requests:
            number = item['image_no'].strip()
            recheck = inputs.get('recheck_requests', {}).get(number)
            if recheck:
                previous_id = recheck['id']
                previous = db.get(Entity, previous_id)
                if (not previous or previous.status != 'pending'
                        or previous.data.get('pipeline_route_recheck') != recheck['change']):
                    raise DramaError('CONFLICT', '待回判的生图需求已变化，请重新领取资料', 409)
                fields = {key: value for key, value in item.items() if key in IMAGE_PREPARATION_FIELDS and key != 'segment_ids'}
                drama.update_asset_request(db, previous_id, fields, verified_image_delivery=True)
                ids[number] = previous_id
        for submitted in requests:
            number = submitted['image_no'].strip()
            request = db.get(Entity, ids[number])
            camera = submitted.get('camera')
            if camera and (camera not in inputs['cameras'] or not camera_view(db, camera)):
                invalid('生图需求引用的机位须已登记在同版本素材规划表')
            notes = checked[request.data['image_no']]
            preflight = {'request': {key: request.data.get(key) for key in IMAGE_PREPARATION_FIELDS},
                         '图号绑定表': notes['bindings'], '生成前检查表': submitted['生成前检查表'],
                         '路线记录': submitted['路线记录'], 'white_model_captures': notes['captures']}
            old_owner = request.data.get('pipeline_image_run_id')
            new_data = dict(request.data)
            new_data.pop('pipeline_route_recheck', None)
            if old_owner:
                new_data.update(generation_status='', generation_error='')
            drama.db.change(request, {**new_data, 'pipeline_image_run_id': old_owner or row.id, 'pipeline_preflight': preflight,
                                      'pipeline_image_plan_id': plan.id,
                                      'pipeline_grid': submitted.get('grid'), 'pipeline_camera': camera,
                                      'pipeline_prompt': request.data['gen_prompt']})
            route = preflight['路线记录']
            item = request_plan_fields(request)
            item.update(route=route, bindings=notes['bindings'], checked_at=now_iso() if old_owner else None)
            if old_owner and item['shot']:
                segment = db.get(Entity, notes['segment_id'])
                previous = segment.data.get('shot_routes', [])
                current_route = next((entry for entry in previous if entry['shot'] == item['shot']), {})
                routes = [entry for entry in previous if entry['shot'] != item['shot']]
                routes.extend(drama._shot_image_routes([{**current_route, **route, 'shot': item['shot']}], segment.data['shot_coverage']))
                drama.db.change(segment, {**segment.data, 'shot_routes': routes})
            update_image_plan(drama, db, plan.id, item, '待生成')
        waiting = list(candidate['waiting'])
        submitted_scopes = [{**record, 'image_no': number} for number, record in checked.items()]
        submitted_scopes.extend({**item, 'frame': item.get('frame', 1)} for item in candidate.get('reused', []))
        for pending in inputs.get('pending_preparation', []):
            if isinstance(pending, dict) and pending.get('segment_id') and not any(
                    isinstance(item, dict) and waiting_scope_matches(pending, item) for item in [*submitted_scopes, *waiting]):
                waiting.append(pending)
        image_requests = list(dict.fromkeys([*inputs.get('prior_image_requests', []), *ids.values()]))
        return {'image_requests': image_requests, 'waiting': waiting,
                'reused_keyframes': [*inputs.get('prior_reused_keyframes', []), *reused_frames],
                'batch_delivery': image_batch_delivery(row, data, image_requests, waiting)}
    if stage == 'image_review':
        actual, waiting = image_review_candidates(db, data, row.parent)
        expected = inputs.get('replacement_images', inputs['images'])
        if 'image_remaining' in data:
            expected = [item for item in expected if item['request_id'] in data['image_remaining']]
        if waiting or actual != expected:
            raise DramaError('CONFLICT', '待审核成品、生成版本或实际参考已变化，请复核实际产物', 409)
        approved = candidate['approved']
        if any(not isinstance(value, str) for value in approved) or len(approved) != len(set(approved)):
            invalid('通过自检的图片请填写各自的实际生图需求编号')
        required = set(data.get('image_remaining', [item['request_id'] for item in actual]))
        if set(approved) - required:
            invalid('只能交付本轮审核过并经原作者自检的成品')
        frames = []
        for item in actual:
            if item['request_id'] in approved:
                frame = None
                if item['formal']:
                    frame = drama.publish_keyframe(db, item['segment_id'], {'asset_id': item['image']['asset_id'],
                        'shot': item['shot'], 'frame': item['frame'], 'grid': item['grid'],
                        'document_id': inputs['adopted']['document_id']})
                    frames.append(frame)
                if item['camera']:
                    attach_camera_image(drama, db, row.parent, item['camera'], item, frame)
                request = db.get(Entity, item['request_id'])
                asset = db.get(Entity, item['image']['asset_id'])
                record = request_plan_fields(request)
                update_image_plan(drama, db, request.data.get('pipeline_image_plan_id'), record, '已完成',
                                  image={**item['image'], 'version': asset.version})
                if item.get('purpose') == '空景底图' and item.get('camera'):
                    flag_image_routes(drama, db, row.parent, asset, camera=item['camera'], exclude=request.id)
        return {'keyframes': frames, 'waiting': candidate['waiting'], 'remaining_requests': sorted(required - set(approved))}
    segment = inputs['segment']
    live = db.get(Entity, segment['id'])
    if live is None or live.status == 'deleted' or segment['version'] != live.version:
        raise DramaError('CONFLICT', '采用生成段或已确认关键帧已更新，请重新开工', 409)
    frames = confirmed_inputs(drama, db, episode_id, row.parent, segment['id'], inputs['adopted'])
    if not confirm_media(inputs['confirmed_keyframes'], frames):
        raise DramaError('CONFLICT', '采用生成段或已确认关键帧已更新，请重新开工', 409)
    slots = candidate['slots']
    if slots.get('ref_image_1') != inputs['first_picture']:
        invalid('第一张参考图必须绑定本段实际确认的关键帧')
    known = {item['id']: item for item in inputs['available_assets']}
    for asset_id in [*slots.values(), *candidate['refs']]:
        actual = db.get(Entity, asset_id) if isinstance(asset_id, str) else None
        if (not actual or not actual.data.get('media_key') or asset_id not in known
                or actual.data['media_key'] != known[asset_id]['media_key']):
            invalid('提示词只可引用开工时可用且文件版本未变化的素材')
    prompt = drama.create_prompt(db, segment['id'], {'prompt': candidate['prompt'], 'refs': candidate['refs'],
                                                     'slots': slots, 'intro': '写视频提示词'})
    record = db.get(Entity, prompt['id'])
    drama.db.change(record, {**record.data, **fields, 'pipeline_run_id': row.id, 'confirmed_keyframes': frames})
    return {'video_prompt': {'id': prompt['id'], 'revision': prompt['revision']}}
