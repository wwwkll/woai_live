"""全帧四角背景校色；异常帧只影响统计，整片始终使用一个冻结倍率。"""
import hashlib
import io
import itertools
import json
import math
from numbers import Real
import time
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageCms, ImageOps

ALGORITHM = 'corner-mean-v7'
CENTERS = ((.06, .06), (.94, .06), (.06, .94), (.94, .94))
MAX_FRAMES = 90000


def standard_image(source):
    """新参考图在丢弃元数据前转正并实际应用ICC；透明背景不伪装成黑色背景。"""
    picture = Image.open(source)
    if picture.width * picture.height > 20_000_000:
        raise ValueError('参考图片过大')
    picture.load()
    picture = ImageOps.exif_transpose(picture)
    if 'A' in picture.getbands() and picture.getchannel('A').getextrema()[0] < 255:
        raise ValueError('参考图含透明背景，请使用完整背景图片')
    profile = picture.info.get('icc_profile')
    if profile:
        try:
            picture = ImageCms.profileToProfile(picture, ImageCms.ImageCmsProfile(io.BytesIO(profile)),
                                              ImageCms.createProfile('sRGB'), outputMode='RGB')
        except Exception as exc:
            raise ValueError('参考图色彩配置不可读取') from exc
    return picture.convert('RGB')


def linear(values, transfer='srgb'):
    x = np.asarray(values, dtype=np.float64)
    if transfer == 'bt709':
        return np.where(x < .081, x / 4.5, ((x + .099) / 1.099) ** (1 / .45))
    return np.where(x <= .04045, x / 12.92, ((x + .055) / 1.055) ** 2.4)


def encoded(values):
    x = np.maximum(values, 0)
    return np.where(x <= .0031308, 12.92 * x, 1.055 * x ** (1 / 2.4) - .055)


def lab(rgb):
    xyz = np.asarray(rgb) @ np.array([[.4124564, .2126729, .0193339],
                                    [.3575761, .7151522, .1191920],
                                    [.1804375, .0721750, .9503041]])
    xyz /= np.array([.95047, 1, 1.08883])
    f = np.where(xyz > (6 / 29) ** 3, np.cbrt(xyz), xyz / (3 * (6 / 29) ** 2) + 4 / 29)
    return np.stack((116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]),
                     200 * (f[..., 1] - f[..., 2])), axis=-1)


def distance(a, b):
    """Lab欧氏距离ΔE76，仅作背景诊断，不能当成全画面质量评分。"""
    return np.linalg.norm(lab(a) - lab(b), axis=-1)


def video_frames(path, timeout=900, cancelled=None):
    start = time.monotonic()
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        stream.thread_count = 1
        ctx = stream.codec_context
        trc, matrix = int(ctx.color_trc), int(ctx.colorspace)
        if trc not in (1, 2, 13):
            raise ValueError('暂不自动校色：HDR或不支持的视频传递函数')
        if matrix not in (0, 1, 2, 5, 6):
            raise ValueError('暂不自动校色：不支持的视频色彩矩阵')
        if int(ctx.sample_aspect_ratio.numerator if ctx.sample_aspect_ratio else 1) != int(
                ctx.sample_aspect_ratio.denominator if ctx.sample_aspect_ratio else 1):
            raise ValueError('非方形像素视频需先规范显示比例')
        if stream.metadata.get('rotate', '0') not in ('0', ''):
            raise ValueError('带旋转的视频需先转正后校色')
        transfer = 'bt709' if trc == 1 else 'srgb'
        source_matrix = 'ITU709' if matrix == 1 else 'ITU601'
        previous, count = None, 0
        origin = float((stream.start_time or 0) * stream.time_base)
        expected = stream.frames
        for frame in container.decode(stream):
            if time.monotonic() - start > timeout or (cancelled and cancelled()):
                raise ValueError('全帧白平衡检查超时或已取消')
            if frame.pts is None:
                raise ValueError('视频缺少展示时间戳，不能完成全帧检查')
            pts = float(frame.pts * frame.time_base) - origin
            if previous is not None and (pts <= previous or pts - previous > 1):
                raise ValueError('视频时间戳异常或展示间隔过大')
            previous = pts
            if getattr(frame, 'rotation', 0):
                raise ValueError('带旋转的视频需先转正后校色')
            if int(getattr(frame, 'color_trc', trc)) not in (2, trc) or int(frame.colorspace) not in (2, matrix):
                raise ValueError('视频中途色彩标记发生变化')
            rgb = frame.reformat(format='rgb24', src_colorspace=source_matrix,
                                 dst_colorspace=source_matrix,
                                 src_color_range='JPEG' if int(frame.color_range) == 2 else 'MPEG',
                                 dst_color_range='JPEG').to_ndarray()
            duration = float(frame.duration * frame.time_base) if frame.duration else 0
            count += 1
            if count > MAX_FRAMES:
                raise ValueError('视频帧数超出白平衡检查预算')
            yield rgb, pts, duration, transfer, (trc == 2 or matrix == 2)
        if not count or (expected and count != expected):
            raise ValueError('视频未完整解码，不能显示白平衡通过')


