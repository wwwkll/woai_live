"""整集声音方案：多音轨片段、两步时间编排与音频生成。

第一步在导演/分镜阶段记录声音意图与预计位置；第二步采用剪辑后按真实时长编排。
方案保存在集级单份记录中，允许同类声音重叠。配乐、环境底声和后配音效可提交
平台音频工作流，结果先存为候选音频，确认采用前不覆盖已有音频；后配对白、旁白
不走该工作流，混音与音轨导出仍后置。
"""
import copy
import hashlib
import json
import re
import subprocess
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

from ..database import Entity, dump, uid
from ..media import ffmpeg
from .service import ASSET_UPLOAD_LIMIT, DramaError, alive, now_iso, validate_asset_profile

TZ = timezone(timedelta(hours=8))
PLAN_KIND = 'drama_sound_plan'
CATEGORIES = ('配乐', '环境底声', '后配对白', '旁白', '后配音效', '画内同步事件声')
CATEGORY_ALIASES = {
    'music': '配乐', 'ambience': '环境底声', 'environment': '环境底声',
    'dialogue': '后配对白', 'narration': '旁白', 'vo': '旁白',
    'sfx': '后配音效', 'sync': '画内同步事件声', 'sync_event': '画内同步事件声',
}
VOICE_CATEGORIES = ('后配对白', '旁白')
PROMPT_CATEGORIES = ('配乐', '环境底声', '后配音效')
# 当前音频工作流只处理这三类；对白与旁白不进入纯音乐工作流。
GENERATABLE = PROMPT_CATEGORIES
MAX_AUDIO_SECONDS = 150.0
# 生成与采用状态按片段保存，重新编辑时间或提示词时不能丢失已生成音频。
GENERATION_FIELDS = (
    'audio_prompt', 'audio_prompt_json', 'audio_prompt_at', 'audio_prompt_model',
    'audio_prompt_workflow', 'generation_status', 'generation_job_id', 'generation_error',
    'candidate_media_key', 'candidate_mime', 'candidate_size', 'candidate_filename',
    'candidate_checksum', 'candidate_duration_ms', 'generated_at',
    'adopted_media_key', 'adopted_mime', 'adopted_size', 'adopted_filename',
    'adopted_checksum', 'adopted_duration_ms', 'adopted_at',
)
TIME_BASES = ('estimate', 'timeline')
PLAN_STATUS = ('not_started', 'intent_draft', 'needs_timing', 'arranged', 'needs_check')
GENERATION_STATUS = ('not_connected', 'planned', 'needs_check', 'pending_generation',
                     'generated', 'adopted', 'failed')
MAX_CLIPS = 500
VOICE_REVERB_PRESETS = {'light': 0.2, 'medium': 0.4, 'strong': 0.6}


def character_voice_tracks(drama, db, project_id, profile_id, *, lock=False):
    query = select(Entity).where(Entity.id == profile_id)
    profile = validate_asset_profile(db.scalar(query.with_for_update() if lock else query), project_id)
    if profile.data['type'] != '人物':
        raise DramaError('INVALID_ARGUMENT', '原声和心声混响须关联人物档案')
    tracks = []
    for state in profile.data.get('states', {}).values():
        for ref in state.get('audio', []):
            asset = db.get(Entity, ref['asset_id'])
            if (asset and asset.kind == 'drama_asset' and asset.parent == project_id and asset.status == 'active'
                    and ref['media_key'] == asset.data.get('media_key') and str(asset.data.get('mime')).startswith('audio/')):
                tracks.append({**ref, 'state_id': state['id'], 'asset': dump(asset),
                               'file_url': f'/api/drama/assets/{asset.id}/file',
                               'source': asset.data.get('voice_reverb')})
    return tracks


