"""路线切换演示：背景固定 + 人物抠像合成 + 低强度重绘。

1. 用白模机位图（空教室）作为不可重绘的背景。
2. 人物单独生成：纯绿幕、全身、棚拍，抠像得到透明人物。
3. 合成到背景指定位置与尺度。
4. 只做低强度重绘（denoise 0.25）做光影融合，背景结构基本不动。
"""
import json
import os
import shutil
import sys
import time
import urllib.request
import urllib.parse
import uuid

import numpy as np
from PIL import Image

COMFY = 'http://127.0.0.1:8190'
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
INPUT_DIR = r'D:\ComfyUI-aki-v1.5\input'
W, H = 1920, 1080


def get(url, timeout=120):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


def post(url, payload, timeout=120):
    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


def wait_ready(deadline=900):
    start = time.time()
    while start + deadline > time.time():
        try:
            return get(COMFY + '/object_info', timeout=30)
        except Exception:
            time.sleep(3)
    raise SystemExit('ComfyUI 未就绪')


def pick(info, node, key, needle):
    values = info[node]['input']['required'][key][0]
    if isinstance(values, str):
        values = [values]
    for value in values:
        if needle.lower() in str(value).lower():
            return value
    raise SystemExit('找不到 %s 里的 %s' % (node, needle))


def graph(info, images, prompt, denoise=1.0, seed=4321, steps=4):
    unet = pick(info, 'UnetLoaderGGUF', 'unet_name', 'Qwen-Image-Edit-2509-Q4_K_M')
    lora = pick(info, 'LoraLoaderModelOnly', 'lora_name', 'Lightning-4steps')
    clip = pick(info, 'CLIPLoader', 'clip_name', 'qwen_2.5_vl_7b_fp8_scaled')
    vae = pick(info, 'VAELoader', 'vae_name', 'qwen_image_vae')
    g = {
        '1': {'class_type': 'UnetLoaderGGUF', 'inputs': {'unet_name': unet}},
        '2': {'class_type': 'LoraLoaderModelOnly',
              'inputs': {'model': ['1', 0], 'lora_name': lora, 'strength_model': 1.0}},
        '3': {'class_type': 'CLIPLoader',
              'inputs': {'clip_name': clip, 'type': 'qwen_image', 'device': 'default'}},
        '4': {'class_type': 'VAELoader', 'inputs': {'vae_name': vae}},
        '9': {'class_type': 'CFGNorm', 'inputs': {'model': ['2', 0], 'strength': 1.0, 'pre_cfg': False}},
        '10': {'class_type': 'ModelSamplingAuraFlow', 'inputs': {'model': ['9', 0], 'shift': 3.0}},
        '12': {'class_type': 'KSampler',
               'inputs': {'model': ['10', 0], 'seed': seed, 'steps': steps, 'cfg': 1.0,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['11', 0], 'negative': ['13', 0],
                          'latent_image': ['8', 0], 'denoise': denoise}},
        '14': {'class_type': 'VAEDecode', 'inputs': {'samples': ['12', 0], 'vae': ['4', 0]}},
        '15': {'class_type': 'SaveImage',
               'inputs': {'images': ['14', 0], 'filename_prefix': 'comp'}},
    }
    enc = {'clip': ['3', 0], 'vae': ['4', 0]}
    for i, name in enumerate(images, 1):
        g[str(100 + i)] = {'class_type': 'LoadImage', 'inputs': {'image': name}}
        g[str(120 + i)] = {'class_type': 'ImageScale',
                           'inputs': {'image': [str(100 + i), 0], 'upscale_method': 'lanczos',
                                      'width': W, 'height': H, 'crop': 'disabled'}}
        enc['image%d' % i] = [str(120 + i), 0]
    g['8'] = {'class_type': 'VAEEncode', 'inputs': {'pixels': ['121', 0], 'vae': ['4', 0]}}
    g['11'] = {'class_type': 'TextEncodeQwenImageEditPlus', 'inputs': dict(enc, prompt=prompt)}
    g['13'] = {'class_type': 'TextEncodeQwenImageEditPlus', 'inputs': dict(enc, prompt='')}
    return g


