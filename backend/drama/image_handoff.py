"""生图交接：入口判定、交稿模板、只读校验、正式登记回执、按集回读与入口冲突拦截。

本模块只做生图环节的交接判断和校验，不生成图片、不创建推理任务、不改生成授权。
正式需求仍由素材需求实体承载；交接附件（逐图图号绑定表、路线记录、生成前检查表）
写入需求记录 data 的 image_delivery 字段，审核前的 pipeline_preflight 由备图放行流程负责。
"""

import hashlib
import json
import re

from sqlalchemy import select

from ..database import Entity, dump
from . import adoption, pipeline_images, short_ids
from .image_workflow import (ImageWorkflowError, check_image_reference_count, image_workflow_choices,
                             image_repaint_base_slot,
                             image_workflow_retired, planned_image_workflow, standard_image_workflow,
                             workflow_accepts_route)
from .pipeline_production import (IMAGE_CHECKS, IMAGE_ROUTE_CATEGORIES, asset_inputs,
                                  structured)
from .service import (ASSET_CATEGORIES, IMAGE_NO_MAX_CHARS, DramaError, error_issue,
                      now_iso, raise_issues)

RUN_KIND = 'drama_pipeline_run'
ACTIVE_TASK_STATES = ('ready', 'running')
RUNNING_RUN_TASK_STATES = ('ready', 'running', 'received')
REVIEW_RUN_STAGES = ('image_prepare', 'image_review')
GENERATION_MODES = ('text_to_image', 'image_to_image', 'reference_to_image')
REUSED_KINDS = ('关键帧', '空景底图')
# 交稿附件三张表；mcp_api 用它识别是否走备图交稿登记路径。
DELIVERY_FIELDS = ('图号绑定表', '路线记录', '生成前检查表')
# 备图交稿只登记图片类需求；声音需求走素材需求入口。
REQUEST_IMAGE_TYPES = ('人物参考', '场景', '道具')
# 英文别名到中文口径的归一表：只有别名时按别名内容继续校验，不再整篇拒绝；
# 中英同现且内容不同才报冲突，交由调用方点名具体字段，不静默取其中一份。
FIELD_ALIASES = {
    'binding_table': '图号绑定表', 'bindings': '图号绑定表', 'binding_tables': '图号绑定表',
    'image_binding': '图号绑定表', 'image_bindings': '图号绑定表', 'number_table': '图号绑定表',
    'route': '路线记录', 'route_record': '路线记录', 'route_decision': '路线记录',
    'precheck_checklist': '生成前检查表', 'precheck': '生成前检查表',
    'checklist': '生成前检查表', 'checks_table': '生成前检查表',
    'reference_images': 'references', 'ref_images': 'references',
}
NESTED_ALIASES = {'assetId': 'asset_id', 'requestId': 'request_id', 'assetID': 'asset_id',
                  'requestID': 'request_id', 'captureId': 'white_model_capture_id',
                  'whiteModelCaptureId': 'white_model_capture_id', 'frameIndex': 'frame',
                  'shotNo': 'shot', 'imageNo': 'image_no', 'segmentId': 'segment_id',
                  'segmentCode': 'segment_code'}
ALIAS_DEPTH = 4
BINDING_KEYS = ('图号绑定表', 'binding_table', 'bindings', 'image_bindings', '绑定表',
                '图号汇总表', '汇总表')
WHITE_CAPTURE_HINTS = ('白模', 'blockout', 'white_model')
# 提示词图号同时接受“图1/图2”“image 1/2”“Picture 1/2”，与交付口径保持一致。
PROMPT_NUMBER = re.compile(r'(?<!构)(?<!制)(?:图|image|picture)\s*([0-9]+|[一二三四五六七八])',
                           re.IGNORECASE)
CHINESE_NUMBERS = {character: index for index, character in enumerate('一二三四五六七八', 1)}


def _add(errors, issues, code, path, location, *, current=None, expected=None, reason,
         example='', fix='', status=400, extra=None):
    """收集一条可独立判断的问题，同时生成 service.error_issue 结构供 raise_issues 抛出。

    每条问题都带具体位置、收到的值、应有的值、原因和下一步，便于作者按同一任务原轮次
    修正；格式问题不重开轮次，业务冲突（待补料、图位占用等）不自动重试。
    extra 用于段号类问题附带结构化核对信息（实际长度、首个差异位置、候选段与镜号覆盖）。
    """
    next_action = fix or '按提示修正后重新预检；不要另开轮次'
    error = {'code': code, 'path': path, 'location': location, 'current': current,
             'expected': expected, 'reason': reason, 'example': example, 'fix': fix,
             'status': status, 'next_action': next_action, **(extra or {})}
    errors.append(error)
    issue = error_issue(code, f'{location}：{reason}', field=path, reason=reason, status=status)
    issue.update({'location': location, 'current': current, 'expected': expected,
                  'fix': fix, 'next_action': next_action,
                  'reopen_round': False, 'auto_retry': False})
    if extra:
        issue.update(extra)
    issues.append(issue)


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _frame(value):
    return value if type(value) is int and not isinstance(value, bool) else None


def _canonical(value):
    """把字典/列表归一成可比较结构：字典按键排序，列表保持顺序。"""
    if isinstance(value, dict):
        return tuple((key, _canonical(value[key])) for key in sorted(value))
    if isinstance(value, list):
        return tuple(_canonical(item) for item in value)
    return value


def _alias_target(key):
    return FIELD_ALIASES.get(key) or NESTED_ALIASES.get(key) or key


def resolve_aliases(value, *, depth=0):
    """把中文口径与英文别名字段归一到中文键，返回 (归一结果, 归一记录, 冲突列表)。

    只出现英文别名时按别名内容继续校验，不再作为格式错误整篇拒绝；中英同时出现且
    内容不同才记冲突，不静默取其中一份。归一记录保留原字段名和原值，供回执与回读核对。
    """
    if depth > ALIAS_DEPTH:
        return value, [], []
    if isinstance(value, list):
        items, notes, conflicts = [], [], []
        for entry in value:
            normalized, entry_notes, entry_conflicts = resolve_aliases(entry, depth=depth + 1)
            items.append(normalized)
            notes.extend(entry_notes)
            conflicts.extend(entry_conflicts)
        return items, notes, conflicts
    if not isinstance(value, dict):
        return value, [], []
    groups = {}
    for key in value:
        groups.setdefault(_alias_target(key), []).append(key)
    chosen = {canonical: (canonical if canonical in value else originals[0])
              for canonical, originals in groups.items()}
    normalized, notes, conflicts = {}, [], []
    for key, entry in value.items():
        canonical = _alias_target(key)
        if chosen.get(canonical) != key:
            continue
        originals = groups[canonical]
        sources = {name: value[name] for name in originals}
        if len({_canonical(item) for item in sources.values()}) > 1:
            conflicts.append({'field': canonical, 'current': sources,
                              'expected': '中英字段只保留一份且内容一致'})
            notes.extend({'field': canonical, 'source': name, 'value': value[name]}
                         for name in originals if name != canonical)
            continue
        notes.extend({'field': canonical, 'source': name, 'value': value[name]}
                     for name in originals if name != canonical)
        if isinstance(entry, (dict, list)):
            entry, nested_notes, nested_conflicts = resolve_aliases(entry, depth=depth + 1)
            notes.extend(nested_notes)
            conflicts.extend(nested_conflicts)
        normalized[canonical] = entry
    return normalized, notes, conflicts


def _sorted_grid(value):
    """段级拼图按行列排序后比较，避免格位顺序不同被误判为内容不同。"""
    if not isinstance(value, dict):
        return value
    grid = dict(value)
    cells = grid.get('cells')
    if isinstance(cells, list):
        grid['cells'] = sorted(cells, key=lambda cell: (
            cell.get('row') if isinstance(cell, dict) and type(cell.get('row')) is int else 99,
            cell.get('column') if isinstance(cell, dict)
            and type(cell.get('column')) is int else 99))
    return grid


def _short_code(db, kind, target_id, scope):
    """只读查已有六位短编号；没有登记时不分配，返回 None（短码只用于展示）。"""
    if not isinstance(target_id, str) or not target_id:
        return None
    statement = select(Entity).where(Entity.kind == 'drama_short_code', Entity.status == 'active')
    statement = statement.where(Entity.parent == scope) if scope else statement.where(
        Entity.parent.is_(None))
    for row in db.scalars(statement):
        data = row.data or {}
        if data.get('kind') == kind and data.get('target_id') == target_id:
            return row.id
    return None


def _readable(mcp, media_key):
    if not isinstance(media_key, str) or not media_key:
        return False
    try:
        with mcp.service.store.get(media_key) as stream:
            return bool(stream.read(1))
    except Exception:  # 本地文件、S3/兼容存储缺对象等都属于“读不到”，统一转成文件缺失
        return False


# ---------------------------------------------------------------- 运行上下文
def _run_data(run):
    """取出冻结的备图轮次输入；不是备图轮次时返回 None，改按实时库读取。"""
    if run is None:
        return None
    data = run.data if hasattr(run, 'data') else run
    if not isinstance(data, dict) or not isinstance(data.get('inputs'), dict):
        return None
    if data.get('production_stage') not in (None, 'image_prepare', 'image_review'):
        return None
    inputs = data['inputs']
    if not isinstance(inputs.get('segments'), list) and not isinstance(
            inputs.get('available_assets'), list):
        return None
    return data


def _segment_view(item):
    data = item.get('data') if isinstance(item.get('data'), dict) else item
    return {'id': item.get('id') or data.get('id'), 'parent': item.get('parent') or data.get('parent'),
            'no': item.get('no') if item.get('no') is not None else data.get('no'),
            'order': item.get('order') if item.get('order') is not None else data.get('order'),
            'short_code': _text(item.get('short_code') or item.get('shortCode')
                                or data.get('short_code') or data.get('shortCode')),
            'shot_coverage': data.get('shot_coverage') or [],
            'shot_routes': data.get('shot_routes') or [],
            'duration': data.get('duration'), 'scene_id': data.get('scene_id'),
            'keyframes': data.get('keyframes') or []}


def _context(mcp, db, episode_id, run=None):
    """解析本次校验使用的项目、集、采用版本和生成段；冻结输入优先，缺失时读实时库。"""
    drama = mcp.drama
    episode = db.get(Entity, episode_id)
    if episode is None or episode.kind != 'drama_episode' or episode.status == 'deleted':
        raise DramaError('NOT_FOUND', '集不存在或已移除', 404)
    project = db.get(Entity, episode.parent) if episode.parent else None
    if project is None or project.kind != 'drama_project' or project.status == 'deleted':
        raise DramaError('SCOPE_MISMATCH', '该集没有有效所属项目', 409)
    ctx = {'drama': drama, 'mcp': mcp, 'episode': episode, 'project': project,
           'frozen': False, 'stale': [], 'missing': []}
    try:
        ctx['roles'] = drama._role_names(db, project.id)
    except (AttributeError, DramaError):
        ctx['roles'] = set()
    frozen = _run_data(run)
    if frozen is not None:
        inputs = frozen['inputs']
        adopted = frozen.get('adopted') or inputs.get('adopted') or {}
        ctx.update(frozen=True,
                   storyboard_adoption=({'document_id': adopted['document_id'],
                                         'revision': adopted.get('revision')}
                                        if isinstance(adopted, dict) and adopted.get('document_id')
                                        else None),
                   image_plan_adoption=inputs.get('image_plan_adopted'),
                   segments=[_segment_view(item) for item in inputs.get('segments') or []],
                   assets={item['id']: item for item in inputs.get('available_assets') or []
                           if isinstance(item, dict) and item.get('id')},
                   historical=inputs.get('historical_images') or [],
                   captures=inputs.get('white_model_captures') or [],
                   registered=inputs.get('registered_images') or [],
                   pending=inputs.get('pending_preparation') or [],
                   recheck=inputs.get('recheck_requests') or {},
                   cameras=inputs.get('cameras') or [],
                   storyboard_body=inputs.get('storyboard') or '',
                   plan_body=inputs.get('image_plan') or '')
        if not ctx['segments']:
            ctx['missing'].append('备图轮次冻结的生成段为空，请重新开工')
        # 开工清单（冻结）与实际校验清单（当前有效）分开记录：用于版本对比、短编号范围与
        # 开工后变化核对。清单版本由轮次服务下发时以它为准，否则按冻结段现算。
        declared = _text(inputs.get('segment_list_version') or inputs.get('segmentListVersion'))
        opening_version = segment_list_version(ctx['segments'])
        current = [_segment_view(item) for item in
                   pipeline_images.image_adoption(drama, db, episode_id)['segments']]
        ctx.update(run_id=_run_id(run),
                   opening_segments=list(ctx['segments']),
                   opening_segment_list_version=opening_version,
                   declared_segment_list_version=declared,
                   segment_list_version=declared or opening_version,
                   current_segments=current,
                   current_segment_list_version=segment_list_version(current),
                   segment_list_source='frozen')
        numbers = set()
        for item in [*(inputs.get('registered_images') or []),
                     *(inputs.get('available_assets') or [])]:
            if isinstance(item, dict) and item.get('image_no'):
                numbers.add(str(item['image_no']))
        ctx['image_numbers'] = numbers
        return ctx
    adoption = pipeline_images.image_adoption(drama, db, episode_id)
    segments = [_segment_view(item) for item in adoption['segments']]
    plan = adoption['plan']
    stale = []
    if plan is not None:
        record = plan.data.get('adopted_storyboard')
        if isinstance(record, dict) and record.get('document_id'):
            try:
                pipeline_images._adopted_document(drama, db, episode_id, record, 'storyboard')
            except DramaError as exc:
                stale.append(exc.message)
    else:
        ctx['missing'].append('本集暂无已放行的素材规划表：登记照常进行，生成阶段会提示补规划、参考图和图号')
    if not segments:
        ctx['missing'].append('本集尚无生成段，请先按采用分镜登记生成段')
    body = {}
    if plan is not None:
        value = structured(plan.data.get('draft') or '')
        body = value if isinstance(value, dict) else {}
    numbers = set()
    try:
        for item in drama._image_pool(db, project.id):
            if isinstance(item, dict) and item.get('image_no'):
                numbers.add(str(item['image_no']))
    except (AttributeError, DramaError):
        numbers = set()
    ctx.update(**{'storyboard_adoption': adoption['storyboard_adoption'],
                  'image_plan_adoption': adoption['image_plan_adoption'],
                  'segments': segments,
                  'assets': {item['id']: item for item in asset_inputs(drama, db, project.id)},
                  'historical': [], 'captures': [],
                  'registered': [], 'pending': [], 'recheck': {}, 'cameras':
                      (plan.data.get('cameras') if plan is not None else []) or [],
                  'storyboard_body': (adoption['storyboard'].data.get('draft')
                                      if adoption['storyboard'] is not None else ''),
                  'plan_body': plan.data.get('draft') if plan is not None else '',
                  'plan': plan, 'plan_body_structured': body,
                  'image_numbers': numbers,
                  'stale': stale})
    version = segment_list_version(ctx['segments'])
    ctx.update(run_id=_run_id(run),
               opening_segments=list(ctx['segments']),
               opening_segment_list_version=version,
               declared_segment_list_version='',
               segment_list_version=version,
               current_segments=list(ctx['segments']),
               current_segment_list_version=version,
               segment_list_source='live')
    return ctx


def _segment_map(ctx):
    return {item['id']: item for item in ctx['segments'] if item.get('id')}


def _coverage_shots(segment):
    return [item['shot'] for item in segment.get('shot_coverage') or []
            if isinstance(item, dict) and item.get('shot')]


def _shot_frames(segment, shot):
    """该镜允许的帧序上限：按段内逐镜路线登记的关键帧数量，默认一张。"""
    for route in segment.get('shot_routes') or []:
        if isinstance(route, dict) and route.get('shot') == shot:
            count = route.get('frame_count')
            return count if type(count) is int and count >= 1 else 1
    return 1


SEGMENT_LIST_VERSION_CHARS = 12


def _run_id(run):
    """取轮次内部编号：实体行取 id，冻结数据字典取 run_id 或 id；没有时返回空串。"""
    if run is None:
        return ''
    value = getattr(run, 'id', None)
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(run, dict):
        return _text(run.get('run_id') or run.get('id'))
    return ''


def _segment_signature(item):
    """段清单指纹的单项：完整编号、顺序、时长、镜头覆盖与逐镜路线。"""
    item = item or {}
    coverage = [{'shot': entry.get('shot'), 'start': entry.get('start'),
                 'end': entry.get('end'), 'source_duration': entry.get('source_duration')}
                for entry in item.get('shot_coverage') or [] if isinstance(entry, dict)]
    routes = [{'shot': entry.get('shot'), 'frame_count': entry.get('frame_count')}
              for entry in item.get('shot_routes') or [] if isinstance(entry, dict)]
    return {'id': item.get('id'), 'no': item.get('no'), 'order': item.get('order'),
            'duration': item.get('duration'), 'scene_id': item.get('scene_id'),
            'shot_coverage': coverage, 'shot_routes': routes}


def segment_list_version(segments):
    """段清单版本：按顺序、时长、镜头覆盖与逐镜路线算稳定短指纹。

    供预检记录开工清单与实际校验清单是否同版，也作为该轮段短编号的组成范围；
    轮次服务派工时调用它取版本，随冻结段清单一起下发。
    """
    normalized = [_segment_signature(item) for item in segments or []
                  if isinstance(item, dict) and item.get('id')]
    raw = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:SEGMENT_LIST_VERSION_CHARS]


def _segment_positions(ctx):
    """完整编号 -> 本轮清单中的顺序、展示名（第 N 段）、镜号覆盖。"""
    positions = {}
    for index, item in enumerate(ctx.get('segments') or []):
        segment_id = item.get('id')
        if not segment_id or segment_id in positions:
            continue
        no = item.get('no') if type(item.get('no')) is int else index + 1
        coverage = [{'shot': entry.get('shot'), 'start': entry.get('start'),
                     'end': entry.get('end')}
                    for entry in item.get('shot_coverage') or [] if isinstance(entry, dict)]
        positions[segment_id] = {'index': index, 'label': f'第 {index + 1} 段', 'no': no,
                                 'segment': item, 'coverage': coverage,
                                 'shots': _coverage_shots(item)}
    return positions


def _current_segment_map(ctx):
    """校验时本集当前有效（未删除）的段；冻结轮次下与开工清单分开保存。"""
    current = ctx.get('current_segments')
    if current is None:
        return _segment_map(ctx)
    return {item['id']: item for item in current if item.get('id')}


def _segment_catalog(ctx):
    """本轮校验的段清单（只读展示）：顺序、完整编号、镜头覆盖、可选短编号。"""
    rows = []
    for segment_id, position in _segment_positions(ctx).items():
        rows.append({'segment_id': segment_id, 'label': position['label'],
                     'no': position['no'], 'scene_id': position['segment'].get('scene_id'),
                     'duration': position['segment'].get('duration'),
                     'short_code': _text(position['segment'].get('short_code')),
                     'shots': position['shots'], 'coverage': position['coverage']})
    return rows


def _candidate_rows(ctx, segment_ids):
    """把段编号列表整理成展示候选，保留镜号与覆盖范围。"""
    positions = _segment_positions(ctx)
    rows, seen = [], set()
    for segment_id in segment_ids:
        position = positions.get(segment_id)
        if position is None or segment_id in seen:
            continue
        seen.add(segment_id)
        rows.append({'segment_id': segment_id, 'label': position['label'],
                     'no': position['no'], 'shots': position['shots'],
                     'coverage': position['coverage']})
    return rows


