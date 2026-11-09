"""剧情剪辑导出：按集级剪辑时间线生成通用包、剪映草稿与 MP4。

通用包复制素材与清单；剪映草稿走 jianying.py 的多轨函数（5.9 明文格式）；
MP4 用 ffmpeg 平台内渲染，目标为快速预览成片：变速、音量、淡入淡出生效；
转场、特效、滤镜、变换与关键帧不参与渲染。每次导出生成新目录，
不覆盖用户已有工程；占位与缺素材不写入，列出缺段并要求确认。
"""
import json
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

import av
from fastapi import APIRouter
from fastapi.responses import FileResponse

from ..config import project_path
from .. import media
from ..database import Entity
from . import jianying
from .edit import _stored as edit_row
from .service import DramaError, now_iso

EXPORT_ROOT = Path('data') / 'drama' / 'exports'


def _ffmpeg():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def _has_audio(path):
    try:
        with av.open(path) as container:
            return any(stream.type == 'audio' for stream in container.streams)
    except Exception:
        return False


def _plain(text):
    from .export import _plain as plain
    return plain(text)


def _srt_time(seconds):
    ms = int(round(seconds * 1000))
    hour, ms = divmod(ms, 3600000)
    minute, ms = divmod(ms, 60000)
    second, ms = divmod(ms, 1000)
    return '%02d:%02d:%02d,%03d' % (hour, minute, second)


def _srt(subtitles):
    lines = []
    for index, row in enumerate(sorted(subtitles, key=lambda item: item['position']), 1):
        lines.append('%d\n%s --> %s\n%s\n' % (
            index, _srt_time(row['position']),
            _srt_time(row['position'] + row['duration']), _plain(row['text'])))
    return '\n'.join(lines)


def _num(value):
    return '%.3f' % float(value)


def _resolve_items(service, db, data):
    """把条目解析成导出素材清单：视频、按轨音频、字幕预览与缺段。"""
    store = service.store
    rows = {'video': [], 'audio': {}, 'text': []}
    missing = []
    assets = {}
    for item in data.get('items') or []:
        asset_id = item.get('asset_id')
        if item.get('placeholder') or not asset_id:
            missing.append({'label': item.get('label') or item.get('id'),
                            'kind': item.get('kind'), 'reason': '占位尚未生成'})
            continue
        asset = assets.get(asset_id)
        if asset is None:
            row = db.get(Entity, asset_id)
            if row is None or row.status in ('removed', 'deleted') \
                    or not row.data.get('media_key'):
                missing.append({'label': item.get('label') or item.get('id'),
                                'kind': item.get('kind'), 'reason': '素材不可用'})
                continue
            try:
                path = str(store.path(row.data['media_key']).resolve())
                info = media.probe(path)
            except Exception:
                missing.append({'label': item.get('label') or item.get('id'),
                                'kind': item.get('kind'), 'reason': '对象文件不可读'})
                continue
            asset = {'id': asset_id, 'path': path, 'duration': float(info['duration']),
                     'width': int(info['width']), 'height': int(info['height']),
                     'checksum': row.data.get('checksum'), 'size': row.data.get('size')}
            assets[asset_id] = asset
        real_in, real_out = float(item.get('in') or 0), float(item.get('out') or 0)
        if real_in >= asset['duration']:
            missing.append({'label': item.get('label') or item.get('id'),
                            'kind': item.get('kind'), 'reason': '素材入点超出实际时长'})
            continue
        if real_out > asset['duration']:
            real_out = float(asset['duration'])
        speed = float(item.get('speed') or 1)
        entry = {'volume': float(item.get('volume') or 1.0), 'speed': speed,
                 'muted': bool(item.get('muted')),
                 'label': item.get('label') or asset_id,
                 'asset_id': asset_id, 'file': asset['path'],
                 'in': real_in, 'source_duration': asset['duration'],
                 'timeline_span': max(0.2, (real_out - real_in) / speed),
                 'position': float(item.get('position') or 0),
                 'fade_in': float(item.get('fade_in') or 0),
                 'fade_out': float(item.get('fade_out') or 0),
                 'duration': max(0.2, (real_out - real_in) / speed)}
        if item.get('kind') == 'subtitle':
            entry.update({'text': item.get('text') or ''})
            rows['text'].append(entry)
        elif item.get('track_id') == 'video-1':
            entry.update({'width': asset['width'], 'height': asset['height'],
                          'has_audio': _has_audio(asset['path'])})
            rows['video'].append(entry)
        else:
            rows['audio'].setdefault(item.get('track_id'), []).append(entry)
    for key in ('video',):
        rows[key] = sorted(rows[key], key=lambda item: item['position'])
    rows['audio'] = {track: sorted(items, key=lambda item: item['position'])
                     for track, items in rows['audio'].items()}
    rows['text'] = sorted(rows['text'], key=lambda item: item['position'])
    ends = ([item['position'] + item['timeline_span'] for item in rows['video']]
            + [item['position'] + item['timeline_span']
               for items in rows['audio'].values() for item in items])
    return rows, missing, max(max(ends or [0.0]), 0.0)


