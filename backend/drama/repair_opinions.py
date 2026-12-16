"""分镜台返修意见：统一存储、目标校验、幂等回读与多来源合并查询。

业务口径来自《分镜台、生成队列与返修需求》第 3.1、6.1.3、6.2、6.3 节：
用户对关键帧、参考图、图片需求、规划占位或镜头提出的意见，先形成一条可回读的
意见记录；只有明确要求打回且目标已有成品时，才联动既有返修状态。未完成生成或
没有关键帧的需求、规划占位也可以先存意见，不创建空关键帧，也不触发重写/重生成。

代码边界：
- 意见存现有 entities 表的新 kind，不新建数据表、不迁移、不做后台轮询；
- 本模块负责写入校验、幂等、回读核对、合并查询，以及打回联动的目标核对；
- 关键帧/参考图的实际打回仍在 service.review_keyframe 内完成，两边共用本模块
  生成的意见编号与关联数据，避免“意见一份、返修记录另一份”对不上；
- 查询只读：不分配短编号、不写采用记录、不创建占位素材。
"""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import nullcontext

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from ..database import Entity, uid
from . import pipeline_images as images
from . import short_ids as short_code
from .adoption import REWORK_STATES
from .service import DramaError, now_iso, rejection_record

# 意见存储：挂在项目下的 entities 行，行 id 为稳定内部编号，data.opinion_code 为对外编号。
OPINION_KIND = 'drama_repair_opinion'
TARGET_TYPES = ('shot', 'request', 'plan', 'keyframe', 'reference')
TARGET_TYPE_LABELS = {
    'shot': '镜头',
    'request': '图片需求',
    'plan': '规划占位',
    'keyframe': '关键帧',
    'reference': '参考图',
}
STATE_LABELS = {'open': '待处理', 'rework': '待返修', 'resolved': '已处理'}
LEGACY_STATUS_LABELS = {'changes_requested': '待返修', 'in_progress': '返修中'}
OPINION_CODE_PATTERN = re.compile(r'^OP-(\d+)$')
UNIFIED_STATUS_OPTIONS = ['待处理', '待返修', '已处理', '已确认', 'open', 'rework', 'resolved',
                          'changes_requested', 'in_progress']
REJECTABLE_TYPES = ('keyframe', 'reference')
TARGET_FIELDS = {
    'shot': ('shot', 'segment_ids', 'storyboard_revision'),
    'request': ('request_id', 'image_no', 'shot', 'frame', 'segment_ids', 'revision'),
    'plan': ('plan_key', 'image_no', 'shot', 'frame', 'purpose', 'segment_ids', 'request_id',
             'plan_revision'),
    'keyframe': ('keyframe_id', 'segment_ids', 'shot', 'frame', 'request_id', 'image_no',
                 'asset_version', 'media_key', 'keyframe_version', 'revision'),
    'reference': ('reference_asset_id', 'asset_id', 'reference_version', 'reference_media_key',
                  'reference_scope', 'reference_purpose', 'keyframe_id', 'request_id',
                  'segment_ids', 'shot', 'frame', 'image_no', 'revision'),
}
# 打回状态别名：旧前端与 MCP 参数仍可沿用，统一映射到内部状态。
_STATUS_ALIASES = {
    'open': 'open', 'pending': 'open', '待处理': 'open', '处理中': 'open',
    'rework': 'rework', 'rework_requested': 'rework', '待返修': 'rework', '返修中': 'rework',
    'resolved': 'resolved', 'done': 'resolved', 'closed': 'resolved', '已处理': 'resolved',
    '已确认': 'resolved', 'confirmed': 'resolved', '已完成': 'resolved',
    'all': 'all', '*': 'all',
}
MAX_TEXT = 4000
MAX_CLIENT_REQUEST_ID = 128
DEFAULT_LIMIT = 100
MAX_LIMIT = 500


# --------------------------------------------------------------------------- 基础工具
def _txt(value, field, *, required=False, limit=None, default=''):
    """去空格后的文本；必填但为空时抛出字段可定位的参数错误。"""
    if value is None:
        text = ''
    elif isinstance(value, str):
        text = value.strip()
    elif isinstance(value, (int, float)):
        text = str(value).strip()
    else:
        text = ''
    if not text:
        if required:
            raise DramaError('INVALID_ARGUMENT', f'{field} 不能为空', 400, field=field)
        return default
    if limit is not None and len(text) > limit:
        raise DramaError('INVALID_ARGUMENT', f'{field} 最多 {limit} 个字符', 400, field=field)
    return text


def _intv(value, field, *, required=False, minimum=None):
    """版本号、帧序等整数；兼容数字字符串，拒绝布尔与小数。"""
    if value is None or value == '':
        if required:
            raise DramaError('INVALID_ARGUMENT', f'{field} 不能为空', 400, field=field)
        return None
    if isinstance(value, bool):
        raise DramaError('INVALID_ARGUMENT', f'{field} 必须是整数', 400, field=field)
    if isinstance(value, int):
        number = value
    elif isinstance(value, str) and value.strip().isdigit():
        number = int(value.strip())
    else:
        raise DramaError('INVALID_ARGUMENT', f'{field} 必须是整数', 400, field=field)
    if minimum is not None and number < minimum:
        raise DramaError('INVALID_ARGUMENT', f'{field} 不能小于 {minimum}', 400, field=field)
    return number


def _boolv(value, field='reject'):
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ('true', '1', 'yes', 'y', 'on', '是'):
            return True
        if text in ('false', '0', 'no', 'n', 'off', '', '否'):
            return False
    raise DramaError('INVALID_ARGUMENT', f'{field} 必须是布尔值', 400, field=field)


def _segment_ids(value, field='target.segment_ids'):
    if value is None:
        return []
    if isinstance(value, str):
        raw = [part for part in value.split(',')]
    elif isinstance(value, (list, tuple)):
        raw = list(value)
    else:
        raise DramaError('INVALID_ARGUMENT', f'{field} 必须是编号数组', 400, field=field)
    result = []
    for item in raw:
        text = _txt(item, field)
        if text and text not in result:
            result.append(text)
    return result


def _value_key(value):
    """把指纹输入里的值归一成稳定可比较形状。"""
    if isinstance(value, dict):
        return {str(key): _value_key(item) for key, item in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_value_key(item) for item in value]
    return value