def _shot_segments(ctx, shot):
    """同一镜号出现在多个生成段时，返回各段的覆盖范围，供核对段号。"""
    if not shot:
        return []
    rows = []
    for segment_id, position in _segment_positions(ctx).items():
        for entry in position['segment'].get('shot_coverage') or []:
            if isinstance(entry, dict) and entry.get('shot') == shot:
                rows.append({'segment_id': segment_id, 'label': position['label'],
                             'no': position['no'], 'shot': shot,
                             'start': entry.get('start'), 'end': entry.get('end'),
                             'source_duration': entry.get('source_duration')})
    return rows


def _waiting_shot_reason(ctx, segment, shot):
    """镜号不在所选段时，一并列出同一镜号在其他段的覆盖范围。"""
    others = [row for row in _shot_segments(ctx, shot)
              if row['segment_id'] != segment.get('id')]
    if others:
        parts = '、'.join(f'{row["label"]}（{row["start"]}–{row["end"]} 秒）' for row in others)
        return (f'等待事项的镜号不在该生成段覆盖范围；同一镜号还出现在：{parts}，'
                f'请按覆盖范围核对段号')
    return '等待事项的镜号不在该生成段覆盖范围'


def _edit_distance(left, right):
    if left == right:
        return 0
    if not left or not right:
        return max(len(left), len(right))
    previous = list(range(len(right) + 1))
    for i, left_char in enumerate(left, 1):
        current = [i]
        for j, right_char in enumerate(right, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1,
                               previous[j - 1] + (left_char != right_char)))
        previous = current
    return previous[-1]


def _first_difference(received, expected):
    """首个差异位置（从 1 起）；收到值比完整编号短时标出缺哪一位。"""
    received, expected = received or '', expected or ''
    for index in range(min(len(received), len(expected))):
        if received[index] != expected[index]:
            return {'position': index + 1, 'kind': 'different',
                    'received': received[index], 'expected': expected[index]}
    if len(received) < len(expected):
        return {'position': len(received) + 1, 'kind': 'missing',
                'received': '', 'expected': expected[len(received):]}
    if len(received) > len(expected):
        return {'position': len(expected) + 1, 'kind': 'extra',
                'received': received[len(expected):], 'expected': ''}
    return None


def _segment_candidates(ctx, value, *, shot='', limit=4):
    """按前缀、相近编辑距离和镜号覆盖给出本集候选；只用于提示，不自动补位。"""
    scored = []
    for segment_id in _segment_positions(ctx):
        score = None
        if value and segment_id.startswith(value) and len(segment_id) > len(value):
            score = (0, len(segment_id) - len(value), 0)
        elif value and len(value) >= 8 and abs(len(segment_id) - len(value)) <= 2:
            distance = _edit_distance(value, segment_id)
            if distance <= 2:
                score = (1, distance, 0)
        if score is not None:
            scored.append((score, segment_id))
    if scored:
        scored.sort()
        return _candidate_rows(ctx, [segment_id for _, segment_id in scored[:limit]])
    return _candidate_rows(ctx, [row['segment_id'] for row in _shot_segments(ctx, shot)][:limit])


def _episode_brief(db, episode_id):
    row = db.get(Entity, episode_id) if episode_id else None
    if row is None or row.kind != 'drama_episode':
        return {'episode_id': episode_id or ''}
    data = row.data or {}
    return {'episode_id': row.id, 'no': data.get('no'),
            'title': data.get('title') or data.get('name') or ''}


def _segment_field_changes(before, after):
    """同一段在两版清单里的字段差异，供开工后变化逐项列出。"""
    fields = []
    left, right = _segment_signature(before), _segment_signature(after)
    for field in ('no', 'order', 'duration', 'scene_id', 'shot_coverage', 'shot_routes'):
        if left.get(field) != right.get(field):
            fields.append({'field': field, 'before': left.get(field), 'after': right.get(field)})
    return fields


def _segment_list_changes(ctx):
    """开工清单（冻结）与实际校验清单（当前有效）的差异，区分移除、覆盖变化与新增。

    冻结清单可能是按指定段重跑时的子集，因此“当前清单多出的段”只作提示，不算开工后变化；
    只有开工清单里的段被移除或改过，才需要退回重核。
    """
    opening = {item['id']: item for item in ctx.get('opening_segments') or []
               if isinstance(item, dict) and item.get('id')}
    checked = {item['id']: item for item in ctx.get('current_segments') or []
               if isinstance(item, dict) and item.get('id')}
    if not ctx.get('current_segments') and ctx.get('segment_list_source') == 'frozen':
        checked = {}
    opening_order = [item['id'] for item in ctx.get('opening_segments') or []
                     if isinstance(item, dict) and item.get('id')]
    checked_order = [item['id'] for item in ctx.get('current_segments') or []
                     if isinstance(item, dict) and item.get('id')]
    changes, additions = [], []
    for segment_id in opening_order:
        if segment_id not in checked:
            changes.append({'type': 'removed', 'segment_id': segment_id,
                            'label': _segment_label(opening_order, segment_id),
                            'shots': _coverage_shots(opening[segment_id])})
            continue
        fields = _segment_field_changes(opening[segment_id], checked[segment_id])
        if fields:
            changes.append({'type': 'changed', 'segment_id': segment_id,
                            'label': _segment_label(opening_order, segment_id),
                            'fields': fields,
                            'before_shots': _coverage_shots(opening[segment_id]),
                            'after_shots': _coverage_shots(checked[segment_id])})
    for segment_id in checked_order:
        if segment_id not in opening:
            additions.append({'type': 'added', 'segment_id': segment_id,
                              'label': _segment_label(checked_order, segment_id),
                              'shots': _coverage_shots(checked[segment_id])})
    common_opening = [segment_id for segment_id in opening_order if segment_id in checked]
    common_checked = [segment_id for segment_id in checked_order if segment_id in opening]
    if common_opening != common_checked:
        changes.append({'type': 'reordered', 'before': common_opening,
                        'after': common_checked})
    return changes + additions


def _segment_label(order, segment_id):
    try:
        return f'第 {order.index(segment_id) + 1} 段'
    except ValueError:
        return '生成段'


def _shared_shot_coverage(ctx):
    """同一镜号跨多个生成段时，按镜号返回各段覆盖范围，供作者核对段号。"""
    grouped = {}
    for segment_id, position in _segment_positions(ctx).items():
        for entry in position['segment'].get('shot_coverage') or []:
            if not isinstance(entry, dict) or not entry.get('shot'):
                continue
            grouped.setdefault(entry['shot'], []).append(
                {'segment_id': segment_id, 'label': position['label'],
                 'no': position['no'], 'start': entry.get('start'),
                 'end': entry.get('end')})
    return {shot: rows for shot, rows in grouped.items() if len(rows) > 1}


def _segment_list_record(ctx):
    """记录开工清单版本与实际校验清单版本；预检与正式提交共用。"""
    opening_version = ctx.get('segment_list_version') or ''
    checked_version = ctx.get('current_segment_list_version') or ''
    changes = _segment_list_changes(ctx)
    blocking = [change for change in changes if change['type'] != 'added']
    additions = [change for change in changes if change['type'] == 'added']
    return {'opening': {'version': opening_version,
                        'computed_version': ctx.get('opening_segment_list_version') or '',
                        'declared_version': ctx.get('declared_segment_list_version') or '',
                        'count': len(ctx.get('opening_segments') or []),
                        'source': 'frozen' if ctx.get('segment_list_source') == 'frozen'
                                  else 'live'},
            'checked': {'version': checked_version,
                        'count': len(ctx.get('current_segments') or []),
                        'source': 'live'},
            'changed': bool(blocking), 'changes': blocking, 'additions': additions,
            'shared_shots': _shared_shot_coverage(ctx)}


def _resolve_segment_id(ctx, db, mcp, raw, *, shot=''):
    """把一个段号输入解析成本轮清单里的完整编号；只读，不分配、不补位。

    接受完整编号、平台按本轮次与清单版本下发过的短编号、以及清单里唯一的段序号。
    普通截短字符串不当作短编号，也不按前缀或镜号自动补位；失败时给出实际长度、
    首个差异位置、本集候选与同镜号各段覆盖范围。
    """
    text = _text(raw)
    raw_length = len(raw) if isinstance(raw, str) else 0
    positions = _segment_positions(ctx)
    detail = {'input': raw, 'input_length': raw_length, 'source': '',
              'segment_id': '', 'problem': '', 'candidates': [],
              'shot_segments': _shot_segments(ctx, shot)}
    if not text:
        return detail
    if text in positions:
        detail.update(segment_id=text, source='full')
        return detail
    # 1) 冻结清单里自带的短编号（轮次服务派工时下发），重复即冲突。
    short_code = text.upper()
    declared = [segment_id for segment_id, position in positions.items()
                if _text(position['segment'].get('short_code')).upper() == short_code]
    if len(declared) > 1:
        detail.update(problem='short_conflict',
                      candidates=_candidate_rows(ctx, declared))
        return detail
    if len(declared) == 1:
        detail.update(segment_id=declared[0], source='short_code')
        return detail
    # 2) 平台短编号登记：按（轮次、清单版本）核对；只查已登记，不在预检里新分配。
    if short_ids.is_valid(short_code):
        lookup = getattr(mcp, 'short_ids', None) if mcp is not None else None
        record = None
        if lookup is not None:
            try:
                record = lookup.lookup_segment(db, short_code)
            except Exception:  # 短编号查询异常时按未登记处理，不阻断其他校验
                record = None
        if record is not None:
            segment_id = record.get('target_id') or ''
            if record.get('run_id') != ctx.get('run_id') or \
                    record.get('segment_list_version') != ctx.get('segment_list_version'):
                detail.update(problem='short_expired', segment_id=segment_id,
                              code_run_id=record.get('run_id'),
                              code_segment_list_version=record.get('segment_list_version'))
                return detail
            if segment_id not in positions:
                detail.update(problem='short_conflict', segment_id=segment_id)
                return detail
            detail.update(segment_id=segment_id, source='short_code')
            return detail
        detail['problem'] = 'short_not_found'
    # 3) 清单里唯一的段序号（短数字，不当长编号截短）；按 no 优先，其次顺序。
    if text.isdigit() and len(text) <= 4:
        number = int(text)
        matches = [segment_id for segment_id, position in positions.items()
                   if position['no'] == number]
        if not matches:
            matches = [segment_id for segment_id, position in positions.items()
                       if position['index'] + 1 == number]
        if len(matches) == 1:
            detail.update(segment_id=matches[0], source='segment_no')
            return detail
        if len(matches) > 1:
            detail.update(problem='segment_no_conflict',
                          candidates=_candidate_rows(ctx, matches))
            return detail
        detail['problem'] = detail.get('problem') or 'segment_no_missing'
        return detail
    detail['problem'] = detail.get('problem') or 'not_found'
    # 4) 精确看数据库：区分跨集、已移除、当前有效但不在本轮清单（如开工后新增）。
    row = db.get(Entity, text) if db is not None else None
    if row is not None and row.kind == 'drama_segment':
        if row.parent != ctx['episode'].id:
            detail.update(problem='cross_episode',
                          segment_episode=_episode_brief(db, row.parent))
        elif row.status == 'deleted':
            detail.update(problem='removed')
        else:
            current_ids = set(_current_segment_map(ctx))
            detail.update(problem='not_in_list' if text not in current_ids
                          else 'added_after_start')
    # 5) 候选与首个差异位置：只提示，不把候选当结果。
    candidates = _segment_candidates(ctx, text, shot=shot)
    detail['candidates'] = candidates
    if candidates:
        difference = _first_difference(text, candidates[0]['segment_id'])
        detail['first_difference'] = difference
        if difference and difference['kind'] == 'missing':
            detail['problem'] = 'truncated'
    return detail


def _segment_reference(ctx, db, mcp, item):
    """解析一条交稿里的段引用；完整编号与可选短编号同时出现且不一致时拒绝。"""
    raw_id = item.get('segment_id')
    raw_code = item.get('segment_code')
    primary = _resolve_segment_id(ctx, db, mcp, raw_id) if _text(raw_id) else None
    companion = _resolve_segment_id(ctx, db, mcp, raw_code) if _text(raw_code) else None
    detail = primary or companion or _resolve_segment_id(ctx, db, mcp, '')
    if primary is not None and companion is not None \
            and primary['segment_id'] and companion['segment_id'] \
            and primary['segment_id'] != companion['segment_id']:
        detail = {'input': raw_id, 'input_length': len(_text(raw_id)), 'source': '',
                  'segment_id': '', 'problem': 'short_mismatch',
                  'candidates': _candidate_rows(ctx, [primary['segment_id'],
                                                      companion['segment_id']]),
                  'shot_segments': detail.get('shot_segments') or [],
                  'full_segment_id': primary['segment_id'],
                  'code_segment_id': companion['segment_id'],
                  'segment_code': _text(raw_code).upper()}
    elif primary is not None and not primary['segment_id'] and companion is not None \
            and companion['segment_id'] and primary.get('problem') not in (
                'short_expired', 'short_conflict'):
        detail = primary
    segment_id = detail.get('segment_id') or ''
    positions = _segment_positions(ctx)
    current = _current_segment_map(ctx)
    result = {'segment_id': segment_id, 'segment': None, 'current_segment': None,
              'source': detail.get('source') or '', 'problem': detail.get('problem') or '',
              'detail': detail}
    if not segment_id:
        return result
    opening = positions.get(segment_id)
    result['segment'] = opening['segment'] if opening is not None else None
    result['current_segment'] = current.get(segment_id)
    # 冻结轮次下核对当前有效性：开工后被移除或覆盖变化的，指出变化项。
    if ctx.get('segment_list_source') == 'frozen' and opening is not None:
        if segment_id not in current:
            result['problem'] = 'removed_after_start'
            result['detail'] = {**detail, 'problem': 'removed_after_start'}
        else:
            fields = _segment_field_changes(opening['segment'], current[segment_id])
            if fields:
                result['problem'] = 'changed_after_start'
                result['detail'] = {**detail, 'problem': 'changed_after_start',
                                    'changes': fields}
    # 解析失败的段号不进入可登记结果：保留诊断信息，但不把候选或旧编号当成本次段号。
    if result['problem'] in ('short_expired', 'short_conflict', 'short_mismatch',
                             'cross_episode', 'removed', 'short_not_found', 'not_found',
                             'truncated', 'segment_no_missing', 'segment_no_conflict',
                             'not_in_list', 'added_after_start'):
        result['segment_id'] = ''
        result['segment'] = None
    return result


def _segment_problem_reason(resolution, *, shot=''):
    """把段号解析问题写成用户能照着改的一句话，包含位数与首个差异位置。"""
    detail = resolution.get('detail') or {}
    problem = resolution.get('problem') or ''
    candidates = detail.get('candidates') or []
    best = candidates[0] if candidates else None
    difference = detail.get('first_difference') or {}
    actual = detail.get('input')
    length = detail.get('input_length') or 0
    if problem == 'truncated' and best is not None and difference:
        position = difference.get('position')
        if difference.get('kind') == 'missing':
            return (f'收到 {length} 位，第 {position} 位缺失。'
                    f'请核对本轮{best["label"]}完整编号（{best["segment_id"]}）')
        return (f'收到 {length} 位，第 {position} 位与完整编号不同。'
                f'请核对本轮{best["label"]}完整编号（{best["segment_id"]}）')
    if problem == 'cross_episode':
        episode = detail.get('segment_episode') or {}
        label = episode.get('title') or (f'第 {episode["no"]} 集' if episode.get('no') else '另一集')
        return f'该编号属于{label}的生成段，不是本集；请按本集段清单重新选择'
    if problem == 'removed':
        return '该生成段已移除；请按本集当前段清单重新选择'
    if problem == 'short_expired':
        return ('该短编号属于其他轮次或旧版段清单，已过期；请按本轮清单重新选择，'
                '或改填完整段编号')
    if problem == 'short_conflict':
        labels = '、'.join(f'{item["label"]}（{item["segment_id"]}）' for item in candidates)
        return f'该短编号在本轮清单里对应多个生成段：{labels}；请改填完整段编号'
    if problem == 'short_not_found':
        return '该短编号不是本轮已下发的段短编号；请按本轮清单选择，或改填完整段编号'
    if problem == 'short_mismatch':
        return ('完整编号与短编号指向不同生成段，不能判断以哪一份为准；请只保留一份或核对后重填')
    if problem == 'segment_no_conflict':
        labels = '、'.join(f'{item["label"]}（{item["segment_id"]}）' for item in candidates)
        return f'段序号在本轮清单里不唯一：{labels}；请改填完整段编号'
    if problem == 'segment_no_missing':
        return '本轮清单里没有这个段序号；请按本轮段清单重新选择，或改填完整段编号'
    if problem == 'not_in_list':
        return '该生成段不属于本轮开工时的段清单；请核对是否填了其他轮次或其他集的段号'
    if problem == 'removed_after_start':
        return '该生成段在开工后被移除，已不在本集当前有效清单里；请按当前清单重新核对'
    if problem == 'changed_after_start':
        fields = '、'.join(item['field'] for item in detail.get('changes') or [])
        return f'该生成段在开工后发生变化（{fields}）；请按当前有效清单重新核对'
    if best is not None:
        difference_text = ''
        if difference:
            if difference.get('kind') == 'missing':
                difference_text = f'收到 {length} 位，第 {difference["position"]} 位缺失；'
            elif difference.get('kind') == 'different':
                difference_text = (f'收到 {length} 位，第 {difference["position"]} 位应为 '
                                   f'{difference["expected"]}；')
        return (f'{difference_text}本轮最接近的是{best["label"]}（{best["segment_id"]}）。'
                f'请核对本轮段清单后填写完整编号')
    if detail.get('shot_segments'):
        shots = detail['shot_segments']
        labels = '、'.join(f'{item["label"]}（{item["shot"]} {item["start"]}–{item["end"]} 秒）'
                          for item in shots)
        return f'本集没有这个生成段编号；镜号 {shot} 出现在：{labels}，请按覆盖范围核对段号'
    return f'本集清单里没有这个生成段编号（收到 {length} 位）；请按本轮段清单重新选择'


def _segment_ref_field(item):
    """段号问题指向实际填写的字段：只有短编号时指向 segment_code。"""
    if _text(item.get('segment_id')):
        return 'segment_id'
    return 'segment_code' if _text(item.get('segment_code')) else 'segment_id'


def _segment_error_fields(resolution):
    """段号类问题的结构化核对信息：实际位数、首个差异、候选段与同镜号覆盖。"""
    detail = resolution.get('detail') or {}
    return {'problem': resolution.get('problem') or '',
            'detail': detail, 'input': detail.get('input'),
            'input_length': detail.get('input_length'),
            'first_difference': detail.get('first_difference'),
            'candidates': detail.get('candidates') or [],
            'shot_segments': detail.get('shot_segments') or [],
            'source': resolution.get('source') or ''}


def _scene_captures(db, segment):
    scene = db.get(Entity, segment.get('scene_id')) if segment.get('scene_id') else None
    if scene is None or scene.kind != 'drama_scene' or scene.status == 'deleted':
        return {}
    captures = scene.data.get('white_model_captures') or {}
    return captures if isinstance(captures, dict) else {}


def _white_capture_pool(ctx, db, segment):
    if ctx.get('captures'):
        return {item['id']: item for item in ctx['captures'] if isinstance(item, dict)
                and item.get('id')}
    return _scene_captures(db, segment)


