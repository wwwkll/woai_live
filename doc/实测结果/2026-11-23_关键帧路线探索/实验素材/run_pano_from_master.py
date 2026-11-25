"""从真实场景母版出发做两件事：
1) 用 FLUX.3 Klein 多图编辑，把原场景图扩成 21:9 宽幅全景条（保住远山下的城市、村庄、湖、木屋）。
2) 用 Qwen 编辑，从同一张母版生成“反方向”背景（上坡草坡+秋林，不出现城市和湖）。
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
WF_PATH = r'C:\models\minimax\flux3_klein_base_bf16_mi2i.json'
sys.path.insert(0, r'C:\woai_live')
from backend.drama.image_workflow import inject, compile_image, randomize_seeds  # noqa: E402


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


def run_graph(graph, out_name, wait=2400):
    payload = json.dumps({'prompt': graph, 'client_id': uuid.uuid4().hex}).encode('utf-8')
    req = urllib.request.Request(COMFY + '/prompt', data=payload,
                                 headers={'Content-Type': 'application/json'})
    prompt_id = json.loads(urllib.request.urlopen(req, timeout=120).read())['prompt_id']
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
            shutil.copyfile(path, os.path.join(INPUT_DIR, out_name + '.png'))
            return path
    return None


def flux3_from_master(info, prompt, out_name, reference='eks_scene_hill.png', aspect='21:9 (Ultrawide)'):
    workflow = json.load(open(WF_PATH, encoding='utf-8'))
    wf = inject(workflow, prompt, '', reference, megapixels=2.0, aspect=aspect)
    by_id = {n['id']: n for n in wf['nodes']}
    for nid in (133, 147, 148, 149):
        node = by_id.get(nid)
        if node is None:
            continue
        node['widgets_values'][0] = reference
        node['mode'] = 0
    by_id[28]['widgets_values'][0] = prompt
    overrides = {
        'UNETLoader': {'unet_name': 'flux3-image-klein-bf16.safetensors', 'weight_dtype': 'default'},
        'CLIPLoader': {'clip_name': 'qwen3vl_4b_int8_convrot.safetensors', 'type': 'flux3'},
        'VAELoader': {'vae_name': 'flux2-vae.safetensors'},
    }
    graph = randomize_seeds(compile_image(wf, info, overrides=overrides)['graph'])
    return run_graph(graph, out_name)


def qwen_reverse_plate(info, prompt, out_name, reference='eks_scene_hill.png'):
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
        '6': {'class_type': 'LoadImage', 'inputs': {'image': reference}},
        '7': {'class_type': 'FluxKontextImageScale', 'inputs': {'image': ['6', 0]}},
        '8': {'class_type': 'VAEEncode', 'inputs': {'pixels': ['7', 0], 'vae': ['5', 0]}},
        '9': {'class_type': 'CFGNorm', 'inputs': {'model': ['3', 0], 'strength': 1.0, 'pre_cfg': False}},
        '10': {'class_type': 'ModelSamplingAuraFlow', 'inputs': {'model': ['9', 0], 'shift': 3.0}},
        '11': {'class_type': 'TextEncodeQwenImageEditPlus',
               'inputs': {'clip': ['4', 0], 'prompt': prompt, 'vae': ['5', 0], 'image1': ['7', 0]}},
        '12': {'class_type': 'TextEncodeQwenImageEditPlus',
               'inputs': {'clip': ['4', 0], 'prompt': '', 'vae': ['5', 0], 'image1': ['7', 0]}},
        '13': {'class_type': 'KSampler',
               'inputs': {'model': ['10', 0], 'seed': 9091, 'steps': 4, 'cfg': 1.0,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['11', 0], 'negative': ['12', 0],
                          'latent_image': ['8', 0], 'denoise': 1.0}},
        '14': {'class_type': 'VAEDecode', 'inputs': {'samples': ['13', 0], 'vae': ['5', 0]}},
        '15': {'class_type': 'SaveImage',
               'inputs': {'images': ['14', 0], 'filename_prefix': 'master2pano'}},
    }
    return run_graph(g, out_name)


WIDE = (
    'Wide panoramic extension of this exact hilltop view. The image is the reference: a high meadow in '
    'foreground, autumn forest and village in the valley, a lake with a wooden cabin, and far away below the '
    'mountains the hazy silhouette of a future city skyline. Extend the same landscape seamlessly to the '
    'left and right, keeping the future city skyline, the village, the lake, the cabin and the autumn forest '
    'exactly as they are, same soft afternoon light and colour temperature. Photorealistic, 21:9 panorama, '
    'no new buildings other than those already present.'
)

REVERSE = (
    'Same hilltop, same afternoon light, but the camera has turned around to look the opposite way: the '
    'ground now rises uphill in the foreground, covered with dry golden grass and a band of autumn forest, '
    'and the distant future city, the lake and the village are behind the camera and NOT visible in this '
    'shot. Keep the same season, the same light direction from the right and the same colour temperature as '
    'the reference image. Empty landscape, no people. Photorealistic, 16:9 film frame.'
)


def main():
    info = wait_ready()
    flux3_from_master(info, WIDE, 'pano_from_master_wide')
    qwen_reverse_plate(info, REVERSE, 'plate_reverse_uphill')


if __name__ == '__main__':
    main()
