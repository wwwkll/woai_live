"""集级剪辑时间线：初始化、增量同步与整体保存，供剧情剪辑页面使用。

条目只引用素材（采用视频、声音方案片段），保存入出点、位置、音量、变速与效果参数；
切分产物不回写分镜段。初始化只执行一次，再次执行视为重置，必须显式确认。
所有读写由页面操作触发，没有定时任务，不轮询数据库。
"""
import copy
import time

from fastapi import APIRouter

from ..database import Entity, uid
from .. import media
from . import sound
from .service import DramaError, ordered_segment_rows
from .timeline import build as build_timeline

KIND = 'drama_edit_timeline'
AUDIO_TRACK_SUGGEST = 8
MIN_CLIP = 0.2
SPEED_RANGE = (0.1, 10.0)
KEYFRAME_PROPS = ('x', 'y', 'scale', 'rotation', 'alpha')


def edit_id(episode_id):
    return 'edit-' + episode_id


def _episode(db, episode_id):
    row = db.get(Entity, episode_id)
    if row is None or row.kind != 'drama_episode' or row.status == 'deleted':
        raise DramaError('NOT_FOUND', '集不存在', 404)
    return row


def _stored(db, episode_id):
    row = db.get(Entity, edit_id(episode_id))
    return row if row is not None and row.kind == KIND and row.status != 'deleted' else None


def _video_duration(db, store, asset_id):
    """探测素材真实时长（秒）；读不到时返回 None，由调用方回退规划时长。"""
    asset = db.get(Entity, asset_id) if asset_id else None
    if asset is None or asset.status in ('removed', 'deleted') or not asset.data.get('media_key'):
        return None
    try:
        return float(media.probe(store.path(asset.data['media_key']))['duration'])
    except Exception:
        return None


def _number(value, field, default=0.0, minimum=None, maximum=None):
    if value in (None, ''):
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise DramaError('INVALID_ARGUMENT', field + ' 必须是数字', field=field) from None
    if minimum is not None and number < minimum:
        raise DramaError('INVALID_ARGUMENT', field + ' 不能小于 %s' % minimum, field=field)
    if maximum is not None and number > maximum:
        raise DramaError('INVALID_ARGUMENT', field + ' 不能大于 %s' % maximum, field=field)
    return number


def _text(value, field, limit=200):
    return str(value or '').strip()[:limit]


def _materialize_item(track_id, kind, raw):
    """把前端条目折叠成本库保存结构；数值边界在这里统一校验。"""
    transform = raw.get('transform') or {}
    return {
        'id': _text(raw.get('id'), 'id', 40) or uid(),
        'track_id': track_id, 'kind': kind,
        'segment_id': _text(raw.get('segment_id'), 'segment_id', 60),
        'audio_clip_id': _text(raw.get('audio_clip_id'), 'audio_clip_id', 60),
        'asset_id': _text(raw.get('asset_id'), 'asset_id', 80),
        'label': _text(raw.get('label'), 'label', 120),
        'text': _text(raw.get('text'), 'text', 4000),
        'duration': _number(raw.get('duration'), 'duration', 0.0, 0.0),
        'in': _number(raw.get('in'), 'in', 0.0, 0.0),
        'out': _number(raw.get('out'), 'out', 0.0, 0.0),
        'position': _number(raw.get('position'), 'position', 0.0, 0.0),
        'volume': _number(raw.get('volume', 1.0), 'volume', 1.0, 0.0, 2.0),
        'muted': bool(raw.get('muted')),
        'speed': _number(raw.get('speed', 1.0), 'speed', 1.0, *SPEED_RANGE),
        'fade_in': _number(raw.get('fade_in'), 'fade_in', 0.0, 0.0),
        'fade_out': _number(raw.get('fade_out'), 'fade_out', 0.0, 0.0),
        'transform': {
            'x': _number(transform.get('x'), 'transform.x', 0.0),
            'y': _number(transform.get('y'), 'transform.y', 0.0),
            'scale': _number(transform.get('scale'), 'transform.scale', 1.0),
            'rotation': _number(transform.get('rotation'), 'transform.rotation', 0.0),
            'alpha': _number(transform.get('alpha'), 'transform.alpha', 1.0, 0.0, 1.0),
        },
        'keyframes': _keyframes(raw.get('keyframes') or []),
        'transition': _text(raw.get('transition'), 'transition', 80),
        'transition_duration': _number(raw.get('transition_duration'),
                                       'transition_duration', 0.0, 0.0, 5.0),
        'filter_name': _text(raw.get('filter_name'), 'filter_name', 80),
        'placeholder': bool(raw.get('placeholder')),
    }


