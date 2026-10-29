"""按人物/场景隔离的冻结参数白平衡研究验证；不修改生产媒体或数据库。"""
import argparse
import hashlib
import itertools
import json
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw

from .color_matching import standard_image, linear, lab as linear_lab
from .color_canonical_experiment import apply_luma

PROTOCOL = {
    'version': 'cross-scene-endpoint-v1', 'metric': 'srgb-linearized-CIELAB',
    'analysis_width': 256, 'endpoint_seconds': .5, 'window_samples': 5,
    'window_fit_indices': [0, 2, 4], 'window_eval_indices': [1, 3],
    'whole_fit_samples': 9, 'chroma_strength': .5, 'max_log_chroma': .12,
    'quantile_nodes': 19, 'edge_diagnostic_tie': .05,
    'variants': ['current', 'whole_50', 'endpoint_50'],
    'selection': 'deduplicate_source_trim_pose; require_source_proxy_and_pose_references',
    'limits': '固定几何外缘拟合，尚无可靠对应/置信度；仅研究样本，非生产就绪验证',
}


def resized(rgb, shape):
    return np.asarray(Image.fromarray(rgb).resize((shape[1], shape[0]), Image.Resampling.BOX))


def frames(path, shape=None):
    data = []
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        width, height = stream.codec_context.width, stream.codec_context.height
        if shape is None:
            shape = (max(2, round(height * 256 / width / 2) * 2), 256)
        elif abs((width / height) / (shape[1] / shape[0]) - 1) > .02:
            raise ValueError('素材与场景参考图画幅比例相差超过2%，需单独核对')
        metadata = {'width': width, 'height': height, 'transfer': int(stream.codec_context.color_trc),
                    'analysis_shape': shape}
        if metadata['transfer'] in (16, 18):
            raise ValueError('本实验拒绝HDR')
        for index, frame in enumerate(container.decode(stream)):
            matrix = int(frame.colorspace)
            if matrix not in (1, 5, 6):
                matrix = 1
            color_range = int(frame.color_range)
            if color_range not in (1, 2):
                color_range = 1
            rgb = frame.reformat(format='rgb24', src_colorspace=matrix, dst_colorspace=matrix,
                                 src_color_range=color_range, dst_color_range=2).to_ndarray()
            t = float(frame.pts * frame.time_base) if frame.pts is not None else index / float(stream.average_rate or 25)
            data.append((t, resized(rgb, shape)))
    if not data:
        raise ValueError('未解码到视频帧')
    first = data[0][0]
    return [(t - first, rgb) for t, rgb in data], metadata


def at(data, t):
    return min(data, key=lambda row: abs(row[0] - t))[1]


def masks(shape):
    h, w = shape
    yy, xx = np.indices((h, w))
    x, y = xx / w, yy / h
    return {'outer': ~((x > .22) & (x < .78) & (y > .12) & (y < .92)),
            'center': ((x - .5) / .26) ** 2 + ((y - .55) / .42) ** 2 <= 1}


def signature(images):
    mask = masks(images[0].shape[:2])['outer']
    pixels = np.concatenate([linear(rgb / 255.)[mask] for rgb in images])
    return np.log(np.maximum(np.quantile(pixels, np.linspace(.05, .95, 19), axis=0), .004)).mean(axis=0)


def params(delta):
    delta = delta - delta.mean()
    delta *= min(1., .12 / max(float(np.abs(delta).max()), 1e-12))
    return {'log_gain': (delta * .5).tolist()}


def describe(images):
    regions = masks(images[0].shape[:2])
    values = [linear_lab(linear(rgb / 255.)) for rgb in images]
    return {name: np.median(np.concatenate([v[mask] for v in values]), axis=0) for name, mask in regions.items()}


def difference(a, b):
    result = {}
    for key in a:
        delta = a[key] - b[key]
        result[key] = {'color': float(np.linalg.norm(delta[1:])), 'lightness': float(abs(delta[0])),
                       'total': float(np.linalg.norm(delta))}
    return result


def summarize(edges):
    output = {}
    for variant in PROTOCOL['variants']:
        output[variant] = {}
        for region in ('outer', 'center'):
            output[variant][region] = {}
            for metric in ('color', 'lightness', 'total'):
                values = [e['metrics'][variant][region][metric] for e in edges]
                delta = np.asarray(values) - [e['metrics']['current'][region][metric] for e in edges]
                output[variant][region][metric] = {
                    'median': float(np.median(values)) if values else None,
                    'p95': float(np.percentile(values, 95)) if values else None,
                    'better': int(np.sum(delta < -.05)), 'worse': int(np.sum(delta > .05)),
                    'ties': int(np.sum(np.abs(delta) <= .05))}
    return output


