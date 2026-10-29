"""冻结素材清单的场景统一目标离线实验；不接入生产校色或数据库。"""
import argparse
import hashlib
import itertools
import json
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw

from .color_matching import standard_image, linear, encoded, lab as linear_lab
from .color_experiment import background_mask, subject_mask

NAMES = ('current', 'own_gain', 'scene_gain', 'scene_curve')
WIDTH, HEIGHT, FPS = 288, 512, 25
NODES = np.linspace(.05, .95, 19)


def lab(rgb):
    """输入为sRGB显示码值；生产lab入口需要线性RGB，不能跳过逆传递函数。"""
    return linear_lab(linear(rgb))


def distance(a, b):
    return np.linalg.norm(lab(a) - lab(b), axis=-1)


def resize(rgb):
    return np.asarray(Image.fromarray(rgb).resize((WIDTH, HEIGHT), Image.Resampling.BOX))


def decode(path):
    """显式沿用帧矩阵与范围读RGB；返回相对PTS，未知时才用帧率。"""
    frames = []
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        rate = float(stream.average_rate or FPS)
        for index, frame in enumerate(container.decode(stream)):
            matrix = int(frame.colorspace)
            # 与生产约定一致：未标记的SDR采用BT.709；不自动接受HDR。
            transfer = int(stream.codec_context.color_trc)
            if transfer in (16, 18):
                raise ValueError('实验不接受HDR源')
            if matrix not in (1, 5, 6):
                matrix = 1
            value_range = int(frame.color_range)
            if value_range not in (1, 2):
                value_range = 1
            rgb = frame.reformat(format='rgb24', src_colorspace=matrix,
                                dst_colorspace=matrix, src_color_range=value_range,
                                dst_color_range=2).to_ndarray()
            t = float(frame.pts * frame.time_base) if frame.pts is not None else index / rate
            frames.append((t, resize(rgb)))
    if not frames:
        raise ValueError(f'无视频帧：{path}')
    origin = frames[0][0]
    return [(t - origin, rgb) for t, rgb in frames]


def nearest(frames, t):
    return min(frames, key=lambda row: abs(row[0] - t))[1]


def quantile_signature(frames, mask=None):
    """只用固定几何外缘；分位log统计减小极黑/极亮像素的支配。"""
    if mask is None:
        mask = background_mask(HEIGHT, WIDTH)
    pixels = np.concatenate([linear(rgb / 255.)[mask] for rgb in frames])
    return np.log(np.maximum(np.quantile(pixels, NODES, axis=0), .004))


def parameters(source, target, curve=False):
    sx, tx = source.mean(axis=0), target.mean(axis=0)
    slope = np.ones(3)
    if curve:
        variance = ((source - sx) ** 2).sum(axis=0)
        estimate = ((source - sx) * (target - tx)).sum(axis=0) / np.maximum(variance, 1e-8)
        slope = np.clip(estimate, .95, 1.05)
    offset = np.clip(tx - slope * sx, np.log(.5), np.log(2))
    return {'slope': slope.tolist(), 'offset': offset.tolist()}


def apply(rgb, params):
    values = linear(rgb / 255.)
    corrected = np.exp(np.log(np.maximum(values, 1e-6)) * params['slope'] + params['offset'])
    return np.rint(np.clip(encoded(corrected), 0, 1) * 255).astype(np.uint8)


def displayed(rgb, transfer):
    return np.rint(np.clip(encoded(linear(rgb / 255., transfer)), 0, 1) * 255).astype(np.uint8)


def regions(a, b):
    """区域中位Lab差为内容混杂的颜色诊断，不冒充配准后的肤色误差。"""
    result = {}
    masks = {'outer': background_mask(HEIGHT, WIDTH), 'center': subject_mask(HEIGHT, WIDTH)}
    for name, mask in masks.items():
        aa, bb = lab(a / 255.)[mask], lab(b / 255.)[mask]
        med_a, med_b = np.median(aa, axis=0), np.median(bb, axis=0)
        delta = med_a - med_b
        pixel = distance(a / 255., b / 255.)[mask]
        result[name] = {'median_lab_distance': float(np.linalg.norm(delta)),
                        'chroma_distance': float(np.linalg.norm(delta[1:])),
                        'lightness_difference': float(abs(delta[0])),
                        'pixel_delta_median_diagnostic': float(np.median(pixel))}
    return result