def _manifest_base(target, episode_id, title, width, height, fps, total, missing):
    return {'version': 1, 'exported_at': now_iso(), 'target': target,
            'episode': {'id': episode_id, 'title': title},
            'canvas': {'width': width, 'height': height, 'fps': float(fps)},
            'total': total, 'missing': missing}


def _zip_dir(target_dir):
    archive = target_dir.with_suffix('.zip')
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(target_dir.rglob('*')):
            if path.is_file():
                bundle.write(path, path.relative_to(target_dir))
    return archive


def export_edit(service, episode_id, target='package', allow_missing=False,
                width=1920, height=1080, fps=30.0):
    if target not in ('package', 'jianying', 'mp4'):
        raise DramaError('INVALID_ARGUMENT', '导出目标只支持 package、jianying 或 mp4')
    with service.lock, service.db.transaction() as db:
        if service.active(db):
            raise DramaError('LIVE_ACTIVE', '直播运行中，不能导出短剧', 409)
        row = edit_row(db, episode_id)
        if row is None:
            raise DramaError('EDIT_NOT_INITIALIZED', '本集还没有初始化剪辑时间线', 404)
        data = row.data
        rows, missing, total = _resolve_items(service, db, data)
        if missing and not allow_missing:
            raise DramaError('CONFIRM_REQUIRED', '存在占位或缺素材，导出前需要确认', 409,
                             extra={'missing': missing})
        stamp = time.strftime('%Y%m%d-%H%M%S')
        if target == 'mp4':
            info = _render_mp4(rows, total, project_path(EXPORT_ROOT / name_mp4(episode_id, stamp)),
                               width, height, fps)
            manifest = _manifest_base('mp4', episode_id, data.get('title'),
                                      width, height, fps, total, missing)
            manifest['files'] = [info['file']]
            manifest['render_note'] = ('平台渲染覆盖变速、音量、淡入淡出；转场、特效、滤镜、'
                                       '变换与关键帧不参与 MP4，仅写入剪映草稿。')
            archive = Path(info['file']).with_suffix('.zip')
            manifest_path = Path(info['file']).with_suffix('.manifest.json')
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                     encoding='utf-8')
            with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as bundle:
                bundle.write(manifest_path, 'manifest.json')
                bundle.write(info['file'], Path(info['file']).name)
            return {'target': 'mp4', 'path': str(archive),
                    'download': '/api/drama/exports/' + archive.name,
                    'duration_seconds': info['duration'], 'missing': missing,
                    'manifest': manifest}

        target_dir = project_path(EXPORT_ROOT / name_mp4(episode_id, stamp) .replace('.mp4', ''))
        target_dir.mkdir(parents=True, exist_ok=True)
        clips_dir = target_dir / 'clips'
        clips_dir.mkdir(exist_ok=True)
        audio_dir = target_dir / 'audio'
        audio_dir.mkdir(exist_ok=True)
        manifest_items, jianying_info = [], None
        video_counter = 0
        for item in rows['video']:
            video_counter += 1
            filename = 'S%02d.mp4' % video_counter
            shutil.copy2(item['file'], clips_dir / filename)
            manifest_items.append(_manifest_item('video', '视频轨', item, 'clips/' + filename))
            item['file'] = str(clips_dir / filename)
        audio_counter = 0
        audio_tracks = []
        for track_id, items in rows['audio'].items():
            track_name = next((track.get('name') for track in data.get('tracks') or []
                               if track.get('id') == track_id), track_id)
            audio_tracks.append({'name': track_name, 'clips': []})
            for item in items:
                audio_counter += 1
                filename = 'audio%03d.mp4' % audio_counter
                shutil.copy2(item['file'], audio_dir / filename)
                manifest_items.append(_manifest_item('audio', track_name, item,
                                                     'audio/' + filename))
                item['file'] = str(audio_dir / filename)
            audio_tracks[-1]['clips'] = [item for item in items]
        for item in rows['text']:
            manifest_items.append({'kind': 'subtitle', 'track': '字幕',
                                   'text': item['text'], 'position': item['position'],
                                   'duration': item['duration']})
        manifest = _manifest_base(target, episode_id, data.get('title'),
                                  width, height, fps, total, missing)
        manifest['items'] = manifest_items
        manifest['render_note'] = ('剪映草稿包含全部编辑参数，占位不写入；'
                                   '特效/滤镜/转场资源由剪映客户端解析，平台不预下载。'
                                   if target == 'jianying' else
                                   '通用包按条目复制素材，清单记录轨道、入出点、'
                                   '时间线位置、音量、变速、占位与缺段。')
        (target_dir / 'manifest.json').write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
        subtitles = [item for item in rows['text']]
        (target_dir / 'subtitles.srt').write_text(_srt(subtitles), encoding='utf-8')
        if target == 'jianying':
            jianying_info = jianying.write_tracks_draft(
                target_dir / 'jianying', rows['video'], audio_tracks,
                text_clips=[{'text': item['text'], 'position': item['position'],
                             'duration': item['duration']} for item in rows['text']],
                name=data.get('title') or '剧情剪辑', width=width, height=height, fps=fps)
        archive = _zip_dir(target_dir)
        return {'target': target, 'path': str(archive),
                'download': '/api/drama/exports/' + archive.name,
                'items': len(manifest_items), 'missing': missing,
                'jianying': jianying_info, 'manifest': manifest}