def choose_cycle(rows):
    def search(path):
        if len(path) == 3:
            return path if path[-1]['end'] == path[0]['start'] else None
        for row in rows:
            if row['code'] not in {r['code'] for r in path} and row['start'] == path[-1]['end']:
                found = search(path + [row])
                if found:
                    return found
        return None
    for row in rows:
        found = search([row])
        if found:
            return found
    return []


def preview(rows, objects, output):
    cycle = choose_cycle(rows)
    if not cycle:
        return {'skipped': '无三片姿态连续循环'}
    path = output / 'comparison.mp4'
    count, joins = 0, []
    with av.open(str(path), 'w') as container:
        stream = None
        for item in cycle * 2:
            data, meta = frames(objects / item['proxy']['key'], tuple(item['analysis_shape']))
            h, w = data[0][1].shape[:2]
            if stream is None:
                stream = container.add_stream('libx264', rate=25)
                stream.width, stream.height, stream.pix_fmt = w * 3, h + 32, 'yuv420p'
                stream.codec_context.colorspace = 1
                stream.codec_context.color_range = 1
                stream.codec_context.color_trc = 13
                stream.codec_context.color_primaries = 1
                stream.options = {'crf': '18', 'preset': 'fast'}
            joins.append({'start_frame': count, 'code': item['code']})
            for index in range(round((data[-1][0] + 1 / 25) * 25)):
                rgb = at(data, index / 25)
                cols = [rgb] + [apply_luma(rgb, item['parameters'][n]) for n in PROTOCOL['variants'][1:]]
                canvas = Image.new('RGB', (w * 3, h + 32), (24, 24, 24))
                canvas.paste(Image.fromarray(np.concatenate(cols, axis=1)), (0, 32))
                draw = ImageDraw.Draw(canvas)
                for i, n in enumerate(PROTOCOL['variants']):
                    draw.text((w * i + 3, 8), n + ' ' + item['code'][-6:], fill='white')
                frame = av.VideoFrame.from_ndarray(np.asarray(canvas), format='rgb24').reformat(
                    format='yuv420p', src_colorspace=1, dst_colorspace=1, src_color_range=2, dst_color_range=1)
                frame.colorspace, frame.color_range = 1, 1
                frame.pts, frame.time_base = count, Fraction(1, 25)
                for packet in stream.encode(frame):
                    container.mux(packet)
                count += 1
            print('preview', item['code'], flush=True)
        for packet in stream.encode():
            container.mux(packet)
    wanted = {joins[1]['start_frame'] - 1, joins[1]['start_frame']}
    pictures = []
    with av.open(str(path)) as container:
        decoded = 0
        for frame in container.decode(video=0):
            if decoded in wanted:
                pictures.append(frame.reformat(format='rgb24', src_colorspace=1, dst_colorspace=1,
                                               src_color_range=1, dst_color_range=2).to_ndarray())
            decoded += 1
        assert decoded == count
    Image.fromarray(np.concatenate(pictures, axis=0)).save(output / 'encoded-junction.png')
    return {'file': 'comparison.mp4', 'frames': count, 'seconds': count / 25,
            'decoded_frames': decoded, 'clips': joins, 'audio': False}


