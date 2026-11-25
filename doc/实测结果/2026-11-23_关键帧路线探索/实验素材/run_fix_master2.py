"""修母版（第二轮，先定位再动手）：

1. 自动检测黑板区域（上半幅最暗的大块）；
2. 老师区域用掩码重绘（只有老师会被重画，房间不动），提示词写清一手举标本一手持刀、正对全班；
3. 重绘完成后，再用真实中文字体把标语写进检测到的黑板上（不对文字区做重绘，避免被模型写坏）。
"""
import json
import os
import shutil
import time
import urllib.request
import urllib.parse
import uuid

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

COMFY = 'http://127.0.0.1:8190'
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
INPUT_DIR = r'D:\ComfyUI-aki-v1.5\input'
W, H = 1920, 1080
FONTS = [r'C:\Windows\Fonts\msyhbd.ttc', r'C:\Windows\Fonts\msyh.ttc', r'C:\Windows\Fonts\simhei.ttf']


def font(size):
    for p in FONTS:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    raise SystemExit('没有中文字体')


def find_board(img):
    arr = np.asarray(img.convert('L')).astype(float)
    dark = arr < 62
    dark[int(H * 0.62):, :] = False           # 只看上半幅
    ys, xs = np.where(dark)
    if len(xs) < 500:
        raise SystemExit('没检测到黑板')
    l, r = int(np.percentile(xs, 1)), int(np.percentile(xs, 99))
    t, b = int(np.percentile(ys, 1)), int(np.percentile(ys, 99))
    return (l, t, r, b)


def render_board(img, box):
    l, t, r, b = box
    bw, bh = r - l, b - t
    layer = Image.new('RGBA', (bw, bh), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    red = (170, 38, 42, 235)
    white = (226, 226, 218, 200)
    f1 = font(max(12, int(bh * 0.20)))
    f2 = font(max(10, int(bh * 0.125)))
    s1, s2 = '决战高考50天！', '好好学习 天天向上 扬我球威 称雄异界！'
    w1 = sum(f1.getlength(c) for c in s1)
    w2 = sum(f2.getlength(c) for c in s2)
    d.text(((bw - w1) / 2, bh * 0.10), s1, font=f1, fill=red)
    d.text(((bw - w2) / 2, bh * 0.34), s2, font=f2, fill=red)
    fp = font(max(9, int(bh * 0.065)))
    rows = ['F·L = M    τ = r × F    v = s / t',
            'P = F / A    E = ½mv²    η = W / Q',
            'sinθ = h / L    cosθ = d / L    tanθ = h / d',
            '∫F dt = Δp    ΔxΔp ≥ ħ/2    F = kΔx',
            'HB = 650    ρ = m / V    σ = F / S']
    for i, row in enumerate(rows):
        d.text((bw * 0.03, bh * (0.52 + i * 0.092)), row, font=fp, fill=white)
        d.text((bw * 0.58, bh * (0.52 + i * 0.092)), row[:12], font=fp, fill=(216, 216, 208, 180))
    layer = layer.filter(ImageFilter.GaussianBlur(0.5))
    arr = np.asarray(layer).astype(np.int16)
    arr[..., :3] = np.clip(arr[..., :3] + np.random.normal(0, 9, arr.shape[:2])[..., None], 0, 255)
    layer = Image.fromarray(arr.astype(np.uint8), 'RGBA')
    out = img.convert('RGBA')
    out.alpha_composite(layer, (l, t))
    return out.convert('RGB')


def teacher_mask(box):
    """老师掩码：覆盖画面里现有老师与要重画的区域。"""
    l, t, r, b = box
    m = Image.new('L', (W, H), 0)
    d = ImageDraw.Draw(m)
    d.rectangle([l, t, r, b], fill=255)
    m = m.filter(ImageFilter.GaussianBlur(10))
    p = os.path.join(INPUT_DIR, 'mk_teacher_mask.png')
    m.save(p)
    return 'mk_teacher_mask.png'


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


NEG = ('3D render, CGI, plastic skin, wax skin, game asset, clay render, vinyl toy, doll-like, '
       'oversmooth surfaces, HDR render, unreal engine, octane render, extra people, duplicated character, '
       'deformed hands, extra limbs, watermark, logo')


def refine(info, image_name, mask_name, prompt, out_name, denoise=0.85, seed=6601):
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
        '5': {'class_type': 'LoadImage', 'inputs': {'image': image_name}},
        '6': {'class_type': 'ImageScale',
              'inputs': {'image': ['5', 0], 'upscale_method': 'lanczos',
                         'width': W, 'height': H, 'crop': 'disabled'}},
        '7': {'class_type': 'VAEEncode', 'inputs': {'pixels': ['6', 0], 'vae': ['4', 0]}},
        '8': {'class_type': 'LoadImage', 'inputs': {'image': mask_name}},
        '9': {'class_type': 'ImageToMask', 'inputs': {'image': ['8', 0], 'channel': 'red'}},
        '10': {'class_type': 'SetLatentNoiseMask', 'inputs': {'samples': ['7', 0], 'mask': ['9', 0]}},
        '11': {'class_type': 'CFGNorm', 'inputs': {'model': ['2', 0], 'strength': 1.0, 'pre_cfg': False}},
        '12': {'class_type': 'ModelSamplingAuraFlow', 'inputs': {'model': ['11', 0], 'shift': 3.0}},
        '13': {'class_type': 'KSampler',
               'inputs': {'model': ['12', 0], 'seed': seed, 'steps': 4, 'cfg': 1.0,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['14', 0], 'negative': ['15', 0],
                          'latent_image': ['10', 0], 'denoise': denoise}},
        '16': {'class_type': 'VAEDecode', 'inputs': {'samples': ['13', 0], 'vae': ['4', 0]}},
        '17': {'class_type': 'SaveImage', 'inputs': {'images': ['16', 0], 'filename_prefix': 'fx'}},
    }
    enc = {'clip': ['3', 0], 'vae': ['4', 0], 'image1': ['6', 0]}
    g['14'] = {'class_type': 'TextEncodeQwenImageEditPlus', 'inputs': dict(enc, prompt=prompt)}
    g['15'] = {'class_type': 'TextEncodeQwenImageEditPlus',
               'inputs': {'clip': ['3', 0], 'prompt': NEG, 'vae': ['4', 0]}}
    started = time.time()
    pid = post(COMFY + '/prompt', {'prompt': g, 'client_id': uuid.uuid4().hex})['prompt_id']
    hist = None
    while time.time() - started < 3600:
        h = get(COMFY + '/history/' + pid)
        if pid in h:
            hist = h[pid]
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