def regions(centers=None):
    centers = CENTERS if centers is None else centers
    if (not isinstance(centers, (tuple, list)) or len(centers) != 4
            or any(not isinstance(p, (tuple, list)) or len(p) != 2
                   or not all(isinstance(v, Real) and not isinstance(v, bool)
                              and math.isfinite(v) and .025 <= v <= .975 for v in p) for p in centers)):
        raise ValueError('须选择四个画内采样区域，中心坐标需在2.5%～97.5%之间')
    if any(abs(a[0]-b[0]) < .04-1e-9 and abs(a[1]-b[1]) < .04-1e-9
           for a, b in itertools.combinations(centers, 2)):
        raise ValueError('四个采样区域不能重叠，请分散选取不同背景')
    return tuple(tuple(float(v) for v in p) for p in centers)


def block(picture, center):
    h, w = picture.shape[:2]
    x, y = center
    dx, dy = max(3, round(w * .02)), max(3, round(h * .02))
    cx, cy = round(w * x), round(h * y)
    roi = picture[max(0, cy-dy):min(h, cy+dy), max(0, cx-dx):min(w, cx+dx)]
    return np.asarray(Image.fromarray(roi).resize((24, 24), Image.Resampling.BOX)) / 255.


def measurements(rgb, reference, centers, transfer):
    records = []
    for center in centers:
        v, r = block(rgb, center), block(reference, center)
        vl, rl = linear(v, transfer), linear(r)
        mask = ((v > .02) & (v < .98) & (r > .02) & (r < .98)).all(axis=2)
        if mask.mean() < .6:
            records.append(None)
            continue
        # 固定位置内排除局部遮挡/杂色；中位数仅构建掩码，最终取色仍是算术平均。
        ratios = np.log(np.maximum(rl, 1e-6) / np.maximum(vl, 1e-6))
        pivot = np.median(ratios[mask], axis=0)
        noise = np.median(np.abs(ratios[mask] - pivot), axis=0)
        limit = np.minimum(.22, np.maximum(.06, 4.4478 * noise))
        mask &= np.all(np.abs(ratios - pivot) <= limit, axis=2)
        if mask.mean() < .6:
            records.append(None)
            continue
        va, ra = vl[mask].mean(axis=0), rl[mask].mean(axis=0)
        if min(va.min(), ra.min()) < .004:
            records.append(None)
            continue
        q = ra / va
        residuals = []
        for sy, sx in itertools.product((0, 12), repeat=2):
            part = mask[sy:sy+12, sx:sx+12]
            if part.mean() < .35:
                continue
            rv = rl[sy:sy+12, sx:sx+12][part].mean(axis=0)
            vv = vl[sy:sy+12, sx:sx+12][part].mean(axis=0)
            residuals.append(float(np.max(np.abs(np.log(np.maximum(rv, 1e-6) /
                                                       np.maximum(vv * q, 1e-6))))))
        # 不同背景重绘/水印不能仅凭全块均值通过。
        structure = float(np.mean(np.abs(rl[mask] - vl[mask] * q))) / max(float(ra.mean()), .02)
        records.append((q, va, ra, max(residuals, default=1.), structure, float(mask.mean())))
    return records