def render_character_reverb(drama, db, project_id, payload):
    profile_id = payload.get('profile_id')
    source_id = payload.get('asset_id')
    state_id = payload.get('state_id')
    if not isinstance(source_id, str) or not source_id:
        raise DramaError('INVALID_ARGUMENT', '请填写采用的本人原声素材编号')
    source = db.scalar(select(Entity).where(Entity.id == source_id, Entity.parent == project_id).with_for_update())
    tracks = character_voice_tracks(drama, db, project_id, profile_id, lock=True)
    matching = [track for track in tracks if track['asset_id'] == source_id and not track['source']
                and (not state_id or state_id == track['state_id'])]
    states = {track['state_id'] for track in matching}
    if not matching:
        raise DramaError('NOT_FOUND', '该人物缺少可用的本人原声，请先补原声', 404)
    if len(states) != 1:
        raise DramaError('INVALID_ARGUMENT', '原声关联多个时间线节点，请指定采用状态')
    track = matching[0]
    if not source or source.status != 'active' or source.data.get('media_key') != track['media_key']:
        raise DramaError('CONFLICT', '原声文件已更新，请重新选择采用版本', 409)
    preset = payload.get('preset')
    strength = payload.get('strength', VOICE_REVERB_PRESETS.get(preset or 'medium') if isinstance(preset, (str, type(None))) else None)
    if ((preset is not None and (not isinstance(preset, str) or preset not in VOICE_REVERB_PRESETS))
            or (preset is not None and 'strength' in payload) or type(strength) not in (int, float)
            or not 0 < strength <= 0.8):
        raise DramaError('INVALID_ARGUMENT', '请选择混响预设，或提供大于 0 且不超过 0.8 的强度')
    source_format = {'audio/wav': 'wav', 'audio/mpeg': 'mp3'}.get(source.data['mime'])
    if not source_format:
        raise DramaError('INVALID_ARGUMENT', '混响原声须为 WAV 或 MP3')
    with tempfile.NamedTemporaryFile(suffix='.wav', delete=False) as output:
        path = Path(output.name)
    try:
        with drama.service.store.get(track['media_key']) as stream:
            sample = stream.read(ASSET_UPLOAD_LIMIT + 1)
        if not sample or len(sample) > ASSET_UPLOAD_LIMIT:
            raise DramaError('INVALID_ARGUMENT', '原声为空或超出素材大小限制')
        reverb = f'aecho=0.8:0.7:55|110|170:{strength:.9g}|{strength * .6:.9g}|{strength * .3:.9g}'
        subprocess.run([ffmpeg(), '-nostdin', '-v', 'error', '-f', source_format, '-i', 'pipe:0', '-map', '0:a:0',
                        '-af', reverb, '-c:a', 'pcm_s16le', '-y', str(path)], input=sample, stdout=subprocess.DEVNULL,
                       stderr=subprocess.PIPE, check=True, timeout=90)
        with path.open('rb') as stream:
            output = drama.service.store.put(stream, ASSET_UPLOAD_LIMIT)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise DramaError('AUDIO_PROCESSING_FAILED', '无法生成心声混响，请核对原声文件和大小', 409) from exc
    finally:
        path.unlink(missing_ok=True)
    owner = source.data.get('owner') or ''
    category = '配音' if owner in drama._role_names(db, project_id) else '其他声音'
    result = drama.create_asset(db, project_id, {'type': '声音', 'name': f"{source.data['name']} · 心声混响",
        'cat1': category, 'owner': owner if category == '配音' else '', 'desc': '以人物档案采用的本人原声生成混响音轨。',
        'profile_id': profile_id, 'state_id': track['state_id'], 'asset_purpose': '心声混响',
        'mime': 'audio/wav', 'media_key': output['key'], 'checksum': output['checksum'], 'input_name': 'voice-reverb.wav'})
    row = db.get(Entity, result['id'])
    drama.db.change(row, {**row.data, 'voice_reverb': {'asset_id': source.id, 'version': source.version,
                    'media_key': track['media_key'], 'preset': preset or ('medium' if 'strength' not in payload else None),
                    'strength': strength}})
    return dump(row)


def plan_id(episode_id):
    return 'sound-' + episode_id


def _seconds(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    match = re.match(r'\s*(\d+(?:\.\d+)?)', str(value or ''))
    return float(match.group(1)) if match else 0.0


def _int_ms(value, field, default=None):
    if value in (None, ''):
        return default
    if isinstance(value, bool):
        raise DramaError('INVALID_ARGUMENT', field + ' 必须是毫秒整数', field=field)
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        raise DramaError('INVALID_ARGUMENT', field + ' 必须是毫秒整数', field=field) from None
    if number < 0:
        raise DramaError('INVALID_ARGUMENT', field + ' 不能为负数', field=field)
    return number


def _text(value, field, limit=4000, required=False):
    text = str(value or '').strip()[:limit]
    if required and not text:
        raise DramaError('INVALID_ARGUMENT', field + ' 不能为空', field=field)
    return text


def _dict(value, field):
    """锚点等字段允许对象或 JSON 字符串；拒绝其他类型。"""
    if value in (None, ''):
        return {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise DramaError('INVALID_ARGUMENT', field + ' 必须是对象或 JSON 字符串',
                             field=field) from None
    if not isinstance(value, dict):
        raise DramaError('INVALID_ARGUMENT', field + ' 必须是对象', field=field)
    return value


def _fingerprint(clips):
    value = [{'segment_id': clip.get('segment_id'), 'asset_id': clip.get('asset_id'),
              'order': clip.get('segment_order'), 'in': clip.get('in'), 'out': clip.get('out'),
              'adopted': bool(clip.get('adopted'))} for clip in clips]
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True)
                          .encode('utf-8')).hexdigest()


def timeline_view(service, db, episode_id):
    from .timeline import build
    return build(service, db, episode_id)


def total_ms(view):
    value = 0
    for clip in view.get('clips') or []:
        if not clip.get('adopted'):
            continue
        start, end = float(clip.get('in') or 0), float(clip.get('out') or 0)
        value += int(round(max(0.0, end - start) * 1000))
    return value