def name_mp4(episode_id, stamp):
    return 'edit-%s-%s.mp4' % (episode_id, stamp)


def _manifest_item(kind, track, item, file):
    return {'kind': kind, 'track': track, 'label': item['label'],
            'asset_id': item['asset_id'], 'file': file,
            'in': item['in'], 'duration': item['timeline_span'],
            'position': item['position'], 'volume': item['volume'],
            'speed': item['speed'], 'fade_in': item['fade_in'],
            'fade_out': item['fade_out']}


def _atempo_chain(speed):
    """atempo 只支持 0.5～2，链式串联到目标倍速。"""
    steps, value = [], float(speed)
    while value > 2.0:
        steps.append('atempo=2.0')
        value /= 2.0
    while value < 0.5:
        steps.append('atempo=0.5')
        value *= 2.0
    steps.append('atempo=%.4f' % value)
    return ','.join(steps)


def _render_mp4(rows, total, output, width, height, fps):
    """把视频与音频条目摆回绝对位置渲染成片；间隙黑场，没有音频就是静音。"""
    inputs = []
    video_specs, overlay_steps, audio_specs = [], [], []
    next_index = 0

    def open_input(source, start, span):
        nonlocal next_index
        inputs.extend(['-ss', _num(start), '-t', _num(span), '-i', str(source)])
        index = next_index
        next_index += 1
        return index

    for item in rows['video']:
        speed = item['speed'] or 1.0
        source_span = min(item['timeline_span'] * speed,
                          max(0.2, item['source_duration'] - item['in']))
        video_index = open_input(item['file'], item['in'], source_span)
        fade_out_start = max(0.0, item['timeline_span'] - item['fade_out'])
        video_chain = ['scale=%d:%d:force_original_aspect_ratio=decrease' % (width, height),
                       'pad=%d:%d:(ow-iw)/2:(oh-ih)/2' % (width, height),
                       'setpts=PTS/%s' % _num(speed), 'fps=%.3f' % fps]
        if item['fade_in'] > 0:
            video_chain.append('fade=t=in:st=0:d=%s' % _num(item['fade_in']))
        if item['fade_out'] > 0:
            video_chain.append('fade=t=out:st=%s:d=%s'
                               % (_num(fade_out_start), _num(item['fade_out'])))
        video_spec = '[%d:v]%s,format=yuv420p[vid%d]' % (
            video_index, ','.join(video_chain), video_index)
        video_specs.append(video_spec)
        overlay_steps.append(
            [video_index, '[base][vid%d]overlay=0:0:enable=between(t\\,%s\\,%s)[base]'
             % (video_index, _num(item['position']),
                _num(item['position'] + item['timeline_span']))])
        if not item['muted'] and item['has_audio']:
            audio_index = open_input(item['file'], item['in'], source_span)
            spec, _label = _audio_spec(audio_index, item, speed, fade_out_start)
            audio_specs.append((spec, _label))
    for track in rows['audio'].values():
        for item in track:
            speed = item['speed'] or 1.0
            source_span = min(item['timeline_span'] * speed,
                              max(0.2, item['source_duration'] - item['in']))
            audio_index = open_input(item['file'], item['in'], source_span)
            fade_out_start = max(0.0, item['timeline_span'] - item['fade_out'])
            spec, _label = _audio_spec(audio_index, item, speed, fade_out_start)
            audio_specs.append((spec, _label))

    base = 'color=c=black:s=%dx%d:d=%s,format=yuv420p[base]' % (
        width, height, _num(max(total, 0.5)))
    graph = ';'.join([base] + video_specs
                     + [item[1] for item in overlay_steps]
                     + [item[0] for item in audio_specs])
    audio_args = ['-an']
    if audio_specs:
        labels = ''.join('[%s]' % label for _, label in audio_specs)
        mix = labels + 'amix=inputs=%d:normalize=0,apad=whole_dur=%s[mid]' % (
            len(audio_specs), _num(max(total, 0.5)))
        graph += ';' + mix
        audio_args = ['-map', '[mid]']
    output.parent.mkdir(parents=True, exist_ok=True)
    command = [_ffmpeg(), '-y', *inputs, '-filter_complex', graph,
               '-map', '[base]', *audio_args,
               '-t', _num(max(total, 0.5)), '-r', '%.3f' % fps,
               '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-crf', '20',
               '-preset', 'veryfast', '-movflags', '+faststart',
               '-c:a', 'aac', '-b:a', '192k', str(output)]
    try:
        process = subprocess.run(command, capture_output=True, text=True, timeout=3600)
    except subprocess.TimeoutExpired:
        raise DramaError('EXPORT_FAILED', 'MP4 渲染超时', 500) from None
    if process.returncode != 0:
        raise DramaError('EXPORT_FAILED',
                         'MP4 渲染失败：%s' % (process.stderr or '')[-400:], 500)
    return {'file': str(output), 'duration': max(total, 0.0)}


