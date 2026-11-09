"""剪映专业版草稿生成：只写视频轨、字幕轨和音频引用，硬切，不写转场和特效。

草稿结构按剪映 5.x 的明文 draft_content.json 组织；新版剪映若改为加密草稿，
需要重新核对格式。这里只生成新草稿，不修改用户已有工程。
"""
import json
import uuid
from pathlib import Path

TEMPLATE = {
    'canvas_config': {'height': 1080, 'ratio': 'original', 'width': 1920},
    'color_space': 0,
    'config': {
        'adjust_max_index': 1, 'attachment_info': [], 'combination_max_index': 1,
        'export_range': None, 'extract_audio_last_index': 1, 'lyrics_recognition_id': '',
        'lyrics_sync': True, 'lyrics_taskinfo': [], 'maintrack_adsorb': True,
        'material_save_mode': 0, 'multi_language_current': 'none', 'multi_language_list': [],
        'multi_language_main': 'none', 'multi_language_mode': 'none',
        'original_sound_last_index': 1, 'record_audio_last_index': 1, 'sticker_max_index': 1,
        'subtitle_keywords_config': None, 'subtitle_recognition_id': '', 'subtitle_sync': True,
        'subtitle_taskinfo': [], 'system_font_list': [], 'video_mute': False,
        'zoom_info_params': None,
    },
    'cover': None, 'create_time': 0, 'extra_info': None,
    'free_render_index_mode_on': False, 'group_container': None,
    'keyframe_graph_list': [],
    'keyframes': {'adjusts': [], 'audios': [], 'effects': [], 'filters': [],
                  'handwrites': [], 'stickers': [], 'texts': [], 'videos': []},
    'last_modified_platform': {'app_id': 3704, 'app_source': 'lv', 'app_version': '5.9.0', 'os': 'windows'},
    'platform': {'app_id': 3704, 'app_source': 'lv', 'app_version': '5.9.0', 'os': 'windows'},
    'version': 360000,
}

EMPTY_MATERIALS = (
    'ai_translates', 'audio_balances', 'audio_effects', 'audio_fades', 'audio_track_indexes',
    'audios', 'beats', 'canvases', 'chromas', 'color_curves', 'digital_humans', 'drafts',
    'effects', 'flowers', 'green_screens', 'handwrites', 'hsl', 'images', 'log_color_wheels',
    'loudnesses', 'manual_deformations', 'masks', 'material_animations', 'material_colors',
    'multi_language_refs', 'placeholders', 'plugin_effects', 'primary_color_wheels',
    'realtime_denoises', 'shapes', 'smart_crops', 'smart_relights', 'sound_channel_mappings',
    'stickers', 'tail_leaders', 'text_templates', 'time_marks', 'transitions', 'video_effects',
    'video_trackings', 'vocal_beautifys', 'vocal_separations',
)


def _us(seconds):
    return int(round(float(seconds) * 1_000_000))


def _clip_json(material_id, start, duration, source_start, speed_id):
    return {
        'enable_adjust': True, 'enable_color_correct_adjust': False, 'enable_color_curves': True,
        'enable_color_match_adjust': False, 'enable_color_wheels': True, 'enable_lut': True,
        'enable_smart_color_adjust': False, 'last_nonzero_volume': 1.0, 'reverse': False,
        'track_attribute': 0, 'track_render_index': 0, 'visible': True,
        'id': uuid.uuid4().hex, 'material_id': material_id,
        'target_timerange': {'start': start, 'duration': duration},
        'common_keyframes': [], 'keyframe_refs': [],
        'source_timerange': {'start': source_start, 'duration': duration},
        'speed': 1.0, 'volume': 1.0, 'extra_material_refs': [speed_id],
        'is_tone_modify': False,
        'clip': {'alpha': 1.0, 'flip': {'horizontal': False, 'vertical': False},
                 'rotation': 0.0, 'scale': {'x': 1.0, 'y': 1.0},
                 'transform': {'x': 0.0, 'y': 0.0}},
        'uniform_scale': {'on': True, 'value': 1.0},
        'hdr_settings': {'intensity': 1.0, 'mode': 1, 'nits': 1000},
    }