def run(info, images, prompt, out_name, denoise=1.0, seed=4321):
    g = graph(info, images, prompt, denoise=denoise, seed=seed)
    started = time.time()
    prompt_id = post(COMFY + '/prompt', {'prompt': g, 'client_id': uuid.uuid4().hex})['prompt_id']
    hist = None
    while time.time() - started < 3600:
        h = get(COMFY + '/history/' + prompt_id)
        if prompt_id in h:
            hist = h[prompt_id]
            break
        time.sleep(3)
    print(out_name, (hist.get('status') or {}).get('status_str') if hist else 'timeout',
          round(time.time() - started, 1), flush=True)
    if not hist:
        return None
    for _n, out in (hist.get('outputs') or {}).items():
        for img in out.get('images') or []:
            q = urllib.parse.urlencode({'filename': img['filename'],
                                        'subfolder': img.get('subfolder', ''),
                                        'type': img.get('type', 'output')})
            blob = urllib.request.urlopen(COMFY + '/view?' + q, timeout=120).read()
            path = os.path.join(OUT_DIR, out_name + '.png')
            with open(path, 'wb') as f:
                f.write(blob)
            shutil.copyfile(path, os.path.join(INPUT_DIR, out_name + '.png'))
            return path
    return None


def key_green(path, out_path):
    im = Image.open(path).convert('RGB')
    arr = np.asarray(im).astype(np.int16)
    r, g, b = arr[..., 0], arr[..., 1], arr[..., 2]
    mask = (g > 90) & (g - r > 35) & (g - b > 35)
    alpha = np.where(mask, 0, 255).astype(np.uint8)
    rgba = np.dstack([arr.astype(np.uint8), alpha])
    Image.fromarray(rgba, 'RGBA').save(out_path)
    return out_path


def composite(bg_path, fg_rgba_path, out_path, scale=0.62, cx=0.42, bottom=0.98):
    bg = Image.open(bg_path).convert('RGB')
    fg = Image.open(fg_rgba_path).convert('RGBA')
    fg = fg.crop(fg.getbbox())
    target_h = int(bg.height * scale)
    fg = fg.resize((int(fg.width * target_h / fg.height), target_h), Image.LANCZOS)
    x = int(bg.width * cx - fg.width / 2)
    y = int(bg.height * bottom - fg.height)
    bg.paste(fg, (x, y), fg)
    bg.save(out_path)
    return out_path


def main():
    info = wait_ready()
    # 1) 人物棚拍（绿幕全身）
    hero = (
        'Full-color studio photograph, a full-body standing shot of the teenage Chinese boy from Picture 1, '
        'facing the camera, arms at his sides, in his navy-blue track uniform with white collar stripes, '
        'short messy black hair; shot against a flat chroma green background, even studio softbox light, '
        'sharp focus, no shadow on the background. Full body from head to shoes, centred, alone.'
    )
    run(info, ['sw2_mengchao.png'], hero, 'actor_mengchao_green', seed=8801)
    key_green(os.path.join(OUT_DIR, 'actor_mengchao_green.png'),
              os.path.join(OUT_DIR, 'actor_mengchao_cut.png'))
    # 2) 合成到 S03 的空景机位图
    comp = composite(os.path.join(INPUT_DIR, 'sw2_s03.png'),
                     os.path.join(OUT_DIR, 'actor_mengchao_cut.png'),
                     os.path.join(INPUT_DIR, 'comp_s03.png'), scale=0.72, cx=0.52)
    # 3) 低强度重绘融合（denoise 0.28，背景应基本不动）
    prompt = (
        'Full-color indoor photograph, late afternoon hard sunlight from the windows on the right. Keep the '
        'classroom exactly as Picture 1: same green blackboard on the front wall, same worn wooden desks and '
        'chairs, same dusty yellow walls, same window frames. The boy in the navy track uniform sits at the '
        'last-row desk by the window, seen from behind and slightly above: his shoulder and back snapping up '
        'as he jerks awake, his face lifting out of the crook of his arm, a red sleep crease on his cheek, '
        'eyes unfocused toward the window. About thirty classmates fill the other desks in the room, most of '
        'them slumped asleep over their desks. Natural available light, true skin texture, slight film '
        'grain, real imperfections.'
    )
    run(info, ['comp_s03.png'], prompt, 'route_comp_s03', denoise=0.28, seed=8802)
    # 4) 对比：空景基线 vs 合成低保真 vs 全量重绘（上一轮产物）
    base = np.asarray(Image.open(os.path.join(INPUT_DIR, 'sw2_s03.png')).convert('RGB').resize((W, H))).astype(float)
    for name in ['route_comp_s03.png', 'cr_s03.png']:
        p = os.path.join(OUT_DIR, name)
        if not os.path.exists(p):
            continue
        arr = np.asarray(Image.open(p).convert('RGB').resize((W, H))).astype(float)
        diff = np.abs(arr - base).mean()
        print('background diff vs plate:', name, round(float(diff), 1), flush=True)


if __name__ == '__main__':
    main()
