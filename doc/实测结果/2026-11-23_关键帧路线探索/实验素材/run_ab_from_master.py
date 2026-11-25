"""用“原场景母版（城市方向）”和“反向背景（上坡方向）”做一组真正的正反打。

A：原场景母版 + 马克定妆 → 马克朝镜，背景有城市、村庄、湖、木屋。
B：反向上坡背景 + 朱莉定妆 → 朱莉朝镜，背景只有草坡和秋林，没有城市和湖。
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


def run(info, images, prompt, out_name, seed=606060, steps=4):
    unet = pick(info, 'UnetLoaderGGUF', 'unet_name', 'Qwen-Image-Edit-2509-Q4_K_M')
    light = pick(info, 'LoraLoaderModelOnly', 'lora_name', 'Lightning-4steps')
    ns = pick(info, 'LoraLoaderModelOnly', 'lora_name', 'next-scene_lora_v1')
    clip = pick(info, 'CLIPLoader', 'clip_name', 'qwen_2.5_vl_7b_fp8_scaled')
    vae = pick(info, 'VAELoader', 'vae_name', 'qwen_image_vae')
    g = {
        '1': {'class_type': 'UnetLoaderGGUF', 'inputs': {'unet_name': unet}},
        '2': {'class_type': 'LoraLoaderModelOnly',
              'inputs': {'model': ['1', 0], 'lora_name': light, 'strength_model': 1.0}},
        '3': {'class_type': 'LoraLoaderModelOnly',
              'inputs': {'model': ['2', 0], 'lora_name': ns, 'strength_model': 1.0}},
        '4': {'class_type': 'CLIPLoader',
              'inputs': {'clip_name': clip, 'type': 'qwen_image', 'device': 'default'}},
        '5': {'class_type': 'VAELoader', 'inputs': {'vae_name': vae}},
        '6': {'class_type': 'LoadImage', 'inputs': {'image': images[0]}},
        '7': {'class_type': 'FluxKontextImageScale', 'inputs': {'image': ['6', 0]}},
        '8': {'class_type': 'VAEEncode', 'inputs': {'pixels': ['7', 0], 'vae': ['5', 0]}},
        '9': {'class_type': 'CFGNorm', 'inputs': {'model': ['3', 0], 'strength': 1.0, 'pre_cfg': False}},
        '10': {'class_type': 'ModelSamplingAuraFlow', 'inputs': {'model': ['9', 0], 'shift': 3.0}},
        '13': {'class_type': 'KSampler',
               'inputs': {'model': ['10', 0], 'seed': seed, 'steps': steps, 'cfg': 1.0,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['11', 0], 'negative': ['12', 0],
                          'latent_image': ['8', 0], 'denoise': 1.0}},
        '14': {'class_type': 'VAEDecode', 'inputs': {'samples': ['13', 0], 'vae': ['5', 0]}},
        '15': {'class_type': 'SaveImage',
               'inputs': {'images': ['14', 0], 'filename_prefix': 'ab_master'}},
    }
    enc = {'clip': ['4', 0], 'vae': ['5', 0]}
    for i, name in enumerate(images, 1):
        g[str(100 + i)] = {'class_type': 'LoadImage', 'inputs': {'image': name}}
        g[str(120 + i)] = {'class_type': 'FluxKontextImageScale', 'inputs': {'image': [str(100 + i), 0]}}
        enc['image%d' % i] = [str(120 + i), 0]
    g['11'] = {'class_type': 'TextEncodeQwenImageEditPlus', 'inputs': dict(enc, prompt=prompt)}
    g['12'] = {'class_type': 'TextEncodeQwenImageEditPlus', 'inputs': dict(enc, prompt='')}
    prompt_id = post(COMFY + '/prompt', {'prompt': g, 'client_id': uuid.uuid4().hex})['prompt_id']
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
            return path
    return None


A = (
    'Picture 1 is the empty hilltop backdrop: golden grass foreground, autumn forest and a small village in '
    'the valley, a lake with a wooden cabin, and far away below the mountains a hazy future city skyline, '
    'soft afternoon light. Picture 2 is the character sheet of a 44-year-old man in a brown tweed three-piece '
    'suit. Place him into Picture 1 as a medium close-up facing the camera, holding a lit pipe in his right '
    'hand, calm expression. Keep every part of Picture 1 background unchanged: the village, the lake, the '
    'cabin and the distant city skyline stay exactly where they are. Exactly one person in frame. '
    'Photorealistic live-action film still, 16:9.'
)

B = (
    'Picture 1 is the empty uphill backdrop: dry golden grass rising toward a band of autumn forest, soft '
    'afternoon light, no buildings. Picture 2 is the character sheet of a young blonde woman. Place her into '
    'Picture 1 as a medium shot facing the camera, wearing the white lace dress from the sheet, hands '
    'loosely folded in front, looking back at someone just out of frame at the left edge; only the dark '
    'shoulder of a man in a brown jacket appears at the extreme left, out of focus. Keep the uphill grass '
    'and autumn forest of Picture 1 unchanged, no city, no lake. Exactly two people in frame. '
    'Photorealistic live-action film still, 16:9.'
)


def main():
    info = wait_ready()
    shutil.copyfile(os.path.join(INPUT_DIR, 'eks_scene_hill.png'), os.path.join(INPUT_DIR, 'ab_plate_city.png'))
    shutil.copyfile(os.path.join(OUT_DIR, 'plate_reverse_uphill.png'),
                    os.path.join(INPUT_DIR, 'ab_plate_uphill.png'))
    run(info, ['ab_plate_city.png', 'eks_char_mark.png'], A, 'ab_A_mark_city')
    run(info, ['ab_plate_uphill.png', 'eks_char_julie.png'], B, 'ab_B_julie_uphill')


if __name__ == '__main__':
    main()

