"""真正的正反打测试：镜头翻到对面，背景必须换成空间的另一侧。

地理设定：
  两人面对面站在山脊上。马克面朝山谷（西），朱莉面朝上坡（东）。
  A 镜：相机从朱莉一侧看马克 → 背景是马克身后的上坡树林。
  B 镜：相机翻到马克背后看朱莉 → 背景是朱莉身后的山谷、湖、木屋。
  C 镜：再切回马克 → 背景回到上坡树林，与 A 一致。
同时用 Qwen 多机位 LoRA 单独试一次“相机翻转 180 度”。
"""
import json
import os
import shutil
import time
import urllib.request
import urllib.parse
import uuid

COMFY = 'http://127.0.0.1:8190'
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
INPUT_DIR = r'D:\ComfyUI-aki-v1.5\input'


def get(url, timeout=120):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


def post(url, payload, timeout=120):
    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


def wait_ready(deadline=600):
    start = time.time()
    while start + deadline > time.time():
        try:
            info = get(COMFY + '/object_info', timeout=30)
            if info:
                return info
        except Exception:
            pass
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


def build(info, images, prompt, lora_kind='nextscene', seed=20261124, steps=4):
    unet = pick(info, 'UnetLoaderGGUF', 'unet_name', 'Qwen-Image-Edit-2509-Q4_K_M')
    light = pick(info, 'LoraLoaderModelOnly', 'lora_name', 'Lightning-4steps')
    if lora_kind == 'angles':
        extra = pick(info, 'LoraLoaderModelOnly', 'lora_name', 'Multiple-angles')
        weight = 1.0
    else:
        extra = pick(info, 'LoraLoaderModelOnly', 'lora_name', 'next-scene_lora_v1')
        weight = 1.0
    clip = pick(info, 'CLIPLoader', 'clip_name', 'qwen_2.5_vl_7b_fp8_scaled')
    vae = pick(info, 'VAELoader', 'vae_name', 'qwen_image_vae')
    g = {
        '1': {'class_type': 'UnetLoaderGGUF', 'inputs': {'unet_name': unet}},
        '2': {'class_type': 'LoraLoaderModelOnly',
              'inputs': {'model': ['1', 0], 'lora_name': light, 'strength_model': 1.0}},
        '3': {'class_type': 'LoraLoaderModelOnly',
              'inputs': {'model': ['2', 0], 'lora_name': extra, 'strength_model': weight}},
        '4': {'class_type': 'CLIPLoader',
              'inputs': {'clip_name': clip, 'type': 'qwen_image', 'device': 'default'}},
        '5': {'class_type': 'VAELoader', 'inputs': {'vae_name': vae}},
        '9': {'class_type': 'CFGNorm', 'inputs': {'model': ['3', 0], 'strength': 1.0, 'pre_cfg': False}},
        '10': {'class_type': 'ModelSamplingAuraFlow', 'inputs': {'model': ['9', 0], 'shift': 3.0}},
        '13': {'class_type': 'KSampler',
               'inputs': {'model': ['10', 0], 'seed': seed, 'steps': steps, 'cfg': 1.0,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['11', 0], 'negative': ['12', 0],
                          'latent_image': ['8', 0], 'denoise': 1.0}},
        '14': {'class_type': 'VAEDecode', 'inputs': {'samples': ['13', 0], 'vae': ['5', 0]}},
        '15': {'class_type': 'SaveImage',
               'inputs': {'images': ['14', 0], 'filename_prefix': 'reverse'}},
    }
    enc = {'clip': ['4', 0], 'vae': ['5', 0]}
    for i, name in enumerate(images, 1):
        g[str(100 + i)] = {'class_type': 'LoadImage', 'inputs': {'image': name}}
        g[str(120 + i)] = {'class_type': 'FluxKontextImageScale', 'inputs': {'image': [str(100 + i), 0]}}
        enc['image%d' % i] = [str(120 + i), 0]
    g['6'] = {'class_type': 'LoadImage', 'inputs': {'image': images[0]}}
    g['7'] = {'class_type': 'FluxKontextImageScale', 'inputs': {'image': ['6', 0]}}
    g['8'] = {'class_type': 'VAEEncode', 'inputs': {'pixels': ['7', 0], 'vae': ['5', 0]}}
    g['11'] = {'class_type': 'TextEncodeQwenImageEditPlus', 'inputs': dict(enc, prompt=prompt)}
    g['12'] = {'class_type': 'TextEncodeQwenImageEditPlus', 'inputs': dict(enc, prompt='')}
    return g