# ---------------------------------------------------------------- 运行中的插件轮次
def _project_runs(db, project_id, stage=None):
    rows = list(db.scalars(select(Entity).where(
        Entity.kind == RUN_KIND, Entity.parent == project_id,
        Entity.status == 'running')))
    result = []
    for row in rows:
        data = row.data or {}
        if data.get('production_stage') not in REVIEW_RUN_STAGES:
            continue
        if stage is not None and data.get('production_stage') != stage:
            continue
        result.append(row)
    return sorted(result, key=lambda row: (row.created, row.id))


def _run_episode(row):
    data = row.data or {}
    return (data.get('request') or {}).get('episode_id') or (data.get('inputs') or {}).get(
        'episode_id')


def _run_has_active_task(row):
    data = row.data or {}
    return any(task.get('state') in ACTIVE_TASK_STATES for task in data.get('tasks') or [])


def _run_tasks(row, states=RUNNING_RUN_TASK_STATES):
    data = row.data or {}
    delivery = data.get('document_delivery') or []
    result = []
    for task in data.get('tasks') or []:
        if task.get('state') not in states:
            continue
        phase = task.get('phase') or ''
        result.append({'task': task, 'delivery_mode':
                       'task_document' if phase in delivery else 'task_tool'})
    return result


def _position_entry(position):
    segment_id, shot, frame = position
    return {'segment_id': segment_id or '', 'shot': shot or '',
            'frame': frame if frame is not None else (1 if shot else None)}


def _run_covered_segments(row):
    """轮次覆盖的生成段：备图取本次范围段，成品审核取实际成品与复用所在段。"""
    data = row.data or {}
    stage = data.get('production_stage')
    inputs = data.get('inputs') or {}
    segments = []
    request = data.get('request') or {}
    if stage == 'image_prepare':
        for item in inputs.get('segments') or []:
            if isinstance(item, dict) and item.get('id'):
                segments.append(item['id'])
        for item in inputs.get('pending_preparation') or []:
            if isinstance(item, dict) and item.get('segment_id'):
                segments.append(item['segment_id'])
        if not segments and request.get('segment_id'):
            segments.append(request['segment_id'])
    else:
        for key in ('images', 'reused_keyframes'):
            for item in inputs.get(key) or []:
                if isinstance(item, dict) and item.get('segment_id'):
                    segments.append(item['segment_id'])
        if not segments and request.get('segment_id'):
            segments.append(request['segment_id'])
    return list(dict.fromkeys(segments))


def _run_positions(row):
    data = row.data or {}
    stage = data.get('production_stage')
    inputs = data.get('inputs') or {}
    positions = []
    if stage == 'image_prepare':
        for item in inputs.get('pending_preparation') or []:
            if isinstance(item, dict) and item.get('segment_id'):
                positions.append((item['segment_id'], item.get('shot') or '',
                                  item.get('frame')))
        if not positions:
            for item in inputs.get('registered_images') or []:
                if isinstance(item, dict) and item.get('segment_id'):
                    positions.append((item['segment_id'], item.get('shot') or '',
                                      item.get('frame')))
    else:
        for key in ('images', 'reused_keyframes'):
            for item in inputs.get(key) or []:
                if isinstance(item, dict) and item.get('segment_id'):
                    positions.append((item['segment_id'], item.get('shot') or '',
                                      item.get('frame')))
    unique = []
    for position in positions:
        if position not in unique:
            unique.append(position)
    return [_position_entry(position) for position in unique]


def _active_task_entries(db, project_id, episode_id, *, only_active=False):
    """本集进行中插件轮次的可见任务清单；不返回其他项目或集的任何内容。"""
    entries = []
    for row in _project_runs(db, project_id):
        if _run_episode(row) != episode_id:
            continue
        states = ACTIVE_TASK_STATES if only_active else RUNNING_RUN_TASK_STATES
        tasks = _run_tasks(row, states)
        if not tasks:
            continue
        data = row.data or {}
        segments = _run_covered_segments(row)
        positions = _run_positions(row)
        for item in tasks:
            task = item['task']
            entries.append({
                'run_id': row.id,
                'run_code': _short_code(db, 'run', row.id, row.parent),
                'task_id': task.get('id'),
                'task_code': _short_code(db, 'task', task.get('id'), row.parent),
                'stage': data.get('production_stage'),
                'state': task.get('state'),
                'delivery_mode': item['delivery_mode'],
                'author': task.get('agent'),
                'segments': segments,
                'positions': positions})
    return entries


def _owner_entry(db, project_id, episode_id, stage):
    for row in reversed(_project_runs(db, project_id, stage)):
        if _run_episode(row) != episode_id:
            continue
        tasks = _run_tasks(row, ACTIVE_TASK_STATES)
        if not tasks:
            continue
        item = tasks[0]
        task = item['task']
        return {'run_id': row.id, 'run_code': _short_code(db, 'run', row.id, row.parent),
                'task_id': task.get('id'),
                'task_code': _short_code(db, 'task', task.get('id'), row.parent),
                'stage': stage, 'state': task.get('state'),
                'delivery_mode': item['delivery_mode'], 'author': task.get('agent')}
    return None


# ---------------------------------------------------------------- 交稿模板
def _template_segments(ctx, drama, db, episode_id):
    items = pipeline_images.plan_items(drama, db, episode_id)
    segments = []
    positions = _segment_positions(ctx)
    for segment in ctx['segments']:
        shots, seen_shots = [], set()
        for shot in _coverage_shots(segment):
            if shot in seen_shots:
                continue
            seen_shots.add(shot)
            shots.append({'shot': shot, 'frame_count': _shot_frames(segment, shot)})
        plan_rows = [{'image_no': item['image_no'], 'shot': item['shot'], 'frame': item['frame'],
                      'purpose': item['purpose'], 'status': item['status']}
                     for item in items if segment['id'] in item['segment_ids']]
        position = positions.get(segment['id']) or {}
        segments.append({'segment_id': segment['id'],
                         'label': position.get('label') or '生成段',
                         'no': position.get('no'),
                         'short_code': _text(segment.get('short_code')),
                         'scene': segment.get('scene_id'),
                         'duration': segment.get('duration'), 'shots': shots,
                         'coverage': position.get('coverage') or [],
                         'plan_items': plan_rows})
    return segments


def _request_template():
    return {'segment_id': '', 'segment_code': '', 'shot': '', 'frame': 1, 'image_no': '',
            'type': '', 'cat1': '',
            'owner': '', 'need': '', 'desc': '', 'gen_prompt': '', 'gen_mode': '',
            'image_workflow_id': '',
            'references': [], '图号绑定表': [],
            '路线记录': {'category': '', 'world_tier': '', 'skill': '', 'reason': ''},
            '生成前检查表': {name: {'result': '', 'evidence': ''} for name in IMAGE_CHECKS},
            'grid': {'rows': 0, 'columns': 0, 'cells': []},
            'camera': None, 'white_model_capture_id': '', 'asset_purpose': ''}


def _waiting_template():
    return {'segment_id': '', 'segment_code': '', 'shot': '', 'frame': 1, 'scope': '',
            'reason': '', 'need': ''}


def _template_context(run):
    """用轮次冻结上下文回填模板的执行身份和已有素材编号；没有轮次时返回空上下文。"""
    data = _run_data(run)
    context = {'run_id': '', 'task_id': '', 'conversation': '', 'owner': '', 'author': ''}
    if data is None:
        return context, []
    row = run if hasattr(run, 'id') else None
    context['run_id'] = row.id if row is not None else ''
    context['conversation'] = str(data.get('conversation') or '')
    context['owner'] = str(data.get('owner') or '')
    active = next((task for task in data.get('tasks') or []
                   if isinstance(task, dict) and task.get('state') in ACTIVE_TASK_STATES), None)
    if active is not None:
        context['task_id'] = str(active.get('id') or '')
        context['author'] = str(active.get('agent') or '')
    inputs = data.get('inputs') or {}
    existing = []
    for key in ('registered_images', 'pending_preparation', 'available_assets'):
        for item in inputs.get(key) or []:
            if not isinstance(item, dict):
                continue
            existing.append({'segment_id': item.get('segment_id') or '',
                             'shot': item.get('shot') or '',
                             'frame': item.get('frame'),
                             'image_no': item.get('image_no') or '',
                             'asset_id': item.get('asset_id') or item.get('id') or '',
                             'version': item.get('version')})
    return context, existing


def submission_template(mcp, db, project_id, episode_id, *, run=None):
    """按本集采用版本生成备图交稿模板和逐项检查清单；只读，不写任何实体。

    系统负责回填项目、集、采用版本、生成段、镜号和帧序范围；图号、用途、提示词、
    参考图、路线与检查结论由作者按业务判断填写。模板里的检查项顺序即本次配置口径。
    传入轮次（run）时额外回填执行身份与本批次已有素材编号，便于 Agent 直接套用。
    """
    drama = mcp.drama
    episode = db.get(Entity, episode_id)
    if episode is None or episode.kind != 'drama_episode' or episode.status == 'deleted':
        raise DramaError('NOT_FOUND', '集不存在或已移除', 404)
    if episode.parent != project_id:
        raise DramaError('SCOPE_MISMATCH', '该集不属于指定项目', 409)
    ctx = _context(mcp, db, episode_id, run)
    positions = [item for item in pipeline_images.plan_items(drama, db, episode_id)
                 if item['status'] == 'to_prepare' and item['segment_ids']]
    context, existing = _template_context(run)
    segment_list = _segment_list_record(ctx)
    return {'project_id': project_id, 'episode_id': episode_id, 'stage': 'image_prepare',
            'adopted': {'storyboard': ctx['storyboard_adoption'],
                        'image_plan': ctx['image_plan_adoption']},
            'segments': _template_segments(ctx, drama, db, episode_id),
            'segment_list': segment_list,
            'segment_list_version': segment_list['opening']['version'],
            'checks': list(IMAGE_CHECKS),
            'route_categories': sorted(IMAGE_ROUTE_CATEGORIES),
            'request_template': _request_template(),
            'image_workflows': image_workflow_choices(drama.list_image_workflows(db)),
            'waiting_template': _waiting_template(),
            'positions': positions,
            'run_id': context['run_id'], 'task_id': context['task_id'],
            'conversation': context['conversation'], 'owner': context['owner'],
            'author': context['author'], 'existing': existing,
            'bound_fields': ['project_id', 'episode_id', 'segment_id', 'segment_code', 'shot',
                             'frame', 'document_id', 'checks', 'route_categories'],
            'unbound_fields': ['image_no', 'type', 'cat1', 'owner', 'need', 'desc', 'gen_prompt',
                               'gen_mode', 'image_workflow_id', 'references', '图号绑定表', '路线记录',
                               '生成前检查表', 'grid', 'camera', 'white_model_capture_id',
                               'asset_purpose'],
            'missing': ctx['missing'],
            'note': '采用版本与生成段由平台回填；图号绑定表、路线记录和生成前检查表须逐图填写，'
                    '未核实的检查项走等待清单。'}


def _fallback_template(project_id, episode_id, message):
    return {'project_id': project_id, 'episode_id': episode_id, 'stage': 'image_prepare',
            'adopted': {'storyboard': None, 'image_plan': None}, 'segments': [],
            'segment_list': {'opening': {'version': '', 'count': 0},
                             'checked': {'version': '', 'count': 0},
                             'changed': False, 'changes': []},
            'segment_list_version': '',
            'checks': list(IMAGE_CHECKS),
            'route_categories': sorted(IMAGE_ROUTE_CATEGORIES),
            'request_template': _request_template(),
            'waiting_template': _waiting_template(),
            'positions': [], 'bound_fields': [], 'unbound_fields': [],
            'missing': [message], 'note': message}


def _template_safe(mcp, db, project_id, episode_id, run=None):
    try:
        return submission_template(mcp, db, project_id, episode_id, run=run)
    except DramaError as exc:
        return _fallback_template(project_id, episode_id, exc.message)


# ---------------------------------------------------------------- 校验
def _payload_container(payload):
    if payload is None:
        return {}
    if isinstance(payload, list):
        return {'requests': payload}
    return payload if isinstance(payload, dict) else {}


def _reference_states(ctx, db, references):
    """逐张参考图的来源状态：已出图的可作为本次实际输入，未出图的记来源需求与缺项。

    素材需求创建时自带一条无文件占位素材，占位不算成品；以 adoption 的生效口径判断，
    交付阶段再按轮次冻结的可用素材清单核对。返回 {下标: 状态}，problem 为空表示就绪。
    """
    states = {}
    for index, ref in enumerate(references):
        if not isinstance(ref, dict):
            continue
        request_id = _text(ref.get('request_id'))
        if not request_id:
            states[index] = {'request_id': '', 'dependency': None, 'ready': False,
                             'asset_id': '', 'problem': ''}
            continue
        dependency = db.get(Entity, request_id)
        state = {'request_id': request_id, 'dependency': dependency, 'ready': False,
                 'asset_id': '', 'problem': ''}
        if (dependency is None or dependency.kind != 'drama_asset_request'
                or dependency.status in ('deleted', 'ignored')):
            state['problem'] = 'missing'
        elif (dependency.data or {}).get('project_id') != ctx['project'].id:
            state['problem'] = 'scope'
        else:
            image = adoption.request_image(dependency.data or {})
            asset_id = (image or {}).get('asset_id') or ''
            ready = bool(image and adoption.request_effective(dependency.data or {},
                                                              dependency.status))
            asset = db.get(Entity, asset_id) if asset_id else None
            if asset is None or asset.kind != 'drama_asset' or asset.status != 'active':
                ready = False
            elif ctx.get('frozen') and asset.id not in ctx['assets']:
                ready = False
            state.update(ready=ready, asset_id=asset_id if ready else '',
                         problem='' if ready else 'not_ready')
        states[index] = state
    return states


def _pending_material_source(ctx, state, reference_index):
    """一条待补料来源：写明缺的是哪条来源需求、哪个图号、缺什么和下一步。"""
    dependency = state.get('dependency')
    data = (dependency.data if dependency is not None else None) or {}
    source_no = _text(data.get('image_no'))
    source_need = _text(data.get('need')) or _text(data.get('name'))
    label = f'「{source_need or source_no or state.get("request_id")}」'
    number = f'（图号 {source_no}）' if source_no else ''
    return {'reference_index': reference_index + 1,
            'source_request_id': state.get('request_id'),
            'source_image_no': source_no, 'source_need': source_need,
            'source_status': dependency.status if dependency is not None else '',
            'missing': f'上游母版{label}{number}尚未出图，缺少可用的成品素材文件',
            'next_action': (f'等来源需求 {source_no or state.get("request_id")} 出图生效后，'
                            f'按第 {reference_index + 1} 张参考图补交实际素材')}


def _binding_tables(item):
    keys = []
    for key in item:
        if key in BINDING_KEYS or ('绑定' in str(key) and '表' in str(key)):
            keys.append(key)
    return keys


def _grid_issues(segment, grid, errors, issues, path, location):
    """段级拼图按格位校验；返回是否可用于后续位置判断。"""
    if not isinstance(grid, dict) or (grid.get('rows'), grid.get('columns')) not in ((2, 2), (2, 3)):
        _add(errors, issues, 'GRID_INVALID', f'{path}.grid', location,
             current=grid, expected='2×2 或 2×3 段级格图',
             reason='段级拼图须填写 2×2 或 2×3 格位映射',
             example='{"rows": 2, "columns": 2, "cells": [...]}',
             fix='按平台格位清单填写行列数、每格镜号与用途')
        return False
    rows, columns = grid['rows'], grid['columns']
    cells = grid.get('cells')
    shots = _coverage_shots(segment)
    if not isinstance(cells, list) or len(cells) != rows * columns:
        _add(errors, issues, 'GRID_CELLS', f'{path}.grid.cells', location,
             current=len(cells) if isinstance(cells, list) else cells,
             expected=f'{rows * columns} 个格位',
             reason='段级拼图每个格位都要指定一个镜号',
             example='cells 每项填写 row、column、shot、purpose',
             fix='补齐每个格位的行、列、镜号和用途')
        return False
    seen, used, ok = set(), set(), True
    for index, cell in enumerate(cells):
        cell_path = f'{path}.grid.cells[{index}]'
        if not isinstance(cell, dict):
            ok = False
            _add(errors, issues, 'GRID_CELL', cell_path, location, current=cell,
                 expected='包含 row、column、shot、purpose 的对象',
                 reason='每个格位须按对象填写', example='{"row": 1, "column": 1, "shot": "S01", "purpose": "…"}',
                 fix='按格位补填行、列、镜号和用途')
            continue
        row, column = cell.get('row'), cell.get('column')
        shot = cell.get('shot')
        purpose = _text(cell.get('purpose'))
        if (type(row) is not int or type(column) is not int
                or not 1 <= row <= rows or not 1 <= column <= columns
                or (row, column) in seen or not isinstance(shot, str) or not shot.strip()
                or (shots and shot not in shots) or not purpose):
            ok = False
            _add(errors, issues, 'GRID_CELL', cell_path, location, current=cell,
                 expected=f'行 1..{rows}、列 1..{columns}、镜号属于本段、用途非空',
                 reason='格位重复、越界、镜号不属于该生成段或用途为空',
                 example=f'{{"row": 1, "column": 1, "shot": "{shots[0] if shots else "S01"}", "purpose": "…"}}',
                 fix='按本段实际镜号逐格修正，不能留空或重复')
            continue
        seen.add((row, column))
        used.add(shot)
    if ok and shots and used != set(shots):
        missing = '、'.join(shot for shot in shots if shot not in used)
        _add(errors, issues, 'GRID_SHOT_MISSING', f'{path}.grid.cells', location,
             current=sorted(used), expected=shots,
             reason=f'格位映射没有覆盖本段全部镜号：{missing}',
             example='每个镜号至少占一个格位',
             fix='按本段实际镜号补齐格位，不能漏镜')
        ok = False
    return ok


