"""单源母版方案：一张教室关系母版 → 各机位从同一张图裁切 + 放大细化。

思路：同一时刻的多机位不再各自生成，而是从一张母版里裁出来，几何与人物天然一致；
不同动作节拍各生成一张母版（在固定场景底板上），节拍内绝对一致、节拍间底板一致。
"""
import json
import os
import shutil
import time
import urllib.request
import urllib.parse
import uuid

from PIL import Image

COMFY = 'http://127.0.0.1:8190'
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
INPUT_DIR = r'D:\ComfyUI-aki-v1.5\input'
W, H = 1920, 1080

MASTER = (
    'Full-color indoor photograph, late afternoon hard sunlight comes in from the tall windows on the '
    'right-hand wall. A Chinese senior-high classroom: green blackboard on the front wall covered with '
    'chalk formulas, two lines of red chalk written in clear simplified Chinese characters on it: '
    '"决战高考50天" and "好好学习 天天向上"; a low wooden podium stands in front of the blackboard, '
    'slightly left of centre; worn wooden desks stand in straight rows; a green door on the back wall. '
    'An adult male teacher in his forties, short black hair, plain black high-collar jacket, stands behind '
    'the podium, his right hand raised holding a small monstrous skull specimen, his left hand holding a '
    'polished alloy blade; he faces the class. About thirty senior-high students in navy-blue track '
    'uniforms with white collar stripes fill every desk: most of them are slumped asleep over their desks '
    'with their faces in their arms, a few prop their heads on one hand. In the last row by the right-hand '
    'windows, one boy with messy black hair lies face-down across his desk; a red sleep crease is pressed '
    'on his cheek. Wide establishing shot from the back-left corner of the room at standing eye level, '
    'the whole room readable from the desks in the foreground to the blackboard at the far end. '
    'Natural available light, true skin texture with pores and fine lines, slight film grain, real '
    'imperfections. No text other than the chalk writing.'
)

NEG = ('3D render, CGI, plastic skin, wax skin, game asset, clay render, vinyl toy, doll-like, '
       'oversmooth surfaces, HDR render, unreal engine, octane render, extra people, duplicated character, '
       'deformed hands, extra limbs, watermark, logo')

# 各机位裁切（归一化：left, top, right, bottom）
CROPS = [
    ('wide_back', (0.00, 0.05, 1.00, 1.00)),      # 后侧过肩全景
    ('teacher_mcu', (0.22, 0.10, 0.62, 0.72)),    # 讲台中近景
    ('reverse_wide', (0.00, 0.10, 0.85, 1.00)),   # 反打全景（裁左上）
    ('seat_close', (0.52, 0.30, 1.00, 1.00)),     # 最后一排靠窗座位
    ('board_close', (0.10, 0.02, 0.75, 0.55)),    # 黑板特写
]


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


def run(info, prompt, out_name, seed=9101):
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
        '5': {'class_type': 'LoadImage', 'inputs': {'image': 'sw2_class_back.png'}},
        '6': {'class_type': 'ImageScale',
              'inputs': {'image': ['5', 0], 'upscale_method': 'lanczos',
                         'width': W, 'height': H, 'crop': 'disabled'}},
        '7': {'class_type': 'VAEEncode', 'inputs': {'pixels': ['6', 0], 'vae': ['4', 0]}},
        '8': {'class_type': 'LoadImage', 'inputs': {'image': 'mk_blank_mask.png'}},
        '9': {'class_type': 'ImageToMask', 'inputs': {'image': ['8', 0], 'channel': 'red'}},
        '10': {'class_type': 'SetLatentNoiseMask', 'inputs': {'samples': ['7', 0], 'mask': ['9', 0]}},
        '11': {'class_type': 'CFGNorm', 'inputs': {'model': ['2', 0], 'strength': 1.0, 'pre_cfg': False}},
        '12': {'class_type': 'ModelSamplingAuraFlow', 'inputs': {'model': ['11', 0], 'shift': 3.0}},
        '13': {'class_type': 'KSampler',
               'inputs': {'model': ['12', 0], 'seed': seed, 'steps': 4, 'cfg': 1.0,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['14', 0], 'negative': ['15', 0],
                          'latent_image': ['10', 0], 'denoise': 1.0}},
        '16': {'class_type': 'VAEDecode', 'inputs': {'samples': ['13', 0], 'vae': ['4', 0]}},
        '17': {'class_type': 'SaveImage', 'inputs': {'images': ['16', 0], 'filename_prefix': 'single'}},
    }
    enc = {'clip': ['3', 0], 'vae': ['4', 0], 'image1': ['6', 0]}
    g['14'] = {'class_type': 'TextEncodeQwenImageEditPlus', 'inputs': dict(enc, prompt=prompt)}
    g['15'] = {'class_type': 'TextEncodeQwenImageEditPlus',
               'inputs': {'clip': ['3', 0], 'prompt': NEG, 'vae': ['4', 0]}}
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


def main():
    info = wait_ready()
    # 全白掩码 = 整幅可生成（这一张就是母版本身）
    Image.new('L', (W, H), 255).save(os.path.join(INPUT_DIR, 'mk_blank_mask.png'))
    masters = []
    for i, seed in enumerate([9101, 9102]):
        p = run(info, MASTER, 'single_master_%d' % i, seed=seed)
        if p:
            masters.append(p)
    if not masters:
        return
    best = Image.open(masters[0]).convert('RGB')
    for name, box in CROPS:
        l, t, r, b = [int(v * (best.width if idx % 2 == 0 else best.height))
                      for idx, v in enumerate(box)]
        crop = best.crop((l, t, r, b)).resize((W, H), Image.LANCZOS)
        crop.save(os.path.join(OUT_DIR, 'single_crop_%s.png' % name))
        print('crop', name, flush=True)


if __name__ == '__main__':
    main()
