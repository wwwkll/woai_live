"""Validate physical world handoffs, preview archive conflicts and write the records atomically."""

import hashlib
import json
from copy import deepcopy

from sqlalchemy import select

from ..database import Entity
from .service import ASSET_PROFILE_KIND, DramaError, alive, asset_profile_states
try:  # 知识库资源编号与档案编号是两套编号：沿用记录填错时按对象类型说明，不笼统报不存在。
    from .service import KB_RESOURCE_KIND
except ImportError:  # pragma: no cover 老版本服务没有该常量时退回通用原因
    KB_RESOURCE_KIND = 'drama_kb_resource'

# ---------------------------------------------------------------- 跨集档案校验契约
# 世界记录的固定字段；复用时只保留档案编号、类型与本集末态等确认过的范围。
WORLD_RECORD_FIELDS = ('name', 'type', 'profile_id', 'description', 'initial_state',
                       'episode_end_state', 'abstract')
REUSE_REMOVABLE_FIELDS = ('initial_state', 'description', 'episode_end_state', 'abstract')

WORLD_ERROR_CODES = ('WORLD_SNAPSHOT_MISSING', 'WORLD_SNAPSHOT_INVALID', 'WORLD_VERSION_CHANGED',
                     'WORLD_LEGACY_FIELD_RESIDUE',
                     'WORLD_ASSET_CONFLICT', 'WORLD_REFERENCE_CONFLICT', 'WORLD_INPUT_CHANGED',
                     'SCOPE_MISMATCH')
# 开工快照的四种状态：字段存在且可用、字段存在但为空列表、字段缺失（老轮次）、类型或条目不可用。
# 空列表只表示开工时本项目没有启用档案，不等于缺少快照，按“未知、逐项确认”处理。
SNAPSHOT_STATES = ('present', 'empty', 'missing', 'invalid')

WORLD_ACTIONS = {
    'REUSE_CURRENT': '核对实体身份后按当前档案版本显式采用',
    'REFRESH_SNAPSHOT': '按本轮、任务和修订重新读取并登记资料版本',
    'REMOVE_STALE_FIELDS': '复用记录去掉新建用的初始状态，说明沿用档案公用说明',
    'PROVIDE_PROFILE_ID': '为记录填写要沿用的档案编号',
    'CHOOSE_CANDIDATE': '在同名候选中人工选定唯一档案',
    'MANUAL_REVIEW': '同名、类型或资料冲突交回人工判断，不静默合并',
    'REOPEN_WITH_NEW_VERSION': '按更新后的采用导演稿或剧本重新开工',
    'FIX_REFERENCES': '按已登记资产修正关联的起点、终点或标签',
    'CONFIRM_REUSE': '作者确认采用结果后按该版本放行',
}
ACTION_ORDER = ('REUSE_CURRENT', 'REFRESH_SNAPSHOT', 'REMOVE_STALE_FIELDS', 'PROVIDE_PROFILE_ID',
                'CHOOSE_CANDIDATE', 'MANUAL_REVIEW', 'REOPEN_WITH_NEW_VERSION', 'FIX_REFERENCES',
                'CONFIRM_REUSE')
CONFLICT_CODES = {'WORLD_SNAPSHOT_MISSING': 409, 'WORLD_SNAPSHOT_INVALID': 409,
                  'WORLD_VERSION_CHANGED': 409,
                  'WORLD_INPUT_CHANGED': 409, 'WORLD_ASSET_CONFLICT': 409,
                  'WORLD_REFERENCE_CONFLICT': 400, 'WORLD_LEGACY_FIELD_RESIDUE': 400,
                  'SCOPE_MISMATCH': 403}
ASSET_STEPS = ('input', 'snapshot', 'assets', 'relations', 'episode', 'identity', 'adoption')


def revision(document):
    return {'document_id': document.id, 'revision': document.data.get('revision') or 1}


def world_assets(drama, db, project, episode):
    return [drama.asset_profile_detail(db, row, episode)
            for row in alive(drama.db.list(db, ASSET_PROFILE_KIND, project.id)) if row.status == 'active']


def nonempty_text(value):
    return isinstance(value, str) and bool(value.strip())


def normalize_world(result, outputs):
    if set(result) == {'assets', 'relations', 'scenes', 'pending'}:
        return {outputs[0]: {key: result[key] for key in ('assets', 'relations')},
                outputs[1]: {key: result[key] for key in ('scenes', 'pending')}}
    return result


def validate_world(result, outputs):
    result = normalize_world(result, outputs)
    records, handoff = (result.get(key) for key in outputs)
    if not isinstance(records, dict) or not isinstance(handoff, dict):
        raise DramaError('INVALID_ARGUMENT', '请交资产记录及本集变化与待确认项')
    assets, relations = records.get('assets'), records.get('relations')
    scenes, pending = handoff.get('scenes'), handoff.get('pending')
    if not all(isinstance(items, list) and all(isinstance(item, dict) for item in items)
               for items in (assets, relations, scenes, pending)) or not scenes:
        raise DramaError('INVALID_ARGUMENT', '请列出资产、关联、逐场交接与待确认项，空项用空列表')
    for index, item in enumerate(assets):
        problems = []
        unknown = sorted(set(item) - {'name', 'type', 'profile_id', 'description', 'initial_state',
                                       'episode_end_state', 'abstract'})
        if unknown:
            problems.append('不认识的字段 ' + '、'.join(unknown))
        if not nonempty_text(item.get('name')):
            problems.append('缺名称')
        if not nonempty_text(item.get('type')):
            problems.append('缺类型')
        if not item.get('profile_id'):
            if not nonempty_text(item.get('description')):
                problems.append('新资产缺说明')
            if not nonempty_text(item.get('initial_state')):
                problems.append('新资产缺初始状态')
        for key in ('profile_id', 'description', 'initial_state', 'episode_end_state'):
            if key in item and not nonempty_text(item[key]):
                problems.append(f'{key} 为空；沿用档案时请删掉该字段，不要填空值或 null')
        if 'abstract' in item and type(item['abstract']) is not bool:
            problems.append('abstract 须为真假值')
        if problems:
            label = item.get('name') if nonempty_text(item.get('name')) else f'第 {index + 1} 项'
            raise DramaError('INVALID_ARGUMENT',
                             f'资产‘{label}’不符合要求：{"；".join(problems)}。'
                             '新资产须填写名称、类型、说明和初始状态；沿用时填写档案编号，'
                             '不需要的字段请直接省略')
    asset_names = [item['name'].strip() for item in assets]
    if len(set(asset_names)) != len(asset_names):
        raise DramaError('INVALID_ARGUMENT', '同一资产只能登记一次')
    for item in relations:
        if (not all(nonempty_text(item.get(key)) for key in ('from', 'to', 'label', 'description'))
                or item['from'].strip() not in asset_names or item['to'].strip() not in asset_names
                or item['from'].strip() == item['to'].strip()):
            raise DramaError('INVALID_ARGUMENT', f"关联‘{item.get('from')} → {item.get('to')}’须连接已登记的不同资产，且提供标签和说明")
    if any(not nonempty_text(item.get('scene')) or not nonempty_text(item.get('handoff')) for item in scenes):
        raise DramaError('INVALID_ARGUMENT', '逐场交接须填写采用导演稿中的场段及采用记录依据')
    if any(type(item.get('blocking')) is not bool or not all(nonempty_text(item.get(key)) for key in
                                                           ('location', 'evidence', 'next_step')) for item in pending):
        raise DramaError('INVALID_ARGUMENT', '待确认项须有位置、依据、下一步和是否影响分镜')
    return records, handoff


def current_document(drama, db, episode_id, adoption, doc_type):
    document = db.scalar(select(Entity).where(Entity.id == adoption['document_id']).with_for_update())
    if document is None:
        raise DramaError('NOT_FOUND', '采用文档已移除', 404)
    document = drama._production_document(db, episode_id, document.id, doc_type)
    if revision(document) != adoption:
        raise DramaError('CONFLICT', '采用导演稿或剧本已更新，请按新版本重新开工', 409)
    return document


# ---------------------------------------------------------------- 通用小工具
def world_fingerprint(value):
    """稳定指纹：同一输入永远得到同一字符串，用于候选版本与预检令牌。"""
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _casefold(value):
    return _text(value).casefold()


def _error(code, step, field, location, reason):
    return {'code': code, 'step': step, 'field': field, 'location': location, 'reason': reason}


def _action(code):
    return {'code': code, 'reason': WORLD_ACTIONS[code]}


