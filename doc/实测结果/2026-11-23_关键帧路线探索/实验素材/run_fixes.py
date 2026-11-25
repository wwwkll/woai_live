"""修正三张关键帧：S04 学生必须坐着、S06 中文标语、S17 远景城市要小而朦胧；并对全部样张裁掉黑边。"""
import json
import os
import shutil
import time
import urllib.request
import urllib.parse
import uuid
from PIL import Image
import numpy as np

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


def run(info, images, prompt, out_name, seed=9901):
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
                          'latent_image': ['8', 0], 'denoise': 1.0}},
        '14': {'class_type': 'VAEDecode', 'inputs': {'samples': ['12', 0], 'vae': ['4', 0]}},
        '15': {'class_type': 'SaveImage',
               'inputs': {'images': ['14', 0], 'filename_prefix': 'kffix'}},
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
            return path
    return None


def autocrop(path):
    im = Image.open(path).convert('RGB')
    arr = np.asarray(im)
    h, w = arr.shape[:2]
    rows = arr.mean(axis=(1, 2))
    cols = arr.mean(axis=(0, 2))
    top, bottom = 0, h
    while top < h // 3 and rows[top] < 12:
        top += 1
    while bottom > h * 2 // 3 and rows[bottom - 1] < 12:
        bottom -= 1
    left, right = 0, w
    while left < w // 3 and cols[left] < 12:
        left += 1
    while right > w * 2 // 3 and cols[right - 1] < 12:
        right -= 1
    cropped = im.crop((left, top, right, bottom))
    if cropped.size != im.size:
        cropped.save(path)
        return True
    return False


S04 = (
    'Picture 1 is the locked camera plate: wide medium shot from one side of the podium toward the whole '
    'classroom. The middle-aged teacher from Picture 2 stands frozen at the podium holding the skull '
    'specimen. The students from Picture 3 are ALL STILL SEATED at their own desks in the wooden rows and '
    'have only turned their heads and upper bodies toward the last row by the window: some laughing, some '
    'whispering, some exchanging glances. Nobody stands up, nobody leaves a desk. Keep the classroom '
    'geometry, desk rows, windows and hard afternoon light exactly as Picture 1. Photorealistic live-action '
    'film frame, 16:9.'
)

S06 = (
    'Picture 1 is the locked camera plate of a Chinese classroom blackboard. Render it as a photorealistic '
    'live-action film frame: the blackboard is covered with chalk drawings of blade-force diagrams and '
    'physics formulas, and in the middle a red chalk slogan written in clear simplified Chinese characters '
    'reads "决战高考50天" and a second line "好好学习 天天向上"; the red chalk is fresher than the white '
    'formulas, chalk dust floats in the sunbeam from the right windows. All writing on the board must be '
    'Chinese characters, no English words. Keep the classroom wall, windows and light exactly as Picture 1. '
    'No people. 16:9.'
)

S17 = (
    'Picture 1 is the locked camera plate of the hilltop view looking down over the autumn forest and the '
    'small village. Extend the view to a high wide shot: the forest spreads toward the lowland, past a small '
    'village miles away, and thins out near a distant border village; far beyond the last mountain ridge the '
    'city is only a tiny, hazy, pale grey outline in the mist, barely visible at the horizon, NOT a big '
    'castle and NOT a prominent skyline. Keep the same autumn colours, sunlight and haze. No people. '
    'Photorealistic live-action film frame, 16:9.'
)


def main():
    info = wait_ready()
    run(info, ['sw2_s04.png', 'sw2_yandongxing.png', 'sw2_classmates.png'], S04, 'sw2_kf_s04_v2', seed=9902)
    run(info, ['sw2_s06.png'], S06, 'sw2_kf_s06_v2', seed=9903)
    run(info, ['eks_scene_hill.png'], S17, 'story_s17_v2', seed=9904)
    for name in sorted(os.listdir(OUT_DIR)):
        if name.endswith('.png') and (name.startswith('sw2_kf_') or name.startswith('story_s')):
            if autocrop(os.path.join(OUT_DIR, name)):
                print('cropped', name, flush=True)


if __name__ == '__main__':
    main()
