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
