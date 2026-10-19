"""当前人物完整视频介绍目录；只传文字元数据，不暴露媒体地址或凭据。"""
from .choreography import usable
from .video_groups import group_key


def build_catalog(assets):
    selectable = {a['id'] for a in usable(assets, True) if a.get('purpose') != 'transition'}
    groups = {}
    for asset in sorted(assets, key=lambda a: a['id']):
        id = group_key(asset)
        group = groups.setdefault(id, {
            'id': id, 'name': asset.get('group_name') or asset.get('name') or '',
            'category': asset.get('category') or '普通说话',
            'emotions': asset.get('emotions', []), 'purpose': asset.get('purpose'),
            'reply_selectable': False, 'videos': []})
        video = {key: asset.get(key) for key in ('id', 'name', 'code', 'description', 'duration',
                 'speed_min', 'speed_max', 'start', 'end', 'enabled', 'status', 'allow_speech')}
        video['description'] = asset.get('description') or ''
        video['reply_selectable'] = asset['id'] in selectable
        group['videos'].append(video)
        group['reply_selectable'] |= video['reply_selectable']
    return [groups[id] for id in sorted(groups)]
