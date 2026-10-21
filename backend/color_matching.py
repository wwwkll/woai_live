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

ALGORITHM = 'corner-mean-v2'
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
    return ()


def estimate(rows, times, durations):
    candidates = [np.mean([row[i][0] for i in consensus(row)], axis=0)
                  if consensus(row) else np.full(3, np.nan) for row in rows]
    values = np.asarray(candidates)
    valid = np.isfinite(values).all(axis=1)
    warnings = []
    if not valid.any():
        return {'state': 'review', 'gain': [1., 1., 1.], 'warnings': ['没有至少三个可靠背景角；可能有水印或遮挡'],
                'invalid_ratio': 1., 'frames': len(rows), 'intervals': [[times[0], times[-1]]], 'usable': False}
    logs = np.log(values[valid])
    middle = np.median(logs, axis=0)
    mad = np.median(np.abs(logs - middle), axis=0)
    valid &= np.all(np.abs(np.log(np.maximum(values, 1e-9)) - middle) <= np.maximum(.03, 4.4478 * mad), axis=1)
    weights = np.asarray(durations)
    if not valid.any() or weights[valid].sum() <= 0:
        raise ValueError('没有有效展示时长用于白平衡平均')
    g = np.average(values[valid], axis=0, weights=weights[valid])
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
    if drift > .06 or trend > .06 or np.max(mad) > .03:
        warnings.append('颜色持续漂移或存在多种色调，不能可靠使用整段固定白平衡')
    if np.min(g) < .8 or np.max(g) > 1.25 or np.max(g) / np.min(g) > 1.3:
        warnings.append('校正幅度超出自动安全范围')
    before, after = [], []
    for row, keep in zip(rows, valid):
        if keep:
            for i in consensus(row):
                before.append(float(distance(row[i][1], row[i][2])))
                after.append(float(distance(row[i][1] * g, row[i][2])))
    b, a = float(np.median(before)), float(np.median(after))
    p95 = float(np.percentile(after, 95))
    noop = b <= 3 and float(np.percentile(before, 95)) <= 5 and np.max(np.abs(np.log(g))) <= .04
    if not noop and (p95 > 5 or (b > 2 and a > b * .8)):
        warnings.append('固定校正后的背景色差仍偏大')
    # 先诊断漂移/遮挡，再判断无需调整；禁止相反偏色平均后互相抵消。
    return {'state': 'review' if warnings else ('unchanged' if noop else 'matched'),
            'gain': [1., 1., 1.] if noop else g.tolist(), 'usable': not warnings,
            'warnings': warnings, 'frames': len(rows), 'valid_frames': int(valid.sum()),
            'invalid_ratio': count_ratio, 'invalid_duration_ratio': time_ratio,
            'longest_invalid_seconds': longest, 'intervals': intervals[:30],
            'before_delta_e76': b, 'after_delta_e76': a, 'after_p95': p95,
            'before_p95': float(np.percentile(before, 95)),
            'drift_log_range': drift, 'trend_log_range': trend}


def analyze(path, reference, centers=None, timeout=900, cancelled=None):
    reference = np.asarray(standard_image(reference))
    centers = regions(centers)
    rows, times, durations = [], [], []
    unknown = False
    for rgb, pts, duration, transfer, assumed in video_frames(path, timeout, cancelled):
        if min(rgb.shape[:2]) < 96 or abs(rgb.shape[1] / rgb.shape[0] - reference.shape[1] / reference.shape[0]) > .015:
            raise ValueError('参考图与视频构图比例不同或分辨率过小')
        rows.append(measurements(rgb, reference, centers, transfer))
        times.append(pts)
        durations.append(duration)
        unknown |= assumed
    for i in range(len(times)-1):
        durations[i] = times[i+1] - times[i]
    if durations[-1] <= 0:
        if len(times) < 2:
            raise ValueError('末帧展示时长未知')
        durations[-1] = durations[-2]
    result = estimate(rows, times, durations)
    result.update(algorithm=ALGORITHM, centers=centers, transfer=transfer,
                  color_assumption='SDR标记不完整：传递函数采用sRGB兼容解释；矩阵按已有标记，缺失时按BT.601解释' if unknown else None,
                  duration=times[-1]+durations[-1])
    result['representative_times'] = [float(interval[0]) for interval in result.get('intervals', [])[:3]]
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
            valid = [r for r in records if r and r[3] < .14 and r[4] < .22]
            if len(valid) < 3:
                warnings.append(f'参考图“{label}”背景对应信息不足')
            elif np.median([distance(r[1], r[2]) for r in valid]) > 3:
                warnings.append(f'参考图“{label}”自身有色差，同场景跨片仍可能跳色')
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


def lut_filters(gain, transfer='srgb'):
    """FFmpeg LUT逐通道浮点公式，输入gamma→线性→冻结增益→sRGB；参数不进入shell。"""
    parts = []
    for channel, multiplier in zip('rgb', gain):
        if not math.isfinite(multiplier) or not .25 <= multiplier <= 4:
            raise ValueError('颜色倍率非法')
        x = '(val/255)'
        if transfer == 'bt709':
            lin = f'if(lt({x},0.081),{x}/4.5,pow(({x}+0.099)/1.099,1/0.45))'
        else:
            lin = f'if(lte({x},0.04045),{x}/12.92,pow(({x}+0.055)/1.055,2.4))'
        y = f'({lin}*{multiplier:.10f})'
        expr = f'255*if(lte({y},0.0031308),12.92*{y},1.055*pow({y},1/2.4)-0.055)'
        parts.append(f"{channel}='{expr}'")
    return 'lutrgb=' + ':'.join(parts)
