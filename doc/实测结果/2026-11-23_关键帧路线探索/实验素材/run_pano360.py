"""生成 360 全景（equirectangular）场景母版：FLUX.3 Klein + 360 ERP LoRA + seamfix LoRA。

用途：给一场戏建立“可任意转向”的场景底图，再从全景里按 yaw 裁出正反打所需的两个方向的背景，
      解决单张场景母版“翻到对面还是同一片背景”的移形换位问题。
"""
import json
import os
import time
import urllib.request
import urllib.parse
import uuid

COMFY = 'http://127.0.0.1:8190'
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
INPUT_DIR = r'D:\ComfyUI-aki-v1.5\input'

TRIGGER = 'create a 360 hdr, '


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


def build(info, prompt, width=2048, height=1024, seed=424242, steps=50, cfg=4.0):
    unet = pick(info, 'UnetLoaderGGUF', 'unet_name', 'flux3') if False else \
        pick(info, 'UNETLoader', 'unet_name', 'flux3-image-klein')
    clip = pick(info, 'CLIPLoader', 'clip_name', 'qwen3vl_4b_int8_convrot')
    vae = pick(info, 'VAELoader', 'vae_name', 'flux2-vae')
    pano = pick(info, 'LoraLoaderModelOnly', 'lora_name', '360_f3')
    seam = pick(info, 'LoraLoaderModelOnly', 'lora_name', 'F_3_seamfix')
    return {
        '1': {'class_type': 'UNETLoader', 'inputs': {'unet_name': unet, 'weight_dtype': 'default'}},
        '2': {'class_type': 'LoraLoaderModelOnly',
              'inputs': {'model': ['1', 0], 'lora_name': pano, 'strength_model': 1.0}},
        '3': {'class_type': 'LoraLoaderModelOnly',
              'inputs': {'model': ['2', 0], 'lora_name': seam, 'strength_model': 1.0}},
        '4': {'class_type': 'CLIPLoader', 'inputs': {'clip_name': clip, 'type': 'flux3', 'device': 'default'}},
        '5': {'class_type': 'VAELoader', 'inputs': {'vae_name': vae}},
        '6': {'class_type': 'CLIPTextEncode', 'inputs': {'text': TRIGGER + prompt, 'clip': ['4', 0]}},
        '7': {'class_type': 'CLIPTextEncode', 'inputs': {'text': '', 'clip': ['4', 0]}},
        '8': {'class_type': 'EmptyFlux2LatentImage',
              'inputs': {'width': width, 'height': height, 'batch_size': 1}},
        '9': {'class_type': 'KSampler',
              'inputs': {'model': ['3', 0], 'seed': seed, 'steps': steps, 'cfg': cfg,
                         'sampler_name': 'euler', 'scheduler': 'simple',
                         'positive': ['6', 0], 'negative': ['7', 0],
                         'latent_image': ['8', 0], 'denoise': 1.0}},
        '10': {'class_type': 'VAEDecode', 'inputs': {'samples': ['9', 0], 'vae': ['5', 0]}},
        '11': {'class_type': 'SaveImage', 'inputs': {'images': ['10', 0], 'filename_prefix': 'pano360'}},
    }


def run(info, prompt, out_name, **kw):
    graph = build(info, prompt, **kw)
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
            return path
    return None


if __name__ == '__main__':
    info = wait_ready()
    scene = (
        'equirectangular panorama of a hilltop meadow in early autumn, soft late afternoon sunlight, dry '
        'golden grass in the foreground, a ridge with a band of autumn forest, a lake with a small wooden '
        'cabin below the ridge on one side, hazy blue mountains on the horizon, clear sky with light clouds. '
        'Empty landscape, no people, no buildings other than the small cabin. Seamless left and right edges, '
        'level horizon, natural colours.'
    )
    out = run(info, scene, 'pano_hill_360')
    print('pano ->', out, flush=True)
