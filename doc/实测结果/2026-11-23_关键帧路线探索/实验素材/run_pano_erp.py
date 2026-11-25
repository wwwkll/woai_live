"""360 全景（从真实场景母版补全）：FLUX.2 Klein 4B base + 360 ERP outpaint LoRA。

1. 把场景母版按针孔投影放进 2:1 ERP 画布中央（yaw=0），其余填绿；
2. 用 outpaint LoRA 补全四周，得到无缝 360 全景；
3. 把全景按 yaw 0/90/180/270 投影成平视图，验证城市、村庄、湖、木屋是否保留。
"""
import json
import os
import shutil
import time
import urllib.request
import urllib.parse
import uuid

import numpy as np
from PIL import Image

COMFY = 'http://127.0.0.1:8190'
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
INPUT_DIR = r'D:\ComfyUI-aki-v1.5\input'
PW, PH = 2048, 1024

TRIGGER = ('Fill the green spaces according to the image. Outpaint as a seamless 360 equirectangular '
           'panorama (2:1). Keep the horizon level. Match left and right edges. ')
SCENE = ('A hilltop meadow in early autumn: dry golden grass, autumn forest and a small village in the '
         'valley, a lake with a wooden cabin, and far away below the mountains a hazy future city skyline. '
         'Soft late afternoon sunlight. Continue the same landscape all around, no people.')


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


def erp_control(src, yaw_deg=0.0, pitch_deg=6.0, hfov_deg=62.0):
    im = Image.open(src).convert('RGB')
    sw, sh = im.size
    arr = np.asarray(im)
    canvas = np.zeros((PH, PW, 3), dtype=np.uint8)
    canvas[:, :] = (0, 255, 0)
    f = (sw / 2) / np.tan(np.radians(hfov_deg) / 2)
    yaw, pitch = np.radians(yaw_deg), np.radians(pitch_deg)
    lon = (np.arange(PW) / PW * 2 * np.pi) - np.pi
    lat = (0.5 - np.arange(PH) / PH) * np.pi
    lon_g, lat_g = np.meshgrid(lon, lat)
    dx = np.cos(lat_g) * np.sin(lon_g)
    dy = np.sin(lat_g)
    dz = np.cos(lat_g) * np.cos(lon_g)
    cy, sy = np.cos(-yaw), np.sin(-yaw)
    x = dx * cy + dz * sy
    z = -dx * sy + dz * cy
    cp, sp = np.cos(-pitch), np.sin(-pitch)
    y2 = dy * cp - z * sp
    z2 = dy * sp + z * cp
    ok = z2 > 0.05
    u = f * x / np.where(np.abs(z2) < 1e-6, 1e-6, z2) + sw / 2
    v = -f * y2 / np.where(np.abs(z2) < 1e-6, 1e-6, z2) + sh / 2
    inside = ok & (u >= 0) & (u < sw - 1) & (v >= 0) & (v < sh - 1)
    ui = np.clip(u, 0, sw - 2).astype(np.int32)
    vi = np.clip(v, 0, sh - 2).astype(np.int32)
    sampled = arr[vi, ui]
    canvas[inside] = sampled[inside]
    path = os.path.join(INPUT_DIR, 'erp_control_hill.png')
    Image.fromarray(canvas).save(path)
    return path


def build(info, control_name, seed=60601, steps=20, cfg=5.0):
    unet = pick(info, 'UNETLoader', 'unet_name', 'flux-2-klein-base-4b')
    lora = pick(info, 'LoraLoaderModelOnly', 'lora_name', '360-erp-outpaint')
    clip = pick(info, 'CLIPLoader', 'clip_name', 'qwen_3_4b')
    vae = pick(info, 'VAELoader', 'vae_name', 'flux2-vae')
    return {
        '1': {'class_type': 'UNETLoader', 'inputs': {'unet_name': unet, 'weight_dtype': 'default'}},
        '2': {'class_type': 'LoraLoaderModelOnly',
              'inputs': {'model': ['1', 0], 'lora_name': lora, 'strength_model': 0.9}},
        '3': {'class_type': 'CLIPLoader', 'inputs': {'clip_name': clip, 'type': 'flux2', 'device': 'default'}},
        '4': {'class_type': 'VAELoader', 'inputs': {'vae_name': vae}},
        '5': {'class_type': 'LoadImage', 'inputs': {'image': control_name}},
        '6': {'class_type': 'VAEEncode', 'inputs': {'pixels': ['5', 0], 'vae': ['4', 0]}},
        '7': {'class_type': 'CLIPTextEncode', 'inputs': {'text': TRIGGER + SCENE, 'clip': ['3', 0]}},
        '8': {'class_type': 'CLIPTextEncode',
              'inputs': {'text': 'text, worst quality, blurry, ugly, city on the grass, people', 'clip': ['3', 0]}},
        '9': {'class_type': 'ReferenceLatent', 'inputs': {'conditioning': ['7', 0], 'latent': ['6', 0]}},
        '10': {'class_type': 'ReferenceLatent', 'inputs': {'conditioning': ['8', 0], 'latent': ['6', 0]}},
        '11': {'class_type': 'KSampler',
               'inputs': {'model': ['2', 0], 'seed': seed, 'steps': steps, 'cfg': cfg,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['9', 0], 'negative': ['10', 0],
                          'latent_image': ['6', 0], 'denoise': 1.0}},
        '12': {'class_type': 'VAEDecode', 'inputs': {'samples': ['11', 0], 'vae': ['4', 0]}},
        '13': {'class_type': 'SaveImage', 'inputs': {'images': ['12', 0], 'filename_prefix': 'erp'}},
    }


def run(graph, out_name, wait=3600):
    started = time.time()
    prompt_id = post(COMFY + '/prompt', {'prompt': graph, 'client_id': uuid.uuid4().hex})['prompt_id']
    hist = None
    while time.time() - started < wait:
        h = get(COMFY + '/history/' + prompt_id)
        if prompt_id in h:
            hist = h[prompt_id]
            break
        time.sleep(4)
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


def project(pano_path, prefix, fov=68, ow=1344, oh=756):
    pano = np.asarray(Image.open(pano_path).convert('RGB'))
    H, W = pano.shape[:2]
    for yaw_deg in (0, 90, 180, 270):
        yaw = np.radians(yaw_deg)
        f = (ow / 2) / np.tan(np.radians(fov) / 2)
        xx, yy = np.meshgrid(np.arange(ow) - ow / 2, np.arange(oh) - oh / 2)
        x, y, z = xx.astype(float), -yy.astype(float), np.full_like(xx, f, dtype=float)
        cy, sy = np.cos(yaw), np.sin(yaw)
        x3 = x * cy + z * sy
        z3 = -x * sy + z * cy
        lon = np.arctan2(x3, z3)
        lat = np.arctan2(y, np.hypot(x3, z3))
        u = ((lon / np.pi + 1) / 2 * W).astype(np.int32) % W
        v = np.clip(((0.5 - lat / np.pi) * H).astype(np.int32), 0, H - 1)
        Image.fromarray(pano[v, u]).save(os.path.join(OUT_DIR, '%s_%d.png' % (prefix, yaw_deg)))
        print('view', yaw_deg, flush=True)


def main():
    info = wait_ready()
    src = os.path.join(INPUT_DIR, 'eks_scene_hill.png')
    erp_control(src)
    pano = run(build(info, 'erp_control_hill.png'), 'pano_hill_erp')
    print('pano ->', pano, flush=True)
    if pano:
        project(pano, 'erpv')


if __name__ == '__main__':
    main()