def _validate_request(ctx, db, mcp, index, item, errors, issues, seen_numbers, seen_frames,
                      existing_by_no, existing_by_position, *, delivery=False,
                      alias_log=None, pending_log=None):
    """校验一条生图需求；delivery 为备图交付口径，普通登记允许引用未出图母版。

    delivery 口径下来源未出图的项不进 requests，改列待补料清单并写明来源与缺项；
    普通登记保留来源需求引用，交付时再要求补交实际素材。
    """
    path = f'requests[{index}]'
    location = f'第 {index + 1} 条生图需求'
    if not isinstance(item, dict):
        _add(errors, issues, 'REQUEST_INVALID', path, location, current=item,
             expected='一条生图需求对象', reason='生图需求须按逐项对象填写',
             example='{"segment_id": "…", "shot": "S01", "frame": 1, "image_no": "pic-1", …}',
             fix='把该条改成对象后再提交')
        return None
    before, issue_before = len(errors), len(issues)
    # 英文别名归一到中文口径；只有别名时按别名内容继续校验，中英同现且内容不同才报冲突。
    item, alias_notes, alias_conflicts = resolve_aliases(item)
    if alias_log is not None:
        alias_log.extend({'path': path, **note} for note in alias_notes)
    for conflict in alias_conflicts:
        _add(errors, issues, 'ALIAS_CONFLICT', f'{path}.{conflict["field"]}', location,
             current=conflict['current'], expected=conflict['expected'],
             reason='中文字段与英文别名同时出现且内容不同，不能判断以哪一份为准',
             example='中英字段只保留一份，或改成完全相同的内容',
             fix='核对后只保留一份中文字段；两份内容确实不同时先合并成一版再交')
    image_no = _text(item.get('image_no'))
    if image_no:
        location = f'第 {index + 1} 条生图需求（图号 {image_no}）'
    segment_id = _text(item.get('segment_id'))
    reference = _segment_reference(ctx, db, mcp, item)
    segment = reference.get('segment')
    segment_id = reference.get('segment_id') or ('' if reference.get('problem') else segment_id)
    if not _text(item.get('segment_id')) and not _text(item.get('segment_code')):
        _add(errors, issues, 'SEGMENT_REQUIRED', f'{path}.segment_id', location,
             current=item.get('segment_id'), expected='本集生成段编号',
             reason='生图需求没有关联生成段',
             example='segment_id 填写本集实际生成段编号',
             fix='按本集采用规划选择实际生成段')
    elif reference.get('problem'):
        _add(errors, issues, 'SEGMENT_NOT_FOUND',
             f'{path}.{_segment_ref_field(item)}', location,
             current=_text(item.get('segment_id')) or _text(item.get('segment_code')),
             expected='本集未删除的生成段完整编号',
             reason=_segment_problem_reason(reference),
             example='segment_id 使用本集实际生成段完整编号',
             fix='按本轮段清单重新选择生成段，填写完整段编号；不要按前缀或镜号自动补位',
             extra=_segment_error_fields(reference))
    if item.get('segment_ids'):
        _add(errors, issues, 'SEGMENT_IDS_NOT_ALLOWED', f'{path}.segment_ids', location,
             current=item.get('segment_ids'), expected='只填 segment_id',
             reason='逐条生图需求只绑定一个生成段',
             example='"segment_id": "…"', fix='去掉 segment_ids，改用 segment_id')
    rtype = _text(item.get('type'))
    if not rtype:
        _add(errors, issues, 'TYPE_REQUIRED', f'{path}.type', location, current=item.get('type'),
             expected='素材类型', reason='没有填写素材类型',
             example='"type": "场景"', fix='按素材库实际类型填写')
    elif rtype == '声音':
        _add(errors, issues, 'SOUND_NOT_ALLOWED', f'{path}.type', location, current=rtype,
             expected='图片类素材类型', reason='备图环节只登记图片需求，声音素材不在这里登记',
             example='"type": "场景"', fix='声音需求请走素材需求入口；本处只交图片需求')
    elif rtype not in REQUEST_IMAGE_TYPES:
        _add(errors, issues, 'TYPE_INVALID', f'{path}.type', location, current=rtype,
             expected=list(REQUEST_IMAGE_TYPES), reason='素材类型不在素材需求允许的类型里',
             example='"type": "场景"', fix='按素材库实际类型填写；声音需求走素材需求入口')
    cat1 = _text(item.get('cat1'))
    if not cat1:
        _add(errors, issues, 'CAT1_REQUIRED', f'{path}.cat1', location, current=item.get('cat1'),
             expected='素材分类', reason='没有填写素材分类',
             example='"cat1": "场景"', fix='按素材库实际分类填写')
    elif rtype in ASSET_CATEGORIES and cat1 not in ASSET_CATEGORIES[rtype]:
        _add(errors, issues, 'CAT1_INVALID', f'{path}.cat1', location, current=cat1,
             expected=list(ASSET_CATEGORIES[rtype]), reason='素材分类不在该类型的允许值里',
             example=f'"cat1": "{ASSET_CATEGORIES[rtype][0]}"',
             fix='按素材库该类型的一级分类填写')
    owner = _text(item.get('owner'))
    roles = ctx.get('roles') or set()
    if rtype == '场景':
        if owner:
            _add(errors, issues, 'OWNER_NOT_ALLOWED', f'{path}.owner', location, current=owner,
                 expected='场景参考不设所属', reason='场景参考不需要填写所属',
                 example='去掉 owner', fix='删掉 owner；场景参考不设置所属')
    elif rtype in ('人物参考', '道具'):
        if not owner:
            _add(errors, issues, 'OWNER_REQUIRED', f'{path}.owner', location,
                 current=item.get('owner'), expected='本项目已有角色名称',
                 reason='人物参考和道具必须填写所属角色',
                 example='"owner": "主角名"', fix='填写本项目已有角色，没有时先创建角色')
        elif owner not in roles:
            _add(errors, issues, 'OWNER_UNKNOWN', f'{path}.owner', location, current=owner,
                 expected=sorted(roles), reason='所属角色不在本项目或已删除',
                 example='"owner": "本项目已有角色名"',
                 fix='填写本项目已有角色名称，没有时先用 create_role 创建')
    need = _text(item.get('need'))
    if not need:
        _add(errors, issues, 'NEED_REQUIRED', f'{path}.need', location, current=item.get('need'),
             expected='需求名称', reason='没有填写需求名称',
             example='"need": "峰顶远景"', fix='用一句话写清要生成什么画面')
    desc = _text(item.get('desc'))
    if not desc:
        _add(errors, issues, 'DESC_REQUIRED', f'{path}.desc', location, current=item.get('desc'),
             expected='画面说明', reason='没有填写画面说明',
             example='"desc": "峰顶远景，坡面台阶可见"', fix='补齐画面说明')
    gen_prompt = _text(item.get('gen_prompt'))
    if not gen_prompt:
        _add(errors, issues, 'PROMPT_REQUIRED', f'{path}.gen_prompt', location,
             current=item.get('gen_prompt'), expected='生图提示词正文',
             reason='没有填写生图提示词',
             example='"gen_prompt": "按图1的构造制作峰顶远景"', fix='补齐可执行的本图提示词')
    image_no = _text(item.get('image_no'))
    if not image_no:
        _add(errors, issues, 'IMAGE_NO_REQUIRED', f'{path}.image_no', location,
             current=item.get('image_no'), expected='本批唯一图号',
             reason='没有填写图号',
             example='"image_no": "pic-1"', fix='按本集图号规则填写且同批唯一')
    elif len(image_no) > IMAGE_NO_MAX_CHARS:
        _add(errors, issues, 'IMAGE_NO_TOO_LONG', f'{path}.image_no', location,
             current=image_no, expected=f'不超过 {IMAGE_NO_MAX_CHARS} 个字符',
             reason=f'图号超过素材库允许的 {IMAGE_NO_MAX_CHARS} 个字符',
             example='pic-01', fix='按素材库图号长度上限缩减')
    elif image_no in seen_numbers:
        _add(errors, issues, 'DUPLICATE_IMAGE_NO', f'{path}.image_no', location,
             current=image_no, expected='同批唯一图号',
             reason='同一批生图需求的图号重复',
             example='不同图位使用不同图号', fix='给每个图位换一个未使用的图号')
    else:
        seen_numbers.add(image_no)
    mode = item.get('gen_mode')
    if mode not in GENERATION_MODES:
        _add(errors, issues, 'GEN_MODE_INVALID', f'{path}.gen_mode', location, current=mode,
             expected='text_to_image、image_to_image 或 reference_to_image',
             reason='生成形式缺失或不受支持',
             example='"gen_mode": "reference_to_image"', fix='按本图实际生成形式填写')
    # 位置：正式镜帧或段级拼图
    shot = _text(item.get('shot'))
    frame = item.get('frame')
    grid = item.get('grid')
    position = None
    if segment is not None:
        coverage = _coverage_shots(segment)
        if shot:
            if shot not in coverage:
                _add(errors, issues, 'SHOT_NOT_IN_SEGMENT', f'{path}.shot', location,
                     current=shot, expected=coverage,
                     reason='镜号不在本生成段覆盖范围内',
                     example=f'"shot": "{coverage[0] if coverage else "S01"}"',
                     fix='按本段实际覆盖镜号填写')
            if frame is None:
                frame = 1
            if _frame(frame) is None or frame < 1:
                _add(errors, issues, 'FRAME_INVALID', f'{path}.frame', location, current=frame,
                     expected='从 1 开始的整数帧序',
                     reason='帧序须为从 1 开始的整数，不能为 0 或负数',
                     example='"frame": 1', fix='按分镜实际顺序填写正整数帧序')
            elif shot in coverage and frame > _shot_frames(segment, shot):
                limit = _shot_frames(segment, shot)
                _add(errors, issues, 'FRAME_OUT_OF_RANGE', f'{path}.frame', location,
                     current=frame, expected=[number for number in range(1, limit + 1)],
                     reason=f'帧序超出本镜登记的关键帧数量（最多 {limit} 帧）',
                     example='"frame": 1', fix='按本镜实际关键帧数量修正帧序')
            if grid not in (None, {}, []):
                _add(errors, issues, 'GRID_WITH_SHOT', f'{path}.grid', location, current=grid,
                     expected='段级拼图才填格位',
                     reason='正式镜帧需求不填段级格位清单',
                     example='去掉 grid，按镜号和帧序提交',
                     fix='单帧需求去掉 grid；段级拼图请留空镜号')
            if _frame(frame) is not None and frame >= 1:
                position = (segment_id, shot, frame)
        else:
            if frame is not None and frame != 1:
                _add(errors, issues, 'FRAME_INVALID', f'{path}.frame', location, current=frame,
                     expected='段级拼图不填帧序（或填 1）',
                     reason='段级拼图没有镜号，不能按帧序登记；格位由 grid 指定',
                     example='"frame": 1 或留空', fix='段级拼图删去大于 1 的帧序，格位写进 grid')
            if grid is None:
                _add(errors, issues, 'GRID_REQUIRED', f'{path}.grid', location, current=grid,
                     expected='2×2 或 2×3 格位映射',
                     reason='段级拼图没有提供格位清单',
                     example='{"rows": 2, "columns": 2, "cells": [...]}',
                     fix='留空镜号时须提交完整格位清单')
            else:
                _grid_issues(segment, grid, errors, issues, path, location)
            position = (segment_id, '', None)
    elif shot:
        if frame is None:
            frame = 1
        position = (segment_id, shot, frame)
    if position is not None:
        if position in seen_frames:
            _add(errors, issues, 'DUPLICATE_FRAME', f'{path}.frame', location,
                 current=[position[1] or '段级拼图', position[2]],
                 expected='同一镜帧只交一条需求',
                 reason='同一段内镜号与帧序重复登记',
                 example='同镜多帧请分别填写不同帧序',
                 fix='合并重复需求或按实际帧序区分；同镜多帧不能都写成 1')
        else:
            seen_frames.add(position)
    # 参考图与逐图图号绑定表：真实输入按参考顺序从 1 编号，总表不能替代逐项表。
    # 登记阶段允许引用尚未出图的母版需求；备图交付阶段这类项改列待补料并写明来源。
    tables = _binding_tables(item)
    table = item.get('图号绑定表')
    if len(tables) > 1:
        values = [(key, item.get(key)) for key in tables]
        if len({_canonical(value) for _, value in values}) > 1:
            differences = []
            for key, value in values:
                rows = value if isinstance(value, list) else []
                differences.append({'key': key, 'rows': len(rows),
                                    'order': [row.get('order') if isinstance(row, dict) else None
                                              for row in rows],
                                    'assets': [row.get('asset_id') if isinstance(row, dict)
                                               else None for row in rows]})
            _add(errors, issues, 'MULTIPLE_BINDING_TABLES', path, location,
                 current=differences, expected='只保留一份「图号绑定表」且内容一致',
                 reason='同一请求出现内容不一致的多份绑定表或汇总表，不能任选一份',
                 example='只在 requests[i] 内填「图号绑定表」',
                 fix='逐项比对多份表的行数、序号和素材编号差异，合并成一份与真实参考顺序一致的逐图表')
        if table is None:
            table = values[0][1]
    references = item.get('references')
    if references is None:
        references = []
    if not isinstance(references, list):
        _add(errors, issues, 'REFERENCES_INVALID', f'{path}.references', location,
             current=references, expected='参考图列表',
             reason='参考图须按列表逐项填写',
             example='references: [{"asset_id": "…", "purpose": "白模截图"}]',
             fix='把参考图改成列表；没有参考图交空列表')
        references = []
    main_image = item.get('main_image')
    if main_image and references:
        _add(errors, issues, 'MAIN_IMAGE_CONFLICT', f'{path}.main_image', location,
             current=main_image, expected='主参考与逐张参考图二选一',
             reason='主参考图片编号和逐张参考图只允许选择一种',
             example='只用 references 逐张写参考图', fix='删掉 main_image，改用 references')
    reference_states = _reference_states(ctx, db, references)
    pending_refs = [index for index in sorted(reference_states)
                    if reference_states[index].get('problem') == 'not_ready']
    deliverable_refs = [index for index in range(len(references)) if index not in pending_refs]
    expected_bindings = len(deliverable_refs) if references else (1 if main_image else 0)
    prompt_slots = len(references) if references else (1 if main_image else 0)
    pending_material = [_pending_material_source(ctx, reference_states[index], index)
                        for index in pending_refs]
    # 交付阶段：来源未出图的项不进本次 requests，改列待补料并写明缺哪条来源需求；
    # 不伪造素材编号、不用空绑定表绕过，也不把整篇判成结构错误。
    defer_material = delivery and bool(pending_refs)
    bindings, binding_ok = [], True
    if not defer_material:
        if table is None and pending_refs:
            # 登记阶段引用未出图母版时，本次没有可绑定的实际输入：按空表登记并保留来源引用。
            table = []
        if not isinstance(table, list):
            binding_ok = False
            if table is None:
                _add(errors, issues, 'BINDING_TABLE_MISSING', f'{path}.图号绑定表', location,
                     current=sorted(item), expected='逐图「图号绑定表」，无参考图交空数组',
                     reason='缺少逐图图号绑定表，不能用汇总表或说明代替',
                     example='"图号绑定表": [{"number": 1, "order": 1, "asset_id": "…", '
                             '"purpose": "白模截图", "version": 1}]',
                     fix='按参考图顺序逐张填写；确无参考图时显式交空数组')
            else:
                _add(errors, issues, 'BINDING_TABLE_INVALID', f'{path}.图号绑定表', location,
                     current=table, expected='列表',
                     reason='图号绑定表须为列表；无参考图时交空数组',
                     example='"图号绑定表": []', fix='按逐张参考图整理成列表')
        else:
            if len(table) > 8:
                binding_ok = False
                _add(errors, issues, 'BINDING_TOO_MANY', f'{path}.图号绑定表', location,
                     current=len(table), expected='最多 8 张',
                     reason='图号绑定表超出单次参考图上限',
                     example='按实际参考图精简到 8 张以内', fix='拆分或减少参考图')
            if len(table) != expected_bindings:
                binding_ok = False
                _add(errors, issues, 'BINDING_COUNT', f'{path}.图号绑定表', location,
                     current=len(table), expected=expected_bindings,
                     reason='图号绑定表数量与实际传入参考图数量不同',
                     example=f'实际可绑定参考图 {expected_bindings} 张时绑定表应有 '
                             f'{expected_bindings} 行',
                     fix='逐张核对实际输入，补足或删去多余绑定行')
            for row_index, row in enumerate(table):
                row_path = f'{path}.图号绑定表[{row_index}]'
                if not isinstance(row, dict):
                    binding_ok = False
                    _add(errors, issues, 'BINDING_ROW', row_path, location, current=row,
                         expected='包含 number、order、asset_id、purpose、version 的对象',
                         reason='绑定表每行须按对象填写',
                         example='{"number": 1, "order": 1, "asset_id": "…", "purpose": "…", "version": 1}',
                         fix='按参考顺序逐行补全')
                    continue
                number, order = row.get('number'), row.get('order')
                if (type(number) is not int or type(order) is not int
                        or number != row_index + 1 or order != row_index + 1):
                    binding_ok = False
                    _add(errors, issues, 'BINDING_ORDER', row_path, location,
                         current={'number': number, 'order': order},
                         expected={'number': row_index + 1, 'order': row_index + 1},
                         reason='图号与实际传入顺序须从 1 开始逐张对应',
                         example=f'"number": {row_index + 1}, "order": {row_index + 1}',
                         fix='按实际参考顺序从 1 重新编号，不要跳号或倒序')
                version = row.get('version')
                if type(version) is not int or isinstance(version, bool) or version < 1:
                    binding_ok = False
                    _add(errors, issues, 'BINDING_VERSION', f'{row_path}.version', location,
                         current=version, expected='实际采用版本（正整数）',
                         reason='图号绑定表须填写参考图的实际采用版本',
                         example='"version": 1', fix='按素材实际采用版本填写')
                if not _text(row.get('asset_id')):
                    binding_ok = False
                    _add(errors, issues, 'BINDING_ASSET', f'{row_path}.asset_id', location,
                         current=row.get('asset_id'), expected='系统素材编号',
                         reason='图号绑定表缺少参考图素材编号',
                         example='"asset_id": "…"', fix='按实际参考图填写素材编号')
                if not _text(row.get('purpose')):
                    binding_ok = False
                    _add(errors, issues, 'BINDING_PURPOSE', f'{row_path}.purpose', location,
                         current=row.get('purpose'), expected='参考用途',
                         reason='图号绑定表缺少参考用途',
                         example='"purpose": "白模截图"', fix='写清这张参考图在本图的用途')
                bindings.append(row)
    # 提示词图号与真实输入一致：交付阶段严格 1..N；登记阶段允许尚未出图的母版图号先出现。
    if (not defer_material and gen_prompt and isinstance(table, list) and binding_ok):
        numbers = {int(value) if value.isascii() else CHINESE_NUMBERS.get(value)
                   for value in PROMPT_NUMBER.findall(gen_prompt)}
        numbers = {number for number in numbers if number}
        if pending_refs:
            out_of_range = numbers - set(range(1, prompt_slots + 1))
            if out_of_range:
                _add(errors, issues, 'PROMPT_NUMBERS', f'{path}.gen_prompt', location,
                     current=sorted(numbers), expected=sorted(range(1, prompt_slots + 1)),
                     reason='生图提示词引用了不存在的图号',
                     example='提示词只引用实际参考图的图号，按 1..N 连续编号',
                     fix='按本次实际参考顺序改写提示词图号，不要写成不存在的图号')
        elif numbers != set(range(1, len(table) + 1)):
            _add(errors, issues, 'PROMPT_NUMBERS', f'{path}.gen_prompt', location,
                 current=sorted(numbers), expected=sorted(range(1, len(table) + 1)),
                 reason='生图提示词中的图号与图号绑定表不一致',
                 example='提示词只引用实际传入的图号，按 1..N 连续编号',
                 fix='按本次实际参考顺序改写提示词图号，不要写成不存在的图号')
    if mode in GENERATION_MODES:
        has_reference = bool(references) or bool(main_image)
        if has_reference != (mode != 'text_to_image'):
            _add(errors, issues, 'GEN_MODE_MISMATCH', f'{path}.gen_mode', location,
                 current=mode, expected='文生图不填参考图；图生图或参考生图必须有参考图',
                 reason='生图形式与实际采用参考图不一致',
                 example='"gen_mode": "reference_to_image" 且参考图非空',
                 fix='按实际输入修正生成形式或参考图')
    # 参考图来源与版本
    normalized_references = []
    binding_slots = list(deliverable_refs)
    for ref_index, ref in enumerate(references):
        ref_path = f'{path}.references[{ref_index}]'
        if not isinstance(ref, dict):
            _add(errors, issues, 'REFERENCE_INVALID', ref_path, location, current=ref,
                 expected='包含 asset_id 或 request_id 及 purpose 的对象',
                 reason='每张参考图须按对象填写',
                 example='{"asset_id": "…", "purpose": "白模截图"}',
                 fix='按实际参考图逐张补齐')
            continue
        asset_id, request_id = _text(ref.get('asset_id')), _text(ref.get('request_id'))
        purpose = _text(ref.get('purpose'))
        if bool(asset_id) == bool(request_id):
            _add(errors, issues, 'REFERENCE_SOURCE', ref_path, location,
                 current={'asset_id': asset_id, 'request_id': request_id},
                 expected='素材编号或已完成生图需求编号，二选一',
                 reason='每张参考图须且只须填写素材编号或已完成生图需求编号',
                 example='{"asset_id": "…", "purpose": "…"}',
                 fix='已有成品直接填素材编号；依赖前一张图时填该生图需求编号')
        if not purpose:
            _add(errors, issues, 'REFERENCE_PURPOSE', f'{ref_path}.purpose', location,
                 current=ref.get('purpose'), expected='参考用途',
                 reason='参考图没有填写用途',
                 example='"purpose": "白模截图"', fix='写清这张参考图在本图的用途')
        resolved_id = asset_id
        state = reference_states.get(ref_index) or {}
        if request_id:
            problem = state.get('problem')
            if problem == 'missing':
                _add(errors, issues, 'REFERENCE_REQUEST_MISSING', f'{ref_path}.request_id',
                     location, current=request_id, expected='本集有效生图需求编号',
                     reason='参考图依赖的生图需求不存在或已移除',
                     example='request_id 使用本集实际需求编号',
                     fix='改为已出图的素材编号，或先登记上游需求')
                resolved_id = ''
            elif problem == 'scope':
                _add(errors, issues, 'REFERENCE_SCOPE', f'{ref_path}.request_id', location,
                     current=request_id, expected='本项目的生图需求',
                     reason='参考图依赖不属于当前项目',
                     example='request_id 使用本项目已出图需求',
                     fix='换成本项目可读的参考图')
                resolved_id = ''
            elif problem == 'not_ready':
                # 来源未出图不按格式错误拦整篇：登记保留来源需求引用，交付阶段列待补料。
                resolved_id = ''
            else:
                resolved_id = state.get('asset_id') or ''
        asset = db.get(Entity, resolved_id) if resolved_id else None
        if resolved_id and (asset is None or asset.kind != 'drama_asset'):
            _add(errors, issues, 'REFERENCE_ASSET_MISSING', ref_path, location,
                 current=resolved_id, expected='素材库中的图片素材编号',
                 reason='参考图素材不存在',
                 example='asset_id 使用本集素材库编号',
                 fix='按本集实际可读素材重新选择')
            continue
        if asset is not None:
            frozen = ctx['assets'].get(asset.id)
            if ctx['frozen'] and frozen is None:
                _add(errors, issues, 'REFERENCE_NOT_AVAILABLE', ref_path, location,
                     current=asset.id, expected='本次开工冻结的可用素材',
                     reason='参考图不在本次开工时核定的可用素材中',
                     example='按开工时实际可用素材重新选择',
                     fix='重新开工取得最新可用素材，或换用冻结清单内的素材')
            if asset.status != 'active' or asset.parent != ctx['project'].id:
                _add(errors, issues, 'REFERENCE_UNAVAILABLE', ref_path, location,
                     current=asset.id, expected='本项目启用中的素材',
                     reason='参考图素材不属于当前项目或已停用',
                     example='选本项目启用中的图片素材', fix='按本项目可用素材重新选择')
            elif frozen is not None and frozen.get('version') != asset.version:
                _add(errors, issues, 'REFERENCE_STALE', ref_path, location,
                     current=asset.version, expected=frozen.get('version'),
                     reason='参考图采用版本已变化，请按开工时的版本核对',
                     example='按当前采用版本重新核对参考图',
                     fix='重新读取素材与采用版本后再提交')
            media_key = ((frozen or {}).get('media_key') or asset.data.get('media_key') or '')
            if not (asset.data.get('mime') or '').startswith('image/'):
                _add(errors, issues, 'REFERENCE_NOT_IMAGE', ref_path, location,
                     current=asset.data.get('mime'), expected='图片文件',
                     reason='参考图不是可用的图片文件',
                     example='image/png、image/jpeg 等', fix='换成本项目可用图片素材')
            elif not _readable(mcp, media_key):
                _add(errors, issues, 'REFERENCE_FILE_MISSING', ref_path, location,
                     current=media_key, expected='可读取的采用文件',
                     reason='参考图文件缺失或为空',
                     example='先修复素材文件再提交', fix='按素材库实际文件重新上传或换图')
            # 绑定行只对应本次真实输入（按参考顺序），未出图母版不占绑定行。
            bound = {}
            if binding_slots and ref_index in binding_slots:
                slot = binding_slots.index(ref_index)
                if slot < len(bindings):
                    bound = bindings[slot]
            if bound and _text(bound.get('asset_id')) and asset is not None:
                bound_id = _text(bound.get('asset_id'))
                if bound_id != asset.id:
                    _add(errors, issues, 'BINDING_ASSET_MISMATCH', f'{ref_path}.asset_id',
                         location, current=bound_id, expected=asset.id,
                         reason='图号绑定表的素材编号与实际参考图不一致',
                         example='绑定表按实际参考图逐张填写',
                         fix='按实际传入顺序重排绑定表，不能任选一份')
                elif _text(bound.get('purpose')) and _text(bound.get('purpose')) != purpose:
                    _add(errors, issues, 'BINDING_PURPOSE_MISMATCH',
                         f'{ref_path}.purpose', location,
                         current=bound.get('purpose'), expected=purpose,
                         reason='图号绑定表的参考用途与实际参考图不一致',
                         example='绑定表用途与参考图用途逐张一致',
                         fix='按实际用途修正绑定表')
                bound_version = bound.get('version')
                if type(bound_version) is int and bound_version != asset.version:
                    _add(errors, issues, 'BINDING_VERSION_STALE', f'{ref_path}.asset_id',
                         location, current=bound_version, expected=asset.version,
                         reason='图号绑定表填写的采用版本与当前素材版本不一致',
                         example=f'"version": {asset.version}',
                         fix='按当前采用版本填写，不能沿用旧版本')
        if 'repaint_base' in ref and type(ref['repaint_base']) is not bool:
            _add(errors, issues, 'REPAINT_BASE_INVALID', f'{ref_path}.repaint_base', location,
                 current=ref['repaint_base'], expected='true 或 false',
                 reason='需明确这一张是否作为重绘底图',
                 example='"repaint_base": true', fix='填写布尔值')
        normalized_references.append({
            'asset_id': '' if request_id else (asset.id if asset is not None else ''),
            'request_id': request_id,
            'purpose': purpose,
            'white_model_capture_id': _text(ref.get('white_model_capture_id')),
            **({'repaint_base': ref['repaint_base']} if 'repaint_base' in ref else {})})
    if pending_material and delivery:
        # 交付阶段：本项列为待补料，不进本次交付；逐项写明缺哪条来源需求、缺什么。
        missing = [source['missing'] for source in pending_material]
        if pending_log is not None:
            pending_log.append({
                'image_no': image_no, 'location': location, 'segment_id': segment_id,
                'shot': shot, 'frame': frame if shot else None,
                'reason': '；'.join(missing), 'sources': pending_material,
                'next_action': '把本项移到 waiting（待补料）并写明来源需求；'
                               '来源出图后按同一图位续交'})
        _add(errors, issues, 'PENDING_MATERIAL', path, location,
             current={'image_no': image_no, 'missing': missing},
             expected='参考图来源需求均已出图，或把本项移到 waiting 待补料清单',
             reason='；'.join(missing),
             example='{"segment_id": "…", "shot": "…", "frame": 1, '
                     '"reason": "待上游母版 pic-01 出图"}',
             fix='把本项从 requests 移到 waiting，写明来源需求图号与所缺素材；'
                 '来源出图后按同一图位续交，不要伪造素材编号或用空表绕过',
             status=409)
    # 路线记录
    route = item.get('路线记录')
    category = ''
    if not isinstance(route, dict):
        _add(errors, issues, 'ROUTE_MISSING', f'{path}.路线记录', location, current=route,
             expected='包含 category、world_tier、skill、reason 的对象',
             reason='缺少路线记录',
             example='"路线记录": {"category": "G", "world_tier": "四档", "skill": "文生图", "reason": "空场"}',
             fix='按本镜实际路线补填')
    else:
        category = route.get('category')
        if not isinstance(category, str) or category not in IMAGE_ROUTE_CATEGORIES:
            _add(errors, issues, 'ROUTE_CATEGORY', f'{path}.路线记录.category', location,
                 current=category, expected=sorted(IMAGE_ROUTE_CATEGORIES),
                 reason='路线类别缺失或不在本次配置的类别中',
                 example='"category": "G"', fix='按《规划判定》类别表填写实际类别')
        for key, label in (('world_tier', '场景档位'), ('skill', '适用 Skill'),
                           ('reason', '路线判定依据')):
            if not _text(route.get(key)):
                _add(errors, issues, 'ROUTE_FIELD', f'{path}.路线记录.{key}', location,
                     current=route.get(key), expected=f'{label}（非空）',
                     reason=f'路线记录缺少{label}',
                     example=f'"{key}": "…"', fix='按本镜已确定的路线补齐')
    # 生成前检查表
    checklist = item.get('生成前检查表')
    if not isinstance(checklist, dict):
        _add(errors, issues, 'CHECKLIST_MISSING', f'{path}.生成前检查表', location,
             current=checklist, expected='按本次配置逐项填写 result 和 evidence',
             reason='缺少生成前检查表',
             example='"生成前检查表": {name: {"result": "passed", "evidence": "…"}}',
             fix='按模板逐项填写；未核实项走等待清单')
    else:
        extra = [key for key in checklist if key not in IMAGE_CHECKS]
        if extra:
            _add(errors, issues, 'CHECKLIST_UNKNOWN', f'{path}.生成前检查表', location,
                 current=extra, expected=list(IMAGE_CHECKS),
                 reason='检查表含有本次配置以外的检查项',
                 example='按模板给出的检查项逐项填写',
                 fix='删去多余检查项，按本次配置逐项核对')
        for name in IMAGE_CHECKS:
            check = checklist.get(name)
            if not isinstance(check, dict):
                _add(errors, issues, 'CHECK_MISSING', f'{path}.生成前检查表.{name}', location,
                     current=check, expected='{"result": "passed/not_applicable", "evidence": "…"}',
                     reason=f'生成前检查表「{name}」没有完成检查',
                     example=f'"{name}": {{"result": "passed", "evidence": "实际核对依据"}}',
                     fix='补做该项检查并写明依据；无法核实的内容放进等待清单')
                continue
            result = check.get('result')
            if result not in ('passed', 'not_applicable'):
                _add(errors, issues, 'CHECK_RESULT', f'{path}.生成前检查表.{name}.result',
                     location, current=result, expected=['passed', 'not_applicable'],
                     reason=f'生成前检查表「{name}」结论缺失或不符合要求',
                     example='"result": "passed"',
                     fix='按实际核对结果填写；存在冲突或未核实的走等待清单')
            if not _text(check.get('evidence')):
                _add(errors, issues, 'CHECK_EVIDENCE', f'{path}.生成前检查表.{name}.evidence',
                     location, current=check.get('evidence'), expected='实际依据',
                     reason=f'生成前检查表「{name}」没有填写实际依据',
                     example='"evidence": "采用分镜 S01 与白模截图核对"',
                     fix='写明实际核对到的依据，不能为空或用占位文字')
    # 白模截图证据
    capture_ids = []
    for ref in normalized_references:
        if ref.get('white_model_capture_id'):
            capture_ids.append(ref['white_model_capture_id'])
    for ref_index, ref in enumerate(references):
        if isinstance(ref, dict) and ref.get('white_model_capture_id') not in (None, ''):
            capture_id = ref.get('white_model_capture_id')
            if not isinstance(capture_id, str):
                _add(errors, issues, 'WHITE_CAPTURE_INVALID',
                     f'{path}.references[{ref_index}].white_model_capture_id', location,
                     current=capture_id, expected='已登记的白模截图编号',
                     reason='白模截图编号须为文字', example='"white_model_capture_id": "…"',
                     fix='填写已登记的白模截图编号')
    own_capture = item.get('white_model_capture_id')
    if own_capture not in (None, ''):
        if not isinstance(own_capture, str):
            _add(errors, issues, 'WHITE_CAPTURE_INVALID', f'{path}.white_model_capture_id',
                 location, current=own_capture, expected='已登记的白模截图编号',
                 reason='白模截图编号须为文字', example='"white_model_capture_id": "…"',
                 fix='填写已登记的白模截图编号')
        else:
            capture_ids.append(own_capture)
    white_hint = any(any(label in _text(ref.get('purpose')).lower() for label in WHITE_CAPTURE_HINTS)
                     for ref in references if isinstance(ref, dict))
    if category == 'A' or white_hint or capture_ids:
        pool = _white_capture_pool(ctx, db, segment) if segment is not None else {}
        known = set(pool)
        declared = set(capture_ids)
        if declared - known:
            _add(errors, issues, 'WHITE_CAPTURE_NOT_FOUND', f'{path}.white_model_capture_id',
                 location, current=sorted(declared - known), expected='本镜帧已登记的白模截图',
                 reason='白模截图不是本镜帧已登记的核对证据',
                 example='按本镜帧重新登记白模截图', fix='核对白模截图所属生成段、镜号和帧序')
        if category == 'A' and not declared:
            _add(errors, issues, 'WHITE_CAPTURE_REQUIRED', f'{path}.路线记录.category', location,
                 current=category, expected='至少一张本镜帧白模截图证据',
                 reason='A 类白模出成片须提供本镜帧白模截图证据',
                 example='references 中填白模截图并带 white_model_capture_id',
                 fix='补拍并登记本镜帧白模截图，或改走不需要白模的路线')
    raw_workflow_id = item.get('image_workflow_id')
    workflow_id = _text(raw_workflow_id)
    workflow = standard_image_workflow(workflow_id)
    if workflow is None and workflow_id:
        workflow = db.get(Entity, workflow_id)
    if raw_workflow_id in (None, ''):
        workflow = planned_image_workflow(mode, category, cat1, normalized_references)
    if (raw_workflow_id not in (None, '') and workflow is None
            or workflow is not None and (
                workflow.kind != 'drama_image_workflow' or workflow.status != 'active'
                or workflow.data.get('gen_mode') != mode or image_workflow_retired(workflow.data)
                or not workflow_accepts_route(workflow.data, category, cat1))):
        _add(errors, issues, 'IMAGE_WORKFLOW_INVALID', f'{path}.image_workflow_id', location,
             current=raw_workflow_id, expected='与生成形式相符且已启用的生图工作流编号',
             reason='指定工作流不存在、已停用或与本图生成形式不符',
             fix='从交稿模板的 image_workflows 里选择本图实际使用的工作流编号')
    elif workflow is not None:
        workflow_id = workflow.id
        try:
            check_image_reference_count(workflow.data, len(normalized_references))
        except ImageWorkflowError as exc:
            _add(errors, issues, 'IMAGE_REFERENCE_CAPACITY', f'{path}.references', location,
                 current=len(normalized_references), expected='工作流要求的参考图数量',
                 reason=str(exc), fix='按实际路线调整参考图和工作流编号')
        try:
            image_repaint_base_slot(workflow.data.get('workflow') or {}, normalized_references)
        except ImageWorkflowError as exc:
            _add(errors, issues, 'IMAGE_REPAINT_BASE_INVALID', f'{path}.references', location,
                 current=normalized_references, expected='标明实际重绘底图或仅借风格',
                 reason=str(exc), fix='在每张适用的参考图中填写 repaint_base')
    normalized = {
        'segment_id': segment_id, 'segment_ids': [segment_id] if segment_id else [],
        'shot': shot, 'frame': frame if shot else None,
        'image_no': image_no, 'type': rtype, 'cat1': cat1, 'need': need, 'desc': desc,
        'owner': owner,
        'gen_prompt': gen_prompt, 'gen_mode': mode,
        'negative_prompt': _text(item.get('negative_prompt')),
        'source_prompt': _text(item.get('source_prompt')),
        'references': normalized_references,
        '图号绑定表': [dict(row) for row in bindings if isinstance(row, dict)],
        '路线记录': route if isinstance(route, dict) else {},
        '生成前检查表': checklist if isinstance(checklist, dict) else {},
        'camera': item.get('camera'),
        'asset_purpose': _text(item.get('asset_purpose')),
        'white_model_capture_id': _text(own_capture),
        'image_workflow_id': workflow_id,
        'image_width': item.get('image_width'), 'image_height': item.get('image_height'),
        'grid': grid if grid not in (None, {}, []) else None,
        'pending_material': pending_material,
        '来源字段': [{'field': note['field'], 'source': note['source']}
                  for note in (alias_log or []) if note.get('path') == path],
        'resumed': False,
    }
    # 重复登记：相同内容命中已有正式需求时并入 resumed，不同内容要求按原需求修订
    candidates = []
    if image_no and image_no in existing_by_no:
        candidates.append(existing_by_no[image_no])
    if position is not None and position in existing_by_position:
        candidates.append(existing_by_position[position])
    unique = []
    for candidate in candidates:
        if candidate['request_id'] not in {item['request_id'] for item in unique}:
            unique.append(candidate)
    if unique:
        comparable = _comparable_from_normalized(normalized)
        same = []
        for item in unique:
            existing = _comparable_from_entity(db, item)
            if existing is None:
                continue
            # 老回执未选模板时仍可只读沿用。补填或更换工作流编号须走原需求的修订。
            comparison = comparable if raw_workflow_id not in (None, '') else {
                **comparable, 'image_workflow_id': existing['image_workflow_id']}
            if existing == comparison:
                same.append((item, existing['image_workflow_id']))
        if same:
            normalized['resumed'] = True
            normalized['resumed_request_id'] = same[0][0]['request_id']
            normalized['image_workflow_id'] = same[0][1]
        else:
            _add(errors, issues, 'REQUEST_EXISTS', path, location,
                 current=[{'request_id': item['request_id'],
                           'image_no': item.get('image_no')} for item in unique],
                 expected='已有需求只按原需求修订，不重复新建',
                 reason='该图号或镜帧已有内容不同的正式生图需求',
                 example=f'用 update_asset_request 按需求 {unique[0]["request_id"]} 修改',
                 fix='先按集回读现有需求；内容确需变更时用 write_drama 的 '
                     'update_asset_request 按现有需求编号修订，不要另建平行需求')
    elif image_no and image_no in (ctx.get('image_numbers') or set()):
        _add(errors, issues, 'IMAGE_NO_TAKEN', f'{path}.image_no', location,
             current=image_no, expected='本项目尚未使用的图号',
             reason='该图号已被本项目其他素材需求或素材占用',
             example='"image_no": "pic-07"', fix='换一个本项目尚未使用的图号')
    # 每条问题都带上图号和位置，报告可直接点名到具体图位，不用作者自己猜是哪一条。
    for error in errors[before:]:
        error.setdefault('image_no', image_no)
        text = error.get('location') or ''
        if image_no and '（图号' not in text:
            error['location'] = f'{text}（图号 {image_no}）'
    for issue in issues[issue_before:]:
        issue.setdefault('image_no', image_no)
    if len(errors) != before:
        return None
    return normalized