def _keyframes(values):
    if not isinstance(values, list):
        raise DramaError('INVALID_ARGUMENT', '关键帧必须是列表', field='keyframes')
    for value in values:
        if not isinstance(value, dict) or value.get('prop') not in KEYFRAME_PROPS:
            raise DramaError('INVALID_ARGUMENT', '关键帧属性只能是 %s'
                             % '/'.join(KEYFRAME_PROPS), field='keyframes.prop')
        _number(value.get('time'), 'keyframes.time', 0.0, 0.0)
        _number(value.get('value'), 'keyframes.value', 0.0)
    return copy.deepcopy(values)


def _placeholder_video(segment, cursor):
    """缺视频时分镜占位：黑场，时长取分镜预计时长，最短 0.2 秒。"""
    expected = float(segment.data.get('duration') or 0)
    return {'segment_id': segment.id, 'asset_id': '', 'placeholder': True,
            'label': '第%s段占位' % segment.data.get('no'),
            'in': 0.0, 'out': max(MIN_CLIP, expected), 'position': cursor, 'speed': 1.0}


def _real_out(db, store, clip):
    """采用视频的真实取用出点：受素材时长截断；探测不到时按规划时间。"""
    real = _video_duration(db, store, clip['asset_id'])
    out = float(clip['out'] or 0)
    if real is not None:
        out = min(out, real)
    return max(MIN_CLIP, out - float(clip['in'] or 0)) + float(clip['in'] or 0)


def segment_no(db, segment_id):
    row = db.get(Entity, segment_id)
    return row.data.get('no') if row and row.kind == 'drama_segment' else '?'


