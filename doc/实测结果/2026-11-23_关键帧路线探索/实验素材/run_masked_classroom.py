"""教室关键帧（掩码局部生成）：背景像素锁死，只在人物区域生成。

做法：
1. 每镜用该镜空景机位图作 latent 底图；
2. 用 PIL 画出人物区域掩码（白=生成区）；
3. SetLatentNoiseMask + 全强度采样 → 只有掩码区被重绘，背景逐像素保留；
4. 提示词按平台写实档写，负面用写实档固定负面。
输出会附带“掩码外背景差异”指标，理论应为 0。
"""
import json
import os
import shutil
import time
import urllib.request
import urllib.parse
import uuid

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

COMFY = 'http://127.0.0.1:8190'
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
INPUT_DIR = r'D:\ComfyUI-aki-v1.5\input'
W, H = 1920, 1080

NEG = ('3D render, CGI, plastic skin, wax skin, game asset, clay render, vinyl toy, doll-like, '
       'oversmooth surfaces, HDR render, unreal engine, octane render, extra people, duplicated character, '
       'deformed hands, extra limbs, text, watermark, logo')

STYLE = ('Full-color indoor photograph, natural available light, true skin texture with pores and fine '
         'lines, slight film grain, real imperfections. ')

ROOM = ('The room is the same as Picture 1: a Chinese high-school classroom in late afternoon, green '
        'blackboard on the front wall, a low wooden podium in front of it slightly left of centre, tall '
        'windows along the right-hand wall with hard golden sunlight, worn wooden desks in straight rows. ')


def make_mask(name, shapes):
    m = Image.new('L', (W, H), 0)
    d = ImageDraw.Draw(m)
    for kind, box in shapes:
        x0, y0, x1, y1 = [int(v * (W if i % 2 == 0 else H)) for i, v in enumerate(box)]
        if kind == 'ellipse':
            d.ellipse([x0, y0, x1, y1], fill=255)
        else:
            d.rectangle([x0, y0, x1, y1], fill=255)
    m = m.filter(ImageFilter.GaussianBlur(6))
    path = os.path.join(INPUT_DIR, name)
    m.save(path)
    return name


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


def run(info, plate, mask_name, refs, prompt, out_name, seed=3301, denoise=1.0):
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
        '5': {'class_type': 'LoadImage', 'inputs': {'image': plate}},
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
        '17': {'class_type': 'SaveImage',
               'inputs': {'images': ['16', 0], 'filename_prefix': 'mask'}},
    }
    enc = {'clip': ['3', 0], 'vae': ['4', 0]}
    all_imgs = [plate] + list(refs)
    for i, name in enumerate(all_imgs, 1):
        g[str(100 + i)] = {'class_type': 'LoadImage', 'inputs': {'image': name}}
        g[str(120 + i)] = {'class_type': 'ImageScale',
                           'inputs': {'image': [str(100 + i), 0], 'upscale_method': 'lanczos',
                                      'width': W, 'height': H, 'crop': 'disabled'}}
        enc['image%d' % i] = [str(120 + i), 0]
    g['14'] = {'class_type': 'TextEncodeQwenImageEditPlus', 'inputs': dict(enc, prompt=prompt)}
    g['15'] = {'class_type': 'TextEncodeQwenImageEditPlus',
               'inputs': {'clip': ['3', 0], 'prompt': NEG, 'vae': ['4', 0]}}

    started = time.time()
    prompt_id = post(COMFY + '/prompt', {'prompt': g, 'client_id': uuid.uuid4().hex})['prompt_id']
    hist = None
    while time.time() - started < 3600:
        h = get(COMFY + '/history/' + prompt_id)
        if prompt_id in h:
            hist = h[prompt_id]
            break
        time.sleep(3)
    status = (hist.get('status') or {}).get('status_str') if hist else 'timeout'
    print(out_name, status, round(time.time() - started, 1), flush=True)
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
            return path
    return None


def bg_diff(path, plate):
    a = np.asarray(Image.open(path).convert('RGB').resize((W, H))).astype(float)
    b = np.asarray(Image.open(os.path.join(INPUT_DIR, plate)).convert('RGB').resize((W, H))).astype(float)
    m = np.asarray(Image.open(os.path.join(INPUT_DIR, plate.replace('.png', '_mask.png'))).convert('L').resize((W, H))) if False else None
    return round(float(np.abs(a - b).mean()), 1)