def contact_sheet(columns, labels, destination):
    canvas = Image.new('RGB', (WIDTH * len(columns), HEIGHT + 32), (28, 28, 28))
    draw = ImageDraw.Draw(canvas)
    for index, (rgb, label) in enumerate(zip(columns, labels)):
        canvas.paste(Image.fromarray(rgb), (index * WIDTH, 32))
        draw.text((index * WIDTH + 6, 8), label, fill='white')
    canvas.save(destination)


def render(items, objects, output, filename, names=NAMES, transform=None):
    """统一25fps的静音四列预览；仅为离线观看，不是生产代理。"""
    path = output / filename
    checks = []
    with av.open(str(path), 'w') as container:
        stream = container.add_stream('libx264', rate=FPS)
        stream.width, stream.height = WIDTH * len(names), HEIGHT + 32
        stream.pix_fmt = 'yuv420p'
        stream.codec_context.colorspace = 1
        stream.codec_context.color_range = 1
        stream.codec_context.color_trc = 13
        stream.codec_context.color_primaries = 1
        stream.options = {'crf': '18', 'preset': 'fast'}
        frame_index = 0
        for item in items:
            raw, proxy = decode(objects / item['object']), decode(objects / item['proxy'])
            duration = max(raw[-1][0], proxy[-1][0]) + 1 / FPS
            checks.append({'code': item['code'], 'start_frame': frame_index,
                           'frames': round(duration * FPS)})
            for step in range(round(duration * FPS)):
                t = step / FPS
                source = displayed(nearest(raw, t), item.get('transfer') or 'srgb')
                base = nearest(proxy, t)
                columns = ([base] + [transform(base, item['parameters'][n]) for n in names[1:]]
                           if transform else [base] + [apply(source, item['parameters'][n]) for n in names[1:]])
                rgb = np.concatenate(columns, axis=1)
                canvas = Image.new('RGB', (WIDTH * len(names), HEIGHT + 32), (28, 28, 28))
                canvas.paste(Image.fromarray(rgb), (0, 32))
                draw = ImageDraw.Draw(canvas)
                for index, name in enumerate(names):
                    draw.text((index * WIDTH + 4, 8), f'{name} | {item["code"][-6:]}', fill='white')
                frame = av.VideoFrame.from_ndarray(np.asarray(canvas), format='rgb24')
                frame = frame.reformat(format='yuv420p', src_colorspace=1, dst_colorspace=1,
                                       src_color_range=2, dst_color_range=1)
                frame.colorspace, frame.color_range = 1, 1
                frame.pts, frame.time_base = frame_index, Fraction(1, FPS)
                for packet in stream.encode(frame):
                    container.mux(packet)
                frame_index += 1
            print('rendered', item['code'], flush=True)
        for packet in stream.encode():
            container.mux(packet)
    # 完整解码，检查预览实际帧数和像素尺寸，避免交付坏文件。
    junction_images = []
    with av.open(str(path)) as container:
        decoded_count = 0
        for decoded_frame in container.decode(video=0):
            assert decoded_frame.width == WIDTH * len(names) and decoded_frame.height == HEIGHT + 32
            if filename == 'reported-27-33.mp4' and decoded_count in (checks[1]['start_frame'] - 1, checks[1]['start_frame']):
                junction_images.append(decoded_frame.reformat(
                    format='rgb24', src_colorspace=1, dst_colorspace=1,
                    src_color_range=1, dst_color_range=2).to_ndarray())
            decoded_count += 1
        assert decoded_count == frame_index
    if junction_images:
        Image.fromarray(np.concatenate(junction_images, axis=0)).save(output / 'encoded-junction-27-33.png')
    return {'file': filename, 'frames': frame_index, 'seconds': frame_index / FPS,
            'clips': checks, 'decoded_frames': decoded_count, 'audio': False}


