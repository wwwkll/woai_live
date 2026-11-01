"""当前人物视频组级摘要目录；只传文字元数据，不暴露成员id、媒体地址或凭据。"""
from .choreography import usable
from .video_groups import group_key
from .original_audio import metadata


def _range(values):
    durations = [value for value in values if type(value) in (int, float) and value > 0]
    return (min(durations), max(durations)) if durations else (None, None)


def build_catalog(assets):
    """汇总可播放成员为组级摘要，避免逐条明细和无效素材进入模型输入。"""
    ready = {asset['id'] for asset in usable(assets)}
    assets = [a for a in assets if a['id'] in ready and a.get('status') == 'available']
    selectable = {a['id'] for a in usable(assets, True) if a.get('purpose') != 'transition'}
    silent = {a['id'] for a in usable(assets)}
    groups = {}
    for asset in sorted(assets, key=lambda a: a['id']):
        id = group_key(asset)
        group = groups.setdefault(id, {
            'id': id, 'name': asset.get('group_name') or asset.get('name') or '',
            'category': asset.get('category') or '普通说话',
            'emotions': asset.get('emotions', []), 'purpose': asset.get('purpose'),
            'description': asset.get('group_description') or asset.get('description') or '',
            'start': asset.get('start', ''), 'end': asset.get('end', ''),
            'reply_selectable': False, 'silent_selectable': False,
            '_durations': [], '_speaking': [], '_silent': [], '_audio': []})
        group['_durations'].append(asset.get('duration'))
        reply = asset['id'] in selectable
        silent_ok = asset['id'] in silent
        group['reply_selectable'] |= reply
        group['silent_selectable'] |= silent_ok
        if reply:
            group['_speaking'].append(asset.get('duration'))
        if silent_ok:
            group['_silent'].append(asset.get('duration'))
        group['_audio'].append(metadata(asset))

    result = []
    for id in sorted(groups):
        group = groups[id]
        audio = group.pop('_audio')
        durations = group.pop('_durations')
        group['video_count'] = len(durations)
        group['duration_min'], group['duration_max'] = _range(durations)
        group['speaking_duration_min'], group['speaking_duration_max'] = _range(group.pop('_speaking'))
        group['silent_duration_min'], group['silent_duration_max'] = _range(group.pop('_silent'))
        group['has_original_audio'] = (True if any(item['has_original_audio'] is True for item in audio)
                                      else False if audio and all(item['has_original_audio'] is False for item in audio)
                                      else None)
        types = sorted({kind for item in audio for kind in item['original_audio_types']})
        if types:
            group['original_audio_types'] = types
        group['original_audio_confirmed'] = any(
            item['has_original_audio'] is True and item['original_audio_source'] == 'manual' for item in audio)
        result.append(group)
    return result
