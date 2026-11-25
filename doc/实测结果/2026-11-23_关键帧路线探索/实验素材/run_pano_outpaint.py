"""从真实场景母版生成 360 全景（nomadoor 的 360 ERP outpaint LoRA 路线）。

步骤：
1. 把场景母版按针孔投影放进 2:1 ERP 画布中央（其余填绿），作为 control 图。
2. FLUX.2 Klein 4B + 360 ERP outpaint LoRA，按触发词补全四周成无缝 360 全景。
3. 从全景裁出 4 个方向，验证城市、村庄、湖、木屋是否保留。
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
MODEL_DIR = r'C:\models\minimax\models'

TRIGGER = ('Fill the green spaces according to the image. Outpaint as a seamless 360 equirectangular '
           'panorama (2:1). Keep the horizon level. Match left and right edges. ')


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
    if isinstance(values, dict):
        values = values.get('options') or []
    if isinstance(values, str):
        values = [values]
    for value in values:
        if needle.lower() in str(value).lower():
            return value
    raise SystemExit('找不到 %s 里的 %s' % (node, needle))


def build_erp_control(src_path, dst_path, canvas_w=2048, canvas_h=1024, yaw_deg=0.0, pitch_deg=8.0,
                      hfov_deg=65.0):
    src = Image.open(src_path).convert('RGB')
    sw, sh = src.size
    arr = np.asarray(src)
    ch = np.zeros((canvas_h, canvas_w, 3), dtype=np.uint8)
    ch[:, :] = (0, 255, 0)
    hfov = np.radians(hfov_deg)
    vfov = 2 * np.arctan(np.tan(hfov / 2) * sh / sw)
    f = (sw / 2) / np.tan(hfov / 2)
    yaw = np.radians(yaw_deg)
    pitch = np.radians(pitch_deg)
    lon = (np.arange(canvas_w) / canvas_w * 2 * np.pi) - np.pi  # -pi..pi
    lat = (0.5 - np.arange(canvas_h) / canvas_h) * np.pi       # pi/2..-pi/2
    lon_grid, lat_grid = np.meshgrid(lon, lat)
    # 世界方向
    dx = np.cos(lat_grid) * np.sin(lon_grid)
    dy = np.sin(lat_grid)
    dz = np.cos(lat_grid) * np.cos(lon_grid)
    # 转到相机坐标（先去掉相机 yaw 和 pitch）
    cy, sy = np.cos(-yaw), np.sin(-yaw)
    x = dx * cy + dz * sy
    z = -dx * sy + dz * cy
    y = dy
    cp, sp = np.cos(-pitch), np.sin(-pitch)
    y2 = y * cp - z * sp
    z2 = y * sp + z * cp
    ok = z2 > 0.05
    u = f * x / np.where(np.abs(z2) < 1e-6, 1e-6, z2)
    v = -f * y2 / np.where(np.abs(z2) < 1e-6, 1e-6, z2)
    uu = (u + sw / 2)
    vv = (v + sh / 2)
    inside = ok & (uu >= 0) & (uu < sw - 1) & (vv >= 0) & (vv < sh - 1)
    ui = np.clip(uu, 0, sw - 2).astype(np.int32)
    vi = np.clip(vv, 0, sh - 2).astype(np.int32)
    sampled = arr[vi, ui]
    ch[inside] = sampled[inside]
    Image.fromarray(ch).save(dst_path)
    return dst_path


def build_graph(info, control_name, prompt, seed=515151, steps=20, cfg=5.0):
    unet = pick(info, 'UnetLoaderGGUF', 'unet_name', 'flux-2-klein-4b')
    lora = pick(info, 'LoraLoaderModelOnly', 'lora_name', '360-erp-outpaint')
    clip = pick(info, 'CLIPLoader', 'clip_name', 'qwen_3_4b')
    vae = pick(info, 'VAELoader', 'vae_name', 'flux2-vae')
    return {
        '1': {'class_type': 'UnetLoaderGGUF', 'inputs': {'unet_name': unet}},
        '2': {'class_type': 'LoraLoaderModelOnly',
              'inputs': {'model': ['1', 0], 'lora_name': lora, 'strength_model': 0.9}},
        '3': {'class_type': 'CLIPLoader', 'inputs': {'clip_name': clip, 'type': 'flux2', 'device': 'default'}},
        '4': {'class_type': 'VAELoader', 'inputs': {'vae_name': vae}},
        '5': {'class_type': 'LoadImage', 'inputs': {'image': control_name}},
        '6': {'class_type': 'VAEEncode', 'inputs': {'pixels': ['5', 0], 'vae': ['4', 0]}},
        '7': {'class_type': 'CLIPTextEncode', 'inputs': {'text': TRIGGER + prompt, 'clip': ['3', 0]}},
        '8': {'class_type': 'CLIPTextEncode',
              'inputs': {'text': 'text, worst quality, blurry, ugly', 'clip': ['3', 0]}},
        '9': {'class_type': 'ReferenceLatent', 'inputs': {'conditioning': ['7', 0], 'latent': ['6', 0]}},
        '10': {'class_type': 'ReferenceLatent', 'inputs': {'conditioning': ['8', 0], 'latent': ['6', 0]}},
        '11': {'class_type': 'KSampler',
               'inputs': {'model': ['2', 0], 'seed': seed, 'steps': steps, 'cfg': cfg,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['9', 0], 'negative': ['10', 0],
                          'latent_image': ['6', 0], 'denoise': 1.0}},
        '12': {'class_type': 'VAEDecode', 'inputs': {'samples': ['11', 0], 'vae': ['4', 0]}},
        '13': {'class_type': 'SaveImage',
               'inputs': {'images': ['12', 0], 'filename_prefix': 'erp_outpaint'}},
    }


def run_graph(graph, out_name, wait=3600):
    prompt_id = post(COMFY + '/prompt', {'prompt': graph, 'client_id': uuid.uuid4().hex})['prompt_id']
    start = time.time()
    hist = None
    while time.time() - start < wait:
        h = get(COMFY + '/history/' + prompt_id)
        if prompt_id in h:
            hist = h[prompt_id]
            break
        time.sleep(5)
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


def project_views(pano_path, prefix, fov=68, ow=1344, oh=756, yaws=(0, 90, 180, 270)):
    pano = np.asarray(Image.open(pano_path).convert('RGB'))
    H, W = pano.shape[:2]
    out = []
    for yaw_deg in yaws:
        yaw = np.radians(yaw_deg)
        f = (ow / 2) / np.tan(np.radians(fov) / 2)
        xx, yy = np.meshgrid(np.arange(ow) - ow / 2, np.arange(oh) - oh / 2)
        x, y, z = xx.astype(np.float64), -yy.astype(np.float64), np.full_like(xx, f, dtype=np.float64)
        cy, sy = np.cos(yaw), np.sin(yaw)
        x3 = x * cy + z * sy
        z3 = -x * sy + z * cy
        lon = np.arctan2(x3, z3)
        lat = np.arctan2(y, np.hypot(x3, z3))
        u = ((lon / np.pi + 1) / 2 * W).astype(np.int32) % W
        v = np.clip(((0.5 - lat / np.pi) * H).astype(np.int32), 0, H - 1)
        path = os.path.join(OUT_DIR, f'{prefix}_{yaw_deg}.png')
        Image.fromarray(pano[v, u]).save(path)
        out.append(path)
    return out


if __name__ == '__main__':
    info = wait_ready()
    src = os.path.join(OUT_DIR, 'eks_scene_hill.png')
    if not os.path.exists(src):
        src = os.path.join(INPUT_DIR, 'eks_scene_hill.png')
    control = os.path.join(INPUT_DIR, 'erp_control_hill.png')
    build_erp_control(src, control)
    print('control ->', control, flush=True)
    graph = build_graph(
        info, 'erp_control_hill.png',
        'A hilltop meadow in early autumn: golden dry grass foreground, autumn forest and a small village '
        'in the valley, a lake with a wooden cabin, and far away below the mountains a hazy future city '
        'skyline. Soft late afternoon sunlight. Continue the same landscape all around, no people.')
    pano = run_graph(graph, 'pano_erp_from_master')
    print('pano ->', pano, flush=True)
    if pano:
        for p in project_views(pano, 'erpv'):
            print('view', p, flush=True)