def _comparable_from_data(data):
    data = data or {}
    return {
        'segment_ids': [(data.get('segment_ids') or [None])[0]],
        'shot': data.get('shot') or '',
        'frame': data.get('frame') if data.get('frame') is not None else (
            1 if data.get('shot') else None),
        'image_no': data.get('image_no') or '',
        'gen_prompt': data.get('gen_prompt') or '',
        'gen_mode': data.get('gen_mode') or '',
        'image_workflow_id': data.get('image_workflow_id') or '',
        'negative_prompt': data.get('negative_prompt') or '',
        'source_prompt': data.get('source_prompt') or '',
        'purpose': data.get('asset_purpose') or data.get('cat1') or '',
        'owner': data.get('owner') or '',
        'references': [[ref.get('asset_id') or ref.get('request_id'), ref.get('purpose') or '', ref.get('repaint_base')]
                       for ref in data.get('references') or [] if isinstance(ref, dict)],
        'grid': _canonical(_sorted_grid(data.get('pipeline_grid'))) or None,
        'camera': _canonical(data.get('pipeline_camera')) or None,
    }


def _comparable_from_entity(db, item):
    row = db.get(Entity, item.get('request_id'))
    if row is None or row.kind != 'drama_asset_request':
        return None
    return _comparable_from_data(row.data)