def _text_material(text):
    content = {
        'styles': [{
            'fill': {'alpha': 1.0, 'content': {'render_type': 'solid',
                                               'solid': {'alpha': 1.0, 'color': [1.0, 1.0, 1.0]}}},
            'range': [0, len(text)], 'size': 8.0, 'bold': False, 'italic': False,
            'underline': False, 'strokes': [],
        }],
        'text': text,
    }
    return {
        'id': uuid.uuid4().hex, 'content': json.dumps(content, ensure_ascii=False),
        'typesetting': 0, 'alignment': 1, 'letter_spacing': 0.0, 'line_spacing': 0.02,
        'line_max_width': 0.82, 'force_apply_line_max_width': False,
        'check_flag': 7, 'type': 'subtitle', 'global_alpha': 1.0,
    }


def build_draft(clips, width=1920, height=1080, fps=30.0):
    """clips: file、in、duration、source_duration、width、height、text。"""
    draft = json.loads(json.dumps(TEMPLATE))
    draft.update(canvas_config={'height': height, 'ratio': 'original', 'width': width},
                 fps=float(fps), id=str(uuid.uuid4()).upper(),
                 materials={key: [] for key in EMPTY_MATERIALS}, tracks=[])
    draft['materials'].update(videos=[], speeds=[], texts=[])
    video_segments, text_segments = [], []
    cursor = 0
    for clip in clips:
        duration = _us(clip.get('duration'))
        material_id = uuid.uuid4().hex
        draft['materials']['videos'].append({
            'audio_fade': None, 'category_id': '', 'category_name': 'local', 'check_flag': 63487,
            'crop': {'upper_left_x': 0.0, 'upper_left_y': 0.0, 'upper_right_x': 1.0, 'upper_right_y': 0.0,
                     'lower_left_x': 0.0, 'lower_left_y': 1.0, 'lower_right_x': 1.0, 'lower_right_y': 1.0},
            'crop_ratio': 'free', 'crop_scale': 1.0, 'duration': _us(clip.get('source_duration')),
            'height': int(clip.get('height') or height), 'width': int(clip.get('width') or width),
            'id': material_id, 'local_material_id': '', 'material_id': material_id,
            'material_name': Path(clip['file']).name, 'media_path': '',
            'path': str(Path(clip['file']).resolve()).replace('\\', '/'), 'type': 'video',
        })
        speed_id = uuid.uuid4().hex
        draft['materials']['speeds'].append({'curve_speed': None, 'id': speed_id,
                                             'mode': 0, 'speed': 1.0, 'type': 'speed'})
        video_segments.append(_clip_json(material_id, cursor, duration,
                                         _us(clip.get('in') or 0), speed_id))
        if clip.get('text'):
            material = _text_material(clip['text'])
            draft['materials']['texts'].append(material)
            segment = _clip_json(material['id'], cursor, duration, 0, speed_id)
            segment['source_timerange'] = None
            text_segments.append(segment)
        cursor += duration
    draft['tracks'].append({'attribute': 0, 'flag': 0, 'id': uuid.uuid4().hex,
                            'is_default_name': True, 'name': '', 'segments': video_segments,
                            'type': 'video'})
    if text_segments:
        draft['tracks'].append({'attribute': 0, 'flag': 0, 'id': uuid.uuid4().hex,
                                'is_default_name': True, 'name': '', 'segments': text_segments,
                                'type': 'text'})
    draft['duration'] = cursor
    return draft


def build_meta(name, duration, folder):
    folder = str(Path(folder).resolve())
    return {
        'cloud_package_completed_time': '', 'draft_cloud_capcut_purchase_info': '',
        'draft_cloud_last_action_download': False, 'draft_cloud_materials': [],
        'draft_cloud_purchase_info': '', 'draft_cloud_template_id': '',
        'draft_cloud_tutorial_info': '', 'draft_cloud_videocut_purchase_info': '',
        'draft_cover': '', 'draft_deeplink_url': '',
        'draft_enterprise_info': {'draft_enterprise_extra': '', 'draft_enterprise_id': '',
                                  'draft_enterprise_name': '', 'enterprise_material': []},
        'draft_fold_path': folder, 'draft_id': str(uuid.uuid4()).upper(),
        'draft_is_ai_packaging_used': False, 'draft_is_ai_shorts': False,
        'draft_is_ai_translate': False, 'draft_is_article_video_draft': False,
        'draft_is_from_deeplink': 'false', 'draft_is_invisible': False,
        'draft_materials': [{'type': t, 'value': []} for t in (0, 1, 2, 3, 6, 7, 8)],
        'draft_materials_copied_info': [], 'draft_name': name,
        'draft_new_version': '', 'draft_removable_storage_device': '',
        'draft_root_path': folder, 'draft_segment_extra_info': [], 'draft_type': '',
        'tm_draft_cloud_completed': '', 'tm_draft_cloud_modified': 0,
        'tm_draft_removed': 0, 'tm_duration': duration,
    }


