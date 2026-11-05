"""集时间线：按分镜顺序维护采用版本，供网页预览、换片和导出取用。

时间线只到镜头级：每段选一条视频、标记是否采用，不保存转场、调色和配乐编排。
默认采用顺序为二采优先、其次一采；用户改过之后以保存的采用关系为准。
"""
import copy

from ..database import Entity
from .service import DramaError, alive, ordered_segment_rows

STAGES = ('pass1', 'pass2')


def timeline_id(episode_id):
    return 'timeline-' + episode_id


def _episode(db, episode_id):
    row = db.get(Entity, episode_id)
    if row is None or row.kind != 'drama_episode':
        raise DramaError('NOT_FOUND', '集不存在', 404)
    return row


def _segments(service, db, episode_id):
    rows, _ = ordered_segment_rows(service.db, db, episode_id)
    return rows


def _selected_prompt(service, db, segment):
    prompts = alive(service.db.list(db, 'drama_prompt', segment.id))
    target = next((row for row in prompts if row.id == segment.data.get('selected_prompt_id')), None)
    if target is None:
        target = next((row for row in prompts if row.data.get('selected')), None)
    if target is None and prompts:
        target = next((row for row in prompts if row.data.get('videos')), prompts[0])
    return target


def candidates(service, db, prompt):
    result = []
    for item in (prompt.data.get('videos') if prompt else None) or []:
        asset = db.get(Entity, item.get('asset_id'))
        available = bool(asset is not None and asset.status not in ('removed', 'deleted')
                         and item.get('media_key'))
        result.append({
            'asset_id': item.get('asset_id'), 'stage': item.get('stage') or 'pass1',
            'filename': item.get('filename') or '', 'size': item.get('size'),
            'checksum': item.get('checksum'), 'available': available,
            'preview_url': '/api/drama/assets/%s/file' % item.get('asset_id') if available else '',
            'created': asset.created if asset is not None else None,
        })
    return result


def _default_candidate(segment, items):
    selected = segment.data.get('selected_video_asset_id')
    ordered = ([item for item in items if item['asset_id'] == selected]
               + [item for item in items if item['stage'] == 'pass2']
               + [item for item in items if item['stage'] == 'pass1']
               + items)
    return next((item for item in ordered if item['available']), None)


def _stored(db, episode_id):
    row = db.get(Entity, timeline_id(episode_id))
    return row if row is not None and row.kind == 'drama_timeline' else None


def _stored_clips(db, episode_id):
    row = _stored(db, episode_id)
    return copy.deepcopy((row.data or {}).get('clips') or {}) if row is not None else {}


def build(service, db, episode_id):
    """返回当前时间线视图；没有保存记录的段按默认采用规则补全，不写库。"""
    episode = _episode(db, episode_id)
    saved = _stored_clips(db, episode_id)
    clips = []
    for segment in _segments(service, db, episode_id):
        prompt = _selected_prompt(service, db, segment)
        items = candidates(service, db, prompt)
        entry = saved.get(segment.id) or {}
        chosen = next((item for item in items if item['asset_id'] == entry.get('asset_id')), None)
        if chosen is None:
            chosen = _default_candidate(segment, items)
        adopted = entry.get('adopted', chosen is not None)
        clips.append({
            'segment_id': segment.id, 'segment_no': segment.data.get('no'),
            'segment_order': segment.data.get('order'),
            'duration': segment.data.get('duration'),
            'dialogue': segment.data.get('dialogue') or '',
            'intro': segment.data.get('intro') or '',
            'prompt_id': prompt.id if prompt is not None else '',
            'prompt_pid': (prompt.data.get('pid') if prompt is not None else '') or '',
            'asset_id': chosen['asset_id'] if chosen else '',
            'stage': chosen['stage'] if chosen else '',
            'filename': chosen['filename'] if chosen else '',
            'in': float(entry.get('in') or 0),
            'out': float(entry.get('out') or segment.data.get('duration') or 0),
            'adopted': bool(adopted and chosen is not None),
            'available': bool(chosen),
            'preview_url': chosen['preview_url'] if chosen else '',
            'missing': '' if chosen else ('没有选中提示词' if prompt is None else '还没有可用视频'),
            'candidates': items,
        })
    row = _stored(db, episode_id)
    return {
        'episode': {'id': episode.id, 'no': episode.data.get('no'),
                    'title': episode.data.get('title'), 'duration': episode.data.get('duration')},
        'version': row.version if row is not None else 0,
        'clips': clips,
        'adopted': sum(1 for clip in clips if clip['adopted']),
        'missing': sum(1 for clip in clips if not clip['available']),
    }


