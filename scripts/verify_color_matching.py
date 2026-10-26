"""离线真实素材+固定种子扰动验证；保留输入，只在指定输出目录写报告和预览。"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend import color_matching as colors, media, pose_matching


def first(path):
    with av.open(str(path)) as container:
        return next(container.decode(video=0)).to_image()


def write_video(path, reference, mode, seed=20261021):
    picture = reference.resize((320, 568))
    original = np.asarray(picture)
    rng = np.random.default_rng(seed)
    bias = np.array([rng.uniform(1.07, 1.11), rng.uniform(.97, 1.01), rng.uniform(.91, .94)]) if mode != 'normal' else np.ones(3)
    # 先在线性空间扰动，再用实际FFmpeg编码，结果不直接用内存图充当视频。
    command = [media.ffmpeg(), '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb24',
               '-s', '320x568', '-r', '25', '-i', 'pipe:0', '-an', '-c:v', 'libx264',
               '-preset', 'veryfast', '-crf', '16', '-pix_fmt', 'yuv420p', str(path)]
    process = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        for index in range(50):
            factor = bias.copy()
            if mode == 'drift':
                factor = np.array([.85 + .3 * index/49, 1, 1.15 - .3*index/49])
            if mode == 'two_modes':
                factor = np.array([1.15, 1, .85]) if index < 25 else np.array([.85, 1, 1.15])
            pixels = np.clip(colors.encoded(colors.linear(original/255.)*factor)*255, 0, 255)
            pixels = np.clip(pixels+rng.normal(0, .3, pixels.shape), 0, 255).astype(np.uint8)
            image = Image.fromarray(pixels)
            draw = ImageDraw.Draw(image)
            # 中央动作不触及背景采样区。
            draw.ellipse((140+index%10, 260, 160+index%10, 280), fill=(100, 95, 85))
            if mode in ('watermark_one', 'watermark_two'):
                # 水印覆盖固定取样区域内部的一部分，不移动取样位置。
                draw.text((16, 530), 'AI', fill='white')
                if mode == 'watermark_two':
                    overlay = Image.new('RGBA', image.size)
                    ImageDraw.Draw(overlay).text((296, 530), 'X', fill=(30, 190, 230, 140))
                    image = Image.alpha_composite(image.convert('RGBA'), overlay).convert('RGB')
            if mode == 'occlusion' and 20 <= index < 24:
                draw.rectangle((0, 0, 80, 90), fill=(120, 30, 80))
                draw.rectangle((240, 0, 320, 90), fill=(30, 100, 120))
            if mode == 'blocked':
                draw.rectangle((0, 440, 320, 568), fill='white')
            process.stdin.write(image.tobytes())
    finally:
        process.stdin.close()
        errors = process.stderr.read()
        code = process.wait(timeout=60)
        if code:
            raise ValueError(errors.decode('utf-8', 'replace')[-300:])
    return bias


def sheet(reference, before, after, target, title):
    canvas = Image.new('RGB', (720, 466), '#f5f2ed')
    draw = ImageDraw.Draw(canvas)
    draw.text((12, 8), title, fill='black')
    for i, (label, picture) in enumerate([('Reference', reference), ('Original / Injected', before), ('Corrected', after)]):
        draw.text((i*240+12, 30), label, fill='black')
        picture = picture.copy()
        picture.thumbnail((232, 410))
        canvas.paste(picture, (i*240+4, 50))
    canvas.save(target)


def run(inputs, output):
    inputs, output = inputs.resolve(), output.resolve()
    if inputs == output or inputs in output.parents:
        raise ValueError('输出目录必须与原始输入目录分开')
    output.mkdir(parents=True, exist_ok=True)
    refs = {p.name: colors.standard_image(p) for p in sorted(inputs.glob('*.png'))}
    if not refs:
        raise ValueError('未找到参考图')
    report = {'algorithm': colors.ALGORITHM, 'seed': 20261021, 'real': [], 'synthetic': [],
              'input_sha256': {p.name: colors.hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs.iterdir() if p.is_file()}}
    for index, video in enumerate(sorted(inputs.glob('*.mp4'))):
        match = pose_matching.rank(first(video), refs)
        if not match['pose_id']:
            report['real'].append({'video': video.name, 'matching': match, 'state': 'reference_ambiguous'})
            continue
        ref = match['pose_id']
        result = colors.analyze(video, inputs/ref)
        entry = {'video': video.name, 'reference': ref, 'matching': match, 'analysis': result}
        if result['usable']:
            with av.open(str(video)) as container:
                matrix = 'bt709' if int(container.streams.video[0].codec_context.colorspace) == 1 else 'bt601'
            color = {**result, 'matrix': matrix}
            target = output/f'real-{index+1}-corrected.mp4'
            media.normalize(video, target, resolution='original', color=color)
            checked = colors.verify_encoded(video, target, inputs/ref, result['centers'], result['gain'])
            entry['encoded'] = checked
            entry['clipping'] = colors.clipping(video, result['gain'])
            entry['publishable'] = checked['usable'] and max(entry['clipping'].values()) <= .005
            entry['preview_only_reason'] = (None if entry['publishable'] else '编码复检或新增裁切保护未通过；仅供诊断对照，生产流水线保留原片并告警')
            sheet(refs[ref], first(video), first(target), output/f'real-{index+1}.jpg', f'Real {index+1} - diagnostic preview; safety check required')
        report['real'].append(entry)
        print(f'real {index+1}: {result["state"]}', flush=True)
    reference_name = next(iter(refs))
    for mode in ('normal', 'bias', 'watermark_one', 'watermark_two', 'occlusion', 'drift', 'two_modes', 'blocked'):
        video = output/f'{mode}.mp4'
        bias = write_video(video, refs[reference_name], mode)
        result = colors.analyze(video, inputs/reference_name)
        expected_review = mode in ('drift', 'two_modes', 'blocked')
        passed = (result['state'] == 'review') if expected_review else result['usable']
        entry = {'case': mode, 'expected_review': expected_review, 'passed': bool(passed), 'analysis': result}
        if not expected_review and result['usable']:
            entry['gain_error'] = float(np.max(np.abs(np.asarray(result['gain']) * bias - 1)))
            # 8位有损YUV编码自身引入通道误差，另以实际输出色差<3检验效果。
            entry['passed'] &= entry['gain_error'] < .06
            target = output/f'{mode}-corrected.mp4'
            media.normalize(video, target, resolution='original', color={**result, 'matrix': 'bt601'})
            checked = colors.verify_encoded(video, target, inputs/reference_name, result['centers'], result['gain'])
            entry['encoded'] = checked
            entry['passed'] &= checked['usable'] and checked['encoded_delta_e76'] < 3
            sheet(refs[reference_name], first(video), first(target), output/f'{mode}.jpg', mode)
        report['synthetic'].append(entry)
        print(f'{mode}: {result["state"]} pass={entry["passed"]}', flush=True)
    report['passed'] = all(r['passed'] for r in report['synthetic'])
    report['inputs_unchanged'] = all(colors.hashlib.sha256((inputs/name).read_bytes()).hexdigest() == digest
                                     for name, digest in report['input_sha256'].items())
    report['passed'] &= report['inputs_unchanged']
    (output/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--inputs', type=Path, default=Path('tests/movie and picture'))
    parser.add_argument('--output', type=Path, default=Path('data/color-validation'))
    args = parser.parse_args()
    result = run(args.inputs, args.output)
    raise SystemExit(0 if result['passed'] else 1)
