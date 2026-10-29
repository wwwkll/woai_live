"""白平衡候选算法实验：只做离线对比，不改变素材导入、代理生成和现有校准流程。

三种候选映射都在 sRGB 线性域上作用，可用 ffmpeg 单通道曲线复现：
- gain：现有模型，一组固定 RGB 倍率；
- log_affine：逐通道对数域仿射，同时匹配色度与亮度统计（可复现为 gamma+增益曲线）；
- histogram：逐通道分位数直方图匹配（可复现为 1024 点查找表）。

评估统一在背景掩码（排除中央主体）上进行，并额外给出 3×3 边框分区残差，
用于暴露“四角达标、其他区域偏色”的空间不一致。
"""
import argparse
import itertools
import json
import math
import re
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw

from .color_matching import standard_image, linear, encoded, lab, distance

ALGORITHMS = ('gain', 'log_affine', 'histogram')
QUANTILES = 65
LUT_POINTS = 1024
MIN_LINEAR = 0.004
CLIP = 1e-4


def background_mask(height, width):
    """几何背景掩码：排除中央主体区域，只保留画面外缘背景。"""
    yy, xx = np.mgrid[0:height, 0:width]
    x, y = xx / width, yy / height
    subject = (x > .22) & (x < .78) & (y > .12) & (y < .92)
    return ~subject