def _conflict(code, step, field, location, reason, *, name=None, type=None, profile_id=None,
              snapshot_version=None, current_version=None, candidate_value=None,
              candidate_count=None, suggestion=None, actions=()):
    return {'code': code, 'step': step, 'field': field, 'location': location, 'reason': reason,
            'name': name, 'type': type, 'profile_id': profile_id,
            'snapshot_version': snapshot_version, 'current_version': current_version,
            'candidate_value': candidate_value, 'candidate_count': candidate_count,
            'suggestion': suggestion, 'actions': list(actions)}


def _empty_report(project_id=None, episode=None):
    return {'valid': True, 'errors': [], 'diff': {
        'project_id': project_id,
        'episode': {'id': episode.id, 'no': episode.data.get('no')} if episode is not None else None,
        'snapshot_version': '', 'candidate_version': '', 'input_fingerprint': '',
        'snapshot': [], 'candidate': [], 'conflicts': [], 'missing_snapshot': False,
        # 开工快照状态与原始值：空列表、字段缺失、类型或条目不可用分别可见。
        'snapshot_state': 'present', 'snapshot_empty': False, 'snapshot_problems': [],
        'snapshot_raw': [], 'snapshot_evidence': [], 'snapshot_started_at': None,
        'downstream': [], 'redacted': False}, 'actions': []}


def _project_episode(drama, db, row, data):
    request = data.get('request') if isinstance(data.get('request'), dict) else {}
    project_id = (getattr(row, 'parent', None) if row is not None else None) \
        or request.get('project_id') or data.get('project_id')
    episode_id = request.get('episode_id') or data.get('episode_id')
    project = db.get(Entity, project_id) if isinstance(project_id, str) else None
    episode = db.get(Entity, episode_id) if isinstance(episode_id, str) else None
    return (project if project is not None and project.kind == 'drama_project' else None,
            episode if episode is not None and episode.kind == 'drama_episode' else None)


def _active_profiles(db, project_id):
    return [row for row in db.scalars(select(Entity).where(
        Entity.parent == project_id, Entity.kind == ASSET_PROFILE_KIND)) if row.status == 'active']


def _profile_names(profile):
    return [profile.data.get('name') or '', *(profile.data.get('aliases') or [])]


def _raw_copy(value):
    """保留原始值用于如实回报；不可序列化的对象按类型名说明，避免把整份对象带出。"""
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [_raw_copy(item) for item in value[:20]]
    if isinstance(value, dict):
        return {str(key): _raw_copy(item) for key, item in list(value.items())[:20]}
    return '<%s>' % type(value).__name__


def _type_label(value):
    if value is None:
        return '空值'
    return {'list': '列表', 'dict': '对象', 'str': '文字', 'int': '整数',
            'float': '小数', 'bool': '布尔值'}.get(type(value).__name__, type(value).__name__)


def _snapshot(data):
    """读取开工快照并保留原始值：返回可用条目、编号索引和快照状态。

    空列表是“开工时清单为空”的已知状态，按未知处理，不算缺快照；字段缺失、类型错误、
    条目缺编号或版本分别进入 `problems` 单独报告，调用方据此逐项核对而不是整篇判坏。
    """
    if 'world' not in data:
        return [], {}, {'state': 'missing', 'raw': None, 'problems': [{
            'code': 'WORLD_SNAPSHOT_MISSING', 'field': 'world', 'location': '开工资产清单',
            'reason': '开工快照字段缺失（老轮次），无法确认开工时可用档案；需逐项核对当前版本',
            'raw_value': None}]}
    raw = data.get('world')
    if not isinstance(raw, list):
        return [], {}, {'state': 'invalid', 'raw': _raw_copy(raw), 'problems': [{
            'code': 'WORLD_SNAPSHOT_INVALID', 'field': 'world', 'location': '开工资产清单',
            'reason': '开工快照类型错误：期望列表，实际为%s；需逐项核对当前版本' % _type_label(raw),
            'raw_value': _raw_copy(raw)}]}
    if not raw:
        return [], {}, {'state': 'empty', 'raw': [], 'problems': []}
    items, problems, index = [], [], {}
    for number, item in enumerate(raw):
        location = '开工快照[%d]' % number
        if not isinstance(item, dict):
            problems.append({'code': 'WORLD_SNAPSHOT_INVALID', 'field': 'world',
                             'location': location,
                             'reason': '该条目不是对象，无法核对档案版本；保留原始值待逐项核对',
                             'raw_value': _raw_copy(item)})
            continue
        profile_id = item.get('id')
        if not isinstance(profile_id, str) or not profile_id.strip():
            problems.append({'code': 'WORLD_SNAPSHOT_INVALID', 'field': 'id', 'location': location,
                             'reason': '该条目缺少档案编号 id，无法按编号核对；保留原始值待逐项核对',
                             'raw_value': _raw_copy(item)})
            continue
        if 'version' not in item:
            problems.append({'code': 'WORLD_SNAPSHOT_INVALID', 'field': 'version',
                             'profile_id': profile_id,
                             'location': '%s %s' % (location, item.get('name') or ''),
                             'reason': '该条目缺少档案版本 version（快照值缺失），无法确认开工时版本；'
                                       '需逐项核对当前版本',
                             'raw_value': _raw_copy(item)})
        elif type(item.get('version')) is not int:
            problems.append({'code': 'WORLD_SNAPSHOT_INVALID', 'field': 'version',
                             'profile_id': profile_id,
                             'location': '%s %s' % (location, item.get('name') or ''),
                             'reason': '该条目档案版本 version 类型错误：期望整数，实际为%s；需逐项核对当前版本'
                                       % _type_label(item.get('version')),
                             'raw_value': _raw_copy(item)})
        items.append(item)
        index[profile_id] = item
    state = 'present' if items else 'invalid'
    return items, index, {'state': state, 'raw': _raw_copy(raw), 'problems': problems,
                          'invalid_entries': len(raw) - len(items)}


def _snapshot_version(items):
    if not items:
        return ''
    return world_fingerprint(sorted(({'profile_id': item['id'], 'version': item.get('version')}
                                     for item in items), key=lambda entry: entry['profile_id']))


def _world_outputs(data):
    steps = data.get('steps') if isinstance(data.get('steps'), dict) else {}
    world = steps.get('world') if isinstance(steps, dict) else None
    outputs = world.get('outputs') if isinstance(world, dict) else None
    if isinstance(outputs, list) and len(outputs) >= 2:
        return outputs[:2]
    return None


def _candidate_parts(candidate):
    if not isinstance(candidate, dict):
        return None
    records_key = handoff_key = None
    for key, value in candidate.items():
        if not isinstance(value, dict):
            continue
        if records_key is None and ('assets' in value or 'relations' in value):
            records_key = key
        elif handoff_key is None and ('scenes' in value or 'pending' in value):
            handoff_key = key
    if records_key is None or handoff_key is None:
        return None
    return {'records_key': records_key, 'handoff_key': handoff_key,
            'records': candidate[records_key], 'handoff': candidate[handoff_key]}


def _record_parts(data, final):
    """只读地取候选记录：优先已归一候选，其次轮次原稿；结构不成立时返回 (None, None, None)。"""
    if isinstance(final, dict):
        records = final.get('records')
        candidate = final.get('candidate')
        parts = _candidate_parts(candidate)
        if parts is not None:
            return parts['records'], parts['handoff'], parts
        if isinstance(records, dict):
            return records, None, None
    draft = data.get('world_draft')
    if isinstance(draft, dict):
        parts = _candidate_parts(draft)
        if parts is not None:
            return parts['records'], parts['handoff'], parts
        outputs = _world_outputs(data)
        if outputs is not None:
            try:
                normalized = normalize_world(draft, outputs)
            except (KeyError, TypeError):
                return None, None, None
            parts = _candidate_parts(normalized)
            if parts is not None:
                return parts['records'], parts['handoff'], parts
    return None, None, None


def _candidate_with(handoff, records, data, candidate):
    """把合并后的记录放回候选结构，保持本轮交付项名称不变。"""
    parts = _candidate_parts(candidate)
    if parts is not None:
        result = deepcopy(candidate)
        result[parts['records_key']] = deepcopy(records)
        return result
    outputs = _world_outputs(data) or ['assets', 'relations']
    return {outputs[0]: deepcopy(records), outputs[1]: deepcopy(handoff) if handoff else {'scenes': [], 'pending': []}}


def _state_view(db, profile):
    return asset_profile_states(db, profile)


def _effective_states(states, episode):
    """整理时可采用的状态：初始状态与早于本集末态的显式状态。"""
    if episode is None:
        return []
    return [state for state in states if state['episode_no'] is None or state['episode_no'] < episode.data.get('no')]