def run(info, images, prompt, out_name, **kw):
    graph = build(info, images, prompt, **kw)
    prompt_id = post(COMFY + '/prompt', {'prompt': graph, 'client_id': uuid.uuid4().hex})['prompt_id']
    start = time.time()
    hist = None
    while time.time() - start < 3600:
        h = get(COMFY + '/history/' + prompt_id)
        if prompt_id in h:
            hist = h[prompt_id]
            break
        time.sleep(4)
    status = (hist.get('status') or {}).get('status_str') if hist else 'timeout'
    print(out_name, status, flush=True)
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


A = (
    'On a hilltop at soft September afternoon light, a medium close-up of the 44-year-old man in a brown '
    'tweed three-piece suit, facing the camera, a lit pipe in one hand, the blonde woman of Picture 3 seen '
    'only as a shoulder and white lace sleeve at the extreme right edge of the frame, out of focus. '
    'IMPORTANT: behind the man the ground rises uphill and the background is the upper slope covered with '
    'autumn trees and dry grass; the valley, the lake and the wooden cabin must NOT be visible in this shot. '
    'Same afternoon light. Exactly one man fully visible. Photorealistic live-action film frame, 16:9.'
)

B = (
    'next scene, the camera is now on the opposite side: it stands behind the man and looks toward the woman, '
    'so her face is fully readable and the back of his head and shoulder are in the near foreground on the '
    'left. IMPORTANT: the background behind the woman must now be the downhill side — the autumn valley, the '
    'lake and the wooden cabin far below; the upper tree slope from the previous shot must NOT be the '
    'background of this shot. She looks back at him. Same hilltop, same afternoon light. Exactly two people. '
    'Photorealistic live-action film frame, 16:9.'
)

C = (
    'next scene, cut back to the opposite side again: medium close-up of the man facing the camera, the '
    'woman only as a shoulder at the right edge out of focus. IMPORTANT: the background is again the uphill '
    'autumn tree slope behind him, NOT the valley. Same face, same brown tweed suit, same lit pipe, same '
    'afternoon light. Exactly one man fully visible. Photorealistic live-action film frame, 16:9.'
)

ANGLE = (
    'Same scene, same two people on the hilltop, but the camera has moved 180 degrees around them: now it '
    'looks from behind the man toward the woman, the valley and the lake visible behind her, the upper tree '
    'slope behind the man no longer in view. Keep both identities, wardrobe, the hilltop and the light '
    'consistent. Exactly two people. Photorealistic live-action film frame, 16:9.'
)


def main():
    info = wait_ready()
    shutil.copyfile(os.path.join(OUT_DIR, 'story_s13_start.png'), os.path.join(INPUT_DIR, 'rev_A_prev.png'))
    a = run(info, ['rev_A_prev.png'], A, 'reverse_A_mark_uphill')
    print('A ->', a, flush=True)
    if a:
        b = run(info, ['reverse_A_mark_uphill.png'], B, 'reverse_B_julie_valley')
        print('B ->', b, flush=True)
        if b:
            run(info, ['reverse_B_julie_valley.png'], C, 'reverse_C_mark_uphill_again')
    if a:
        run(info, ['reverse_A_mark_uphill.png'], ANGLE, 'reverse_angles_lora', lora_kind='angles')


if __name__ == '__main__':
    main()
