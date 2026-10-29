"""color-matcher原实现离线验证：记录一次拟合的映射，固定应用整片。"""
import argparse
import hashlib
import importlib.metadata
import json
import sys
import time
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw

from .color_matching import standard_image, linear, encoded, lab as linear_lab
from .color_scene_validation import frames, at, resized, describe, difference, choose_cycle

METHODS = ('mkl', 'hm-mvgd-hm')
VARIANTS = ('source', 'current') + METHODS
PROTOCOL = {
    'version': 'color-matcher-0.6.0-frozen-map-v1', 'upstream_version': '0.6.0',
    'variants': VARIANTS, 'candidate_input': 'original source, transfer converted to sRGB',
    'fit_width': 160, 'endpoint_seconds': .5, 'window_times': 5,
    'fit_indices': [0, 2, 4], 'evaluation_indices': [1, 3],
    'fit_region': 'full frame, no fixed corner/top or face mask',
    'normalization': 'upstream Normalizer range fitted once, frozen for all frames',
    'strength': 1., 'max_reference_aspect_difference': .03,
    'metric': 'sRGB inverse transfer then CIELAB D65', 'tie_delta': .05,
    'geometry': 'preserve proxy aspect, resize pose reference to normalized coordinates',
}


class FrozenMapping:
    def __init__(self, stages, low, high, solver):
        self.stages, self.low, self.high, self.solver = stages, float(low), float(high), solver

    def raw(self, rgb):
        values = np.asarray(rgb, dtype=np.float64)
        for stage in self.stages:
            if stage['kind'] == 'histogram':
                values = np.stack([np.interp(values[..., c], stage[f'x{c}'], stage[f'y{c}']) for c in range(3)], axis=-1)
            else:
                values = (values - stage['source_mean']) @ stage['matrix'].T + stage['target_mean']
        return values

    def apply(self, rgb):
        result = (self.raw(rgb) - self.low) / (self.high - self.low)
        return np.rint(np.clip(result, 0, 1) * 255).astype(np.uint8)

    def save(self, path):
        values = {'low': np.array(self.low), 'high': np.array(self.high), 'solver': np.array(self.solver)}
        for index, stage in enumerate(self.stages):
            for name, value in stage.items():
                values[f's{index}_{name}'] = np.asarray(value)
        np.savez_compressed(path, **values)

    @classmethod
    def load(cls, path):
        stages = []
        with np.load(path, allow_pickle=False) as data:
            index = 0
            while f's{index}_kind' in data:
                kind = str(data[f's{index}_kind'])
                names = ([f'{axis}{c}' for c in range(3) for axis in ('x', 'y')]
                         if kind == 'histogram' else ['matrix', 'source_mean', 'target_mean'])
                stages.append({'kind': kind, **{n: data[f's{index}_{n}'].copy() for n in names}})
                index += 1
            return cls(stages, data['low'], data['high'], str(data['solver']))


def fit_upstream(source, reference, method):
    from color_matcher import ColorMatcher
    from color_matcher.normalizer import Normalizer

    class Recorder(ColorMatcher):
        def __init__(self, **kwargs):
            self.recorded = []
            super().__init__(**kwargs)

        def hist_match(self, src=None, ref=None):
            before = np.array(src if src is not None else self._src, copy=True)
            result = super().hist_match(src, ref)
            stage = {'kind': 'histogram'}
            for channel in range(3):
                knots, positions = np.unique(before[..., channel].ravel(), return_index=True)
                stage[f'x{channel}'] = knots
                stage[f'y{channel}'] = result[..., channel].ravel()[positions].copy()
            self.recorded.append(stage)
            return result

        def multivar_transfer(self, src=None, ref=None, fun=None):
            result = super().multivar_transfer(src, ref, fun)
            self.recorded.append({'kind': 'affine', 'matrix': self.transfer_mat.copy(),
                                  'source_mean': self.mu_r.ravel().copy(),
                                  'target_mean': self.mu_z.ravel().copy()})
            return result

    # method在构造与transfer两处都指定，避免求解器仍沿用构造时的默认MKL。
    matcher = Recorder(method=method)
    raw = matcher.transfer(src=source.copy(), ref=reference.copy(), method=method)
    wanted = 'mkl' if method == 'mkl' else 'mvgd'
    assert matcher._fun_name == wanted
    if np.iscomplexobj(raw) or not np.isfinite(raw).all():
        raise ValueError('上游输出复数或非有限值，拒绝发布实验结果')
    normalizer = Normalizer(raw)
    expected = normalizer.uint8_norm()
    low, high = float(normalizer._min), float(normalizer._max)
    if not np.isfinite([low, high]).all() or high - low < 1e-9:
        raise ValueError('上游归一化范围无效')
    frozen = FrozenMapping(matcher.recorded, low, high, wanted)
    raw_error = float(np.max(np.abs(frozen.raw(source) - raw)))
    pixel_error = int(np.max(np.abs(frozen.apply(source).astype(int) - expected.astype(int))))
    if raw_error > 1e-6 or pixel_error > 1:
        raise ValueError(f'固定映射未复现原版训练输出：{raw_error}/{pixel_error}')
    return frozen, {'solver': wanted, 'stages': [s['kind'] for s in frozen.stages],
                    'training_float_error_max': raw_error, 'training_code_error_max': pixel_error,
                    'normalizer_min': low, 'normalizer_max': high}