def write_draft(folder, clips, name, width=1920, height=1080, fps=30.0):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    draft = build_draft(clips, width, height, fps)
    (folder / 'draft_content.json').write_text(
        json.dumps(draft, ensure_ascii=False, indent=2), encoding='utf-8')
    (folder / 'draft_meta_info.json').write_text(
        json.dumps(build_meta(name, draft['duration'], folder), ensure_ascii=False, indent=2),
        encoding='utf-8')
    return {'duration_us': draft['duration'], 'tracks': len(draft['tracks']),
            'clips': len(clips), 'fps': float(fps), 'width': width, 'height': height}


# ---------------------------------------------------------------- 多轨草稿（v1.2 剧情剪辑）

KEYFRAME_TYPES = {'x': 'KPPositionX', 'y': 'KPPositionY', 'scale': 'KPScale',
                  'rotation': 'KPRotate', 'alpha': 'KPAlpha'}


def _fades_material(fade_in, fade_out):
    """音频淡入淡出材料；返回条目列表（可能为空）。视频淡入用透明度关键帧近似。"""
    result = []
    for kind, duration in (('fade_in', fade_in), ('fade_out', fade_out)):
        if duration and float(duration) > 0:
            result.append({'id': uuid.uuid4().hex, 'type': kind, 'name': str(kind),
                           'fade_type': 'fade', 'duration': _us(duration),
                           'parameter': 0.85})
    return result


def _common_keyframes(raw):
    """把条目的 keyframes 写成剪映 common_keyframes；按属性分组，时间为条目内偏移。"""
    grouped = {}
    for entry in raw or []:
        if entry.get('prop') not in KEYFRAME_TYPES:
            continue
        grouped.setdefault(entry['prop'], []).append({
            'curveType': 'Line', 'id': uuid.uuid4().hex, 'is_override': False,
            'left_control': {'x': 0.0, 'y': 0.0}, 'right_control': {'x': 0.0, 'y': 0.0},
            'time_offset': _us(entry.get('time') or 0),
            'values': [float(entry.get('value') or 0)],
        })
    result = []
    for prop, rows in grouped.items():
        if len(rows) > 1:  # 只有多点才算关键帧；单点直接写静态值即可
            result.append({'id': uuid.uuid4().hex, 'keyframe_list': rows,
                           'property_type': KEYFRAME_TYPES[prop]})
    return result


def _apply_attributes(seg, item):
    """把音量、变速、变换与淡入淡出写进片段；缺省字段保持 _clip_json 默认值。

    音频条目的淡入淡出写 audio_fades 材料；视频条目用透明度关键帧近似。
    """
    if item.get('volume') is not None:
        seg['volume'] = float(item['volume'])
        seg['last_nonzero_volume'] = float(item['volume'])
    if item.get('muted'):
        seg['volume'] = 0.0
    if item.get('speed') is not None and float(item['speed']) != 1.0:
        speed_id = uuid.uuid4().hex
        seg['extra_material_refs'].append(speed_id)
        seg['speed'] = float(item['speed'])
        seg['_speed_entries'] = [({'curve_speed': None, 'id': speed_id, 'mode': 0,
                                   'speed': float(item['speed']), 'type': 'speed'})]
    transform = item.get('transform') or {}
    if transform:
        seg['clip']['alpha'] = float(transform.get('alpha', 1.0))
        seg['clip']['rotation'] = float(transform.get('rotation', 0.0))
        scale = float(transform.get('scale', 1.0))
        seg['clip']['scale'] = {'x': scale, 'y': scale}
        seg['clip']['transform'] = {'x': float(transform.get('x', 0.0)),
                                    'y': float(transform.get('y', 0.0))}
    keyframes = _common_keyframes(item.get('keyframes'))
    fade_in, fade_out = item.get('fade_in') or 0, item.get('fade_out') or 0
    if item.get('kind') == 'audio' and (fade_in or fade_out):
        fades = _fades_material(fade_in, fade_out)
        for material in fades:
            seg['extra_material_refs'].append(material['id'])
        seg['_fades_entries'] = fades
    elif item.get('kind') == 'video' and fade_in:
        keyframes.append({'id': uuid.uuid4().hex, 'property_type': 'KPAlpha',
                          'keyframe_list': [
                              {'curveType': 'Line', 'id': uuid.uuid4().hex,
                               'is_override': False,
                               'left_control': {'x': 0.0, 'y': 0.0},
                               'right_control': {'x': 0.0, 'y': 0.0},
                               'time_offset': 0, 'values': [0.0]},
                              {'curveType': 'Line', 'id': uuid.uuid4().hex,
                               'is_override': False,
                               'left_control': {'x': 0.0, 'y': 0.0},
                               'right_control': {'x': 0.0, 'y': 0.0},
                               'time_offset': _us(fade_in), 'values': [1.0]}]})
    if keyframes:
        seg['common_keyframes'] = keyframes