def _current_episode_state(profile, episode_id):
    return (profile.data.get('states') or {}).get(episode_id) if episode_id else None


def _downstream_states(db, profile, episode):
    if episode is None:
        return []
    return [{'profile_id': profile.id, 'name': profile.data.get('name'),
             'episode_id': state.get('episode_id'), 'episode_no': state['episode_no'],
             'state_id': state.get('id')}
            for state in _state_view(db, profile)
            if state['episode_no'] is not None and state['episode_no'] > episode.data.get('no')]


def _profile_view(db, profile, episode):
    states = _state_view(db, profile)
    effective = _effective_states(states, episode)
    return {'profile_id': profile.id, 'name': profile.data.get('name'),
            'type': profile.data.get('type'), 'current_version': profile.version,
            'created': getattr(profile, 'created', None),
            'updated': getattr(profile, 'updated', None),
            'description': profile.data.get('description'), 'aliases': list(profile.data.get('aliases') or []),
            'abstract': bool(profile.data.get('abstract')),
            'adopted_state': effective[-1] if effective else None,
            'states': [{'state_id': state.get('id'), 'episode_id': state.get('episode_id'),
                        'episode_no': state['episode_no'], 'description': state.get('description')}
                       for state in states],
            'downstream': _downstream_states(db, profile, episode)}


# ---------------------------------------------------------------- 复用合并
def _candidate_index(profiles):
    index = {}
    for profile in profiles:
        for name in _profile_names(profile):
            key = _casefold(name)
            if key and profile not in index.setdefault(key, []):
                index[key].append(profile)
    return index


def _find_target(assets, profile_id, name):
    matches = [index for index, asset in enumerate(assets)
               if isinstance(asset, dict) and asset.get('profile_id') == profile_id]
    if matches:
        return matches[0] if len(matches) == 1 else None
    if not name:
        return None
    matches = [index for index, asset in enumerate(assets)
               if isinstance(asset, dict) and _casefold(asset.get('name')) == _casefold(name)
               and not asset.get('profile_id')]
    return matches[0] if len(matches) == 1 else None


def _reuse_record(current, entry, profile, issues, location):
    """把候选记录整理成复用记录：保留编号与类型，去掉新建初始状态，说明沿用公用说明。"""
    raw = entry.get('record')
    record = {'name': profile.data.get('name'), 'type': profile.data.get('type'),
              'profile_id': profile.id}
    if raw is not None:
        if not isinstance(raw, dict):
            issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'record', location,
                                 '替换记录必须是对象'))
            return None
        unknown = sorted(set(raw) - set(WORLD_RECORD_FIELDS))
        if unknown:
            issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'record', location,
                                 '替换记录含不支持的字段：' + '、'.join(unknown)))
            return None
        if _casefold(raw.get('name')) and _casefold(raw.get('name')) != _casefold(profile.data.get('name')):
            issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'record', location,
                                 '复用记录名称须等于档案名称《%s》，不能改成“%s”'
                                 % (profile.data.get('name'), raw.get('name'))))
            return None
        if raw.get('type') and raw.get('type') != profile.data.get('type'):
            issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'record', location,
                                 '复用记录类型须与档案一致（%s）' % profile.data.get('type')))
            return None
        if 'initial_state' in raw:
            issues.append(_error('WORLD_LEGACY_FIELD_RESIDUE', 'adoption', 'record', location,
                                 '复用档案不能写新建用的初始状态，请从替换记录移除 initial_state'))
            return None
        if 'description' in raw and _text(raw.get('description')) != _text(profile.data.get('description')):
            issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'record', location,
                                 '复用记录的说明沿用档案公用说明，不能替换为“%s”' % raw.get('description')))
            return None
        record.update({key: value for key, value in raw.items()
                       if key not in ('initial_state', 'description')})
    for field in ('episode_end_state', 'abstract'):
        if field in entry:
            record[field] = entry[field]
        elif field in current:
            record[field] = current[field]
    record.pop('description', None)
    record.pop('initial_state', None)
    remove = entry.get('remove')
    if remove is not None:
        if not isinstance(remove, list) or any(not isinstance(item, str) for item in remove):
            issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'remove', location,
                                 '明确移除的字段须用字段名列表'))
            return None
        unknown = sorted(set(remove) - set(REUSE_REMOVABLE_FIELDS))
        if unknown:
            issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'remove', location,
                                 '不能移除这些字段：' + '、'.join(unknown)))
            return None
        if 'episode_end_state' in remove and 'episode_end_state' in entry:
            issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'remove', location,
                                 '同一采用项不能既移除又替换本集末状态'))
            return None
        for field in remove:
            record.pop(field, None)
    if 'episode_end_state' in record and not nonempty_text(record['episode_end_state']):
        issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'episode_end_state', location,
                             '本集末状态须为非空文字'))
        return None
    if 'abstract' in record and type(record['abstract']) is not bool:
        issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'abstract', location,
                             'abstract 须为布尔值'))
        return None
    return record


def _merge_reuse_records(records, adoptions, profiles, snapshot_by_id):
    """按采用项装配合并后的候选记录；只改确认过的条目，其余原样保留。"""
    assets = [dict(item) if isinstance(item, dict) else item
              for item in (records.get('assets') if isinstance(records.get('assets'), list) else [])]
    relations = [dict(item) if isinstance(item, dict) else item
                 for item in (records.get('relations') if isinstance(records.get('relations'), list) else [])]
    issues, confirmed, targets, renamed = [], [], {}, {}
    by_id = {profile.id: profile for profile in profiles}
    if not isinstance(adoptions, list):
        return {'assets': assets, 'relations': relations}, \
            [_error('WORLD_ASSET_CONFLICT', 'adoption', 'adoptions', '采用项',
                    '采用项须为列表')], confirmed
    for number, entry in enumerate(adoptions):
        location = f'采用项[{number}]'
        if not isinstance(entry, dict):
            issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'adoptions', location,
                                 '采用项必须是对象'))
            continue
        profile_id = _text(entry.get('profile_id'))
        if not profile_id:
            issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'profile_id', location,
                                 '采用项须填写要沿用的档案编号 profile_id'))
            continue
        profile = by_id.get(profile_id)
        if profile is None:
            issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'profile_id', location,
                                 '档案编号 %s 不属于本项目的可用档案' % profile_id))
            continue
        target = _find_target(assets, profile_id, _text(entry.get('name')))
        if target is None:
            issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'name', location,
                                 '采用项在候选记录里找不到唯一对应资产，请按档案编号或名称对应'))
            continue
        if target in targets:
            issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'profile_id', location,
                                 '同一资产只能采用一次'))
            continue
        if entry.get('type') and entry['type'] != profile.data.get('type'):
            issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'type', location,
                                 '采用项类型与档案《%s》不一致（%s）'
                                 % (profile.data.get('name'), profile.data.get('type'))))
            continue
        adopted_version = entry.get('adopted_version')
        if adopted_version is None:
            issues.append(_error('WORLD_ASSET_CONFLICT', 'adoption', 'adopted_version', location,
                                 '采用项须写明确认的档案版本 adopted_version'))
            continue
        if adopted_version != profile.version:
            issues.append(_error('WORLD_VERSION_CHANGED', 'adoption', 'adopted_version', location,
                                 '确认的档案版本已再次变化（确认 %s，当前 %s），请重新读取并确认'
                                 % (adopted_version, profile.version)))
            continue
        snapshot_item = snapshot_by_id.get(profile_id)
        snapshot_version = snapshot_item.get('version') if isinstance(snapshot_item, dict) else None
        if 'snapshot_version' in entry and entry.get('snapshot_version') != snapshot_version:
            issues.append(_error('WORLD_VERSION_CHANGED', 'adoption', 'snapshot_version', location,
                                 '采用项记录的开工快照版本与轮次保留的快照不一致，请重新预览'))
            continue
        record = _reuse_record(assets[target], entry, profile, issues, location)
        if record is None:
            continue
        old_name = _text(assets[target].get('name'))
        if _casefold(old_name) != _casefold(record['name']):
            renamed[_casefold(old_name)] = record['name']
        assets[target] = record
        targets[target] = entry
        confirmed.append({'profile_id': profile_id, 'entry': entry, 'profile': profile,
                          'snapshot_version': snapshot_version, 'index': target})
    if renamed:
        relations = [{**item, 'from': renamed.get(_casefold(item.get('from')), item.get('from')),
                      'to': renamed.get(_casefold(item.get('to')), item.get('to'))}
                     if isinstance(item, dict) else item for item in relations]
    return {'assets': assets, 'relations': relations}, issues, confirmed