def skin_mask(rgb):
    """按 BT.601 的 Cb/Cr 范围粗分人物皮肤；仅用于人物/场景分组统计，不是精确分割。"""
    array = rgb.astype(np.float32)
    y = .299 * array[..., 0] + .587 * array[..., 1] + .114 * array[..., 2]
    cb = 128 - .168736 * array[..., 0] - .331264 * array[..., 1] + .5 * array[..., 2]
    cr = 128 + .5 * array[..., 0] - .418688 * array[..., 1] - .081312 * array[..., 2]
    mask = (y > 40) & (cb >= 77) & (cb <= 127) & (cr >= 133) & (cr <= 173)
    # 块状多数表决：先按 8×8 分块计数，再放大回原尺寸，去掉孤立噪点。
    height, width = mask.shape
    block = 8
    usable = (height // block * block, width // block * block)
    grid = mask[:usable[0], :usable[1]].reshape(usable[0] // block, block, usable[1] // block, block)
    grid = grid.mean(axis=(1, 3)) > .5
    grown = np.repeat(np.repeat(grid, block, axis=0), block, axis=1)
    full = np.zeros_like(mask)
    full[:usable[0], :usable[1]] = grown
    return full


def subject_mask(height, width):
    """人物区：按固定构图取中央主体带（椭圆近似），其余视为场景区。

    实测这两段素材里墙面与肤色几乎同色（脸 RGB 117,89,77 对墙面 110,88,81），
    基于颜色的肤色分割会把 80% 画面误判为皮肤，因此这里用几何划分而不是肤色阈值。
    """
    yy, xx = np.mgrid[0:height, 0:width]
    x, y = xx / width, yy / height
    ellipse = ((x - .5) / .26) ** 2 + ((y - .55) / .42) ** 2 <= 1
    return ellipse


def sample_frames(path, count):
    """均匀抽取指定数量的完整帧，返回 (位置索引, rgb uint8)。"""
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        stream.thread_count = 1
        total = int(stream.frames or 0)
        wanted = set()
        if total:
            for i in range(count):
                wanted.add(min(total - 1, round(i * (total - 1) / max(1, count - 1))))
        else:
            wanted = None
        kept = []
        index = 0
        for frame in container.decode(stream):
            if wanted is None or index in wanted:
                kept.append((index, frame.reformat(format='rgb24').to_ndarray()))
                if wanted is not None and len(kept) == len(wanted):
                    break
            index += 1
    if not kept:
        raise ValueError(f'无法读取视频帧：{path}')
    return kept


def pooled(frames, reference):
    """把抽样帧降采样到统一尺寸后，取背景掩码像素合并，供统计类算法使用。"""
    width, height = 160, 288
    mask = background_mask(height, width)
    sources, targets = [], []
    for _, rgb in frames:
        sources.append(np.asarray(Image.fromarray(rgb).resize((width, height), Image.Resampling.BOX)))
    source = np.concatenate([image[mask] for image in sources]) / 255.
    target_image = np.asarray(Image.fromarray(reference).resize((width, height), Image.Resampling.BOX)) / 255.
    return source, target_image[mask]


def channel_log_stats(lin):
    """逐通道对数域均值与标准差，忽略近黑像素；源与目标样本数可以不同。"""
    valid = lin > MIN_LINEAR
    logs = np.log(np.where(valid, lin, 1.0))
    counts = np.maximum(valid.sum(axis=0), 1)
    means = (logs * valid).sum(axis=0) / counts
    deviation = np.where(valid, logs - means, 0.0)
    stds = np.sqrt((deviation ** 2).sum(axis=0) / counts)
    return means, stds


def fit_gain(source_lin, target_lin):
    s_mean, _ = channel_log_stats(source_lin)
    t_mean, _ = channel_log_stats(target_lin)
    return np.exp(t_mean - s_mean)


def fit_log_affine(source_lin, target_lin):
    s_mean, s_std = channel_log_stats(source_lin)
    t_mean, t_std = channel_log_stats(target_lin)
    scale = np.clip(t_std / np.maximum(s_std, 1e-3), .75, 1.35)
    return scale, t_mean - scale * s_mean


def fit_histogram(source_lin, target_lin):
    """逐通道分位数映射为查找表；端点用线性外推，避免高光/阴影被硬裁剪。"""
    table = np.linspace(0, 1, LUT_POINTS)
    nodes = np.linspace(0, 1, QUANTILES)
    luts = []
    for channel in range(3):
        s = np.quantile(source_lin[:, channel], nodes)
        t = np.quantile(target_lin[:, channel], nodes)
        order = np.argsort(s)
        s, t = s[order], t[order]
        unique = np.concatenate(([True], np.diff(s) > 1e-6))
        s, t = s[unique], t[unique]
        if len(s) < 4:
            luts.append(table.copy())
            continue
        values = np.interp(table, s, t)
        if s[0] > 0:
            values = np.where(table < s[0], table * (t[0] / s[0]), values)
        if s[-1] < 1:
            slope = (1 - t[-1]) / max(1 - s[-1], 1e-6)
            values = np.where(table > s[-1], t[-1] + (table - s[-1]) * slope, values)
        luts.append(np.clip(values, 0, 1))
    return luts


class Mapping:
    """输入按素材传递函数解码到线性域，输出统一编码为 sRGB，与现有转码链路一致。"""

    def __init__(self, algorithm, transfer='srgb', **values):
        self.algorithm = algorithm
        self.transfer = transfer
        self.values = values

    def apply(self, rgb):
        lin = linear(np.asarray(rgb, dtype=np.float64) / 255., self.transfer)
        if self.algorithm == 'gain':
            out = lin * self.values['gain']
        elif self.algorithm == 'log_affine':
            scale, offset = self.values['scale'], self.values['offset']
            out = np.exp(np.clip(np.log(np.maximum(lin, CLIP)) * scale + offset, -12, 12))
        else:
            out = np.empty_like(lin)
            table = np.linspace(0, 1, LUT_POINTS)
            for channel in range(3):
                out[..., channel] = np.interp(lin[..., channel], table, self.values['luts'][channel])
        return (np.clip(encoded(out), 0, 1) * 255).astype(np.uint8)

    def describe(self):
        if self.algorithm == 'gain':
            return {'gain': [round(float(v), 5) for v in self.values['gain']]}
        if self.algorithm == 'log_affine':
            return {'scale': [round(float(v), 4) for v in self.values['scale']],
                    'offset': [round(float(v), 4) for v in self.values['offset']]}
        return {'luts': [[round(float(v), 4) for v in lut[[0, LUT_POINTS // 4, LUT_POINTS // 2,
                                                           3 * LUT_POINTS // 4, -1]]]
                         for lut in self.values['luts']]}


def fit(algorithm, source, target, transfer='srgb'):
    source_lin, target_lin = linear(source, transfer), linear(target, transfer)
    if algorithm == 'gain':
        return Mapping('gain', transfer=transfer, gain=fit_gain(source_lin, target_lin))
    if algorithm == 'log_affine':
        scale, offset = fit_log_affine(source_lin, target_lin)
        return Mapping('log_affine', transfer=transfer, scale=scale, offset=offset)
    return Mapping('histogram', transfer=transfer, luts=fit_histogram(source_lin, target_lin))


def region_stats(error, mask, mapped, reference):
    """在给定掩码上汇总残差；掩码太小则返回 None，避免误报。"""
    if mask.sum() < 500:
        return None
    values = error[mask]
    return {'median_delta_e': round(float(np.median(values)), 2),
            'p95_delta_e': round(float(np.percentile(values, 95)), 2),
            'mean_delta_e': round(float(values.mean()), 2),
            'brightness_ratio': round(float(mapped[mask].mean() / max(float(reference[mask].mean()), 1e-6)), 4),
            'pixels': int(mask.sum())}


def evaluate(mapped, reference):
    """分别统计人物区与场景区的残差，并给出场景 3×3 边框分区的不一致。"""
    error = distance(mapped / 255., reference / 255.)
    height, width = mapped.shape[:2]
    subject = subject_mask(height, width)
    scene = ~subject
    regions = []
    for gy, gx in ((0, 0), (0, 1), (0, 2), (1, 0), (1, 2), (2, 0), (2, 1), (2, 2)):
        block_mask = np.zeros_like(scene)
        block_mask[gy * height // 3:(gy + 1) * height // 3, gx * width // 3:(gx + 1) * width // 3] = True
        block_mask &= scene
        if block_mask.sum() > 100:
            regions.append(round(float(np.median(error[block_mask])), 2))
    summary = {'scene': region_stats(error, scene, mapped, reference),
               'subject': region_stats(error, subject, mapped, reference),
               'subject_share': round(float(subject.mean()), 4),
               'region_medians': regions,
               'region_span': round(max(regions) - min(regions), 2) if regions else None}
    summary.update({f'scene_{key}': value for key, value in (summary['scene'] or {}).items()})
    return summary


def compose(columns, labels):
    height = max(image.shape[0] for image in columns)
    gap = 8
    width = sum(image.shape[1] for image in columns) + gap * (len(columns) - 1)
    canvas = Image.new('RGB', (width, height + 22), (18, 18, 18))
    draw = ImageDraw.Draw(canvas)
    x = 0
    for image, label in zip(columns, labels):
        canvas.paste(Image.fromarray(image), (x, 22))
        draw.text((x + 4, 4), label, fill=(235, 235, 235))
        x += image.shape[1] + gap
    return canvas


def resize_to(reference, shape):
    if reference.shape[:2] == shape[:2]:
        return reference
    return np.asarray(Image.fromarray(reference).resize((shape[1], shape[0]), Image.Resampling.BOX))


def run_entry(entry, out_dir, frame_count, reference_override=None):
    reference_path = reference_override or entry['reference']
    reference = np.asarray(standard_image(reference_path))
    frames = sample_frames(entry['video'], frame_count)
    reference = resize_to(reference, frames[0][1].shape)
    source, target = pooled(frames, reference)
    result = {'name': entry['name'], 'video': str(entry['video']),
              'reference': str(reference_path), 'frames': len(frames), 'algorithms': {}}
    mappings = {'current': Mapping('gain', gain=np.asarray(entry.get('gain') or [1., 1., 1.]))}
    result['current_is_input'] = not entry.get('gain')
    for algorithm in ALGORITHMS:
        mappings[algorithm] = fit(algorithm, source, target)
        result['algorithms'][algorithm] = {'mapping': mappings[algorithm].describe(),
                                           'whole': evaluate(mappings[algorithm].apply(frames[0][1]), reference)}
        result['algorithms'][algorithm]['frames'] = {
            str(position): evaluate(mappings[algorithm].apply(rgb), reference)
            for position, rgb in ((frames[0][0], frames[0][1]), (frames[len(frames) // 2][0],
                                                                 frames[len(frames) // 2][1]),
                                  (frames[-1][0], frames[-1][1]))}
    if entry.get('gain'):
        result['current'] = {'mapping': mappings['current'].describe(),
                             'whole': evaluate(mappings['current'].apply(frames[0][1]), reference)}
    else:
        result['current'] = {'mapping': {'gain': [1.0, 1.0, 1.0]},
                             'whole': evaluate(frames[0][1], reference),
                             'note': '输入文件已是现有校准输出，不重复应用倍率'}
    middle = frames[len(frames) // 2][1]
    labels, columns = [], []
    columns_to_draw = ([('现有校准', mappings['current'])] if not entry.get('gain')
                       else [('原片', Mapping('gain', gain=np.ones(3))),
                             ('现有校准', mappings['current'])])
    for name, mapping in columns_to_draw + [('重新解 gain', mappings['gain']),
                                            ('log_affine', mappings['log_affine']),
                                            ('histogram', mappings['histogram'])]:
        labels.append(name)
        columns.append(mapping.apply(middle))
    labels.append('参考图')
    columns.append(reference)
    path = out_dir / f"{entry['name']}.png"
    compose(columns, labels).save(path)
    result['comparison'] = str(path)
    return result, frames, reference, mappings


def pair_report(entries, out_dir, frame_count, algorithm_names):
    """两条相邻素材的交界对比：末帧/首帧在统一目标下的残差与画面。"""
    first, last = entries
    shared = first['reference']
    reports = []
    images = {}
    for entry in (first, last):
        _, frames, reference, mappings = run_entry(entry, out_dir, frame_count, reference_override=shared)
        boundary = frames[-1][1] if entry is first else frames[0][1]
        images[entry['name']] = {name: mappings[name].apply(boundary) for name in algorithm_names}
    for name in algorithm_names:
        a, b = images[first['name']][name], images[last['name']][name]
        error = distance(a / 255., b / 255.)
        height, width = a.shape[:2]
        subject = subject_mask(height, width)
        scene = ~subject
        reports.append({'algorithm': name,
                        'junction_scene': region_stats(error, scene, b, a),
                        'junction_subject': region_stats(error, subject, b, a),
                        'junction_full_median_delta_e': round(float(np.median(error)), 2)})
        compose([a, b], [f'{first["name"]} 末帧·{name}', f'{last["name"]} 首帧·{name}']).save(
            out_dir / f"junction_{name}.png")
    return reports


def frame_signature(rgb, size=(32, 18)):
    """用于聚类同一场景的整帧缩略图，按 0～1 归一化。"""
    small = Image.fromarray(rgb).resize(size, Image.Resampling.BOX)
    return np.asarray(small, dtype=np.float32) / 255.


def mask_mean(rgb, mask):
    if mask.sum() < 500:
        return None
    pixels = rgb[mask].astype(np.float32) / 255.
    return np.exp(np.log(np.maximum(linear(pixels), MIN_LINEAR)).mean(axis=0))


def probe_video(path, frame_count):
    """读取视频基本信息与抽样帧；非视频或过短返回 None。"""
    try:
        with av.open(str(path)) as container:
            stream = container.streams.video[0]
            duration = float(stream.duration * stream.time_base) if stream.duration else float(
                container.duration / av.time_base) if container.duration else 0.0
            if duration < .5 or stream.codec_context.width < 320:
                return None
            width, height = stream.codec_context.width, stream.codec_context.height
    except Exception:
        return None
    frames = sample_frames(path, frame_count)
    return {'width': width, 'height': height, 'duration': round(duration, 2),
            'frames': frames, 'size': path.stat().st_size}


def scan_directory(root, out_dir, frame_count, signature_tolerance=.03):
    """遍历目录，对每个视频做“人物区 / 场景区”分离统计，并按场景外观自动分组。

    不使用参考图和数据库，因此只能发现“同一场景内部不一致”，不能判断绝对偏色。
    """
    root = Path(root)
    entries = []
    for path in sorted(root.rglob('*')):
        if not path.is_file():
            continue
        info = probe_video(path, frame_count)
        if info is None:
            continue
        rgb = info['frames'][len(info['frames']) // 2][1]
        height, width = rgb.shape[:2]
        subject, scene = subject_mask(height, width), ~subject_mask(height, width)
        entries.append({'key': path.name, 'width': info['width'], 'height': info['height'],
                        'duration': info['duration'], 'mb': round(info['size'] / 1048576, 2),
                        'signature': frame_signature(rgb),
                        'scene': [round(float(v), 4) for v in mask_mean(rgb, scene)],
                        'subject': [round(float(v), 4) for v in mask_mean(rgb, subject)],
                        'scene_y': round(float(rgb[scene].mean()), 1) if scene.sum() else None,
                        'subject_y': round(float(rgb[subject].mean()), 1) if subject.sum() else None})

    # 按整帧外观做单链聚类：与组内已有成员足够接近就并入同一场景组。
    groups = []
    for entry in entries:
        for group in groups:
            if float(np.abs(entry['signature'] - group['signature']).mean()) <= signature_tolerance:
                group['items'].append(entry)
                break
        else:
            groups.append({'signature': entry['signature'], 'items': [entry]})

    for index, group in enumerate(groups, 1):
        members = group['items']
        scene_median = np.median(np.array([m['scene'] for m in members]), axis=0)
        subject_median = np.median(np.array([m['subject'] for m in members]), axis=0)
        for member in members:
            member['group'] = index
            member['scene_delta_e'] = round(float(distance(member['scene'], scene_median)), 2)
            member['subject_delta_e'] = round(float(distance(member['subject'], subject_median)), 2)
            offset = np.log(member['subject']) - np.log(member['scene'])
            member['subject_scene_offset'] = [round(float(v), 4) for v in offset - offset.mean()]

    data = [{key: value for key, value in entry.items() if key != 'signature'} for entry in entries]
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / 'scan.json').write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['key,group,width,height,duration_mb,scene_delta_e,subject_delta_e,offset_r,offset_g,offset_b']
    for entry in sorted(data, key=lambda e: -max(e['scene_delta_e'], e['subject_delta_e'])):
        lines.append(','.join(str(v) for v in (
            entry['key'][:16], entry['group'], entry['width'], entry['height'],
            f"{entry['duration']}s/{entry['mb']}MB", entry['scene_delta_e'], entry['subject_delta_e'],
            *entry['subject_scene_offset'])))
    (out_dir / 'scan.csv').write_text('\n'.join(lines), encoding='utf-8')
    return {'videos': len(data), 'groups': len(groups),
            'out': str(out_dir),
            'worst': sorted(data, key=lambda e: -max(e['scene_delta_e'], e['subject_delta_e']))[:10]}


def scaled(image, factor=.35):
    height, width = image.shape[:2]
    return np.asarray(Image.fromarray(image).resize(
        (max(1, int(width * factor)), max(1, int(height * factor))), Image.Resampling.BOX))


def _sort_name(entry):
    numbers = re.findall(r'\d+', entry['name'])
    return (int(numbers[0]) if numbers else 0, '反向' in entry['name'], entry['name'])


def load_library(export_path, objects_root):
    """把接口导出的素材清单转成可评估条目；缺原片、代理、参考图或现有倍率的条目跳过。"""
    root = Path(objects_root)
    entries, skipped = [], []
    for item in json.loads(Path(export_path).read_text(encoding='utf-8')):
        keys = (item.get('object'), item.get('proxy'), item.get('reference'))
        gain = item.get('gain')
        if not all(keys) or not gain:
            skipped.append({'name': item.get('name'), 'reason': '缺少原片/代理/参考图/现有倍率'})
            continue
        paths = [root / key for key in keys]
        if not all(path.is_file() for path in paths):
            skipped.append({'name': item.get('name'), 'reason': '对象文件不存在'})
            continue
        entries.append({'name': item['name'], 'code': item.get('code', ''),
                        'group': item.get('group') or item['reference'],
                        'reference_key': item['reference'],
                        'object': paths[0], 'proxy': paths[1], 'reference': paths[2],
                        'gain': np.asarray(gain, dtype=np.float64),
                        'transfer': item.get('transfer') or 'srgb',
                        'generation': item.get('generation')})
    return entries, skipped


def library_report(export_path, objects_root, out_dir, frame_count):
    """对素材库全量做“现有 / 重新解 gain / log_affine / histogram”对比，并统计同一姿态组内两两交界。"""
    entries, skipped = load_library(export_path, objects_root)
    print(f'素材清单：{len(entries)} 条可评估，{len(skipped)} 条跳过', flush=True)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    groups = {}
    for entry in entries:
        groups.setdefault(entry['reference_key'], []).append(entry)
    reference_groups = len(groups)

    results, pairs = [], []
    pair_index = 0
    total_groups = len(groups)
    for group_no, (ref_key, members) in enumerate(groups.items(), 1):
        print(f'[{group_no}/{total_groups}] 参考组 {ref_key[:8]}，{len(members)} 条素材', flush=True)
        members.sort(key=_sort_name)
        boundaries = {}
        for seq, entry in enumerate(members, 1):
            print(f'  ({seq}/{len(members)}) 解码并拟合 {entry["name"]}', flush=True)
            reference = np.asarray(standard_image(entry['reference']))
            objects = sample_frames(entry['object'], frame_count)
            proxies = sample_frames(entry['proxy'], frame_count)
            reference = resize_to(reference, objects[0][1].shape)
            source, target = pooled(objects, reference)
            transfer = entry['transfer']
            # 拟合与验收统一在显示域（sRGB 数值）进行：参考图、界面和代理最终都按 sRGB 展示。
            mappings = {name: fit(name, source, target, 'srgb') for name in ALGORITHMS}
            pipeline = Mapping('gain', transfer=transfer, gain=entry['gain'])
            index = 0
            item = {'name': entry['name'], 'code': entry['code'], 'group_assets': len(members),
                    'reference': str(entry['reference']), 'transfer': transfer,
                    'generation': entry['generation'], 'algorithms': {}}
            item['algorithms']['current'] = {
                'mapping': {'gain': [round(float(v), 5) for v in entry['gain']]},
                'whole': evaluate(resize_to(proxies[index][1], objects[index][1].shape), reference),
                'note': '现有代理原样（首帧，参考图对应起始姿态）'}
            item['algorithms']['pipeline_gain'] = {
                'mapping': {'gain': [round(float(v), 5) for v in entry['gain']],
                            'transfer': transfer},
                'whole': evaluate(pipeline.apply(objects[index][1]), reference),
                'note': '按素材标注传递函数重算现有倍率，用于量化传递函数口径差'}
            for name, mapping in mappings.items():
                item['algorithms'][name] = {'mapping': mapping.describe(),
                                            'whole': evaluate(mapping.apply(objects[index][1]), reference)}
            columns = [scaled(objects[index][1]), scaled(proxies[index][1])]
            labels = ['原片', '现有校准']
            for name, mapping in mappings.items():
                columns.append(scaled(mapping.apply(objects[index][1])))
                labels.append(name)
            columns.append(scaled(reference))
            labels.append('参考图')
            image_path = out_dir / f"asset-{entry['code'] or len(results)}.png"
            compose(columns, labels).save(image_path)
            item['comparison'] = str(image_path)
            results.append(item)
            summary_line = []
            for name in ('current', 'histogram'):
                whole = item['algorithms'][name]['whole']
                scene_value = whole['scene']['median_delta_e'] if whole['scene'] else '-'
                subject_value = whole['subject']['median_delta_e'] if whole['subject'] else '-'
                summary_line.append(f'{name} 场景 {scene_value} / 人物 {subject_value}')
            print('    完成：' + '；'.join(summary_line), flush=True)
            boundaries[entry['name']] = {
                'current': {'first': proxies[0][1], 'last': proxies[-1][1]},
                **{name: {'first': mapping.apply(objects[0][1]), 'last': mapping.apply(objects[-1][1])}
                   for name, mapping in mappings.items()}}

        for first, last in itertools.combinations(members, 2):
            pair = {'group': first['group'], 'type': 'same' if first['group'] == last['group'] else 'cross',
                    'a': first['name'], 'b': last['name'], 'algorithms': {}}
            for name in ('current',) + ALGORITHMS:
                a = boundaries[first['name']][name]['last']
                b = resize_to(boundaries[last['name']][name]['first'], a.shape)
                error = distance(a / 255., b / 255.)
                subject = subject_mask(*a.shape[:2])
                pair['algorithms'][name] = {
                    'scene': region_stats(error, ~subject, b, a),
                    'subject': region_stats(error, subject, b, a)}
                if name in ('current', 'histogram'):
                    pair_index += 1
                    compose([scaled(a, .22), scaled(b, .22)],
                            [f"{first['name']} 末帧·{name}", f"{last['name']} 首帧·{name}"]).save(
                        out_dir / f'pair-{pair_index:03d}-{name}.png')
            pairs.append(pair)
            metrics = pair['algorithms']['current']
            print(f'    交界 {first["name"]} -> {last["name"]}：'
                  f'场景 {metrics["scene"]["median_delta_e"] if metrics["scene"] else "-"} / '
                  f'人物 {metrics["subject"]["median_delta_e"] if metrics["subject"] else "-"}', flush=True)

    algorithms = ('current', 'pipeline_gain') + ALGORITHMS
    per_algorithm = {}
    for name in algorithms:
        scenes = [r['algorithms'][name]['whole']['scene']['median_delta_e'] for r in results
                  if r['algorithms'][name]['whole']['scene']]
        subjects = [r['algorithms'][name]['whole']['subject']['median_delta_e'] for r in results
                    if r['algorithms'][name]['whole']['subject']]
        spans = [r['algorithms'][name]['whole'].get('region_span') for r in results
                 if r['algorithms'][name]['whole'].get('region_span') is not None]
        per_algorithm[name] = {
            'assets': len(scenes), 'scene_median': round(float(np.median(scenes)), 2),
            'subject_median': round(float(np.median(subjects)), 2),
            'scene_p95_median': round(float(np.median(
                [r['algorithms'][name]['whole']['scene']['p95_delta_e'] for r in results
                 if r['algorithms'][name]['whole']['scene']])), 2),
            'subject_p95_median': round(float(np.median(
                [r['algorithms'][name]['whole']['subject']['p95_delta_e'] for r in results
                 if r['algorithms'][name]['whole']['subject']])), 2),
            'span_median': round(float(np.median(spans)), 2) if spans else None,
            'scene_wins': sum(1 for r in results
                              if r['algorithms'][name]['whole']['scene']
                              and r['algorithms']['current']['whole']['scene']
                              and r['algorithms'][name]['whole']['scene']['median_delta_e']
                              < r['algorithms']['current']['whole']['scene']['median_delta_e'] - .05),
            'subject_wins': sum(1 for r in results
                                if r['algorithms'][name]['whole']['subject']
                                and r['algorithms']['current']['whole']['subject']
                                and r['algorithms'][name]['whole']['subject']['median_delta_e']
                                < r['algorithms']['current']['whole']['subject']['median_delta_e'] - .05)}
    pair_summary = {}
    for scope, selected in (('all', pairs), ('same', [p for p in pairs if p['type'] == 'same']),
                            ('cross', [p for p in pairs if p['type'] == 'cross'])):
        pair_summary[scope] = {}
        for name in ('current',) + ALGORITHMS:
            scenes = [p['algorithms'][name]['scene']['median_delta_e'] for p in selected
                      if p['algorithms'][name]['scene']]
            subjects = [p['algorithms'][name]['subject']['median_delta_e'] for p in selected
                        if p['algorithms'][name]['subject']]
            pair_summary[scope][name] = {
                'pairs': len(scenes),
                'scene_median': round(float(np.median(scenes)), 2) if scenes else None,
                'subject_median': round(float(np.median(subjects)), 2) if subjects else None,
                'scene_p95_median': round(float(np.median(
                    [p['algorithms'][name]['scene']['p95_delta_e'] for p in selected
                     if p['algorithms'][name]['scene']])), 2) if scenes else None}
    summary = {'assets': len(results), 'skipped': skipped, 'groups': len(groups),
               'reference_groups': reference_groups, 'pair_count': len(pairs),
               'frames': frame_count, 'per_algorithm': per_algorithm,
               'pair_summary': pair_summary, 'entries': results, 'pairs': pairs}
    (out_dir / 'metrics.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                          encoding='utf-8')
    return summary


def main():
    parser = argparse.ArgumentParser(description='白平衡候选算法离线对比')
    parser.add_argument('--manifest', help='素材清单 JSON')
    parser.add_argument('--scan', help='对象存储目录；无参考图，按场景分组找人像/场景不一致')
    parser.add_argument('--library', help='从接口导出的素材清单 JSON；与现有代理逐条对比')
    parser.add_argument('--objects', default='data/objects', help='本地对象存储根目录')
    parser.add_argument('--out', required=True, help='输出目录')
    parser.add_argument('--frames', type=int, default=3, help='每条视频抽样帧数')
    parser.add_argument('--pair', nargs=2, metavar='NAME', help='对两条素材做交界对比')
    parser.add_argument('--tolerance', type=float, default=.03, help='扫描聚类的整帧外观阈值')
    args = parser.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    if args.scan:
        print(json.dumps(scan_directory(args.scan, out_dir, args.frames, args.tolerance),
                         ensure_ascii=False, indent=2))
        return
    if args.library:
        summary = library_report(args.library, args.objects, out_dir, args.frames)
        print(json.dumps({'out': str(out_dir), 'assets': summary['assets'],
                          'groups': summary['groups'], 'pairs': len(summary['pairs']),
                          'per_algorithm': summary['per_algorithm']}, ensure_ascii=False, indent=2))
        return
    entries = json.loads(Path(args.manifest).read_text(encoding='utf-8'))

    by_name = {entry['name']: entry for entry in entries}
    summary = {'entries': [], 'pair': None}
    if args.pair:
        summary['pair'] = pair_report([by_name[n] for n in args.pair], out_dir, args.frames,
                                      ('current', 'log_affine', 'histogram'))
    else:
        for entry in entries:
            result, _, _, _ = run_entry(entry, out_dir, args.frames)
            summary['entries'].append(result)
    (out_dir / 'metrics.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'out': str(out_dir), 'entries': len(summary['entries']),
                      'pair': bool(summary['pair'])}, ensure_ascii=False))


if __name__ == '__main__':
    main()
