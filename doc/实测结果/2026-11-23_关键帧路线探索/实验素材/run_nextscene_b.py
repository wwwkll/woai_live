"""Qwen-Image-Edit-2509 + NextScene LoRA 链式关键帧测试（修正版）。

按官方模板补齐 ModelSamplingAuraFlow / CFGNorm / FluxKontextImageScale / VAEEncode，
并使用 4 步 Lightning LoRA 加速：
  next1 = 过肩中景（接第一镜）
  next2 = 女主近景（接 next1）
"""
import json
import os
import shutil
import sys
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
    while time.time() - start < deadline:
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


def build(info, image_name, prompt, seed=1234567):
    unet = pick(info, 'UnetLoaderGGUF', 'unet_name', 'Qwen-Image-Edit-2509-Q4_K_M')
    ns = pick(info, 'LoraLoaderModelOnly', 'lora_name', 'next-scene_lora_v1')
    light = pick(info, 'LoraLoaderModelOnly', 'lora_name', 'Lightning-4steps')
    clip = pick(info, 'CLIPLoader', 'clip_name', 'qwen_2.5_vl_7b_fp8_scaled')
    vae = pick(info, 'VAELoader', 'vae_name', 'qwen_image_vae')
    return {
        '1': {'class_type': 'UnetLoaderGGUF', 'inputs': {'unet_name': unet}},
        '2': {'class_type': 'LoraLoaderModelOnly',
              'inputs': {'model': ['1', 0], 'lora_name': light, 'strength_model': 1.0}},
        '3': {'class_type': 'LoraLoaderModelOnly',
              'inputs': {'model': ['2', 0], 'lora_name': ns, 'strength_model': 1.0}},
        '4': {'class_type': 'CLIPLoader',
              'inputs': {'clip_name': clip, 'type': 'qwen_image', 'device': 'default'}},
        '5': {'class_type': 'VAELoader', 'inputs': {'vae_name': vae}},
        '6': {'class_type': 'LoadImage', 'inputs': {'image': image_name}},
        '7': {'class_type': 'FluxKontextImageScale', 'inputs': {'image': ['6', 0]}},
        '8': {'class_type': 'VAEEncode', 'inputs': {'pixels': ['7', 0], 'vae': ['5', 0]}},
        '9': {'class_type': 'CFGNorm', 'inputs': {'model': ['3', 0], 'strength': 1.0, 'pre_cfg': False}},
        '10': {'class_type': 'ModelSamplingAuraFlow', 'inputs': {'model': ['9', 0], 'shift': 3.0}},
        '11': {'class_type': 'TextEncodeQwenImageEditPlus',
               'inputs': {'clip': ['4', 0], 'prompt': prompt, 'vae': ['5', 0], 'image1': ['7', 0]}},
        '12': {'class_type': 'TextEncodeQwenImageEditPlus',
               'inputs': {'clip': ['4', 0], 'prompt': '', 'vae': ['5', 0], 'image1': ['7', 0]}},
        '13': {'class_type': 'KSampler',
               'inputs': {'model': ['10', 0], 'seed': seed, 'steps': 4, 'cfg': 1.0,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['11', 0], 'negative': ['12', 0],
                          'latent_image': ['8', 0], 'denoise': 1.0}},
        '14': {'class_type': 'VAEDecode', 'inputs': {'samples': ['13', 0], 'vae': ['5', 0]}},
        '15': {'class_type': 'SaveImage',
               'inputs': {'images': ['14', 0], 'filename_prefix': 'qwen_nextscene'}},
    }


def run(info, image_name, prompt, out_name, **kw):
    graph = build(info, image_name, prompt, **kw)
    prompt_id = post(COMFY + '/prompt', {'prompt': graph, 'client_id': uuid.uuid4().hex})['prompt_id']
    print('submit', out_name, prompt_id, flush=True)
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
    if hist is None:
        return None
    saved = []
    for _n, out in (hist.get('outputs') or {}).items():
        for img in out.get('images') or []:
            q = urllib.parse.urlencode({'filename': img['filename'],
                                        'subfolder': img.get('subfolder', ''),
                                        'type': img.get('type', 'output')})
            blob = urllib.request.urlopen(COMFY + '/view?' + q, timeout=120).read()
            path = os.path.join(OUT_DIR, out_name + '.png')
            with open(path, 'wb') as f:
                f.write(blob)
            saved.append(path)
    return saved[0] if saved else None


SHOT_OTS = (
    'next scene. Over-the-shoulder medium shot from behind the teacher standing on the right side of the '
    'classroom: his shoulder and the side of his head in the near foreground, the class in front of him. '
    'The silver-haired boy sits at his front-row desk with his face readable; the girl with long violet '
    'hair in the white lace dress sits one desk behind him and looks up at the teacher. Several anonymous '
    'students sit at the other desks. Retain the same classroom, window light, wooden desks, blackboard, '
    'students and afternoon colour temperature. Photorealistic live-action film frame.'
)

SHOT_CLOSE = (
    'next scene. Medium close-up at eye level of the girl with long violet hair in the white lace dress at '
    'her desk: she looks up toward the teacher with lips slightly parted, the silver-haired boy partly '
    'visible out of focus in the left foreground, classroom desks and window light behind her. Retain the '
    'same classroom, light, faces and wardrobe. Photorealistic live-action film frame.'
)


def main():
    info = wait_ready()
    shutil.copyfile(os.path.join(OUT_DIR, 'classroom_01_wide.png'),
                    os.path.join(INPUT_DIR, 'ns_start_wide.png'))
    first = run(info, 'ns_start_wide.png', SHOT_OTS, 'nextsceneB_02_ots')
    print('first ->', first, flush=True)
    if first:
        shutil.copyfile(first, os.path.join(INPUT_DIR, 'ns_prev_ots.png'))
        second = run(info, 'ns_prev_ots.png', SHOT_CLOSE, 'nextsceneB_03_closeup')
        print('second ->', second, flush=True)


if __name__ == '__main__':
    main()
