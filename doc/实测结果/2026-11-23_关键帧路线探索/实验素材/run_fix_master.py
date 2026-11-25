"""修教室母版的两处硬伤：老师姿态/持物用抠像合成，黑板标语用真实中文字体排版。

1. 老师：用棚拍抠像（一手举颅骨标本、一手持合金战刀）合成到讲台后，带接触阴影；
2. 黑板：用本机中文字体渲染两行标语与公式行列，按黑板透视贴上去，做粉笔质感；
3. 合成后只对这两个区域做低强度重绘融合，房间其余像素不动。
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

FONT_CANDIDATES = [r'C:\Windows\Fonts\msyh.ttc', r'C:\Windows\Fonts\msyhbd.ttc',
                   r'C:\Windows\Fonts\simhei.ttf', r'C:\Windows\Fonts\simsun.ttc']


def font(size):
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    raise SystemExit('没有可用中文字体')


def chalk_text(draw, pos, text, fnt, color=(238, 238, 232), jitter=1.2):
    x, y = pos
    for ch in text:
        if ch == ' ':
            x += fnt.size * 0.45
            continue
        draw.text((x + np.random.uniform(-jitter, jitter), y + np.random.uniform(-jitter, jitter)),
                  ch, font=fnt, fill=color)
        x += fnt.getlength(ch)


def compose_teacher(base):
    cut = Image.open(os.path.join(OUT_DIR, 'actor_teacher_cut.png')).convert('RGBA')
    cut = cut.crop(cut.getbbox())
    target_h = int(base.height * 0.40)
    cut = cut.resize((int(cut.width * target_h / cut.height), target_h), Image.LANCZOS)
    cx, bottom = int(base.width * 0.205), int(base.height * 0.615)
    x = cx - cut.width // 2
    y = bottom - cut.height
    out = base.convert('RGBA')
    sh = Image.new('RGBA', cut.size, (0, 0, 0, 0))
    alpha = cut.split()[-1].filter(ImageFilter.GaussianBlur(14)).point(lambda v: int(v * 0.5))
    sh.putalpha(alpha)
    out.alpha_composite(sh, (x + 6, y + 8))
    out.alpha_composite(cut, (x, y))
    return out.convert('RGB')


def paint_board(base):
    """在黑板区域用真实中文字体写字，再做粉笔质感与透视贴合。"""
    im = base.copy()
    # 黑板区域（按母版目测，1920x1080）
    box = (int(W * 0.10), int(H * 0.115), int(W * 0.72), int(H * 0.375))
    bw, bh = box[2] - box[0], box[3] - box[1]
    layer = Image.new('RGBA', (bw, bh), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    red = (176, 40, 44, 225)
    white = (232, 232, 226, 210)
    # 两行红标语
    f1 = font(int(bh * 0.20))
    f2 = font(int(bh * 0.13))
    slogan1 = '决战高考50天！'
    slogan2 = '好好学习 天天向上 扬我球威 称雄异界！'
    w1 = sum(f1.getlength(c) for c in slogan1)
    w2 = sum(f2.getlength(c) for c in slogan2)
    chalk_text(d, ((bw - w1) / 2, bh * 0.10), slogan1, f1, red)
    chalk_text(d, ((bw - w2) / 2, bh * 0.34), slogan2, f2, red)
    # 公式行列（用等宽符号模拟板书，不写伪汉字）
    fp = font(int(bh * 0.075))
    rows = [
        'F·L = M   τ = r × F   v = s / t',
        'P = F / A   E = ½mv²   η = W / Q',
        'sinθ = h / L   cosθ = d / L   tanθ = h / d',
        '∫F dt = Δp   ΔxΔp ≥ ħ/2   F = kΔx',
        'HB = 650   ρ = m / V   σ = F / S',
    ]
    for i, row in enumerate(rows):
        y = bh * 0.52 + i * bh * 0.095
        chalk_text(d, (bw * 0.04, y), row, fp, white, jitter=1.6)
        chalk_text(d, (bw * 0.60, y), row[:10], fp, (whites := (226, 226, 220, 190)), jitter=1.6)
    layer = layer.filter(ImageFilter.GaussianBlur(0.6))
    arr = np.asarray(layer).astype(np.int16)
    noise = np.random.normal(0, 10, arr.shape[:2])[..., None]
    arr[..., :3] = np.clip(arr[..., :3] + noise, 0, 255)
    layer = Image.fromarray(arr.astype(np.uint8), 'RGBA')
    im.paste(layer, (box[0], box[1]), layer)
    return im


def make_blend_mask():
    m = Image.new('L', (W, H), 0)
    d = ImageDraw.Draw(m)
    d.rectangle([int(W * 0.07), int(H * 0.10), int(W * 0.74), int(H * 0.40)], fill=255)  # 黑板
    d.ellipse([int(W * 0.13), int(H * 0.24), int(W * 0.30), int(H * 0.63)], fill=255)   # 老师
    m = m.filter(ImageFilter.GaussianBlur(8))
    p = os.path.join(INPUT_DIR, 'mk_fix_mask.png')
    m.save(p)
    return 'mk_fix_mask.png'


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


def refine(info, image_name, prompt, out_name, denoise=0.3, seed=5501):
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
        '8': {'class_type': 'LoadImage', 'inputs': {'image': 'mk_fix_mask.png'}},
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
        '17': {'class_type': 'SaveImage', 'inputs': {'images': ['16', 0], 'filename_prefix': 'fix'}},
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
    base = Image.open(os.path.join(OUT_DIR, 'single_master_0.png')).convert('RGB')
    np.random.seed(7)
    comp = compose_teacher(base)
    comp = paint_board(comp)
    comp_path = os.path.join(OUT_DIR, 'master_fixed.png')
    comp.save(comp_path)
    shutil.copyfile(comp_path, os.path.join(INPUT_DIR, 'master_fixed.png'))
    info = wait_ready()
    make_blend_mask()
    prompt = (
        'Full-color indoor photograph, late afternoon hard sunlight from the tall windows on the right-hand '
        'wall. Keep the classroom exactly as the picture: same green blackboard on the front wall, same low '
        'wooden podium in front of it slightly left of centre, same worn wooden desks in straight rows, '
        'same dusty yellow walls, same window frames. At the podium the middle-aged teacher in the black '
        'high-collar jacket stands facing the whole class, his right hand raised holding a small monstrous '
        'skull specimen, his left hand holding a polished alloy blade. The blackboard is covered with chalk '
        'formulas and two lines of red chalk written in clear simplified Chinese characters. The students '
        'stay seated at their own desks with their bodies facing the podium, most of them asleep with their '
        'faces in their folded arms. Natural available light, true skin texture, slight film grain.'
    )
    out = refine(info, 'master_fixed.png', prompt, 'master_fixed_v2', denoise=0.28)
    print('fixed ->', out, flush=True)


if __name__ == '__main__':
    main()
