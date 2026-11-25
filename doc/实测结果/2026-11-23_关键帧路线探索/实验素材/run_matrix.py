"""多场景 / 多机位 / 正反打 组合测试（Qwen-Image-Edit-2509 + NextScene LoRA）。

覆盖：
  S1 教室：正反打（学生侧看老师）+ 老师近景
  S2 地铁站台：构建双人在站台边 → 低头看轨道 → 俯视轨道/救人
  S3 山景双人：马克过肩 → 朱莉反打
每一步都用上一步的产出作 image1，链式推进。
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
CASE = r'D:\夸克下载\ki_minimax_素材'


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


def build(info, images, prompt, seed=1234567, steps=4, cfg=1.0):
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
        '7': {'class_type': 'FluxKontextImageScale', 'inputs': {'image': ['6', 0]}},
        '8': {'class_type': 'VAEEncode', 'inputs': {'pixels': ['7', 0], 'vae': ['5', 0]}},
        '9': {'class_type': 'CFGNorm', 'inputs': {'model': ['3', 0], 'strength': 1.0, 'pre_cfg': False}},
        '10': {'class_type': 'ModelSamplingAuraFlow', 'inputs': {'model': ['9', 0], 'shift': 3.0}},
        '13': {'class_type': 'KSampler',
               'inputs': {'model': ['10', 0], 'seed': seed, 'steps': steps, 'cfg': cfg,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['11', 0], 'negative': ['12', 0],
                          'latent_image': ['8', 0], 'denoise': 1.0}},
        '14': {'class_type': 'VAEDecode', 'inputs': {'samples': ['13', 0], 'vae': ['5', 0]}},
        '15': {'class_type': 'SaveImage',
               'inputs': {'images': ['14', 0], 'filename_prefix': 'qwen_nextscene'}},
    }
    enc_inputs = {'clip': ['4', 0], 'vae': ['5', 0]}
    for i, name in enumerate(images, 1):
        node_id = str(100 + i)
        g[node_id] = {'class_type': 'LoadImage', 'inputs': {'image': name}}
        g[str(120 + i)] = {'class_type': 'FluxKontextImageScale', 'inputs': {'image': [node_id, 0]}}
        enc_inputs['image%d' % i] = [str(120 + i), 0]
    g['6'] = {'class_type': 'LoadImage', 'inputs': {'image': images[0]}}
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


def main():
    info = wait_ready()
    for name, src in [
        ('matrix_s1_start.png', os.path.join(OUT_DIR, 'classroom_01_wide.png')),
        ('matrix_s2_plate.png', os.path.join(CASE, '8.30素材', '收藏到 场景.jpg')),
        ('matrix_s2_boy.png', os.path.join(INPUT_DIR, 'eks_boy.png')),
        ('matrix_s3_start.png', os.path.join(OUT_DIR, 'storyboard_01_wide.png')),
    ]:
        shutil.copyfile(src, os.path.join(INPUT_DIR, name))

    S1 = [
        ('matrix_s1_reverse',
         'next scene. Reverse shot from the students side of the classroom: medium shot of the adult male '
         'teacher standing at the blackboard, seen between the shoulders of two students in the foreground, '
         'his face readable as he speaks and gestures. The silver-haired boy and the violet-haired girl in '
         'the white lace dress sit among the students facing the teacher. Exactly one teacher and the same '
         'students as before; do not add new students or duplicate anyone. Same classroom, same windows, '
         'same blackboard, same wooden desks, same afternoon light. Photorealistic live-action film frame.'),
        ('matrix_s1_teacher_close',
         'next scene. Medium close-up of the adult male teacher at the blackboard, eye level, his face and '
         'hands readable as he speaks; the green blackboard and framed calligraphy behind him, a blurred '
         'student shoulder in the right foreground. Same classroom, same light, same clothing. Exactly one '
         'teacher in frame. Photorealistic live-action film frame.'),
    ]
    S3 = [
        ('matrix_s3_mark_ots',
         'next scene. Over-the-shoulder shot from behind the middle-aged man in the brown tweed suit, looking '
         'toward the young woman in the white lace dress standing three steps away on the hilltop; his '
         'shoulder and the side of his head in the near foreground, her face and body readable. Exactly two '
         'people in frame. Same hilltop, same autumn forest below, same lake and wooden cabin, same soft '
         'afternoon light. Photorealistic live-action film frame.'),
        ('matrix_s3_julie_reverse',
         'next scene. Reverse shot now from behind the young woman in the white lace dress, looking back at '
         'the middle-aged man in the brown tweed suit: her shoulder and hair in the near foreground, his '
         'face readable in the middle distance. Exactly two people in frame. Same hilltop, same autumn '
         'forest, same lake and cabin, same soft afternoon light. Photorealistic live-action film frame.'),
    ]

    print('--- S1 classroom reverse shot ---', flush=True)
    out = run(info, ['matrix_s1_start.png'], S1[0][1], S1[0][0])
    if out:
        run(info, [S1[0][0] + '.png'], S1[1][1], S1[1][0])

    print('--- S2 subway platform ---', flush=True)
    s2_start = run(
        info, ['matrix_s2_plate.png', 'eks_boy.png', 'eks_girl.png'],
        'Add exactly two people standing near the platform edge of this underground subway station, seen in '
        'a medium wide shot from behind and slightly above: a young man with silver-grey hair in a white '
        'shirt and dark tie, and a young woman with long violet hair in a white lace dress, both facing the '
        'tracks. Keep the station exactly as it is: same tiled walls, same platform floor, same yellow '
        'tactile strip, same ceiling lights, same colour temperature. No other people. Photorealistic '
        'live-action film frame.',
        'matrix_s2_start')
    if s2_start:
        tmp = run(
            info, ['matrix_s2_start.png'],
            'next scene. The violet-haired woman in the white lace dress steps closer to the platform edge '
            'and looks down at the tracks; the silver-haired young man stands beside her and reaches out to '
            'hold her arm. Medium shot from the side, both faces readable. Exactly these two people. Same '
            'station, same tiled walls, same platform, same lighting. Photorealistic live-action film frame.',
            'matrix_s2_edge')
        if tmp:
            run(
                info, ['matrix_s2_edge.png'],
                'next scene. Over-the-shoulder shot from the platform looking down: the violet-haired woman '
                'in the white lace dress has climbed down onto the track bed and kneels beside a young man '
                'in a grey hoodie lying unconscious on the tracks; the silver-haired man in the white shirt '
                'kneels at the platform edge and reaches his hand down toward her. Clear up-down spatial '
                'relation between platform edge and tracks. Same station, same tiled walls, same tunnel '
                'lights. Photorealistic live-action film frame.',
                'matrix_s2_rescue')

    print('--- S3 hill reverse shots ---', flush=True)
    run(info, ['matrix_s3_start.png'], S3[0][1], S3[0][0])
    run(info, ['matrix_s3_mark_ots.png'], S3[1][1], S3[1][0])


if __name__ == '__main__':
    main()
