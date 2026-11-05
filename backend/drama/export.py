"""短剧集导出：按集时间线的采用版本生成片段、字幕和剪映工程。

通用包始终生成；target=jianying 时额外生成剪映草稿目录。平台不修改用户已有工程，
换片仍以替换同名源文件为主。
"""
import json
import re
import shutil
import time
import zipfile
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

from ..config import project_path
from ..database import Entity
from .. import media
from . import jianying
from .service import DramaError, alive, now_iso, ordered_segment_rows
from .timeline import adopted_clips, build as build_timeline

EXPORT_ROOT = Path('data') / 'drama' / 'exports'


def _plain(text):
    text = re.sub(r'<br\s*/?>', '\n', text or '')
    text = re.sub(r'\*\*', '', text)
    return '\n'.join(line.strip() for line in text.splitlines() if line.strip())


def _srt(rows):
    def clock(seconds):
        ms = int(round(seconds * 1000))
        hour, ms = divmod(ms, 3600000)
        minute, ms = divmod(ms, 60000)
        second, ms = divmod(ms, 1000)
        return '%02d:%02d:%02d,%03d' % (hour, minute, second, ms)

    lines = []
    current = 0.0
    for index, row in enumerate(rows, 1):
        duration = float(row.get('duration') or 0)
        lines.append('%d\n%s --> %s\n%s\n' % (
            index, clock(current), clock(current + duration), _plain(row.get('dialogue'))))
        current += duration
    return '\n'.join(lines)


def _subtitles(clips):
    return [{'segment_no': clip['segment_no'], 'duration': clip['duration'],
             'dialogue': clip['dialogue'], 'prompt_pid': clip['prompt_pid']}
            for clip in clips]