def _reuse_fingerprint(row, data, adoptions, profiles, snapshot_by_id):
    """采用结果的输入指纹：档案版本、确认范围和本轮资料版本；输入一变即失效。"""
    by_id = {profile.id: profile for profile in profiles}
    canonical = []
    for entry in sorted((item for item in adoptions if isinstance(item, dict)),
                        key=lambda item: (_text(item.get('profile_id')), _text(item.get('name')))):
        profile_id = _text(entry.get('profile_id'))
        profile = by_id.get(profile_id)
        canonical.append({'profile_id': profile_id, 'adopted_version': entry.get('adopted_version'),
                          'snapshot_version': entry.get('snapshot_version'),
                          'current_version': profile.version if profile is not None else None,
                          'name': _text(entry.get('name')),
                          'episode_end_state': entry.get('episode_end_state'),
                          'remove': sorted(item for item in (entry.get('remove') or [])
                                           if isinstance(item, str)),
                          'record': entry.get('record')})
    return world_fingerprint({
        'input': {'adopted': data.get('adopted'), 'adopted_script': data.get('adopted_script'),
                  'revision': (data.get('request') or {}).get('revision')
                  if isinstance(data.get('request'), dict) else None},
        'adoptions': canonical})


# ---------------------------------------------------------------- 发布校验
def _document_error(drama, db, episode_id, data, key, doc_type, label, redacted_report):
    adoption = data.get(key)
    if not isinstance(adoption, dict) or not isinstance(adoption.get('document_id'), str):
        redacted_report['errors'].append(
            _error('WORLD_INPUT_CHANGED', 'input', key, label, '缺少本轮采用的%s版本' % label))
        return
    try:
        document = drama._production_document(db, episode_id, adoption['document_id'], doc_type)
    except DramaError as error:
        redacted_report['errors'].append(_error('WORLD_INPUT_CHANGED', 'input', key, label,
                                                error.message))
        return
    if revision(document) != {'document_id': adoption['document_id'],
                              'revision': adoption.get('revision')}:
        redacted_report['errors'].append(_error(
            'WORLD_INPUT_CHANGED', 'input', key, label,
            '本轮采用的%s已更新（采用修订 %s，当前 %s），请按新版本重新开工'
            % (label, adoption.get('revision'), document.data.get('revision') or 1)))