def consensus(records):
    valid = [i for i, r in enumerate(records) if r is not None and r[3] <= .14 and r[4] <= .22]
    for size in (4, 3):
        choices = []
        for ids in itertools.combinations(valid, size):
            logs = np.log([records[i][0] for i in ids])
            chroma = logs - logs.mean(axis=1, keepdims=True)
            if np.max(np.ptp(chroma, axis=0)) <= .12 and np.ptp(logs.mean(axis=1)) <= .25:
                choices.append(ids)
        if len(choices) == 1:
            return choices[0]
        if choices:
            break
    # 倍率的相对差在暗背景中会放大小幅色差。仅在旧规则没有唯一解时，
    # 用实际背景的感知误差验证唯一三点组；不把两个一致点提升为可靠证据。
    choices = []
    for ids in itertools.combinations(valid, 3):
        logs = np.log([records[i][0] for i in ids])
        chroma = logs - logs.mean(axis=1, keepdims=True)
        if np.max(np.ptp(chroma, axis=0)) > .2 or np.ptp(logs.mean(axis=1)) > .25:
            continue
        gain = np.mean([records[i][0] for i in ids], axis=0)
        errors = [float(distance(records[i][1] * gain, records[i][2])) for i in ids]
        if np.median(errors) <= 4 and max(errors) <= 6:
            choices.append(ids)
    if len(choices) == 1:
        return choices[0]
    return ()


def reliable_regions(row, fixed_regions=None):
    if fixed_regions is None:
        return consensus(row)
    return fixed_regions if all(row[i] is not None and row[i][3] <= .14 and row[i][4] <= .22
                                for i in fixed_regions) else ()


def refine_gain(rows, valid, weights, initial, fixed_regions=None):
    """以整片共识区域的ΔE76作小步最小二乘，避免暗角倍率噪声支配最终误差。"""
    samples, targets, importance = [], [], []
    for row, keep, weight in zip(rows, valid, weights):
        if not keep:
            continue
        ids = reliable_regions(row, fixed_regions)
        for i in ids:
            samples.append(row[i][1])
            targets.append(row[i][2])
            importance.append(weight / len(ids))
    samples, targets = np.asarray(samples), lab(np.asarray(targets))
    importance = np.sqrt(np.asarray(importance) / sum(importance))[:, None]
    current = np.log(initial)
    def error(value):
        return ((lab(samples * np.exp(value)) - targets) * importance).ravel()
    for _ in range(8):
        residual = error(current)
        jacobian = np.column_stack([(error(current + np.eye(3)[c] * 1e-4) - residual) / 1e-4
                                    for c in range(3)])
        step = np.clip(np.linalg.lstsq(jacobian, -residual, rcond=None)[0], -.1, .1)
        candidate = np.clip(current + step, np.log(.25), np.log(4))
        if np.sum(error(candidate)**2) >= np.sum(residual**2):
            break
        current = candidate
        if np.max(np.abs(step)) < 1e-6:
            break
    if fixed_regions is not None:
        # 均方误差最优不保证中位数和每个区域P95都留有编码余量。
        # 同一固定倍率内小步搜索实际验收指标，不放宽任何验收阈值。
        def quality(value):
            errors = np.linalg.norm(lab(samples * np.exp(value)) - targets, axis=1)
            by_region = errors.reshape(-1, len(fixed_regions))
            return max(float(np.median(errors))/4, float(np.percentile(errors, 95))/6,
                       float(np.max(np.percentile(by_region, 95, axis=0)))/6)
        for step in (.04, .02, .01, .005, .0025):
            for _ in range(3):
                best, score = current, quality(current)
                for channel, direction in itertools.product(range(3), (-1, 1)):
                    candidate = np.clip(current + np.eye(3)[channel] * direction * step,
                                        np.log(.25), np.log(4))
                    candidate_score = quality(candidate)
                    if candidate_score < score:
                        best, score = candidate, candidate_score
                if np.array_equal(best, current):
                    break
                current = best
    return np.exp(current)


def frame_candidates(rows, fixed_regions=None):
    candidates = []
    for row in rows:
        ids = reliable_regions(row, fixed_regions)
        candidates.append(np.mean([row[i][0] for i in ids], axis=0) if ids else np.full(3, np.nan))
    values = np.asarray(candidates)
    valid = np.isfinite(values).all(axis=1)
    if not valid.any():
        return values, valid, np.empty((0, 3)), np.zeros(3)
    logs = np.log(values[valid])
    samples = logs if fixed_regions is None else logs - logs.mean(axis=1, keepdims=True)
    middle = np.median(samples, axis=0)
    mad = np.median(np.abs(samples - middle), axis=0)
    compared = np.log(np.maximum(values, 1e-9))
    if fixed_regions is not None:
        compared -= compared.mean(axis=1, keepdims=True)
    valid &= np.all(np.abs(compared - middle) <= np.maximum(.03, 4.4478 * mad), axis=1)
    return values, valid, logs, mad