def _audio_spec(index, item, speed, fade_out_start):
    """返回（滤镜链声明, 输出标签）两个元素；标签用真实输入序号避免混流。"""
    chain = [_atempo_chain(speed), 'volume=%.3f' % item['volume']]
    if item['fade_in'] > 0:
        chain.append('afade=t=in:st=0:d=%s' % _num(item['fade_in']))
    if item['fade_out'] > 0:
        chain.append('afade=t=out:st=%s:d=%s'
                     % (_num(fade_out_start), _num(item['fade_out'])))
    chain.append('adelay=%d|%d' % (int(item['position'] * 1000),
                                   int(item['position'] * 1000)))
    return ['[%d:a]%s[a%d]' % (index, ','.join(chain), index), 'a%d' % index]


def create_router(service):
    """挂剧情剪辑导出与导出包下载路由。"""
    api = APIRouter(prefix='/api/drama')
    root = project_path(EXPORT_ROOT)

    @api.post('/episodes/{episode_id}/edit-export')
    def export(episode_id: str, payload: dict | None = None):
        value = payload or {}
        data = export_edit(service, episode_id, value.get('target') or 'package',
                           allow_missing=bool(value.get('allow_missing')),
                           width=int(value.get('width') or 1920),
                           height=int(value.get('height') or 1080),
                           fps=float(value.get('fps') or 30.0))
        return {'ok': True, 'data': data}

    @api.get('/exports/{name}')
    def download(name: str):
        path = (root / name).resolve()
        if path.parent != root.resolve() or not path.is_file() or not name.endswith('.zip'):
            raise DramaError('NOT_FOUND', '导出包不存在', 404)
        return FileResponse(path, media_type='application/zip', filename=path.name)

    return api