def _save(service, db, episode_id, clips):
    _episode(db, episode_id)
    row = _stored(db, episode_id)
    data = {'clips': clips}
    if row is None:
        service.db.add(db, 'drama_timeline', data, 'active', id=timeline_id(episode_id),
                       parent=episode_id)
    else:
        service.db.change(row, data)
    # 采用、换片或调序后，声音方案受影响片段标为待核对；无方案时不创建记录。
    try:
        from .sound import mark_timeline_changed
        mark_timeline_changed(service, db, episode_id)
    except Exception:
        pass


def _segment_entry(service, db, episode_id, segment_id):
    view = build(service, db, episode_id)
    clip = next((item for item in view['clips'] if item['segment_id'] == segment_id), None)
    if clip is None:
        raise DramaError('NOT_FOUND', '分镜段不在当前集', 404)
    return view, clip


def _clips_from_view(view):
    return {clip['segment_id']: {
        'asset_id': clip['asset_id'], 'stage': clip['stage'], 'filename': clip['filename'],
        'in': clip['in'], 'out': clip['out'], 'adopted': clip['adopted'],
    } for clip in view['clips'] if clip['asset_id']}


def replace(service, db, episode_id, segment_id, asset_id):
    """换片：候选必须属于该分镜段当前选中的提示词。"""
    view, clip = _segment_entry(service, db, episode_id, segment_id)
    target = next((item for item in clip['candidates'] if item['asset_id'] == asset_id), None)
    if target is None:
        raise DramaError('INVALID_ARGUMENT', '候选视频不属于该分镜段')
    if not target['available']:
        raise DramaError('INVALID_ARGUMENT', '候选视频文件不可用')
    clips = _clips_from_view(view)
    clips[segment_id] = {'asset_id': target['asset_id'], 'stage': target['stage'],
                         'filename': target['filename'], 'in': clip['in'],
                         'out': clip['out'], 'adopted': clip['adopted']}
    _save(service, db, episode_id, clips)
    return build(service, db, episode_id)


def adopt(service, db, episode_id, segment_id, adopted=True):
    """采用或取消采用当前片段；采用只影响导出取用，不改变候选顺序。"""
    view, clip = _segment_entry(service, db, episode_id, segment_id)
    if adopted and not clip['available']:
        raise DramaError('INVALID_ARGUMENT', '该分镜段还没有可用视频，不能采用')
    clips = _clips_from_view(view)
    if clip['asset_id']:
        clips[segment_id] = {'asset_id': clip['asset_id'], 'stage': clip['stage'],
                             'filename': clip['filename'], 'in': clip['in'],
                             'out': clip['out'], 'adopted': bool(adopted)}
    _save(service, db, episode_id, clips)
    return build(service, db, episode_id)


def adopted_clips(service, db, episode_id):
    """导出取用：只返回已采用且有文件的片段，按分镜顺序。"""
    result = []
    for clip in build(service, db, episode_id)['clips']:
        if not clip['adopted']:
            continue
        asset = db.get(Entity, clip['asset_id']) if clip['asset_id'] else None
        if asset is None or asset.status in ('removed', 'deleted') or not asset.data.get('media_key'):
            continue
        result.append({
            'segment_id': clip['segment_id'], 'segment_no': clip['segment_no'],
            'duration': clip['duration'], 'dialogue': clip['dialogue'],
            'prompt_pid': clip['prompt_pid'], 'stage': clip['stage'],
            'asset_id': clip['asset_id'], 'media_key': asset.data.get('media_key'),
            'checksum': asset.data.get('checksum'), 'size': asset.data.get('size'),
            'filename': clip['filename'] or asset.data.get('source_path') or '',
        })
    return result
