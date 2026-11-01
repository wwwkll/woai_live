"""视频组共享编排字段；媒体参数仍由每个素材独立持有。"""
import hashlib
import time

from sqlalchemy import select
from .database import Entity, VideoGroup


GROUP_FIELDS = ('purpose', 'category', 'emotions', 'description', 'start', 'end', 'allow_speech', 'scene_id', 'chain_only')
DEFAULTS = {'purpose': 'interaction', 'category': '普通说话', 'emotions': ['平静'], 'description': '',
            'start': '', 'end': '', 'allow_speech': True, 'scene_id': '', 'chain_only': False}
# 待机呼吸与待机、衔接一样进入待机候选；呼吸片段默认静音，不对口型。
IDLE_PURPOSES = ('idle', 'idle_breath', 'transition')
SILENT_PURPOSES = ('idle_breath', 'transition')


def shared(data):
    values = {key: data.get(key, DEFAULTS[key]) for key in GROUP_FIELDS}
    values['scene_id'] = values['scene_id'] or ''
    values['emotions'] = sorted(values['emotions'])
    return values


def singleton_id(asset_id):
    return 'vg_' + hashlib.sha256(asset_id.encode('utf-8')).hexdigest()[:60]


def ensure_group(db, asset, owner):
    """导入创建单视频组；兼容直接写入测试/旧数据，持久化仅在写流程调用。"""
    if asset.group_id:
        group = db.get(VideoGroup, asset.group_id)
        if group is None or group.avatar_id != owner:
            raise ValueError('视频组不存在或不属于当前数字人')
        return group
    group_id = singleton_id(asset.id)
    group = db.get(VideoGroup, group_id)
    if group is None:
        group = VideoGroup(id=group_id, avatar_id=owner,
                           name=(asset.data.get('name') or asset.data.get('filename') or asset.id)[:50],
                           data=shared(asset.data))
        db.add(group)
        db.flush()
    asset.group_id = group.id
    return group


def members(db, group_id):
    return list(db.scalars(select(Entity).where(Entity.kind == 'asset', Entity.group_id == group_id,
                                                Entity.status != 'removed').order_by(Entity.created, Entity.id)))


def sync_singleton(db, asset):
    if not asset.group_id:
        return
    group = db.get(VideoGroup, asset.group_id)
    if group is None:
        raise ValueError('视频组不存在')
    values = shared(asset.data)
    if values != shared(group.data):
        if len(members(db, group.id)) > 1:
            raise ValueError('同组视频编排字段必须一致，请在视频组中统一修改或先移到单独组')
        group.data, group.version, group.updated = values, group.version + 1, time.time()


def group_key(asset):
    return asset.get('group_id') or singleton_id(asset['id'])