def run(manifest, objects, output, make_video=False):
    output.mkdir(parents=True, exist_ok=True)
    payload = manifest.read_bytes()
    source = json.loads(payload)
    rows = source['assets']
    protocol_bytes = json.dumps(PROTOCOL, sort_keys=True).encode()
    (output / 'protocol.json').write_text(json.dumps(PROTOCOL, ensure_ascii=False, indent=2), encoding='utf-8')
    (output / 'manifest.snapshot.json').write_bytes(payload)
    # 各场景仅从自身参考图估计目标，冻结的是算法/阈值，不把卧室色调强加到新场景。
    reference_keys = {r[side]['key'] for r in rows for side in ('start_reference', 'end_reference')}
    refs = {k: np.asarray(standard_image(objects / k)) for k in reference_keys}
    ratio = float(np.median([v.shape[0] / v.shape[1] for v in refs.values()]))
    analysis_shape = (max(2, round(ratio * 256 / 2) * 2), 256)
    boundaries, records = {}, []
    for index, row in enumerate(rows, 1):
        print('evaluate', source['avatar_id'], index, '/', len(rows), row['code'], flush=True)
        row['analysis_shape'] = analysis_shape
        data, meta = frames(objects / row['proxy']['key'], analysis_shape)
        shape, duration = data[0][1].shape[:2], data[-1][0]
        local_refs = {k: resized(v, shape) for k, v in refs.items()}
        target = np.median([signature([v]) for v in local_refs.values()], axis=0)
        whole_samples = [at(data, t) for t in np.linspace(0, duration, 9)]
        start_times = np.linspace(0, min(.5, duration / 2), 5)
        end_times = np.linspace(max(duration / 2, duration - .5), duration, 5)
        windows = [[at(data, t) for t in times] for times in (start_times, end_times)]
        targets = [local_refs[row[side]['key']] for side in ('start_reference', 'end_reference')]
        endpoint_delta = np.mean([signature([target_image]) - signature([samples[i] for i in (0, 2, 4)])
                                  for samples, target_image in zip(windows, targets)], axis=0)
        row['parameters'] = {'whole_50': params(target - signature(whole_samples)),
                             'endpoint_50': params(endpoint_delta)}
        descriptors, reference_errors, safety = {}, {}, {}
        for name in PROTOCOL['variants']:
            mapped = windows if name == 'current' else [[apply_luma(rgb, row['parameters'][name]) for rgb in samples] for samples in windows]
            # 两个交错留出时间点用于主验收，不使用拟合点自身作成绩。
            descriptors[name] = [describe([samples[i] for i in (1, 3)]) for samples in mapped]
            reference_errors[name] = [difference(d, describe([r])) for d, r in zip(descriptors[name], targets)]
            safety[name] = max(float(np.abs(linear_lab(linear(a / 255.))[..., 0] -
                                            linear_lab(linear(b / 255.))[..., 0]).max())
                               for src, dst in zip(windows, mapped) for a, b in zip(src, dst))
        boundaries[row['code']] = descriptors
        records.append({'code': row['code'], 'name': row['name'], 'start': row['start'], 'end': row['end'],
                        'proxy_metadata': meta, 'parameters': row['parameters'], 'reference_errors': reference_errors,
                        'sampled_pixel_L_error_max': safety, 'enabled': row.get('enabled'), 'status': row.get('status')})
    edges = []
    for a, b in itertools.permutations(rows, 2):
        if a['avatar_id'] == b['avatar_id'] and a.get('scene_id') == b.get('scene_id') and a['end'] == b['start']:
            edges.append({'a': a['code'], 'b': b['code'], 'pose': a['end'], 'metrics': {
                n: difference(boundaries[a['code']][n][1], boundaries[b['code']][n][0]) for n in PROTOCOL['variants']}})
    report = {'avatar_id': source['avatar_id'], 'assets': len(rows), 'references': len(refs), 'edges': len(edges),
              'protocol': PROTOCOL, 'protocol_sha256': hashlib.sha256(protocol_bytes).hexdigest(),
              'manifest_sha256': hashlib.sha256(payload).hexdigest(), 'summary': summarize(edges),
              'records': records, 'pairs': edges, 'excluded': source['excluded'],
              'limits': ['姿态相接仅为研究配对，未完整验证启用/缓存/可达路径',
                         '同源倒放与变体相关，不按独立样本计显著性',
                         '几何取样仍混有内容变化，尚无匹配区域置信拒绝',
                         '同片相邻留出帧相关，真实场景仅三套，非普适性证明',
                         '半秒窗口及50%强度为冻结实验值，非已确认产品默认值']}
    (output / 'metrics.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'avatar': report['avatar_id'], 'summary': report['summary']}, ensure_ascii=False), flush=True)
    if make_video:
        report['preview'] = preview(rows, objects, output)
        (output / 'metrics.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        html = '<meta charset="utf-8"><title>跨场景首尾窗口验证</title><style>body{background:#181818;color:white;font:16px sans-serif;margin:24px}video,img{max-width:100%}</style>'
        html += '<h1>全片校准、首尾窗口优先：跨场景验证</h1><p>三列：现有代理 / 全片统计拟合50% / 首尾半秒联合拟合50%。各片参数固定。研究姿态循环不等于实际启用路径已验收。</p>'
        html += '<video controls loop src="comparison.mp4"></video><h2>实际编码交界</h2><img src="encoded-junction.png"><pre>'
        html += json.dumps(report['summary'], ensure_ascii=False, indent=2) + '</pre>'
        (output / 'report.html').write_text(html, encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--objects', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--video', action='store_true')
    options = parser.parse_args()
    run(options.manifest, options.objects, options.out, options.video)