def _fingerprint(spec):
    text = json.dumps(_value_key(spec), ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _opinion_row_id(project_id, client_request_id):
    raw = f'{project_id}|{client_request_id}'.encode('utf-8')
    return 'op-' + hashlib.sha256(raw).hexdigest()[:40]


def _target_error(code, message, field, *, current=None, expected=None, **extra):
    """目标/版本冲突：message 带可读位置，current 带可核对的当前值。"""
    payload = dict(extra)
    if current is not None:
        payload['current'] = current
    if expected is not None:
        payload['expected'] = expected
    raise DramaError(code, message, 409, field=field, reason=message, extra=payload)


def _scope_error(db, episode_id, project_id):
    """集与项目归属校验：跨项目一律按不存在处理，不泄露另一项目信息。"""
    episode = db.get(Entity, episode_id) if episode_id else None
    if episode is None or episode.kind != 'drama_episode' or episode.status == 'deleted':
        raise DramaError('NOT_FOUND', '集不存在或已移除', 404, field='episode_id')
    project = db.get(Entity, project_id) if project_id else None
    if project is None or project.kind != 'drama_project' or project.status == 'deleted':
        raise DramaError('NOT_FOUND', '项目不存在或已移除', 404, field='project_id')
    if episode.parent != project.id:
        raise DramaError('SCOPE_MISMATCH', '所选集不属于该项目，请按当前项目重新选择', 409,
                         field='episode_id', extra={'project_id': project_id,
                                                    'episode_id': episode_id})
    return project, episode


def _resolve_code(short_ids, db, value, kind, field):
    """把可选的六位短编号解析成内部编号；长编号保持原样。"""
    if value is None:
        return ''
    text = str(value).strip()
    if not text or short_ids is None:
        return text
    if short_code.is_valid(text):
        try:
            return short_ids.resolve(db, text, kind=kind)
        except DramaError:
            raise
    return text


def _reviews(linked):
    linked = linked or {}
    reviews = linked.get('reviews')
    if isinstance(reviews, list):
        result = [item for item in reviews if isinstance(item, dict)]
        if result:
            return result
    review = linked.get('review')
    return [review] if isinstance(review, dict) and review else []


def _rejection_list(value):
    """需求视图返回最近一条打回（字典），原始数据是列表；两种形状都按列表处理。"""
    if isinstance(value, dict):
        return [value]
    return [item for item in (value or []) if isinstance(item, dict)]


def _rejection_sig(rejection):
    """同一次打回在关键帧和需求上的多份副本用同一签名去重，不做文本相似合并。"""
    rejection = rejection or {}
    return (str(rejection.get('keyframe_id') or ''), str(rejection.get('at') or ''),
            str(rejection.get('operator') or ''), str(rejection.get('reason') or ''),
            str(rejection.get('asset_id') or ''), str(rejection.get('media_key') or ''),
            str(rejection.get('scope') or ''))


def _scope_hint(segment_id='', shot='', frame=None, request_id='', image_no=''):
    parts = []
    if shot:
        parts.append(f'镜头 {shot}')
    if frame is not None:
        parts.append(f'第 {frame} 帧')
    if image_no:
        parts.append(f'图位 {image_no}')
    if request_id:
        parts.append(f'图片需求 {request_id}')
    return '、'.join(parts)


# --------------------------------------------------------------------------- 查询上下文
def _request_row(ctx, request_id):
    return ctx.request_rows.get(request_id) if request_id else None


def _request_image_candidates(item, row=None):
    """一条需求当前可能对应的图片标识：生效图、实际生成图、复用来源与原始字段。"""
    asset_ids, media_keys = set(), set()
    sources = [item.get('actual'), item.get('effective'), item.get('reuse_source')]
    if row is not None:
        data = row.data or {}
        sources.append({'asset_id': data.get('resolved_asset_id') or '',
                        'media_key': data.get('candidate_media_key') or ''})
        sources.append({'asset_id': data.get('candidate_asset_id') or '',
                        'media_key': data.get('candidate_media_key') or ''})
    for source in sources:
        if isinstance(source, dict):
            if source.get('asset_id'):
                asset_ids.add(str(source['asset_id']))
            if source.get('media_key'):
                media_keys.add(str(source['media_key']))
    return asset_ids, media_keys


def _request_matches_image(item, image, row=None):
    """需求是否对应这张关键帧图片：优先按文件标识精确匹配，非首张兜底。"""
    image = image or {}
    image_asset = str(image.get('asset_id') or '')
    image_key = str(image.get('media_key') or '')
    if not image_asset and not image_key:
        return False
    asset_ids, media_keys = _request_image_candidates(item, row)
    if image_key and media_keys:
        return image_key in media_keys
    if image_asset and image_asset in asset_ids:
        return True
    return False


def _item_image(item):
    """需求当前生效图片：优先生效图，其次最近实际生成图。"""
    for source in (item.get('effective'), item.get('actual'), item.get('reuse_source')):
        if isinstance(source, dict) and (source.get('asset_id') or source.get('media_key')):
            return {'asset_id': source.get('asset_id') or '',
                    'media_key': source.get('media_key') or '',
                    'version': source.get('version')}
    return None


def _image_signature(image):
    image = image or {}
    return (str(image.get('asset_id') or ''), str(image.get('media_key') or ''),
            image.get('version'))


def _same_image(left, right):
    return _image_signature(left) == _image_signature(right)


def _matches_effective(rejection, effective):
    """打回记录是否仍指向当前生效图片。"""
    rejection = rejection or {}
    effective = effective or {}
    asset_id = effective.get('asset_id') or ''
    media_key = effective.get('media_key') or ''
    return bool(rejection and ((rejection.get('asset_id') and rejection.get('asset_id') == asset_id)
                               or (rejection.get('media_key')
                                   and rejection.get('media_key') == media_key)))


def _rejection_time(rejection):
    return str((rejection or {}).get('at') or '')


def _latest_rejection(rejections):
    """按时间取最近一次打回；同一时间保留原顺序靠后的记录。"""
    items = [item for item in (rejections or []) if isinstance(item, dict)]
    if not items:
        return None
    indexed = list(enumerate(items))
    indexed.sort(key=lambda pair: (_rejection_time(pair[1]), pair[0]))
    return indexed[-1][1]


class _EpisodeContext:
    """一集的只读索引：关键帧、需求、参考位置与当前规划占位。"""

    def __init__(self, drama, db, episode):
        self.drama = drama
        self.db = db
        self.episode = episode
        self.episode_id = episode.id
        self.project_id = episode.parent
        self.episode_no = (episode.data or {}).get('no')
        self.segments = drama.segment_rows(db, episode.id)
        self.segments_by_id = {row.id: row for row in self.segments}
        self.frames = drama.list_keyframes(db, episode.id, self.project_id)
        self.frame_by_id = {frame.get('id'): frame for frame in self.frames if frame.get('id')}
        self.current_frame_at = {}
        self.frames_by_position = {}
        for frame in self.frames:
            shot = frame.get('shot') or ''
            number = frame.get('frame') if frame.get('frame') is not None else 1
            key = (frame.get('segment_id') or '', shot, number)
            self.frames_by_position.setdefault(key, []).append(frame)
            if frame.get('current'):
                self.current_frame_at[key] = frame
        view = images.image_view(drama, db, episode.id)
        self.requests = list(view.get('items') or [])
        self.request_rows = dict(view.get('by_id') or {})
        self.request_by_id = {item['request_id']: item for item in self.requests}
        self.requests_by_position = {}
        for item in self.requests:
            shot = item.get('shot') or ''
            number = item.get('frame') if item.get('frame') is not None else 1
            for segment_id in item.get('segment_ids') or []:
                self.requests_by_position.setdefault((segment_id, shot, number), []).append(item)
        self._ref_locations = {}
        self._plan_info = None
        self._shots_cache = {}

    # ---- 镜头与关键帧
    def shots_in_segment(self, segment_id):
        if segment_id in self._shots_cache:
            return self._shots_cache[segment_id]
        segment = self.segments_by_id.get(segment_id)
        shots = []
        if segment is not None:
            data = segment.data or {}
            for entry in data.get('shot_coverage') or []:
                if isinstance(entry, dict):
                    shot = entry.get('shot') or entry.get('shot_no') or ''
                    if shot:
                        shots.append(str(shot))
            for route in data.get('shot_routes') or []:
                if isinstance(route, dict) and route.get('shot'):
                    shots.append(str(route['shot']))
        for frame in self.frames:
            if frame.get('segment_id') == segment_id and frame.get('shot'):
                shots.append(str(frame['shot']))
        result = []
        for shot in shots:
            if shot not in result:
                result.append(shot)
        self._shots_cache[segment_id] = result
        return result

    def requests_at_position(self, segment_id, shot, frame):
        number = frame if frame is not None else 1
        return list(self.requests_by_position.get((segment_id, shot or '', number), []))

    def current_keyframe_for_request(self, item):
        shot = item.get('shot') or ''
        number = item.get('frame') if item.get('frame') is not None else 1
        for segment_id in item.get('segment_ids') or []:
            frame = self.current_frame_at.get((segment_id, shot, number))
            if frame is not None and _request_matches_image(item, frame.get('image'), None):
                return frame
        return None

    # ---- 参考图位置
    def reference_locations(self, asset_id):
        """某参考素材在本集中被关键帧与需求引用的全部位置（含历史关键帧）。"""
        if asset_id in self._ref_locations:
            return self._ref_locations[asset_id]
        result = []
        for frame in self.frames:
            for order, ref in enumerate(frame.get('references') or [], 1):
                if not isinstance(ref, dict) or ref.get('asset_id') != asset_id:
                    continue
                result.append({
                    'kind': 'keyframe', 'episode_id': self.episode_id,
                    'episode_no': self.episode_no,
                    'segment_id': frame.get('segment_id') or '',
                    'segment_ids': [frame.get('segment_id')] if frame.get('segment_id') else [],
                    'segment_no': frame.get('segment_no'),
                    'scene_id': frame.get('scene_id') or '',
                    'shot': frame.get('shot') or '',
                    'frame': frame.get('frame') if frame.get('frame') is not None else 1,
                    'keyframe_id': frame.get('id') or '',
                    'keyframe_current': bool(frame.get('current')),
                    'keyframe_status': frame.get('status') or '',
                    'request_id': '', 'image_no': '', 'order': order,
                    'purpose': ref.get('purpose') or '',
                    'media_key': ref.get('media_key') or '',
                    'version': ref.get('asset_version'),
                    'active': bool(frame.get('current')),
                })
        for item in self.requests:
            for order, ref in enumerate(item.get('references') or [], 1):
                if not isinstance(ref, dict):
                    continue
                ref_asset = ref.get('asset_id') or ref.get('reference_asset_id') or ''
                if ref_asset != asset_id:
                    continue
                first_segment = (item.get('segment_ids') or [''])[0]
                result.append({
                    'kind': 'request', 'episode_id': self.episode_id,
                    'episode_no': self.episode_no,
                    'segment_id': first_segment,
                    'segment_ids': list(item.get('segment_ids') or []),
                    'segment_no': None, 'scene_id': '',
                    'shot': item.get('shot') or '',
                    'frame': item.get('frame') if item.get('frame') is not None else 1,
                    'keyframe_id': '', 'keyframe_current': False, 'keyframe_status': '',
                    'request_id': item.get('request_id') or '',
                    'image_no': item.get('image_no') or '',
                    'order': order,
                    'purpose': ref.get('purpose') or '',
                    'media_key': ref.get('media_key') or '',
                    'version': ref.get('version'),
                    'request_status': item.get('status') or '',
                    'active': True,
                    'source_request_id': ref.get('request_id') or ref.get('source_request_id') or '',
                })
        # 同一位置同一版本只保留一条，避免源引用与需求引用重复展示。
        seen, unique = set(), []
        for loc in result:
            key = (loc['kind'], loc['episode_id'], loc['segment_id'], loc['keyframe_id'],
                   loc['request_id'], loc['order'], loc['media_key'], loc['purpose'])
            if key in seen:
                continue
            seen.add(key)
            unique.append(loc)
        self._ref_locations[asset_id] = unique
        return unique

    # ---- 规划占位
    def plan_info(self):
        if self._plan_info is None:
            adoption = images.image_adoption(self.drama, self.db, self.episode_id)
            plan = adoption.get('plan')
            plan_adoption = adoption.get('image_plan_adoption') or {}
            items = images.plan_items(self.drama, self.db, self.episode_id) if plan is not None else []
            self._plan_info = {
                'document_id': plan.id if plan is not None else '',
                'revision': plan_adoption.get('revision') if plan is not None else None,
                'plan_adoption': plan_adoption,
                'items': list(items or []),
            }
        return self._plan_info


class _Scope:
    """一次查询/校验涉及的项目、集与只读索引。"""

    def __init__(self, drama, db, project, episodes, *, scope_episode_id=None):
        self.drama = drama
        self.db = db
        self.project = project
        self.episodes = list(episodes or [])
        self.scope_episode_id = scope_episode_id
        self.contexts = [_EpisodeContext(drama, db, episode) for episode in self.episodes]
        self.by_episode = {ctx.episode_id: ctx for ctx in self.contexts}
        rows = db.scalars(select(Entity).where(Entity.kind == 'drama_asset',
                                               Entity.parent == project.id))
        self.assets = {row.id: row for row in rows if row.status != 'deleted'}
        self._locations = {}
        self._sources = {}

    def context(self, episode_id):
        return self.by_episode.get(episode_id)

    def reference_locations(self, asset_id, seen_media_key=None, seen_version=None):
        """参考素材在查询范围内的全部引用位置；标注是否本次看到的版本。"""
        if asset_id not in self._locations:
            rows = []
            for ctx in self.contexts:
                rows.extend(ctx.reference_locations(asset_id))
            self._locations[asset_id] = rows
        result = []
        for loc in self._locations[asset_id]:
            item = dict(loc)
            item['is_seen_version'] = bool(
                (seen_media_key and loc.get('media_key') == seen_media_key)
                or (not seen_media_key and seen_version is not None
                    and loc.get('version') == seen_version))
            result.append(item)
        return result

    def reference_source(self, asset_id, seen_media_key=None, seen_version=None):
        """参考素材来源：素材当前版本、生成它的需求与引用统计。"""
        cache_key = (asset_id, seen_media_key, seen_version)
        if cache_key in self._sources:
            return self._sources[cache_key]
        asset = self.assets.get(asset_id)
        locations = self.reference_locations(asset_id, seen_media_key, seen_version)
        source_request = None
        for ctx in self.contexts:
            for item in ctx.requests:
                row = ctx.request_rows.get(item['request_id'])
                asset_ids, media_keys = _request_image_candidates(item, row)
                if asset_id in asset_ids:
                    source_request = {'request_id': item['request_id'],
                                      'image_no': item.get('image_no') or '',
                                      'episode_id': ctx.episode_id,
                                      'shot': item.get('shot') or '',
                                      'frame': item.get('frame')}
                    break
            if source_request is not None:
                break
        current_version = asset.version if asset is not None else None
        current_media_key = ((asset.data or {}).get('media_key') or '') if asset is not None else ''
        seen_key = seen_media_key or ''
        source = {
            'asset_id': asset_id,
            'name': ((asset.data or {}).get('name') or '') if asset is not None else '',
            'type': ((asset.data or {}).get('type') or '') if asset is not None else '',
            'current_version': current_version,
            'current_media_key': current_media_key,
            'is_current': bool(asset is not None and (
                (seen_key and seen_key == current_media_key)
                or (not seen_key and (seen_version is None or seen_version == current_version)))),
            'source_request_id': (source_request or {}).get('request_id') or '',
            'source_image_no': (source_request or {}).get('image_no') or '',
            'source_request': source_request,
            'location_count': len(locations),
            'keyframe_location_count': len([loc for loc in locations if loc['kind'] == 'keyframe']),
            'request_location_count': len([loc for loc in locations if loc['kind'] == 'request']),
            'locations': locations,
        }
        self._sources[cache_key] = source
        return source

    def plan_keys_for(self, ctx, *, request_id='', segment_id='', shot='', frame=None):
        """某关键帧/需求位置对应的规划条目编号，用于按规划条目筛选与回查。"""
        if ctx is None:
            return []
        info = ctx.plan_info()
        keys = []
        for item in info.get('items') or []:
            if request_id and item.get('request_id') == request_id:
                key = item.get('plan_key')
            elif shot and item.get('shot') == shot and (
                    frame is None or item.get('frame') is None or item.get('frame') == frame) and (
                    not item.get('segment_ids') or (segment_id and segment_id in item['segment_ids'])):
                key = item.get('plan_key')
            else:
                key = ''
            if key and key not in keys:
                keys.append(key)
        return keys


# --------------------------------------------------------------------------- 目标校验
def _coerce_target(target_type, target, payload):
    """兼容 target 对象与旧的顶层平铺字段，统一成待校验的目标对象。"""
    target = dict(target or {})
    for field in TARGET_FIELDS[target_type]:
        if target.get(field) in (None, '', []) and payload.get(field) not in (None, '', []):
            target[field] = payload.get(field)
    if target_type == 'reference':
        if not target.get('reference_asset_id') and target.get('asset_id'):
            target['reference_asset_id'] = target.get('asset_id')
    if target_type in ('keyframe', 'reference') and target.get('revision') is None:
        revision = target.get('base_revision')
        if revision is not None:
            target['revision'] = revision
    if target.get('frame') in ('', None):
        target.pop('frame', None)
    else:
        target['frame'] = _intv(target.get('frame'), 'target.frame', minimum=1)
    if target.get('image_no') in ('', None):
        target.pop('image_no', None)
    else:
        target['image_no'] = _txt(target.get('image_no'), 'target.image_no')
    for field in ('request_id',):
        if target.get(field):
            target[field] = _txt(target.get(field), f'target.{field}')
    if target.get('segment_ids') not in (None, '', []):
        target['segment_ids'] = _segment_ids(target.get('segment_ids'))
    else:
        target.pop('segment_ids', None)
    if target_type == 'shot':
        target['shot'] = _txt(target.get('shot'), 'target.shot', required=True)
        if target.get('storyboard_revision') is not None:
            target['storyboard_revision'] = _intv(target.get('storyboard_revision'),
                                                  'target.storyboard_revision')
    if target_type in ('request', 'plan'):
        target['request_id'] = _txt(target.get('request_id'), 'target.request_id')
        if target_type == 'plan':
            target['plan_key'] = _txt(target.get('plan_key'), 'target.plan_key', required=True)
            target['purpose'] = _txt(target.get('purpose'), 'target.purpose')
            if target.get('shot'):
                target['shot'] = _txt(target.get('shot'), 'target.shot')
        else:
            if not target.get('request_id'):
                raise DramaError('INVALID_ARGUMENT', 'target.request_id 不能为空', 400,
                                 field='target.request_id')
            if target.get('shot'):
                target['shot'] = _txt(target.get('shot'), 'target.shot')
        if target.get('revision') is not None:
            target['revision'] = _intv(target.get('revision'), 'target.revision')
    if target_type == 'keyframe':
        target['keyframe_id'] = _txt(target.get('keyframe_id'), 'target.keyframe_id',
                                     required=True)
        if target.get('shot'):
            target['shot'] = _txt(target.get('shot'), 'target.shot')
        for field in ('asset_version', 'keyframe_version', 'revision'):
            if target.get(field) is not None:
                target[field] = _intv(target.get(field), f'target.{field}', minimum=1)
        target['media_key'] = _txt(target.get('media_key'), 'target.media_key')
    if target_type == 'reference':
        target['reference_asset_id'] = _txt(target.get('reference_asset_id'),
                                            'target.reference_asset_id', required=True)
        target['reference_media_key'] = _txt(target.get('reference_media_key'),
                                             'target.reference_media_key')
        target['reference_purpose'] = _txt(target.get('reference_purpose'),
                                           'target.reference_purpose')
        target['reference_scope'] = _txt(target.get('reference_scope'),
                                         'target.reference_scope')
        target['keyframe_id'] = _txt(target.get('keyframe_id'), 'target.keyframe_id')
        if target.get('shot'):
            target['shot'] = _txt(target.get('shot'), 'target.shot')
        for field in ('reference_version', 'revision'):
            if target.get(field) is not None:
                target[field] = _intv(target.get(field), f'target.{field}', minimum=1)
    return target


def _request_snapshot(item, row):
    data = row.data or {} if row is not None else {}
    return {
        'request_id': item.get('request_id') or '',
        'image_no': item.get('image_no') or '',
        'shot': item.get('shot') or '',
        'frame': item.get('frame'),
        'segment_ids': list(item.get('segment_ids') or []),
        'revision': item.get('revision'),
        'status': item.get('status') or '',
        'status_label': item.get('status_label') or '',
        'effective': item.get('effective'),
        'actual': item.get('actual'),
        'rejection': item.get('rejection'),
        'candidate_asset_id': data.get('candidate_asset_id') or '',
        'candidate_media_key': data.get('candidate_media_key') or '',
        'resolved_asset_id': data.get('resolved_asset_id') or '',
    }


def _image_version(image, fallback=None):
    if not image:
        return None
    if not image.get('asset_id') and not image.get('media_key'):
        return None
    return {'asset_id': image.get('asset_id') or '',
            'media_key': image.get('media_key') or '',
            'version': image.get('version') if image.get('version') is not None else fallback}


def _base_position(project_id, episode_id, ctx, *, segment_ids, shot='', frame=None,
                   request_id='', image_no='', plan_key='', keyframe_id='',
                   reference_asset_id='', reference_scope=''):
    seg_ids = [item for item in (segment_ids or []) if item]
    segment_id = seg_ids[0] if seg_ids else ''
    segment_no, scene_id = None, ''
    if ctx is not None and segment_id:
        segment = ctx.segments_by_id.get(segment_id)
        if segment is not None:
            segment_no = (segment.data or {}).get('no')
            scene_id = (segment.data or {}).get('scene_id') or ''
    return {
        'project_id': project_id,
        'episode_id': episode_id,
        'segment_id': segment_id,
        'segment_ids': seg_ids,
        'segment_no': segment_no,
        'scene_id': scene_id,
        'shot': shot or '',
        'frame': frame,
        'request_id': request_id or '',
        'image_no': image_no or '',
        'plan_key': plan_key or '',
        'keyframe_id': keyframe_id or '',
        'reference_asset_id': reference_asset_id or '',
        'reference_scope': reference_scope or '',
    }


def _check_segment_ids(ctx, supplied, allowed, *, field='target.segment_ids', message=''):
    """段范围必须是目标当前所在段，不允许把旧位置问题挂到同名新位置。"""
    supplied = list(supplied or [])
    allowed = list(allowed or [])
    if not supplied:
        return
    bad = [segment_id for segment_id in supplied if segment_id not in allowed]
    if bad:
        current = {
            'segment_ids': allowed,
            'segments': [{'segment_id': sid,
                          'segment_no': (ctx.segments_by_id.get(sid).data or {}).get('no')
                          if ctx.segments_by_id.get(sid) is not None else None}
                         for sid in allowed],
        }
        _target_error('TARGET_CONFLICT',
                      message or '所选位置与当前目标不一致，请刷新后按当前镜头重新选择',
                      field, current=current, supplied=supplied)


def _resolve_shot_target(sc, ctx, project, episode, payload, target, base_revision):
    shot = target['shot']
    supplied = target.get('segment_ids') or []
    containing = [segment.id for segment in ctx.segments if shot in ctx.shots_in_segment(segment.id)]
    if supplied:
        bad = [sid for sid in supplied if sid not in ctx.segments_by_id
               or shot not in ctx.shots_in_segment(sid)]
        if bad:
            elsewhere = [{'segment_id': segment.id,
                          'segment_no': (segment.data or {}).get('no')}
                         for segment in ctx.segments
                         if shot in ctx.shots_in_segment(segment.id)]
            _target_error(
                'TARGET_CONFLICT',
                f'镜头 {shot} 不在所选生成段中；同名镜头如出现在其他段，不自动套用，请按当前镜头重新选择',
                'target.segment_ids',
                current={'shot': shot, 'segments': elsewhere,
                         'supplied_segment_ids': supplied},
                supplied=supplied)
        selected = supplied
    else:
        selected = containing
    if not selected:
        _target_error(
            'TARGET_CONFLICT',
            f'当前分镜中没有镜头 {shot}，可能已调整；请刷新后重新选择镜头',
            'target.shot',
            current={'shot': shot, 'segments': [],
                     'available_shots': sorted({name for segment in ctx.segments
                                                for name in ctx.shots_in_segment(segment.id)})})
    snapshot = {
        'shot': shot,
        'segment_ids': selected,
        'segments': [{'segment_id': sid,
                      'segment_no': (ctx.segments_by_id[sid].data or {}).get('no')
                      if ctx.segments_by_id.get(sid) is not None else None,
                      'keyframe_ids': [frame.get('id') for frame in ctx.frames
                                       if frame.get('segment_id') == sid and frame.get('current')
                                       and frame.get('shot') == shot],
                      'request_ids': [item['request_id'] for item in ctx.requests
                                      if item.get('shot') == shot
                                      and sid in (item.get('segment_ids') or [])]}
                     for sid in selected],
        'storyboard_revision': (images.image_adoption(sc.drama, sc.db, episode.id).get(
            'storyboard_adoption') or {}).get('revision'),
    }
    canonical = {'shot': shot, 'segment_ids': selected}
    if target.get('storyboard_revision') is not None:
        canonical['storyboard_revision'] = target['storyboard_revision']
    position = _base_position(project.id, episode.id, ctx, segment_ids=selected, shot=shot)
    return {
        'canonical': canonical, 'position': position, 'snapshot': snapshot,
        'base_revision': base_revision, 'base': {},
        'related': {'keyframe_ids': [frame.get('id') for frame in ctx.frames
                                     if frame.get('current') and frame.get('shot') == shot
                                     and frame.get('segment_id') in selected],
                    'request_ids': [item['request_id'] for item in ctx.requests
                                    if item.get('shot') == shot
                                    and any(sid in selected for sid in (item.get('segment_ids') or []))],
                    'plan_keys': []},
    }


def _resolve_request_target(sc, ctx, project, episode, payload, target, base_revision):
    request_id = target['request_id']
    item = ctx.request_by_id.get(request_id)
    if item is None:
        raise DramaError('NOT_FOUND', '图片需求不存在、已移除或不属于本集，请刷新后重新选择',
                         404, field='target.request_id')
    row = ctx.request_rows.get(request_id)
    current = {
        'request_id': request_id,
        'revision': item.get('revision'),
        'image_no': item.get('image_no') or '',
        'shot': item.get('shot') or '',
        'frame': item.get('frame'),
        'segment_ids': list(item.get('segment_ids') or []),
        'status': item.get('status') or '',
        'status_label': item.get('status_label') or '',
        'effective': item.get('effective'),
        'actual': item.get('actual'),
    }
    # 需求编号是主定位；随行图位/镜头/帧序/段范围必须与当前需求一致。
    for field in ('image_no', 'shot', 'frame'):
        supplied = target.get(field)
        actual = item.get(field)
        if supplied is not None and actual is not None and supplied != actual:
            _target_error('TARGET_CONFLICT',
                          f'图片需求 {request_id} 的当前{"图位" if field == "image_no" else "位置"}已变化，请刷新后重新选择',
                          f'target.{field}', current=current, supplied=supplied)
    _check_segment_ids(ctx, target.get('segment_ids'), item.get('segment_ids') or [],
                       message='所选生成段与图片需求当前位置不一致，请刷新后重新选择')
    if base_revision is None:
        raise DramaError('INVALID_ARGUMENT', '提交图片需求意见必须带基准修订号 base_revision，用于核对看到的版本',
                         400, field='base_revision')
    if base_revision != item.get('revision'):
        message = (f'图片需求 {request_id}（图位 {item.get("image_no") or "未编号"}，'
                   f'镜头 {item.get("shot") or "未定位"}，第 {item.get("frame") or 1} 帧）'
                   f'已更新：当前修订 {item.get("revision")}，你看到的修订 {base_revision} 已过期，请刷新后重试')
        _target_error('VERSION_CONFLICT', message, 'base_revision', current=current,
                      expected={'base_revision': base_revision, 'request_id': request_id})
    if target.get('revision') is not None and target['revision'] != base_revision:
        _target_error('VERSION_CONFLICT',
                      f'图片需求 {request_id} 提交的修订与基准修订不一致，请刷新后重试',
                      'target.revision', current=current,
                      expected={'base_revision': base_revision,
                                'target_revision': target['revision']})
    canonical = {
        'request_id': request_id,
        'image_no': item.get('image_no') or '',
        'shot': item.get('shot') or '',
        'frame': item.get('frame'),
        'segment_ids': list(item.get('segment_ids') or []),
        'revision': item.get('revision'),
    }
    position = _base_position(project.id, episode.id, ctx,
                              segment_ids=item.get('segment_ids') or [],
                              shot=item.get('shot') or '', frame=item.get('frame'),
                              request_id=request_id, image_no=item.get('image_no') or '',
                              keyframe_id=(ctx.current_keyframe_for_request(item) or {}).get('id') or '')
    snapshot = {'request': _request_snapshot(item, row)}
    base = {'request_revision': item.get('revision')}
    return {
        'canonical': canonical, 'position': position, 'snapshot': snapshot,
        'base_revision': base_revision, 'base': base,
        'related': {'keyframe_ids': [position['keyframe_id']] if position['keyframe_id'] else [],
                    'request_ids': [request_id], 'plan_keys': []},
    }


def _plan_item_snapshot(item):
    keys = ('plan_key', 'image_no', 'shot', 'frame', 'purpose', 'segment_ids', 'status',
            'status_label', 'request_id', 'missing')
    return {key: item.get(key) for key in keys}


def _resolve_plan_target(sc, ctx, project, episode, payload, target, base_revision):
    plan_key = target['plan_key']
    info = ctx.plan_info()
    current = {
        'plan_document_id': info.get('document_id') or '',
        'plan_revision': info.get('revision'),
        'plan_key': plan_key,
        'plan_key_found': False,
        'items': [],
        'matching_plan_keys': [],
    }
    if base_revision is None:
        raise DramaError('INVALID_ARGUMENT', '提交规划占位意见必须带基准修订号 base_revision，用于核对看到的规划版本',
                         400, field='base_revision')
    items = info.get('items') or []
    item = next((entry for entry in items if entry.get('plan_key') == plan_key), None)
    inferred_shot = target.get('shot') or (item or {}).get('shot') or ''
    inferred_frame = target.get('frame') if target.get('frame') is not None else (item or {}).get('frame')
    similar = [entry for entry in items
               if entry.get('plan_key') != plan_key and (
                   (inferred_shot and entry.get('shot') == inferred_shot)
                   or (inferred_frame is not None and entry.get('frame') == inferred_frame))]
    current['matching_plan_keys'] = [entry.get('plan_key') for entry in items if entry.get('plan_key')]
    current['items'] = [_plan_item_snapshot(entry) for entry in similar[:20]]
    if not info.get('document_id'):
        _target_error('TARGET_CONFLICT',
                      '本集当前没有已采用的素材规划表，规划占位已不存在；请刷新后重新选择',
                      'target.plan_key', current=current)
    if info.get('revision') != base_revision:
        message = (f'素材规划表已更新：当前修订 {info.get("revision")}，你看到的修订 {base_revision} 已过期'
                   + (f'；规划条目 {plan_key} 当前仍在' if item is not None else '')
                   + '，请刷新后重试')
        _target_error('VERSION_CONFLICT', message, 'base_revision', current=current,
                      expected={'base_revision': base_revision, 'plan_key': plan_key})
    if item is None:
        _target_error('TARGET_CONFLICT',
                      f'当前素材规划表（修订 {info.get("revision")}）中没有规划条目 {plan_key}，可能已调整；请刷新后重新选择',
                      'target.plan_key', current=current)
    current['plan_key_found'] = True
    current['item'] = _plan_item_snapshot(item)
    actual_shot = item.get('shot') or ''
    actual_frame = item.get('frame')
    actual_image_no = item.get('image_no') or ''
    actual_segments = list(item.get('segment_ids') or [])
    for field, actual in (('shot', actual_shot), ('frame', actual_frame),
                          ('image_no', actual_image_no), ('purpose', item.get('purpose') or '')):
        supplied = target.get(field)
        if supplied not in (None, '') and actual and supplied != actual:
            _target_error('TARGET_CONFLICT',
                          f'规划条目 {plan_key} 的当前{"图位" if field == "image_no" else "位置"}已变化，请刷新后重新选择',
                          f'target.{field}', current=current, supplied=supplied)
    if actual_segments:
        _check_segment_ids(ctx, target.get('segment_ids'), actual_segments,
                           message='所选生成段与规划条目当前位置不一致，请刷新后重新选择')
    elif target.get('segment_ids'):
        _target_error('TARGET_CONFLICT',
                      f'规划条目 {plan_key} 当前没有对应的生成段（属于待备图占位），不能按所选生成段定位；请刷新后选择有生成段的条目',
                      'target.segment_ids', current=current,
                      supplied=target.get('segment_ids'))
    if not actual_segments:
        _target_error('TARGET_CONFLICT',
                      f'规划条目 {plan_key} 当前没有对应的生成段（属于待备图占位），无法定位到具体镜头；请刷新后选择有生成段的条目',
                      'target.plan_key', current=current)
    if target.get('request_id') and item.get('request_id') and target['request_id'] != item['request_id']:
        _target_error('TARGET_CONFLICT',
                      f'规划条目 {plan_key} 已对应图片需求 {item.get("request_id")}，与提交的图片需求不一致；请刷新后重试',
                      'target.request_id', current=current, supplied=target['request_id'])
    canonical = {
        'plan_key': plan_key,
        'plan_document_id': info.get('document_id') or '',
        'plan_revision': info.get('revision'),
        'image_no': actual_image_no,
        'shot': actual_shot,
        'frame': actual_frame,
        'purpose': item.get('purpose') or '',
        'segment_ids': actual_segments,
        'request_id': item.get('request_id') or '',
        'plan_item': _plan_item_snapshot(item),
    }
    first_segment = actual_segments[0] if actual_segments else ''
    position = _base_position(project.id, episode.id, ctx, segment_ids=actual_segments,
                              shot=actual_shot, frame=actual_frame,
                              request_id=item.get('request_id') or '',
                              image_no=actual_image_no, plan_key=plan_key,
                              keyframe_id=(ctx.current_frame_at.get(
                                  (first_segment, actual_shot, actual_frame if actual_frame is not None else 1))
                                  or {}).get('id') or '')
    snapshot = {'plan': {
        'document_id': info.get('document_id') or '',
        'revision': info.get('revision'),
        'plan_item': _plan_item_snapshot(item),
    }}
    base = {'plan_revision': info.get('revision'), 'plan_document_id': info.get('document_id') or ''}
    return {
        'canonical': canonical, 'position': position, 'snapshot': snapshot,
        'base_revision': base_revision, 'base': base,
        'related': {'keyframe_ids': [position['keyframe_id']] if position['keyframe_id'] else [],
                    'request_ids': [item['request_id']] if item.get('request_id') else [],
                    'plan_keys': [plan_key]},
    }


def _resolve_keyframe_target(sc, ctx, project, episode, payload, target, base_revision):
    keyframe_id = target['keyframe_id']
    frame = ctx.frame_by_id.get(keyframe_id)
    supplied_segments = target.get('segment_ids') or []
    if frame is None:
        raise DramaError('NOT_FOUND', '关键帧不存在、已移除或不属于本集，请刷新后重新选择',
                         404, field='target.keyframe_id')
    segment_id = frame.get('segment_id') or ''
    shot = frame.get('shot') or ''
    number = frame.get('frame') if frame.get('frame') is not None else 1
    current_frame = ctx.current_frame_at.get((segment_id, shot, number))
    current = {
        'keyframe_id': keyframe_id,
        'current': bool(frame.get('current')),
        'segment_id': segment_id,
        'shot': shot,
        'frame': number,
        'current_keyframe_id': (current_frame or {}).get('id') or '',
        'image': frame.get('image'),
        'status': frame.get('status') or '',
        'candidates': [{'keyframe_id': item.get('id'), 'current': bool(item.get('current')),
                        'status': item.get('status') or '',
                        'image': item.get('image')}
                       for item in ctx.frames_by_position.get((segment_id, shot, number), [])],
    }
    if not frame.get('current'):
        message = (f'关键帧 {keyframe_id}（镜头 {shot}，第 {number} 帧）已不是当前版本'
                   + (f'，当前关键帧为 {current["current_keyframe_id"]}' if current['current_keyframe_id'] else '')
                   + '；旧版本意见仍可查阅，但不能作为新的打回目标，请刷新后按当前关键帧重新选择')
        _target_error('TARGET_CONFLICT', message, 'target.keyframe_id', current=current)
    _check_segment_ids(ctx, supplied_segments, [segment_id],
                       message='所选生成段与关键帧当前所在段不一致，请刷新后重新选择')
    if target.get('shot') and target['shot'] != shot:
        _target_error('TARGET_CONFLICT',
                      f'关键帧 {keyframe_id} 当前位于镜头 {shot}，与提交的镜头 {target["shot"]} 不一致，请刷新后重新选择',
                      'target.shot', current=current, supplied=target['shot'])
    if target.get('frame') is not None and target['frame'] != number:
        _target_error('TARGET_CONFLICT',
                      f'关键帧 {keyframe_id} 当前是第 {number} 帧，与提交的第 {target["frame"]} 帧不一致，请刷新后重新选择',
                      'target.frame', current=current, supplied=target['frame'])
    image = frame.get('image') or {}
    asset_version = image.get('asset_version')
    media_key = image.get('media_key') or ''

    # 关键帧对应哪一张图片需求：显式编号 > 图位唯一 > 图片精确保匹配 > 位置唯一；不按“第一张”猜。
    position_requests = ctx.requests_at_position(segment_id, shot, number)
    request_items = [{'request_id': item['request_id'], 'image_no': item.get('image_no') or ''}
                     for item in position_requests]
    linked = None
    link_kind = 'none'
    if target.get('request_id'):
        picked = ctx.request_by_id.get(target['request_id'])
        if picked is None:
            raise DramaError('NOT_FOUND', '所选图片需求不存在、已移除或不属于本集，请刷新后重新选择',
                             404, field='target.request_id')
        if not any(item['request_id'] == picked['request_id'] for item in position_requests):
            message = (f'所选图片需求 {picked["request_id"]} 不在关键帧 {keyframe_id} 的位置'
                       f'（镜头 {shot}，第 {number} 帧）；请按关键帧当前对应的需求重新选择')
            _target_error('TARGET_CONFLICT', message, 'target.request_id', current=current,
                          supplied=picked['request_id'],
                          candidates=request_items)
        if target.get('image_no') and target['image_no'] != (picked.get('image_no') or ''):
            _target_error('TARGET_CONFLICT',
                          f'图片需求 {picked["request_id"]} 当前图位是 {picked.get("image_no") or "未编号"}，'
                          f'与提交的图位 {target["image_no"]} 不一致，请刷新后重新选择',
                          'target.image_no', current=current, supplied=target['image_no'])
        linked, link_kind = picked, 'explicit_request'
    elif target.get('image_no'):
        matched = [item for item in position_requests if (item.get('image_no') or '') == target['image_no']]
        if len(matched) == 1:
            linked, link_kind = matched[0], 'explicit_image_no'
        elif not matched:
            message = (f'关键帧 {keyframe_id} 当前位置没有图位 {target["image_no"]} 的图片需求'
                       + (f'；当前位置现有图位：{", ".join(sorted({item.get("image_no") or "未编号" for item in position_requests}))}' if position_requests else '')
                       + '，请刷新后重新选择')
            _target_error('TARGET_CONFLICT', message, 'target.image_no', current=current,
                          candidates=request_items)
        else:
            _target_error('TARGET_CONFLICT',
                          f'当前位置有多张图片需求都使用图位 {target["image_no"]}，无法确定对应项；请按图片需求编号选择',
                          'target.image_no', current=current, candidates=request_items)
    else:
        exact = [item for item in position_requests
                 if _request_matches_image(item, image, ctx.request_rows.get(item['request_id']))]
        if len(exact) == 1:
            linked, link_kind = exact[0], 'exact_image'
        elif not position_requests:
            linked, link_kind = None, 'none'
        elif len(position_requests) == 1:
            linked, link_kind = position_requests[0], 'position_only'
        else:
            linked, link_kind = None, 'ambiguous'
    if link_kind == 'ambiguous':
        _target_error('TARGET_CONFLICT',
                      f'关键帧 {keyframe_id}（镜头 {shot}，第 {number} 帧）当前位置有多张图片需求共用这一帧画面，'
                      '无法确定对应哪一张；请按图片需求编号或图位选择后再提交',
                      'target.request_id',
                      current={**current, 'request_candidates': request_items,
                               'candidates': request_items},
                      candidates=request_items)

    # 版本核对：base_revision 可以是关联需求修订，或关键帧图片素材版本；显式版本必须严格一致。
    request_revision = linked.get('revision') if linked is not None else None
    explicit_asset = target.get('asset_version')
    if explicit_asset is None:
        explicit_asset = target.get('keyframe_version')
    if explicit_asset is not None and explicit_asset != asset_version:
        _target_error('VERSION_CONFLICT',
                      f'关键帧 {keyframe_id} 的图片已更新为版本 {asset_version}，你看到的版本 {explicit_asset} 已过期，请刷新后重试',
                      'target.asset_version', current={**current,
                                                       'asset_version': asset_version,
                                                       'media_key': media_key,
                                                       'request_revision': request_revision},
                      expected={'asset_version': explicit_asset})
    if target.get('media_key') and media_key and target['media_key'] != media_key:
        _target_error('VERSION_CONFLICT',
                      f'关键帧 {keyframe_id} 的图片文件已变化（当前文件 {media_key}），你看到的文件 {target["media_key"]} 已过期，请刷新后重试',
                      'target.media_key', current={**current, 'asset_version': asset_version,
                                                   'media_key': media_key,
                                                   'request_revision': request_revision},
                      expected={'media_key': target['media_key']})
    if target.get('revision') is not None and target['revision'] not in (request_revision, asset_version):
        _target_error('VERSION_CONFLICT',
                      f'关键帧 {keyframe_id} 提交的修订 {target["revision"]} 既不是当前需求修订 {request_revision}，也不是图片版本 {asset_version}，请刷新后重试',
                      'target.revision', current={**current, 'asset_version': asset_version,
                                                  'media_key': media_key,
                                                  'request_revision': request_revision},
                      expected={'revision': target['revision']})
    if base_revision is not None and base_revision not in (request_revision, asset_version):
        message = (f'关键帧 {keyframe_id}（镜头 {shot}，第 {number} 帧）已更新：'
                   + (f'当前图片需求修订 {request_revision}、' if request_revision is not None else '')
                   + f'当前图片版本 {asset_version if asset_version is not None else "未知"}；'
                   f'你看到的基准 {base_revision} 已过期，请刷新后重试')
        _target_error('VERSION_CONFLICT', message, 'base_revision',
                      current={**current, 'asset_version': asset_version,
                               'media_key': media_key,
                               'request_revision': request_revision},
                      expected={'base_revision': base_revision})
    stored_base = base_revision
    if stored_base is None:
        stored_base = request_revision if request_revision is not None else asset_version
    canonical = {
        'keyframe_id': keyframe_id,
        'segment_ids': [segment_id],
        'shot': shot,
        'frame': number,
        'request_id': linked['request_id'] if linked is not None else '',
        'image_no': (linked.get('image_no') or '') if linked is not None else '',
        'asset_id': image.get('asset_id') or '',
        'media_key': media_key,
        'asset_version': asset_version,
        'request_revision': request_revision,
        'request_candidates': request_items,
        'request_link': link_kind,
    }
    position = _base_position(project.id, episode.id, ctx, segment_ids=[segment_id],
                              shot=shot, frame=number,
                              request_id=canonical['request_id'],
                              image_no=canonical['image_no'], keyframe_id=keyframe_id)
    snapshot = {
        'keyframe': {
            'keyframe_id': keyframe_id,
            'segment_id': segment_id,
            'shot': shot,
            'frame': number,
            'image': image,
            'status': frame.get('status') or '',
            'effective': frame.get('effective'),
            'rejections': frame.get('rejections') or [],
            'notes': frame.get('notes') or [],
            'references': frame.get('references') or [],
        },
        'request': _request_snapshot(linked, ctx.request_rows.get(linked['request_id']))
        if linked is not None else None,
        'request_revision': request_revision,
        'asset_version': asset_version,
        'request_link': link_kind,
        'request_candidates': request_items,
    }
    base = {'request_revision': request_revision, 'asset_version': asset_version,
            'base_revision': stored_base}
    return {
        'canonical': canonical, 'position': position, 'snapshot': snapshot,
        'base_revision': stored_base, 'base': base,
        'related': {'keyframe_ids': [keyframe_id],
                    'request_ids': [canonical['request_id']] if canonical['request_id'] else [],
                    'plan_keys': []},
        'reject_context': {
            'segment_id': segment_id,
            'keyframe_id': keyframe_id,
            'request_id': canonical['request_id'],
            'image_no': canonical['image_no'],
        },
    }


def _reference_seen_from_context(refs, target, asset):
    """从上下文引用里确定用户看到的参考版本；多版本且未指定时要求用户重新选择。"""
    refs = [ref for ref in (refs or []) if isinstance(ref, dict) and ref.get('asset_id')]
    matched = list(refs)
    pinned_key = target.get('reference_media_key') or ''
    pinned_version = target.get('reference_version')
    if pinned_key:
        matched = [ref for ref in matched if (ref.get('media_key') or '') == pinned_key]
    if pinned_version is not None:
        matched = [ref for ref in matched
                   if ref.get('asset_version') is None or ref.get('asset_version') == pinned_version]
    if not matched:
        return None
    seen = set()
    for ref in matched:
        seen.add((ref.get('media_key') or '', ref.get('asset_version')))
    if len(seen) > 1:
        return None
    ref = matched[0]
    return {'media_key': ref.get('media_key') or '',
            'version': ref.get('asset_version'),
            'purpose': ref.get('purpose') or '',
            'source': ref}


def _resolve_reference_target(sc, ctx, project, episode, payload, target, base_revision):
    asset_id = target['reference_asset_id']
    asset = sc.assets.get(asset_id)
    if asset is None:
        raise DramaError('NOT_FOUND', '参考素材不存在、已移除或不属于本项目，请刷新后重新选择',
                         404, field='target.reference_asset_id')
    asset_data = asset.data or {}
    current_media_key = asset_data.get('media_key') or ''
    current_version = asset.version
    if not current_media_key:
        _target_error('TARGET_CONFLICT', '所选参考素材还没有上传文件，不能作为参考图提出意见，请先上传文件或重新选择',
                      'target.reference_asset_id',
                      current={'asset_id': asset_id, 'version': current_version,
                               'media_key': current_media_key})
    locations = sc.reference_locations(asset_id, target.get('reference_media_key'),
                                       target.get('reference_version'))
    context_mode = ''
    context_ctx = None
    context_frame = None
    context_request = None
    context_refs = []
    if target.get('keyframe_id'):
        context_mode = 'keyframe'
        context_frame = ctx.frame_by_id.get(target['keyframe_id'])
        if context_frame is None:
            raise DramaError('NOT_FOUND', '所选关键帧不存在、已移除或不属于本集，请刷新后重新选择',
                             404, field='target.keyframe_id')
        if not context_frame.get('current'):
            current_frame = ctx.current_frame_at.get(
                (context_frame.get('segment_id'), context_frame.get('shot') or '',
                 context_frame.get('frame') if context_frame.get('frame') is not None else 1))
            _target_error('TARGET_CONFLICT',
                          f'关键帧 {context_frame.get("id")} 已不是当前版本，不能作为参考图意见的当前位置；请刷新后重新选择',
                          'target.keyframe_id',
                          current={'keyframe_id': context_frame.get('id'),
                                   'current': False,
                                   'current_keyframe_id': (current_frame or {}).get('id') or '',
                                   'shot': context_frame.get('shot') or '',
                                   'frame': context_frame.get('frame')})
        context_refs = [ref for ref in context_frame.get('references') or []
                        if isinstance(ref, dict) and ref.get('asset_id') == asset_id]
        if not context_refs:
            _target_error('TARGET_CONFLICT',
                          f'关键帧 {context_frame.get("id")} 当前没有引用这张参考图，可能参考选择已变化；请刷新后重新选择',
                          'target.keyframe_id',
                          current={'keyframe_id': context_frame.get('id'),
                                   'references': [{'asset_id': ref.get('asset_id'),
                                                   'media_key': ref.get('media_key'),
                                                   'purpose': ref.get('purpose')}
                                                  for ref in context_frame.get('references') or []
                                                  if isinstance(ref, dict)]})
    elif target.get('request_id'):
        context_mode = 'request'
        context_request = ctx.request_by_id.get(target['request_id'])
        if context_request is None:
            raise DramaError('NOT_FOUND', '所选图片需求不存在、已移除或不属于本集，请刷新后重新选择',
                             404, field='target.request_id')
        context_refs = [ref for ref in context_request.get('references') or []
                        if isinstance(ref, dict)
                        and (ref.get('asset_id') or ref.get('reference_asset_id')) == asset_id]
        if not context_refs:
            _target_error('TARGET_CONFLICT',
                          f'图片需求 {context_request["request_id"]} 当前没有引用这张参考图，可能参考选择已变化；请刷新后重新选择',
                          'target.request_id',
                          current={'request_id': context_request['request_id'],
                                   'image_no': context_request.get('image_no') or '',
                                   'references': [{'asset_id': ref.get('asset_id'),
                                                   'media_key': ref.get('media_key'),
                                                   'purpose': ref.get('purpose')}
                                                  for ref in context_request.get('references') or []
                                                  if isinstance(ref, dict)]})
    else:
        # 没有指定关键帧/需求时，只按提交的镜头/帧序/段范围收窄；只在唯一当前位置时启用上下文。
        wanted_shot = target.get('shot') or ''
        wanted_frame = target.get('frame')
        wanted_segments = target.get('segment_ids') or []
        candidates = []
        for frame in ctx.frames:
            if not frame.get('current'):
                continue
            if wanted_shot and frame.get('shot') != wanted_shot:
                continue
            if wanted_frame is not None and (frame.get('frame') if frame.get('frame') is not None else 1) != wanted_frame:
                continue
            if wanted_segments and frame.get('segment_id') not in wanted_segments:
                continue
            refs = [ref for ref in frame.get('references') or []
                    if isinstance(ref, dict) and ref.get('asset_id') == asset_id]
            if refs:
                candidates.append((frame, refs))
        request_candidates = []
        for item in ctx.requests:
            if wanted_shot and item.get('shot') != wanted_shot:
                continue
            if wanted_frame is not None and (item.get('frame') if item.get('frame') is not None else 1) != wanted_frame:
                continue
            if wanted_segments and not any(sid in wanted_segments for sid in item.get('segment_ids') or []):
                continue
            refs = [ref for ref in item.get('references') or []
                    if isinstance(ref, dict)
                    and (ref.get('asset_id') or ref.get('reference_asset_id')) == asset_id]
            if refs:
                request_candidates.append((item, refs))
        if len(candidates) == 1 and not request_candidates:
            context_mode = 'keyframe'
            context_frame, context_refs = candidates[0]
        elif len(request_candidates) == 1 and not candidates:
            context_mode = 'request'
            context_request, context_refs = request_candidates[0]
        else:
            context_refs = []
            if not locations:
                _target_error('TARGET_CONFLICT',
                              '这张参考图当前没有被任何关键帧或图片需求引用，无法确定提出意见的位置；请从引用它的关键帧或需求进入后重新提交',
                              'target.reference_asset_id',
                              current={'asset_id': asset_id, 'locations': [],
                                       'current_version': current_version,
                                       'current_media_key': current_media_key})
            if wanted_shot or wanted_frame is not None or wanted_segments:
                _target_error('TARGET_CONFLICT',
                              '所选位置无法唯一对应到这张参考图的引用位置；请从具体关键帧或图片需求进入后重新提交',
                              'target.reference_asset_id',
                              current={'asset_id': asset_id,
                                       'current_version': current_version,
                                       'current_media_key': current_media_key,
                                       'locations': [{'kind': loc['kind'],
                                                      'shot': loc['shot'],
                                                      'frame': loc['frame'],
                                                      'keyframe_id': loc['keyframe_id'],
                                                      'request_id': loc['request_id'],
                                                      'image_no': loc['image_no'],
                                                      'media_key': loc['media_key']}
                                                     for loc in locations]})
    # 指定了上下文时，必须命中引用；未指定上下文的共享来源按参考文件当前版本处理。
    explicit_pin = bool(target.get('reference_version') is not None
                        or target.get('reference_media_key'))
    if context_mode:
        seen = _reference_seen_from_context(context_refs, target, asset)
        if seen is None:
            available = [{'media_key': ref.get('media_key') or '',
                          'version': ref.get('asset_version'),
                          'purpose': ref.get('purpose') or ''}
                         for ref in context_refs]
            _target_error('VERSION_CONFLICT',
                          '所选位置引用的参考图版本与本次提交不一致，可能已被替换；请刷新后按当前参考图重新选择',
                          'target.reference_media_key',
                          current={'asset_id': asset_id,
                                   'current_version': current_version,
                                   'current_media_key': current_media_key,
                                   'context_references': available,
                                   'locations': [{'kind': loc['kind'], 'shot': loc['shot'],
                                                  'frame': loc['frame'],
                                                  'request_id': loc['request_id'],
                                                  'image_no': loc['image_no'],
                                                  'media_key': loc['media_key']}
                                                 for loc in locations]},
                          expected={'reference_media_key': target.get('reference_media_key'),
                                    'reference_version': target.get('reference_version')})
        seen_media_key = seen['media_key']
        seen_version = seen['version'] if seen['version'] is not None else current_version
        seen_purpose = seen['purpose']
        # 显式指定的版本/文件必须落在上下文引用里；没指定时跟随上下文。
        if target.get('reference_media_key') and seen_media_key != target['reference_media_key']:
            _target_error('VERSION_CONFLICT', '参考图文件与所选位置的当前引用不一致，请刷新后重试',
                          'target.reference_media_key',
                          current={'asset_id': asset_id, 'current_media_key': current_media_key,
                                   'context_media_key': seen_media_key})
        if target.get('reference_version') is not None and seen_version != target['reference_version']:
            _target_error('VERSION_CONFLICT', '参考图版本与所选位置的当前引用不一致，请刷新后重试',
                          'target.reference_version',
                          current={'asset_id': asset_id, 'current_version': current_version,
                                   'context_version': seen_version})
    else:
        # 共享来源意见：按提交的版本/文件或素材当前版本，必须与素材当前状态一致，避免旧版本误打当前版本。
        seen_media_key = target.get('reference_media_key') or current_media_key
        seen_version = target.get('reference_version')
        if seen_version is None:
            seen_version = current_version
        seen_purpose = target.get('reference_purpose') or ''
        if explicit_pin and (seen_media_key != current_media_key or seen_version != current_version):
            _target_error('VERSION_CONFLICT',
                          f'参考图已更新为版本 {current_version}（当前文件 {current_media_key}），'
                          f'你看到的版本 {seen_version} 已过期；请刷新后重试',
                          'target.reference_version',
                          current={'asset_id': asset_id, 'current_version': current_version,
                                   'current_media_key': current_media_key,
                                   'locations': [{'kind': loc['kind'], 'shot': loc['shot'],
                                                  'frame': loc['frame'],
                                                  'request_id': loc['request_id'],
                                                  'image_no': loc['image_no'],
                                                  'media_key': loc['media_key'],
                                                  'version': loc['version']}
                                                 for loc in locations]},
                          expected={'reference_version': target.get('reference_version'),
                                    'reference_media_key': target.get('reference_media_key')})

    # 基准修订核对：参考图版本就是它的“修订”，旧版本给出 409 与当前位置。
    if target.get('reference_version') is not None and context_mode:
        if target['reference_version'] != seen_version:
            _target_error('VERSION_CONFLICT',
                          f'参考图版本已变化：你看到的版本 {target["reference_version"]}，'
                          f'当前位置引用版本 {seen_version}（素材当前版本 {current_version}）',
                          'target.reference_version',
                          current={'asset_id': asset_id, 'current_version': current_version,
                                   'current_media_key': current_media_key,
                                   'context_version': seen_version,
                                   'suggested_base_revision': seen_version})
    if base_revision is not None and base_revision != seen_version:
        context_label = ''
        if context_frame is not None:
            context_label = f'关键帧 {context_frame.get("id")}（镜头 {context_frame.get("shot") or "未定位"}，第 {context_frame.get("frame") or 1} 帧）'
        elif context_request is not None:
            context_label = f'图片需求 {context_request["request_id"]}（图位 {context_request.get("image_no") or "未编号"}）'
        message = (f'参考图（{asset_data.get("name") or asset_id}）版本已变化：'
                   f'你看到的版本 {base_revision}'
                   + (f'，{context_label}当前引用版本 {seen_version}' if context_label else '')
                   + f'，素材当前版本 {current_version}；请刷新后重试')
        _target_error('VERSION_CONFLICT', message, 'base_revision',
                      current={'asset_id': asset_id, 'name': asset_data.get('name') or '',
                               'current_version': current_version,
                               'current_media_key': current_media_key,
                               'context_version': seen_version,
                               'context_media_key': seen_media_key,
                               'context': context_mode,
                               'keyframe_id': (context_frame or {}).get('id') or '',
                               'request_id': (context_request or {}).get('request_id') or '',
                               'locations': [{'kind': loc['kind'], 'shot': loc['shot'],
                                              'frame': loc['frame'],
                                              'request_id': loc['request_id'],
                                              'image_no': loc['image_no'],
                                              'keyframe_id': loc['keyframe_id'],
                                              'media_key': loc['media_key'],
                                              'version': loc['version']}
                                             for loc in locations]},
                      expected={'base_revision': base_revision})

    reference_scope = target.get('reference_scope') or ''
    if reference_scope:
        if reference_scope not in ('shot', 'shared'):
            raise DramaError('INVALID_ARGUMENT', 'target.reference_scope 只能是 shot（只改本镜）或 shared（修改共享来源）',
                             400, field='target.reference_scope',
                             allowed_values=['shot', 'shared'])
    else:
        # 没写明时按位置判断：从具体位置进入默认只改本镜；直接对共享来源提意见默认共享。
        reference_scope = 'shot' if context_mode else ('shared' if len(ctx_locations_for_scope(locations)) > 1 else 'shot')
    effective_scope = reference_scope
    if effective_scope == 'shot' and not context_mode:
        effective_scope = 'shared'
    canonical = {
        'reference_asset_id': asset_id,
        'reference_version': seen_version,
        'reference_media_key': seen_media_key,
        'reference_scope': effective_scope,
        'reference_purpose': target.get('reference_purpose') or seen_purpose,
        'reference_name': asset_data.get('name') or '',
        'keyframe_id': (context_frame or {}).get('id') or '',
        'request_id': (context_request or {}).get('request_id') or '',
        'segment_ids': ([context_frame.get('segment_id')] if context_frame is not None
                        else list((context_request or {}).get('segment_ids') or [])),
        'shot': (context_frame or context_request or {}).get('shot') or '',
        'frame': (context_frame or context_request or {}).get('frame'),
        'image_no': (context_request or {}).get('image_no') or '',
    }
    if context_frame is not None:
        canonical['segment_ids'] = [context_frame.get('segment_id')]
    keyframe_id = canonical['keyframe_id']
    request_id = canonical['request_id']
    position = _base_position(project.id, episode.id, ctx,
                              segment_ids=canonical['segment_ids'],
                              shot=canonical['shot'], frame=canonical['frame'],
                              request_id=request_id, image_no=canonical['image_no'],
                              keyframe_id=keyframe_id, reference_asset_id=asset_id,
                              reference_scope=effective_scope)
    stored_base = base_revision if base_revision is not None else seen_version
    snapshot = {
        'reference': {
            'asset_id': asset_id,
            'name': asset_data.get('name') or '',
            'version': seen_version,
            'media_key': seen_media_key,
            'purpose': canonical['reference_purpose'],
            'scope': effective_scope,
            'keyframe_id': keyframe_id,
            'request_id': request_id,
            'current_version': current_version,
            'current_media_key': current_media_key,
            'is_current': seen_media_key == current_media_key and seen_version == current_version,
            'locations': [{'kind': loc['kind'], 'episode_id': loc['episode_id'],
                           'shot': loc['shot'], 'frame': loc['frame'],
                           'keyframe_id': loc['keyframe_id'],
                           'request_id': loc['request_id'],
                           'image_no': loc['image_no'],
                           'media_key': loc['media_key'], 'version': loc['version']}
                          for loc in locations],
        },
        'context': context_mode,
    }
    base = {'reference_version': seen_version, 'reference_media_key': seen_media_key,
            'reference_scope': effective_scope, 'base_revision': stored_base}
    reject_context = {
        'segment_id': (context_frame or {}).get('segment_id') or (
            (context_request or {}).get('segment_ids') or [''])[0],
        'keyframe_id': keyframe_id,
        'reference_asset_id': asset_id,
        'reference_media_key': seen_media_key,
        'reference_version': seen_version,
        'reference_scope': effective_scope,
        'request_id': request_id,
        'image_no': canonical['image_no'],
    }
    return {
        'canonical': canonical, 'position': position, 'snapshot': snapshot,
        'base_revision': stored_base, 'base': base,
        'related': {'keyframe_ids': [keyframe_id] if keyframe_id else [],
                    'request_ids': [request_id] if request_id else [],
                    'plan_keys': []},
        'reject_context': reject_context,
    }


def ctx_locations_for_scope(locations):
    return list(locations or [])


def _resolve_target(sc, ctx, project, episode, target_type, raw_target, payload,
                    base_revision):
    target = _coerce_target(target_type, raw_target, payload)
    if target_type == 'shot':
        return _resolve_shot_target(sc, ctx, project, episode, payload, target, base_revision)
    if target_type == 'request':
        return _resolve_request_target(sc, ctx, project, episode, payload, target, base_revision)
    if target_type == 'plan':
        return _resolve_plan_target(sc, ctx, project, episode, payload, target, base_revision)
    if target_type == 'keyframe':
        return _resolve_keyframe_target(sc, ctx, project, episode, payload, target, base_revision)
    return _resolve_reference_target(sc, ctx, project, episode, payload, target, base_revision)


# --------------------------------------------------------------------------- 意见编号与写入
def _next_opinion_code(db):
    highest = 0
    rows = db.scalars(select(Entity).where(Entity.kind == OPINION_KIND))
    for row in rows:
        code = (row.data or {}).get('opinion_code') or ''
        matched = OPINION_CODE_PATTERN.match(str(code))
        if matched:
            highest = max(highest, int(matched.group(1)))
    return 'OP-%06d' % (highest + 1)


def _find_opinion(db, ref):
    """按内部编号或 OP-xxxxxx 回读意见；不按文本猜。"""
    if not ref:
        return None
    text = str(ref).strip()
    if not text:
        return None
    row = db.get(Entity, text)
    if row is not None and row.kind == OPINION_KIND and row.status != 'deleted':
        return row
    if OPINION_CODE_PATTERN.match(text):
        rows = db.scalars(select(Entity).where(
            Entity.kind == OPINION_KIND,
            Entity.data['opinion_code'].as_string() == text))
        for row in rows:
            if row.status != 'deleted':
                return row
    return None


def _normalize_spec(project_id, episode_id, target_type, raw_target, payload, text, reject,
                    base_revision, operator):
    """幂等指纹输入：只取本次提交明确给出的内容，不掺入校验时补出的默认值。"""
    target = {key: value for key, value in (raw_target or {}).items()
              if key in TARGET_FIELDS[target_type] and value not in (None, '', [])}
    if target_type == 'reference' and 'asset_id' in target:
        target.setdefault('reference_asset_id', target['asset_id'])
    return _value_key({
        'project_id': project_id,
        'episode_id': episode_id,
        'target_type': target_type,
        'target': target,
        'text': text,
        'reject': reject,
        'base_revision': base_revision,
        'operator': operator,
    })


def _replay_result(sc, row, *, reused=True, deduplicated=True, created=False):
    """幂等重试返回原记录；仍按当前数据给出可核对的状态与回读信息。"""
    item = _stored_item(sc, row)
    item['reused'] = bool(reused)
    item['deduplicated'] = bool(deduplicated)
    item['created'] = bool(created)
    item['reject'] = bool((row.data or {}).get('reject'))
    item['linked_review'] = _latest_review(row)
    item['readback'] = {
        'verified': True,
        'opinion_id': row.id,
        'opinion_code': (row.data or {}).get('opinion_code') or '',
        'reused': True,
    }
    item['_expected'] = _expected_from_row(row)
    return item


def _expected_from_row(row):
    data = row.data or {}
    return {
        'project_id': row.parent,
        'episode_id': data.get('episode_id') or '',
        'target': data.get('target') or {},
        'text': data.get('text') or '',
        'base_revision': data.get('base_revision'),
    }


def _latest_review(row):
    reviews = _reviews((row.data or {}).get('linked') or {})
    if not reviews:
        return None
    review = dict(reviews[-1])
    review['review_count'] = len(reviews)
    return review


def _idempotency_conflict(existing, client_request_id):
    data = existing.data or {}
    code = data.get('opinion_code') or existing.id
    raise DramaError(
        'IDEMPOTENCY_CONFLICT',
        f'请求编号 {client_request_id} 已用于另一条意见（编号 {code}），本次内容与原记录不同；'
        '请保留原编号回读已有意见，或换用新的请求编号提交新意见',
        409, field='client_request_id',
        extra={'existing_opinion_id': existing.id, 'existing_opinion_code': code,
               'opinion_code': code, 'existing_target_type': data.get('target_type') or '',
               'existing_text': (data.get('text') or '')[:80],
               'client_request_id': client_request_id})


def _find_existing_by_client(db, project_id, client_request_id):
    row = db.get(Entity, _opinion_row_id(project_id, client_request_id))
    if row is not None and row.kind == OPINION_KIND and row.status != 'deleted':
        return row
    rows = db.scalars(select(Entity).where(Entity.kind == OPINION_KIND,
                                           Entity.parent == project_id)
                      .order_by(Entity.created.desc(), Entity.id.desc()))
    for row in rows:
        if row.status == 'deleted':
            continue
        if (row.data or {}).get('client_request_id') == client_request_id:
            return row
    return None


def _link_opinion_review(drama, db, row, review):
    """把打回结果写回意见记录：保留每次打回历史，最新一次另存便于快速读取。"""
    data = dict(row.data or {})
    linked = dict(data.get('linked') or {})
    previous = _reviews(linked)
    review = dict(review)
    review.setdefault('at', now_iso())
    linked['review'] = review
    linked['reviews'] = [*previous, review]
    data['linked'] = linked
    if review.get('status') in REWORK_STATES:
        data['state'] = 'rework'
    elif review.get('status') in ('confirmed', 'approved', 'accepted'):
        data['state'] = 'resolved'
    else:
        data['state'] = data.get('state', 'open')
    if review.get('request_id'):
        data['linked_request_id'] = review['request_id']
    if review.get('image_no'):
        data['linked_image_no'] = review['image_no']
    drama.db.change(row, data)
    return row


def _reject_reference_direct(sc, db, ctx, row, target, text, operator):
    """参考图只有在没有可用关键帧上下文时，才直接记录共享素材的待返修反馈。"""
    asset_id = target['reference_asset_id']
    media_key = target['reference_media_key']
    version = target['reference_version']
    asset = sc.assets.get(asset_id)
    if asset is None:
        raise DramaError('NOT_FOUND', '参考素材不存在或已移除，无法记录打回', 404,
                         field='target.reference_asset_id')
    data = dict(asset.data or {})
    feedback = dict(data.get('image_feedback') or {})
    entry = dict(feedback.get(media_key) or {})
    notes = list(entry.get('notes') or [])
    rejections = list(entry.get('rejections') or [])
    note_id = uid()
    now = now_iso()
    opinion_code = (row.data or {}).get('opinion_code') or ''
    note = {'id': note_id, 'text': text, 'created': now, 'operator': operator,
            'opinion_id': row.id, 'opinion_code': opinion_code, 'scope': 'reference'}
    rejection = rejection_record(text, operator, scope='reference', asset_id=asset_id,
                                 media_key=media_key, version=version,
                                 keyframe_id=target.get('keyframe_id') or '')
    rejection.update({'opinion_id': row.id, 'opinion_code': opinion_code,
                      'request_id': target.get('request_id') or '',
                      'image_no': target.get('image_no') or '',
                      'reference_asset_id': asset_id,
                      'reference_scope': target.get('reference_scope') or 'shared'})
    rejection['at'] = now
    notes.append(note)
    rejections.append(rejection)
    entry.update({'status': 'changes_requested', 'notes': notes, 'rejections': rejections,
                  'rework_status': '待返修', 'rejected_at': now, 'rejected_by': operator,
                  'scope': 'reference', 'opinion_id': row.id})
    feedback[media_key] = entry
    data['image_feedback'] = feedback
    sc.drama.db.change(asset, data)
    review = {
        'type': 'reference', 'status': 'changes_requested',
        'keyframe_id': target.get('keyframe_id') or '',
        'segment_id': target.get('segment_id') or '',
        'reference_asset_id': asset_id,
        'reference_media_key': media_key,
        'reference_version': version,
        'reference_scope': target.get('reference_scope') or 'shared',
        'request_id': target.get('request_id') or '',
        'image_no': target.get('image_no') or '',
        'note_id': note_id, 'note': note, 'rejection': rejection,
        'operator': operator, 'at': now,
        'opinion_id': row.id, 'opinion_code': opinion_code,
        'direct_feedback': True,
    }
    _link_opinion_review(sc.drama, db, row, review)
    return review


def _submit_reject(drama, db, sc, row, ctx, resolved, text, operator):
    """按目标类型联动已有返修：关键帧/参考图均有成品时才进入待返修。"""
    target = resolved['canonical']
    reject_context = resolved.get('reject_context') or {}
    target_type = (row.data or {}).get('target_type')
    code = (row.data or {}).get('opinion_code') or ''
    if target_type == 'keyframe':
        payload = {
            'keyframe_id': target['keyframe_id'],
            'status': 'changes_requested',
            'note': text,
            'operator': operator,
            'opinion_id': row.id,
            'opinion_code': code,
        }
        if target.get('request_id'):
            payload['request_id'] = target['request_id']
        if target.get('image_no'):
            payload['image_no'] = target['image_no']
        return drama.review_keyframe(db, target['segment_ids'][0], payload, user_review=True)
    # 参考图：有当前关键帧上下文时走既有参考图打回路径，保留“只改本镜/修改共享来源”的语义。
    keyframe_id = reject_context.get('keyframe_id') or ''
    segment_id = reject_context.get('segment_id') or ''
    if keyframe_id and ctx is not None and keyframe_id in ctx.frame_by_id:
        payload = {
            'keyframe_id': keyframe_id,
            'reference_id': target['reference_asset_id'],
            'status': 'changes_requested',
            'note': text,
            'operator': operator,
            'opinion_id': row.id,
            'opinion_code': code,
            'reference_scope': target.get('reference_scope') or 'shot',
        }
        if target.get('request_id'):
            payload['request_id'] = target['request_id']
        if target.get('image_no'):
            payload['image_no'] = target['image_no']
        return drama.review_keyframe(db, segment_id or (ctx.frame_by_id[keyframe_id].get('segment_id') or ''),
                                     payload, user_review=True)
    return _reject_reference_direct(sc, db, ctx, row, {**target, **reject_context}, text, operator)


def create_opinion(drama, db, payload, *, short_ids=None):
    """保存一条意见；可选在同一事务内把关键帧/参考图打成待返修。

    返回包含 `_expected` 的内部结果，由 submit_opinion 提交后回读核对时使用。
    纯意见（reject=false）只写意见行；打回也先写意见行，再联动既有返修记录，
    任何一步失败整笔回滚，不留半条意见或空关键帧。
    """
    payload = dict(payload or {})
    target_type = _txt(payload.get('target_type'), 'target_type', required=True).lower()
    if target_type not in TARGET_TYPES:
        raise DramaError('INVALID_ARGUMENT', 'target_type 只能是 shot、request、plan、keyframe 或 reference',
                         400, field='target_type', allowed_values=list(TARGET_TYPES))
    project_id = _resolve_code(short_ids, db, payload.get('project_id'), 'project', 'project_id')
    episode_id = _resolve_code(short_ids, db, payload.get('episode_id'), 'episode', 'episode_id')
    project_id = _txt(project_id, 'project_id', required=True)
    episode_id = _txt(episode_id, 'episode_id', required=True)
    project, episode = _scope_error(db, episode_id, project_id)

    raw_target = payload.get('target') if isinstance(payload.get('target'), dict) else {}
    raw_target = dict(raw_target)
    # 平铺字段兼容：旧调用/插件可直接把 shot、request_id 等放在顶层。
    for field in TARGET_FIELDS[target_type]:
        if raw_target.get(field) in (None, '', []) and payload.get(field) not in (None, '', []):
            raw_target[field] = payload.get(field)
    text = _txt(payload.get('text'), 'text', required=True, limit=MAX_TEXT)
    operator = _txt(payload.get('operator') or payload.get('submitted_by'), 'operator',
                    default='用户', limit=80)
    reject = _boolv(payload.get('reject'))
    if reject and target_type not in REJECTABLE_TYPES:
        raise DramaError('INVALID_ARGUMENT',
                         f'{TARGET_TYPE_LABELS[target_type]}意见不能直接打回；只有关键帧和参考图已有成品时可选择打回',
                         400, field='reject', allowed_values=list(REJECTABLE_TYPES))
    base_revision = payload.get('base_revision')
    if base_revision in (None, '') and raw_target.get('revision') is not None:
        base_revision = raw_target.get('revision')
    if base_revision in (None, ''):
        base_revision = None
    else:
        base_revision = _intv(base_revision, 'base_revision', minimum=1)
    client_request_id = _txt(payload.get('client_request_id'), 'client_request_id',
                             limit=MAX_CLIENT_REQUEST_ID)
    fingerprint = _fingerprint(_normalize_spec(project_id, episode_id, target_type,
                                               raw_target, payload, text, reject,
                                               base_revision, operator))
    ctx = _EpisodeContext(drama, db, episode)
    # 幂等优先于目标校验：重复提交/丢失响应后的重试，即使目标随后变化也返回原记录。
    if client_request_id:
        existing = _find_existing_by_client(db, project.id, client_request_id)
        if existing is not None:
            stored = (existing.data or {}).get('fingerprint')
            if stored != fingerprint:
                _idempotency_conflict(existing, client_request_id)
            sc = _Scope(drama, db, project, [episode], scope_episode_id=episode.id)
            return _replay_result(sc, existing, reused=True, deduplicated=True, created=False)
    resolved = _resolve_target(
        _Scope(drama, db, project, [episode], scope_episode_id=episode.id),
        ctx, project, episode, target_type, raw_target, payload, base_revision)
    if reject:
        # 打回必须有可用的当前目标（已有成品）；上面已经按目标类型核对了当前版本。
        if target_type == 'keyframe':
            image = resolved['snapshot']['keyframe'].get('image') or {}
            if not (image.get('asset_id') and image.get('media_key')):
                _target_error('TARGET_CONFLICT',
                              '关键帧当前还没有成品图片，不能直接打回；可以先保存意见，待有图后再处理',
                              'target.keyframe_id', current=resolved['snapshot']['keyframe'])
        else:
            reference = resolved['snapshot']['reference']
            if not reference.get('is_current') and reference.get('keyframe_id'):
                image = ((resolved['snapshot'].get('keyframe') or {}).get('image') or {})
                # 当前上下文版本以素材文件为准；上下文引用旧文件时已在上方冲突。
                if not reference.get('media_key'):
                    raise DramaError('TARGET_CONFLICT', '参考图当前没有可用文件，不能打回', 409,
                                     field='target.reference_asset_id')
    code = _next_opinion_code(db)
    row_id = _opinion_row_id(project.id, client_request_id) if client_request_id else uid()
    now = now_iso()
    canonical = resolved['canonical']
    data = {
        'opinion_code': code,
        'target_type': target_type,
        'episode_id': episode.id,
        'project_id': project.id,
        'text': text,
        'operator': operator,
        'submitted_by': operator,
        'submitted_at': now,
        'created_at': now,
        'client_request_id': client_request_id,
        'base_revision': resolved['base_revision'],
        'base': resolved['base'],
        'target': canonical,
        'position': resolved['position'],
        'snapshot': resolved['snapshot'],
        'reject': reject,
        'state': 'open',
        'linked': {},
        'fingerprint': fingerprint,
        'origin': payload.get('origin') or 'rest',
    }
    created_row = None
    try:
        with db.begin_nested():
            created_row = drama.db.add(db, OPINION_KIND, data, status='active',
                                       parent=project.id, id=row_id)
    except IntegrityError:
        # 极少数并发重复提交：唯一行 id 兜底，按已有记录回放或报同编号不同内容。
        existing = _find_existing_by_client(db, project.id, client_request_id)
        if existing is None:
            raise
        if (existing.data or {}).get('fingerprint') != fingerprint:
            _idempotency_conflict(existing, client_request_id)
        sc = _Scope(drama, db, project, [episode], scope_episode_id=episode.id)
        return _replay_result(sc, existing, reused=True, deduplicated=True, created=False)
    row = created_row
    if reject:
        review = _submit_reject(drama, db, _Scope(drama, db, project, [episode],
                                                  scope_episode_id=episode.id),
                                row, ctx, resolved, text, operator)
        if isinstance(review, dict) and review.get('opinion_id') is None:
            review = {**review, 'opinion_id': row.id, 'opinion_code': code}
    sc = _Scope(drama, db, project, [episode], scope_episode_id=episode.id)
    item = _stored_item(sc, row)
    item['created'] = True
    item['reused'] = False
    item['deduplicated'] = False
    item['linked_review'] = _latest_review(row)
    item['readback'] = {'verified': False, 'opinion_id': row.id, 'opinion_code': code,
                        'pending': True}
    item['_expected'] = {'project_id': project.id, 'episode_id': episode.id,
                         'target': canonical, 'text': text,
                         'base_revision': resolved['base_revision']}
    return item


def verify_opinion(drama, db, ref, expected):
    """提交后按意见编号回读，核对项目/集、目标、基准修订与原文。"""
    row = _find_opinion(db, ref)
    if row is None:
        return {'verified': False, 'opinion_id': str(ref), 'opinion_code': '',
                'mismatches': ['opinion_missing'], 'target_matches': False,
                'text_matches': False, 'revision_matches': False}
    data = row.data or {}
    expected = expected or {}
    target_matches = _value_key(data.get('target') or {}) == _value_key(expected.get('target') or {})
    text_matches = (data.get('text') or '') == (expected.get('text') or '')
    revision_matches = data.get('base_revision') == expected.get('base_revision')
    project_matches = row.parent == expected.get('project_id')
    episode_matches = (data.get('episode_id') or '') == (expected.get('episode_id') or '')
    opinion_id_matches = (not expected.get('opinion_id')) or row.id == expected.get('opinion_id')
    mismatches = []
    if not target_matches:
        mismatches.append('target')
    if not text_matches:
        mismatches.append('text')
    if not revision_matches:
        mismatches.append('base_revision')
    if not project_matches:
        mismatches.append('project_id')
    if not episode_matches:
        mismatches.append('episode_id')
    if not opinion_id_matches:
        mismatches.append('opinion_id')
    return {
        'verified': not mismatches,
        'opinion_id': row.id,
        'opinion_code': data.get('opinion_code') or '',
        'project_matches': project_matches,
        'episode_matches': episode_matches,
        'target_matches': target_matches,
        'text_matches': text_matches,
        'revision_matches': revision_matches,
        'mismatches': mismatches,
        'submitted_at': data.get('submitted_at') or '',
        'base_revision': data.get('base_revision'),
        'target_type': data.get('target_type') or '',
    }


def submit_opinion(drama, service, payload, *, short_ids=None):
    """REST/MCP 共用的写入编排：串行保存、提交后回读，并区分保存失败与结果未确认。"""
    payload = dict(payload or {})
    lock = getattr(service, 'lock', None)
    try:
        with (lock if lock is not None else nullcontext()):
            with service.db.transaction() as db:
                result = create_opinion(drama, db, payload, short_ids=short_ids)
    except DramaError:
        raise
    except SQLAlchemyError as exc:
        raise DramaError(
            'OPINION_SAVE_FAILED',
            '意见保存失败，本次内容没有写入；请保留原文和请求编号后重试',
            503, field='text',
            extra={'committed': False, 'save_committed': False, 'retryable': True,
                   'reason_code': type(exc).__name__}) from exc
    expected = result.pop('_expected', None)
    opinion_ref = result.get('opinion_id') or ''
    code = result.get('opinion_code') or ''
    try:
        with service.db.transaction() as db:
            readback = verify_opinion(drama, db, opinion_ref, expected)
    except DramaError:
        readback = {'verified': False, 'opinion_id': opinion_ref, 'opinion_code': code,
                    'mismatches': ['readback_unavailable']}
    except Exception as exc:  # 回读本身失败时不能谎称保存失败：事务可能已经提交。
        readback = {'verified': False, 'opinion_id': opinion_ref, 'opinion_code': code,
                    'mismatches': ['readback_error'], 'error': type(exc).__name__}
    if not readback.get('verified'):
        created = bool(result.get('created'))
        raise DramaError(
            'OPINION_UNVERIFIED',
            f'意见可能已保存（编号 {code or opinion_ref}），但回读核对未确认'
            f'（未通过项：{"、".join(readback.get("mismatches") or ["未知"])}）；'
            '请先按意见编号或请求编号回读，再决定是否重试',
            503, field='opinion_code',
            extra={'committed': 'unknown' if created else True,
                   'retryable': created,
                   'opinion_id': opinion_ref,
                   'opinion_code': code,
                   'client_request_id': result.get('client_request_id') or '',
                   'readback': readback,
                   'reason_code': 'READBACK_UNVERIFIED'})
    result['readback'] = readback
    result.setdefault('linked_review', _latest_review_for_ref(drama, service, opinion_ref))
    return result


def _latest_review_for_ref(drama, service, opinion_ref):
    try:
        with service.db.transaction() as db:
            row = _find_opinion(db, opinion_ref)
            return _latest_review(row) if row is not None else None
    except Exception:
        return None


# --------------------------------------------------------------------------- 存储意见的实时状态与合并查询
def _plan_changed(current, snapshot):
    """规划条目是否发生变化：编号、需求对应或状态变化都提示用户复核，但不自动处理意见。"""
    snapshot = snapshot or {}
    if not snapshot:
        return False
    for field in ('plan_key', 'image_no', 'shot', 'frame', 'purpose', 'segment_ids',
                  'status', 'request_id'):
        if (current or {}).get(field) != snapshot.get(field):
            return True
    return False


def _live_state(sc, row):
    """按当前数据推导意见的处理状态、目标是否变化、实际采用版本与关联位置。只读。"""
    data = row.data or {}
    target_type = data.get('target_type') or ''
    target = data.get('target') or {}
    position = data.get('position') or {}
    snapshot = data.get('snapshot') or {}
    linked = data.get('linked') or {}
    reviews = _reviews(linked)
    latest_review = reviews[-1] if reviews else None
    stored_state = data.get('state') if data.get('state') in STATE_LABELS else 'open'
    review_rejections = [review.get('rejection') for review in reviews
                         if isinstance(review.get('rejection'), dict)]
    result = {
        'state': stored_state,
        'status_raw': '',
        'target_missing': False,
        'target_changed': False,
        'rolled_back': False,
        'missing_links': [],
        'current': None,
        'current_keyframe_id': '',
        'effective': None,
        'adopted_version': None,
        'user_seen_version': None,
        'rejection': latest_review.get('rejection') if latest_review else None,
        'rejections': review_rejections,
        'request_ids': [],
        'related_request_ids': [],
        'keyframe_id': target.get('keyframe_id') or '',
        'keyframe_ids': [],
        'reference_asset_id': target.get('reference_asset_id') or '',
        'reference_asset_ids': [],
        'reference_locations': [],
        'reference_source': None,
        'plan_key': target.get('plan_key') or '',
        'plan_keys': [],
        'image_nos': [],
        'segment_ids': list(position.get('segment_ids') or []),
        'all_segment_ids': list(position.get('segment_ids') or []),
        'shots': [position.get('shot')] if position.get('shot') else [],
        'frames': [position.get('frame')] if position.get('frame') is not None else [],
    }
    ctx = sc.context(data.get('episode_id'))
    episode_id = data.get('episode_id') or ''
    shot = position.get('shot') or ''
    number = position.get('frame') if position.get('frame') is not None else 1
    segment_id = position.get('segment_id') or ''

    # ---- 图片需求
    if target_type == 'request':
        request_id = target.get('request_id') or ''
        item = ctx.request_by_id.get(request_id) if ctx is not None else None
        snap_request = snapshot.get('request') or {}
        snap_image = snap_request.get('effective') or snap_request.get('actual')
        base = data.get('base_revision')
        result['user_seen_version'] = {
            'kind': 'request', 'request_id': request_id,
            'image_no': target.get('image_no') or '',
            'revision': base,
            'asset_id': (snap_image or {}).get('asset_id') or '',
            'media_key': (snap_image or {}).get('media_key') or '',
            'version': (snap_image or {}).get('version'),
        }
        result['request_ids'] = [request_id] if request_id else []
        result['related_request_ids'] = [request_id] if request_id else []
        result['image_nos'] = [target.get('image_no') or ''] if target.get('image_no') else []
        result['frames'] = [number] if position.get('frame') is not None else []
        result['status_raw'] = 'open'
        if item is None:
            result['target_missing'] = True
            result['missing_links'].append(
                '图片需求已不存在或不属于当前集；按提交时的图位、修订与快照保留意见，不自动改挂到其他需求')
            result['state'] = stored_state if stored_state else 'open'
            return result
        current_image = _item_image(item)
        current_frame = ctx.current_keyframe_for_request(item)
        current_revision = item.get('revision')
        changed_image = not _same_image(current_image, snap_image)
        result['target_changed'] = bool((base is not None and current_revision != base) or changed_image)
        result['current'] = {
            'request_id': item.get('request_id'),
            'revision': current_revision,
            'image_no': item.get('image_no') or '',
            'shot': item.get('shot') or '',
            'frame': item.get('frame'),
            'segment_ids': list(item.get('segment_ids') or []),
            'status': item.get('status') or '',
            'status_label': item.get('status_label') or '',
            'effective': item.get('effective'),
            'actual': item.get('actual'),
            'rejection': item.get('rejection'),
            'current_keyframe_id': (current_frame or {}).get('id') or '',
        }
        result['effective'] = item.get('effective')
        result['adopted_version'] = _image_version(current_image)
        result['current_keyframe_id'] = (current_frame or {}).get('id') or ''
        result['keyframe_ids'] = [result['current_keyframe_id']] if result['current_keyframe_id'] else []
        result['state'] = 'open'
        result['status_raw'] = item.get('status') or 'open'
        return result

    # ---- 规划占位
    if target_type == 'plan':
        plan_key = target.get('plan_key') or ''
        info = ctx.plan_info() if ctx is not None else {'document_id': '', 'revision': None,
                                                       'items': []}
        items = info.get('items') or []
        current_item = next((entry for entry in items if entry.get('plan_key') == plan_key), None)
        base = data.get('base_revision')
        snap_plan = snapshot.get('plan') or {}
        result['user_seen_version'] = {
            'kind': 'plan',
            'plan_document_id': snap_plan.get('document_id') or target.get('plan_document_id') or '',
            'revision': snap_plan.get('revision') if snap_plan.get('revision') is not None else base,
            'plan_key': plan_key,
            'image_no': target.get('image_no') or '',
            'shot': target.get('shot') or '',
            'frame': target.get('frame'),
        }
        result['plan_keys'] = [plan_key] + (
            [current_item['plan_key']] if current_item and current_item.get('plan_key') != plan_key
            else [])
        result['image_nos'] = [target.get('image_no') or ''] if target.get('image_no') else []
        result['frames'] = [number] if position.get('frame') is not None else []
        current_keyframe = ctx.current_frame_at.get(
            (segment_id, shot, number)) if ctx is not None else None
        result['keyframe_ids'] = [current_keyframe.get('id')] if current_keyframe else []
        result['status_raw'] = 'open'
        if current_item is not None and current_item.get('request_id'):
            result['request_ids'] = [current_item['request_id']]
            result['related_request_ids'] = [current_item['request_id']]
            if current_item.get('image_no'):
                result['image_nos'].append(current_item['image_no'])
        result['target_missing'] = not info.get('document_id') or current_item is None
        result['target_changed'] = bool(
            info.get('document_id')
            and (info.get('revision') != base or current_item is None
                 or _plan_changed(current_item, snap_plan.get('plan_item'))))
        result['current'] = {
            'plan_document_id': info.get('document_id') or '',
            'plan_revision': info.get('revision'),
            'plan_key': plan_key,
            'found': current_item is not None,
            'item': _plan_item_snapshot(current_item) if current_item is not None else None,
            'plan_keys': [entry.get('plan_key') for entry in items],
            'items': [_plan_item_snapshot(entry) for entry in items[:20]],
        }
        result['adopted_version'] = {
            'kind': 'plan',
            'plan_document_id': info.get('document_id') or '',
            'revision': info.get('revision'),
            'plan_key': current_item.get('plan_key') if current_item is not None else '',
            'image_no': (current_item or {}).get('image_no') or '',
            'request_id': (current_item or {}).get('request_id') or '',
        }
        result['state'] = 'open'
        if result['target_missing']:
            result['missing_links'].append(
                '当前已采用的素材规划表已变化或该规划条目已不存在；按提交时的规划条目与修订保留意见')
        return result

    # ---- 仅镜头
    if target_type == 'shot':
        stored_segments = list(position.get('segment_ids') or [])
        still = [sid for sid in stored_segments
                 if ctx is not None and sid in ctx.segments_by_id
                 and shot in ctx.shots_in_segment(sid)]
        current_frames = [frame for frame in (ctx.frames if ctx is not None else [])
                          if frame.get('current') and frame.get('segment_id') in still
                          and frame.get('shot') == shot]
        current_requests = [item for item in (ctx.requests if ctx is not None else [])
                            if item.get('shot') == shot
                            and any(sid in still for sid in (item.get('segment_ids') or []))]
        current_kf_ids = [frame.get('id') for frame in current_frames]
        current_req_ids = [item['request_id'] for item in current_requests]
        plan_keys = sc.plan_keys_for(ctx, shot=shot, segment_id=(still[0] if still else '')) if still else []
        snap_shot = snapshot if isinstance(snapshot.get('segments'), list) else (
            snapshot.get('shot') if isinstance(snapshot.get('shot'), dict) else {})
        snap_kf_ids = []
        snap_req_ids = []
        for segment in snap_shot.get('segments') or []:
            snap_kf_ids.extend(segment.get('keyframe_ids') or [])
            snap_req_ids.extend(segment.get('request_ids') or [])
        result['user_seen_version'] = {
            'kind': 'shot', 'shot': shot, 'segment_ids': stored_segments,
            'keyframe_ids': snap_kf_ids, 'request_ids': snap_req_ids,
        }
        result['target_missing'] = not still
        result['target_changed'] = bool(
            still != stored_segments or current_kf_ids != snap_kf_ids
            or current_req_ids != snap_req_ids)
        result['current'] = {
            'shot': shot,
            'segment_ids': still,
            'keyframe_ids': current_kf_ids,
            'request_ids': current_req_ids,
            'plan_keys': plan_keys,
            'same_name_elsewhere': [{'segment_id': segment.id,
                                     'segment_no': (segment.data or {}).get('no')}
                                    for segment in (ctx.segments if ctx is not None else [])
                                    if segment.id not in still and shot in ctx.shots_in_segment(segment.id)],
        }
        result['related_request_ids'] = current_req_ids
        result['image_nos'] = [item.get('image_no') for item in current_requests
                               if item.get('image_no')]
        result['keyframe_ids'] = []
        result['plan_keys'] = plan_keys
        result['adopted_version'] = {
            'kind': 'shot', 'shot': shot,
            'keyframe_ids': current_kf_ids, 'request_ids': current_req_ids,
            'keyframes': [{'keyframe_id': frame.get('id'), 'image': frame.get('image'),
                           'status': frame.get('status')} for frame in current_frames],
        }
        result['state'] = 'open'
        result['status_raw'] = 'open'
        if result['target_missing']:
            result['missing_links'].append(
                '镜头已不在提交时的生成段中；即使其他段出现同名镜头，也不自动绑定，按提交时的段与镜头保留意见')
        return result

    # ---- 参考图
    if target_type == 'reference':
        asset_id = target.get('reference_asset_id') or ''
        seen_media_key = target.get('reference_media_key') or ''
        seen_version = target.get('reference_version')
        locations = sc.reference_locations(asset_id, seen_media_key, seen_version)
        source = sc.reference_source(asset_id, seen_media_key, seen_version)
        asset = sc.assets.get(asset_id)
        result['reference_asset_id'] = asset_id
        result['reference_asset_ids'] = [asset_id] if asset_id else []
        result['reference_locations'] = locations
        result['reference_source'] = source
        related_requests = []
        for loc in locations:
            if loc.get('request_id') and loc['request_id'] not in related_requests:
                related_requests.append(loc['request_id'])
        context_request_id = target.get('request_id') or ''
        if context_request_id and context_request_id not in related_requests:
            related_requests.append(context_request_id)
        result['related_request_ids'] = related_requests
        result['request_ids'] = [context_request_id] if context_request_id else []
        keyframe_ids = []
        for loc in locations:
            if loc.get('keyframe_id') and loc['keyframe_id'] not in keyframe_ids:
                keyframe_ids.append(loc['keyframe_id'])
        if target.get('keyframe_id') and target['keyframe_id'] not in keyframe_ids:
            keyframe_ids.insert(0, target['keyframe_id'])
        result['keyframe_ids'] = keyframe_ids
        result['keyframe_id'] = target.get('keyframe_id') or ''
        image_nos = []
        for loc in locations:
            if loc.get('image_no') and loc['image_no'] not in image_nos:
                image_nos.append(loc['image_no'])
        if target.get('image_no') and target['image_no'] not in image_nos:
            image_nos.insert(0, target['image_no'])
        result['image_nos'] = image_nos
        shots = []
        frames = []
        all_segments = list(position.get('segment_ids') or [])
        for loc in locations:
            if loc.get('shot') and loc['shot'] not in shots:
                shots.append(loc['shot'])
            frame_no = loc.get('frame')
            if frame_no is not None and frame_no not in frames:
                frames.append(frame_no)
            for sid in loc.get('segment_ids') or []:
                if sid and sid not in all_segments:
                    all_segments.append(sid)
        result['shots'] = shots
        result['frames'] = frames
        result['all_segment_ids'] = all_segments
        result['user_seen_version'] = {
            'kind': 'reference', 'asset_id': asset_id,
            'name': target.get('reference_name') or source.get('name') or '',
            'media_key': seen_media_key,
            'version': seen_version,
            'scope': target.get('reference_scope') or '',
            'purpose': target.get('reference_purpose') or '',
        }
        if asset is None:
            result['target_missing'] = True
            result['missing_links'].append(
                '参考素材已不存在或已移除；按提交时的素材版本与引用位置保留意见，不自动改挂到同名素材')
            result['state'] = stored_state if latest_review else 'open'
            result['status_raw'] = result['state']
            return result
        current_media_key = (asset.data or {}).get('media_key') or ''
        current_version = asset.version
        feedback = ((asset.data or {}).get('image_feedback') or {}).get(seen_media_key) or {}
        feedback_status = feedback.get('status') or ''
        context_frame = ctx.frame_by_id.get(target.get('keyframe_id')) if (
            ctx is not None and target.get('keyframe_id')) else None
        context_current = bool(context_frame and context_frame.get('current'))
        # 参考图写回反馈也会升高素材版本；判断“是否还是提交时看到的图”以文件标识为准，
        # 只在没有文件标识时才退回比较版本。版本差异另行给出，不把反馈写入误报成换图。
        media_key_changed = bool(seen_media_key and seen_media_key != current_media_key)
        version_changed = bool(seen_version is not None and current_version != seen_version)
        result['target_changed'] = bool(
            media_key_changed or (not seen_media_key and version_changed))
        result['current'] = {
            'asset_id': asset_id,
            'name': (asset.data or {}).get('name') or '',
            'version': current_version,
            'media_key': current_media_key,
            'is_current': not result['target_changed'],
            'version_changed': version_changed,
            'media_key_changed': media_key_changed,
            'feedback_status': feedback_status,
            'feedback_rework_status': feedback.get('rework_status') or '',
            'context_keyframe_id': target.get('keyframe_id') or '',
            'context_keyframe_current': context_current if target.get('keyframe_id') else None,
            'context': {
                'type': 'keyframe' if target.get('keyframe_id') else (
                    'request' if target.get('request_id') else 'shared'),
                'keyframe_id': target.get('keyframe_id') or '',
                'request_id': target.get('request_id') or '',
                'segment_id': segment_id,
                'shot': shot,
                'frame': position.get('frame'),
                'image_no': target.get('image_no') or '',
            },
        }
        result['adopted_version'] = {
            'asset_id': asset_id,
            'name': (asset.data or {}).get('name') or '',
            'media_key': current_media_key,
            'version': current_version,
        }
        if target.get('keyframe_id') and not context_current:
            result['missing_links'].append(
                '提交时所在的关键帧已换版或移除；参考意见按参考文件版本和全部引用位置保留')
        if latest_review is not None:
            rejection = latest_review.get('rejection') or {}
            if seen_media_key and seen_media_key != current_media_key:
                result['state'] = 'resolved'
                result['rolled_back'] = True
            elif feedback_status in REWORK_STATES:
                result['state'] = 'rework'
            elif feedback_status == 'confirmed':
                result['state'] = 'resolved'
            elif _matches_effective(rejection, {'asset_id': asset_id,
                                                'media_key': current_media_key}) and (
                    not seen_media_key or seen_media_key == current_media_key):
                result['state'] = 'rework'
            else:
                result['state'] = 'resolved'
                result['rolled_back'] = bool(rejection)
            result['status_raw'] = feedback_status or ('changes_requested' if result['state'] == 'rework'
                                                      else result['state'])
            if rejection:
                result['rejection'] = rejection
        else:
            result['state'] = 'open'
            result['status_raw'] = feedback_status or 'open'
        return result

    # ---- 关键帧
    keyframe_id = target.get('keyframe_id') or ''
    frame = ctx.frame_by_id.get(keyframe_id) if ctx is not None else None
    current_at = ctx.current_frame_at.get((segment_id, shot, number)) if ctx is not None else None
    image = (frame or {}).get('image') or {}
    snap_kf = snapshot.get('keyframe') or {}
    snap_image = snap_kf.get('image') or {}
    result['user_seen_version'] = {
        'kind': 'keyframe', 'keyframe_id': keyframe_id,
        'asset_id': snap_image.get('asset_id') or '',
        'media_key': snap_image.get('media_key') or '',
        'version': snap_image.get('asset_version'),
        'request_id': target.get('request_id') or '',
        'image_no': target.get('image_no') or '',
        'request_revision': target.get('request_revision'),
    }
    result['image_nos'] = [target.get('image_no') or ''] if target.get('image_no') else []
    result['frames'] = [number] if position.get('frame') is not None else []
    result['current_keyframe_id'] = (current_at or {}).get('id') or ''
    result['current'] = {
        'keyframe_id': (current_at or {}).get('id') or '',
        'current': bool(current_at),
        'status': (current_at or {}).get('status') or '',
        'image': (current_at or {}).get('image'),
        'segment_id': segment_id, 'shot': shot, 'frame': number,
        'request_ids': [], 'request_id': '', 'image_no': '',
    }
    if frame is None:
        result['target_missing'] = True
        result['missing_links'].append(
            '关键帧已不在当前分镜中（可能已删除或所在段已移除）；按提交时的关键帧编号与快照保留意见')
        result['state'] = stored_state if latest_review else 'open'
        result['status_raw'] = result['state']
        result['adopted_version'] = _image_version((current_at or {}).get('image'))
        return result
    frame_current = bool(frame.get('current'))
    frame_segment = frame.get('segment_id') or segment_id
    live_requests = ctx.requests_at_position(frame_segment, shot, number)
    exact_requests = [item for item in live_requests
                      if _request_matches_image(item, image,
                                                ctx.request_rows.get(item['request_id']))]
    live_request = None
    if target.get('request_id'):
        live_request = next((item for item in live_requests
                             if item['request_id'] == target['request_id']), None)
    elif len(exact_requests) == 1:
        live_request = exact_requests[0]
    elif len(live_requests) == 1:
        live_request = live_requests[0]
    result['related_request_ids'] = [item['request_id'] for item in live_requests]
    result['request_ids'] = [target.get('request_id')] if target.get('request_id') else []
    result['target_changed'] = bool(not frame_current or not _same_image(image, snap_image))
    result['current'] = {
        'keyframe_id': frame.get('id'),
        'current': frame_current,
        'status': frame.get('status') or '',
        'image': image,
        'segment_id': frame_segment,
        'shot': shot,
        'frame': number,
        'request_ids': [item['request_id'] for item in live_requests],
        'request_id': (live_request or {}).get('request_id') or '',
        'image_no': (live_request or {}).get('image_no') or '',
        'request_revision': (live_request or {}).get('revision'),
        'candidates': [{'request_id': item['request_id'],
                        'image_no': item.get('image_no') or '',
                        'revision': item.get('revision'),
                        'image': _item_image(item)} for item in live_requests],
        'current_keyframe_id': (current_at or {}).get('id') or '',
    }
    adopted_frame = current_at or frame
    result['adopted_version'] = _image_version(adopted_frame.get('image')) or _image_version(image)
    result['effective'] = (frame.get('effective') or (live_request or {}).get('effective')
                           or (current_at or {}).get('effective'))
    result['keyframe_id'] = frame.get('id') or keyframe_id
    result['keyframe_ids'] = [frame.get('id') or keyframe_id]
    if current_at is not None and current_at.get('id') and current_at.get('id') != frame.get('id'):
        result['keyframe_ids'].append(current_at.get('id'))
    if latest_review is not None and latest_review.get('type') == 'keyframe':
        rejection = latest_review.get('rejection') or {}
        if not frame_current:
            result['state'] = 'resolved'
            result['rolled_back'] = True
        elif frame.get('status') in REWORK_STATES:
            result['state'] = 'rework'
        elif frame.get('status') == 'confirmed':
            result['state'] = 'resolved'
        elif _matches_effective(rejection, image):
            result['state'] = 'rework'
        else:
            result['state'] = 'resolved'
            result['rolled_back'] = True
        result['status_raw'] = frame.get('status') or ''
        if rejection:
            result['rejection'] = rejection
    else:
        result['state'] = 'open'
        result['status_raw'] = frame.get('status') or 'open'
    return result


def _stored_notes(data, reviews):
    notes = []
    for review in reviews:
        note = review.get('note')
        if isinstance(note, dict) and note.get('text'):
            notes.append({'id': note.get('id') or '',
                          'text': note.get('text') or '',
                          'created': note.get('created') or review.get('at') or '',
                          'operator': note.get('operator') or '',
                          'opinion_id': data.get('opinion_id') or '',
                          'opinion_code': data.get('opinion_code') or ''})
    if not notes:
        notes.append({'id': '', 'text': data.get('text') or '',
                      'created': data.get('submitted_at') or '',
                      'operator': data.get('submitted_by') or '',
                      'opinion_id': data.get('opinion_id') or '',
                      'opinion_code': data.get('opinion_code') or ''})
    return notes


def _stored_history_entry(data, position):
    target_type = data.get('target_type') or ''
    episode_id = data.get('episode_id') or ''
    target = data.get('target') or {}
    if target_type == 'keyframe':
        return {'tool': 'query_drama', 'action': 'list', 'resource': 'keyframe',
                'episode_id': episode_id, 'pending_only': False}
    if target_type == 'request':
        return {'tool': 'query_drama', 'action': 'list', 'resource': 'asset_request',
                'episode_id': episode_id, 'pending_only': False}
    if target_type == 'reference':
        return {'tool': 'query_drama', 'action': 'list', 'resource': 'asset',
                'episode_id': episode_id, 'asset_id': target.get('reference_asset_id') or ''}
    if target_type == 'plan':
        return {'tool': 'query_drama', 'action': 'list', 'resource': 'image_plan',
                'episode_id': episode_id, 'plan_key': target.get('plan_key') or ''}
    return {'tool': 'query_drama', 'action': 'list', 'resource': 'segment',
            'episode_id': episode_id, 'segment_id': position.get('segment_id') or '',
            'shot': target.get('shot') or ''}


def _stored_item(sc, row):
    """把一条已存意见组装成兼容旧字段的查询项：旧字段保留，新字段另加。"""
    data = row.data or {}
    data.setdefault('opinion_id', row.id)
    target = data.get('target') or {}
    position = data.get('position') or {}
    snapshot = data.get('snapshot') or {}
    linked = data.get('linked') or {}
    reviews = _reviews(linked)
    live = _live_state(sc, row)
    state = live.get('state') if live.get('state') in STATE_LABELS else 'open'
    status = STATE_LABELS.get(state, state)
    opinion_code = data.get('opinion_code') or ''
    rejection = live.get('rejection')
    rejections = list(live.get('rejections') or [])
    if rejection is not None and not rejections:
        rejections = [rejection]
    target_type = data.get('target_type') or ''
    episode_id = data.get('episode_id') or ''
    segment_ids = list(position.get('segment_ids') or [])
    target_episode = sc.context(episode_id)
    image_nos = live.get('image_nos') or []
    if target_type == 'keyframe' and target.get('image_no') and target['image_no'] not in image_nos:
        image_nos.append(target['image_no'])
    if target_type == 'request' and target.get('image_no') and target['image_no'] not in image_nos:
        image_nos.append(target['image_no'])
    item = {
        'opinion_id': row.id,
        'opinion_code': opinion_code,
        'code': opinion_code,
        'repair_id': row.id,
        'id': row.id,
        'source': 'opinion',
        'sources': ['opinion'],
        'legacy': False,
        'project_id': row.parent,
        'episode_id': episode_id,
        'target_type': target_type,
        'target_type_label': TARGET_TYPE_LABELS.get(target_type, target_type),
        'target': target,
        'position': position,
        'text': data.get('text') or '',
        'original_text': data.get('text') or '',
        'base_revision': data.get('base_revision'),
        'base': data.get('base') or {},
        'snapshot': snapshot,
        'status': status,
        'status_label': status,
        'state': state,
        'status_code': state,
        'status_raw': live.get('status_raw') or state,
        'rework_status': '待返修' if state == 'rework' else '',
        'reject': bool(data.get('reject')),
        'submitted_at': data.get('submitted_at') or '',
        'submitted_by': data.get('submitted_by') or data.get('operator') or '',
        'operator': data.get('operator') or data.get('submitted_by') or '',
        'created_at': data.get('created_at') or data.get('submitted_at') or '',
        'updated_at': '',
        'client_request_id': data.get('client_request_id') or '',
        'linked': linked,
        'linked_review': _latest_review(row),
        'linked_request_id': data.get('linked_request_id') or '',
        'segment_id': position.get('segment_id') or '',
        'segment_ids': segment_ids,
        'all_segment_ids': live.get('all_segment_ids') or segment_ids,
        'segment_no': position.get('segment_no'),
        'scene_id': position.get('scene_id') or '',
        'shot': position.get('shot') or '',
        'frame': position.get('frame'),
        'request_id': target.get('request_id') or position.get('request_id') or '',
        'image_no': target.get('image_no') or position.get('image_no') or '',
        'keyframe_id': live.get('keyframe_id') or target.get('keyframe_id') or '',
        'keyframe_ids': live.get('keyframe_ids') or [],
        'reference_asset_id': live.get('reference_asset_id') or '',
        'reference_asset_ids': live.get('reference_asset_ids') or [],
        'reference_scope': target.get('reference_scope') or '',
        'reference_purpose': target.get('reference_purpose') or '',
        'reference_source': live.get('reference_source'),
        'reference_locations': live.get('reference_locations') or [],
        'plan_key': target.get('plan_key') or '',
        'plan_keys': live.get('plan_keys') or ([target.get('plan_key')] if target.get('plan_key') else []),
        'request_ids': live.get('request_ids') or [],
        'related_request_ids': live.get('related_request_ids') or [],
        'image_nos': image_nos,
        'shots': live.get('shots') or ([position.get('shot')] if position.get('shot') else []),
        'frames': live.get('frames') or ([position.get('frame')] if position.get('frame') is not None else []),
        'user_seen_version': live.get('user_seen_version'),
        'adopted_version': live.get('adopted_version'),
        'effective': live.get('effective'),
        'effective_source': (live.get('effective') or {}).get('source') if isinstance(live.get('effective'), dict) else '',
        'current': live.get('current'),
        'target_missing': bool(live.get('target_missing')),
        'target_changed': bool(live.get('target_changed')),
        'rolled_back': bool(live.get('rolled_back')),
        'missing_links': list(live.get('missing_links') or []),
        'rejection': rejection,
        'rejections': rejections,
        'rejected_at': (rejection or {}).get('at') or '',
        'rejected_by': (rejection or {}).get('operator') or '',
        'rejection_reason': (rejection or {}).get('reason') or '',
        'notes': _stored_notes(data, reviews),
        'history_executor': [],
        'history_executor_note': '',
        'history_entry': _stored_history_entry(data, position),
        'strict_request': target_type == 'keyframe',
        'request_candidates': target.get('request_candidates') or [],
        'request_link': target.get('request_link') or '',
    }
    if target_type == 'reference':
        source = live.get('reference_source') or {}
        item['reference_assets'] = [{
            'asset_id': live.get('reference_asset_id') or '',
            'name': source.get('name') or target.get('reference_name') or '',
            'media_key': target.get('reference_media_key') or '',
            'version': target.get('reference_version'),
            'purpose': target.get('reference_purpose') or '',
            'scope': target.get('reference_scope') or '',
            'user_seen_version': live.get('user_seen_version'),
            'current_version': source.get('current_version'),
            'current_media_key': source.get('current_media_key'),
            'is_current': source.get('is_current'),
            'reference_source': source,
            'reference_locations': live.get('reference_locations') or [],
            'notes': item['notes'],
            'rejections': rejections,
        }]
    if target_episode is not None:
        item['episode_no'] = target_episode.episode_no
    return item


# --------------------------------------------------------------------------- 筛选与查询范围
def _status_tokens(value):
    if value is None:
        return []
    if isinstance(value, str):
        raw = value.replace('，', ',').split(',')
    elif isinstance(value, (list, tuple)):
        raw = [str(part) for part in value]
    else:
        raw = [str(value)]
    return [part.strip() for part in raw if str(part).strip()]


def _status_match(item, tokens):
    if not tokens:
        return True
    state = item.get('state') or ''
    raw = item.get('status_raw') or ''
    label = item.get('status') or ''
    for token in tokens:
        alias = _STATUS_ALIASES.get(token) or _STATUS_ALIASES.get(token.lower())
        if alias == 'all':
            return True
        if alias == 'open':
            if state in ('open', 'rework'):
                return True
        elif alias == 'rework':
            if state == 'rework':
                return True
        elif alias == 'resolved':
            if state == 'resolved':
                return True
        elif raw == token or label == token:
            return True
    return False


def _item_matches_request(item, wanted):
    if wanted in (item.get('request_ids') or []):
        return True
    if item.get('strict_request'):
        return wanted == (item.get('request_id') or '')
    return (wanted == (item.get('request_id') or '')
            or wanted in (item.get('related_request_ids') or []))


def _item_matches_keyframe(item, wanted):
    return wanted == (item.get('keyframe_id') or '') or wanted in (item.get('keyframe_ids') or [])


def _item_matches_reference(item, wanted):
    return wanted == (item.get('reference_asset_id') or '') or wanted in (
        item.get('reference_asset_ids') or [])


def _filter_item(item, filters):
    if filters.get('target_type') and item.get('target_type') != filters['target_type']:
        return False
    if filters.get('status_tokens') and not _status_match(item, filters['status_tokens']):
        return False
    if filters.get('opinion_ref'):
        ref = filters['opinion_ref']
        if ref not in (item.get('opinion_id'), item.get('opinion_code'),
                       item.get('repair_id')):
            return False
    if filters.get('client_request_id'):
        if (item.get('client_request_id') or '') != filters['client_request_id']:
            return False
    if filters.get('request_id') and not _item_matches_request(item, filters['request_id']):
        return False
    if filters.get('image_no'):
        wanted = filters['image_no']
        if wanted != (item.get('image_no') or '') and wanted not in (item.get('image_nos') or []):
            return False
    if filters.get('segment_id'):
        wanted = filters['segment_id']
        segments = item.get('all_segment_ids') or item.get('segment_ids') or []
        if wanted != (item.get('segment_id') or '') and wanted not in segments:
            return False
    if filters.get('shot'):
        wanted = filters['shot']
        if wanted != (item.get('shot') or '') and wanted not in (item.get('shots') or []):
            return False
    if filters.get('frame') is not None:
        wanted = filters['frame']
        frames = item.get('frames') or []
        if wanted != item.get('frame') and wanted not in frames:
            return False
    if filters.get('keyframe_id') and not _item_matches_keyframe(item, filters['keyframe_id']):
        return False
    if filters.get('reference_asset_id') and not _item_matches_reference(
            item, filters['reference_asset_id']):
        return False
    if filters.get('plan_key'):
        wanted = filters['plan_key']
        keys = item.get('plan_keys') or ([item.get('plan_key')] if item.get('plan_key') else [])
        if wanted != (item.get('plan_key') or '') and wanted not in keys:
            return False
    return True


def _query_filters(payload, *, short_ids=None, db=None):
    target_type = _txt(payload.get('target_type'), 'target_type').lower()
    if target_type and target_type not in TARGET_TYPES:
        raise DramaError('INVALID_ARGUMENT', 'target_type 只能是 shot、request、plan、keyframe 或 reference',
                         400, field='target_type', allowed_values=list(TARGET_TYPES))
    frame_value = payload.get('frame')
    frame = None if frame_value in (None, '') else _intv(frame_value, 'frame', minimum=1)
    limit_value = payload.get('limit')
    limit = DEFAULT_LIMIT if limit_value in (None, '') else _intv(limit_value, 'limit', minimum=1)
    limit = min(limit, MAX_LIMIT)
    offset_value = payload.get('offset')
    offset = 0 if offset_value in (None, '') else _intv(offset_value, 'offset', minimum=0)
    return {
        'target_type': target_type,
        'status': payload.get('status'),
        'status_tokens': _status_tokens(payload.get('status')),
        'opinion_ref': _resolve_code(
            short_ids, db,
            _txt(payload.get('opinion_id') or payload.get('opinion_code')
                 or payload.get('repair_id'), 'opinion_id'),
            'opinion', 'opinion_id'),
        'client_request_id': _txt(payload.get('client_request_id'), 'client_request_id',
                                  limit=MAX_CLIENT_REQUEST_ID),
        'request_id': _resolve_code(short_ids, db, payload.get('request_id'), 'asset_request',
                                    'request_id'),
        'image_no': _txt(payload.get('image_no'), 'image_no'),
        'segment_id': _txt(payload.get('segment_id'), 'segment_id'),
        'shot': _txt(payload.get('shot'), 'shot'),
        'frame': frame,
        'keyframe_id': _txt(payload.get('keyframe_id'), 'keyframe_id'),
        'reference_asset_id': _txt(payload.get('reference_asset_id'), 'reference_asset_id'),
        'plan_key': _txt(payload.get('plan_key'), 'plan_key'),
        'limit': limit,
        'offset': offset,
    }


def _find_legacy_frame(db, frame_id):
    for segment in db.scalars(select(Entity).where(Entity.kind == 'drama_segment')):
        for frame in (segment.data or {}).get('keyframes') or []:
            if isinstance(frame, dict) and frame.get('id') == frame_id:
                return segment
    return None


def _query_scope(drama, db, payload, filters, short_ids):
    """解析查询范围与回读对象；opinion_id/repair_id 只回读指定意见，不混入存量。"""
    project_id = _resolve_code(short_ids, db, payload.get('project_id'), 'project', 'project_id')
    episode_id = _resolve_code(short_ids, db, payload.get('episode_id'), 'episode', 'episode_id')
    project_id = _txt(project_id, 'project_id')
    episode_id = _txt(episode_id, 'episode_id')
    ref = filters.get('opinion_ref') or ''
    restrict = None
    legacy_ref = ''
    legacy_episode_id = ''
    legacy_project_id = ''
    if ref:
        if ref.startswith('repair:'):
            legacy_ref = ref
            parts = ref.split(':', 3)
            kind = parts[1] if len(parts) > 1 else ''
            target_id = parts[2] if len(parts) > 2 else ''
            if kind == 'request':
                row = db.get(Entity, target_id)
                if row is None or row.kind != 'drama_asset_request' or row.status == 'deleted':
                    raise DramaError('NOT_FOUND', f'原意见记录 {ref} 已不存在或无法定位', 404,
                                     field='opinion_id')
                legacy_episode_id = (row.data or {}).get('episode_id') or ''
                if not legacy_episode_id and row.parent:
                    parent_row = db.get(Entity, row.parent)
                    if parent_row is not None and parent_row.kind == 'drama_segment':
                        legacy_episode_id = parent_row.parent or ''
                episode_row = db.get(Entity, legacy_episode_id) if legacy_episode_id else None
                legacy_project_id = episode_row.parent if episode_row is not None else (
                    (row.data or {}).get('project_id') or '')
            elif kind == 'reference':
                row = db.get(Entity, target_id)
                if row is None or row.kind != 'drama_asset' or row.status == 'deleted':
                    raise DramaError('NOT_FOUND', f'原意见记录 {ref} 已不存在或无法定位', 404,
                                     field='opinion_id')
                legacy_project_id = row.parent
            else:
                frame_id = parts[1] if len(parts) > 1 else ''
                segment = _find_legacy_frame(db, frame_id)
                if segment is None:
                    raise DramaError('NOT_FOUND', f'原意见记录 {ref} 已不存在或无法定位', 404,
                                     field='opinion_id')
                legacy_episode_id = segment.parent or ''
                episode_row = db.get(Entity, legacy_episode_id) if legacy_episode_id else None
                legacy_project_id = episode_row.parent if episode_row is not None else ''
            if project_id and legacy_project_id and project_id != legacy_project_id:
                raise DramaError('NOT_FOUND', f'原意见记录 {ref} 不在所选项目中', 404,
                                 field='opinion_id')
            if episode_id and legacy_episode_id and episode_id != legacy_episode_id:
                raise DramaError('NOT_FOUND', f'原意见记录 {ref} 不在所选集内', 404,
                                 field='opinion_id')
            project_id = project_id or legacy_project_id
            episode_id = episode_id or legacy_episode_id
        else:
            row = _find_opinion(db, ref)
            if row is None:
                raise DramaError('NOT_FOUND', f'意见 {ref} 不存在或已移除', 404, field='opinion_id')
            if project_id and row.parent != project_id:
                raise DramaError('NOT_FOUND', f'意见 {ref} 不存在或已移除', 404, field='opinion_id')
            row_episode = (row.data or {}).get('episode_id') or ''
            if episode_id and row_episode and episode_id != row_episode:
                raise DramaError('NOT_FOUND', f'意见 {ref} 不存在或已移除', 404, field='opinion_id')
            restrict = row
            project_id = row.parent
            episode_id = row_episode or episode_id
    if not project_id:
        if episode_id:
            episode_row = db.get(Entity, episode_id)
            if episode_row is None or episode_row.kind != 'drama_episode' or episode_row.status == 'deleted':
                raise DramaError('NOT_FOUND', '集不存在或已移除', 404, field='episode_id')
            project_id = episode_row.parent
        elif filters.get('client_request_id'):
            raise DramaError('INVALID_ARGUMENT', '按请求编号查询意见需同时提供 project_id 或 episode_id',
                             400, field='project_id')
        else:
            raise DramaError('INVALID_ARGUMENT', '查询返修意见需要 project_id、episode_id 或 opinion_id',
                             400, field='project_id')
    project = db.get(Entity, project_id)
    if project is None or project.kind != 'drama_project' or project.status == 'deleted':
        raise DramaError('NOT_FOUND', '项目不存在或已移除', 404, field='project_id')
    if episode_id:
        episode = db.get(Entity, episode_id)
        if episode is None or episode.kind != 'drama_episode' or episode.status == 'deleted':
            raise DramaError('NOT_FOUND', '集不存在或已移除', 404, field='episode_id')
        if episode.parent != project.id:
            raise DramaError('SCOPE_MISMATCH', '所选集不属于该项目，请按当前项目重新选择', 409,
                             field='episode_id')
        scope_episodes = [episode]
    else:
        scope_episodes = [row for row in drama.db.list(db, 'drama_episode', project.id)
                          if row.status != 'deleted']
        scope_episodes.sort(key=lambda row: ((row.data or {}).get('no') or 0, row.created, row.id))

    empty_reason = ''
    context_episodes = list(scope_episodes)
    if filter_client := filters.get('client_request_id'):
        if restrict is None and not legacy_ref:
            found = _find_existing_by_client(db, project.id, filter_client)
            if found is None or (episode_id and (found.data or {}).get('episode_id') != episode_id):
                empty_reason = 'client_request_id'
                context_episodes = []
            else:
                restrict = found
                found_episode = (found.data or {}).get('episode_id') or ''
                if found_episode:
                    episode_row = db.get(Entity, found_episode)
                    context_episodes = [episode_row] if episode_row is not None else []
                    episode_id = episode_id or found_episode
    if legacy_ref:
        context_episodes = list(scope_episodes) if not episode_id else (
            [row for row in scope_episodes if row.id == episode_id])
        if legacy_ref.startswith('repair:reference:') and not episode_id:
            context_episodes = list(scope_episodes)
    if restrict is not None:
        restrict_episode = (restrict.data or {}).get('episode_id') or ''
        if restrict_episode:
            episode_row = db.get(Entity, restrict_episode)
            context_episodes = [episode_row] if episode_row is not None else []
            episode_id = episode_id or restrict_episode
        else:
            context_episodes = []
    return {
        'project': project,
        'episode_id': episode_id,
        'scope_episodes': scope_episodes,
        'context_episodes': context_episodes,
        'restrict': restrict,
        'legacy_ref': legacy_ref,
        'empty_reason': empty_reason,
    }


def _existing_code(short_ids, db, kind, target_id, scope, fallback=''):
    if short_ids is not None and target_id:
        try:
            found = short_ids._find(db, kind, target_id, scope)
            if found:
                return found
        except Exception:
            pass
    return fallback or ''


def _author_context(drama, db, project, short_ids=None):
    """最近一次图片审核/备图轮次的原作者与执行人线索；只读已有短编号，不补号。"""
    try:
        rows = [row for row in drama.db.list(db, 'drama_pipeline_run', project.id)
                if (row.data or {}).get('production_stage') in ('image_review', 'image_prepare')]
    except Exception:
        return None
    if not rows:
        return None
    rank = {'image_review': 0, 'image_prepare': 1}
    rows.sort(key=lambda row: (rank.get((row.data or {}).get('production_stage'), 9),
                               -row.created, row.id))
    row = rows[0]
    data = row.data or {}
    agents = []
    for task in data.get('tasks') or []:
        agent = task.get('agent')
        if not isinstance(agent, str) or not agent.strip():
            continue
        if any(item['agent'] == agent for item in agents):
            continue
        agents.append({
            'agent': agent,
            'phase': task.get('phase'),
            'state': task.get('state'),
            'task_id': task.get('id'),
            'code': _existing_code(short_ids, db, 'task', task.get('id'), row.parent,
                                   task.get('code') or ''),
            'received_at': task.get('received_at'),
        })
    return {
        'run_id': row.id,
        'run_code': _existing_code(short_ids, db, 'run', row.id, row.parent,
                                   data.get('code') or ''),
        'status': row.status,
        'stage': data.get('production_stage'),
        'conversation': data.get('conversation'),
        'author_session_id': data.get('author_session_id') or '',
        'episode_id': (data.get('request') or {}).get('episode_id'),
        'agents': agents,
        'recorded': bool(agents or data.get('conversation')),
    }


def _attach_plan_keys(sc, items):
    """按规划条目筛选时，把非规划意见映射到对应规划编号（需求/镜头/关键帧均按位置映射）。"""
    for item in items:
        keys = list(item.get('plan_keys') or [])
        if item.get('plan_key') and item['plan_key'] not in keys:
            keys.append(item['plan_key'])
        ctx = sc.context(item.get('episode_id'))
        if ctx is not None:
            if item.get('target_type') == 'reference':
                for loc in item.get('reference_locations') or []:
                    for key in sc.plan_keys_for(
                            ctx, request_id=loc.get('request_id') or '',
                            segment_id=loc.get('segment_id') or '',
                            shot=loc.get('shot') or '', frame=loc.get('frame')):
                        if key not in keys:
                            keys.append(key)
            else:
                for key in sc.plan_keys_for(
                        ctx, request_id=item.get('request_id') or '',
                        segment_id=item.get('segment_id') or '',
                        shot=item.get('shot') or '', frame=item.get('frame')):
                    if key not in keys:
                        keys.append(key)
        item['plan_keys'] = keys


# --------------------------------------------------------------------------- 存量记录合并
_OLD_SOURCE = '存量'


def _linked_index(rows):
    """已存意见已关联的备注/打回：存量里带同一 opinion_id、意见编号或备注编号的副本不再重复计入。"""
    known_ids, known_codes, note_ids, linked_frames = set(), set(), set(), set()
    for row in rows:
        known_ids.add(row.id)
        data = row.data or {}
        code = data.get('opinion_code') or ''
        if code:
            known_codes.add(code)
        target = data.get('target') or {}
        for review in _reviews(data.get('linked') or {}):
            if review.get('note_id'):
                note_ids.add(str(review['note_id']))
            if (data.get('target_type') == 'keyframe' and review.get('type') == 'keyframe'
                    and target.get('keyframe_id')):
                linked_frames.add(str(target['keyframe_id']))
    return {'known_ids': known_ids, 'known_codes': known_codes,
            'note_ids': note_ids, 'linked_frames': linked_frames}


def _note_linked(note, linked):
    if not isinstance(note, dict):
        return False
    if note.get('opinion_id') and note.get('opinion_id') in linked['known_ids']:
        return True
    if note.get('opinion_code') and note.get('opinion_code') in linked['known_codes']:
        return True
    return bool(note.get('id') and str(note['id']) in linked['note_ids'])


def _rejection_linked(rejection, linked):
    """只按意见编号或备注编号判断打回是否已由已存意见承接；不按文本或时间相近合并。"""
    if not isinstance(rejection, dict):
        return False
    if rejection.get('opinion_id') and rejection.get('opinion_id') in linked['known_ids']:
        return True
    if rejection.get('opinion_code') and rejection.get('opinion_code') in linked['known_codes']:
        return True
    note_id = rejection.get('note_id')
    return bool(note_id and str(note_id) in linked['note_ids'])


def _orphan_ids(notes, rejections, linked):
    """意见编号存在但对应已存意见找不到时，保留存量记录并如实说明关联缺失。"""
    found = []
    for entry in list(notes or []) + list(rejections or []):
        if not isinstance(entry, dict):
            continue
        oid = entry.get('opinion_id') or ''
        if oid and oid not in linked['known_ids'] and oid not in found:
            found.append(oid)
    return found


def _feedback_legacy(feedback, linked):
    """过滤掉已由意见记录承接的参考图反馈；整条都被承接时不再作为存量重复出现。"""
    feedback = feedback or {}
    raw_notes = [note for note in feedback.get('notes') or [] if isinstance(note, dict)]
    raw_rejections = [item for item in feedback.get('rejections') or [] if isinstance(item, dict)]
    notes = [note for note in raw_notes if not _note_linked(note, linked)]
    rejections = [item for item in raw_rejections if not _rejection_linked(item, linked)]
    if (raw_notes or raw_rejections) and not notes and not rejections:
        return None
    result = {key: value for key, value in feedback.items()
              if key not in ('notes', 'rejections')}
    result['notes'] = notes
    result['rejections'] = rejections
    return result


def _choose_request_for_frame(ctx, position_requests, frame):
    """关键帧对应哪张图片需求：图片精确保匹配 > 位置唯一；多张无法确定时不猜。"""
    image = frame.get('image') or {}
    if not position_requests:
        return None, 'none'
    exact = [item for item in position_requests
             if _request_matches_image(item, image, ctx.request_rows.get(item['request_id']))]
    if len(exact) == 1:
        return exact[0], 'exact'
    if len(position_requests) == 1:
        return position_requests[0], 'single'
    return None, 'ambiguous'


def _legacy_position(project_id, episode_id, ctx, *, segment_ids, shot, frame, request_id='',
                     image_no='', keyframe_id='', reference_asset_id='', reference_scope='',
                     request_rows=None):
    position = _base_position(project_id, episode_id, ctx, segment_ids=segment_ids, shot=shot,
                              frame=frame, request_id=request_id, image_no=image_no,
                              keyframe_id=keyframe_id, reference_asset_id=reference_asset_id,
                              reference_scope=reference_scope)
    return position


def _legacy_times(notes, rejections, fallback=''):
    times = [str(note.get('created') or '') for note in notes or [] if note.get('created')]
    times += [str(item.get('at') or '') for item in rejections or [] if item.get('at')]
    times = [value for value in times if value]
    return (max(times) if times else fallback), (min(times) if times else fallback)


def _legacy_operator(notes, rejections, fallback=''):
    latest_note = max((note for note in notes or [] if note.get('created')),
                      key=lambda note: str(note.get('created') or ''), default=None)
    latest_rej = _latest_rejection(rejections)
    candidates = []
    if latest_note is not None and latest_note.get('operator'):
        candidates.append((str(latest_note.get('created') or ''), latest_note.get('operator')))
    if latest_rej is not None and latest_rej.get('operator'):
        candidates.append((str(latest_rej.get('at') or ''), latest_rej.get('operator')))
    if not candidates:
        return fallback
    candidates.sort(key=lambda pair: pair[0])
    return candidates[-1][1]


def _legacy_common_notes(notes, linked):
    clean = [note for note in notes or [] if isinstance(note, dict) and not _note_linked(note, linked)]
    return clean


def _legacy_items(sc, stored_rows, filters, *, include_plan_keys=False):
    """把关键帧备注/参考图反馈/需求打回等存量记录整理成与已存意见同一形状的查询项。"""
    linked = _linked_index(stored_rows)
    project_id = sc.project.id
    items = []
    used_sigs = set()
    handled_feedback = set()
    # 共享参考反馈只挂到第一个引用它的关键帧（按集、段、关键帧顺序），其余位置通过 reference_locations 展示。
    attach = {}
    for ctx in sc.contexts:
        for frame in ctx.frames:
            for ref in frame.get('references') or []:
                if not isinstance(ref, dict) or not ref.get('asset_id'):
                    continue
                key = (ref.get('asset_id'), ref.get('media_key') or '')
                if key not in attach:
                    attach[key] = (ctx.episode_id, frame.get('id'))

    for ctx in sc.contexts:
        episode_id = ctx.episode_id
        for frame in ctx.frames:
            segment_id = frame.get('segment_id') or ''
            shot = frame.get('shot') or ''
            number = frame.get('frame') if frame.get('frame') is not None else 1
            image = frame.get('image') or {}
            frame_notes = _legacy_common_notes(frame.get('notes') or [], linked)
            notes = list(frame_notes)
            ref_assets = []
            feedback_statuses = []
            frame_seen_refs = set()
            for ref in frame.get('reference_images') or []:
                if not isinstance(ref, dict):
                    continue
                feedback = ref.get('feedback') or {}
                if not feedback:
                    continue
                asset_id = ref.get('asset_id') or ''
                media_key = ref.get('media_key') or ''
                key = (asset_id, media_key)
                if attach.get(key) != (episode_id, frame.get('id')):
                    continue
                if key in frame_seen_refs:
                    continue
                frame_seen_refs.add(key)
                handled_feedback.add(key)
                filtered = _feedback_legacy(feedback, linked)
                if filtered is None:
                    continue
                ref_notes = filtered.get('notes') or []
                ref_rejections = filtered.get('rejections') or []
                if filtered.get('status'):
                    feedback_statuses.append(filtered.get('status'))
                notes.extend(ref_notes)
                if ref_notes or ref_rejections or filtered.get('status') in REWORK_STATES:
                    asset = sc.assets.get(asset_id)
                    seen_version = None
                    if ref_rejections:
                        seen_version = _latest_rejection(ref_rejections).get('version')
                    seen_version = seen_version if seen_version is not None else (
                        asset.version if asset is not None else None)
                    ref_assets.append({
                        'asset_id': asset_id,
                        'name': ((asset.data or {}).get('name') or '') if asset is not None else '',
                        'media_key': media_key,
                        'purpose': ref.get('purpose') or '',
                        'version': seen_version,
                        'user_seen_version': {'asset_id': asset_id, 'media_key': media_key,
                                              'version': seen_version,
                                              'purpose': ref.get('purpose') or ''},
                        'notes': ref_notes,
                        'rejections': ref_rejections,
                        'status': filtered.get('status') or '',
                        'rework_status': filtered.get('rework_status') or '',
                        'rejection': _latest_rejection(ref_rejections),
                        'reference_source': sc.reference_source(asset_id, media_key, None),
                        'reference_locations': sc.reference_locations(asset_id, media_key, None),
                    })

            position_requests = ctx.requests_at_position(segment_id, shot, number)
            chosen, link_kind = _choose_request_for_frame(ctx, position_requests, frame)
            from_frame_rej = [rej for rej in frame.get('rejections') or []
                              if isinstance(rej, dict) and not _rejection_linked(rej, linked)]
            position_rejections = []
            for candidate in position_requests:
                for rejection in _rejection_list(candidate.get('rejection')):
                    if not isinstance(rejection, dict):
                        continue
                    keyframe_hint = rejection.get('keyframe_id') or ''
                    if keyframe_hint and keyframe_hint != frame.get('id'):
                        continue
                    if not keyframe_hint:
                        if chosen is not None and candidate['request_id'] != chosen['request_id']:
                            continue
                        if chosen is None and len(position_requests) > 1:
                            continue
                    position_rejections.append(rejection)
            rejections = []
            seen_sigs = set()
            for rejection in [*from_frame_rej, *[
                    item for item in position_rejections if not _rejection_linked(item, linked)]]:
                sig = _rejection_sig(rejection)
                if sig in seen_sigs:
                    continue
                seen_sigs.add(sig)
                rejections.append(rejection)
            rejections.sort(key=lambda item: str(item.get('at') or ''))
            latest_rejection = _latest_rejection(rejections)
            effective = (chosen or {}).get('effective') or frame.get('effective') or {}
            rejected_current = bool(latest_rejection and _matches_effective(latest_rejection, effective))
            processing = (frame.get('status') in REWORK_STATES
                          or any(status in REWORK_STATES for status in feedback_statuses))
            rework = processing or rejected_current
            if not notes and not rejections and not rework:
                continue
            if (str(frame.get('id') or '') in linked['linked_frames']
                    and not notes and not rejections
                    and frame.get('status') in REWORK_STATES
                    and not any(status in REWORK_STATES for status in feedback_statuses)):
                # 关键帧的待返修完全由已存意见承接，存量侧不再重复出一条。
                continue
            used_sigs.update(seen_sigs)

            request_id = chosen['request_id'] if chosen is not None else ''
            image_no = (chosen.get('image_no') or '') if chosen is not None else ''
            related_request_ids = [item['request_id'] for item in position_requests]
            missing_links = []
            if link_kind == 'ambiguous':
                missing_links.append(
                    f'同镜存在 {len(position_requests)} 张图片需求，无法确定该关键帧对应哪一张；'
                    '已按关键帧编号保留备注与打回，请按关键帧核对，不按首张需求挂接')
            orphan = _orphan_ids(frame_notes, [*from_frame_rej, *position_rejections], linked)
            for oid in orphan:
                missing_links.append(f'记录关联的意见 {oid} 已不存在，按存量备注保留')
            for ref_asset in ref_assets:
                orphan_refs = _orphan_ids(ref_asset.get('notes'), ref_asset.get('rejections'), linked)
                for oid in orphan_refs:
                    line = f'记录关联的意见 {oid} 已不存在，按存量参考图反馈保留'
                    if line not in missing_links:
                        missing_links.append(line)

            sources = []
            if frame_notes or from_frame_rej:
                sources.append('keyframe_note')
            if ref_assets:
                sources.append('reference_note')
            if rejections and not from_frame_rej:
                sources.append('request_rejection')
            if not sources:
                sources = ['keyframe_note']
            source = 'keyframe_note'
            if ref_assets and not frame_notes and not rejections and not rework:
                source = 'reference_note'

            first_ref = ref_assets[0] if ref_assets else None
            primary_locations = first_ref.get('reference_locations') if first_ref else []
            reference_scope = ''
            if first_ref:
                reference_scope = 'shared' if len(primary_locations) > 1 else 'shot'
            snapshot_request = _request_snapshot(chosen, ctx.request_rows.get(request_id)) if chosen else None
            submitted_at, created_at = _legacy_times(
                notes, rejections, fallback=str(frame.get('created') or ''))
            rejected_at = (latest_rejection or {}).get('at') or ''
            rejected_by = (latest_rejection or {}).get('operator') or ''
            rejection_reason = (latest_rejection or {}).get('reason') or ''
            plan_keys = []
            if include_plan_keys:
                plan_keys = sc.plan_keys_for(ctx, request_id=request_id, segment_id=segment_id,
                                             shot=shot, frame=number)
            position = _legacy_position(
                project_id, episode_id, ctx, segment_ids=[segment_id], shot=shot, frame=number,
                request_id=request_id, image_no=image_no, keyframe_id=frame.get('id') or '',
                reference_asset_id=(first_ref or {}).get('asset_id') or '',
                reference_scope=reference_scope)
            repair_id = 'repair:' + str(frame.get('id') or '')
            item = {
                'opinion_id': repair_id,
                'opinion_code': '',
                'code': '',
                'repair_id': repair_id,
                'id': repair_id,
                'source': source,
                'sources': sources,
                'legacy': True,
                'project_id': project_id,
                'episode_id': episode_id,
                'episode_no': ctx.episode_no,
                'target_type': 'keyframe',
                'target_type_label': TARGET_TYPE_LABELS['keyframe'],
                'target': {
                    'keyframe_id': frame.get('id') or '',
                    'segment_ids': [segment_id], 'shot': shot, 'frame': number,
                    'request_id': request_id, 'image_no': image_no,
                    'asset_id': image.get('asset_id') or '',
                    'media_key': image.get('media_key') or '',
                    'asset_version': image.get('asset_version'),
                    'request_link': link_kind,
                },
                'position': position,
                'text': (latest_rejection or {}).get('reason') or '',
                'original_text': '',
                'base_revision': None,
                'base': {},
                'snapshot': {'keyframe': {
                    'keyframe_id': frame.get('id') or '',
                    'segment_id': segment_id, 'shot': shot, 'frame': number,
                    'image': image, 'status': frame.get('status') or '',
                    'effective': frame.get('effective'),
                }, 'request': snapshot_request, 'request_link': link_kind},
                'status': '待处理' if rework else '已确认',
                'status_label': '待处理' if rework else '已确认',
                'state': 'rework' if rework else 'resolved',
                'status_code': 'rework' if rework else 'resolved',
                'status_raw': frame.get('status') or '',
                'rework_status': '待返修' if rework else '',
                'reject': False,
                'submitted_at': submitted_at,
                'submitted_by': _legacy_operator(notes, rejections),
                'operator': _legacy_operator(notes, rejections),
                'created_at': created_at,
                'client_request_id': '',
                'linked': {},
                'linked_review': None,
                'segment_id': segment_id,
                'segment_ids': [segment_id],
                'all_segment_ids': [segment_id],
                'segment_no': frame.get('segment_no'),
                'scene_id': frame.get('scene_id') or '',
                'shot': shot,
                'frame': number,
                'request_id': request_id,
                'image_no': image_no,
                'keyframe_id': frame.get('id') or '',
                'keyframe_ids': [frame.get('id')] if frame.get('id') else [],
                'reference_asset_id': (first_ref or {}).get('asset_id') or '',
                'reference_asset_ids': [ref_asset['asset_id'] for ref_asset in ref_assets],
                'reference_scope': reference_scope,
                'reference_purpose': (first_ref or {}).get('purpose') or '',
                'reference_source': (first_ref or {}).get('reference_source'),
                'reference_locations': primary_locations or [],
                'reference_assets': ref_assets,
                'plan_key': '',
                'plan_keys': plan_keys,
                'request_ids': [request_id] if request_id else [],
                'related_request_ids': related_request_ids,
                'image_nos': [image_no] if image_no else [],
                'shots': [shot],
                'frames': [number],
                'user_seen_version': (first_ref or {}).get('user_seen_version'),
                'adopted_version': {'asset_id': image.get('asset_id') or '',
                                    'media_key': image.get('media_key') or '',
                                    'version': image.get('asset_version')},
                'effective': effective or None,
                'effective_source': frame.get('effective_source') or '',
                'current': {
                    'keyframe_id': frame.get('id') or '',
                    'current': bool(frame.get('current')),
                    'status': frame.get('status') or '',
                    'image': image,
                    'request_id': request_id,
                    'image_no': image_no,
                },
                'target_missing': False,
                'target_changed': not bool(frame.get('current')),
                'rolled_back': bool(rejections) and not rejected_current,
                'missing_links': missing_links,
                'rejection': latest_rejection or None,
                'rejections': rejections,
                'rejected_at': rejected_at,
                'rejected_by': rejected_by,
                'rejection_reason': rejection_reason,
                'notes': notes,
                'history_executor': [],
                'history_executor_note': '',
                'history_entry': {'tool': 'query_drama', 'action': 'list',
                                  'resource': 'keyframe', 'episode_id': episode_id,
                                  'pending_only': False},
                'strict_request': True,
                'request_candidates': [{'request_id': item['request_id'],
                                        'image_no': item.get('image_no') or ''}
                                       for item in position_requests],
                'request_link': link_kind,
                'episode_id_label': None,
            }
            items.append(item)

    # ---- 需求打回记录：未并入关键帧聚合、且不是已存意见联动的孤立打回
    groups = {}
    for ctx in sc.contexts:
        for request in ctx.requests:
            for rejection in _rejection_list(request.get('rejection')):
                if not isinstance(rejection, dict):
                    continue
                if _rejection_linked(rejection, linked):
                    continue
                sig = _rejection_sig(rejection)
                if sig in used_sigs:
                    continue
                group = groups.setdefault(sig, {'rejections': [], 'requests': []})
                group['rejections'].append(rejection)
                if not any(entry['request_id'] == request['request_id']
                           for entry in group['requests']):
                    group['requests'].append({'ctx': ctx, 'item': request})
    for sig, group in groups.items():
        request_entries = group['requests']
        rejections = sorted(group['rejections'], key=lambda item: str(item.get('at') or ''))
        latest = _latest_rejection(rejections)
        exact = [entry for entry in request_entries
                 if _request_matches_image(entry['item'], {
                     'asset_id': (latest or {}).get('asset_id') or '',
                     'media_key': (latest or {}).get('media_key') or ''},
                     entry['ctx'].request_rows.get(entry['item']['request_id']))]
        if len(exact) == 1:
            primary_entry, link_kind = exact[0], 'exact'
        elif len(request_entries) == 1:
            primary_entry, link_kind = request_entries[0], 'single'
        else:
            primary_entry, link_kind = request_entries[0], 'ambiguous'
        primary = primary_entry['item']
        ctx = primary_entry['ctx']
        chosen_entries = exact if exact else request_entries
        effective = None
        for entry in chosen_entries:
            if entry['item'].get('effective'):
                effective = entry['item'].get('effective')
                break
        effective = effective or primary.get('effective')
        candidates = [entry['item'] for entry in request_entries]
        image_now = _item_image(primary)
        matched = any(_matches_effective(latest, _item_image(item) or {}) for item in candidates)
        has_effective = any(bool((item.get('effective') or {}).get('asset_id')
                                 or (item.get('effective') or {}).get('media_key'))
                            for item in candidates)
        if matched:
            rework = True
            rejected_current = True
        elif has_effective:
            rework = False
            rejected_current = False
        elif latest:
            # 尚无成品或没有可采用的图片时，需求上的明确打回仍按待返修展示。
            rework = True
            rejected_current = True
        elif any((item.get('rework_status') or '') == '待返修' for item in candidates):
            rework = True
            rejected_current = True
        else:
            rework = False
            rejected_current = False
        rolled_back = bool(rejections) and not rejected_current
        request_ids = [entry['item']['request_id'] for entry in request_entries]
        image_nos = []
        for item in candidates:
            image_no = item.get('image_no') or ''
            if image_no and image_no not in image_nos:
                image_nos.append(image_no)
        segment_ids = list(primary.get('segment_ids') or [])
        all_segments = []
        for item in candidates:
            for sid in item.get('segment_ids') or []:
                if sid and sid not in all_segments:
                    all_segments.append(sid)
        missing_links = []
        if link_kind == 'ambiguous':
            missing_links.append(
                '同一打回同时出现在多张图片需求上，无法按图片精确区分；按一条意见保留，请按需求编号逐一核对')
        orphan = _orphan_ids([], rejections, linked)
        for oid in orphan:
            missing_links.append(f'记录关联的意见 {oid} 已不存在，按存量打回记录保留')
        submitted_at, created_at = _legacy_times([], rejections,
                                                  fallback=str(primary.get('generated_at') or ''))
        position = _legacy_position(
            project_id, ctx.episode_id, ctx, segment_ids=segment_ids,
            shot=primary.get('shot') or '', frame=primary.get('frame'),
            request_id=primary['request_id'], image_no=primary.get('image_no') or '')
        repair_id = 'repair:request:' + primary['request_id']
        seen_version = (latest or {}).get('version')
        item = {
            'opinion_id': repair_id,
            'opinion_code': '',
            'code': '',
            'repair_id': repair_id,
            'id': repair_id,
            'source': 'request_rejection',
            'sources': ['request_rejection'],
            'legacy': True,
            'project_id': project_id,
            'episode_id': ctx.episode_id,
            'episode_no': ctx.episode_no,
            'target_type': 'request',
            'target_type_label': TARGET_TYPE_LABELS['request'],
            'target': {'request_id': primary['request_id'], 'request_ids': request_ids,
                       'image_no': primary.get('image_no') or '',
                       'shot': primary.get('shot') or '', 'frame': primary.get('frame'),
                       'segment_ids': segment_ids,
                       'revision': primary.get('revision'), 'request_link': link_kind},
            'position': position,
            'text': (latest or {}).get('reason') or '',
            'original_text': '',
            'base_revision': None,
            'base': {},
            'snapshot': {'request': _request_snapshot(primary, ctx.request_rows.get(primary['request_id'])),
                         'request_link': link_kind},
            'status': '待处理' if rework else '已确认',
            'status_label': '待处理' if rework else '已确认',
            'state': 'rework' if rework else 'resolved',
            'status_code': 'rework' if rework else 'resolved',
            'status_raw': 'changes_requested' if rework else 'confirmed',
            'rework_status': '待返修' if rework else '',
            'reject': False,
            'submitted_at': submitted_at,
            'submitted_by': _legacy_operator([], rejections),
            'operator': _legacy_operator([], rejections),
            'created_at': created_at,
            'client_request_id': '',
            'linked': {},
            'linked_review': None,
            'segment_id': position.get('segment_id') or '',
            'segment_ids': segment_ids,
            'all_segment_ids': all_segments,
            'segment_no': position.get('segment_no'),
            'scene_id': position.get('scene_id') or '',
            'shot': position.get('shot') or '',
            'frame': position.get('frame'),
            'request_id': primary['request_id'],
            'image_no': primary.get('image_no') or '',
            'keyframe_id': (latest or {}).get('keyframe_id') or '',
            'keyframe_ids': [(latest or {}).get('keyframe_id')] if (latest or {}).get('keyframe_id') else [],
            'reference_asset_id': '',
            'reference_asset_ids': [],
            'reference_scope': '',
            'reference_purpose': '',
            'reference_source': None,
            'reference_locations': [],
            'plan_key': '',
            'plan_keys': [],
            'request_ids': request_ids,
            'related_request_ids': request_ids,
            'image_nos': image_nos,
            'shots': [position.get('shot') or ''] if position.get('shot') else [],
            'frames': [position.get('frame')] if position.get('frame') is not None else [],
            'user_seen_version': {'asset_id': (latest or {}).get('asset_id') or '',
                                  'media_key': (latest or {}).get('media_key') or '',
                                  'version': seen_version, 'purpose': ''},
            'adopted_version': _image_version(image_now) or {},
            'effective': effective or None,
            'effective_source': '',
            'current': {'request_id': primary['request_id'],
                        'revision': primary.get('revision'),
                        'image_no': primary.get('image_no') or '',
                        'status': primary.get('status') or '',
                        'image': image_now,
                        'request_ids': request_ids},
            'target_missing': False,
            'target_changed': False,
            'rolled_back': rolled_back,
            'missing_links': missing_links,
            'rejection': latest or None,
            'rejections': rejections,
            'rejected_at': (latest or {}).get('at') or '',
            'rejected_by': (latest or {}).get('operator') or '',
            'rejection_reason': (latest or {}).get('reason') or '',
            'notes': [],
            'history_executor': [],
            'history_executor_note': '',
            'history_entry': {'tool': 'query_drama', 'action': 'list',
                              'resource': 'asset_request',
                              'episode_id': ctx.episode_id, 'pending_only': False},
            'strict_request': False,
            'request_candidates': [{'request_id': item['request_id'],
                                    'image_no': item.get('image_no') or ''}
                                   for item in candidates],
            'request_link': link_kind,
        }
        if include_plan_keys:
            keys = []
            for entry in request_entries:
                for key in sc.plan_keys_for(entry['ctx'],
                                            request_id=entry['item']['request_id'],
                                            segment_id=(entry['item'].get('segment_ids') or [''])[0],
                                            shot=entry['item'].get('shot') or '',
                                            frame=entry['item'].get('frame')):
                    if key not in keys:
                        keys.append(key)
            item['plan_keys'] = keys
        items.append(item)

    # ---- 参考图反馈：未挂到关键帧聚合的素材级反馈（例如只被需求引用或已被换版）
    for asset in sc.assets.values():
        feedback_map = (asset.data or {}).get('image_feedback') or {}
        if not isinstance(feedback_map, dict):
            continue
        for media_key, feedback in feedback_map.items():
            if not isinstance(feedback, dict):
                continue
            key = (asset.id, media_key)
            if key in handled_feedback:
                continue
            filtered = _feedback_legacy(feedback, linked)
            if filtered is None:
                continue
            notes = filtered.get('notes') or []
            rejections = filtered.get('rejections') or []
            status = filtered.get('status') or ''
            if not notes and not rejections and status not in REWORK_STATES:
                continue
            locations = sc.reference_locations(asset.id, media_key, None)
            if sc.scope_episode_id is not None and not locations:
                continue
            current_key = (asset.data or {}).get('media_key') or ''
            current_version = asset.version
            latest = _latest_rejection(rejections)
            processed_locations = list(locations)
            active_keyframe_locs = [loc for loc in processed_locations
                                    if loc.get('kind') == 'keyframe' and loc.get('active')]
            active_request_locs = [loc for loc in processed_locations
                                   if loc.get('kind') == 'request' and loc.get('active')]
            primary_loc = (active_keyframe_locs or active_request_locs or processed_locations
                           or [None])[0]
            processing = status in REWORK_STATES
            rejected_current = bool(latest and (
                (latest.get('asset_id') and latest.get('asset_id') == asset.id)
                or (latest.get('media_key') and latest.get('media_key') == current_key)))
            if media_key != current_key:
                rework = processing and bool(active_keyframe_locs or active_request_locs)
            else:
                rework = processing or rejected_current
            rolled_back = bool(rejections) and not rework
            if not rework and not notes and not rejections and not rolled_back:
                continue
            seen_version = (latest or {}).get('version')
            if seen_version is None:
                for loc in processed_locations:
                    if loc.get('media_key') == media_key and loc.get('version') is not None:
                        seen_version = loc.get('version')
                        break
            if seen_version is None:
                seen_version = current_version
            request_ids = []
            keyframe_ids = []
            image_nos = []
            shots = []
            frames = []
            all_segments = []
            for loc in processed_locations:
                if loc.get('request_id') and loc['request_id'] not in request_ids:
                    request_ids.append(loc['request_id'])
                if loc.get('keyframe_id') and loc['keyframe_id'] not in keyframe_ids:
                    keyframe_ids.append(loc['keyframe_id'])
                if loc.get('image_no') and loc['image_no'] not in image_nos:
                    image_nos.append(loc['image_no'])
                if loc.get('shot') and loc['shot'] not in shots:
                    shots.append(loc['shot'])
                if loc.get('frame') is not None and loc['frame'] not in frames:
                    frames.append(loc['frame'])
                for sid in loc.get('segment_ids') or []:
                    if sid and sid not in all_segments:
                        all_segments.append(sid)
            segment_ids = list((primary_loc or {}).get('segment_ids') or [])
            position = _legacy_position(
                project_id, (primary_loc or {}).get('episode_id') or '',
                sc.context((primary_loc or {}).get('episode_id')),
                segment_ids=segment_ids, shot=(primary_loc or {}).get('shot') or '',
                frame=(primary_loc or {}).get('frame'),
                request_id=(primary_loc or {}).get('request_id') or '',
                image_no=(primary_loc or {}).get('image_no') or '',
                keyframe_id=(primary_loc or {}).get('keyframe_id') or '',
                reference_asset_id=asset.id,
                reference_scope='shared' if len(processed_locations) != 1 else 'shot')
            repair_id = f'repair:reference:{asset.id}:{media_key}'
            orphan = _orphan_ids(notes, rejections, linked)
            missing_links = []
            for oid in orphan:
                missing_links.append(f'记录关联的意见 {oid} 已不存在，按存量参考图反馈保留')
            if not processed_locations:
                missing_links.append(
                    '参考图当前没有被任何关键帧或图片需求引用；按素材级共享来源保留反馈，无法定位到具体镜头')
            submitted_at, created_at = _legacy_times([], rejections)
            source = sc.reference_source(asset.id, media_key, seen_version)
            reference_scope = 'shared' if len(processed_locations) != 1 else 'shot'
            item = {
                'opinion_id': repair_id,
                'opinion_code': '',
                'code': '',
                'repair_id': repair_id,
                'id': repair_id,
                'source': 'reference_note',
                'sources': ['reference_note'],
                'legacy': True,
                'project_id': project_id,
                'episode_id': (primary_loc or {}).get('episode_id') or (sc.scope_episode_id or ''),
                'episode_no': (primary_loc or {}).get('episode_no'),
                'target_type': 'reference',
                'target_type_label': TARGET_TYPE_LABELS['reference'],
                'target': {
                    'reference_asset_id': asset.id,
                    'reference_media_key': media_key,
                    'reference_version': seen_version,
                    'reference_scope': reference_scope,
                    'reference_purpose': (primary_loc or {}).get('purpose') or '',
                    'reference_name': (asset.data or {}).get('name') or '',
                    'keyframe_id': (primary_loc or {}).get('keyframe_id') or '',
                    'request_id': (primary_loc or {}).get('request_id') or '',
                    'segment_ids': segment_ids,
                    'shot': (primary_loc or {}).get('shot') or '',
                    'frame': (primary_loc or {}).get('frame'),
                    'image_no': (primary_loc or {}).get('image_no') or '',
                },
                'position': position,
                'text': (latest or {}).get('reason') or '',
                'original_text': '',
                'base_revision': None,
                'base': {},
                'snapshot': {'reference': {
                    'asset_id': asset.id,
                    'name': (asset.data or {}).get('name') or '',
                    'version': seen_version,
                    'media_key': media_key,
                    'purpose': (primary_loc or {}).get('purpose') or '',
                    'scope': reference_scope,
                    'current_version': current_version,
                    'current_media_key': current_key,
                }},
                'status': '待处理' if rework else '已确认',
                'status_label': '待处理' if rework else '已确认',
                'state': 'rework' if rework else 'resolved',
                'status_code': 'rework' if rework else 'resolved',
                'status_raw': status or ('changes_requested' if rework else 'resolved'),
                'rework_status': '待返修' if rework else '',
                'reject': False,
                'submitted_at': submitted_at,
                'submitted_by': _legacy_operator(notes, rejections),
                'operator': _legacy_operator(notes, rejections),
                'created_at': created_at,
                'client_request_id': '',
                'linked': {},
                'linked_review': None,
                'segment_id': position.get('segment_id') or '',
                'segment_ids': segment_ids,
                'all_segment_ids': all_segments,
                'segment_no': position.get('segment_no'),
                'scene_id': position.get('scene_id') or '',
                'shot': position.get('shot') or '',
                'frame': position.get('frame'),
                'request_id': (primary_loc or {}).get('request_id') or '',
                'image_no': (primary_loc or {}).get('image_no') or '',
                'keyframe_id': (primary_loc or {}).get('keyframe_id') or '',
                'keyframe_ids': keyframe_ids,
                'reference_asset_id': asset.id,
                'reference_asset_ids': [asset.id],
                'reference_scope': reference_scope,
                'reference_purpose': (primary_loc or {}).get('purpose') or '',
                'reference_source': source,
                'reference_locations': processed_locations,
                'reference_assets': [{
                    'asset_id': asset.id,
                    'name': (asset.data or {}).get('name') or '',
                    'media_key': media_key,
                    'version': seen_version,
                    'purpose': (primary_loc or {}).get('purpose') or '',
                    'notes': notes,
                    'rejections': rejections,
                    'status': status,
                    'rework_status': filtered.get('rework_status') or '',
                    'user_seen_version': {'asset_id': asset.id, 'media_key': media_key,
                                          'version': seen_version,
                                          'purpose': (primary_loc or {}).get('purpose') or ''},
                    'reference_source': source,
                    'reference_locations': processed_locations,
                }],
                'plan_key': '',
                'plan_keys': [],
                'request_ids': request_ids,
                'related_request_ids': request_ids,
                'image_nos': image_nos,
                'shots': shots,
                'frames': frames,
                'user_seen_version': {'asset_id': asset.id, 'name': (asset.data or {}).get('name') or '',
                                      'media_key': media_key, 'version': seen_version,
                                      'purpose': (primary_loc or {}).get('purpose') or '',
                                      'scope': reference_scope},
                'adopted_version': {'asset_id': asset.id,
                                    'media_key': current_key,
                                    'version': current_version},
                'effective': None,
                'effective_source': '',
                'current': {
                    'asset_id': asset.id,
                    'name': (asset.data or {}).get('name') or '',
                    'version': current_version,
                    'media_key': current_key,
                    'is_current': media_key == current_key,
                    'feedback_status': status,
                    'reference_locations': processed_locations,
                },
                'target_missing': False,
                'target_changed': media_key != current_key,
                'rolled_back': rolled_back,
                'missing_links': missing_links,
                'rejection': latest or None,
                'rejections': rejections,
                'rejected_at': (latest or {}).get('at') or '',
                'rejected_by': (latest or {}).get('operator') or '',
                'rejection_reason': (latest or {}).get('reason') or '',
                'notes': notes,
                'history_executor': [],
                'history_executor_note': '',
                'history_entry': {'tool': 'query_drama', 'action': 'list',
                                  'resource': 'asset',
                                  'episode_id': (primary_loc or {}).get('episode_id') or '',
                                  'asset_id': asset.id},
                'strict_request': False,
                'request_link': '',
                'episode_id_label': None,
            }
            if include_plan_keys:
                keys = []
                for loc in processed_locations:
                    ctx = sc.context(loc.get('episode_id'))
                    for plan_key in sc.plan_keys_for(
                            ctx, request_id=loc.get('request_id') or '',
                            segment_id=loc.get('segment_id') or '',
                            shot=loc.get('shot') or '', frame=loc.get('frame')):
                        if plan_key not in keys:
                            keys.append(plan_key)
                item['plan_keys'] = keys
            items.append(item)
    return items


# --------------------------------------------------------------------------- 打回联动：service.review_keyframe 调用
def resolve_review_opinion(drama, db, opinion_ref, *, project_id='', keyframe_id='',
                           reference_id='', reference_media_key=''):
    """核对打回要关联的意见是否就是当前打回目标；不匹配时 409，不把意见挪到别的图上。"""
    row = _find_opinion(db, opinion_ref)
    if row is None:
        raise DramaError('NOT_FOUND', f'意见 {opinion_ref} 不存在或已移除，无法关联本次打回；请刷新后重试',
                         404, field='opinion_id')
    if project_id and row.parent != project_id:
        raise DramaError('NOT_FOUND', f'意见 {opinion_ref} 不在当前项目，无法关联本次打回', 404,
                         field='opinion_id')
    data = row.data or {}
    target_type = data.get('target_type') or ''
    target = data.get('target') or {}
    common = {
        'opinion_id': row.id,
        'opinion_code': data.get('opinion_code') or '',
        'opinion_target_type': target_type,
        'opinion_target': target,
    }
    if reference_id:
        if target_type != 'reference':
            raise DramaError(
                'OPINION_CONFLICT',
                f'这条意见针对的是{TARGET_TYPE_LABELS.get(target_type, "其他目标")}，不是参考图；'
                '请按参考图重新提交意见，不能合并为同一条',
                409, field='opinion_id',
                extra={**common, 'current': {'keyframe_id': keyframe_id,
                                             'reference_id': reference_id},
                       'expected': {'opinion_target_type': 'reference'}})
        if target.get('reference_asset_id') != reference_id:
            raise DramaError(
                'OPINION_CONFLICT',
                f'这条意见针对的是另一张参考图（{target.get("reference_asset_id")}），'
                f'与本次打回的参考图（{reference_id}）不一致，不能合并到同一条意见',
                409, field='opinion_id',
                extra={**common, 'current': {'reference_id': reference_id},
                       'expected': {'reference_asset_id': target.get('reference_asset_id')}})
        scope = target.get('reference_scope') or 'shot'
        if (scope != 'shared' and target.get('keyframe_id') and keyframe_id
                and target.get('keyframe_id') != keyframe_id):
            raise DramaError(
                'OPINION_CONFLICT',
                f'这条意见只针对关键帧 {target.get("keyframe_id")} 中的参考图使用，'
                f'与本次打回的关键帧 {keyframe_id} 不一致；如需修改共享来源，请在参考图来源处提出',
                409, field='opinion_id',
                extra={**common, 'current': {'keyframe_id': keyframe_id},
                       'expected': {'keyframe_id': target.get('keyframe_id')}})
        if (target.get('reference_media_key') and reference_media_key
                and target.get('reference_media_key') != reference_media_key):
            raise DramaError(
                'VERSION_CONFLICT',
                f'参考图文件已变化：这条意见针对的是文件 {target.get("reference_media_key")}，'
                f'当前选中的是 {reference_media_key}；请刷新后按当前参考图重新提交',
                409, field='reference_id',
                extra={**common, 'current': {'reference_asset_id': reference_id,
                                             'reference_media_key': reference_media_key},
                       'expected': {'reference_media_key': target.get('reference_media_key')}})
        return row
    if target_type != 'keyframe':
        raise DramaError(
            'OPINION_CONFLICT',
            f'这条意见针对的是{TARGET_TYPE_LABELS.get(target_type, "其他目标")}，不是关键帧；'
            '关键帧打回只能关联针对该关键帧的意见，请分别保留或重新提交',
            409, field='opinion_id',
            extra={**common, 'current': {'keyframe_id': keyframe_id},
                   'expected': {'opinion_target_type': 'keyframe'}})
    if target.get('keyframe_id') != keyframe_id:
        raise DramaError(
            'OPINION_CONFLICT',
            f'这条意见针对的是关键帧 {target.get("keyframe_id") or "未知"}，'
            f'与本次打回的关键帧 {keyframe_id} 不一致，不能把旧意见改挂到当前关键帧',
            409, field='opinion_id',
            extra={**common, 'current': {'keyframe_id': keyframe_id},
                   'expected': {'keyframe_id': target.get('keyframe_id')}})
    return row


def active_review_link(row, *, keyframe_id='', reference_id='', media_key=''):
    """同一意见针对同一目标已处于待返修时，重复打回直接返回原结果，不重复追加记录。"""
    data = (row.data or {}) if row is not None else {}
    reviews = _reviews(data.get('linked') or {})
    if not reviews:
        return None
    review = reviews[-1]
    if review.get('status') not in REWORK_STATES:
        return None
    if reference_id:
        if review.get('type') != 'reference' or review.get('reference_asset_id') != reference_id:
            return None
        if (review.get('reference_media_key') and media_key
                and review.get('reference_media_key') != media_key):
            return None
        scope = (data.get('target') or {}).get('reference_scope') or 'shot'
        if (scope != 'shared' and review.get('keyframe_id') and keyframe_id
                and review.get('keyframe_id') != keyframe_id):
            return None
        return review
    if review.get('type') != 'keyframe' or review.get('keyframe_id') != keyframe_id:
        return None
    return review


def link_review(drama, db, row, review):
    """把本次打回写回意见记录（供 service.review_keyframe 在事务内调用）。"""
    return _link_opinion_review(drama, db, row, review)


def opinion_meta(row):
    """打回联动需要的意见摘要；意见编号与内部编号都带出，便于写入备注和回读。"""
    data = (row.data or {}) if row is not None else {}
    return {'opinion_id': row.id if row is not None else '',
            'opinion_code': data.get('opinion_code') or '',
            'target_type': data.get('target_type') or '',
            'target': data.get('target') or {}}


# 以下存量合并函数定义在文件后半段；查询时统一调用。
def query_opinions(drama, db, payload, *, short_ids=None):
    """合并查询：已存意见 + 关键帧/参考图存量备注 + 需求打回记录；同一条只计一次。"""
    payload = dict(payload or {})
    filters = _query_filters(payload, short_ids=short_ids, db=db)
    scope_info = _query_scope(drama, db, payload, filters, short_ids)
    project = scope_info['project']
    episode_id = scope_info['episode_id'] or None
    restrict = scope_info['restrict']
    legacy_ref = scope_info['legacy_ref']
    empty_reason = scope_info['empty_reason']
    context_episodes = scope_info['context_episodes']
    sc = _Scope(drama, db, project, context_episodes,
                scope_episode_id=episode_id if episode_id else None)

    stored_rows = []
    if not empty_reason and not legacy_ref:
        if restrict is not None:
            stored_rows = [restrict]
        else:
            rows = list(db.scalars(
                select(Entity).where(Entity.kind == OPINION_KIND, Entity.parent == project.id)
                .order_by(Entity.created.desc(), Entity.id.desc())))
            stored_rows = []
            for row in rows:
                if row.status == 'deleted':
                    continue
                if episode_id and (row.data or {}).get('episode_id') != episode_id:
                    continue
                stored_rows.append(row)
    items = []
    include_legacy = not (restrict is not None or filters.get('client_request_id')
                          or empty_reason)
    if not empty_reason:
        for row in stored_rows:
            if filters.get('target_type') and (row.data or {}).get('target_type') != filters['target_type']:
                continue
            items.append(_stored_item(sc, row))
        if include_legacy:
            items.extend(_legacy_items(sc, stored_rows, filters, include_plan_keys=bool(filters.get('plan_key'))))
    if legacy_ref:
        items = [item for item in items if item.get('repair_id') == legacy_ref]
        if not items:
            raise DramaError('NOT_FOUND', f'原意见记录 {legacy_ref} 已不存在或无法定位', 404,
                             field='opinion_id')
    if filters.get('plan_key'):
        _attach_plan_keys(sc, items)
    filtered = [item for item in items if _filter_item(item, filters)]
    filtered.sort(key=lambda item: (item.get('submitted_at') or '', item.get('created_at') or '',
                                    item.get('opinion_code') or '', item.get('repair_id') or '',
                                    item.get('opinion_id') or ''), reverse=True)
    total = len(filtered)
    offset = filters['offset']
    limit = filters['limit']
    page = filtered[offset:offset + limit]
    author_context = None if empty_reason else _author_context(drama, db, project, short_ids)
    for item in page:
        if author_context is not None:
            agents = author_context.get('agents') or []
            item['history_executor'] = agents
            item['history_executor_note'] = ('' if agents else '平台未记录历史执行人，无法核实')
        else:
            item['history_executor'] = []
            item['history_executor_note'] = '平台未记录历史执行人，无法核实'
    source_counts = {}
    for item in filtered:
        for source in item.get('sources') or [item.get('source') or '']:
            if source:
                source_counts[source] = source_counts.get(source, 0) + 1
    missing_links = []
    for item in page:
        for line in item.get('missing_links') or []:
            if line not in missing_links:
                missing_links.append(line)
    episode_row = sc.context(episode_id).episode if episode_id and sc.context(episode_id) else None
    scope_payload = {
        'project_id': project.id,
        'project_name': (project.data or {}).get('name') or '',
        'episode_id': episode_id,
        'episode_no': (episode_row.data or {}).get('no') if episode_row is not None else None,
        'episodes': [{'id': row.id, 'no': (row.data or {}).get('no'),
                      'title': (row.data or {}).get('title') or ''}
                     for row in (context_episodes if not restrict else context_episodes)],
        'scope': ('opinion' if restrict is not None else
                  ('legacy' if legacy_ref else ('episode' if episode_id else 'project'))),
        'legacy_merged': include_legacy,
        'stored_only': not include_legacy,
        'reference_locations_scope': 'project' if not episode_id else 'episode',
        'filters': {key: value for key, value in {
            'target_type': filters['target_type'] or None,
            'status': filters['status'],
            'request_id': filters['request_id'] or None,
            'image_no': filters['image_no'] or None,
            'segment_id': filters['segment_id'] or None,
            'shot': filters['shot'] or None,
            'frame': filters['frame'],
            'keyframe_id': filters['keyframe_id'] or None,
            'reference_asset_id': filters['reference_asset_id'] or None,
            'plan_key': filters['plan_key'] or None,
            'opinion_id': filters['opinion_ref'] or None,
            'client_request_id': filters['client_request_id'] or None,
        }.items() if value is not None},
        'readback': ({'opinion_id': filters['opinion_ref'],
                      'legacy': bool(legacy_ref)} if filters['opinion_ref'] else None),
        'missing_links': missing_links,
    }
    note = ('按项目/集范围合并已存意见、关键帧与参考图存量备注、图片需求打回记录；'
            '同一条意见按编号只计一次，同一打回在多张需求上的副本按关键帧/时间/操作人/原因/图片去重，'
            '不按文本相似合并。存量关键帧/参考图记录没有 OP 编号，用 repair_id 回读；'
            '状态：待处理=可继续处理，待返修=已有成品被明确打回，已处理=新版本已替换或已确认；'
            '未指定状态时一并返回新提交的待处理意见；目标缺失或版本变化会另标 target_missing/target_changed。')
    if empty_reason == 'client_request_id':
        note = ('没有找到该请求编号对应的意见，可能尚未保存成功；请按请求编号重试回读，或保留原文重新提交。'
                + note)
    return {
        'project_id': project.id,
        'episode_id': episode_id,
        'count': len(page),
        'total': total,
        'limit': limit,
        'offset': offset,
        'has_more': offset + len(page) < total,
        'items': page,
        'author_context': author_context,
        'scope': scope_payload,
        'sources': source_counts,
        'status_options': list(UNIFIED_STATUS_OPTIONS),
        'target_types': list(TARGET_TYPES),
        'target_type_labels': dict(TARGET_TYPE_LABELS),
        'status_labels': dict(STATE_LABELS),
        'note': note,
    }