def _evaluate(drama, db, row, data, final=None, *, author=None, task=None, adoptions_override=None):
    """一次装配全部只读校验上下文：文档、集内状态、快照、档案、候选、关联与集末状态。"""
    data = data if isinstance(data, dict) else {}
    report = _empty_report()
    context = {'data': data, 'project': None, 'episode': None, 'records': None, 'handoff': None,
               'candidate': None, 'parts': None, 'profiles': [], 'snapshot': [], 'snapshot_by_id': {},
               'confirmed': [], 'adoptions': [], 'candidate_assets': []}
    expected_author = (data.get('agents') or {}).get('world') if isinstance(data.get('agents'), dict) else None
    actual_author = author or (task.get('agent') if isinstance(task, dict) else None)
    if actual_author and expected_author and actual_author != expected_author:
        report['valid'] = False
        report['diff']['redacted'] = True
        report['errors'].append(_error('SCOPE_MISMATCH', 'identity', 'author', '当前劳动者',
                                       '只允许本任务原作者采用当前档案并确认放行'))
        report['actions'] = [_action('MANUAL_REVIEW')]
        return report, context
    project, episode = _project_episode(drama, db, row, data)
    context['project'], context['episode'] = project, episode
    report['diff']['project_id'] = project.id if project is not None else None
    if episode is not None:
        report['diff']['episode'] = {'id': episode.id, 'no': episode.data.get('no')}
    if project is None or project.status == 'deleted':
        report['valid'] = False
        report['errors'].append(_error('WORLD_INPUT_CHANGED', 'input', 'project_id', '项目',
                                       '项目不存在或已移除，请核对项目编号'))
        report['actions'] = [_action('MANUAL_REVIEW')]
        return report, context
    if episode is None or episode.status == 'deleted' or episode.parent != project.id:
        report['valid'] = False
        report['errors'].append(_error('WORLD_INPUT_CHANGED', 'episode', 'episode_id', '本集',
                                       '本集已移除或不属于该项目'))
        report['actions'] = [_action('MANUAL_REVIEW')]
        return report, context

    # 采用剧本与导演稿：历史留存（pinned_to）只保存旧版，不核对当前采用版本。
    if not data.get('pinned_to'):
        _document_error(drama, db, episode.id, data, 'adopted', 'director_design', '采用导演稿', report)
        _document_error(drama, db, episode.id, data, 'adopted_script', 'script', '采用剧本', report)
    else:
        report['diff']['input_fingerprint'] = 'pinned'
    if any(key in data for key in ('prior_check', 'prior_adoption')) and not data.get('pinned_to'):
        if (data.get('prior_check') != episode.data.get('physical_world_check')
                or data.get('prior_adoption') != episode.data.get('physical_world_started')):
            report['errors'].append(_error(
                'WORLD_VERSION_CHANGED', 'episode', 'physical_world_check', '本集',
                '本集开工后已被另一项任务更新，请核对当前采用的整理结果与放行记录'))

    # 开工快照与当前档案分开判定：空列表是已知状态，字段缺失、类型或条目不可用单独报告。
    snapshot, snapshot_by_id, snapshot_info = _snapshot(data)
    context['snapshot'], context['snapshot_by_id'] = snapshot, snapshot_by_id
    context['snapshot_info'] = snapshot_info
    state = snapshot_info['state']
    report['diff']['snapshot'] = [{'profile_id': item['id'], 'name': item.get('name'),
                                   'type': item.get('type'), 'version': item.get('version')}
                                  for item in snapshot]
    report['diff']['snapshot_version'] = _snapshot_version(snapshot)
    report['diff']['snapshot_state'] = state
    report['diff']['snapshot_empty'] = state == 'empty'
    report['diff']['snapshot_problems'] = _raw_copy(snapshot_info['problems'])
    report['diff']['snapshot_raw'] = _raw_copy(snapshot_info.get('raw'))
    # 只有字段缺失、类型错误或条目全部不可用才算“缺快照”；空列表按未知处理，不再判成缺快照。
    report['diff']['missing_snapshot'] = state in ('missing', 'invalid')
    profiles = _active_profiles(db, project.id)
    context['profiles'] = profiles
    by_profile_id = {profile.id: profile for profile in profiles}
    index = _candidate_index(profiles)
    started_at = getattr(row, 'created', None)
    report['diff']['snapshot_started_at'] = started_at
    report['diff']['snapshot_evidence'] = [
        {'profile_id': profile.id, 'name': profile.data.get('name'),
         'type': profile.data.get('type'), 'version': profile.version,
         'created': getattr(profile, 'created', None),
         'created_after_start': bool(started_at and getattr(profile, 'created', 0) > started_at),
         'in_snapshot': profile.id in snapshot_by_id}
        for profile in profiles]
    # 开工快照不可用的原因单独成项，不并入资产冲突；字段缺失保留旧错误码，类型与条目用新错误码。
    for problem in snapshot_info['problems']:
        code = problem.get('code') or 'WORLD_SNAPSHOT_INVALID'
        if state == 'missing' and code == 'WORLD_SNAPSHOT_MISSING':
            continue  # 字段缺失在资产检查结束后按首条错误单独插入，保持旧协议顺序
        report['errors'].append(_error(code, 'snapshot', problem.get('field'),
                                       problem.get('location'), problem.get('reason')))
    if state == 'empty':
        report['diff']['snapshot_reason'] = ('开工时保存的资产清单是空列表（字段存在），'
                                             '无法确认开工时已有档案；按未知处理，需逐项确认当前档案')
    elif state == 'present' and snapshot_info['problems']:
        report['diff']['snapshot_reason'] = '开工快照部分条目不可用，已逐项列出缺失项，需逐项核对当前版本'

    records, handoff, parts = _record_parts(data, final)
    if records is None:
        report['valid'] = False
        report['errors'].append(_error('WORLD_ASSET_CONFLICT', 'assets', 'candidate', '本轮候选',
                                       '取不到本轮最终的资产与关联记录，请先交完整物理世界整理记录'))
        report['actions'] = [_action('MANUAL_REVIEW')]
        return report, context
    context['records'], context['handoff'], context['parts'] = records, handoff, parts
    report['diff']['candidate_version'] = world_fingerprint({'records': records, 'handoff': handoff})
    adoptions = adoptions_override if adoptions_override is not None else data.get('world_adoptions')
    adoptions = adoptions if isinstance(adoptions, list) else []
    context['adoptions'] = adoptions
    merged, merge_issues, confirmed = _merge_reuse_records(records, adoptions, profiles, snapshot_by_id)
    context['records'], context['confirmed'] = merged, confirmed
    report['errors'].extend(merge_issues)
    if adoptions and adoptions_override is None:
        recorded = data.get('world_reuse') if isinstance(data.get('world_reuse'), dict) else None
        current = _reuse_fingerprint(row, data, adoptions, profiles, snapshot_by_id)
        if recorded is None:
            report['errors'].append(_error(
                'WORLD_VERSION_CHANGED', 'adoption', 'world_reuse', '采用结果',
                '本轮已填采用项但缺少确认记录，请按当前资料重新预览并确认后再放行'))
        elif recorded.get('fingerprint') != current:
            report['errors'].append(_error(
                'WORLD_VERSION_CHANGED', 'adoption', 'world_reuse', '采用结果',
                '输入已变化，此前确认采用的资料版本失效，请按当前档案与采用稿重新预览确认'))
    assets = merged['assets']
    relations = merged['relations']
    adopted_by_profile = {item['profile_id']: item for item in confirmed}

    # 资产：一次检查全部资产、别名、类型、重复引用与集末状态。
    candidate_assets, seen_names, used_profiles = [], set(), {}
    for number, asset in enumerate(assets):
        if not isinstance(asset, dict):
            report['errors'].append(_error('WORLD_ASSET_CONFLICT', 'assets', 'assets',
                                           f'资产[{number}]', '资产记录必须是对象'))
            continue
        name = _text(asset.get('name'))
        profile_id = asset.get('profile_id')
        location = f'资产[{number}] {name}' if name else f'资产[{number}]'
        candidate_assets.append({'index': number, 'name': name, 'type': asset.get('type'),
                                 'profile_id': profile_id,
                                 'fields': [key for key in WORLD_RECORD_FIELDS if key in asset],
                                 'status': 'reuse' if profile_id else 'new'})
        if _casefold(name) in seen_names:
            report['errors'].append(_error('WORLD_ASSET_CONFLICT', 'assets', 'name', location,
                                           '同一资产名称重复登记，请合并为一条记录'))
        seen_names.add(_casefold(name))
        if profile_id:
            profile = by_profile_id.get(profile_id)
            if profile is None:
                # 编号错误与项目内不可用分开报：知识库资源编号、停用档案、其它对象类型各有原因。
                record = db.get(Entity, profile_id) if isinstance(profile_id, str) else None
                same_name = index.get(_casefold(name), [])
                hint = ('；项目内同名档案：' + '、'.join('《%s》(%s, 版本 %s)'
                                                       % (item.data.get('name'), item.id, item.version)
                                                       for item in same_name)) if same_name else ''
                if record is not None and record.kind == KB_RESOURCE_KIND:
                    reason = ('填写的编号 %s 是项目知识库资源编号（%s），不是资产档案编号，不能用于沿用%s'
                              % (profile_id, record.data.get('title') or record.data.get('name') or '资源',
                                 hint))
                    category = '编号对象类型不符'
                elif record is not None and record.kind == ASSET_PROFILE_KIND:
                    reason = ('填写的档案 %s 已停用或不属于本项目，当前项目不可用%s'
                              % (profile_id, hint))
                    category = '项目内不可用'
                elif record is not None:
                    reason = ('填写的编号 %s 不是资产档案（实际对象类型为 %s），不能用于沿用%s'
                              % (profile_id, record.kind, hint))
                    category = '编号对象类型不符'
                else:
                    reason = ('填写的编号 %s 不是当前项目的资产档案编号，项目内没有这条可用档案%s'
                              % (profile_id, hint))
                    category = '项目内不可用'
                report['errors'].append(_error(
                    'WORLD_ASSET_CONFLICT', 'assets', 'profile_id', location, reason))
                report['diff']['conflicts'].append(_conflict(
                    'WORLD_ASSET_CONFLICT', 'assets', 'profile_id', location, category,
                    name=name, type=asset.get('type'),
                    profile_id=profile_id, current_version=None,
                    suggestion=('改用当前项目档案编号；' + hint[1:] if hint else
                                '重新读取当前项目档案后再填写编号'),
                    actions=('PROVIDE_PROFILE_ID', 'REUSE_CURRENT', 'MANUAL_REVIEW')))
                continue
            if profile_id in used_profiles:
                report['errors'].append(_error(
                    'WORLD_ASSET_CONFLICT', 'assets', 'profile_id', location,
                    '同一档案被多条记录重复沿用（另见 %s），请合并为一条'
                    % ', '.join(candidate_assets[used_profiles[profile_id]]['name'] for _ in (0,))))
                continue
            used_profiles[profile_id] = number
            if asset.get('type') != profile.data.get('type'):
                report['errors'].append(_error(
                    'WORLD_ASSET_CONFLICT', 'assets', 'type', location,
                    '类型与档案《%s》不符（档案为 %s），请按档案类型登记'
                    % (profile.data.get('name'), profile.data.get('type'))))
                report['diff']['conflicts'].append(_conflict(
                    'WORLD_ASSET_CONFLICT', 'assets', 'type', location,
                    '沿用记录类型与档案不一致', name=name, type=asset.get('type'), profile_id=profile_id,
                    snapshot_version=(snapshot_by_id.get(profile_id) or {}).get('version'),
                    current_version=profile.version, candidate_value=asset.get('type'),
                    suggestion='按档案类型 %s 修正' % profile.data.get('type'),
                    actions=('MANUAL_REVIEW',)))
            if _casefold(name) not in {_casefold(item) for item in _profile_names(profile)}:
                report['errors'].append(_error(
                    'WORLD_ASSET_CONFLICT', 'assets', 'name', location,
                    '沿用记录名称须等于档案名称《%s》或其别名，当前为“%s”'
                    % (profile.data.get('name'), name)))
            snapshot_item = snapshot_by_id.get(profile_id)
            snapshot_version = snapshot_item.get('version') if isinstance(snapshot_item, dict) else None
            if profile_id not in adopted_by_profile:
                if snapshot_item is None:
                    empty_note = ('开工资产清单为空，按未知处理' if state == 'empty'
                                  else '开工快照中没有该档案')
                    report['errors'].append(_error(
                        'WORLD_SNAPSHOT_MISSING', 'snapshot', 'profile_id', location,
                        '%s，无法确认沿用版本；请核对当前档案后显式采用' % empty_note))
                    report['diff']['conflicts'].append(_conflict(
                        'WORLD_SNAPSHOT_MISSING', 'snapshot', 'profile_id', location,
                        empty_note, name=name, type=asset.get('type'),
                        profile_id=profile_id, current_version=profile.version,
                        candidate_value=profile_id,
                        suggestion='按当前档案版本显式采用后放行',
                        actions=('REUSE_CURRENT', 'REFRESH_SNAPSHOT')))
                elif snapshot_version != profile.version:
                    report['errors'].append(_error(
                        'WORLD_VERSION_CHANGED', 'assets', 'profile_id', location,
                        '档案《%s》已变化（快照版本 %s，当前 %s）；请重新读取并显式采用当前档案'
                        % (profile.data.get('name'), snapshot_version, profile.version)))
                    report['diff']['conflicts'].append(_conflict(
                        'WORLD_VERSION_CHANGED', 'assets', 'profile_id', location,
                        '开工后档案版本已变化', name=name, type=asset.get('type'),
                        profile_id=profile_id, snapshot_version=snapshot_version,
                        current_version=profile.version, candidate_value=profile_id,
                        suggestion='核对当前档案后显式采用，或按新版本重新开工',
                        actions=('REUSE_CURRENT', 'REFRESH_SNAPSHOT', 'REOPEN_WITH_NEW_VERSION')))
            if 'initial_state' in asset:
                report['errors'].append(_error(
                    'WORLD_LEGACY_FIELD_RESIDUE', 'assets', 'initial_state', location,
                    '沿用档案不能再写新建用的初始状态，请移除 initial_state'))
                report['diff']['conflicts'].append(_conflict(
                    'WORLD_LEGACY_FIELD_RESIDUE', 'assets', 'initial_state', location,
                    '旧字段残留：新建初始状态', name=name, type=asset.get('type'),
                    profile_id=profile_id, snapshot_version=snapshot_version,
                    current_version=profile.version, candidate_value=asset.get('initial_state'),
                    suggestion='沿用档案公用说明与已确认状态，本集变化写入本集末状态',
                    actions=('REMOVE_STALE_FIELDS',)))
            if 'description' in asset and _text(asset.get('description')) != _text(profile.data.get('description')):
                report['errors'].append(_error(
                    'WORLD_LEGACY_FIELD_RESIDUE', 'assets', 'description', location,
                    '沿用档案的说明须沿用公用说明，不能改写为“%s”' % asset.get('description')))
                report['diff']['conflicts'].append(_conflict(
                    'WORLD_LEGACY_FIELD_RESIDUE', 'assets', 'description', location,
                    '旧字段残留：与公用说明不一致', name=name, type=asset.get('type'),
                    profile_id=profile_id, snapshot_version=snapshot_version,
                    current_version=profile.version, candidate_value=asset.get('description'),
                    suggestion='沿用档案公用说明：%s' % profile.data.get('description'),
                    actions=('REMOVE_STALE_FIELDS',)))
            for downstream in _downstream_states(db, profile, episode):
                report['diff']['downstream'].append(downstream)
            if asset.get('episode_end_state') and _current_episode_state(profile, episode.id):
                candidate_assets[-1]['replaces_episode_state'] = True
            if asset.get('episode_end_state'):
                candidate_assets[-1]['episode_end_state'] = asset.get('episode_end_state')
        else:
            candidates = index.get(_casefold(name), [])
            if candidates:
                names = '、'.join('《%s》(%s, 版本 %s)' % (item.data.get('name'), item.id, item.version)
                                 for item in candidates)
                report['errors'].append(_error(
                    'WORLD_ASSET_CONFLICT', 'assets', 'profile_id', location,
                    '项目已有同名或同别名档案，不能新建重复档案；候选：%s。请填写档案编号显式采用，'
                    '不同实体或资料冲突时交人工判断' % names))
                for candidate in candidates:
                    report['diff']['conflicts'].append(_conflict(
                        'WORLD_ASSET_CONFLICT', 'assets', 'profile_id', location,
                        '同名或同别名资产与新建记录冲突', name=name, type=asset.get('type'),
                        profile_id=candidate.id, current_version=candidate.version,
                        candidate_value=asset.get('description'), candidate_count=len(candidates),
                        suggestion=('如为同一实体，按当前版本显式采用；如确为不同实体，交人工判断')
                        + ('（同名候选不止一个，请人工选定）' if len(candidates) > 1 else ''),
                        actions=('PROVIDE_PROFILE_ID', 'REUSE_CURRENT', 'CHOOSE_CANDIDATE', 'MANUAL_REVIEW')))
                if len(candidates) > 1:
                    candidate_assets[-1]['candidate_count'] = len(candidates)
    # 快照不可用的整体提示：只对字段缺失/类型错误补一条总因，空列表按未知处理不补缺快照。
    needs_snapshot = bool(adoptions) or any(
        isinstance(asset, dict) and (asset.get('profile_id') or index.get(_casefold(asset.get('name'))))
        for asset in assets)
    if state == 'missing' and needs_snapshot and any(
            error['code'] in ('WORLD_SNAPSHOT_MISSING', 'WORLD_ASSET_CONFLICT')
            for error in report['errors']):
        report['errors'].insert(0, _error(
            'WORLD_SNAPSHOT_MISSING', 'snapshot', 'world', '项目',
            '开工快照字段缺失（老轮次）：无法确认沿用档案的版本；请重新读取当前档案并显式采用'))
    elif state == 'invalid' and needs_snapshot:
        report['errors'].insert(0, _error(
            'WORLD_SNAPSHOT_INVALID', 'snapshot', 'world', '项目',
            '开工快照类型或条目不可用（已保留原值）：无法确认沿用档案的版本；'
            '请逐项核对当前档案后显式采用'))

    # 关联：一次检查重复引用、自连与标签冲突。
    relation_keys = {}
    for number, relation in enumerate(relations):
        if not isinstance(relation, dict):
            report['errors'].append(_error('WORLD_REFERENCE_CONFLICT', 'relations', 'relations',
                                           f'关联[{number}]', '关联必须是对象'))
            continue
        start, end, label = _text(relation.get('from')), _text(relation.get('to')), _text(relation.get('label'))
        location = f'关联[{number}] {start} → {end} {label}'.strip()
        if start not in {_text(asset.get('name')) for asset in assets if isinstance(asset, dict)} \
                or end not in {_text(asset.get('name')) for asset in assets if isinstance(asset, dict)}:
            report['errors'].append(_error(
                'WORLD_REFERENCE_CONFLICT', 'relations', 'from', location,
                '关联须连接本轮已登记的资产，当前起点或终点不在资产记录中'))
            continue
        if start == end:
            report['errors'].append(_error(
                'WORLD_REFERENCE_CONFLICT', 'relations', 'to', location,
                '关联不能把资产连到自身，请改为资产间的直接关系'))
        key = (start, end, label)
        if key in relation_keys:
            previous = relation_keys[key]
            if _text(previous.get('description')) == _text(relation.get('description')):
                report['errors'].append(_error(
                    'WORLD_REFERENCE_CONFLICT', 'relations', 'label', location,
                    '同一对资产、同一标签的关联重复登记，请保留一条'))
            else:
                report['errors'].append(_error(
                    'WORLD_REFERENCE_CONFLICT', 'relations', 'description', location,
                    '同一关联标签下的说明冲突（“%s”与“%s”），请人工确认保留哪一条'
                    % (previous.get('description'), relation.get('description'))))
            report['diff']['conflicts'].append(_conflict(
                'WORLD_REFERENCE_CONFLICT', 'relations', 'label', location,
                '重复引用或关联冲突', name=start or None, candidate_value=label,
                suggestion='按已登记资产合并为一条关联并保留唯一说明',
                actions=('FIX_REFERENCES', 'MANUAL_REVIEW')))
        else:
            relation_keys[key] = relation
    report['diff']['candidate'] = candidate_assets
    # 指纹要覆盖候选档案版本：同名候选在预览后建新版本、停用或改名都须让预览令牌失效，
    # 否则模型会拿旧预览去确认一份已经变化的当前档案。
    candidate_versions = {}
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        matches = index.get(_casefold(asset.get('name')), [])
        for candidate in matches:
            candidate_versions[candidate.id] = candidate.version
    for profile_id in used_profiles:
        profile = by_profile_id.get(profile_id)
        if profile is not None:
            candidate_versions.setdefault(profile.id, profile.version)
    report['diff']['input_fingerprint'] = world_fingerprint({
        'project_id': project.id, 'episode_id': episode.id,
        'adopted': data.get('adopted'), 'adopted_script': data.get('adopted_script'),
        'prior_check': data.get('prior_check'), 'prior_adoption': data.get('prior_adoption'),
        'snapshot': report['diff']['snapshot_version'],
        'snapshot_state': state,
        'snapshot_problems': [{'code': item.get('code'), 'field': item.get('field'),
                               'profile_id': item.get('profile_id')}
                              for item in snapshot_info['problems']],
        'profiles': sorted(({'profile_id': profile_id,
                             'current_version': (by_profile_id.get(profile_id).version
                                                 if by_profile_id.get(profile_id) else None)}
                            for profile_id in used_profiles), key=lambda item: item['profile_id']),
        'candidates': sorted(({'profile_id': profile_id, 'current_version': version}
                              for profile_id, version in candidate_versions.items()),
                             key=lambda item: item['profile_id'])})
    report['valid'] = not report['errors']
    report['actions'] = _collect_actions(report['errors'], report['diff'], adoptions, report['valid'])
    context['candidate'] = _candidate_with(handoff, merged, data, final.get('candidate') if isinstance(final, dict) else None)
    return report, context


