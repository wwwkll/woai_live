"""路线验证（第二轮）：rembg 抠像 + 固定背景合成 + 低强度重绘。

用 S01 的空景机位图作背景，把老师与孟超分别棚拍、抠像、按透视放置，再低强度融合。
目标：背景像素基本不动（与空景图的平均差异尽量小），人物光影融进场景。
"""
import json
import os
import shutil
import time
import urllib.request
import urllib.parse
import uuid

import os as _os
_os.environ.setdefault('U2NET_HOME', r'C:\models\rembg')
import numpy as np
from PIL import Image, ImageFilter
from rembg import remove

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


def run(info, images, prompt, out_name, denoise=1.0, seed=4321):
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
               'inputs': {'model': ['10', 0], 'seed': seed, 'steps': 4, 'cfg': 1.0,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['11', 0], 'negative': ['13', 0],
                          'latent_image': ['8', 0], 'denoise': denoise}},
        '14': {'class_type': 'VAEDecode', 'inputs': {'samples': ['12', 0], 'vae': ['4', 0]}},
        '15': {'class_type': 'SaveImage',
               'inputs': {'images': ['14', 0], 'filename_prefix': 'comp2'}},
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


def matte(path, out_path):
    im = Image.open(path).convert('RGBA')
    cut = remove(im)
    cut.save(out_path)
    return out_path


def place(bg, fg_path, scale, cx, bottom, shadow=True):
    fg = Image.open(fg_path).convert('RGBA')
    fg = fg.crop(fg.getbbox())
    th = int(bg.height * scale)
    fg = fg.resize((max(1, int(fg.width * th / fg.height)), th), Image.LANCZOS)
    x = int(bg.width * cx - fg.width / 2)
    y = int(bg.height * bottom - fg.height)
    out = bg.convert('RGBA')
    if shadow:
        sh = Image.new('RGBA', fg.size, (0, 0, 0, 0))
        alpha = fg.split()[-1].filter(ImageFilter.GaussianBlur(12)).point(lambda v: int(v * 0.45))
        sh.putalpha(alpha)
        out.alpha_composite(sh, (x + 8, y + 10))
    out.alpha_composite(fg, (x, y))
    return out


def main():
    info = wait_ready()
    teacher = (
        'Full-color studio photograph, a full-body standing shot of the middle-aged Chinese teacher from '
        'Picture 1, facing the camera three-quarters, in his plain black high-collar jacket and dark trousers, '
        'holding a small monstrous skull specimen in his right hand raised to chest height and a polished '
        'alloy blade in his left hand; flat light grey studio background, even softbox light, sharp focus, '
        'full body head to shoes, centred, alone.'
    )
    run(info, ['sw2_yandongxing.png'], teacher, 'actor_teacher_studio', seed=8811)
    matte(os.path.join(OUT_DIR, 'actor_teacher_studio.png'), os.path.join(OUT_DIR, 'actor_teacher_cut.png'))
    pupil = (
        'Full-color studio photograph, a full-body standing shot of the teenage Chinese boy from Picture 1, '
        'facing the camera, in his navy-blue track uniform with white collar stripes, short messy black hair, '
        'a red sleep crease on one cheek; flat light grey studio background, even softbox light, sharp focus, '
        'full body head to shoes, centred, alone.'
    )
    run(info, ['sw2_mengchao.png'], pupil, 'actor_pupil_studio', seed=8812)
    matte(os.path.join(OUT_DIR, 'actor_pupil_studio.png'), os.path.join(OUT_DIR, 'actor_pupil_cut.png'))

    bg = Image.open(os.path.join(INPUT_DIR, 'sw2_s01.png')).convert('RGBA').resize((W, H), Image.LANCZOS)
    comp = place(bg, os.path.join(OUT_DIR, 'actor_teacher_cut.png'), 0.55, 0.53, 0.52)
    comp = place(comp, os.path.join(OUT_DIR, 'actor_pupil_cut.png'), 0.30, 0.16, 0.92)
    comp = place(comp, os.path.join(OUT_DIR, 'actor_pupil_cut.png'), 0.34, 0.86, 0.95)
    comp_path = os.path.join(INPUT_DIR, 'comp_s01.png')
    comp.convert('RGB').save(comp_path)

    prompt = (
        'Full-color indoor photograph, late afternoon hard sunlight from the windows on the right, the room '
        'smells of chalk dust. Keep the classroom exactly as Picture 1: same green blackboard on the left '
        'wall, same green door at the back, same worn wooden desks in rows, same dusty yellow walls, same '
        'window frames and light patches on the floor. The students sit in the desks, most of them slumped '
        'asleep over their desks; the teacher stands behind the podium holding the skull specimen and the '
        'blade. Natural available light, true skin texture, slight film grain, real imperfections.'
    )
    run(info, ['comp_s01.png'], prompt, 'route2_comp_s01', denoise=0.22, seed=8813)

    base = np.asarray(Image.open(os.path.join(INPUT_DIR, 'sw2_s01.png')).convert('RGB').resize((W, H))).astype(float)
    for name in ['route2_comp_s01.png', 'cr_s01.png']:
        p = os.path.join(OUT_DIR, name)
        if os.path.exists(p):
            arr = np.asarray(Image.open(p).convert('RGB').resize((W, H))).astype(float)
            print('background diff vs plate:', name, round(float(np.abs(arr - base).mean()), 1), flush=True)


if __name__ == '__main__':
    main()