def estimate_fixed(rows, times, durations, fixed_regions=None):
    values, valid, logs, mad = frame_candidates(rows, fixed_regions)
    warnings = []
    notes = []
    if not valid.any():
        return {'state': 'review', 'gain': [1., 1., 1.], 'warnings': ['没有至少三个可靠背景角；可能有水印或遮挡'],
                'invalid_ratio': 1., 'frames': len(rows), 'intervals': [[times[0], times[-1]]], 'usable': False}
    weights = np.asarray(durations)
    if not valid.any() or weights[valid].sum() <= 0:
        raise ValueError('没有有效展示时长用于白平衡平均')
    g = np.average(values[valid], axis=0, weights=weights[valid])
    g = refine_gain(rows, valid, weights, g, fixed_regions)
    bad = ~valid
    count_ratio, time_ratio = float(bad.mean()), float(weights[bad].sum() / weights.sum())
    intervals, begin = [], None
    for i, failed in enumerate(bad):
        if failed and begin is None:
            begin = times[i]
        if begin is not None and (not failed or i == len(bad)-1):
            stop = times[i] if not failed else times[i] + durations[i]
            intervals.append([round(begin, 4), round(stop, 4)])
            begin = None
    longest = max((b-a for a, b in intervals), default=0)
    drift = float(np.max(np.percentile(logs, 95, axis=0) - np.percentile(logs, 5, axis=0)))
    window = max(1, len(logs) // 5)
    trend = float(np.max(np.abs(np.mean(logs[:window], axis=0) - np.mean(logs[-window:], axis=0))))
    if max(count_ratio, time_ratio) > .2 or longest > 1:
        warnings.append('异常帧过多或连续遮挡过长，疑似生成异常或水印遮挡，请复查')
    chroma = logs - logs.mean(axis=1, keepdims=True)
    exposure = logs.mean(axis=1)
    chroma_span = float(np.max(np.ptp(np.percentile(chroma, [5, 95], axis=0), axis=0)))
    exposure_span = float(np.ptp(np.percentile(exposure, [5, 95])))
    chroma_trend = float(np.max(np.abs(chroma[:window].mean(axis=0) - chroma[-window:].mean(axis=0))))
    exposure_trend = float(abs(exposure[:window].mean() - exposure[-window:].mean()))
    if chroma_span > .06 or chroma_trend > .06:
        warnings.append('颜色持续漂移或存在多种色调，不能可靠使用整段固定白平衡')
    if exposure_span > .12 or exposure_trend > .12:
        if fixed_regions is None:
            warnings.append('背景亮度持续漂移，不能可靠使用整段固定校正')
        else:
            notes.append('存在亮度变化；按全片固定校正后的实际色差判断，不将明暗变化直接认作遮挡')
    # 稳定的整体偏色允许较大校正，必须同时通过残差、漂移、全片裁切及编码复检。
    if np.min(g) < .5 or np.max(g) > 2 or np.max(g) / np.min(g) > 1.6:
        warnings.append('校正幅度超出自动安全范围')
    before, after = [], []
    region_errors = {i: [] for i in fixed_regions or ()}
    for row, keep in zip(rows, valid):
        if keep:
            for i in reliable_regions(row, fixed_regions):
                before.append(float(distance(row[i][1], row[i][2])))
                error = float(distance(row[i][1] * g, row[i][2]))
                after.append(error)
                if fixed_regions is not None:
                    region_errors[i].append(error)
    b, a = float(np.median(before)), float(np.median(after))
    p95 = float(np.percentile(after, 95))
    noop = b <= 3 and float(np.percentile(before, 95)) <= 5 and np.max(np.abs(np.log(g))) <= .04
    if not noop and (p95 > 6 or a > 4):
        warnings.append('固定校正后的背景色差仍偏大')
    if fixed_regions is not None and any(np.percentile(errors, 95) > 6 for errors in region_errors.values()):
        warnings.append('固定校正后的个别背景区域色差仍偏大')
    # 先诊断漂移/遮挡，再判断无需调整；禁止相反偏色平均后互相抵消。
    return {'state': 'review' if warnings else ('unchanged' if noop else 'matched'),
            'gain': [1., 1., 1.] if noop else g.tolist(), 'usable': not warnings,
            'notes': notes,
            'warnings': warnings, 'frames': len(rows), 'valid_frames': int(valid.sum()),
            'invalid_ratio': count_ratio, 'invalid_duration_ratio': time_ratio,
            'longest_invalid_seconds': longest, 'intervals': intervals[:30],
            'before_delta_e76': b, 'after_delta_e76': a, 'after_p95': p95,
            'before_p95': float(np.percentile(before, 95)),
            'drift_log_range': drift, 'trend_log_range': trend,
            'chroma_log_range': chroma_span, 'exposure_log_range': exposure_span}


def temporal_regions(rows, durations):
    """查找整段颜色稳定的独立区域，不让局部桌垫变化或逐帧换组伪造漂移。"""
    weights = np.asarray(durations)
    stable = []
    for i in range(4):
        valid = np.array([r[i] is not None and r[i][3] <= .14 and r[i][4] <= .22 for r in rows])
        if valid.mean() < .8 or weights[valid].sum() < weights.sum() * .8:
            continue
        logs = np.log([r[i][0] for r, keep in zip(rows, valid) if keep])
        chroma = logs - logs.mean(axis=1, keepdims=True)
        window = max(1, len(chroma) // 5)
        if (np.max(np.ptp(np.percentile(chroma, [5, 95], axis=0), axis=0)) <= .06
                and np.max(np.abs(chroma[:window].mean(axis=0) - chroma[-window:].mean(axis=0))) <= .06):
            stable.append(i)
    return stable


def estimate(rows, times, durations):
    result = estimate_fixed(rows, times, durations)
    if result['usable']:
        return result
    stable = temporal_regions(rows, durations)
    anchors = [set(consensus(row)) for row in rows]
    weights = np.asarray(durations)
    for size in (4, 3):
        candidates = []
        for ids in itertools.combinations(stable, size):
            anchored = np.array([set(ids).issubset(anchor) for anchor in anchors])
            if anchored.mean() < 1/3 or weights[anchored].sum() < weights.sum()/3:
                continue
            candidate = estimate_fixed(rows, times, durations, ids)
            if candidate['usable']:
                candidates.append((ids, candidate))
        if len(candidates) == 1:
            ids, candidate = candidates[0]
            return {**candidate, 'sampling_strategy': 'temporal-consensus',
                    'fixed_regions': [i + 1 for i in ids], 'initial_diagnostics': result['warnings']}
        if candidates:
            break
    return result


def boundary_samples(frames, references, centers, fixed_regions=None):
    samples = []
    for (rgb, transfer), reference in zip(frames, references):
        if abs(rgb.shape[1]/rgb.shape[0] - reference.shape[1]/reference.shape[0]) > .015:
            raise ValueError('首尾参考图与视频构图比例不同，不能验证校正后色调')
        row = measurements(rgb, reference, centers, transfer)
        ids = reliable_regions(row, fixed_regions)
        displayed = measurements(rgb, reference, centers, 'srgb')
        if len(ids) < 3 or any(displayed[i] is None for i in ids):
            raise ValueError('首尾帧没有三个可靠对应背景区域，不能验证校正后色调')
        source = np.asarray([row[i][1] for i in ids])
        target = np.asarray([row[i][2] for i in ids])
        before = float(np.median([distance(displayed[i][1], displayed[i][2]) for i in ids]))
        samples.append((source, target, before, ids))
    return samples


def anchor_gain(result, rows, frames, references, centers):
    """首尾参照图约束先于全片平均最优；仍只求一组固定RGB倍率。"""
    fixed = tuple(i-1 for i in result['fixed_regions']) if result.get('fixed_regions') else None
    boundaries = boundary_samples(frames, references, centers, fixed)
    limits = [min(3., before + .15) for _, _, before, _ in boundaries]
    # 复用源片既有可靠帧；优化时有界抽取，接受前在所有可靠帧重新验证。
    _, valid, _, _ = frame_candidates(rows, fixed)
    source, target, labels = [], [], []
    for row, keep in zip(rows, valid):
        if keep:
            for i in reliable_regions(row, fixed):
                source.append(row[i][1]); target.append(row[i][2]); labels.append(i)
    source, target, labels = np.asarray(source), lab(np.asarray(target)), np.asarray(labels)
    # 每个区域分别沿时间抽取，避免等步长索引恰好只落在某一角而产生采样混叠。
    selected = [np.flatnonzero(labels == i) for i in np.unique(labels)]
    indices = np.concatenate([ids[np.linspace(0, len(ids)-1, min(384, len(ids))).astype(int)]
                              for ids in selected])
    boundary_targets = [lab(target) for _, target, _, _ in boundaries]

    def metrics(value, sampled=False):
        gain = np.exp(value)
        selected = indices if sampled else np.arange(len(source))
        errors = np.linalg.norm(lab(source[selected] * gain) - target[selected], axis=1)
        quality = max(float(np.median(errors))/3.8, float(np.percentile(errors, 95))/5.7)
        if fixed:
            quality = max(quality, *(float(np.percentile(errors[labels[selected] == i], 95))/5.7
                                     for i in fixed if np.any(labels[selected] == i)))
        endpoint_errors = [float(np.median(np.linalg.norm(lab(s * gain) - t, axis=1)))
                           for (s, _, _, _), t in zip(boundaries, boundary_targets)]
        score = max([quality] + [error/max(limit, .05) for error, limit in zip(endpoint_errors, limits)])
        return score, errors, endpoint_errors

    current = np.log(result['gain'])
    directions = np.asarray([v for v in itertools.product((-1, 0, 1), repeat=3) if any(v)])
    if metrics(current)[0] > 1:
        for step in (.04, .02, .01, .005, .0025, .001):
            for _ in range(5):
                candidates = [current] + [np.clip(current+step*v, np.log(.5), np.log(2)) for v in directions]
                best = min(candidates, key=lambda v: metrics(v, sampled=True)[0])
                if np.array_equal(best, current):
                    break
                current = best
    _, errors, endpoints = metrics(current)
    gain = np.exp(current)
    usable = (np.median(errors) <= 4 and np.percentile(errors, 95) <= 6
              and np.max(gain)/np.min(gain) <= 1.6
              and all(error <= limit for error, limit in zip(endpoints, limits)))
    if fixed:
        usable &= all(np.percentile(errors[labels == i], 95) <= 6 for i in fixed)
    return {**result, 'gain': gain.tolist(), 'usable': bool(usable),
            'state': ('unchanged' if result['state'] == 'unchanged' and np.max(abs(gain-1)) < 1e-6
                      else 'matched') if usable else 'review',
            'after_delta_e76': float(np.median(errors)), 'after_p95': float(np.percentile(errors, 95)),
            'endpoint_analysis': {side: {'before_delta_e76': samples[2], 'after_delta_e76': after,
                                        'limit': limit, 'regions': [i+1 for i in samples[3]]}
                                  for side, samples, after, limit in zip(('start','end'), boundaries, endpoints, limits)},
            'warnings': result['warnings'] + ([] if usable else ['固定校正不能同时保持首尾参考色调，保留原色'])}


def analyze(path, reference, centers=None, timeout=900, cancelled=None, end_reference=None):
    reference = np.asarray(standard_image(reference))
    ending = np.asarray(standard_image(end_reference)) if end_reference else None
    centers = regions(centers)
    rows, times, durations = [], [], []
    unknown = False
    first_frame = last_frame = None
    for rgb, pts, duration, transfer, assumed in video_frames(path, timeout, cancelled):
        if min(rgb.shape[:2]) < 96 or abs(rgb.shape[1] / rgb.shape[0] - reference.shape[1] / reference.shape[0]) > .015:
            raise ValueError('参考图与视频构图比例不同或分辨率过小')
        rows.append(measurements(rgb, reference, centers, transfer))
        times.append(pts)
        durations.append(duration)
        unknown |= assumed
        if ending is not None:
            if first_frame is None:
                first_frame = (rgb.copy(), transfer)
            last_frame = (rgb, transfer)
    for i in range(len(times)-1):
        durations[i] = times[i+1] - times[i]
    if durations[-1] <= 0:
        if len(times) < 2:
            raise ValueError('末帧展示时长未知')
        durations[-1] = durations[-2]
    result = estimate(rows, times, durations)
    if ending is not None and result['usable']:
        try:
            result = anchor_gain(result, rows, (first_frame, last_frame), (reference, ending), centers)
        except ValueError as exc:
            result = {**result, 'usable': False, 'state': 'review', 'warnings': result['warnings'] + [str(exc)]}
    if not result.get('valid_frames') and not result.get('usable'):
        # 两处证据只用于解释哪几处不一致，不据此放宽至少三处共识的应用条件。
        medians = []
        for i in range(4):
            good = [r[i][0] for r in rows if r[i] is not None and r[i][3] <= .14 and r[i][4] <= .22]
            medians.append(np.median(np.log(good), axis=0) if len(good) >= len(rows)*.6 else None)
        pairs = []
        for i, j in itertools.combinations(range(4), 2):
            if medians[i] is None or medians[j] is None:
                continue
            difference = medians[i] - medians[j]
            if np.max(np.abs(difference-difference.mean())) <= .12 and abs(difference.mean()) <= .25:
                pairs.append((i, j))
        if len(pairs) == 1:
            result['inconsistent_regions'] = [i+1 for i in range(4) if i not in pairs[0]]
            result['warnings'].append('仅有两个区域一致；请对照参考图与视频检查区域 '
                + '、'.join(map(str, result['inconsistent_regions'])) + ' 的局部光照或画面差异，暂保留原色')
    result.update(algorithm=ALGORITHM, centers=centers, transfer=transfer,
                  color_assumption='SDR标记不完整：传递函数采用sRGB兼容解释；矩阵按已有标记，缺失时按BT.601解释' if unknown else None,
                  duration=times[-1]+durations[-1])
    result['representative_times'] = [float(interval[0]) for interval in result.get('intervals', [])[:3]]
    return result


def verify_encoded(source, proxy, reference, centers, gain, cancelled=None, end_reference=None):
    """按源PTS及原片可靠区域复检已应用参数，不在代理上重新拟合/筛选倍率。"""
    reference = np.asarray(standard_image(reference))
    ending = np.asarray(standard_image(end_reference)) if end_reference else None
    centers = regions(centers)
    rows, times, source_end = [], [], 0.
    source_first = source_last = proxy_first = proxy_last = None
    for rgb, pts, duration, transfer, assumed in video_frames(source, cancelled=cancelled):
        rows.append(measurements(rgb, reference, centers, transfer))
        times.append(pts)
        source_end = pts + (duration if duration > 0 else (times[-1]-times[-2] if len(times) > 1 else .04))
        if ending is not None:
            if source_first is None:
                source_first = (rgb.copy(), transfer)
            source_last = (rgb, transfer)
    plan = estimate(rows, times, [times[i+1]-t for i, t in enumerate(times[:-1])] + [source_end-times[-1]])
    if not plan['usable']:
        raise ValueError('原片没有可复现的可靠白平衡方案，不能完成编码复检')
    fixed_regions = tuple(i - 1 for i in plan['fixed_regions']) if plan.get('fixed_regions') else None
    _, valid, _, _ = frame_candidates(rows, fixed_regions)
    timestamps = np.asarray(times)
    errors, deltas, invalid, count, proxy_end = [], [], 0, 0, 0.
    region_deltas = {i: [] for i in fixed_regions or ()}
    for rgb, pts, duration, transfer, assumed in video_frames(proxy, cancelled=cancelled):
        if ending is not None:
            if proxy_first is None:
                proxy_first = rgb.copy()
            proxy_last = rgb
        count += 1
        proxy_end = pts + (duration if duration > 0 else .04)
        position = int(np.searchsorted(timestamps, pts))
        index = min((i for i in (position-1, position) if 0 <= i < len(times)),
                    key=lambda i: abs(times[i]-pts))
        if abs(times[index]-pts) > max(.1, (times[1]-times[0]) if len(times) > 1 else .1):
            raise ValueError('编码后帧时间无法对应原片')
        if not valid[index]:
            invalid += 1
            continue
        original = rows[index]
        actual = measurements(rgb, reference, centers, transfer)
        ids = reliable_regions(original, fixed_regions)
        # 只检验原片已确定的区域；重新估算会把编码噪声误认为另一批遮挡/离群帧。
        if any(actual[i] is None or actual[i][3] > .14 or actual[i][4] > .22 for i in ids):
            invalid += 1
            continue
        for i in ids:
            delta = float(distance(actual[i][1], actual[i][2]))
            deltas.append(delta)
            if fixed_regions is not None:
                region_deltas[i].append(delta)
            errors.append(float(distance(actual[i][1], original[i][1] * gain)))
    if not deltas:
        raise ValueError('编码后没有可复检的源片对应背景区域')
    if abs(source_end-proxy_end) > .08:
        raise ValueError('编码后视频展示时长与原片不一致，复检未完成')
    result = {'encoded_delta_e76': float(np.median(deltas)),
              'encoded_p95': float(np.percentile(deltas, 95)),
              'encoding_error_p95': float(np.percentile(errors, 95)),
              'encoded_invalid_ratio': invalid/count, 'encoded_frames': count}
    result['usable'] = (result['encoded_invalid_ratio'] <= .2 and result['encoded_delta_e76'] <= 4
                        and result['encoded_p95'] <= 6 and result['encoding_error_p95'] <= 2)
    if fixed_regions is not None:
        result['encoded_region_p95_max'] = max(float(np.percentile(values, 95)) for values in region_deltas.values())
        result['usable'] &= result['encoded_region_p95_max'] <= 6
    if ending is not None:
        boundaries = boundary_samples((source_first, source_last), (reference, ending), centers, fixed_regions)
        checks = {}
        for side, rgb, target, samples in zip(('start','end'), (proxy_first,proxy_last), (reference,ending), boundaries):
            actual = measurements(rgb, target, centers, 'srgb')
            ids = samples[3]
            if any(actual[i] is None for i in ids):
                raise ValueError('编码后首尾帧对应区域不可复检')
            delta = float(np.median([distance(actual[i][1], actual[i][2]) for i in ids]))
            # 使用本次实测编码误差作余量，而非让原本正确的近零误差片因量化失败。
            # 无论编码余量多大，首尾实际色差仍不得超过3.25。
            limit = min(3.25, min(3., samples[2]+.15) + result['encoding_error_p95'])
            checks[side] = {'before_delta_e76': samples[2], 'after_delta_e76': delta, 'limit': limit}
            result['usable'] &= delta <= limit
        result['encoded_endpoint_checks'] = checks
    return result


def compare_references(reference, others, centers=None):
    primary = np.asarray(standard_image(reference))
    warnings = []
    for label, path in others:
        try:
            other = np.asarray(standard_image(path))
            if abs(primary.shape[1]/primary.shape[0]-other.shape[1]/other.shape[0]) > .015:
                warnings.append(f'参考图“{label}”构图比例不同，无法比较背景')
                continue
            records = measurements(other, primary, regions(centers), 'srgb')
            ids = consensus(records)
            if not ids:
                warnings.append(f'参考图“{label}”背景对应信息不足')
                continue
            valid = [records[i] for i in ids]
            logs = np.log([r[0] for r in valid])
            chroma = logs - logs.mean(axis=1, keepdims=True)
            delta = float(np.median([distance(r[1], r[2]) for r in valid]))
            if delta > 5 and np.max(np.abs(np.median(chroma, axis=0))) > .06:
                warnings.append(f'参考图“{label}”与当前参考图背景色调不同（ΔE76 {delta:.1f}），请对照图片检查')
            elif delta > 5 and abs(float(np.median(logs.mean(axis=1)))) > .12:
                warnings.append(f'参考图“{label}”与当前参考图背景亮度不同（ΔE76 {delta:.1f}），请对照图片检查')
        except Exception:
            warnings.append(f'参考图“{label}”不可读取')
    return warnings


def fingerprint(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def clipping(path, gain, cancelled=None):
    """逐帧统计新增裁切，全画面与中央主体区分别保护，不丢弃遮挡帧。"""
    maximum, central = 0., 0.
    for rgb, pts, duration, transfer, assumed in video_frames(path, cancelled=cancelled):
        lut = linear(np.arange(256) / 255, transfer)[:, None] * gain
        clipped = ((lut > 1) & (np.arange(256)[:, None] < 255))
        mask = np.stack([clipped[rgb[..., c], c] for c in range(3)], axis=-1).any(axis=2)
        h, w = mask.shape
        maximum = max(maximum, float(mask.mean()))
        central = max(central, float(mask[int(h*.1):int(h*.9), int(w*.2):int(w*.8)].mean()))
    return {'new_clipping_ratio': maximum, 'central_clipping_ratio': central}


def lut_filters(gain, transfer='srgb', bit_depth=8):
    """FFmpeg LUT逐通道浮点公式，输入gamma→线性→冻结增益→sRGB；参数不进入shell。"""
    if bit_depth not in (8, 16):
        raise ValueError('不支持的校色位深')
    maximum = (1 << bit_depth) - 1
    parts = []
    for channel, multiplier in zip('rgb', gain):
        if not math.isfinite(multiplier) or not .25 <= multiplier <= 4:
            raise ValueError('颜色倍率非法')
        x = f'(val/{maximum})'
        if transfer == 'bt709':
            lin = f'if(lt({x},0.081),{x}/4.5,pow(({x}+0.099)/1.099,1/0.45))'
        else:
            lin = f'if(lte({x},0.04045),{x}/12.92,pow(({x}+0.055)/1.055,2.4))'
        y = f'({lin}*{multiplier:.10f})'
        expr = f'{maximum}*if(lte({y},0.0031308),12.92*{y},1.055*pow({y},1/2.4)-0.055)'
        parts.append(f"{channel}='{expr}'")
    return 'lutrgb=' + ':'.join(parts)