def mark_timeline_changed(service, db, episode_id):
    """剪辑采用、换片或调序后，把已编排的声音片段标为待核对并保留旧秒数。"""
    row = db.get(Entity, plan_id(episode_id))
    if row is None or row.kind != PLAN_KIND or row.status == 'deleted':
        return
    data = copy.deepcopy(row.data)
    view = timeline_view(service, db, episode_id)
    fingerprint = _fingerprint(view.get('clips') or [])
    if data.get('timeline_fingerprint') == fingerprint:
        return
    data['timeline_fingerprint'] = fingerprint
    data['timeline_total_ms'] = total_ms(view)
    data['status'] = 'needs_check'
    data['updated_at'] = now_iso()
    for clip in data.get('clips') or []:
        clip['status'] = 'needs_check'
        clip['stale_reason'] = '剪辑采用版本已变化，请核对起止秒数与镜头锚点'
        clip['previous'] = {'start_ms': clip.get('start_ms'), 'end_ms': clip.get('end_ms')}
    service.db.change(row, data, 'needs_check')


class SoundService:
    def __init__(self, service):
        self.service = service
        self.db = service.db

    def _episode(self, db, episode_id):
        row = db.get(Entity, episode_id)
        if row is None or row.kind != 'drama_episode' or row.status == 'deleted':
            raise DramaError('NOT_FOUND', '集不存在', 404)
        return row

    def _project(self, db, project_id):
        row = db.get(Entity, project_id)
        if row is None or row.kind != 'drama_project' or row.status == 'deleted':
            raise DramaError('NOT_FOUND', '项目不存在', 404)
        return row

    def _plan(self, db, episode_id):
        row = db.get(Entity, plan_id(episode_id))
        if row is not None and (row.kind != PLAN_KIND or row.status == 'deleted'):
            row = None
        return row

    def _audio_workflow(self, db):
        """当前启用的音频工作流；没有登记时返回 None，由调用方给出可读提示。"""
        return next((row for row in self.service.db.list(db, 'drama_audio_workflow')
                     if row.status != 'deleted'), None)

    def _empty(self, episode, view):
        return {
            'id': plan_id(episode.id), 'episode_id': episode.id,
            'project_id': episode.parent,
            'status': 'not_started', 'time_basis': 'estimate', 'revision': 0,
            'version_no': 0, 'tracks': [], 'clips': [], 'notes': '',
            'timeline_total_ms': total_ms(view), 'timeline_stale': False,
            'timeline_fingerprint': _fingerprint(view.get('clips') or []),
            'source_versions': {}, 'updated_at': '',
        }

    def get_plan(self, db, episode_id):
        episode = self._episode(db, episode_id)
        view = timeline_view(self.service, db, episode_id)
        row = self._plan(db, episode_id)
        if row is None:
            result = self._empty(episode, view)
            result['version'] = 0
        else:
            result = copy.deepcopy(row.data)
            result['id'] = row.id
            result['revision'] = row.data.get('revision') or 1
            result['version'] = row.version
        result.setdefault('episode_id', episode.id)
        result.setdefault('project_id', episode.parent)
        result.setdefault('tracks', [])
        result.setdefault('clips', [])
        result.setdefault('notes', '')
        result.setdefault('time_basis', 'estimate')
        result.setdefault('version_no', 0)
        current = _fingerprint(view.get('clips') or [])
        stale = bool(result.get('timeline_fingerprint')
                     and result.get('timeline_fingerprint') != current)
        result['timeline_stale'] = stale
        result['timeline_total_ms'] = total_ms(view)
        if stale and result.get('time_basis') == 'timeline':
            result['status'] = 'needs_check'
            for clip in result['clips']:
                clip['status'] = 'needs_check'
                clip.setdefault('stale_reason', '剪辑采用版本已变化，请核对起止秒数与镜头锚点')
        result['status'] = self._plan_status(result)
        workflow = self._audio_workflow(db)
        result['generation'] = {
            'connected': workflow is not None,
            'workflow_id': workflow.id if workflow is not None else '',
            'workflow_name': (workflow.data.get('name') or '') if workflow is not None else '',
            'categories': list(GENERATABLE),
            'max_seconds': MAX_AUDIO_SECONDS,
            'message': '可提交配乐、环境底声和后配音效生成；对白与旁白不走当前音频工作流'
                       if workflow is not None
                       else '没有启用音频工作流；请先在资源生成类型里登记纯音乐工作流',
        }
        result['timeline'] = {
            'adopted': view.get('adopted') or 0,
            'missing': view.get('missing') or 0,
            'clips': [{'segment_id': clip['segment_id'], 'segment_no': clip['segment_no'],
                       'order': clip['segment_order'], 'duration': clip['duration'],
                       'in': clip['in'], 'out': clip['out'], 'adopted': clip['adopted'],
                       'asset_id': clip.get('asset_id') or '',
                       'prompt_pid': clip.get('prompt_pid') or ''}
                      for clip in view.get('clips') or []],
        }
        result['issues'] = self.validate(result)
        return result

    @staticmethod
    def _plan_status(plan):
        clips = plan.get('clips') or []
        if not clips:
            return 'not_started'
        if any(clip.get('status') == 'needs_check' for clip in clips):
            return 'needs_check'
        if plan.get('time_basis') == 'timeline':
            return 'arranged'
        return 'needs_timing' if any(clip.get('start_ms') is not None for clip in clips) \
            else 'intent_draft'

    # ------------------------------------------------------------ 保存
    def save_draft(self, db, episode_id, payload):
        episode = self._episode(db, episode_id)
        view = timeline_view(self.service, db, episode_id)
        row = self._plan(db, episode_id)
        data = copy.deepcopy(row.data) if row is not None else self._empty(episode, view)
        data.pop('issues', None)
        data.pop('timeline', None)
        data.pop('generation', None)
        data['id'] = plan_id(episode_id)
        data['episode_id'] = episode_id
        data['project_id'] = episode.parent
        if payload.get('version') is not None and row is not None \
                and int(payload['version']) != row.version:
            raise DramaError('VERSION_CONFLICT', '声音方案已被修改，请刷新后重试', 409)
        if 'time_basis' in payload:
            basis = payload.get('time_basis')
            if basis not in TIME_BASES:
                raise DramaError('INVALID_ARGUMENT', 'time_basis 只能是 estimate 或 timeline',
                                 field='time_basis')
            data['time_basis'] = basis
        if 'notes' in payload:
            data['notes'] = _text(payload.get('notes'), 'notes', 4000)
        if 'source_versions' in payload:
            data['source_versions'] = dict(payload.get('source_versions') or {})
        if 'tracks' in payload:
            data['tracks'] = self._normalize_tracks(payload.get('tracks') or [])
        data['timeline_fingerprint'] = _fingerprint(view.get('clips') or [])
        data['timeline_total_ms'] = total_ms(view) or int(
            round(_seconds(episode.data.get('duration')) * 1000))
        data['updated_at'] = now_iso()
        data['status'] = self._plan_status(data)
        if row is None:
            self.db.add(db, PLAN_KIND, data, 'active', id=plan_id(episode_id),
                        parent=episode_id)
        else:
            data['revision'] = int(row.data.get('revision') or 1) + 1
            self.db.change(row, data, 'active')
        return self.get_plan(db, episode_id)

    def _normalize_tracks(self, tracks):
        result = []
        seen = set()
        for index, item in enumerate(tracks):
            if not isinstance(item, dict):
                continue
            track_id = str(item.get('id') or '') or uid()
            if track_id in seen:
                raise DramaError('DUPLICATE', '音轨编号重复', field='tracks')
            seen.add(track_id)
            category = self._category(item.get('category') or item.get('kind') or '')
            result.append({'id': track_id, 'name': _text(item.get('name'), 'track.name', 80)
                           or ('%s轨' % (category or '声音')),
                           'category': category, 'order': int(item.get('order') or index),
                           'volume': float(item.get('volume') or 1),
                           'muted': bool(item.get('muted'))})
        result.sort(key=lambda item: item['order'])
        return result

    @staticmethod
    def _category(value):
        text = str(value or '').strip()
        text = CATEGORY_ALIASES.get(text, text)
        if text and text not in CATEGORIES:
            raise DramaError('INVALID_ARGUMENT', '未知声音类别：' + text,
                             field='category', allowed_values=list(CATEGORIES))
        return text

    def _track_for(self, data, category):
        tracks = data.setdefault('tracks', [])
        for track in tracks:
            if not track.get('category') or track.get('category') == category:
                track.setdefault('category', category)
                return track
        track = {'id': uid(), 'name': (category or '声音') + '轨', 'category': category,
                  'order': len(tracks), 'volume': 1, 'muted': False}
        tracks.append(track)
        return track

    def create_clip(self, db, episode_id, payload):
        episode = self._episode(db, episode_id)
        view = timeline_view(self.service, db, episode_id)
        row = self._plan(db, episode_id)
        data = copy.deepcopy(row.data) if row is not None else self._empty(episode, view)
        clips = data.setdefault('clips', [])
        if len(clips) >= MAX_CLIPS:
            raise DramaError('INVALID_ARGUMENT', '单集声音片段最多 %d 条' % MAX_CLIPS)
        clip = self._clip_payload(data, payload, existing=None)
        clip['id'] = uid()
        clips.append(clip)
        self._persist(db, episode_id, data, row)
        return clip

    def update_clip(self, db, episode_id, clip_id, payload):
        row = self._plan(db, episode_id)
        if row is None:
            raise DramaError('NOT_FOUND', '声音方案不存在', 404)
        data = copy.deepcopy(row.data)
        clip = next((item for item in data.get('clips') or [] if item.get('id') == clip_id), None)
        if clip is None:
            raise DramaError('NOT_FOUND', '声音片段不存在', 404)
        if payload.get('version') is not None and int(payload['version']) != row.version:
            raise DramaError('VERSION_CONFLICT', '声音方案已被修改，请刷新后重试', 409)
        updated = self._clip_payload(data, {**clip, **payload}, existing=clip)
        clip.clear()
        clip.update(updated)
        self._persist(db, episode_id, data, row)
        return clip

    def delete_clip(self, db, episode_id, clip_id):
        row = self._plan(db, episode_id)
        if row is None:
            raise DramaError('NOT_FOUND', '声音方案不存在', 404)
        data = copy.deepcopy(row.data)
        before = len(data.get('clips') or [])
        data['clips'] = [item for item in data.get('clips') or []
                         if item.get('id') != clip_id]
        if len(data['clips']) == before:
            raise DramaError('NOT_FOUND', '声音片段不存在', 404)
        self._persist(db, episode_id, data, row)
        return {'id': clip_id, 'deleted': True}

    def _clip_payload(self, data, payload, existing):
        category = self._category(payload.get('category') or (existing or {}).get('category')
                                  or '配乐')
        track_id = payload.get('track_id') or (existing or {}).get('track_id')
        track = next((item for item in data.get('tracks') or []
                      if item.get('id') == track_id), None)
        if track is None:
            track = self._track_for(data, category)
            track_id = track['id']
        start_value = payload.get('start_ms')
        if start_value in (None, '') and payload.get('start') not in (None, ''):
            start_value = _seconds(payload.get('start')) * 1000
        if start_value in (None, ''):
            start_value = (existing or {}).get('start_ms')
        start = _int_ms(start_value, 'start_ms', 0)
        duration_value = payload.get('duration_ms')
        if duration_value in (None, '') and payload.get('duration') not in (None, ''):
            duration_value = _seconds(payload.get('duration')) * 1000
        end_value = payload.get('end_ms')
        if end_value in (None, '') and payload.get('end') not in (None, ''):
            end_value = _seconds(payload.get('end')) * 1000
        if end_value in (None, '') and duration_value not in (None, ''):
            end_value = start + _int_ms(duration_value, 'duration_ms', 0)
        if end_value in (None, ''):
            end_value = (existing or {}).get('end_ms')
        end = _int_ms(end_value, 'end_ms', start + 1000)
        if end <= start:
            raise DramaError('INVALID_ARGUMENT', '结束必须晚于开始', field='end_ms')
        fade_in = _int_ms(payload.get('fade_in_ms', (existing or {}).get('fade_in_ms')),
                          'fade_in_ms', 0)
        fade_out = _int_ms(payload.get('fade_out_ms', (existing or {}).get('fade_out_ms')),
                           'fade_out_ms', 0)
        if fade_in + fade_out > end - start:
            raise DramaError('INVALID_ARGUMENT', '淡入淡出合计不能超过片段时长',
                             field='fade_out_ms')
        if data.get('time_basis') == 'timeline':
            total = int(data.get('timeline_total_ms') or 0)
            if total and end > total:
                raise DramaError('SOUND_RANGE_INVALID',
                                 '片段结束超过本集采用剪辑总时长 %d 毫秒' % total,
                                 field='end_ms', extra={'total_ms': total})
        clip = {
            'id': (existing or {}).get('id'), 'track_id': track_id, 'category': category,
            'name': _text(payload.get('name') or (existing or {}).get('name'),
                          'name', 120, required=True),
            'source': _text(payload.get('source') or (existing or {}).get('source')
                            or ('video_original' if category == '画内同步事件声' else 'generated'),
                            'source', 40),
            'purpose': _text(payload.get('purpose') or (existing or {}).get('purpose'),
                             'purpose', 1000),
            'story_function': _text(payload.get('story_function')
                                    or (existing or {}).get('story_function'),
                                    'story_function', 1000),
            'start_ms': start, 'end_ms': end,
            'anchor': _dict(payload.get('anchor', (existing or {}).get('anchor')), 'anchor'),
            'end_anchor': _dict(payload.get('end_anchor',
                                           (existing or {}).get('end_anchor')), 'end_anchor'),
            'segment_id': str(payload.get('segment_id')
                              or (existing or {}).get('segment_id') or ''),
            'prompt': _text(payload.get('prompt', (existing or {}).get('prompt')),
                            'prompt', 4000),
            'target_duration_ms': _int_ms(
                payload.get('target_duration_ms') if payload.get('target_duration_ms')
                not in (None, '') else (duration_value if duration_value not in (None, '')
                                        else (existing or {}).get('target_duration_ms')),
                'target_duration_ms', end - start),
            'loop': bool(payload.get('loop', (existing or {}).get('loop', False))),
            'trim': _text(payload.get('trim', (existing or {}).get('trim')), 'trim', 500),
            'fade_in_ms': fade_in, 'fade_out_ms': fade_out,
            'volume': max(0.0, min(float(payload.get('volume',
                                                     (existing or {}).get('volume', 1))), 4.0)),
            'speaker': _text(payload.get('speaker', (existing or {}).get('speaker')),
                             'speaker', 80),
            'dialogue': _text(payload.get('dialogue', (existing or {}).get('dialogue')),
                              'dialogue', 4000),
            'performance': _text(payload.get('performance',
                                             (existing or {}).get('performance')),
                                 'performance', 1000),
            'voice_ref': _text(payload.get('voice_ref', (existing or {}).get('voice_ref')),
                               'voice_ref', 200),
            'video_asset_id': str(payload.get('video_asset_id')
                                  or (existing or {}).get('video_asset_id') or ''),
            'status': payload.get('status') or (existing or {}).get('status') or 'planned',
            'stale_reason': '' if payload.get('status') not in (None, 'planned')
            else (existing or {}).get('stale_reason', ''),
            'previous': (existing or {}).get('previous'),
            'updated_at': now_iso(),
        }
        # 候选音频、已采用音频和平台内部生成的提示词随片段保存；编辑时间或文案时不丢失。
        for key in GENERATION_FIELDS:
            value = payload.get(key, (existing or {}).get(key))
            if value is not None:
                clip[key] = copy.deepcopy(value)
        clip['generation_status'] = clip.get('generation_status') or 'planned'
        for key in ('audio_prompt', 'generation_error', 'candidate_media_key', 'candidate_mime',
                    'candidate_filename', 'candidate_checksum', 'generated_at',
                    'adopted_media_key', 'adopted_mime', 'adopted_filename',
                    'adopted_checksum', 'adopted_at'):
            clip[key] = clip.get(key) or ''
        for key in ('candidate_size', 'candidate_duration_ms',
                    'adopted_size', 'adopted_duration_ms'):
            clip[key] = int(clip.get(key) or 0)
        if clip['status'] not in GENERATION_STATUS:
            clip['status'] = 'planned'
        if category in VOICE_CATEGORIES:
            clip['source'] = clip['source'] or 'generated'
            if not clip['dialogue']:
                raise DramaError('INVALID_ARGUMENT', '配音片段必须填写逐字台词',
                                 field='dialogue')
        if category in PROMPT_CATEGORIES and not clip['prompt']:
            raise DramaError('INVALID_ARGUMENT', category + '必须填写生成提示词',
                             field='prompt')
        if category == '画内同步事件声':
            clip['source'] = 'video_original'
            if not clip['segment_id'] and not clip['video_asset_id']:
                raise DramaError('INVALID_ARGUMENT',
                                 '同步事件声必须关联镜头或视频，且不派发独立生成',
                                 field='segment_id')
            clip['status'] = 'planned'
        return clip

    def _persist(self, db, episode_id, data, row):
        data.pop('issues', None)
        data.pop('timeline', None)
        data.pop('generation', None)
        data['id'] = plan_id(episode_id)
        data['timeline_fingerprint'] = data.get('timeline_fingerprint') or ''
        data['updated_at'] = now_iso()
        data['status'] = self._plan_status(data)
        if row is None:
            self.db.add(db, PLAN_KIND, data, 'active', id=plan_id(episode_id),
                        parent=episode_id)
        else:
            data['revision'] = int(row.data.get('revision') or 1) + 1
            self.db.change(row, data, 'active')

    # ------------------------------------------------------------ 校验
    def validate(self, plan):
        errors, warnings = [], []
        total = int(plan.get('timeline_total_ms') or 0)
        clips = plan.get('clips') or []
        dialogue = [clip for clip in clips if clip.get('category') in VOICE_CATEGORIES]
        for clip in clips:
            name = clip.get('name') or clip.get('id')
            if clip.get('status') == 'needs_check':
                errors.append({'code': 'NEEDS_CHECK', 'clip_id': clip.get('id'),
                               'message': '「%s」的剪辑依据已变化，需核对起止秒数' % name})
            if int(clip.get('end_ms') or 0) <= int(clip.get('start_ms') or 0):
                errors.append({'code': 'INVALID_RANGE', 'clip_id': clip.get('id'),
                               'message': '「%s」结束必须晚于开始' % name})
            if plan.get('time_basis') == 'timeline' and total \
                    and int(clip.get('end_ms') or 0) > total:
                errors.append({'code': 'RANGE_OVER_TOTAL', 'clip_id': clip.get('id'),
                               'message': '「%s」超过本集采用剪辑总时长' % name})
            if clip.get('category') in VOICE_CATEGORIES and not clip.get('dialogue'):
                errors.append({'code': 'DIALOGUE_REQUIRED', 'clip_id': clip.get('id'),
                               'message': '「%s」缺少逐字台词' % name})
            if clip.get('category') in PROMPT_CATEGORIES and not clip.get('prompt'):
                errors.append({'code': 'PROMPT_REQUIRED', 'clip_id': clip.get('id'),
                               'message': '「%s」缺少生成提示词' % name})
        for voice in dialogue:
            for music in [clip for clip in clips
                          if clip.get('category') in ('配乐', '环境底声')]:
                overlap = min(int(voice.get('end_ms') or 0), int(music.get('end_ms') or 0)) \
                    - max(int(voice.get('start_ms') or 0), int(music.get('start_ms') or 0))
                if overlap > 0 and music.get('category') == '配乐':
                    warnings.append({'code': 'MUSIC_OVER_DIALOGUE',
                                     'clip_id': music.get('id'),
                                     'message': '「%s」与对白重叠，可按需降低音量或避让'
                                                % music.get('name')})
                    break
        seen = {}
        for clip in clips:
            if clip.get('category') != '画内同步事件声':
                continue
            key = clip.get('segment_id') or clip.get('video_asset_id')
            if key in seen:
                warnings.append({'code': 'SYNC_DUPLICATE', 'clip_id': clip.get('id'),
                                 'message': '同一镜头登记了多次同步事件声，请确认不会重复叠加'})
            seen[key] = True
        return {'errors': errors, 'warnings': warnings,
                'blocking': len(errors) > 0,
                'overlap_allowed': True,
                'note': '不同类别及同类声音均可重叠；仅提示对白被音乐压住或重复同步原声。'}

    def commit(self, db, episode_id, payload):
        plan = self.get_plan(db, episode_id)
        issues = plan.get('issues') or {}
        if issues.get('errors'):
            raise DramaError('SOUND_PLAN_INVALID', '声音方案存在本地错误，未提交',
                             409, extra={'issues': issues})
        row = self._plan(db, episode_id)
        if row is None:
            raise DramaError('NOT_FOUND', '声音方案不存在', 404)
        data = copy.deepcopy(row.data)
        versions = list(data.get('versions') or [])
        number = max([item.get('v', 0) for item in versions] or [0]) + 1
        versions.append({'v': number, 'time': now_iso(), 'time_basis': data.get('time_basis'),
                         'tracks': data.get('tracks') or [],
                         'clips': data.get('clips') or [],
                         'timeline_fingerprint': data.get('timeline_fingerprint'),
                         'timeline_total_ms': data.get('timeline_total_ms'),
                         'note': _text(payload.get('note'), 'note', 1000)})
        data['versions'] = versions
        data['version_no'] = number
        data['revision'] = int(data.get('revision') or 1) + 1
        data['committed_at'] = now_iso()
        data['status'] = 'arranged' if data.get('time_basis') == 'timeline' \
            else 'needs_timing'
        for clip in data.get('clips') or []:
            if clip.get('status') == 'needs_check':
                clip['status'] = 'planned'
                clip['previous'] = None
                clip['stale_reason'] = ''
        self.db.change(row, data, 'active')
        return self.get_plan(db, episode_id)

    def versions(self, db, episode_id):
        row = self._plan(db, episode_id)
        if row is None:
            return []
        return [{key: item.get(key) for key in ('v', 'time', 'time_basis',
                                                'timeline_fingerprint', 'note')}
                for item in (row.data.get('versions') or [])]

    # ------------------------------------------------------------ 生成
    @staticmethod
    def _generation_block(clip, workflow):
        """返回不可生成原因；空字符串表示可以提交音频工作流。"""
        category = clip.get('category')
        if category == '画内同步事件声':
            return '画内同步事件声保留视频原声，不派发独立生成'
        if category not in GENERATABLE:
            return '该类别不走当前音频工作流；对白与旁白请用配音流程'
        if workflow is None:
            return '未登记音频工作流，请先在资源生成类型里登记纯音乐工作流'
        if clip.get('status') == 'needs_check':
            return '时间待核对，先完成剪辑后校时'
        if clip.get('status') == 'adopted':
            return '已采用声音默认不重新生成；需要时手动重跑'
        target = int(clip.get('target_duration_ms') or 0)
        if target <= 0:
            return '目标时长必须大于 0'
        if target > MAX_AUDIO_SECONDS * 1000:
            return '目标时长超过 %d 秒上限' % MAX_AUDIO_SECONDS
        return ''

    def generation_preview(self, db, episode_id, clip_ids=None):
        plan = self.get_plan(db, episode_id)
        workflow = self._audio_workflow(db)
        clips = plan.get('clips') or []
        if clip_ids:
            selected = [clip for clip in clips if clip.get('id') in set(clip_ids)]
            missing = set(clip_ids) - {clip.get('id') for clip in selected}
            if missing:
                raise DramaError('NOT_FOUND', '部分声音片段不存在', 404,
                                 extra={'missing': sorted(missing)})
        else:
            selected = clips
        allowed, blocked = [], []
        for clip in selected:
            reason = self._generation_block(clip, workflow)
            item = {
                'clip_id': clip.get('id'), 'name': clip.get('name'),
                'category': clip.get('category'), 'eligible': not reason,
                'reason': reason,
                'target_duration_ms': int(clip.get('target_duration_ms') or 0),
                'audio_prompt': clip.get('audio_prompt') or '',
                'generation_status': clip.get('generation_status') or 'planned',
                'has_candidate': bool(clip.get('candidate_media_key')),
                'request': None if reason else {
                    'kind': 'sound_generation', 'clip_id': clip.get('id'),
                    'category': clip.get('category'),
                    'prompt': clip.get('prompt') or '',
                    'audio_prompt': clip.get('audio_prompt') or '',
                    'target_duration_ms': clip.get('target_duration_ms'),
                    'fade_in_ms': clip.get('fade_in_ms'),
                    'fade_out_ms': clip.get('fade_out_ms'),
                    'volume': clip.get('volume'),
                    'loop': bool(clip.get('loop')),
                    'source_version': {'plan_revision': plan.get('revision'),
                                       'timeline_fingerprint': plan.get('timeline_fingerprint')},
                },
            }
            (allowed if not reason else blocked).append(item)
        return {
            'connected': workflow is not None,
            'workflow_id': workflow.id if workflow is not None else '',
            'max_seconds': MAX_AUDIO_SECONDS,
            'message': '可提交音频生成' if workflow is not None else '没有启用音频工作流',
            'total': len(selected), 'eligible': len(allowed), 'blocked': len(blocked),
            'items': allowed + blocked, 'task_created': False,
            'will_overwrite_audio': False,
            'note': '提交后进入声音队列；生成结果作为候选音频，确认采用前不覆盖已采用音频。',
        }

    def apply_candidate(self, db, episode_id, clip_id):
        """把候选音频标记为已采用；保留候选字段，便于回退或再次试听。"""
        row = self._plan(db, episode_id)
        if row is None:
            raise DramaError('NOT_FOUND', '声音方案不存在', 404)
        data = copy.deepcopy(row.data)
        clip = next((item for item in data.get('clips') or []
                     if item.get('id') == clip_id), None)
        if clip is None:
            raise DramaError('NOT_FOUND', '声音片段不存在', 404)
        if not clip.get('candidate_media_key'):
            raise DramaError('NO_CANDIDATE_AUDIO', '该片段还没有可采用的候选音频', 409)
        clip['adopted_media_key'] = clip['candidate_media_key']
        clip['adopted_mime'] = clip.get('candidate_mime') or ''
        clip['adopted_size'] = int(clip.get('candidate_size') or 0)
        clip['adopted_filename'] = clip.get('candidate_filename') or ''
        clip['adopted_checksum'] = clip.get('candidate_checksum') or ''
        clip['adopted_duration_ms'] = int(clip.get('candidate_duration_ms') or 0)
        clip['adopted_at'] = now_iso()
        clip['generation_status'] = 'adopted'
        clip['status'] = 'adopted'
        clip['generation_error'] = ''
        clip['stale_reason'] = ''
        self._persist(db, episode_id, data, row)
        return clip

    def audio_source(self, db, episode_id, clip_id):
        """返回片段可试听的音频对象键与 MIME；优先已采用，其次候选。"""
        row = self._plan(db, episode_id)
        if row is None:
            raise DramaError('NOT_FOUND', '声音方案不存在', 404)
        clip = next((item for item in row.data.get('clips') or []
                     if item.get('id') == clip_id), None)
        if clip is None:
            raise DramaError('NOT_FOUND', '声音片段不存在', 404)
        key = clip.get('adopted_media_key') or clip.get('candidate_media_key')
        if not key:
            raise DramaError('NOT_FOUND', '该片段还没有音频', 404)
        mime = clip.get('adopted_mime') or clip.get('candidate_mime') or 'audio/flac'
        return key, mime