def source_rgb(rgb, metadata):
    transfer = 'bt709' if metadata['transfer'] == 1 else 'srgb'
    return np.rint(np.clip(encoded(linear(rgb / 255., transfer)), 0, 1) * 255).astype(np.uint8)


def metric_summary(edges):
    output = {}
    for variant in VARIANTS:
        output[variant] = {}
        for region in ('outer', 'center'):
            output[variant][region] = {}
            for metric in ('color', 'lightness', 'total'):
                values = [e['metrics'][variant][region][metric] for e in edges if variant in e['metrics']]
                base = [e['metrics']['current'][region][metric] for e in edges if variant in e['metrics']]
                delta = np.asarray(values) - base
                output[variant][region][metric] = {'edges': len(values),
                    'median': float(np.median(values)) if values else None,
                    'p95': float(np.percentile(values, 95)) if values else None,
                    'better': int(np.sum(delta < -.05)), 'worse': int(np.sum(delta > .05)),
                    'ties': int(np.sum(np.abs(delta) <= .05))}
    return output


def preview(rows, models, objects, output):
    cycle = choose_cycle([r for r in rows if all((r['code'], n) in models for n in METHODS)])
    if not cycle:
        return {'skipped': '无两种方法均成功的三片姿态循环'}
    target_h = rows[0]['analysis_shape'][0]
    target_w = 256
    path, count, cuts = output / 'comparison.mp4', 0, []
    with av.open(str(path), 'w') as container:
        stream = container.add_stream('libx264', rate=25)
        stream.width, stream.height, stream.pix_fmt = target_w * 4, target_h + 32, 'yuv420p'
        stream.codec_context.colorspace, stream.codec_context.color_range = 1, 1
        stream.codec_context.color_trc, stream.codec_context.color_primaries = 13, 1
        stream.options = {'crf': '18', 'preset': 'fast'}
        for row in cycle:  # 一轮，末尾可用播放器循环；不改变生产播放时间线。
            raw, raw_meta = frames(objects / row['object']['key'])
            current, _ = frames(objects / row['proxy']['key'])
            start, end = row['source_interval']
            duration = current[-1][0]
            cuts.append({'code': row['code'], 'start_frame': count})
            for i in range(round((duration + .04) * 25)):
                t = min(duration, i / 25)
                source_t = start + (end - start) * (t / duration if duration else 0)
                rgb = source_rgb(at(raw, source_t), raw_meta)
                rgb = resized(rgb, (target_h, target_w))
                base = resized(at(current, t), (target_h, target_w))
                columns = [rgb, base] + [models[(row['code'], n)].apply(rgb) for n in METHODS]
                canvas = Image.new('RGB', (target_w * 4, target_h + 32), (24, 24, 24))
                canvas.paste(Image.fromarray(np.concatenate(columns, axis=1)), (0, 32))
                draw = ImageDraw.Draw(canvas)
                for index, label in enumerate(VARIANTS):
                    draw.text((index * target_w + 3, 8), label + ' ' + row['code'][-6:], fill='white')
                frame = av.VideoFrame.from_ndarray(np.asarray(canvas), format='rgb24').reformat(
                    format='yuv420p', src_colorspace=1, dst_colorspace=1, src_color_range=2, dst_color_range=1)
                frame.colorspace, frame.color_range = 1, 1
                frame.pts, frame.time_base = count, Fraction(1, 25)
                for packet in stream.encode(frame):
                    container.mux(packet)
                count += 1
            print('preview', row['code'], flush=True)
        for packet in stream.encode():
            container.mux(packet)
    pictures, decoded = [], 0
    wanted = {cuts[1]['start_frame'] - 1, cuts[1]['start_frame']}
    with av.open(str(path)) as container:
        for frame in container.decode(video=0):
            assert frame.width == target_w * 4 and frame.height == target_h + 32
            if decoded in wanted:
                pictures.append(frame.reformat(format='rgb24', src_colorspace=1, dst_colorspace=1,
                                               src_color_range=1, dst_color_range=2).to_ndarray())
            decoded += 1
    assert decoded == count
    Image.fromarray(np.concatenate(pictures, axis=0)).save(output / 'encoded-junction.png')
    return {'file': path.name, 'frames': count, 'decoded_frames': decoded, 'seconds': count / 25,
            'clips': cuts, 'size': [target_w * 4, target_h + 32], 'audio': False}


