"""原片音效按编排时间线恢复；不改动无声代理或口型输入。"""
import io
import subprocess
import wave

import av
import numpy as np

from .media import ffmpeg
from .original_audio import permission, AUDIO_LAYOUT


def source_pcm(path, start, duration):
    """只解码指定原片区间；无音轨返回零PCM，损坏音轨显式失败。"""
    count = max(0, round(duration * 48000))
    with av.open(str(path)) as source:
        if not source.streams.audio:
            return np.zeros(count, dtype=np.float64)
    result = subprocess.run([ffmpeg(), '-v', 'error', '-ss', str(start), '-i', str(path),
                             '-t', str(duration), '-map', '0:a:0', '-vn', '-ac', '1',
                             '-ar', '48000', '-f', 's16le', 'pipe:1'],
                            capture_output=True, timeout=60)
    if result.returncode:
        raise ValueError('原片音轨解码失败')
    pcm = np.frombuffer(result.stdout, dtype='<i2').astype(np.float64)
    return np.pad(pcm[:count], (0, max(0, count - len(pcm))))


def asset_pcm(path, start, duration, reverse_job=None):
    """反向产物沿冻结源片区间倒放音效，兼容既有无音轨反向视频。"""
    if reverse_job:
        end = reverse_job['end'] - start
        return source_pcm(path, max(reverse_job.get('start', 0), end - duration), duration)[::-1]
    return source_pcm(path, start, duration)


def plan_pcm(timeline, assets, store, cancelled=lambda: False, *, enforce_policy=False):
    """48k单声道音效；源帧索引控制裁剪/循环，speed及tail_speed控制变速。"""
    result = np.zeros(timeline['end_pts'], dtype=np.float64)
    by_id = {a['id']: a for a in assets}
    for part in timeline['segments']:
        if cancelled():
            raise InterruptedError('原片音轨处理已取消')
        asset = by_id[part['asset_id']]
        if enforce_policy and not part.get('play_original_audio'):
            continue
        indices = part['source_indices']
        if not indices:
            continue
        fps = float(asset['fps'])
        rate = float(part.get('speed', 1))
        tail_at = len(indices) - part.get('tail_frames', 0)
        # 连续区间使用精确速度推进，避免CFR取整造成每40ms音频跳变。
        positions = []
        origin = indices[0] / fps
        run = 0
        for n, index in enumerate(indices):
            current_rate = float(part.get('tail_speed', rate)) if n >= tail_at else rate
            expected = origin + (n - run) * rate / 25
            if n == tail_at or abs(index / fps - expected) > 1 / fps + 1e-8:
                origin, run, rate = index / fps, n, current_rate
            positions.append(origin + (n - run) * rate / 25 + np.arange(1920) / 48000 * rate)
        positions = np.concatenate(positions)[:part['duration_ticks']]
        start = max(0, float(positions.min()))
        end = float(positions.max()) + 1 / 48000
        job = asset.get('reverse_job')
        obj = job['object'] if job else asset['object']
        pcm = asset_pcm(store.path(obj['key']), start, end - start, job)
        samples = np.interp((positions - start) * 48000, np.arange(len(pcm)), pcm, left=0, right=0) if len(pcm) else np.zeros(len(positions))
        begin = part['pts']
        size = min(len(samples), len(result) - begin)
        result[begin:begin + size] += samples[:size]
    return result


def attach_playback_audio(performance, assets, store, cancelled=lambda: False):
    """分别封装TTS/允许的原声，最后由唯一播放器按实际播放时钟混音。"""
    timeline = performance['plan']
    by_id = {a['id']: a for a in assets}
    speech_ranges = [(timeline['speech_start'] + s.get('audio_start', 0),
                      timeline['speech_start'] + s.get('audio_start', 0) + s['sample_count'])
                     for s in performance['segments'] if s.get('sample_count')]
    if not speech_ranges:
        speech_ranges = [(timeline.get('speech_start', 0), timeline.get('speech_end', 0))]
    regions = []
    for part in timeline['segments']:
        begin, end = part['pts'], part['pts'] + part['duration_ticks']
        overlaps = any(begin < stop and start < end for start, stop in speech_ranges)
        allowed, reason = permission(by_id[part['asset_id']], overlaps)
        part.update(play_original_audio=allowed, original_audio_reason=reason)
        if allowed:
            regions.append({'start': begin, 'end': end, 'asset_id': part['asset_id']})
    original = plan_pcm(timeline, assets, store, cancelled, enforce_policy=True)
    speech_pcm = np.zeros(timeline['end_pts'], dtype=np.float64)
    for segment in performance['segments']:
        with store.get(segment['audio']['key']) as handle, wave.open(handle, 'rb') as reader:
            speech = np.frombuffer(reader.readframes(reader.getnframes()), dtype='<i2').astype(np.float64)
        start = timeline['speech_start'] + segment.get('audio_start', 0)
        size = min(len(speech), len(speech_pcm) - start)
        speech_pcm[start:start + size] += speech[:size]
    data = io.BytesIO()
    with wave.open(data, 'wb') as output:
        output.setparams((2, 2, 48000, 0, 'NONE', 'not compressed'))
        output.writeframes(np.clip(np.rint(np.column_stack((speech_pcm, original))), -32768, 32767).astype('<i2').tobytes())
    data.seek(0)
    performance['playback_audio'] = store.put(data, 500 * 1024**2)
    performance['audio_layout'] = AUDIO_LAYOUT
    performance['original_audio_regions'] = regions
    return performance