def create_router(service):
    from fastapi import APIRouter

    api = APIRouter(prefix='/api/drama')
    sound = SoundService(service)

    @api.get('/episodes/{episode_id}/sound-plan')
    def get_sound_plan(episode_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sound.get_plan(db, episode_id)}

    @api.put('/episodes/{episode_id}/sound-plan')
    def save_sound_plan(episode_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sound.save_draft(db, episode_id, payload)}

    @api.post('/episodes/{episode_id}/sound-plan/clips')
    def create_sound_clip(episode_id: str, payload: dict):
        with service.db.transaction() as db:
            sound.create_clip(db, episode_id, payload)
            return {'ok': True, 'data': sound.get_plan(db, episode_id)}

    @api.put('/episodes/{episode_id}/sound-plan/clips/{clip_id}')
    def update_sound_clip(episode_id: str, clip_id: str, payload: dict):
        with service.db.transaction() as db:
            sound.update_clip(db, episode_id, clip_id, payload)
            return {'ok': True, 'data': sound.get_plan(db, episode_id)}

    @api.delete('/episodes/{episode_id}/sound-plan/clips/{clip_id}')
    def delete_sound_clip(episode_id: str, clip_id: str):
        with service.db.transaction() as db:
            sound.delete_clip(db, episode_id, clip_id)
            return {'ok': True, 'data': sound.get_plan(db, episode_id)}

    @api.post('/episodes/{episode_id}/sound-plan/commit')
    def commit_sound_plan(episode_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sound.commit(db, episode_id, payload or {})}

    @api.get('/episodes/{episode_id}/sound-plan/versions')
    def sound_plan_versions(episode_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sound.versions(db, episode_id)}

    @api.post('/episodes/{episode_id}/sound-plan/generation-preview')
    def sound_generation_preview(episode_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sound.generation_preview(
                db, episode_id, (payload or {}).get('clip_ids'))}

    @api.post('/episodes/{episode_id}/sound-plan/clips/{clip_id}/apply')
    def apply_sound_candidate(episode_id: str, clip_id: str):
        with service.db.transaction() as db:
            sound.apply_candidate(db, episode_id, clip_id)
            return {'ok': True, 'data': sound.get_plan(db, episode_id)}

    @api.get('/episodes/{episode_id}/sound-plan/clips/{clip_id}/audio')
    def sound_clip_audio(episode_id: str, clip_id: str):
        from fastapi.responses import FileResponse
        with service.db.transaction() as db:
            key, mime = sound.audio_source(db, episode_id, clip_id)
        try:
            path = service.store.path(key)
        except Exception:
            raise DramaError('NOT_FOUND', '音频文件不可读', 404) from None
        return FileResponse(path, media_type=mime)

    return api
