"""Qwen-Image-Edit-2509 关键帧生成：分辨率档位 + 加速 LoRA 基准测试（本地）。

固定输入与提示词，测：
  A. 分辨率：640×360 / 1024×576 / 1280×720 / 1920×1080
  B. 加速：4 步 Lightning / 8 步 Lightning / 不加速 20 步（CFG 4）
记录单张耗时（秒）与显存峰值（ComfyUI 返回），并保存样张供人工判断。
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
REF_IMAGE = 'bench_ref.png'   # 平台已有素材：朱莉定妆拼板
PROMPT = (
    'Picture 1 is a character sheet of a young blonde woman in a white lace dress. Build a photorealistic '
    'live-action film frame: medium close-up of her standing on a September hilltop meadow, looking toward '
    'the camera with a calm expression, dry golden grass in the foreground, autumn forest and a lake far '
    'behind her, soft late afternoon light. Exactly one person. No text.'
)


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


def build(info, width, height, steps, cfg, lora_kind, seed=4242):
    unet = pick(info, 'UnetLoaderGGUF', 'unet_name', 'Qwen-Image-Edit-2509-Q4_K_M')
    if lora_kind:
        lora = pick(info, 'LoraLoaderModelOnly', 'lora_name', 'Lightning-%s' % lora_kind)
    clip = pick(info, 'CLIPLoader', 'clip_name', 'qwen_2.5_vl_7b_fp8_scaled')
    vae = pick(info, 'VAELoader', 'vae_name', 'qwen_image_vae')
    g = {
        '1': {'class_type': 'UnetLoaderGGUF', 'inputs': {'unet_name': unet}},
        '3': {'class_type': 'CLIPLoader',
              'inputs': {'clip_name': clip, 'type': 'qwen_image', 'device': 'default'}},
        '4': {'class_type': 'VAELoader', 'inputs': {'vae_name': vae}},
        '5': {'class_type': 'LoadImage', 'inputs': {'image': REF_IMAGE}},
        '6': {'class_type': 'ImageScale',
              'inputs': {'image': ['5', 0], 'upscale_method': 'lanczos',
                         'width': width, 'height': height, 'crop': 'disabled'}},
        '7': {'class_type': 'VAEEncode', 'inputs': {'pixels': ['6', 0], 'vae': ['4', 0]}},
    }
    model_src = ['1', 0]
    if lora_kind:
        g['2'] = {'class_type': 'LoraLoaderModelOnly',
                  'inputs': {'model': ['1', 0], 'lora_name': lora, 'strength_model': 1.0}}
        model_src = ['2', 0]
    g['8'] = {'class_type': 'CFGNorm', 'inputs': {'model': model_src, 'strength': 1.0, 'pre_cfg': False}}
    g['9'] = {'class_type': 'ModelSamplingAuraFlow', 'inputs': {'model': ['8', 0], 'shift': 3.0}}
    g['10'] = {'class_type': 'TextEncodeQwenImageEditPlus',
               'inputs': {'clip': ['3', 0], 'prompt': PROMPT, 'vae': ['4', 0], 'image1': ['6', 0]}}
    g['11'] = {'class_type': 'TextEncodeQwenImageEditPlus',
               'inputs': {'clip': ['3', 0], 'prompt': '', 'vae': ['4', 0], 'image1': ['6', 0]}}
    g['12'] = {'class_type': 'KSampler',
               'inputs': {'model': ['9', 0], 'seed': seed, 'steps': steps, 'cfg': cfg,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['10', 0], 'negative': ['11', 0],
                          'latent_image': ['7', 0], 'denoise': 1.0}}
    g['13'] = {'class_type': 'VAEDecode', 'inputs': {'samples': ['12', 0], 'vae': ['4', 0]}}
    g['14'] = {'class_type': 'SaveImage',
               'inputs': {'images': ['13', 0], 'filename_prefix': 'bench'}}
    return g


def run(info, name, width, height, steps, cfg, lora_kind):
    graph = build(info, width, height, steps, cfg, lora_kind)
    started = time.time()
    prompt_id = post(COMFY + '/prompt', {'prompt': graph, 'client_id': uuid.uuid4().hex})['prompt_id']
    hist = None
    while time.time() - started < 3600:
        h = get(COMFY + '/history/' + prompt_id)
        if prompt_id in h:
            hist = h[prompt_id]
            break
        time.sleep(2)
    elapsed = time.time() - started
    if not hist:
        print(json.dumps({'name': name, 'status': 'timeout'}, ensure_ascii=False), flush=True)
        return None
    status = (hist.get('status') or {}).get('status_str')
    saved = []
    for _n, out in (hist.get('outputs') or {}).items():
        for img in out.get('images') or []:
            q = urllib.parse.urlencode({'filename': img['filename'],
                                        'subfolder': img.get('subfolder', ''),
                                        'type': img.get('type', 'output')})
            blob = urllib.request.urlopen(COMFY + '/view?' + q, timeout=120).read()
            path = os.path.join(OUT_DIR, 'bench_%s.png' % name)
            with open(path, 'wb') as f:
                f.write(blob)
            saved.append(os.path.basename(path))
    print(json.dumps({'name': name, 'width': width, 'height': height, 'steps': steps,
                      'cfg': cfg, 'lora': lora_kind, 'status': status,
                      'seconds': round(elapsed, 1), 'files': saved}, ensure_ascii=False), flush=True)
    return elapsed


def main():
    info = wait_ready()
    shutil.copyfile(os.path.join(INPUT_DIR, 'eks_char_julie.png'),
                    os.path.join(INPUT_DIR, REF_IMAGE))
    # 预热：加载模型，不计入结果
    run(info, 'warmup', 1280, 720, 4, 1.0, '4steps')
    results = []
    for name, w, h in [('res360', 640, 360), ('res576', 1024, 576),
                       ('res720', 1280, 720), ('res1080', 1920, 1080)]:
        results.append(run(info, name, w, h, 4, 1.0, '4steps'))
    results.append(run(info, 'lora8step', 1280, 720, 8, 1.0, '8steps'))
    results.append(run(info, 'nofast20', 1280, 720, 20, 4.0, None))
    print('== summary', flush=True)
    for r in results:
        print(r, flush=True)


if __name__ == '__main__':
    main()