class EditService:
    def __init__(self, service):
        self.service = service
        self.store = service.store

    # ---------------------------------------------------------------- 声音方案取用

    def _plan_tracks(self, db, episode_id):
        """返回声音方案按音轨分组的、带分镜锚点的片段；未建方案返回空。"""
        row = db.get(Entity, sound.plan_id(episode_id))
        if row is None or row.kind != sound.PLAN_KIND or row.status == 'deleted':
            return []
        names = {item.get('id'): item.get('name') for item in row.data.get('tracks') or []}
        groups = {}
        clips = [item for item in row.data.get('clips') or [] if item.get('segment_id')]
        for item in sorted(clips, key=lambda x: (float(x.get('start_ms') or 0),
                                                 float(x.get('end_ms') or 0))):
            groups.setdefault(item.get('track_id') or 'audio-1', []).append(item)
        return [{'name': names.get(key) or '音频轨 %d' % (index + 1), 'clips': items}
                for index, (key, items) in enumerate(groups.items())]

    def _audio_track_id(self, tracks, index):
        """第 index 组声音方案对应的音轨编号；缺轨时先造一条空轨。"""
        audio = [track for track in tracks if track.get('type') == 'audio']
        if index < len(audio):
            return audio[index]['id']
        track_id = 'audio-%d' % (index + 1)
        tracks.append({'id': track_id, 'type': 'audio', 'name': '音频轨 %d' % (index + 1),
                       'volume': 1.0, 'muted': False, 'order': len(tracks)})
        return track_id

    # ---------------------------------------------------------------- 初始化

    def _init_plan_items(self, db, episode_id):
        """按需求 4.2 构造条目（不写库）：视频按分镜、音频按声音方案、字幕镜像段台词。"""
        segments, _ = ordered_segment_rows(self.service.db, db, episode_id)
        view = build_timeline(self.service, db, episode_id)
        by_segment = {clip['segment_id']: clip for clip in view['clips']}
        video_items, subtitle_items = [], []
        cursor = 0.0
        for segment in segments:
            clip = by_segment.get(segment.id)
            chosen = _placeholder_video(segment, cursor)
            if clip and clip['asset_id']:
                chosen = {'segment_id': segment.id, 'asset_id': clip['asset_id'],
                          'label': '第%s段' % segment.data.get('no'), 'placeholder': False,
                          'in': float(clip['in'] or 0),
                          'out': _real_out(db, self.store, clip),
                          'position': cursor, 'speed': 1.0}
            video_items.append(chosen)
            if (segment.data.get('dialogue') or '').strip():
                subtitle_items.append({'segment_id': segment.id,
                                       'text': segment.data['dialogue'].strip(),
                                       'position': cursor,
                                       'duration': chosen['out'] - chosen['in']})
            cursor += chosen['out'] - chosen['in']
        audio_items, audio_tracks = [], []
        for index, group in enumerate(self._plan_tracks(db, episode_id)):
            track_id = 'audio-%d' % (index + 1)
            audio_tracks.append({'id': track_id, 'type': 'audio',
                                 'name': group['name'], 'volume': 1.0, 'muted': False,
                                 'order': index})
            audio_cursor = 0.0
            for clip in group['clips']:
                span = max(MIN_CLIP, (float(clip.get('end_ms') or 0)
                                      - float(clip.get('start_ms') or 0)) / 1000.0)
                audio_items.append({'segment_id': clip.get('segment_id'),
                                    'audio_clip_id': clip.get('id'),
                                    'track_index': index,
                                    'asset_id': clip.get('generated_media_key') or '',
                                    'placeholder': not clip.get('generated_media_key'),
                                    'label': clip.get('name') or '音频片段',
                                    'in': 0.0, 'out': span,
                                    'position': audio_cursor, 'speed': 1.0})
                audio_cursor += span
        base_tracks = [{'id': 'video-1', 'type': 'video', 'name': '视频轨', 'volume': 1.0,
                        'muted': False, 'order': 0},
                       {'id': 'subtitle-1', 'type': 'subtitle', 'name': '字幕', 'volume': 1.0,
                        'muted': False, 'order': 1}]
        return {'title': _episode(db, episode_id).data.get('title'),
                'tracks': base_tracks + audio_tracks,
                'videos': video_items, 'audios': audio_items,
                'subtitles': subtitle_items,
                'reset': _stored(db, episode_id) is not None}

    def plan_initialize(self, db, episode_id):
        plan = self._init_plan_items(db, episode_id)
        return {
            'episode_id': episode_id, 'title': plan['title'],
            'segments': len({item.get('segment_id') for item in plan['videos']}),
            'videos': len(plan['videos']), 'audios': len(plan['audios']),
            'placeholders': (sum(1 for item in plan['videos'] if item['placeholder'])
                             + sum(1 for item in plan['audios'] if item['placeholder'])),
            'reset': plan['reset'],
        }

    def initialize(self, db, episode_id, confirm=False):
        """confirm=True 才真正执行初始化；未确认只返回确认计划（计划里带 reset 标记）。"""
        if not confirm:
            return {**self.plan_initialize(db, episode_id), 'executed': False}
        plan = self._init_plan_items(db, episode_id)
        row = _stored(db, episode_id)
        tracks = copy.deepcopy(plan['tracks'])
        video_entries = [_materialize_item('video-1', 'video', item)
                         for item in plan['videos']]
        audio_entries = []
        for item in plan['audios']:
            track_id = self._audio_track_id(tracks, int(item.get('track_index') or 0))
            audio_entries.append(_materialize_item(track_id, 'audio', item))
        subtitle_entries = [_materialize_item('subtitle-1', 'subtitle', item)
                            for item in plan['subtitles']]
        for entry, raw in zip(subtitle_entries, plan['subtitles']):
            entry['duration'] = raw['duration']
        items = video_entries + audio_entries + subtitle_entries
        data = {'title': plan['title'], 'tracks': tracks, 'items': items,
                'initialized': True,
                'init': {'time': time.strftime('%Y-%m-%d %H:%M:%S'),
                         'segments': len({item.get('segment_id') for item in plan['videos']}),
                         'videos': len(plan['videos']), 'audios': len(plan['audios']),
                         'subtitles': len(plan['subtitles']),
                         'placeholders': sum(1 for item in items if item.get('placeholder'))},
                'revision': int((row.data if row else {}).get('revision') or 0) + 1}
        if row is None:
            self.service.db.add(db, KIND, data, 'active', id=edit_id(episode_id),
                                parent=episode_id)
        else:
            self.service.db.change(row, data)
        return self.view(db, episode_id)

    # ---------------------------------------------------------------- 增量同步

    def sync(self, db, episode_id):
        """按增量规则对已初始化时间线核对：不重排、不删除用户条目，只换来源或转占位。"""
        row = _stored(db, episode_id)
        if row is None:
            raise DramaError('EDIT_NOT_INITIALIZED', '本集还没有初始化剪辑时间线', 404)
        segments, _ = ordered_segment_rows(self.service.db, db, episode_id)
        segment_ids = {item.id for item in segments}
        by_segment = {clip['segment_id']: clip
                      for clip in build_timeline(self.service, db, episode_id)['clips']}
        plan_tracks = self._plan_tracks(db, episode_id)
        plan_clips = {clip['id']: clip
                      for group in plan_tracks for clip in group['clips']}

        data = copy.deepcopy(row.data)
        items = data['items']
        notices = []
        removed = 0
        for item in list(items):
            if item.get('segment_id') and item['segment_id'] not in segment_ids:
                items.remove(item)
                removed += 1
            elif item.get('audio_clip_id') and item['audio_clip_id'] not in plan_clips:
                if not item.get('placeholder'):
                    item['asset_id'] = ''
                    item['placeholder'] = True
                    notices.append('声音规划「%s」已删除，条目转为占位'
                                   % (item.get('label') or '音频'))
        if removed:
            notices.append('已删除 %d 个分镜的条目' % removed)

        bound = {item['segment_id'] for item in items if item.get('segment_id')}
        video_end = max([item.get('position', 0) + item.get('out', 0) - item.get('in', 0)
                         for item in items if item.get('track_id') == 'video-1'] or [0.0])
        appended = []
        for segment in segments:
            if segment.id in bound:
                continue
            clip = by_segment.get(segment.id)
            video_start = video_end
            if clip and clip['asset_id']:
                video = {'segment_id': segment.id, 'asset_id': clip['asset_id'],
                         'label': '第%s段' % segment.data.get('no'), 'placeholder': False,
                         'in': float(clip['in'] or 0), 'out': _real_out(db, self.store, clip),
                         'position': video_start, 'speed': 1.0}
            else:
                video = _placeholder_video(segment, video_start)
            appended.append(('video-1', video))
            video_end += video['out'] - video['in']
            if (segment.data.get('dialogue') or '').strip():
                appended.append(('subtitle-1', {
                    'segment_id': segment.id,
                    'text': segment.data['dialogue'].strip(),
                    'position': video_start, 'duration': video['out'] - video['in']}))
            for index, group in enumerate(plan_tracks):
                track_id = self._audio_track_id(data['tracks'], index)
                audio_end = max([item.get('position', 0) + item.get('out', 0) - item.get('in', 0)
                                 for item in items + [entry for _, entry in appended]
                                 if item.get('track_id') == track_id] or [0.0])
                for clip in group['clips']:
                    if clip.get('segment_id') != segment.id:
                        continue
                    span = max(MIN_CLIP, (float(clip.get('end_ms') or 0)
                                          - float(clip.get('start_ms') or 0)) / 1000.0)
                    appended.append((track_id, {
                        'segment_id': segment.id, 'audio_clip_id': clip.get('id'),
                        'placeholder': not clip.get('generated_media_key'),
                        'asset_id': clip.get('generated_media_key') or '',
                        'label': clip.get('name') or '音频片段',
                        'in': 0.0, 'out': span, 'position': audio_end, 'speed': 1.0}))
                    audio_end += span
        for track_id, entry in appended:
            items.append(_materialize_item(track_id,
                                           'video' if track_id == 'video-1'
                                           else ('subtitle' if track_id == 'subtitle-1'
                                                 else 'audio'), entry))
        if appended:
            notices.append('新分镜已在末尾追加 %d 个条目' % len(appended))

        # 采用视频变化或失效：条目位置与入出点保留，只换来源；无可用视频转占位。
        mutated = False
        for item in [entry for entry in items if entry.get('track_id') == 'video-1']:
            clip = by_segment.get(item.get('segment_id'))
            if clip is None:
                continue
            if item.get('placeholder'):
                if clip['asset_id']:
                    _fill_video(db, self.store, item, clip)
                    mutated = True
                    notices.append('第%s段视频已生成，条目就地换入'
                                   % segment_no(db, item['segment_id']))
                continue
            if clip['asset_id'] and clip['asset_id'] != item.get('asset_id'):
                real = _video_duration(db, self.store, clip['asset_id'])
                if real is not None and item['in'] > real:
                    item['out'] = max(MIN_CLIP, real)
                    item['asset_id'] = clip['asset_id']
                    notices.append('第%s段换入的新视频更短，出点已截断'
                                   % segment_no(db, item['segment_id']))
                else:
                    item['asset_id'] = clip['asset_id']
                mutated = True
            elif not clip['asset_id']:
                item['asset_id'] = ''
                item['placeholder'] = True
                notices.append('第%s段已无可用视频，条目转为占位'
                               % segment_no(db, item['segment_id']))
                mutated = True
        for item in [entry for entry in items if entry.get('kind') == 'audio']:
            clip = plan_clips.get(item.get('audio_clip_id'))
            if clip is not None and item.get('placeholder') and clip.get('generated_media_key'):
                item['asset_id'] = clip['generated_media_key']
                item['placeholder'] = False
                mutated = True
                notices.append('音频「%s」已生成，就地换入' % (clip.get('name') or '音频'))

        if notices or mutated:
            data['revision'] = int(data.get('revision') or 0) + 1
            self.service.db.change(row, data)
        return self.view(db, episode_id, extra_notices=notices)

    # ---------------------------------------------------------------- 读取与保存

    def view(self, db, episode_id, extra_notices=None):
        row = _stored(db, episode_id)
        if row is None:
            return {'episode_id': episode_id, 'initialized': False, 'revision': 0,
                    'tracks': [], 'items': [], 'notices': extra_notices or [],
                    'init': {},
                    'summary': {'videos': 0, 'audios': 0, 'subtitles': 0,
                                'placeholders': 0, 'duration': 0.0}}
        data = copy.deepcopy(row.data)
        items = data.get('items') or []
        assets = {}
        for asset_id in {item.get('asset_id') for item in items if item.get('asset_id')}:
            asset = db.get(Entity, asset_id)
            if asset is not None and asset.status not in ('removed', 'deleted'):
                assets[asset_id] = asset
        resolved = []
        for item in items:
            entry = dict(item)
            asset = assets.get(item.get('asset_id'))
            if item.get('kind') == 'audio':
                entry['available'] = asset is not None or bool(
                    item.get('audio_clip_id') and not item.get('placeholder'))
                entry['preview_url'] = ('/api/drama/assets/%s/file' % asset.id
                                        if asset is not None else '')
            elif item.get('track_id') == 'video-1':
                entry['available'] = asset is not None
                entry['preview_url'] = ('/api/drama/assets/%s/file' % asset.id
                                        if asset is not None else '')
            else:
                entry['available'] = (asset is not None or bool(item.get('text'))
                                      or bool(item.get('audio_clip_id')
                                              and not item.get('placeholder')))
            resolved.append(entry)
        audio_tracks = [track for track in data['tracks'] or [] if track.get('type') == 'audio']
        notices = list(extra_notices or [])
        if len(audio_tracks) > AUDIO_TRACK_SUGGEST:
            notices.append('音频轨已超过建议上限 %d 条，可能影响性能' % AUDIO_TRACK_SUGGEST)
        return {
            'episode_id': episode_id, 'initialized': bool(data.get('initialized')),
            'revision': int(data.get('revision') or 0), 'title': data.get('title') or '',
            'tracks': data.get('tracks') or [], 'items': resolved,
            'notices': notices, 'init': data.get('init') or {},
            'duration': max([item.get('position', 0) + item.get('out', 0) - item.get('in', 0)
                             for item in items if item.get('track_id') == 'video-1'] or [0.0]),
            'summary': {
                'videos': sum(1 for item in items if item.get('track_id') == 'video-1'),
                'audios': sum(1 for item in items if item.get('kind') == 'audio'),
                'subtitles': sum(1 for item in items if item.get('kind') == 'subtitle'),
                'placeholders': sum(1 for item in items if item.get('placeholder')),
            },
            'audio_tracks_warning': ('音频轨已超过建议上限 %d 条' % AUDIO_TRACK_SUGGEST
                                     if len(audio_tracks) > AUDIO_TRACK_SUGGEST else ''),
        }

    def save(self, db, episode_id, payload):
        """整体替换保存：带 revision 做冲突校验，通过后自增并落库。"""
        row = _stored(db, episode_id)
        if row is None:
            raise DramaError('EDIT_NOT_INITIALIZED', '本集还没有初始化剪辑时间线', 404)
        revision = int(payload.get('revision') or 0)
        if revision != int(row.data.get('revision') or 0):
            raise DramaError('EDIT_VERSION_CONFLICT',
                             '时间线已在其他页面被修改，请刷新后重试', 409)
        tracks, items = self._normalize(payload)
        warnings = []
        audio_count = sum(1 for track in tracks if track.get('type') == 'audio')
        if audio_count > AUDIO_TRACK_SUGGEST:
            warnings.append('音频轨已超过建议上限 %d 条，可能影响性能' % AUDIO_TRACK_SUGGEST)
        data = copy.deepcopy(row.data)
        data.update({'tracks': tracks, 'items': items,
                     'revision': revision + 1, 'initialized': True})
        self.service.db.change(row, data)
        view = self.view(db, episode_id, extra_notices=['时间线已保存'])
        if warnings:
            view['audio_tracks_warning'] = warnings[0]
        return view

    def _normalize(self, payload):
        tracks = payload.get('tracks')
        if not isinstance(tracks, list) or not tracks:
            raise DramaError('INVALID_ARGUMENT', '轨道列表不能为空', field='tracks')
        if (sum(1 for track in tracks if track.get('type') == 'video') > 1
                or sum(1 for track in tracks if track.get('type') == 'subtitle') > 1):
            raise DramaError('INVALID_ARGUMENT', '视频轨和字幕轨最多各一条', field='tracks')
        seen = set()
        for track in tracks:
            if track.get('type') not in ('video', 'audio', 'subtitle'):
                raise DramaError('INVALID_ARGUMENT', '轨道类型必须是 video/audio/subtitle',
                                 field='tracks')
            track_id = _text(track.get('id'), 'tracks[].id', 80)
            if not track_id or track_id in seen:
                raise DramaError('INVALID_ARGUMENT', '轨道编号缺失或重复',
                                 field='tracks', reason=track_id or '(空)')
            seen.add(track_id)
        items = payload.get('items')
        if not isinstance(items, list):
            raise DramaError('INVALID_ARGUMENT', '条目列表不能为空', field='items')
        track_types = {track['id']: track['type'] for track in tracks}
        kind_by_type = {'video': 'video', 'audio': 'audio', 'subtitle': 'subtitle'}
        normalized = []
        for raw in items:
            if not isinstance(raw, dict):
                raise DramaError('INVALID_ARGUMENT', '条目必须是对象', field='items')
            track_id = _text(raw.get('track_id'), 'items[].track_id', 80)
            if track_id not in track_types:
                raise DramaError('INVALID_ARGUMENT', '条目挂在不存在的轨道上',
                                 field='track_id', reason=track_id)
            entry = _materialize_item(track_id, kind_by_type[track_types[track_id]], raw)
            if entry['kind'] == 'subtitle':
                if not entry['text']:
                    raise DramaError('INVALID_ARGUMENT', '字幕条目必须有文本',
                                     field='items.text')
            elif round(entry['out'] - entry['in'], 4) < MIN_CLIP:
                raise DramaError('INVALID_ARGUMENT',
                                 '条目时长不能小于 %s 秒' % MIN_CLIP, field='items')
            normalized.append(entry)
        return copy.deepcopy(tracks), normalized