def run(manifest, objects, output):
    output.mkdir(parents=True, exist_ok=True)
    payload = manifest.read_bytes()
    (output / 'manifest.snapshot.json').write_bytes(payload)
    rows = json.loads(payload)
    rows = [r for r in rows if all(r.get(k) and (objects / r[k]).is_file()
                                 for k in ('object', 'proxy', 'reference')) and r.get('gain')]
    if len({r['code'] for r in rows}) != len(rows):
        raise ValueError('素材code重复')
    reference_keys = sorted({r['reference'] for r in rows} | {r['end_reference'] for r in rows if r.get('end_reference')})
    references = {k: resize(np.asarray(standard_image(objects / k))) for k in reference_keys}
    ref_signatures = {k: quantile_signature([rgb]) for k, rgb in references.items()}
    # 每张参考图等权，不能让素材多的姿态控制场景目标；目标是统计量而非平均拼图。
    canonical = np.median(np.stack(list(ref_signatures.values())), axis=0)
    medoid = min(reference_keys, key=lambda k: float(np.abs(ref_signatures[k] - canonical).mean()))
    contact_sheet(list(references.values()), [k[:8] for k in references], output / 'references.png')
    Image.fromarray(references[medoid]).save(output / 'target-medoid.png')
    boundaries, results = {}, []
    for index, item in enumerate(rows, 1):
        print(f'fit {index}/{len(rows)} {item["code"]}', flush=True)
        raw, proxy = decode(objects / item['object']), decode(objects / item['proxy'])
        # 拟合用奇数九个时间点；其间八个时间点用于留出诊断。
        times = np.linspace(0, raw[-1][0], 17)
        sampled = [displayed(nearest(raw, t), item.get('transfer') or 'srgb') for t in times]
        signature = quantile_signature(sampled[::2])
        item['parameters'] = {'own_gain': parameters(signature, ref_signatures[item['reference']]),
                              'scene_gain': parameters(signature, canonical),
                              'scene_curve': parameters(signature, canonical, True)}
        mapped = {'current': [nearest(proxy, t) for t in times],
                  **{n: [apply(rgb, item['parameters'][n]) for rgb in sampled] for n in NAMES[1:]}}
        # 参考图只在对应的首/尾评价；整段中间帧不与姿态不同的参考图做像素误差。
        endpoints = {}
        for name in NAMES:
            first, last = mapped[name][0], mapped[name][-1]
            endpoints[name] = {'first_reference': regions(first, references[item['reference']]),
                               'last_reference': regions(last, references.get(item.get('end_reference'), references[item['reference']])),
                               'holdout_signature_error': float(np.abs(quantile_signature(mapped[name][1::2]) - canonical).mean()),
                               'new_highlight_fraction_max': max(float(np.mean(np.any((b >= 254) & (a < 254), axis=2)))
                                                                 for a, b in zip(sampled, mapped[name]))}
        boundaries[item['code']] = {n: (mapped[n][0], mapped[n][-1]) for n in NAMES}
        record = {k: item.get(k) for k in ('code', 'name', 'reference', 'end_reference', 'object', 'proxy', 'transfer')}
        record.update(parameters=item['parameters'], metrics=endpoints, sampled_frames=len(sampled))
        results.append(record)
        contact_sheet([mapped[n][0] for n in NAMES], NAMES, output / f'{item["code"]}.png')
    # 有向边：A结束参考图等于B起始参考图；不是按颜色聚类，也不冒充运行库合法路径。
    pairs = []
    for a, b in itertools.permutations(rows, 2):
        if a.get('end_reference') != b['reference']:
            continue
        pairs.append({'a': a['code'], 'b': b['code'], 'same_reference': True,
                      'metrics': {n: regions(boundaries[a['code']][n][1], boundaries[b['code']][n][0]) for n in NAMES}})
        if len(pairs) % 25 == 0:
            print('evaluated reference-connected pairs', len(pairs), flush=True)
    def by_number(number, reverse=False):
        matches = [r for r in rows if f'_{number:05d}-' in r['name'] and (r['reference'] != r.get('end_reference') if reverse else True)]
        # 正向0027在本冻结清单中的标识；避免依赖控制台中文解码。
        if number == 27:
            wanted = 'VID-27CE57D053D6' if reverse else 'VID-9C4255F5574F'
            return next(r for r in matches if r['code'] == wanted)
        return matches[0]
    a, b = by_number(27), by_number(33)
    control = {'a': a['code'], 'b': b['code'], 'same_reference': a['end_reference'] == b['reference'],
               'metrics': {n: regions(boundaries[a['code']][n][1], boundaries[b['code']][n][0]) for n in NAMES}}
    cycle = [a, by_number(47), by_number(27, True), b]
    assert all(x['end_reference'] == y['reference'] for x, y in zip(cycle, cycle[1:] + cycle[:1]))
    videos = [render(cycle * 2, objects, output, 'reference-cycle.mp4'),
              render([a, b] * 2, objects, output, 'reported-27-33.mp4')]
    summary = {}
    for name in NAMES:
        summary[name] = {'pairs': len(pairs)}
        for region in ('outer', 'center'):
            for metric in ('median_lab_distance', 'chroma_distance', 'lightness_difference'):
                values = [p['metrics'][name][region][metric] for p in pairs]
                summary[name][f'{region}_{metric}_median'] = float(np.median(values))
                summary[name][f'{region}_{metric}_p95'] = float(np.percentile(values, 95))
        summary[name]['holdout_signature_error_median'] = float(np.median([r['metrics'][name]['holdout_signature_error'] for r in results]))
        summary[name]['new_highlight_fraction_max'] = max(r['metrics'][name]['new_highlight_fraction_max'] for r in results)
    report = {'metric_version': 'srgb-linearized-CIELAB-v2',
              'manifest_sha256': hashlib.sha256(payload).hexdigest(), 'assets': len(rows),
              'reference_count': len(references), 'target_log_quantiles': canonical.tolist(),
              'target_medoid': medoid, 'names': NAMES, 'summary': summary,
              'pair_count': len(pairs), 'reported_pair': control, 'pairs': pairs,
              'entries': results, 'videos': videos,
              'limits': ['冻结清单未含人物/场景及姿态ID，当前运行接口不匹配；按原实验同场景假设，不能验证运行库合法性',
                         '几何区域统计仍含内容差异，未做语义分割或空间配准',
                         '统一目标为四参考图等权统计中位，尚未经用户认可',
                         '预览静音、缩放到288x512、统一25fps，不是生产代理',
                         '抽样拟合/留出来自同片，相邻帧相关，不是跨素材独立泛化验证']}
    (output / 'metrics.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    html = '<meta charset="utf-8"><title>场景统一目标离线实验</title><style>body{background:#181818;color:#eee;font:16px sans-serif;margin:24px}video,img{max-width:100%}td,th{padding:8px;border:1px solid #555}table{border-collapse:collapse}</style>'
    html += '<h1>场景统一目标离线实验</h1><p>四列：current现有代理 / own_gain各自参考固定增益 / scene_gain统一目标固定增益 / scene_curve统一目标受限曲线。</p>'
    html += '<p>先看连续播放，再比较指标。曲线指数限制0.95～1.05。没有修改运行库与线上代理。</p>'
    for video in videos:
        explanation = ('0027→0047→0027反向→0033，两轮；仅验证参考图相接，未验证运行库全部编排约束。'
                       if video['file'] == 'reference-cycle.mp4' else
                       '0027→0033，两轮；该方向结束/起始参考图不同，仅作用户反馈复现，不纳入相接交界统计。')
        html += f'<h2>{video["file"]}</h2><p>{explanation}</p><video controls loop src="{video["file"]}"></video>'
    html += '<h2>限制</h2><ul>' + ''.join(f'<li>{s}</li>' for s in report['limits']) + '</ul>'
    html += '<h2>参考图（等权）</h2><img src="references.png"><h2>量化结果</h2><pre>' + json.dumps(summary, ensure_ascii=False, indent=2) + '</pre>'
    html += '<h2>0027末帧→0033首帧（实际预览解码）</h2><img src="encoded-junction-27-33.png">'
    (output / 'report.html').write_text(html, encoding='utf-8')
    print(json.dumps({'summary': summary, 'reported_pair': control, 'videos': videos}, ensure_ascii=False), flush=True)


def apply_luma(rgb, params):
    """固定色度映射：逐像素保持线性Y，越界时向原色收缩，不做逐帧估计。"""
    base = linear(rgb / 255.)
    weights = np.array([.2126729, .7151522, .072175])
    desired = base * np.exp(params['log_gain'])
    before_y = np.sum(base * weights, axis=2, keepdims=True)
    after_y = np.sum(desired * weights, axis=2, keepdims=True)
    desired *= before_y / np.maximum(after_y, 1e-12)
    delta = desired - base
    room = np.where(delta > 0, (1 - base) / np.maximum(delta, 1e-12), 1.)
    mix = np.minimum(1., room.min(axis=2, keepdims=True))
    result = base + mix * delta
    return np.rint(np.clip(encoded(result), 0, 1) * 255).astype(np.uint8)


def descriptor(rgb):
    values = lab(rgb / 255.)
    masks = {'outer': background_mask(HEIGHT, WIDTH), 'center': subject_mask(HEIGHT, WIDTH)}
    masks['top'] = np.indices((HEIGHT, WIDTH))[0] < HEIGHT // 4
    return {k: np.median(values[m], axis=0) for k, m in masks.items()}


def descriptor_distance(a, b):
    output = {}
    for key in a:
        delta = a[key] - b[key]
        output[key] = {'median_lab_distance': float(np.linalg.norm(delta)),
                       'chroma_distance': float(np.linalg.norm(delta[1:])),
                       'lightness_difference': float(abs(delta[0]))}
    return output


def run_luma(manifest, objects, output, top_only=False, metrics_only=False):
    """在当前代理上只补色度，隔离上一轮重新拟合导致的亮度变化。"""
    output.mkdir(parents=True, exist_ok=True)
    payload = manifest.read_bytes()
    (output / 'manifest.snapshot.json').write_bytes(payload)
    rows = [r for r in json.loads(payload) if r.get('gain') and all(
        r.get(k) and (objects / r[k]).is_file() for k in ('object', 'proxy', 'reference'))]
    refs = sorted({r['reference'] for r in rows} | {r['end_reference'] for r in rows if r.get('end_reference')})
    fit_mask = background_mask(HEIGHT, WIDTH)
    if top_only:
        yy, xx = np.indices((HEIGHT, WIDTH))
        fit_mask = ((yy >= HEIGHT * .05) & (yy < HEIGHT * .20) &
                    (xx >= WIDTH * .15) & (xx < WIDTH * .70))
    signatures = [quantile_signature([resize(np.asarray(standard_image(objects / key)))], fit_mask) for key in refs]
    target = np.median(signatures, axis=0).mean(axis=0)
    names = ('current', 'luma_025', 'luma_05', 'luma_10')
    strengths = (.25, .5, 1.)
    edges, endpoints, records = [], {}, []
    for index, item in enumerate(rows, 1):
        print('luma fit', index, '/', len(rows), item['code'], flush=True)
        frames = decode(objects / item['proxy'])
        samples = [nearest(frames, t) for t in np.linspace(0, frames[-1][0], 17)]
        log_gain = target - quantile_signature(samples[::2], fit_mask).mean(axis=0)
        log_gain -= log_gain.mean()
        log_gain *= min(1., .12 / max(float(np.abs(log_gain).max()), 1e-12))
        item['parameters'] = {name: {'log_gain': (log_gain * strength).tolist()}
                              for name, strength in zip(names[1:], strengths)}
        candidate = {'current': samples, **{n: [apply_luma(s, item['parameters'][n]) for s in samples]
                                            for n in names[1:]}}
        endpoints[item['code']] = {n: (descriptor(fs[0]), descriptor(fs[-1])) for n, fs in candidate.items()}
        safety = {}
        before_l = [lab(s / 255.)[..., 0] for s in samples]
        for name, values in candidate.items():
            safety[name] = {'max_pixel_L_error': max(float(np.abs(lab(s / 255.)[..., 0] - original).max())
                                                   for s, original in zip(values, before_l)),
                            'highlights_added_max': max(float(np.mean(np.any((s >= 254) & (o < 254), axis=2)))
                                                        for s, o in zip(values, samples))}
        records.append({'code': item['code'], 'name': item['name'], 'parameters': item['parameters'], 'safety': safety})
        if item['code'] in ('VID-9C4255F5574F', 'VID-CBA5E6B478CA'):
            contact_sheet([candidate[n][0] for n in names], names, output / f'{item["code"]}.png')
    for a, b in itertools.permutations(rows, 2):
        if a.get('end_reference') == b['reference']:
            edges.append({'a': a['code'], 'b': b['code'], 'metrics': {
                n: descriptor_distance(endpoints[a['code']][n][1], endpoints[b['code']][n][0]) for n in names}})
    summary = {}
    for name in names:
        summary[name] = {'safety_max_pixel_L_error': max(r['safety'][name]['max_pixel_L_error'] for r in records),
                         'highlights_added_max': max(r['safety'][name]['highlights_added_max'] for r in records)}
        for region in ('outer', 'center', 'top'):
            summary[name][region] = {}
            for metric in ('median_lab_distance', 'chroma_distance', 'lightness_difference'):
                values = [e['metrics'][name][region][metric] for e in edges]
                base = [e['metrics']['current'][region][metric] for e in edges]
                differences = np.asarray(values) - base
                summary[name][region][metric] = {'median': float(np.median(values)),
                                                 'p95': float(np.percentile(values, 95)),
                                                 'better': int(np.sum(differences < -.05)),
                                                 'worse': int(np.sum(differences > .05)),
                                                 'ties': int(np.sum(np.abs(differences) <= .05))}
    a = next(r for r in rows if r['code'] == 'VID-9C4255F5574F')
    b = next(r for r in rows if r['code'] == 'VID-CBA5E6B478CA')
    reported = {n: descriptor_distance(endpoints[a['code']][n][1], endpoints[b['code']][n][0]) for n in names}
    reverse = next(r for r in rows if r['code'] == 'VID-27CE57D053D6')
    middle = next(r for r in rows if r['code'] == 'VID-672BFE1A7E33')
    # 参数先固定再出预览；没有按反馈对或单一播放顺序重新拟合。
    report = {'metric_version': 'srgb-linearized-CIELAB-v2',
              'manifest_sha256': hashlib.sha256(payload).hexdigest(), 'assets': len(rows),
              'references': len(refs), 'edges': len(edges), 'summary': summary,
              'fit_region': 'manual_top_wall' if top_only else 'geometric_outer',
              'reported_pair': reported, 'records': records, 'pairs': edges,
              'target_log_means': target.tolist(),
              'limits': ['冻结清单缺运行库人物/场景/姿态ID，参考相接不是完整编排验证',
                         '几何外缘/中央/顶部不是语义分割；亮度保护不等于人物主观观感通过',
                         '参数只估计一次，逐像素Y保护是固定非线性映射，没有逐帧自适应',
                         '29片抽17帧，不能替代全分辨率全帧生产验证']}
    # 先保存指标，即使预览编码失败也保留实验证据。
    (output / 'metrics.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'summary': summary, 'reported_pair': reported}, ensure_ascii=False), flush=True)
    if metrics_only:
        return
    report['videos'] = [render([a, middle, reverse, b] * 2, objects, output, 'reference-cycle.mp4', names, apply_luma),
                        render([a, b] * 2, objects, output, 'reported-27-33.mp4', names, apply_luma)]
    (output / 'metrics.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    html = '<meta charset="utf-8"><title>保护亮度的色度统一实验</title><style>body{background:#171717;color:#eee;font:16px sans-serif;margin:24px}video,img{max-width:100%}</style>'
    html += '<h1>固定色度映射、保持逐像素线性亮度</h1><p>四列：现有代理 / 色度修正25% / 50% / 100%。均基于现有代理，不重新拟合曝光。</p>'
    for video in report['videos']:
        html += f'<h2>{video["file"]}</h2><video controls loop src="{video["file"]}"></video>'
    html += '<p>0027→0033参考图不相接，仅作反馈复现。其他循环只证明参考图相接。</p><img src="encoded-junction-27-33.png"><pre>'
    html += json.dumps(summary, ensure_ascii=False, indent=2) + '</pre>'
    (output / 'report.html').write_text(html, encoding='utf-8')


def run_stress(output):
    """已知真值的内容干扰反例；只用于证伪固定取样，不冒充真实跨场景验收。"""
    output.mkdir(parents=True, exist_ok=True)
    yy, xx = np.indices((HEIGHT, WIDTH))
    outer = background_mask(HEIGHT, WIDTH)
    top = ((yy >= HEIGHT * .05) & (yy < HEIGHT * .20) &
           (xx >= WIDTH * .15) & (xx < WIDTH * .70))
    cases = []
    for name, color, condition, cast in (
        ('warm_room_cast', [125, 100, 85], 'center', [.08, -.01, -.07]),
        ('green_outdoor_cast', [65, 135, 85], 'offcenter', [-.08, .02, .06]),
        ('blue_studio_cast', [70, 100, 155], 'center', [.06, -.02, -.04]),
        ('moving_red_banner_no_cast', [115, 115, 115], 'banner', [0, 0, 0]),
        ('closeup_changes_no_cast', [130, 115, 100], 'closeup', [0, 0, 0]),
        ('moving_cloth_no_cast', [100, 115, 135], 'cloth', [0, 0, 0])):
        texture = .85 + .12 * np.sin(xx / 29.) + .08 * np.cos(yy / 43.)
        background = np.clip(np.array(color)[None, None, :] * texture[..., None], 0, 255).astype(np.uint8)
        reference = background.copy()
        person = (((xx - WIDTH * .5) / (WIDTH * .22)) ** 2 +
                  ((yy - HEIGHT * .6) / (HEIGHT * .32)) ** 2) < 1
        reference[person] = [95, 75, 65]
        sources, expected, masks = [], [], []
        for shift in (0, 1, 2):
            frame = reference.copy()
            changed = np.zeros((HEIGHT, WIDTH), dtype=bool)
            if condition == 'banner':
                changed = (yy < HEIGHT * .24) & (xx > WIDTH * (.05 + shift * .04)) & (xx < WIDTH * .9)
                frame[changed] = [215, 55, 35]
            elif condition == 'cloth':
                changed = (yy > HEIGHT * .72) & (xx > WIDTH * .1)
                frame[changed] = [35, 55, 170]
            elif condition == 'closeup':
                changed = (xx > WIDTH * .08) & (xx < WIDTH * .92) & (yy > HEIGHT * .02)
                frame[changed] = [175, 105, 70]
            elif condition == 'offcenter':
                changed = (xx < WIDTH * .38) & (yy > HEIGHT * .25)
                frame[changed] = [70, 60, 100]
            expected.append(frame)
            sources.append(apply_luma(frame, {'log_gain': cast}))
            # 真值背景掩码仅用于评分，绝不提供给拟合。
            masks.append(~(changed | person))
        before = np.concatenate([np.linalg.norm(lab(a / 255.) - lab(b / 255.), axis=2)[m]
                                 for a, b, m in zip(sources, expected, masks)])
        result = {'case': name, 'known_log_cast': cast, 'no_cast': not any(cast),
                  'before_true_background_delta_median': float(np.median(before)), 'methods': {}}
        for label, mask in (('outer', outer), ('manual_top', top)):
            target = quantile_signature([reference], mask).mean(axis=0)
            source = quantile_signature(sources, mask).mean(axis=0)
            change = target - source
            change -= change.mean()
            change *= min(1., .12 / max(float(np.abs(change).max()), 1e-12))
            corrected = [apply_luma(s, {'log_gain': (change * .5).tolist()}) for s in sources]
            error = np.concatenate([np.linalg.norm(lab(a / 255.) - lab(b / 255.), axis=2)[m]
                                    for a, b, m in zip(corrected, expected, masks)])
            result['methods'][label] = {'after_true_background_delta_median': float(np.median(error)),
                                        'applied_log_gain': (change * .5).tolist()}
        cases.append(result)
    report = {'metric_version': 'srgb-linearized-CIELAB-v2', 'cases': cases,
              'limits': '人工构造的CPU反例，不证明真实跨场景效果；含已知不该校色的内容变化，用于检查误校。'}
    (output / 'stress.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path)
    parser.add_argument('--objects', type=Path)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--luma-only', action='store_true', help='基于已有代理，固定色度映射且保护逐像素亮度')
    parser.add_argument('--luma-top', action='store_true', help='诊断消融：人工指定顶部墙面区域拟合，不作为通用动态背景方案')
    parser.add_argument('--metrics-only', action='store_true', help='只拟合与计算指标，不重新编码预览')
    parser.add_argument('--stress', action='store_true', help='构造不同背景与内容干扰反例，不读真实素材')
    options = parser.parse_args()
    if options.stress:
        run_stress(options.out)
    elif options.manifest is None or options.objects is None:
        parser.error('非stress模式必须提供manifest和objects')
    elif options.luma_only or options.luma_top:
        run_luma(options.manifest, options.objects, options.out, options.luma_top, options.metrics_only)
    else:
        run(options.manifest, options.objects, options.out)
