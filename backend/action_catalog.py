"""当前人物完整视频介绍目录；只传文字元数据，不暴露媒体地址或凭据。"""
from .choreography import usable
from .video_groups import group_key
from .original_audio import metadata


def build_catalog(assets):
    assets = [a for a in assets if not a.get('chain_only')]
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
            'reply_selectable': False, 'silent_selectable': False, 'videos': []})
        video = {key: asset.get(key) for key in ('id', 'name', 'code', 'duration',
                 'speed_min', 'speed_max', 'enabled', 'status', 'allow_speech')}
        video['reply_selectable'] = asset['id'] in selectable
        video.update(metadata(asset))
        video['silent_selectable'] = asset['id'] in silent
        group['videos'].append(video)
        group['reply_selectable'] |= video['reply_selectable']
        group['silent_selectable'] |= video['silent_selectable']
    return [groups[id] for id in sorted(groups)]
