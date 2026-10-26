"""轻量端点姿态建议；分数不是概率，所有结果仍需人工确认。"""
import io
import math
import numpy as np

import av
from PIL import Image, ImageFilter, ImageOps


ALGORITHM = 'regional-structure-v2'
MIN_SCORE = 0.80
MIN_MARGIN = 0.035


def video_endpoints(path, start, end):
    """仅取有效区间首帧和末帧，不以邻近的中间帧替代端点。"""
    if not 0 <= start < end:
        raise ValueError('有效视频区间非法')
    result = {}
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        stream.thread_count = 1
        origin = float((stream.start_time or 0) * stream.time_base)
        for side, seek in (('start', start), ('end', max(start, end - 1))):
            container.seek(int((seek + origin) / stream.time_base), stream=stream, backward=True)
            selected = None
            for frame in container.decode(stream):
                if frame.pts is None:
                    continue
                timestamp = float(frame.pts * stream.time_base) - origin
                if timestamp + 1e-7 < start:
                    continue
                if timestamp >= end - 1e-7:
                    break
                selected = (frame.to_image(), timestamp)
                if side == 'start':
                    break
            if selected is None:
                raise ValueError('有效区间没有可解码端点')
            result[side] = selected
    return result


def prepare(picture):
    picture = ImageOps.exif_transpose(picture).convert('L')
    # 降采样和轻微平滑抑制编码噪声；保留手臂、躯干的空间位置。
    return picture.resize((64, 64), Image.Resampling.LANCZOS).filter(ImageFilter.GaussianBlur(.65))


def _region_score(a, b):
    x, y = np.asarray(a, dtype=np.float32), np.asarray(b, dtype=np.float32)
    x, y = x - x.mean(), y - y.mean()
    vx, vy = float(np.mean(x*x)), float(np.mean(y*y))
    if min(vx, vy) < 12:
        return None  # 平坦背景不提供姿态证据。
    cov = float(np.mean(x*y))
    correlation = max(0, cov / math.sqrt(vx * vy))
    # 去除均值以容忍曝光变化，但不独立移动每个身体部位。
    gain = min(1.5, max(.65, math.sqrt(vx / vy)))
    residual = float(np.mean(np.abs(x - y * gain)))
    return .65 * correlation + .35 * max(0, 1 - residual / 45)


def similarity(frame, reference):
    a, b = prepare(frame), prepare(reference)
    if max(frame.width / frame.height, reference.width / reference.height) / min(
            frame.width / frame.height, reference.width / reference.height) > 1.12:
        return 0.0  # 不拉伸明显不同的构图来制造匹配。
    best = 0.0
    # 仅整体小幅平移，避免把不同姿势的局部对齐成同一姿势。
    for scale in (.96, 1.0, 1.04):
        aligned = b if scale == 1 else b.transform((64, 64), Image.Transform.AFFINE,
            (scale, 0, 32*(1-scale), 0, scale, 32*(1-scale)), Image.Resampling.BICUBIC)
        for dx, dy in ((x, y) for x in (-4, -2, 0, 2, 4) for y in (-4, -2, 0, 2, 4)):
            scores = []
            # 主体及手臂/躯干权重高于整图；背景与人脸一致不能决定动作。
            for box, weight in (((4, 4, 60, 60), .20),
                                ((12, 8, 52, 60), .30),
                                ((4, 24, 60, 60), .50)):
                moved = tuple(v + (dx if i % 2 == 0 else dy) for i, v in enumerate(box))
                score = _region_score(a.crop(box), aligned.crop(moved))
                if score is not None:
                    scores.append((score, weight))
            if scores:
                best = max(best, sum(s * w for s, w in scores) / sum(w for _, w in scores))
    return round(best, 6)


def rank(frame, references):
    candidates = sorted(({'pose_id': id, 'score': similarity(frame, picture)}
                         for id, picture in references.items()),
                        key=lambda item: (-item['score'], item['pose_id']))
    best = candidates[0]['score'] if candidates else 0
    margin = best - candidates[1]['score'] if len(candidates) > 1 else best
    accepted = bool(candidates and best >= MIN_SCORE and margin >= MIN_MARGIN)
    return {'pose_id': candidates[0]['pose_id'] if accepted else None,
            'reason': 'suggested' if accepted else ('ambiguous' if best >= MIN_SCORE else 'low_score'),
            'score': best, 'margin': round(margin, 6), 'candidates': candidates[:3]}


def recognize(path, start, end, poses, store):
    references, skipped = {}, []
    for pose in poses:
        ref = pose['data'].get('reference')
        if not ref:
            continue
        try:
            with store.get(ref['key']) as source, Image.open(source) as picture:
                if picture.width * picture.height > 20_000_000:
                    raise ValueError('参考图过大')
                references[pose['id']] = ImageOps.exif_transpose(picture).convert('RGB')
        except (OSError, ValueError, KeyError, Image.DecompressionBombError):
            skipped.append(pose['id'])
    endpoints = video_endpoints(path, start, end)
    result = {'algorithm': ALGORITHM, 'min_score': MIN_SCORE, 'min_margin': MIN_MARGIN,
              'skipped_references': skipped}
    for side, (picture, timestamp) in endpoints.items():
        output = io.BytesIO()
        picture.thumbnail((480, 480))
        picture.save(output, 'PNG')
        output.seek(0)
        result[side] = {**rank(picture, references), 'time': timestamp,
                        'frame': store.put(output, 10 * 1024**2)}
    return result