def main():
    info = wait_ready()
    base = Image.open(os.path.join(OUT_DIR, 'single_master_0.png')).convert('RGB')
    box = (int(W*0.215), int(H*0.165), int(W*0.665), int(H*0.345))
    print('board box', box, flush=True)
    l, t, r, b = box
    # 老师区域：讲台左侧一带
    tbox = (max(0, int(l - 10)), int(b - H * 0.34), int(l + W * 0.14), int(b + H * 0.30))
    tbox = (max(0, tbox[0]), max(0, tbox[1]), min(W, tbox[2]), min(H, tbox[3]))
    print('teacher box', tbox, flush=True)
    teacher_mask(tbox)
    prompt = (
        'Full-color indoor photograph. Only the masked area changes. Inside the mask: the middle-aged male '
        'teacher stands on the floor behind the low wooden podium, his body turned to face the whole class, '
        'his right arm raised holding a small monstrous skull specimen up beside his face, his left hand '
        'holding a polished alloy blade at chest height, his eyes sweeping over the class. He is the only '
        'adult in the room; no second teacher, no duplicated person. The classroom, blackboard, desks, '
        'windows, light and every student stay exactly as outside the mask. Natural available light, true '
        'skin texture, slight film grain.'
    )
    out = refine(info, 'single_master_0.png', 'mk_teacher_mask.png', prompt, 'fx_teacher', denoise=0.9)
    if not out:
        return
    fixed = Image.open(out).convert('RGB')
    fixed = render_board(fixed, box)
    p = os.path.join(OUT_DIR, 'master_fix3.png')
    fixed.save(p)
    shutil.copyfile(p, os.path.join(INPUT_DIR, 'master_fix3.png'))
    print('saved', p, flush=True)


if __name__ == '__main__':
    main()
