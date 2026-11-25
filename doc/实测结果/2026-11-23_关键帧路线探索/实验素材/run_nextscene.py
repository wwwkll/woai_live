"""Qwen-Image-Edit-2509 + NextScene LoRA 链式关键帧测试。

第一镜用之前独立生成的教室远景图作起点，然后：
  next1 = 过肩中景（接第一镜）
  next2 = 女主近景（接 next1）
比较三条链式画面与“独立生成”的差距。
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


def build(info, image_name, prompt, cfg=4.0, steps=20, seed=1234567):
    unet = pick(info, 'UnetLoaderGGUF', 'unet_name', 'Qwen-Image-Edit-2509-Q4_K_M')
    lora = pick(info, 'LoraLoaderModelOnly', 'lora_name', 'next-scene_lora_v1')
    clip = pick(info, 'CLIPLoader', 'clip_name', 'qwen_2.5_vl_7b_fp8_scaled')
    vae = pick(info, 'VAELoader', 'vae_name', 'qwen_image_vae')
    return {
        '1': {'class_type': 'UnetLoaderGGUF', 'inputs': {'unet_name': unet}},
        '2': {'class_type': 'LoraLoaderModelOnly',
              'inputs': {'model': ['1', 0], 'lora_name': lora, 'strength_model': 1.0}},
        '3': {'class_type': 'CLIPLoader',
              'inputs': {'clip_name': clip, 'type': 'qwen_image', 'device': 'default'}},
        '4': {'class_type': 'VAELoader', 'inputs': {'vae_name': vae}},
        '5': {'class_type': 'LoadImage', 'inputs': {'image': image_name}},
        '6': {'class_type': 'TextEncodeQwenImageEditPlus',
              'inputs': {'clip': ['3', 0], 'prompt': prompt, 'vae': ['4', 0], 'image1': ['5', 0]}},
        '7': {'class_type': 'TextEncodeQwenImageEditPlus',
              'inputs': {'clip': ['3', 0], 'prompt': '', 'vae': ['4', 0]}},
        '8': {'class_type': 'EmptyFlux2LatentImage',
              'inputs': {'width': 1344, 'height': 768, 'batch_size': 1}},
        '9': {'class_type': 'KSampler',
              'inputs': {'model': ['2', 0], 'seed': seed, 'steps': steps, 'cfg': cfg,
                         'sampler_name': 'euler', 'scheduler': 'simple',
                         'positive': ['6', 0], 'negative': ['7', 0],
                         'latent_image': ['8', 0], 'denoise': 1.0}},
        '10': {'class_type': 'VAEDecode', 'inputs': {'samples': ['9', 0], 'vae': ['4', 0]}},
        '11': {'class_type': 'SaveImage',
               'inputs': {'images': ['10', 0], 'filename_prefix': 'qwen_nextscene'}},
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
        time.sleep(5)
    status = (hist.get('status') or {}).get('status_str') if hist else 'timeout'
    print(out_name, status, flush=True)
    if hist is None:
        return None
    files = []
    for _n, out in (hist.get('outputs') or {}).items():
        for img in out.get('images') or []:
            q = urllib.parse.urlencode({'filename': img['filename'],
                                        'subfolder': img.get('subfolder', ''),
                                        'type': img.get('type', 'output')})
            blob = urllib.request.urlopen(COMFY + '/view?' + q, timeout=120).read()
            path = os.path.join(OUT_DIR, out_name + '.png')
            with open(path, 'wb') as f:
                f.write(blob)
            files.append(path)
    return files[0] if files else None


SHOT_OTS = (
    'next scene. Over-the-shoulder medium shot from behind the teacher on the right side of the classroom: '
    'his shoulder and the side of his head in the near foreground, the class in front of him. The boy with '
    'silver-grey hair sits at his front-row desk, face readable; the girl with long violet hair in the white '
    'lace dress sits one desk behind him and looks up at the teacher. Several anonymous students sit at the '
    'other desks. Same classroom, same window light, same wooden desks, same blackboard, same afternoon '
    'colour temperature. Photorealistic live-action film frame.'
)

SHOT_CLOSE = (
    'next scene. Medium close-up at eye level of the girl with long violet hair in the white lace dress at '
    'her desk: she looks up toward the teacher, lips slightly parted, the silver-haired boy partly visible '
    'out of focus in the left foreground, classroom desks and window light behind her. Same classroom, '
    'same light, same faces, same wardrobe. Photorealistic live-action film frame.'
)


def main():
    info = wait_ready()
    # 起点：独立生成的教室远景
    src = os.path.join(OUT_DIR, 'classroom_01_wide.png')
    shutil.copyfile(src, os.path.join(INPUT_DIR, 'ns_start_wide.png'))
    first = run(info, 'ns_start_wide.png', SHOT_OTS, 'nextscene_02_ots')
    print('first ->', first, flush=True)
    if first:
        shutil.copyfile(first, os.path.join(INPUT_DIR, 'ns_prev_ots.png'))
        second = run(info, 'ns_prev_ots.png', SHOT_CLOSE, 'nextscene_03_closeup')
        print('second ->', second, flush=True)


if __name__ == '__main__':
    main()
