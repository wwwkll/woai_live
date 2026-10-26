"""持久化倒放任务：独立视频/组、冻结源片、失败可重试，复用常规媒体缓存。"""
import copy
import hashlib
import tempfile
from pathlib import Path

from . import media
from .config import project_path
from .database import Entity, VideoGroup, dump, uid
from .schemas import AssetEdit, Strict
from pydantic import Field
from .video_groups import shared
from .endpoint_policy import trusted_updates, stamp


class ReverseRequest(Strict):
    version: int = Field(ge=1)
    key: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=50)
    description: str = Field(min_length=1, max_length=500)
    category: str = Field(min_length=1, max_length=20)
    emotions: list[str] = Field(min_length=1, max_length=5)
    allow_speech: bool = True


def relations(rows):
    """按实际未移除成员建立反向关联；不受列表分页、筛选或组位置影响。"""
    live = {row.id: row for row in rows if row.status != 'removed'}
    children = {}
    for row in live.values():
        source_id = (row.data.get('reverse_job') or {}).get('source_asset_id')
        if source_id:
            children.setdefault(source_id, set()).add(row.id)
        linked = row.data.get('reverse_asset_id')
        if linked in live:
            children.setdefault(row.id, set()).add(linked)
    return children


def eligibility(source, children):
    ids = sorted(children.get(source.id, ()))
    if source.data.get('reverse_job'):
        reason = '该视频是反向生成的产物，不能再次反向'
    elif ids:
        reason = '已有对应反向视频；失败可重建缓存，移除后可重新生成'
    elif not source.data.get('object'):
        reason = '原视频源文件尚未就绪'
    elif source.status == 'removed':
        reason = '原视频已移除'
    else:
        reason = ''
    return {'can_reverse': not reason, 'reverse_disabled_reason': reason, 'reverse_asset_ids': ids}


def enqueue(service, db, source, group, *, id=None, batch=None):
    """必须在调用者事务内；不运行FFmpeg，不复制启用、端点确认或缓存。"""
    id = id or uid()
    existing = db.get(Entity, id)
    if existing: return existing
    state = eligibility(source, relations(service.db.list(db, 'asset')))
    if not state['can_reverse']:
        raise ValueError(state['reverse_disabled_reason'])
    common = shared(group.data)
    data = AssetEdit(name=(source.data.get('name', '视频')[:47]+'-反向'), **common).model_dump()
    from .original_audio import metadata
    inherited = metadata(source.data)
    if inherited['has_original_audio'] is not None:
        inherited['original_audio_source'] = 'no_track' if inherited['original_audio_source'] == 'no_track' else 'prompt'
        inherited['original_audio_description'] = ('倒放派生，待核对：' + inherited['original_audio_description'])[:500]
    data.update(inherited)
    job = {'source_asset_id': source.id, 'source_version': source.version,
           'object': copy.deepcopy(source.data['object']), 'start': source.data.get('trim_start', 0),
           'end': source.data.get('trim_end') or source.data.get('original_duration') or source.data.get('duration')}
    source_batch = db.get(Entity, source.parent) if source.parent else None
    trust = trusted_updates(source.data, source_batch.data if source_batch and source_batch.kind == 'batch' else None)
    if trust and common['start'] == source.data['end'] and common['end'] == source.data['start']:
        job['trusted_endpoints'] = {'head': copy.deepcopy(source.data['tail']),
            'tail': copy.deepcopy(source.data['head']), 'origin': trust['endpoint_confirmation']}
    data.update(avatar_id=group.avatar_id, reverse_job=job, reverse_state='queued',
                code=service.asset_code(id), filename='reverse-'+source.id+'.mp4',
                resolution=source.data.get('resolution', '1080p'), variants={}, object=None, proxy=None,
                enabled=False, confirmed=False, lip_ready=False, media_state='queued', media_error=None,
                lip_cache_state='pending' if common['allow_speech'] else 'skipped', simulation=service.simulation)
    # 显示预填姿态参考，仍须检查实际倒放端点；组被编辑后以当前组规则为准。
    for side, field in [('start', 'head'), ('end', 'tail')]:
        pose = db.get(Entity, common[side]) if common[side] else None
        data[field] = pose.data.get('reference') if pose else None
    if job.get('trusted_endpoints'):
        data.update({k: job['trusted_endpoints'][k] for k in ('head', 'tail')})
    row = service.db.add(db, 'asset', data, 'incomplete', batch.id if batch else source.parent, id)
    row.group_id = group.id
    service.db.change(source, {**source.data, 'reverse_asset_id': row.id})
    if batch:
        from .planning import record_upload
        record_upload(service, db, batch, row)
    service.db.event(db, 'asset.reverse_queued', {'asset_id': id, 'source_asset_id': source.id, 'group_id': group.id})
    return row