def export_episode(service, episode_id, target='package', width=1920, height=1080, fps=30.0):
    if target not in ('package', 'jianying'):
        raise DramaError('INVALID_ARGUMENT', '导出目标只支持 package 或 jianying')
    with service.lock, service.db.transaction() as db:
        if service.active(db):
            raise DramaError('LIVE_ACTIVE', '直播运行中，不能导出短剧', 409)
        episode = db.get(Entity, episode_id)
        if episode is None or episode.kind != 'drama_episode':
            raise DramaError('NOT_FOUND', '集不存在', 404)
        project = db.get(Entity, episode.parent)
        view = build_timeline(service, db, episode_id)
        # 当前 MiniMax 档案要求选中段都做二采；导出前列出仍未二采的段，不静默导出。
        unsecondpassed = []
        segments, _ = ordered_segment_rows(service.db, db, episode_id)
        for segment in segments:
            prompts = alive(service.db.list(db, 'drama_prompt', segment.id))
            prompt = next((x for x in prompts
                           if x.id == segment.data.get('selected_prompt_id')), None)
            if prompt is None:
                prompt = next((x for x in prompts if x.data.get('selected')), None)
            if prompt is None:
                continue
            stages = {item.get('stage') for item in (prompt.data.get('videos') or [])}
            if 'pass1' in stages and 'pass2' not in stages:
                unsecondpassed.append({'segment_id': segment.id,
                                       'segment_no': segment.data.get('no'),
                                       'prompt_pid': prompt.data.get('pid')})
        clips, missing = [], []
        for clip in adopted_clips(service, db, episode_id):
            try:
                source = service.store.path(clip['media_key'])
            except Exception:
                missing.append({'segment_no': clip['segment_no'], 'reason': '对象文件不可读'})
                continue
            try:
                info = media.probe(source)
            except Exception:
                missing.append({'segment_no': clip['segment_no'], 'reason': '视频无法读取或超出媒体限制'})
                continue
            clips.append({**clip, 'source': source, 'width': info['width'], 'height': info['height'],
                          'source_duration': info['duration'],
                          'duration': min(float(clip['duration'] or 0), info['duration'])})
        adopted = {clip['segment_id'] for clip in clips}
        for clip in view['clips']:
            if clip['segment_id'] in adopted:
                continue
            reason = clip['missing'] or ('未采用' if not clip['adopted'] else '视频不可用')
            missing.append({'segment_no': clip['segment_no'], 'reason': reason})

        stamp = time.strftime('%Y%m%d-%H%M%S')
        name = '%s-%s' % (episode_id, stamp)
        target_dir = project_path(EXPORT_ROOT / name)
        target_dir.mkdir(parents=True, exist_ok=True)
        clips_dir = target_dir / 'clips'
        clips_dir.mkdir(exist_ok=True)
        draft_clips = []
        cursor = 0.0
        for clip in clips:
            filename = 'S%02d.mp4' % int(clip['segment_no'] or 0)
            shutil.copy2(clip['source'], clips_dir / filename)
            clip['export_file'] = 'clips/' + filename
            clip.pop('source', None)
            draft_clips.append({'file': clips_dir / filename, 'in': 0,
                                'duration': clip['duration'], 'source_duration': clip['source_duration'],
                                'width': clip['width'], 'height': clip['height'],
                                'text': clip['dialogue'], 'start': cursor})
            cursor += clip['duration']

        manifest = {
            'version': 2, 'exported_at': now_iso(), 'target': target,
            'project': {'id': project.id if project else '', 'name': project.data.get('name') if project else ''},
            'episode': {'id': episode.id, 'no': episode.data.get('no'),
                        'title': episode.data.get('title'), 'duration': episode.data.get('duration')},
            'canvas': {'width': width, 'height': height, 'fps': float(fps)},
            'clips': [{key: value for key, value in clip.items() if key != 'dialogue'} for clip in clips],
            'missing': missing,
            'unsecondpassed': unsecondpassed,
            'editor': '按集时间线的采用版本生成；片段文件名固定为 clips/S{段号}.mp4，'
                      '替换同名素材时保持文件名和入出点不变。',
        }
        (target_dir / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                                  encoding='utf-8')
        (target_dir / 'subtitles.srt').write_text(_srt(_subtitles(clips)), encoding='utf-8')
        draft_info = None
        if target == 'jianying' and draft_clips:
            draft_info = jianying.write_draft(target_dir / 'jianying', draft_clips,
                                              episode.data.get('title') or '短剧第%s集' % episode.data.get('no'),
                                              width, height, fps)
            draft_info['status'] = '待剪映实测'
        readme = [
            '# 导出说明\n',
            '1. clips 目录按分镜段号命名，文件名固定为 S{段号}.mp4；换片时只替换同名文件。',
            '2. subtitles.srt 为整集字幕，按时间线顺序生成。',
            '3. manifest.json 记录采用版本、阶段、时长、校验值、未二采段和缺失段。',
        ]
        if draft_info:
            readme.append('4. jianying 目录为剪映草稿，打开剪映后导入或把整个目录放入草稿位置；'
                          '草稿格式与剪映版本相关，首次使用请核对轨道和字幕。')
        readme.append('%d. 平台不修改已有外部工程；需要换片时替换同名素材或重新导出新工程。'
                      % (5 if draft_info else 4))
        (target_dir / 'README.md').write_text('\n'.join(readme) + '\n', encoding='utf-8')
        archive = target_dir.with_suffix('.zip')
        with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as bundle:
            for path in sorted(target_dir.rglob('*')):
                if path.is_file():
                    bundle.write(path, path.relative_to(target_dir))
        return {'episode_id': episode_id, 'target': target, 'path': str(archive),
                'download': '/api/drama/exports/' + archive.name,
                'clips': len(clips), 'missing': missing,
                'unsecondpassed': unsecondpassed,
                'jianying': draft_info,
                'manifest': manifest}


def create_router(service):
    api = APIRouter(prefix='/api/drama')
    root = project_path(EXPORT_ROOT)

    @api.post('/episodes/{episode_id}/export')
    def export(episode_id: str, payload: dict | None = None):
        value = payload or {}
        return {'ok': True, 'data': export_episode(
            service, episode_id, value.get('target') or 'package',
            int(value.get('width') or 1920), int(value.get('height') or 1080),
            float(value.get('fps') or 30))}

    @api.get('/exports/{name}')
    def download(name: str):
        path = (root / name).resolve()
        if path.parent != root.resolve() or not path.is_file() or path.suffix != '.zip':
            raise DramaError('NOT_FOUND', '导出包不存在', 404)
        return FileResponse(path, media_type='application/zip', filename=path.name)

    return api
