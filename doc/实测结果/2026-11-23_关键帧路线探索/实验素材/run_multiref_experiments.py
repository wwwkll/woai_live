"""验证两件事：
A. 空景底板 + 老师定妆图两参考（0.8）：会不会出现第二个老师；
B. 两段式：先用单参考生成结构，再用定妆图在人物区域做 0.3 身份修正，看脸与服装是否稳定、房间动不动。
"""
import json
import os
import shutil
import sys
import time
import urllib.parse
import urllib.request
import uuid

from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_fix_master2 as F

INP = F.INPUT_DIR
D = F.OUT_DIR
W, H = F.W, F.H


def run_multi(info, images, prompt, out_name, denoise=0.8, seed=9901, mask=None):
    unet = F.pick(info, 'UnetLoaderGGUF', 'unet_name', 'Qwen-Image-Edit-2509-Q4_K_M')
    lora = F.pick(info, 'LoraLoaderModelOnly', 'lora_name', 'Lightning-4steps')
    clip = F.pick(info, 'CLIPLoader', 'clip_name', 'qwen_2.5_vl_7b_fp8_scaled')
    vae = F.pick(info, 'VAELoader', 'vae_name', 'qwen_image_vae')
    g = {
        '1': {'class_type': 'UnetLoaderGGUF', 'inputs': {'unet_name': unet}},
        '2': {'class_type': 'LoraLoaderModelOnly',
              'inputs': {'model': ['1', 0], 'lora_name': lora, 'strength_model': 1.0}},
        '3': {'class_type': 'CLIPLoader',
              'inputs': {'clip_name': clip, 'type': 'qwen_image', 'device': 'default'}},
        '4': {'class_type': 'VAELoader', 'inputs': {'vae_name': vae}},
        '11': {'class_type': 'CFGNorm', 'inputs': {'model': ['2', 0], 'strength': 1.0, 'pre_cfg': False}},
        '12': {'class_type': 'ModelSamplingAuraFlow', 'inputs': {'model': ['11', 0], 'shift': 3.0}},
    }
    enc = {'clip': ['3', 0], 'vae': ['4', 0]}
    for i, name in enumerate(images, 1):
        g[str(100 + i)] = {'class_type': 'LoadImage', 'inputs': {'image': name}}
        g[str(120 + i)] = {'class_type': 'ImageScale',
                           'inputs': {'image': [str(100 + i), 0], 'upscale_method': 'lanczos',
                                      'width': W, 'height': H, 'crop': 'disabled'}}
        enc['image%d' % i] = [str(120 + i), 0]
    g['8'] = {'class_type': 'VAEEncode', 'inputs': {'pixels': ['121', 0], 'vae': ['4', 0]}}
    latent = ['8', 0]
    if mask:
        g['20'] = {'class_type': 'LoadImage', 'inputs': {'image': mask}}
        g['21'] = {'class_type': 'ImageToMask', 'inputs': {'image': ['20', 0], 'channel': 'red'}}
        g['22'] = {'class_type': 'SetLatentNoiseMask', 'inputs': {'samples': ['8', 0], 'mask': ['21', 0]}}
        latent = ['22', 0]
    g['13'] = {'class_type': 'KSampler',
               'inputs': {'model': ['12', 0], 'seed': seed, 'steps': 4, 'cfg': 1.0,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['14', 0], 'negative': ['15', 0],
                          'latent_image': latent, 'denoise': denoise}}
    g['14'] = {'class_type': 'TextEncodeQwenImageEditPlus', 'inputs': dict(enc, prompt=prompt)}
    g['15'] = {'class_type': 'TextEncodeQwenImageEditPlus',
               'inputs': {'clip': ['3', 0], 'prompt': F.NEG, 'vae': ['4', 0]}}
    g['16'] = {'class_type': 'VAEDecode', 'inputs': {'samples': ['13', 0], 'vae': ['4', 0]}}
    g['17'] = {'class_type': 'SaveImage', 'inputs': {'images': ['16', 0], 'filename_prefix': 'mref'}}
    started = time.time()
    pid = F.post(F.COMFY + '/prompt', {'prompt': g, 'client_id': uuid.uuid4().hex})['prompt_id']
    hist = None
    while time.time() - started < 3600:
        h = F.get(F.COMFY + '/history/' + pid)
        if pid in h:
            hist = h[pid]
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
            blob = urllib.request.urlopen(F.COMFY + '/view?' + q, timeout=120).read()
            path = os.path.join(D, out_name + '.png')
            with open(path, 'wb') as f:
                f.write(blob)
            shutil.copyfile(path, os.path.join(INP, out_name + '.png'))
            return path
    return None


def person_mask(name, boxes):
    m = Image.new('L', (W, H), 0)
    d = ImageDraw.Draw(m)
    for b in boxes:
        d.ellipse([int(b[0] * W), int(b[1] * H), int(b[2] * W), int(b[3] * H)], fill=255)
    m = m.filter(ImageFilter.GaussianBlur(10))
    m.save(os.path.join(INP, name))
    return name


PROMPT = (
    'Full-color indoor photograph, late afternoon hard sunlight through the tall windows on the right. '
    'The middle-aged male teacher with short black hair and a plain black high-collar jacket STANDS BEHIND '
    'THE PODIUM, body turned toward the class, right hand raised holding a small monstrous skull specimen, '
    'left hand holding a polished alloy blade. Picture 2 is only a look reference for this same man: do NOT '
    'copy the man from Picture 2 into the room, do NOT add a second teacher, exactly one adult in frame. '
    'About thirty senior-high students in navy-blue track uniforms with white collar stripes sit at their '
    'own desks, all bodies squarely facing the podium and the blackboard; most have their faces pressed into '
    'their folded arms asleep. A Chinese senior-high classroom: green blackboard on the front wall, podium '
    'in front of it slightly left of centre, tall windows on the right-hand wall, worn wooden desks in rows. '
    'Camera at the back-left corner, eye level, looking toward the front wall. '
    'True skin texture, slight film grain, real imperfections, natural available light.'
)


def main():
    info = F.wait_ready()
    m = person_mask('mk_teacher_ellipse.png', [(0.10, 0.25, 0.30, 0.62)])
    a = run_multi(info, ['sw2_class_back.png', 'sw2_yandongxing.png'], PROMPT, 'expA_two_refs',
                  denoise=0.8, seed=9901, mask='mk_blank_mask.png')
    print('A ->', a, flush=True)
    # B：两段式，第一段用单参考底板出结构，第二段用定妆图在人数区做 0.3 修正
    base = os.path.join(D, 'matrix_B_direct.png')
    shutil.copyfile(base, os.path.join(INP, 'expB_base.png'))
    b = run_multi(info, ['expB_base.png', 'sw2_yandongxing.png'],
                  'Full-color indoor photograph. Keep the room, students and light exactly as Picture 1; the '
                  'only change is the teacher: same man as Picture 1, now clearly the man in Picture 2 — same '
                  'face shape, same short black hair, same plain black high-collar jacket, holding the skull '
                  'specimen in his right hand and the alloy blade in his left, standing behind the podium. '
                  'Exactly one teacher in frame. Natural light, true skin texture, slight film grain.',
                  'expB_two_pass', denoise=0.3, seed=9902, mask=m)
    print('B ->', b, flush=True)


if __name__ == '__main__':
    main()