def _collect_actions(errors, diff, adoptions, valid):
    codes = {error['code'] for error in errors}
    actions = set()
    if not errors:
        if adoptions:
            actions.add('CONFIRM_REUSE')
        return [_action(code) for code in ACTION_ORDER if code in actions]
    if 'WORLD_SNAPSHOT_MISSING' in codes or 'WORLD_SNAPSHOT_INVALID' in codes \
            or 'WORLD_VERSION_CHANGED' in codes:
        actions.update(('REUSE_CURRENT', 'REFRESH_SNAPSHOT'))
    if 'WORLD_VERSION_CHANGED' in codes:
        actions.add('REOPEN_WITH_NEW_VERSION')
    if 'WORLD_LEGACY_FIELD_RESIDUE' in codes:
        actions.add('REMOVE_STALE_FIELDS')
    if 'WORLD_ASSET_CONFLICT' in codes:
        actions.update(('PROVIDE_PROFILE_ID', 'MANUAL_REVIEW', 'REUSE_CURRENT'))
        if any((item.get('candidate_count') or 0) > 1 for item in diff.get('conflicts') or []):
            actions.add('CHOOSE_CANDIDATE')
    if 'WORLD_REFERENCE_CONFLICT' in codes:
        actions.update(('FIX_REFERENCES', 'MANUAL_REVIEW'))
    if 'SCOPE_MISMATCH' in codes:
        actions.add('MANUAL_REVIEW')
    if not actions:
        actions.add('MANUAL_REVIEW')
    return [_action(code) for code in ACTION_ORDER if code in actions]


