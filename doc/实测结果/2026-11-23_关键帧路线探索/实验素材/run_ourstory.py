"""用我们自己的剧情生成关键帧：蒲公英女孩4 第01集 S13→S14→S15→S16。

素材：场景山景母版、马克定妆、朱莉定妆、烟斗道具（均为平台真实素材）。
方法：Qwen-Image-Edit-2509 + NextScene LoRA + Lightning 4 步，链式推进。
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


def build(info, images, prompt, seed=20261123, steps=4):
    unet = pick(info, 'UnetLoaderGGUF', 'unet_name', 'Qwen-Image-Edit-2509-Q4_K_M')
    ns = pick(info, 'LoraLoaderModelOnly', 'lora_name', 'next-scene_lora_v1')
    light = pick(info, 'LoraLoaderModelOnly', 'lora_name', 'Lightning-4steps')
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
        '9': {'class_type': 'CFGNorm', 'inputs': {'model': ['3', 0], 'strength': 1.0, 'pre_cfg': False}},
        '10': {'class_type': 'ModelSamplingAuraFlow', 'inputs': {'model': ['9', 0], 'shift': 3.0}},
        '13': {'class_type': 'KSampler',
               'inputs': {'model': ['10', 0], 'seed': seed, 'steps': steps, 'cfg': 1.0,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['11', 0], 'negative': ['12', 0],
                          'latent_image': ['8', 0], 'denoise': 1.0}},
        '14': {'class_type': 'VAEDecode', 'inputs': {'samples': ['13', 0], 'vae': ['5', 0]}},
        '15': {'class_type': 'SaveImage',
               'inputs': {'images': ['14', 0], 'filename_prefix': 'ourstory'}},
    }
    enc_inputs = {'clip': ['4', 0], 'vae': ['5', 0]}
    for i, name in enumerate(images, 1):
        g[str(100 + i)] = {'class_type': 'LoadImage', 'inputs': {'image': name}}
        g[str(120 + i)] = {'class_type': 'FluxKontextImageScale', 'inputs': {'image': [str(100 + i), 0]}}
        enc_inputs['image%d' % i] = [str(120 + i), 0]
    g['6'] = {'class_type': 'LoadImage', 'inputs': {'image': images[0]}}
    g['7'] = {'class_type': 'FluxKontextImageScale', 'inputs': {'image': ['6', 0]}}
    g['8'] = {'class_type': 'VAEEncode', 'inputs': {'pixels': ['7', 0], 'vae': ['5', 0]}}
    g['11'] = {'class_type': 'TextEncodeQwenImageEditPlus', 'inputs': dict(enc_inputs, prompt=prompt)}
    g['12'] = {'class_type': 'TextEncodeQwenImageEditPlus', 'inputs': dict(enc_inputs, prompt='')}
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


S13 = (
    'Create the opening frame of a film shot on a September hilltop in soft afternoon light. Medium close-up '
    'at eye level of the 44-year-old man from Picture 2: brown tweed three-piece suit, wavy greying hair, '
    'a lit smoking pipe in his right hand held low, his left hand hanging at his side; his eyes and the rise '
    'of his breathing are readable, he is looking toward someone just off the left edge of the frame. At the '
    'extreme right edge of the frame only a shoulder and the white lace sleeve of the young blonde woman from '
    'Picture 3 appear, out of focus. The hilltop, autumn forest, lake and wooden cabin from Picture 1 stay '
    'exactly as they are, same light direction and colour temperature. Exactly one man fully visible; no '
    'other people. Photorealistic live-action film frame, 16:9.'
)

S14 = (
    'next scene, same continuous shot, same camera position and framing. The man from the previous frame '
    'keeps holding the lit pipe in his right hand; his left hand at his side tightens then relaxes, his throat '
    'swallows once, his gaze drops to the space between them and then lifts again toward the woman off the '
    'left edge; his lips part as he begins to speak. His face, hair, brown tweed suit and the pipe stay '
    'identical. Same hilltop, same lake and cabin, same afternoon light. Exactly one man fully visible. '
    'Photorealistic live-action film frame, 16:9.'
)

S15 = (
    'next scene, new shot: cut to a medium shot of the young blonde woman from Picture 2 over the shoulder of '
    'the man in the brown tweed suit, whose shoulder and back of head appear in the near foreground on the '
    'left. She answers with a calm, friendly expression and, as she speaks, turns her upper body toward the '
    'view and folds her hands in front of herself. Keep her exact face, long wavy blonde hair and white lace '
    'dress from Picture 2. Same hilltop, same autumn forest, lake and cabin behind her, same afternoon light. '
    'Exactly two people in frame. Photorealistic live-action film frame, 16:9.'
)

S16 = (
    'next scene, new shot: relationship medium shot from the front side of the view. The man in the brown '
    'tweed suit and the young blonde woman in the white lace dress stand side by side, both looking down at '
    'the land below the hilltop; he still holds the lit pipe in one hand. Their shoulders are close, they do '
    'not look at each other. Same hilltop grass, same autumn forest, lake and cabin, same soft afternoon '
    'light. Exactly two people in frame. Photorealistic live-action film frame, 16:9.'
)


def main():
    info = wait_ready()
    first = run(info, ['eks_scene_hill.png', 'eks_char_mark.png', 'eks_char_julie.png'], S13, 'story_s13_start')
    print('S13 ->', first, flush=True)
    if not first:
        return
    second = run(info, ['story_s13_start.png'], S14, 'story_s14')
    print('S14 ->', second, flush=True)
    if second:
        third = run(info, ['story_s14.png', 'eks_char_julie.png'], S15, 'story_s15')
        print('S15 ->', third, flush=True)
        if third:
            fourth = run(info, ['story_s15.png', 'eks_char_mark.png'], S16, 'story_s16')
            print('S16 ->', fourth, flush=True)


if __name__ == '__main__':
    main()