def _comparable_from_normalized(normalized):
    references = [[ref.get('asset_id') or ref.get('request_id'), ref.get('purpose') or '', ref.get('repaint_base')]
                  for ref in normalized.get('references') or []]
    return {
        'segment_ids': normalized.get('segment_ids'),
        'shot': normalized.get('shot') or '',
        'frame': normalized.get('frame'),
        'image_no': normalized.get('image_no') or '',
        'gen_prompt': normalized.get('gen_prompt') or '',
        'gen_mode': normalized.get('gen_mode') or '',
        'image_workflow_id': normalized.get('image_workflow_id') or '',
        'negative_prompt': normalized.get('negative_prompt') or '',
        'source_prompt': normalized.get('source_prompt') or '',
        'purpose': normalized.get('asset_purpose') or normalized.get('cat1') or '',
        'owner': normalized.get('owner') or '',
        'references': references,
        'grid': _canonical(_sorted_grid(normalized.get('grid'))) or None,
        'camera': _canonical(normalized.get('camera')) or None,
    }


def _slot_position(segment_id, shot, frame):
    """统一图位口径：有镜号时帧序缺省为 1；无镜号表示段级拼图。"""
    segment_id = segment_id or ''
    shot = shot or ''
    if not shot:
        return (segment_id, '', None)
    return (segment_id, shot, _frame(frame) or 1)


def _slot_label(position):
    segment_id, shot, frame = position
    if shot:
        return f'{segment_id}/{shot}/{frame}'
    return f'{segment_id}/段级拼图'


def _slot_conflicts(occupied, position):
    """同一段内：同一镜帧冲突；段级拼图与该段任何逐镜图位互相冲突。"""
    conflicts = []
    segment_id, shot, frame = position
    for other, (label, occupant_kind) in occupied.items():
        other_segment, other_shot, other_frame = other
        if other_segment != segment_id:
            continue
        if shot and other_shot:
            if shot == other_shot and frame == other_frame:
                conflicts.append({'position': _slot_label(other), 'from': label,
                                  'occupant_kind': occupant_kind})
        else:
            conflicts.append({'position': _slot_label(other), 'from': label,
                              'occupant_kind': occupant_kind})
    return conflicts


def _occupy(occupied, position, label, *, path, location, errors, issues, kind=None):
    conflicts = _slot_conflicts(occupied, position)
    # 同一镜帧允许同时复用关键帧和空景底图：两者用途不同，不算图位重复。
    if kind is not None:
        conflicts = [conflict for conflict in conflicts
                     if not (conflict.get('occupant_kind') in REUSED_KINDS
                             and conflict['occupant_kind'] != kind)]
    if conflicts:
        _add(errors, issues, 'POSITION_CONFLICT', path, location,
             current={'position': _slot_label(position), 'conflicts': conflicts},
             expected='同一镜帧只出现在 requests、waiting、reused 中的一个清单里',
             reason='所选图位与其他清单或同段段级拼图重叠',
             example='同一镜帧只在 requests 或 waiting 或 reused 中出现一次',
             fix='按重叠项二选一，删掉重复的一侧')
    occupied.setdefault(position, (label, kind))
    return conflicts


def _delivery_parts(item):
    item = item or {}
    return (_canonical(item.get('图号绑定表') or []),
            _canonical(item.get('路线记录') or {}),
            _canonical(item.get('生成前检查表') or {}))


def _submission_signature_from_normalized(item):
    return (_canonical(_comparable_from_normalized(item)), *_delivery_parts(item))


def _submission_signature_from_data(data):
    data = data or {}
    delivery = data.get('image_delivery') or {}
    preflight = data.get('pipeline_preflight') or {}
    parts = (_canonical(delivery.get('图号绑定表') or preflight.get('图号绑定表') or []),
             _canonical(delivery.get('路线记录') or preflight.get('路线记录') or {}),
             _canonical(delivery.get('生成前检查表') or preflight.get('生成前检查表') or {}))
    return (_canonical(_comparable_from_data(data)), *parts)


def _validate_waiting(ctx, db, mcp, index, item, errors, issues, occupied):
    path = f'waiting[{index}]'
    location = f'第 {index + 1} 条等待事项'
    if not isinstance(item, dict):
        _add(errors, issues, 'WAITING_INVALID', path, location, current=item,
             expected='包含 segment_id 和 reason 的对象',
             reason='等待事项须按生成段和原因填写',
             example='{"segment_id": "…", "shot": "S01", "frame": 1, "reason": "缺白模截图"}',
             fix='把等待事项改成对象；不能只交一句说明')
        return None
    segment_id = _text(item.get('segment_id'))
    shot = _text(item.get('shot'))
    scope = _text(item.get('scope'))
    if scope:
        location = f'第 {index + 1} 条等待事项 {scope}'
    elif shot:
        location = f'第 {index + 1} 条等待事项 {shot}'
    reference = _segment_reference(ctx, db, mcp, item)
    segment = reference.get('segment')
    segment_id = reference.get('segment_id') or ('' if reference.get('problem') else segment_id)
    if not _text(item.get('segment_id')) and not _text(item.get('segment_code')):
        _add(errors, issues, 'WAITING_SEGMENT', f'{path}.segment_id', location,
             current=item.get('segment_id'), expected='本集生成段编号',
             reason='等待事项没有关联生成段',
             example='"segment_id": "…"', fix='写明所属生成段；无法定位的等待放到说明里')
    elif reference.get('problem'):
        _add(errors, issues, 'WAITING_SEGMENT', f'{path}.{_segment_ref_field(item)}', location,
             current=_text(item.get('segment_id')) or _text(item.get('segment_code')),
             expected='本集未删除的生成段完整编号',
             reason=_segment_problem_reason(reference, shot=shot),
             example='segment_id 使用本轮段清单里的完整段编号',
             fix='按本轮段清单重新核对段号；不要按前缀、镜号或旧短编号自动补位',
             extra=_segment_error_fields(reference))
    reason = _text(item.get('reason') or item.get('need'))
    if not reason:
        _add(errors, issues, 'WAITING_REASON', f'{path}.reason', location,
             current=item.get('reason'), expected='具体等待原因或需要补的资料',
             reason='等待事项没有写清原因',
             example='"reason": "缺本镜帧白模截图"', fix='写清缺什么、等谁补、补后如何核对')
    if shot and segment is not None and shot not in _coverage_shots(segment):
        _add(errors, issues, 'WAITING_SHOT', f'{path}.shot', location, current=shot,
             expected=_coverage_shots(segment),
             reason=_waiting_shot_reason(ctx, segment, shot),
             example='"shot": "S01"', fix='按本段实际镜号填写或留空',
             extra={'shot_segments': _shot_segments(ctx, shot)})
    frame = item.get('frame')
    if frame is not None and (_frame(frame) is None or frame < 1):
        _add(errors, issues, 'WAITING_FRAME', f'{path}.frame', location, current=frame,
             expected='留空或从 1 开始的整数帧序',
             reason='等待事项的帧序须为正整数', example='"frame": 1', fix='按实际帧序填写')
    position = _slot_position(segment_id, shot, frame)
    if segment_id and segment is not None:
        _occupy(occupied, position, f'waiting[{index}]', path=path, location=location,
                errors=errors, issues=issues)
    return {'segment_id': segment_id, 'shot': shot, 'frame': position[2],
            'scope': scope, 'reason': reason, 'need': _text(item.get('need')),
            'segment_source': reference.get('source') or '',
            'shot_segments': _shot_segments(ctx, shot)}


def _validate_reused(ctx, db, mcp, index, item, errors, issues, occupied):
    path = f'reused[{index}]'
    location = f'第 {index + 1} 条复用事项'
    if not isinstance(item, dict):
        _add(errors, issues, 'REUSED_INVALID', path, location, current=item,
             expected='包含 kind、asset_id、version、reason 的对象',
             reason='复用事项须按对象填写',
             example='{"kind": "关键帧", "asset_id": "…", "version": 1, "reason": "…"}',
             fix='按实际复用来源补全')
        return None
    kind = item.get('kind')
    if kind not in REUSED_KINDS:
        _add(errors, issues, 'REUSED_KIND', f'{path}.kind', location, current=kind,
             expected=list(REUSED_KINDS), reason='复用用途只能是关键帧或空景底图',
             example='"kind": "关键帧"', fix='按实际复用用途填写')
    asset_id = _text(item.get('asset_id'))
    version = item.get('version')
    if not asset_id:
        _add(errors, issues, 'REUSED_ASSET', f'{path}.asset_id', location,
             current=item.get('asset_id'), expected='历史图片素材编号',
             reason='复用事项没有填写素材编号',
             example='"asset_id": "…"', fix='按历史图片素材编号填写')
    if type(version) is not int or isinstance(version, bool) or version < 1:
        _add(errors, issues, 'REUSED_VERSION', f'{path}.version', location, current=version,
             expected='采用版本（正整数）', reason='复用事项没有填写实际采用版本',
             example='"version": 1', fix='按历史图片实际采用版本填写')
    reason = _text(item.get('reason'))
    if not reason:
        _add(errors, issues, 'REUSED_REASON', f'{path}.reason', location,
             current=item.get('reason'), expected='逐图核对依据',
             reason='复用事项没有写核对依据',
             example='"reason": "机位、场地状态与采用版本相符"',
             fix='写明为何可以复用，不能只写“复用”')
    segment_id = _text(item.get('segment_id'))
    shot = _text(item.get('shot'))
    reference = _segment_reference(ctx, db, mcp, item)
    segment = reference.get('segment')
    segment_id = reference.get('segment_id') or ('' if reference.get('problem') else segment_id)
    if not _text(item.get('segment_id')) and not _text(item.get('segment_code')):
        _add(errors, issues, 'REUSED_SEGMENT', f'{path}.segment_id', location,
             current=item.get('segment_id'), expected='本集生成段编号',
             reason='复用事项没有关联生成段',
             example='"segment_id": "…"', fix='按本次复用的实际生成段填写')
    elif reference.get('problem'):
        _add(errors, issues, 'REUSED_SEGMENT', f'{path}.{_segment_ref_field(item)}', location,
             current=_text(item.get('segment_id')) or _text(item.get('segment_code')),
             expected='本集未删除的生成段完整编号',
             reason=_segment_problem_reason(reference, shot=shot),
             example='segment_id 使用本轮段清单里的完整段编号',
             fix='按本轮段清单重新核对段号；不要按前缀、镜号或旧短编号自动补位',
             extra=_segment_error_fields(reference))
    frame = item.get('frame')
    if not shot:
        _add(errors, issues, 'REUSED_SHOT', f'{path}.shot', location, current=item.get('shot'),
             expected='本段覆盖镜号', reason='复用事项没有填写镜号',
             example='"shot": "S01"', fix='按实际复用的镜号填写')
    elif segment is not None and shot not in _coverage_shots(segment):
        _add(errors, issues, 'REUSED_SHOT', f'{path}.shot', location, current=shot,
             expected=_coverage_shots(segment),
             reason=_waiting_shot_reason(ctx, segment, shot),
             example='"shot": "S01"', fix='按本段实际镜号填写',
             extra={'shot_segments': _shot_segments(ctx, shot)})
    if frame is None:
        frame = 1
    if _frame(frame) is None or frame < 1:
        _add(errors, issues, 'REUSED_FRAME', f'{path}.frame', location, current=frame,
             expected='从 1 开始的整数帧序', reason='复用事项的帧序须为正整数',
             example='"frame": 1', fix='按实际帧序填写')
    position = _slot_position(segment_id, shot, frame)
    if segment_id and segment is not None:
        _occupy(occupied, position, f'reused[{index}]', path=path, location=location,
                errors=errors, issues=issues, kind=kind)
        frame = position[2]
    if asset_id:
        asset = db.get(Entity, asset_id)
        if asset is None or asset.kind != 'drama_asset' or asset.status != 'active':
            _add(errors, issues, 'REUSED_ASSET', f'{path}.asset_id', location,
                 current=asset_id, expected='本项目启用中的历史图片素材',
                 reason='复用来源素材不存在或已停用',
                 example='asset_id 使用本项目历史图片编号', fix='按历史图片重新核对')
        elif asset.parent != ctx['project'].id:
            _add(errors, issues, 'REUSED_SCOPE', f'{path}.asset_id', location,
                 current=asset_id, expected='本项目素材',
                 reason='复用来源不属于当前项目',
                 example='asset_id 使用本项目素材编号', fix='换成本项目可读素材')
        else:
            if type(version) is int and version != asset.version:
                _add(errors, issues, 'REUSED_VERSION_STALE', f'{path}.version', location,
                     current=version, expected=asset.version,
                     reason='复用来源的采用版本与当前素材版本不一致',
                     example=f'"version": {asset.version}',
                     fix='按当前采用版本核对，不能沿用旧版本')
            if not _readable(mcp, asset.data.get('media_key')):
                _add(errors, issues, 'REUSED_FILE_MISSING', f'{path}.asset_id', location,
                     current=asset.data.get('media_key'), expected='可读取的采用文件',
                     reason='复用来源文件缺失或为空',
                     example='先修复素材文件再复用', fix='按素材库实际文件核对')
    return {'segment_id': segment_id, 'shot': shot, 'frame': frame, 'kind': kind,
            'asset_id': asset_id, 'version': version, 'reason': reason,
            'reason_detail': reason, 'camera': item.get('camera'),
            'image_no': _text(item.get('image_no')), 'resumed': False}


def _preview(normalized):
    requests = normalized.get('requests') or []
    return {'would_register': len([item for item in requests if not item.get('resumed')]),
            'would_reuse': len(normalized.get('reused') or []),
            'would_wait': len(normalized.get('waiting') or []),
            'resumed': [item['image_no'] for item in requests if item.get('resumed')]}