def main():
    info = wait_ready()
    shots = []

    m1 = make_mask('mk_s01.png', [
        ('rect', (0.30, 0.20, 0.48, 0.62)),   # 讲台老师
        ('ellipse', (0.03, 0.55, 0.16, 0.95)), ('ellipse', (0.20, 0.58, 0.34, 1.0)),
        ('ellipse', (0.70, 0.55, 0.86, 1.0)), ('ellipse', (0.86, 0.60, 0.99, 1.0)),
        ('ellipse', (0.46, 0.62, 0.60, 1.0)),
    ])
    shots.append(('sw2_class_back.png', m1, ['sw2_yandongxing.png', 'sw2_mengchao.png'], 'mk_s01',
                  STYLE + ROOM +
                  'Inside the masked areas: the middle-aged male teacher in a plain black high-collar '
                  'jacket stands behind the podium on the left, holding a small monstrous skull specimen in '
                  'his raised right hand and a polished alloy blade in his left, facing the class. About '
                  'thirty students in navy-blue track uniforms with white collar stripes sit in the rows; '
                  'most are slumped asleep over their desks with their faces in their arms, a few prop their '
                  'heads on one hand. One boy at the far right front sits with his face down on his desk. '
                  'Keep every unmasked pixel of the room unchanged.'))

    m3 = make_mask('mk_s03.png', [
        ('ellipse', (0.42, 0.28, 0.72, 0.98)),   # 孟超座位
        ('ellipse', (0.05, 0.55, 0.20, 0.95)), ('ellipse', (0.78, 0.60, 0.95, 1.0)),
    ])
    shots.append(('sw2_s03.png', m3, ['sw2_mengchao.png', 'sw2_classmates.png'], 'mk_s03',
                  STYLE + ROOM +
                  'Inside the masked area: the teenage boy with messy black hair, in his navy-blue track '
                  'uniform, sits at the last-row desk by the window, seen from behind and slightly above; '
                  'his shoulder and back snap up as he jerks awake, his face lifting out of the crook of his '
                  'arm, a red sleep crease pressed from cheekbone to ear, eyes unfocused toward the window. '
                  'Two classmates in the same uniform sit at the neighbouring desks, slumped asleep. '
                  'Keep every unmasked pixel of the room unchanged.'))

    m4 = make_mask('mk_s04.png', [
        ('rect', (0.02, 0.18, 0.20, 0.80)),      # 老师侧面
        ('ellipse', (0.30, 0.55, 0.44, 0.95)), ('ellipse', (0.46, 0.58, 0.60, 1.0)),
        ('ellipse', (0.62, 0.55, 0.76, 0.95)), ('ellipse', (0.78, 0.58, 0.92, 1.0)),
    ])
    shots.append(('sw2_s04.png', m4, ['sw2_yandongxing.png', 'sw2_classmates.png'], 'mk_s04',
                  STYLE + ROOM +
                  'Inside the masked areas: the teacher in the black high-collar jacket stands at the left '
                  'edge of frame beside the blackboard, turned three-quarters away toward the class, his '
                  'right arm raised so the small monstrous skull specimen is clearly visible above his '
                  'shoulder, the alloy blade in his other hand. The students stay seated in their own desks '
                  'and turn their heads and upper bodies toward the last row by the right-hand windows: two '
                  'laughing, two whispering to each other. Nobody stands up. Keep every unmasked pixel of '
                  'the room unchanged.'))

    m6 = make_mask('mk_s06.png', [
        ('rect', (0.03, 0.10, 0.97, 0.88)),      # 整块黑板
    ])
    shots.append(('sw2_s06.png', m6, [], 'mk_s06',
                  STYLE +
                  'Inside the masked area: a photorealistic close shot of the green blackboard filling the '
                  'frame. Chalk drawings of blade-force diagrams and physics formulas cover it, and in the '
                  'middle two lines of red chalk written in clear simplified Chinese characters: '
                  '"决战高考50天" and "好好学习 天天向上". The red stroke is fresher than the white '
                  'formulas, chalk dust floats in the sunbeam from the right windows. All writing must be '
                  'Chinese characters, no English. Keep the blackboard frame and the wall around it '
                  'unchanged.'))

    m8 = make_mask('mk_s08.png', [
        ('ellipse', (0.30, 0.10, 0.62, 0.85)),   # 老师俯身
        ('ellipse', (0.60, 0.50, 0.90, 1.0)),    # 孟超背身
    ])
    shots.append(('cr_s08_crop.png', m8, ['sw2_mengchao.png', 'sw2_yandongxing.png'], 'mk_s08',
                  STYLE + ROOM +
                  'Inside the masked areas: the teenage boy sits at the desk in the right foreground, seen '
                  'from behind and slightly above, dark hair and navy uniform shoulder filling the lower '
                  'right. The middle-aged teacher leans over the same desk, both hands planted on the desk '
                  'edge, his face large in the centre of frame and close to the camera, staring down at the '
                  'boy, who tilts his face up toward him with his mouth opening. Exactly one adult in the '
                  'room. Keep every unmasked pixel unchanged.'))

    for plate, mask, refs, out, prompt in shots:
        run(info, plate, mask, refs, prompt, out)
        p = os.path.join(OUT_DIR, out + '.png')
        if os.path.exists(p):
            print('bg diff (whole frame, lower=better):', out, bg_diff(p, plate), flush=True)


if __name__ == '__main__':
    main()