def run(manifest, objects, vendor, output, scene_shared=False):
    output.mkdir(parents=True, exist_ok=True)
    (output / 'models').mkdir(exist_ok=True)
    sys.path.insert(0, str(vendor.resolve()))
    import color_matcher
    if importlib.metadata.version('color-matcher') != '0.6.0':
        raise ValueError('需要原版color-matcher 0.6.0')
    library = Path(color_matcher.__file__).parent
    source_hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in library.glob('*.py')}
    payload = manifest.read_bytes()
    source = json.loads(payload)
    rows = source['assets']
    (output / 'manifest.snapshot.json').write_bytes(payload)
    (output / 'protocol.json').write_text(json.dumps(PROTOCOL, ensure_ascii=False, indent=2), encoding='utf-8')
    models, boundaries, records, failures = {}, {}, [], []
    started = time.perf_counter()
    calibration, scene_models, scene_info = [], {}, {}
    if scene_shared:
        covered = set()
        # 仅按姿态覆盖和冻结清单顺序选取，不参考任何效果指标。
        for row in rows:
            poses = {row['start'], row['end']}
            if poses - covered:
                calibration.append(row)
                covered |= poses
        training_parts, reference_parts = [], []
        for row in calibration:
            raw, raw_meta = frames(objects / row['object']['key'])
            current, _ = frames(objects / row['proxy']['key'])
            h, w = current[0][1].shape[:2]
            small_shape = (max(2, round(h * 48 / w / 2) * 2), 48)
            start = float(row.get('trim_start') or 0)
            end = min(raw[-1][0], float(row.get('trim_end') or raw[-1][0]))
            duration = current[-1][0]
            for key, sample_times in zip(('start_reference', 'end_reference'),
                    (np.linspace(0, min(.5, duration / 2), 5),
                     np.linspace(max(duration / 2, duration - .5), duration, 5))):
                ref = resized(np.asarray(standard_image(objects / row[key]['key'])), small_shape)
                for i in (0, 2, 4):
                    t = start + (end - start) * (sample_times[i] / duration if duration else 0)
                    training_parts.append(resized(source_rgb(at(raw, t), raw_meta), small_shape))
                    reference_parts.append(ref)
        train = np.concatenate(training_parts, axis=0)
        ref = np.concatenate(reference_parts, axis=0)
        for method in METHODS:
            then = time.perf_counter()
            scene_models[method], scene_info[method] = fit_upstream(train, ref, method)
            path = output / 'models' / ('scene-' + method + '.npz')
            scene_models[method].save(path)
            scene_info[method].update(fit_seconds=time.perf_counter() - then,
                parameter_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), scope='scene calibration only')
        print('calibration-only codes', [r['code'] for r in calibration], flush=True)
    for index, row in enumerate(rows, 1):
        print('fit', source['avatar_id'], index, '/', len(rows), row['code'], flush=True)
        raw, raw_meta = frames(objects / row['object']['key'])
        current, current_meta = frames(objects / row['proxy']['key'])
        h, w = current[0][1].shape[:2]
        fit_shape = (max(2, round(h * 160 / w / 2) * 2), 160)
        row['analysis_shape'] = (h, w)
        start = float(row.get('trim_start') or 0)
        end = min(raw[-1][0], float(row.get('trim_end') or raw[-1][0]))
        if end <= start:
            raise ValueError('原片裁剪区间为空')
        row['source_interval'] = [start, end]
        reference = [np.asarray(standard_image(objects / row[key]['key'])) for key in ('start_reference', 'end_reference')]
        ratio_difference = max(abs((r.shape[1] / r.shape[0]) / (w / h) - 1) for r in reference)
        if ratio_difference > .03:
            raise ValueError(f'参考与代理画幅差超过冻结3%上限：{row["code"]}')
        reference = [resized(r, fit_shape) for r in reference]
        duration = current[-1][0]
        times = [np.linspace(0, min(.5, duration / 2), 5), np.linspace(max(duration / 2, duration - .5), duration, 5)]

        def source_at(t):
            mapped_t = start + (end - start) * (float(t) / duration if duration else 0)
            return resized(source_rgb(at(raw, mapped_t), raw_meta), fit_shape)

        source_windows = [[source_at(t) for t in window] for window in times]
        current_windows = [[resized(at(current, t), fit_shape) for t in window] for window in times]
        training = np.concatenate([window[i] for window in source_windows for i in (0, 2, 4)], axis=0)
        target = np.concatenate([r for r in reference for _ in (0, 2, 4)], axis=0)
        variants = {'source': source_windows, 'current': current_windows}
        fit_info = {}
        for method in METHODS:
            then = time.perf_counter()
            try:
                if scene_shared:
                    model, info = scene_models[method], dict(scene_info[method])
                else:
                    model, info = fit_upstream(training, target, method)
                    model_path = output / 'models' / (row['code'] + '-' + method + '.npz')
                    model.save(model_path)
                    info.update(fit_seconds=time.perf_counter() - then,
                                parameter_sha256=hashlib.sha256(model_path.read_bytes()).hexdigest())
                fit_info[method] = info
                models[(row['code'], method)] = model
                variants[method] = [[model.apply(rgb) for rgb in window] for window in source_windows]
            except (Exception, BaseException) as error:
                # 上游使用BaseException报告部分参数错误；不将失败算法默认为成功。
                if isinstance(error, (KeyboardInterrupt, SystemExit)):
                    raise
                failures.append({'code': row['code'], 'method': method, 'error': str(error)})
        descriptors = {name: [describe([window[i] for i in (1, 3)]) for window in windows]
                       for name, windows in variants.items()}
        boundaries[row['code']] = descriptors
        reference_metrics = {name: [difference(d, describe([r])) for d, r in zip(ds, reference)]
                             for name, ds in descriptors.items()}
        safety = {}
        # 接缝外另取5个内部时间点检查裁切；固定映射不因时间点变化而重新拟合。
        evaluation_source = [source_at(t) for t in np.linspace(0, duration, 7)]
        evaluation_base = [resized(at(current, t), fit_shape) for t in np.linspace(0, duration, 7)]
        for name in variants:
            images = (evaluation_source if name == 'source' else evaluation_base if name == 'current'
                      else [models[(row['code'], name)].apply(rgb) for rgb in evaluation_source])
            center = np.indices(fit_shape)[1]
            center_mask = (center >= fit_shape[1] * .25) & (center < fit_shape[1] * .75)
            whole, middle, shadows = [], [], []
            for rgb, base in zip(images, evaluation_base):
                added = np.any((rgb >= 254) & (base < 254), axis=2)
                whole.append(float(added.mean()))
                middle.append(float(added[center_mask].mean()))
                shadows.append(float(np.any((rgb <= 1) & (base > 1), axis=2).mean()))
            safety[name] = {'new_highlights_max': max(whole), 'new_center_highlights_max': max(middle),
                            'new_shadows_max': max(shadows), 'baseline': 'current proxy'}
        records.append({'code': row['code'], 'name': row['name'], 'start': row['start'], 'end': row['end'],
                        'fit_info': fit_info, 'reference_metrics': reference_metrics, 'safety': safety,
                        'raw_metadata': raw_meta, 'proxy_metadata': current_meta,
                        'reference_aspect_difference': ratio_difference, 'source_interval': [start, end]})
        if index == 1:
            columns = [variants[n][0][0] for n in VARIANTS if n in variants]
            canvas = Image.new('RGB', (fit_shape[1] * len(columns), fit_shape[0] + 24), (24, 24, 24))
            draw = ImageDraw.Draw(canvas)
            for n, rgb in enumerate(columns):
                canvas.paste(Image.fromarray(rgb), (n * fit_shape[1], 24))
                draw.text((n * fit_shape[1] + 2, 4), VARIANTS[n], fill='white')
            canvas.save(output / 'sample.png')
    edges = []
    calibration_codes = {r['code'] for r in calibration}
    for a in rows:
        for b in rows:
            if a['code'] == b['code'] or a['end'] != b['start']:
                continue
            if scene_shared and ({a['code'], b['code']} & calibration_codes):
                continue
            common = set(boundaries[a['code']]) & set(boundaries[b['code']])
            edges.append({'a': a['code'], 'b': b['code'], 'pose': a['end'], 'metrics': {
                n: difference(boundaries[a['code']][n][1], boundaries[b['code']][n][0]) for n in common}})
    report = {'protocol': PROTOCOL, 'protocol_sha256': hashlib.sha256(json.dumps(PROTOCOL, sort_keys=True).encode()).hexdigest(),
              'manifest_sha256': hashlib.sha256(payload).hexdigest(), 'upstream_source_hashes': source_hashes,
              'dependencies': {n: importlib.metadata.version(n) for n in ('color-matcher', 'numpy', 'imageio', 'packaging')},
              'avatar_id': source['avatar_id'], 'assets': len(rows), 'edges': len(edges), 'records': records,
              'calibration_codes': sorted(calibration_codes), 'heldout_assets': len(rows) - len(calibration_codes),
              'failures': failures, 'summary': metric_summary(edges), 'pairs': edges,
              'compute_seconds_before_preview': time.perf_counter() - started,
              'limits': ['窗口留出帧与拟合帧相关，三场景不构成普适保证',
                         '固定映射来自原版求解器；冻结直方图插值与归一化为本项目时序适配',
                         '中央区是几何诊断，不冒充精确人脸/肤色分割',
                         '原片未知SDR传递函数按sRGB兼容假设处理；画幅差不等于几何已配准',
                         '裁切指标为缩略图抽样诊断，非生产全分辨率全帧高光验收']}
    (output / 'metrics.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'avatar': report['avatar_id'], 'failures': failures, 'summary': report['summary']}, ensure_ascii=False), flush=True)
    preview_rows = [r for r in rows if r['code'] not in calibration_codes] if scene_shared else rows
    report['preview'] = preview(preview_rows, models, objects, output)
    (output / 'metrics.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    html = '<meta charset="utf-8"><title>原版color-matcher固定映射测试</title><style>body{font:16px sans-serif;background:#181818;color:white;margin:24px}video,img{max-width:100%}</style>'
    html += '<h1>原版color-matcher固定映射测试</h1><p>四列：标准化原片 / 当前代理 / MKL / HM-MVGD-HM。一次拟合、整片固定应用，亮度与对比度允许修正。</p>'
    if 'file' in report['preview']:
        html += '<video controls loop src="comparison.mp4"></video><h2>实际编码后接缝</h2><img src="encoded-junction.png">'
    html += '<pre>' + json.dumps(report['summary'], ensure_ascii=False, indent=2) + '</pre>'
    (output / 'report.html').write_text(html, encoding='utf-8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--objects', type=Path, required=True)
    parser.add_argument('--vendor', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--scene-shared', action='store_true', help='按姿态覆盖选少量校准片，场景共用映射，只统计其余素材之间的边')
    options = parser.parse_args()
    PROTOCOL['fit_scope'] = 'scene_shared' if options.scene_shared else 'per_clip'
    if options.scene_shared:
        PROTOCOL.update(shared_fit_width=48, calibration_selector='greedy pose coverage in frozen manifest order',
                        edge_scope='heldout clips only')
    run(options.manifest, options.objects, options.vendor, options.out, options.scene_shared)