def _raise_world_error(report):
    first = report['errors'][0]
    status = CONFLICT_CODES.get(first['code'], 400)
    return DramaError(first['code'], first['reason'], status,
                      extra={'errors': report['errors'], 'diff': report['diff'],
                             'actions': report['actions']})


def world_release_validate(drama, db, row, data=None, final=None, *, author=None, task=None):
    """只读发布校验：一次返回全部错项与差异，供预检与正式发布共用；不写库、不占回执。"""
    report, _ = _evaluate(drama, db, row, data, final, author=author, task=task)
    return report


def world_asset_reuse_preview(drama, db, row, data=None, final=None, *, author=None, task=None):
    """只读差异预览：列出候选档案、版本、上下游影响与建议的显式采用项，供放行前确认。

    与正式校验共用同一次只读求值，不写库、不占回执；`preview_version` 与放行校验的输入指纹一致，
    确认时必须原样带回，档案版本或采用稿在预览后变化会返回新差异。
    """
    report, context = _evaluate(drama, db, row, data, final, author=author, task=task)
    data = context['data']
    episode = context['episode']
    records = context['records'] or {'assets': [], 'relations': []}
    index = _candidate_index(context['profiles'])
    snapshot_by_id = context['snapshot_by_id']
    started_at = report['diff'].get('snapshot_started_at')
    confirmed_ids = {item.get('profile_id') for item in context.get('confirmed') or []}
    items = []
    for number, asset in enumerate(records.get('assets') or []):
        if not isinstance(asset, dict):
            continue
        name = _text(asset.get('name'))
        profile_id = asset.get('profile_id')
        item = {'index': number, 'name': name, 'type': asset.get('type'), 'profile_id': profile_id,
                'location': f'资产[{number}] {name}'.strip(),
                'field': 'profile_id' if profile_id else 'name',
                'current_value': (asset.get('description') if not profile_id else profile_id),
                'status': 'new', 'snapshot_version': None, 'current_version': None,
                'snapshot_state': report['diff'].get('snapshot_state'),
                'candidates': [], 'downstream': [], 'allowed_actions': [],
                'episode_end_state': asset.get('episode_end_state'),
                'replaces_episode_state': False, 'confirmed': False,
                'reason': '', 'blocking': False}
        profile = next((row_ for row_ in context['profiles'] if row_.id == profile_id), None) \
            if profile_id else None
        if profile is not None:
            item['status'] = 'reuse'
            item['current_version'] = profile.version
            item['snapshot_version'] = (snapshot_by_id.get(profile_id) or {}).get('version')
            item['candidates'] = [_profile_view(db, profile, episode)]
            item['current_value'] = _profile_view(db, profile, episode).get('description')
            item['downstream'] = _downstream_states(db, profile, episode)
            item['replaces_episode_state'] = bool(asset.get('episode_end_state')
                                                 and _current_episode_state(profile, episode.id))
            if item['snapshot_version'] is None:
                item['blocking'] = True
                item['allowed_actions'] = ['REUSE_CURRENT', 'REFRESH_SNAPSHOT']
                item['reason'] = ('开工清单为空或该档案不在开工快照中，需按当前档案编号显式采用'
                                  if report['diff'].get('snapshot_state') in ('empty', 'invalid')
                                  else '开工时没有这份档案的快照，需核对当前档案后显式采用')
            elif item['snapshot_version'] != item['current_version']:
                item['blocking'] = True
                item['allowed_actions'] = ['REUSE_CURRENT', 'REFRESH_SNAPSHOT',
                                           'REOPEN_WITH_NEW_VERSION']
                item['reason'] = '开工后档案版本已变化，需确认是否采用当前档案'
            if profile_id in confirmed_ids:
                # 本轮已确认沿用的档案不再算差异：回显确认结果，剩余差异只看未确认项。
                item['confirmed'] = True
                item['blocking'] = False
                item['allowed_actions'] = []
                item['reason'] = '已确认按当前档案版本沿用'
        else:
            candidates = index.get(_casefold(name), [])
            if candidates:
                item['status'] = 'candidate'
                item['blocking'] = True
                item['candidates'] = [_profile_view(db, profile_, episode) for profile_ in candidates]
                item['downstream'] = [state for profile_ in candidates
                                      for state in _downstream_states(db, profile_, episode)]
                if len(candidates) == 1:
                    item['snapshot_version'] = (snapshot_by_id.get(candidates[0].id) or {}).get('version')
                    item['allowed_actions'] = ['REUSE_CURRENT', 'REFRESH_SNAPSHOT']
                else:
                    item['allowed_actions'] = ['CHOOSE_CANDIDATE', 'MANUAL_REVIEW']
                item['reason'] = ('项目已有同名或同别名档案，需人工确认是否同一实体后采用'
                                  if len(candidates) > 1 else '项目已有同名档案，确认后按档案编号采用')
        items.append(item)
    recommended = []
    for item in items:
        if item['profile_id'] in confirmed_ids:
            continue
        if item['status'] == 'reuse' and item['snapshot_version'] == item['current_version']:
            continue
        if item['status'] == 'reuse' and item['profile_id']:
            recommended.append({'name': item['name'], 'profile_id': item['profile_id'],
                                'adopted_version': item['current_version'],
                                'snapshot_version': item['snapshot_version'],
                                'episode_end_state': item['episode_end_state']})
        elif item['status'] == 'candidate' and len(item['candidates']) == 1:
            candidate = item['candidates'][0]
            recommended.append({'name': candidate['name'], 'profile_id': candidate['profile_id'],
                                'adopted_version': candidate['current_version'],
                                'snapshot_version': item['snapshot_version'],
                                'episode_end_state': item['episode_end_state']})
    candidate_evidence = {candidate.get('profile_id'): candidate.get('created')
                          for item in items for candidate in item['candidates']}
    for adoption in recommended:
        adoption['preview_version'] = report['diff']['input_fingerprint']
        created = candidate_evidence.get(adoption['profile_id'])
        adoption['evidence'] = {'created': created,
                                'created_after_start': bool(created and started_at and created > started_at),
                                'in_snapshot': adoption['profile_id'] in snapshot_by_id}
    blockers = [{'location': item['location'], 'field': item['field'],
                 'reason': item['reason'], 'allowed_actions': item['allowed_actions'],
                 'candidates': [{'profile_id': candidate['profile_id'],
                                 'name': candidate.get('name'),
                                 'type': candidate.get('type'),
                                 'current_version': candidate.get('current_version'),
                                 'created': candidate.get('created')}
                                for candidate in item['candidates']]}
                for item in items if item['blocking'] and not item['confirmed']]
    return {**report, 'items': items, 'recommended_adoptions': recommended,
            'blockers': blockers, 'preview_version': report['diff']['input_fingerprint'],
            'input_fingerprint': report['diff']['input_fingerprint']}