def _fill_video(db, store, item, clip):
    """占位视频条目就地换成实际视频：位置不变，仅时长按素材真实时长收口。"""
    span = item['out'] - item['in']
    real = _video_duration(db, store, clip['asset_id'])
    if real is not None and clip['in'] > 0 and span > real - clip['in']:
        span = max(MIN_CLIP, real - clip['in'])
    elif real is not None and clip['in'] <= 0 and span > real:
        span = max(MIN_CLIP, real)
    item.update({'asset_id': clip['asset_id'], 'placeholder': False,
                 'in': float(clip['in'] or 0), 'out': float(clip['in'] or 0) + span})


def create_router(service):
    """挂 /api/drama 下的剪辑时间线路由；保存带版本冲突校验。"""
    edit = EditService(service)
    api = APIRouter(prefix='/api/drama')

    @api.get('/episodes/{episode_id}/edit-timeline')
    def get_edit_timeline(episode_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': edit.view(db, episode_id)}

    @api.post('/episodes/{episode_id}/edit-timeline/initialize')
    def initialize(episode_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            _episode(db, episode_id)
            if (payload or {}).get('confirm'):
                return {'ok': True, 'data': edit.initialize(db, episode_id, confirm=True)}
            plan = edit.plan_initialize(db, episode_id)
            return {'ok': True, 'data': {**plan, 'executed': False}}

    @api.post('/episodes/{episode_id}/edit-timeline/sync')
    def sync(episode_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': edit.sync(db, episode_id)}

    @api.put('/episodes/{episode_id}/edit-timeline')
    def save_edit_timeline(episode_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            _episode(db, episode_id)
            return {'ok': True, 'data': edit.save(db, episode_id, payload or {})}

    return api