def validate_submission(mcp, db, episode_id, payload, *, run=None):
    """只读预检：一次收齐可独立判断的问题，不写库、不签发回执、不创建推理任务。

    payload 为 {'requests': [...], 'waiting': [...], 'reused': [...]}；单条请求可带
    「图号绑定表」「路线记录」「生成前检查表」。run 为轮次记录或其 data，有冻结输入时
    优先按开工时的采用版本核对，没有时按实时库读取。返回 errors 供逐项修正，
    issues 可直接交给 service.raise_issues 抛出。
    """
    errors, issues = [], []
    try:
        ctx = _context(mcp, db, episode_id, run)
    except DramaError as exc:
        project_id = None
        _add(errors, issues, exc.code, 'episode_id', '项目与集', current=episode_id,
             expected='本集有效的集编号', reason=exc.message,
             example='episode_id 使用本集实际编号', fix='核对集编号后重试', status=exc.status)
        return {'ok': False, 'errors': errors, 'issues': issues,
                'normalized': {'requests': [], 'waiting': [], 'reused': [], 'missing': [],
                               'pending_material': [], 'alias_fields': []},
                'preview': {'would_register': 0, 'would_reuse': 0, 'would_wait': 0,
                            'resumed': []},
                'template': _fallback_template(None, episode_id, exc.message),
                'segment_list': {'opening': {'version': '', 'count': 0},
                                 'checked': {'version': '', 'count': 0},
                                 'changed': False, 'changes': []},
                'segment_list_version': '', 'segments': [],
                'received': False, 'mode': 'delivery' if run is not None else 'registration',
                'task': None, 'pending_material': [], 'alias_fields': [],
                'guidance': '先按提示补齐资料后重新预检；不另开轮次、不自动重试',
                'note': '预检未通过，未写任何记录。'}
    drama = ctx['drama']
    project_id = ctx['project'].id
    template = _template_safe(mcp, db, project_id, episode_id, run)
    # 取消采用后登记不再以素材规划为前置：有规划按规划核对，没有规划照样登记进流程；
    # 规划缺失只作为生成阶段的补料提示，不拦本次登记。
    if not ctx.get('image_plan_adoption'):
        ctx.setdefault('hints', []).append(
            '本集暂无已放行的素材规划表：登记不受影响；生成阶段会提示补齐规划、参考图和图号')
    if not ctx.get('segments'):
        _add(errors, issues, 'SEGMENTS_REQUIRED', 'segments', '生成段',
             current=len(ctx.get('segments') or []), expected='本集已登记的生成段',
             reason='本集还没有生成段，无法把图位对到时间轴',
             example='先按采用分镜完成素材规划并生成分镜段',
             fix='按采用分镜完成素材规划，生成段登记后再交备图')
    for message in ctx.get('stale') or []:
        _add(errors, issues, 'ADOPTED_VERSION_CHANGED', 'adopted', '采用版本',
             current=ctx.get('storyboard_adoption'), expected='与规划文档记录一致的采用分镜版本',
             reason=message, example='按当前采用分镜和素材规划重新开工',
             fix='重新读取本集采用版本后再提交')
    container = _payload_container(payload)
    if not isinstance(container, dict):
        _add(errors, issues, 'PAYLOAD_INVALID', 'payload', '交稿结构', current=payload,
             expected='包含 requests、waiting、reused 的对象',
             reason='交稿结构须为包含三类清单的对象',
             example='{"requests": [...], "waiting": [...], "reused": [...]}',
             fix='按 image_prepare 交稿结构重新整理')
        container = {}
    top_summary = [key for key in container if key in BINDING_KEYS or '汇总表' in str(key)]
    if top_summary:
        lacking = []
        values = container.get('requests')
        if isinstance(values, list):
            for position, entry in enumerate(values):
                if isinstance(entry, dict) and not any(key in entry for key in BINDING_KEYS):
                    lacking.append(entry.get('image_no') or f'第 {position + 1} 条')
        _add(errors, issues, 'SUMMARY_TABLE', 'payload', '交稿结构',
             current={'顶层汇总字段': top_summary, '缺少逐项表的图号': lacking},
             expected='每张图在自己的 requests[i] 内填写「图号绑定表」',
             reason='顶层汇总表不能代替逐图表',
             example='"requests": [{"image_no": "…", "图号绑定表": [...]}]',
             fix='把汇总表按图拆到每条 requests 内，并逐项核对参考顺序与版本')
    requests = container.get('requests')
    requests_missing = requests is None
    if requests_missing:
        requests = []
    if not isinstance(requests, list):
        _add(errors, issues, 'REQUESTS_INVALID', 'requests', '交稿结构', current=requests,
             expected='列表', reason='生图需求清单须为列表',
             example='"requests": [...]', fix='把需求整理成列表')
        requests = []
    waiting = container.get('waiting')
    if waiting is None:
        waiting = []
    elif not isinstance(waiting, list):
        _add(errors, issues, 'WAITING_INVALID', 'waiting', '交稿结构', current=waiting,
             expected='列表', reason='等待事项须为列表',
             example='"waiting": [...]', fix='把等待事项整理成列表')
        waiting = []
    reused = container.get('reused')
    if reused is None:
        reused = []
    elif not isinstance(reused, list):
        _add(errors, issues, 'REUSED_INVALID', 'reused', '交稿结构', current=reused,
             expected='列表', reason='复用事项须为列表',
             example='"reused": [...]', fix='把复用事项整理成列表')
        reused = []
    if requests_missing and not waiting and not reused:
        _add(errors, issues, 'REQUESTS_REQUIRED', 'requests', '交稿结构', current=None,
             expected='生图需求列表（可为空列表）',
             reason='没有提交生图需求清单',
             example='"requests": []', fix='按本次可登记的需求整理列表；全部等待时交空列表')
    if not requests and not waiting and not reused:
        _add(errors, issues, 'SUBMISSION_EMPTY', 'payload', '交稿结构', current={},
             expected='至少一条生图需求、复用或等待事项',
             reason='没有可登记的生图需求时，请交具体等待事项',
             example='"waiting": [{"segment_id": "…", "reason": "缺白模截图"}]',
             fix='补齐可登记需求，或逐段写清等待补料原因')
    # 已有正式需求索引，用于重复登记判断
    existing = pipeline_images.image_request_view(drama, db, episode_id)
    existing_by_no, existing_by_position = pipeline_images._request_index(existing)
    seen_numbers, seen_frames = set(), set()
    delivery = run is not None
    alias_log, pending_log = [], []
    normalized_requests = []
    for index, item in enumerate(requests):
        normalized = _validate_request(ctx, db, mcp, index, item, errors, issues, seen_numbers,
                                       seen_frames, existing_by_no, existing_by_position,
                                       delivery=delivery, alias_log=alias_log,
                                       pending_log=pending_log)
        if normalized is not None:
            normalized_requests.append(normalized)
    normalized = {'requests': normalized_requests, 'waiting': [], 'reused': [],
                  'missing': list(ctx.get('missing') or []),
                  'pending_material': list(pending_log), 'alias_fields': alias_log}
    # 交付阶段把来源未出图的项收进待补料清单，同时给出可直接挪用的 waiting 条目。
    for entry in pending_log:
        normalized['waiting'].append({
            'segment_id': entry.get('segment_id'), 'shot': entry.get('shot'),
            'frame': entry.get('frame'), 'reason': entry.get('reason'),
            'image_no': entry.get('image_no'), 'pending_material': True,
            'sources': entry.get('sources') or []})
    # 统一图位口径：requests、waiting、reused 三类一起判互斥，一次列全重叠。
    occupied = {}
    for normalized_item in normalized_requests:
        position = _slot_position(normalized_item.get('segment_id'),
                                  normalized_item.get('shot'),
                                  normalized_item.get('frame'))
        conflicts = _slot_conflicts(occupied, position)
        if conflicts:
            _add(errors, issues, 'POSITION_CONFLICT', 'requests', '交稿结构',
                 current={'position': _slot_label(position), 'conflicts': conflicts},
                 expected='同一生成段只用段级拼图或逐镜需求中的一种',
                 reason='同一生成段同时出现段级拼图和逐镜需求',
                 example='段级拼图按格位交一条；逐镜需求按镜号分别交',
                 fix='二选一，删掉同一段里重复的图位')
        occupied.setdefault(position, (f'requests[{normalized_item.get("image_no") or ""}]', None))
    for index, item in enumerate(waiting):
        entry = _validate_waiting(ctx, db, mcp, index, item, errors, issues, occupied)
        if entry is not None:
            normalized['waiting'].append(entry)
    for index, item in enumerate(reused):
        entry = _validate_reused(ctx, db, mcp, index, item, errors, issues, occupied)
        if entry is not None:
            normalized['reused'].append(entry)
    hints = list(ctx.get('hints') or [])
    # 普通登记保留未出图母版引用：明确告知交付阶段要转待补料，登记本身照常进行。
    for normalized_item in normalized_requests:
        for source in normalized_item.get('pending_material') or []:
            hints.append(
                f'图号 {normalized_item.get("image_no")} 引用了尚未出图的母版需求 '
                f'{source.get("source_image_no") or source.get("source_request_id")}，'
                f'登记已保留来源引用；备图交付时须转为待补料并补交实际素材，'
                f'不要伪造素材编号或用空表绕过')
    if delivery and pending_log:
        hints.append(f'本次有 {len(pending_log)} 条需求因来源母版未出图列为待补料：'
                     + '、'.join(str(entry.get('image_no') or '') for entry in pending_log)
                     + '；补齐来源后按同一图位续交，不自动重试')
    task = None
    run_data = _run_data(run)
    if run_data is not None:
        current = next((item for item in run_data.get('tasks') or []
                        if isinstance(item, dict)), {})
        task = {'run_id': getattr(run, 'id', '') or '',
                'phase': current.get('phase') or '',
                'task_id': current.get('id') or '',
                'task_code': (current.get('dispatch_binding') or {}).get('task_code') or ''}
    # 每条问题补上具体任务，便于原作者按同一任务原轮次修正。
    if task is not None:
        for issue in issues:
            issue.setdefault('task', task)
    segment_list = _segment_list_record(ctx)
    if segment_list['changed']:
        described = '、'.join(_segment_change_text(change)
                              for change in segment_list['changes'])
        hints.append(f'开工段清单（版本 {segment_list["opening"]["version"]}）与当前有效段清单'
                     f'（版本 {segment_list["checked"]["version"]}）不一致：{described}；'
                     f'请按当前清单核对后再交')
    if segment_list['additions']:
        hints.append('本集当前多了开工清单之外的生成段：'
                     + '、'.join(_segment_change_text(change)
                                 for change in segment_list['additions'])
                     + '；本次仍按开工清单范围核对，未纳入范围的段不能在本轮提交')
    report = {'ok': not errors, 'errors': errors, 'issues': issues,
              'normalized': normalized, 'preview': _preview(normalized),
              'template': template, 'received': False,
              'segment_list': segment_list,
              'segment_list_version': segment_list['opening']['version'],
              'segments': _segment_catalog(ctx),
              'mode': 'delivery' if delivery else 'registration', 'task': task,
              'pending_material': list(pending_log),
              'alias_fields': alias_log,
              'hints': hints,
              'guidance': '格式问题按同一任务原轮次修正后重新预检，不另开轮次、不自动重试；'
                          '待补料、图位占用等业务原因等资料或人工确认后再交',
              'note': '只读预检，未写库、未签发回执、未提交推理。'
                      if errors else '预检通过，可以按同一内容正式登记；登记仍不提交推理。'}
    return report


def _segment_change_text(change):
    """把一条段清单变化写成可读短语，供预检提示与正式提交退回使用。"""
    kind = change.get('type')
    label = change.get('label') or '生成段'
    if kind == 'removed':
        return f'{label}已移除'
    if kind == 'added':
        return f'{label}为开工后新增'
    if kind == 'reordered':
        return '段顺序发生变化'
    fields = '、'.join(item.get('field') for item in change.get('fields') or [])
    before = '、'.join(change.get('before_shots') or [])
    after = '、'.join(change.get('after_shots') or [])
    if before or after:
        return f'{label}覆盖范围由 {before or "空"} 变为 {after or "空"}'
    return f'{label}的{fields}发生变化'


def _register_segment_guard(mcp, db, episode_id, payload, *, run):
    """正式提交前复核段清单版本：开工后变化或预检后版本漂移时退回并列出变化项。"""
    container = _payload_container(payload)
    expected = _text(container.get('segment_list_version'))
    ctx = _context(mcp, db, episode_id, run)
    current_version = ctx.get('current_segment_list_version') or ''
    if run is not None:
        record = _segment_list_record(ctx)
        if record['changed']:
            raise DramaError('SEGMENT_LIST_CHANGED',
                             '开工后段清单已变化，正式提交已退回：'
                             + '、'.join(_segment_change_text(change)
                                        for change in record['changes']),
                             409,
                             extra={'reason_code': 'SEGMENT_LIST_CHANGED',
                                    'segment_list': record,
                                    'changes': record['changes'],
                                    'next_action': '按当前段清单重新预检，确认段号与覆盖范围后再交'})
        if expected and expected != record['opening']['version']:
            raise DramaError('SEGMENT_LIST_CHANGED',
                             '预检后段清单版本已变化，请重新预检后再交', 409,
                             extra={'reason_code': 'SEGMENT_LIST_CHANGED',
                                    'expected_version': expected,
                                    'current_version': record['opening']['version'],
                                    'segment_list': record,
                                    'next_action': '重新预检取得最新段清单版本后再交'})
        return ctx
    if expected and expected != current_version:
        raise DramaError('SEGMENT_LIST_CHANGED',
                         '预检后段清单版本已变化，请重新预检后再交；'
                         '如需核对变化项请带轮次预检', 409,
                         extra={'reason_code': 'SEGMENT_LIST_CHANGED',
                                'expected_version': expected,
                                'current_version': current_version,
                                'next_action': '按同一内容重新预检，使用新的段清单版本再交'})
    return ctx


# ---------------------------------------------------------------- 正式登记
def register_submission(mcp, db, episode_id, payload, *, submit_request_no=None, run=None):
    """正式登记：先只读复检，有错一次列全并整批不写；同内容命中已有需求返回 resumed。

    新建需求只写素材需求实体和 image_delivery 交接附件，不写审核前交付字段，也不改
    生成授权；登记本身不创建推理任务。传入冻结轮次时按开工段清单复检，并在写入前
    再次核对段清单版本、段归属与当前有效性；预检后清单变化会退回并列出变化项。
    """
    drama = mcp.drama
    # 先复核段清单版本：开工后变化或预检版本漂移时退回并一次列出变化项，再逐项校验正文。
    ctx = _register_segment_guard(mcp, db, episode_id, payload, run=run)
    report = validate_submission(mcp, db, episode_id, payload, run=run)
    if report['errors']:
        raise_issues(report['issues'])
    segment_list = report.get('segment_list') or _segment_list_record(ctx)
    normalized = report['normalized']
    resumed_numbers = set(report['preview'].get('resumed') or [])
    new_requests = [item for item in normalized['requests']
                    if not item.get('resumed') and item.get('image_no') not in resumed_numbers]
    # 同一提交请求号重复提交：内容完全相同时只回读，正文有变化则拒绝静默复用。
    if submit_request_no:
        previous = [row for row in db.scalars(select(Entity).where(
            Entity.kind == 'drama_asset_request')) if row.status not in ('deleted', 'ignored')
            and row.data.get('project_id') == ctx['project'].id
            and row.data.get('episode_id') == episode_id
            and (row.data.get('image_delivery') or {}).get('submit_request_no') == submit_request_no]
        previous_numbers = {row.data.get('image_no'): row for row in previous}
        remaining, conflicts = [], []
        for item in new_requests:
            row = previous_numbers.get(item['image_no'])
            if row is None:
                remaining.append(item)
            elif _submission_signature_from_data(row.data) == \
                    _submission_signature_from_normalized(item):
                item['resumed'] = True
                item['resumed_request_id'] = row.id
            else:
                conflicts.append({'request_id': row.id, 'image_no': item['image_no']})
        if conflicts:
            _add(errors, issues, 'SUBMIT_NO_CONFLICT', 'submit_request_no', '提交请求号',
                 current=conflicts, expected='同一提交请求号只对应同一份正文',
                 reason='该提交请求号已登记过，但本次正文与已登记内容不同，不能静默复用',
                 example='换一个新的 submit_request_no 重新登记，或按已登记需求用 update_asset_request 修订',
                 fix='如需修改已登记需求，请按现有需求编号走 update_asset_request；'
                     '确属新交稿请换提交请求号')
            raise_issues(issues)
        new_requests = remaining
    guard = entry_guard(mcp, db, episode_id,
                        positions=[{'segment_id': item['segment_id'],
                                    'shot': item.get('shot') or '',
                                    'frame': item.get('frame')}
                                   for item in new_requests], action='register')
    if new_requests and guard['blocked']:
        raise DramaError('ENTRY_CONFLICT', guard['reason'], 409,
                         extra={'overlaps': guard['overlaps'], 'actions': guard['actions']})
    document_id = (ctx.get('storyboard_adoption') or {}).get('document_id') or ''
    created = []
    if new_requests:
        registration = []
        for item in new_requests:
            registration.append({
                'project_id': ctx['project'].id, 'segment_id': item['segment_id'],
                'type': item['type'], 'cat1': item['cat1'], 'owner': item['owner'],
                'need': item['need'],
                'desc': item['desc'], 'gen_prompt': item['gen_prompt'],
                'gen_mode': item['gen_mode'], 'negative_prompt': item['negative_prompt'],
                'source_prompt': item['source_prompt'], 'image_no': item['image_no'],
                'shot': item['shot'], 'frame': item['frame'],
                'references': item['references'], 'asset_purpose': item['asset_purpose'],
                'white_model_capture_id': item['white_model_capture_id'],
                'image_workflow_id': item['image_workflow_id'],
                'image_width': item['image_width'], 'image_height': item['image_height'],
                'document_id': document_id, 'status': 'pending'})
        created = drama.create_asset_request(db, None, {'requests': registration},
                                             verified_image_delivery=True)['requests']
    delivery_extra = {'submit_request_no': submit_request_no or '',
                      'registered_at': now_iso()}
    registered, requests_out = [], []
    by_number = {item['image_no']: item for item in normalized['requests']}
    for record in created:
        row = db.get(Entity, record['id'])
        item = by_number.get(row.data.get('image_no')) or {}
        delivery = {'图号绑定表': item.get('图号绑定表') or [],
                    '路线记录': item.get('路线记录') or {},
                    '生成前检查表': item.get('生成前检查表') or {},
                    '来源字段': item.get('来源字段') or [],
                    '待补料': item.get('pending_material') or [],
                    **delivery_extra}
        # 段级拼图与机位按工作流放行口径落库，登记后生成环节仍能取到格位和机位。
        pipeline = {}
        if item.get('grid') not in (None, {}, []):
            pipeline['pipeline_grid'] = item['grid']
        if item.get('camera') not in (None, {}, ''):
            pipeline['pipeline_camera'] = item['camera']
        drama.db.change(row, {**row.data, 'image_delivery': delivery, **pipeline})
        registered.append({'request_id': row.id, 'image_no': row.data.get('image_no') or '',
                           'segment_id': item.get('segment_id') or '',
                           'shot': item.get('shot') or '', 'frame': item.get('frame'),
                           'status': row.status, 'revision': row.version,
                           'material_status': ('待补料' if item.get('pending_material')
                                               else '待生成'),
                           'pending_material': item.get('pending_material') or [],
                           'location': _location(ctx, item)})
        requests_out.append({**dump(row), 'resumed': False})
    _persist_handoff(ctx, drama, normalized, submit_request_no)
    resumed = []
    for item in normalized['requests']:
        if not item.get('resumed'):
            continue
        request_id = item.get('resumed_request_id')
        row = db.get(Entity, request_id) if request_id else None
        if row is None:
            continue
        resumed.append({'request_id': row.id, 'image_no': row.data.get('image_no') or '',
                        'segment_id': item.get('segment_id') or '',
                        'shot': item.get('shot') or '', 'frame': item.get('frame'),
                        'status': row.status, 'revision': row.version,
                        'material_status': ('待补料' if item.get('pending_material')
                                            else '待生成'),
                        'pending_material': item.get('pending_material') or [],
                        'location': _location(ctx, item), 'matched_by': '相同内容'})
        requests_out.append({**dump(row), 'resumed': True})
    task = None
    owner = _owner_entry(db, ctx['project'].id, episode_id, 'image_prepare')
    if owner is not None:
        task = {'run_id': owner['run_id'], 'run_code': owner.get('run_code'),
                'task_id': owner['task_id'], 'task_code': owner.get('task_code')}
    return {'requests': requests_out,
            'receipt': {'project_id': ctx['project'].id, 'episode_id': episode_id,
                        'stage': 'image_prepare', 'task': task,
                        'adopted': {'storyboard': ctx.get('storyboard_adoption'),
                                    'image_plan': ctx.get('image_plan_adoption')},
                        'registered': registered, 'resumed': resumed,
                        'reused': normalized['reused'], 'waiting': normalized['waiting'],
                        'rejected': [], 'new_generation_tasks': 0,
                        'segment_list_version': (segment_list.get('opening') or {}).get('version', ''),
                        'segment_list': segment_list,
                        'pending_material': normalized.get('pending_material') or [],
                        'alias_fields': normalized.get('alias_fields') or [],
                        'submit_request_no': submit_request_no or '',
                        'created_at': now_iso(),
                        'note': '已登记，未提交推理；生成需单独授权'}}


def _persist_handoff(ctx, drama, normalized, submit_request_no):
    """把本次等待/复用结论写到已采用规划文档 data，供按集汇总合并读取。

    只追加 handoff_waiting / handoff_reused，不改文档正文与修订号；同一图位重复登记时
    按图位覆盖为最新结论。
    """
    plan = ctx.get('plan')
    if plan is None or not (normalized.get('waiting') or normalized.get('reused')):
        return
    stamp = {'registered_at': now_iso(), 'submit_request_no': submit_request_no or ''}
    waiting = [item for item in plan.data.get('handoff_waiting') or [] if isinstance(item, dict)]
    waiting_index = {(item.get('segment_id'), item.get('shot') or '', item.get('frame'))
                     for item in waiting}
    for item in normalized.get('waiting') or []:
        key = (item.get('segment_id'), item.get('shot') or '', item.get('frame'))
        if key in waiting_index:
            waiting = [old for old in waiting if (old.get('segment_id'), old.get('shot') or '',
                                                  old.get('frame')) != key]
        waiting.append({**item, **stamp})
        waiting_index.add(key)
    reused = [item for item in plan.data.get('handoff_reused') or [] if isinstance(item, dict)]
    reused_index = {(item.get('segment_id'), item.get('shot') or '', item.get('frame'),
                     item.get('asset_id'), item.get('version')) for item in reused}
    for item in normalized.get('reused') or []:
        key = (item.get('segment_id'), item.get('shot') or '', item.get('frame'),
               item.get('asset_id'), item.get('version'))
        if key in reused_index:
            reused = [old for old in reused if (old.get('segment_id'), old.get('shot') or '',
                                                old.get('frame'), old.get('asset_id'),
                                                old.get('version')) != key]
        reused.append({**item, **stamp})
        reused_index.add(key)
    drama.db.change(plan, {**plan.data, 'handoff_waiting': waiting, 'handoff_reused': reused})


def _location(ctx, item):
    segments = [segment['id'] for segment in ctx['segments']]
    try:
        index = segments.index(item.get('segment_id'))
    except ValueError:
        index = None
    segment_text = f'第 {index + 1} 段' if index is not None else '生成段'
    shot = item.get('shot') or ''
    frame = item.get('frame')
    if shot:
        frame_text = f'第 {frame if type(frame) is int and frame >= 1 else 1} 帧'
        return f'{segment_text} {shot} {frame_text}'
    return f'{segment_text} 段级拼图'