def world_asset_reuse_apply(drama, db, row, data=None, final=None, *, adoptions=None,
                            author=None, task=None, reason=None, preview_version=None):
    """按作者确认的采用项装配合并候选并给出可持久化的采用记录；纯计算，不写库。

    `reason` 与 `preview_version` 只进入确认记录，便于审计这次沿用的依据和预览令牌。
    """
    data = data if isinstance(data, dict) else {}
    adoptions = adoptions if isinstance(adoptions, list) else []
    report, context = _evaluate(drama, db, row, data, final, author=author, task=task,
                                adoptions_override=adoptions)
    records = context['records'] or {'assets': [], 'relations': []}
    candidate = _candidate_with(context['handoff'], records, data,
                                final.get('candidate') if isinstance(final, dict) else None)
    profiles = []
    for confirmed in context['confirmed']:
        profile = confirmed['profile']
        states = _effective_states(_state_view(db, profile), context['episode'])
        profiles.append({'profile_id': profile.id, 'name': profile.data.get('name'),
                         'type': profile.data.get('type'),
                         'snapshot_version': confirmed['snapshot_version'],
                         'adopted_version': profile.version,
                         'adopted_state_id': states[-1]['id'] if states else None,
                         'downstream': _downstream_states(db, profile, context['episode'])})
    fingerprint = _reuse_fingerprint(row, data, adoptions, context['profiles'],
                                     context['snapshot_by_id'])
    reuse = {'run_id': getattr(row, 'id', None) if row is not None else None,
             'task_id': task.get('id') if isinstance(task, dict) else None,
             'agent': author or ((data.get('agents') or {}).get('world')
                                 if isinstance(data.get('agents'), dict) else None),
             'input': {'adopted': data.get('adopted'), 'adopted_script': data.get('adopted_script'),
                       'revision': (data.get('request') or {}).get('revision')
                       if isinstance(data.get('request'), dict) else None},
             'profiles': profiles,
             'reason': reason,
             'preview_version': preview_version or report['diff']['input_fingerprint'],
             'fingerprint': fingerprint,
             # 确认编号只由输入指纹与采用项决定：同一份资料重复确认得到同一条记录。
             'confirmation_id': world_fingerprint({'adoptions': sorted(
                 ({'profile_id': _text(item.get('profile_id')),
                   'adopted_version': item.get('adopted_version'),
                   'snapshot_version': item.get('snapshot_version'),
                   'episode_end_state': item.get('episode_end_state'),
                   'remove': sorted(key for key in (item.get('remove') or [])
                                    if isinstance(key, str))}
                  for item in adoptions if isinstance(item, dict)),
                 key=lambda entry: entry['profile_id']),
                 'fingerprint': fingerprint})}
    return {'valid': report['valid'], 'errors': report['errors'], 'diff': report['diff'],
            'actions': report['actions'], 'records': records, 'candidate': candidate,
            'reuse': reuse, 'input_fingerprint': report['diff']['input_fingerprint']}


# ---------------------------------------------------------------- 写回
def publish_world(drama, db, row, data, final):
    project_id, episode_id = row.parent, data['request']['episode_id']
    episode = db.scalar(select(Entity).where(Entity.id == episode_id).with_for_update())
    historical = False
    for adopted, dtype in ((data['adopted'], 'director_design'), (data['adopted_script'], 'script')):
        if data.get('pinned_to'):
            document = drama._production_document(db, episode_id, adopted['document_id'], dtype)
            historical = historical or revision(document) != adopted
        else:
            current_document(drama, db, episode_id, adopted, dtype)
    if episode is None or episode.status == 'deleted' or episode.parent != project_id:
        raise DramaError('NOT_FOUND', '本集已移除', 404)
    if historical:
        # 旧版本交付单独留存，不把旧稿中的资产写到本集正在使用的物理世界中。
        text = json.dumps(final['candidate'], ensure_ascii=False, indent=2)
        result = drama.create_document(db, {'project_id': project_id, 'episode_id': episode_id,
                    'type': 'world', 'title': '物理世界整理', 'draft': '# 物理世界整理\n\n' + text})
        world = db.get(Entity, result['id'])
        drama.db.change(world, {**world.data, 'pipeline_run_id': row.id, 'adopted_director': data['adopted'],
                                'adopted_script': data['adopted_script'], 'checks': final['checks'],
                                'pinned_to': data['pinned_to']})
        return {'world': {'id': world.id, 'revision': world.data['revision'], 'historical': True}}
    if episode.data.get('physical_world_check') != data['prior_check'] or (
            episode.data.get('physical_world_started') != data['prior_adoption']):
        raise DramaError('CONFLICT', '本集已由另一项任务更新，请核对当前采用的整理结果', 409)
    # 预检与正式发布共用同一套只读校验；确认采用的档案版本差异在此一并核对。
    report, context = _evaluate(drama, db, row, data, final)
    if not report['valid']:
        raise _raise_world_error(report)
    records = context['records']
    candidate = context['candidate']
    profiles = save_world_assets(drama, db, project_id, episode_id, data['world'], records,
                                 adoptions=data.get('world_adoptions'),
                                 snapshot=context['snapshot_by_id'])
    result = {**candidate, '采用资产档案': profiles}
    if isinstance(data.get('world_reuse'), dict):
        result['复用确认'] = data['world_reuse']
    content = json.dumps(result, ensure_ascii=False, indent=2)
    document = drama.create_document(db, {'project_id': project_id, 'episode_id': episode_id,
                                           'type': 'world', 'title': '物理世界整理',
                                           'draft': f'# 物理世界整理\n\n```json\n{content}\n```\n'})
    adopted = data['adopted']
    world = db.get(Entity, document['id'])
    drama.db.change(world, {**world.data, 'pipeline_run_id': row.id,
                            'adopted_director': adopted, 'adopted_script': data['adopted_script']})
    drama.db.change(episode, {**episode.data, 'physical_world_started':
                              {'id': adopted['document_id'], 'revision': adopted['revision']}})
    check = drama.save_physical_world_check(db, episode_id, {'director_id': adopted['document_id'],
                                                              'world_id': document['id'], 'checks': final['checks']})
    if not check['released']:
        raise DramaError('INVALID_ARGUMENT', '本集物理世界整理尚有未通过的必做检查')
    return {'world': {'id': document['id'], 'revision': check['world_revision'], 'profiles': profiles}}


def save_world_assets(drama, db, project_id, episode_id, previous, records, adoptions=None, snapshot=None):
    snapshot_by_id = snapshot if isinstance(snapshot, dict) else {
        item['id']: item for item in previous or [] if isinstance(item, dict) and 'id' in item}
    adopted = {entry['profile_id']: entry for entry in adoptions or []
               if isinstance(entry, dict) and isinstance(entry.get('profile_id'), str)}
    existing = {item.id: item for item in db.scalars(select(Entity).where(
        Entity.parent == project_id, Entity.kind == ASSET_PROFILE_KIND).with_for_update()) if item.status == 'active'}
    names = {name.casefold() for item in existing.values()
             for name in [item.data['name'], *(item.data.get('aliases') or [])]}
    by_name, used_profiles = {}, set()
    for asset in records['assets']:
        name = asset['name'].strip()
        profile_id = asset.get('profile_id')
        prior_state = None
        if profile_id:
            old, profile = snapshot_by_id.get(profile_id), existing.get(profile_id)
            confirmation = adopted.get(profile_id)
            confirmed = bool(confirmation) and confirmation.get('adopted_version') == (
                profile.version if profile is not None else None)
            if not profile or (not confirmed and (not old or old.get('version') != profile.version)):
                raise DramaError('CONFLICT', f'资产档案《{name}》已变化，请重新读取记录', 409)
            if profile_id in used_profiles or profile.data['type'] != asset['type']:
                raise DramaError('INVALID_ARGUMENT', f'资产《{name}》与采用的档案重复或类型不一致')
            if asset.get('description', profile.data['description']) != profile.data['description'] or 'initial_state' in asset:
                raise DramaError('INVALID_ARGUMENT', f'已有资产《{name}》沿用公用说明与初始状态，本集变化写入本集末态')
            used_profiles.add(profile_id)
            if old is not None:
                prior_state = old.get('adopted_state')
            else:
                # 开工快照为空时，按当前档案重算本集开始时可采用的状态，不把后续集状态带进来。
                episode = db.get(Entity, episode_id)
                effective = _effective_states(asset_profile_states(db, profile), episode)
                prior_state = effective[-1] if effective else None
        else:
            if name.casefold() in names:
                raise DramaError('CONFLICT', f'已有《{name}》档案，请填写档案编号沿用', 409)
            profile = drama.save_asset_profile(db, project_id, {**asset, 'name': name})
            profile_id = profile['id']
            prior_state = drama.save_asset_state(db, project_id, {'profile_id': profile_id,
                                                                  'description': asset['initial_state']})
            names.add(name.casefold())
        if asset.get('episode_end_state'):
            drama.save_asset_state(db, project_id, {'profile_id': profile_id, 'episode_id': episode_id,
                                                    'description': asset['episode_end_state']})
        profile = db.get(Entity, profile_id)
        end_state = profile.data.get('states', {}).get(episode_id)
        by_name[name] = {'id': profile_id, 'version': profile.version,
                         'state_ids': [state['id'] for state in (prior_state, end_state) if state]}
    for relation in records['relations']:
        drama.save_asset_relation(db, project_id, {'from_id': by_name[relation['from'].strip()]['id'],
                                                   'to_id': by_name[relation['to'].strip()]['id'],
                                                   'label': relation['label'], 'description': relation['description']})
    return by_name