def create(service, source_id, value):
    id = hashlib.sha256(('reverse:'+source_id+':'+value.key).encode()).hexdigest()
    with service.lock, service.db.transaction() as db:
        service.unlocked(db)
        source = db.get(Entity, source_id)
        if not source or source.kind != 'asset' or source.status == 'removed': raise ValueError('原视频不存在')
        old = db.get(Entity, id)
        if old and old.status != 'removed': return dump(old)
        if old: raise ValueError('该请求对应的反向视频已移除，请重新发起生成')
        state = eligibility(source, relations(service.db.list(db, 'asset')))
        if not state['can_reverse']:
            raise ValueError(state['reverse_disabled_reason'])
        if source.version != value.version: raise ValueError('原视频已变化，请刷新后再倒放')
        if not source.data.get('object'): raise ValueError('原视频源文件尚未就绪')
        owner = service.owner_id(db, source.data)
        if source.data.get('scene_id', '') != service.scene_id(db, owner): raise ValueError('请选择原视频所在场景')
        common = service._group_common(db, owner, source.data, {
            'start': source.data.get('end', ''), 'end': source.data.get('start', ''),
            'category': value.category, 'emotions': value.emotions, 'description': value.description,
            'allow_speech': value.allow_speech})
        group = VideoGroup(avatar_id=owner, name=value.name, data=common)
        db.add(group)
        db.flush()
        row = enqueue(service, db, source, group, id=id)
        result = dump(row)
    service.pipeline.put((id, row.data['resolution']))
    return result


def prepare(service, id):
    """返回False表示倒放失败/已移除；成功后进入原有转码、校色和口型预缓存。"""
    with service.lock, service.db.transaction() as db:
        row = db.get(Entity, id)
        if not row or row.status == 'removed': return False
        job = copy.deepcopy(row.data.get('reverse_job'))
        if not job or row.data.get('object'): return True
        service.db.change(row, {**row.data, 'reverse_state': 'rendering', 'media_state': 'transcoding'})
    try:
        root = project_path(service.config['cache']['root'])
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='reverse-job-', dir=root) as temp:
            target = Path(temp) / 'reverse.mp4'
            metadata = media.reverse_video(service.store.path(job['object']['key']), target,
                start=job['start'], end=job['end'],
                timeout=service.config['imports'].get('normalize_timeout_seconds', 900), cancelled=lambda: service.closed)
            with target.open('rb') as handle:
                obj = service.store.put(handle, service.config['imports']['max_file_mb'] * 1024**2)
        with service.lock, service.db.transaction() as db:
            row = db.get(Entity, id)
            if not row or row.status == 'removed': return False
            data = {**row.data, **metadata, 'object': obj, 'reverse_state': 'ready',
                'source_fps': metadata['fps'], 'source_width': metadata['width'], 'source_height': metadata['height'],
                'source_frame_count': metadata['frame_count'], 'original_duration': metadata['duration'],
                'trim_start': 0, 'trim_end': metadata['duration'], 'media_state': 'queued', 'media_error': None,
                'error': None}
            trusted = job.get('trusted_endpoints')
            if (trusted and not data.get('endpoint_confirmation_invalidated')
                    and data.get('start') == trusted['origin']['identity']['end']
                    and data.get('end') == trusted['origin']['identity']['start']
                    and all(data.get(k) == trusted[k] for k in ('head', 'tail'))):
                data.update(confirmed=True, endpoint_source='planning_generation',
                    endpoint_confirmation=stamp(data, {'reverse_source': job['trusted_endpoints']['origin']}))
            service.db.change(row, data, 'incomplete')
            service.color_request(db, row)
            service.db.event(db, 'asset.reverse_ready', {'asset_id': id})
        return True
    except Exception as exc:
        with service.lock, service.db.transaction() as db:
            row = db.get(Entity, id)
            if row and row.status != 'removed':
                service.db.change(row, {**row.data, 'reverse_state': 'failed', 'media_state': 'failed',
                    'media_error': str(exc)[:200], 'error': '倒放失败：'+str(exc)[:180], 'enabled': False}, 'failed')
                service.db.event(db, 'asset.reverse_failed', {'asset_id': id, 'error': str(exc)[:200]})
        return False
