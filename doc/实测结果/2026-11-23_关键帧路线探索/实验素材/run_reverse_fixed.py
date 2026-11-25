"""修正版正反打：每一侧都从同一张场景母版独立生成，显式写方向与背景。

地理：两人面对面站在山脊。马克面朝山谷（西），朱莉面朝上坡（东）。
  A 机位：西侧向东拍马克 → 背景是上坡树林（东侧）。
  B 机位：东侧越过朱莉右肩向西拍朱莉 → 背景是山谷、湖、木屋（西侧）。
  跨切不链式：A、B 都从场景母版 + 各自定妆独立出图，再各重复一次看稳定性。
另测多机位 LoRA：从 A 图直接要求绕到背面拍朱莉。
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


def build(info, images, prompt, lora_kind='nextscene', seed=777001, steps=4):
    unet = pick(info, 'UnetLoaderGGUF', 'unet_name', 'Qwen-Image-Edit-2509-Q4_K_M')
    light = pick(info, 'LoraLoaderModelOnly', 'lora_name', 'Lightning-4steps')
    extra = pick(info, 'LoraLoaderModelOnly', 'lora_name',
                 'Multiple-angles' if lora_kind == 'angles' else 'next-scene_lora_v1')
    clip = pick(info, 'CLIPLoader', 'clip_name', 'qwen_2.5_vl_7b_fp8_scaled')
    vae = pick(info, 'VAELoader', 'vae_name', 'qwen_image_vae')
    g = {
        '1': {'class_type': 'UnetLoaderGGUF', 'inputs': {'unet_name': unet}},
        '2': {'class_type': 'LoraLoaderModelOnly',
              'inputs': {'model': ['1', 0], 'lora_name': light, 'strength_model': 1.0}},
        '3': {'class_type': 'LoraLoaderModelOnly',
              'inputs': {'model': ['2', 0], 'lora_name': extra, 'strength_model': 1.0}},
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
               'inputs': {'images': ['14', 0], 'filename_prefix': 'fix'}},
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


SHOT_A = (
    'Build a film shot on a hilltop ridge in soft September afternoon light. The camera is on the west side '
    'looking east. Medium close-up of the 44-year-old man in a brown tweed three-piece suit, facing the '
    'camera, a lit pipe in his right hand, calm expression, looking slightly off to the right of the lens. '
    'At the extreme right edge only the shoulder and white lace sleeve of the blonde young woman appear, out '
    'of focus, closer to the camera. BEHIND THE MAN THE GROUND RISES EASTWARD: uphill dry grass and a dense '
    'band of autumn trees fill the background behind him. The valley, the lake and the wooden cabin are on '
    'the opposite side of the ridge and must not be visible here. Exactly one man fully visible. '
    'Photorealistic live-action film still, 16:9.'
)

SHOT_B = (
    'Build the reverse shot of the same hilltop scene, same afternoon light. The camera has jumped to the '
    'east side and looks west, over the right shoulder of the man in the brown tweed suit: his shoulder and '
    'the back of his head are a soft dark shape in the left foreground. The young woman with long wavy '
    'blonde hair and the white lace dress faces the camera in a medium shot, looking back at him, her hands '
    'loosely folded in front. BEHIND HER IS THE DOWNHILL SIDE: the autumn valley, the lake and the wooden '
    'cabin far below, hazy in the afternoon light. The uphill tree slope must not be the background of this '
    'shot. Exactly two people in frame. Photorealistic live-action film still, 16:9.'
)

SHOT_ANGLES = (
    'Move the camera 180 degrees around the two people: now stand behind the man and look toward the woman, '
    'so her face is fully readable in a medium shot, the valley and the lake behind her, the man only as a '
    'dark shoulder in the near left foreground. Keep both identities, the brown tweed suit, the white lace '
    'dress and the afternoon light unchanged. Exactly two people. Photorealistic live-action film still, 16:9.'
)


def main():
    info = wait_ready()
    a1 = run(info, ['eks_scene_hill.png', 'eks_char_mark.png', 'eks_char_julie.png'], SHOT_A, 'fix_A_mark')
    print('A ->', a1, flush=True)
    run(info, ['eks_scene_hill.png', 'eks_char_mark.png', 'eks_char_julie.png'], SHOT_B, 'fix_B_julie')
    run(info, ['eks_scene_hill.png', 'eks_char_mark.png', 'eks_char_julie.png'], SHOT_A, 'fix_A2_mark', seed=777002)
    if a1:
        run(info, ['fix_A_mark.png'], SHOT_ANGLES, 'fix_angles_from_A', lora_kind='angles')


if __name__ == '__main__':
    main()