def _transition_material(name, duration_us):
    """转场以名称与时长写入；资源文件由剪映客户端解析，平台不下载。"""
    return {'id': uuid.uuid4().hex, 'name': str(name), 'duration': duration_us,
            'category_id': '', 'category_name': '基础', 'effect_id': '',
            'has_lut': False, 'polygon_path_wiping': False,
            'recommend_id': '', 'type': 1}


def build_tracks_draft(video_clips, audio_tracks, text_clips=None,
                       width=1920, height=1080, fps=30.0):
    """多轨草稿：视频轨、多条音频轨与字幕轨。

    video_clips 每条字段：file、in、duration、可选 volume/speed/muted/transform
    （x,y,scale,rotation,alpha）/fade_in/fade_out/keyframes/transition；
    audio_tracks 为 [{'name': str, 'clips': [...]}]，文本轨 text_clips 每条含
    file占位时可为空、text、duration、position。
    """
    draft = json.loads(json.dumps(TEMPLATE))
    draft.update(canvas_config={'height': height, 'ratio': 'original', 'width': width},
                 fps=float(fps), id=str(uuid.uuid4()).upper(),
                 materials={key: [] for key in EMPTY_MATERIALS}, tracks=[])
    draft['materials'].update(videos=[], audios=[], speeds=[], texts=[], transitions=[],
                              audio_fades=[])
    video_segments, text_segments = [], []

    def register_segment(seg, item):
        """把片段级属性挂到草稿：音量/变换进片段，变速与淡出进材料表。"""
        _apply_attributes(seg, item)
        for entry in seg.pop('_speed_entries', []):
            draft['materials']['speeds'].append(entry)
        for entry in seg.pop('_fades_entries', []):
            draft['materials']['audio_fades'].append(entry)
        return seg

    duration_total = 0
    for index, item in enumerate(video_clips):
        duration = _us(item.get('duration'))
        material_id = uuid.uuid4().hex
        draft['materials']['videos'].append({
            'audio_fade': None, 'category_id': '', 'category_name': 'local',
            'check_flag': 63487,
            'crop': {'upper_left_x': 0.0, 'upper_left_y': 0.0, 'upper_right_x': 1.0,
                     'upper_right_y': 0.0, 'lower_left_x': 0.0, 'lower_left_y': 1.0,
                     'lower_right_x': 1.0, 'lower_right_y': 1.0},
            'crop_ratio': 'free', 'crop_scale': 1.0,
            'duration': _us(item.get('source_duration') or item.get('duration')),
            'height': int(item.get('height') or height),
            'width': int(item.get('width') or width),
            'file_path': '', 'id': material_id, 'local_material_id': '',
            'material_id': material_id, 'material_name': Path(item['file']).name,
            'media_path': '', 'path': str(Path(item['file']).resolve()).replace('\\', '/'),
            'type': 'video'})
        speed_id = uuid.uuid4().hex
        draft['materials']['speeds'].append({'curve_speed': None, 'id': speed_id,
                                             'mode': 0, 'speed': 1.0, 'type': 'speed'})
        seg = _clip_json(material_id, _us(item.get('position') or 0), duration,
                         _us(item.get('in') or 0), speed_id)
        register_segment(seg, item)
        video_segments.append(seg)
        transition = item.get('transition')
        if transition:
            duration_us = _us(item.get('transition_duration') or 0.5)
            material = _transition_material(transition, duration_us)
            draft['materials']['transitions'].append(material)
            seg['extra_material_refs'].append(material['id'])
        duration_total = max(duration_total, _us(item.get('position') or 0) + duration)
        if item.get('text'):
            material = _text_material(item['text'])
            draft['materials']['texts'].append(material)
            segment = _clip_json(material['id'], _us(item.get('position') or 0),
                                 duration, 0, speed_id)
            segment['source_timerange'] = None
            text_segments.append(segment)
    duration_total = max([duration_total] + [_us(clip.get('position') or 0)
                                             + _us(clip.get('duration'))
                                             for track in audio_tracks
                                             for clip in track['clips']])
    if text_segments:
        draft['tracks'].append({'attribute': 0, 'flag': 0, 'id': uuid.uuid4().hex,
                                'is_default_name': True, 'name': '',
                                'segments': text_segments, 'type': 'text'})
    draft['tracks'].append({'attribute': 0, 'flag': 0, 'id': uuid.uuid4().hex,
                            'is_default_name': True, 'name': '',
                            'segments': video_segments, 'type': 'video'})
    for track in audio_tracks or []:
        audio_segments = []
        for item in track['clips']:
            material_id = uuid.uuid4().hex
            draft['materials']['audios'].append({
                'category_id': '', 'category_name': 'local', 'check_flag': 63486,
                'duration': _us(item.get('source_duration') or item.get('duration')),
                'file_path': str(Path(item['file']).resolve()).replace('\\', '/'),
                'id': material_id, 'material_id': material_id,
                'material_name': Path(item['file']).name, 'music_id': '',
                'name': Path(item['file']).name, 'path': '', 'type': 'extractor'})
            speed_id = uuid.uuid4().hex
            draft['materials']['speeds'].append({'curve_speed': None, 'id': speed_id,
                                                 'mode': 0, 'speed': 1.0, 'type': 'speed'})
            seg = _clip_json(material_id, _us(item.get('position') or 0),
                             _us(item.get('duration')), _us(item.get('in') or 0), speed_id)
            register_segment(seg, item)
            audio_segments.append(seg)
        draft['tracks'].append({'attribute': 1, 'flag': 0, 'id': uuid.uuid4().hex,
                                'is_default_name': False, 'name': track.get('name') or '音频轨',
                                'segments': audio_segments, 'type': 'audio'})
    text_segments = []
    for item in text_clips or []:
        material = _text_material(item.get('text') or '')
        draft['materials']['texts'].append(material)
        segment = _clip_json(material['id'], _us(item.get('position') or 0),
                             _us(item.get('duration') or 0), 0, '')
        segment['source_timerange'] = None
        segment['extra_material_refs'] = []
        text_segments.append(segment)
    if text_segments:
        draft['tracks'].append({'attribute': 0, 'flag': 0, 'id': uuid.uuid4().hex,
                                'is_default_name': True, 'name': '',
                                'segments': text_segments, 'type': 'text'})
    draft['duration'] = max([duration_total] + [_us(item.get('position') or 0)
                                                + _us(item.get('duration') or 0)
                                                for item in text_clips or []])
    return draft


def write_tracks_draft(folder, video_clips, audio_tracks, text_clips=None, name='',
                       width=1920, height=1080, fps=30.0):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    draft = build_tracks_draft(video_clips, audio_tracks, text_clips, width, height, fps)
    (folder / 'draft_content.json').write_text(
        json.dumps(draft, ensure_ascii=False, indent=2), encoding='utf-8')
    (folder / 'draft_meta_info.json').write_text(
        json.dumps(build_meta(name, draft['duration'], folder), ensure_ascii=False, indent=2),
        encoding='utf-8')
    return {'duration_us': draft['duration'], 'tracks': len(draft['tracks']),
            'clips': len(video_clips), 'fps': float(fps), 'width': width, 'height': height,
            'status': '待剪映实测'}