# ---------------------------------------------------------------- 按集回读
def read_back(mcp, db, episode_id, request_ids, *, expect=None):
    """按集回读正式需求，并逐项核对段、镜、帧与当前修订；只读，不修复差异。"""
    drama = mcp.drama
    episode = db.get(Entity, episode_id)
    if episode is None or episode.kind != 'drama_episode' or episode.status == 'deleted':
        raise DramaError('NOT_FOUND', '集不存在或已移除', 404)
    if isinstance(request_ids, str):
        ids = [request_ids]
    elif isinstance(request_ids, list):
        ids = [str(item).strip() for item in request_ids if str(item).strip()]
    else:
        ids = []
    ids = list(dict.fromkeys(ids))
    items = pipeline_images.image_request_view(drama, db, episode_id)
    by_id = {item['request_id']: item for item in items}
    segments = [row.id for row in db.scalars(select(Entity).where(
        Entity.kind == 'drama_segment', Entity.parent == episode_id))]
    found, missing, missing_detail = [], [], []
    for request_id in ids:
        item = by_id.get(request_id)
        if item is not None:
            found.append(item)
            continue
        missing.append(request_id)
        row = db.get(Entity, request_id)
        if row is None or row.kind != 'drama_asset_request' or row.status in ('deleted', 'ignored'):
            missing_detail.append({'request_id': request_id,
                                   'reason': '该需求不存在或已移除'})
        elif (row.data.get('episode_id') != episode_id
              and not (set(row.data.get('segment_ids') or []) & set(segments))):
            missing_detail.append({'request_id': request_id,
                                   'reason': '该需求不属于本集，请按实际所属集回读'})
        else:
            missing_detail.append({'request_id': request_id,
                                   'reason': '该需求未出现在本集图片需求清单中，'
                                             '请检查所属段、撤出时间轴或发布状态'})
    mismatches, checked = [], 0
    ctx = _context(mcp, db, episode_id)
    segments_map = _segment_map(ctx)
    storyboard_id = ((ctx.get('storyboard_adoption') or {}).get('document_id') or '')
    plan_id = ((ctx.get('image_plan_adoption') or {}).get('document_id') or '')
    numbers = {}
    for item in found:
        if item.get('image_no'):
            numbers.setdefault(item['image_no'], []).append(item['request_id'])
    # 默认核对：没传 expect 也按方案逐条核实编号唯一、段镜帧与采用版本。
    for item in found:
        checked += 1
        request_id = item['request_id']
        image_no = item.get('image_no') or ''
        if image_no and len(numbers.get(image_no) or []) > 1:
            mismatches.append({'request_id': request_id, 'field': 'image_no',
                               'current': numbers[image_no], 'expected': '同一图号只对应一条需求',
                               'reason': '本集清单里同一图号出现在多条需求中'})
        segment_ids = item.get('segment_ids') or []
        if not segment_ids:
            mismatches.append({'request_id': request_id, 'field': 'segment_id',
                               'current': segment_ids, 'expected': '本集生成段',
                               'reason': '需求没有关联任何生成段'})
        shot = item.get('shot') or ''
        frame = item.get('frame')
        for segment_id in segment_ids:
            segment = segments_map.get(segment_id)
            if segment is None:
                mismatches.append({'request_id': request_id, 'field': 'segment_id',
                                   'current': segment_id, 'expected': '本集未删除的生成段',
                                   'reason': '需求所属生成段不属于本集或已移除'})
                continue
            if shot:
                if shot not in _coverage_shots(segment):
                    mismatches.append({'request_id': request_id, 'field': 'shot',
                                       'current': shot, 'expected': _coverage_shots(segment),
                                       'reason': '需求镜号不在该生成段覆盖范围内'})
                elif type(frame) is not int or frame < 1:
                    mismatches.append({'request_id': request_id, 'field': 'frame',
                                       'current': frame, 'expected': '从 1 开始的整数帧序',
                                       'reason': '需求帧序缺失或不合法'})
                elif frame > _shot_frames(segment, shot):
                    mismatches.append({'request_id': request_id, 'field': 'frame',
                                       'current': frame,
                                       'expected': f'1..{_shot_frames(segment, shot)}',
                                       'reason': '需求帧序超出该镜登记的关键帧数量'})
            elif frame not in (None, 1):
                mismatches.append({'request_id': request_id, 'field': 'frame',
                                   'current': frame, 'expected': '段级拼图不填帧序（或填 1）',
                                   'reason': '段级拼图不应按帧序登记'})
        row = db.get(Entity, request_id)
        data = row.data if row is not None else {}
        document_id = data.get('document_id') or ''
        if document_id and storyboard_id and document_id != storyboard_id:
            mismatches.append({'request_id': request_id, 'field': 'document_id',
                               'current': document_id, 'expected': storyboard_id,
                               'reason': '需求绑定分镜文档与当前采用分镜不一致'})
        plan_ref = data.get('pipeline_image_plan_id') or ''
        if plan_ref and plan_id and plan_ref != plan_id:
            mismatches.append({'request_id': request_id, 'field': 'pipeline_image_plan_id',
                               'current': plan_ref, 'expected': plan_id,
                               'reason': '需求引用的素材规划文档与当前采用规划不一致'})
        for index, ref in enumerate(item.get('references') or []):
            ref_field = f'references[{index}]'
            if ref.get('order') != index + 1:
                mismatches.append({'request_id': request_id, 'field': f'{ref_field}.order',
                                   'current': ref.get('order'), 'expected': index + 1,
                                   'reason': '参考图顺序与登记顺序不一致'})
            asset = db.get(Entity, ref.get('asset_id') or '')
            if asset is None or asset.kind != 'drama_asset' or asset.status != 'active':
                mismatches.append({'request_id': request_id,
                                   'field': f'{ref_field}.asset_id',
                                   'current': ref.get('asset_id'),
                                   'expected': '本项目启用中的素材',
                                   'reason': '参考图素材不存在或已停用'})
            elif type(ref.get('version')) is not int or ref['version'] != asset.version:
                mismatches.append({'request_id': request_id,
                                   'field': f'{ref_field}.version',
                                   'current': ref.get('version'),
                                   'expected': asset.version,
                                   'reason': '参考图采用版本与当前素材版本不一致'})
    expect = expect if isinstance(expect, dict) else {}
    for request_id, expected in expect.items():
        item = by_id.get(request_id)
        if item is None or not isinstance(expected, dict):
            continue
        segment_ids = item.get('segment_ids') or []
        current_shot = item.get('shot') or ''
        current_frame = item.get('frame') if item.get('frame') is not None else (
            1 if current_shot else None)
        if expected.get('segment_id') is not None and expected['segment_id'] not in segment_ids:
            mismatches.append({'request_id': request_id, 'field': 'segment_id',
                               'current': segment_ids, 'expected': expected['segment_id'],
                               'reason': '回读到的生成段与预期不一致'})
        if expected.get('shot') is not None and (expected.get('shot') or '') != current_shot:
            mismatches.append({'request_id': request_id, 'field': 'shot',
                               'current': current_shot, 'expected': expected.get('shot') or '',
                               'reason': '回读到的镜号与预期不一致'})
        if expected.get('frame') is not None and expected['frame'] != current_frame:
            mismatches.append({'request_id': request_id, 'field': 'frame',
                               'current': current_frame, 'expected': expected['frame'],
                               'reason': '回读到的帧序与预期不一致'})
        if expected.get('revision') is not None and expected['revision'] != item.get('revision'):
            mismatches.append({'request_id': request_id, 'field': 'revision',
                               'current': item.get('revision'),
                               'expected': expected['revision'],
                               'reason': '回读到的需求修订与预期不一致，可能已被修改'})
    return {'count': len(found), 'items': found,
            'verified': {'ok': not mismatches, 'checked': checked,
                         'mismatches': mismatches},
            'missing': missing, 'missing_detail': missing_detail,
            'note': '按集回读当前正式需求；查不到时区分不属于本集、已撤出时间轴或尚未发布。'
                    '回读可查但不能代替页面核验。'}


# ---------------------------------------------------------------- 入口冲突拦截
def entry_guard(mcp, db, episode_id, *, positions=None, request_ids=None,
                action='register'):
    """按本集进行中的插件轮次判断所选图位是否与原任务重叠；只读，不泄露其他集详情。

    action='submit' 时没有有效需求编号直接拦截并给出补登记动作；有重叠时返回续作或
    正式移交动作，由调用方决定，不自动改写任务归属。
    """
    drama = mcp.drama
    episode = db.get(Entity, episode_id)
    if episode is None or episode.kind != 'drama_episode' or episode.status == 'deleted':
        raise DramaError('NOT_FOUND', '集不存在或已移除', 404)
    project = db.get(Entity, episode.parent) if episode.parent else None
    if project is None or project.kind != 'drama_project' or project.status == 'deleted':
        raise DramaError('SCOPE_MISMATCH', '该集没有有效所属项目', 409)
    default_actions = [{'code': 'RESUME_TASK', 'label': '续作原任务'},
                       {'code': 'TAKEOVER', 'label': '正式移交'}]
    requested, requested_segments = [], set()

    def add_requested(segment_id, shot='', frame=None):
        if not isinstance(segment_id, str) or not segment_id:
            return
        requested.append(_slot_position(segment_id, shot, frame))
        requested_segments.add(segment_id)

    for position in positions or []:
        if isinstance(position, dict):
            add_requested(position.get('segment_id'), position.get('shot') or '',
                          position.get('frame'))
        else:
            add_requested(position)
    valid_requests = []
    episode_segments = {row.id for row in db.scalars(select(Entity).where(
        Entity.kind == 'drama_segment', Entity.parent == episode_id))}
    for request_id in request_ids or []:
        row = db.get(Entity, request_id) if isinstance(request_id, str) else None
        if row is None or row.kind != 'drama_asset_request' or row.status in ('deleted', 'ignored'):
            continue
        data = row.data or {}
        row_segments = {sid for sid in data.get('segment_ids') or []
                        if isinstance(sid, str) and sid}
        in_episode = data.get('episode_id') == episode_id or bool(row_segments & episode_segments)
        if not in_episode or (data.get('project_id') and data['project_id'] != project.id):
            continue
        valid_requests.append(row.id)
        for segment_id in row_segments:
            add_requested(segment_id, data.get('shot') or '', data.get('frame'))
    requested = list(dict.fromkeys(requested))
    if action == 'submit' and not valid_requests:
        return {'blocked': True,
                'reason': '提交生成需要有效的正式需求编号；当前没有可校验的需求，请先登记生图需求',
                'overlaps': [],
                'actions': [{'code': 'REGISTER_REQUESTS', 'label': '先登记生图需求'}]}
    overlaps = []
    for entry in _active_task_entries(db, project.id, episode_id, only_active=True):
        covered = set(entry.get('segments') or [])
        shared_segments = sorted(covered & requested_segments)
        task_positions = [_slot_position(item.get('segment_id') or '', item.get('shot') or '',
                                         item.get('frame'))
                          for item in entry.get('positions') or [] if item.get('segment_id')]
        shared_positions = []
        for mine in requested:
            for theirs in task_positions:
                if mine[0] != theirs[0]:
                    continue
                if mine[1] and theirs[1]:
                    if mine == theirs:
                        shared_positions.append(theirs)
                else:
                    shared_positions.append(theirs)
        shared_positions = list(dict.fromkeys(shared_positions))
        if not shared_positions:
            # 轮次已知具体图位时只按镜帧重叠判断，不再按整段锁死；否则退回按段判断。
            if task_positions:
                continue
            if not shared_segments:
                continue
        overlaps.append({'run_id': entry['run_id'], 'run_code': entry.get('run_code'),
                         'task_id': entry['task_id'], 'task_code': entry.get('task_code'),
                         'stage': entry['stage'], 'state': entry['state'],
                         'delivery_mode': entry['delivery_mode'],
                         'author': entry.get('author'), 'segments': shared_segments,
                         'positions': [_position_entry(item) for item in shared_positions]})
    if overlaps:
        names = '、'.join(f"{item.get('task_code') or item['task_id']}" for item in overlaps)
        reason = (f'所选图位与进行中的插件备图任务重叠（任务 {names}）。'
                  '请在原轮次由原作者续作，或先完成正式移交再改走普通登记')
        return {'blocked': True, 'reason': reason, 'overlaps': overlaps,
                'actions': default_actions}
    if action == 'submit':
        open_requests = [item for item in pipeline_images.image_request_view(drama, db, episode_id)
                         if item['request_id'] in valid_requests]
        if not open_requests:
            return {'blocked': True,
                    'reason': '所选需求不在本集图片需求清单中，请按集回读后重新选择',
                    'overlaps': [], 'actions': [{'code': 'READ_BACK', 'label': '按集回读需求'}]}
    return {'blocked': False, 'reason': '', 'overlaps': [], 'actions': default_actions}


# ---------------------------------------------------------------- 入口判定
def _summary(mcp, db, episode_id):
    return pipeline_images.image_summary(mcp.drama, db, episode_id)


def image_entry(mcp, db, project_id, episode_id):
    """返回本集生图环节当前阶段、执行入口、交付方式、责任人、缺项与下一步；只读。

    已存在插件任务时优先恢复原轮次和原作者，不把根会话当执行者；没有任务时按已采用
    规划是否登记完判断阶段。入口参数供 Agent 直接调用，页面与插件仍走各自交付方式。
    """
    drama = mcp.drama
    project = mcp._project(db, project_id)
    episode = mcp._episode(db, episode_id)
    if episode.parent != project.id:
        raise DramaError('SCOPE_MISMATCH', '该集不属于指定项目', 409)
    summary = _summary(mcp, db, episode_id)
    plan_items = summary['plan_items']
    pending = [item for item in plan_items if item['status'] in ('to_prepare', 'to_supply')]
    review_owner = _owner_entry(db, project_id, episode_id, 'image_review')
    prepare_owner = _owner_entry(db, project_id, episode_id, 'image_prepare')
    segments = [row for row in db.scalars(select(Entity).where(
        Entity.kind == 'drama_segment', Entity.parent == episode_id))]
    if review_owner is not None:
        stage, owner = 'image_review', review_owner
    elif prepare_owner is not None:
        stage, owner = 'image_prepare', prepare_owner
    elif (summary['adopted']['image_plan'] and (pending or summary['waiting_items']
                                                or summary['unmatched'])):
        stage, owner = 'image_prepare', None
    elif summary['adopted']['storyboard'] and not summary['adopted']['image_plan']:
        stage, owner = 'image_plan', None
    elif segments and not summary['adopted']['image_plan']:
        # 没有素材规划表也允许登记生图需求：登记照常进流程，生成阶段再提示补料。
        stage, owner = 'image_prepare', None
    else:
        stage, owner = 'none', None
    delivery_mode = 'page'
    if owner is not None:
        delivery_mode = owner.get('delivery_mode') or 'task_tool'
    elif stage == 'image_prepare':
        delivery_mode = 'mcp_registration'
    params = {'project_id': project_id, 'episode_id': episode_id}
    if owner is not None:
        params.update(run_id=owner.get('run_id'), task_id=owner.get('task_id'))
    if stage == 'image_prepare':
        if owner is not None:
            action = ('submit_image_requests' if delivery_mode == 'task_tool'
                      else 'precheck_image_requests')
            params['stage'] = 'image_prepare'
            entry = {'tool': 'write_drama', 'action': action, 'params': params}
        else:
            entry = {'tool': 'write_drama', 'action': 'create_asset_request',
                     'params': {**params, 'stage': 'image_prepare'}}
    elif stage == 'image_review':
        action = ('submit_image_requests' if delivery_mode == 'task_tool'
                  else 'precheck_image_requests')
        params['stage'] = 'image_review'
        entry = {'tool': 'write_drama', 'action': action, 'params': params}
    elif stage == 'image_plan':
        entry = {'tool': 'write_drama', 'action': 'prepare',
                 'params': {**params, 'stage': 'image_plan', 'purpose': 'edit'}}
    else:
        entry = {'tool': 'query_drama', 'action': 'prepare',
                 'params': {**params, 'stage': 'storyboard', 'purpose': 'edit'}}
    missing = []
    if summary['adopted']['storyboard'] is None:
        missing.append('本集尚无已采用分镜稿')
    if summary['adopted']['image_plan'] is None:
        missing.append('本集暂无已放行素材规划表：登记不受影响；生成阶段会提示补齐规划、参考图和图号')
    if not summary['plan_items'] and summary['adopted']['image_plan'] is not None:
        missing.append('已放行规划中还没有可定位到生成段的图位')
    if pending:
        missing.append(f'规划中还有 {len(pending)} 个图位没有正式需求或复用/等待结论')
    if summary['waiting_items']:
        missing.append(f'备图环节有 {len(summary["waiting_items"])} 项等待补料')
    if summary['unmatched']:
        missing.append(f'{len(summary["unmatched"])} 个规划图位无法定位到生成段')
    allowed_actions = {
        'image_plan': [{'code': 'COMPLETE_IMAGE_PLAN', 'label': '先完成本集素材规划'},
                       {'code': 'CHECK_ENTRY', 'label': '重新核对开工条件'}],
        'image_prepare': [{'code': 'PRECHECK_SUBMISSION', 'label': '预检备图交稿'},
                          {'code': 'REGISTER_REQUESTS', 'label': '登记生图需求'},
                          {'code': 'READ_BACK', 'label': '按集回读需求'}],
        'image_review': [{'code': 'SUBMIT_IMAGE_REVIEW', 'label': '提交成品审核'},
                         {'code': 'READ_BACK', 'label': '按集回读需求'}],
        'none': [{'code': 'CHECK_ENTRY', 'label': '重新核对开工条件'}],
    }[stage]
    if owner is not None:
        allowed_actions = [{'code': 'RESUME_TASK', 'label': '续作原任务'},
                           {'code': 'TAKEOVER', 'label': '正式移交'}, *allowed_actions]
    if stage == 'image_prepare':
        next_step = ('回到进行中的备图任务，由原作者按逐图三张表补交' if owner is not None
                     else '按模板登记生图需求，取得需求编号并按集回读；登记后不自动提交推理')
        done_criteria = ('每条需求取得正式编号、按集回读命中且分镜台对应镜帧显示待生成；'
                         '新增生成任务数为 0')
    elif stage == 'image_review':
        next_step = '按成品审核任务核对实际生成结果并提交审核；只有自检通过的成品可交用户确认'
        done_criteria = '每张成品对应真实需求编号、实际参考与采用版本一致，等待与返修项写清原因'
    elif stage == 'image_plan':
        next_step = '按采用分镜提交本集素材规划表并走审核放行；规划放行后即作为生效版本'
        done_criteria = '规划表已放行，规划项可按镜号与生成段对齐'
    else:
        next_step = '当前没有可登记的生图环节，请先完成分镜与素材规划'
        done_criteria = '本集已采用分镜与规划就绪后重新核对入口'
    note = ('已存在进行中的插件任务时优先恢复原轮次和原作者；不同集或无关图位不互相锁死。'
            if owner is not None else
            '入口判定只读；正式登记、备图放行与生成授权分别判断。')
    return {'stage': stage, 'entry': entry, 'delivery_mode': delivery_mode,
            'owner': ({'author_session_id': owner.get('author'),
                       'task_id': owner.get('task_id'),
                       'task_code': owner.get('task_code')} if owner else None),
            'missing': missing, 'allowed_actions': allowed_actions,
            'next_step': next_step, 'done_criteria': done_criteria,
            'active_tasks': _active_task_entries(db, project_id, episode_id),
            'note': note}
