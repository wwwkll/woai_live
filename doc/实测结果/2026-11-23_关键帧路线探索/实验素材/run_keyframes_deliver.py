"""按分镜生成关键帧样张（1080p，4 步加速，约 30 秒/张）。

项目一：爽剧2 第01集 场01（教室）——S01/S02/S03/S04/S06/S08。
项目二：蒲公英女孩4 第01集 场一——补齐 S11/S12/S17（S13—S16 已有）。

每张都用该场的机位背景图（爽剧2 用白模导出的场景图；蒲公英用场景母版）+ 对应角色定妆图。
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


def build(info, images, prompt, seed=1234, steps=4):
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
               'inputs': {'model': ['10', 0], 'seed': seed, 'steps': steps, 'cfg': 1.0,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['11', 0], 'negative': ['13', 0],
                          'latent_image': ['8', 0], 'denoise': 1.0}},
        '14': {'class_type': 'VAEDecode', 'inputs': {'samples': ['12', 0], 'vae': ['4', 0]}},
        '15': {'class_type': 'SaveImage',
               'inputs': {'images': ['14', 0], 'filename_prefix': 'kf'}},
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
    return g


def run(info, images, prompt, out_name, seed=1234):
    graph = build(info, images, prompt, seed=seed)
    started = time.time()
    prompt_id = post(COMFY + '/prompt', {'prompt': graph, 'client_id': uuid.uuid4().hex})['prompt_id']
    hist = None
    while time.time() - started < 3600:
        h = get(COMFY + '/history/' + prompt_id)
        if prompt_id in h:
            hist = h[prompt_id]
            break
        time.sleep(3)
    elapsed = round(time.time() - started, 1)
    status = (hist.get('status') or {}).get('status_str') if hist else 'timeout'
    print(out_name, status, '%ss' % elapsed, flush=True)
    if not hist:
        return None
    path = None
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


CLASS_BASE = (
    'Picture 1 is the locked camera plate of this classroom: a Chinese high-school classroom in the late '
    'afternoon, dusty yellow walls, worn wooden desks and chairs, a green blackboard with chalk formulas on '
    'the left wall, tall windows with hard sunlight from the right, a green door at the back. Keep the '
    'classroom geometry, camera position, desk layout and light exactly as Picture 1; do not move walls, '
    'windows, door or furniture. Photorealistic live-action film frame, 16:9.'
)

SW2 = [
    ('sw2_kf_s01',
     ['sw2_s01.png', 'sw2_yandongxing.png', 'sw2_classmates.png'],
     'Scene: seen from the back of the classroom, over the back of the heads of two classmates who are '
     'slumped asleep on their desks in the near foreground. At the front, the middle-aged teacher from '
     'Picture 2 stands at the podium holding up a small monstrous skull specimen in one hand and an alloy '
     'blade in the other, scanning the class; most students are slumped asleep, a few propping their heads. '
     'On the left, one student lies face-down across his desk. Exactly one teacher at the front and the '
     'classmates from Picture 3. ' + CLASS_BASE),
    ('sw2_kf_s02',
     ['sw2_s02.png', 'sw2_yandongxing.png'],
     'Picture 1 is the locked camera plate: medium close-up of the podium from a slightly low angle. Place '
     'the middle-aged teacher from Picture 2 at the podium as in Picture 1, holding the small monstrous skull '
     'specimen high in one hand, the alloy blade catching a hard highlight in the other, his eyes sweeping '
     'from the left row to the right and finding nobody looking back, mouth pressed down. Keep the '
     'blackboard dark behind him and the same hard window light. Photorealistic live-action film frame, 16:9.'),
    ('sw2_kf_s03',
     ['sw2_s03.png', 'sw2_mengchao.png'],
     'Picture 1 is the locked camera plate: close shot from behind and slightly to the side of a student at '
     'the last row by the window, showing his nape, the desk surface and the chair back, shallow depth of '
     'field. Place the teenage boy from Picture 2 into that seat: he jerks awake, his shoulder and back '
     'snapping up, his face lifting out of the crook of his arm, a red sleep crease from cheekbone to ear, '
     'eyes unfocused, first on the desk then toward the window. Keep the same seat position, desk, window '
     'light and blurred classmates behind. Photorealistic live-action film frame, 16:9.'),
    ('sw2_kf_s04',
     ['sw2_s04.png', 'sw2_yandongxing.png', 'sw2_classmates.png'],
     'Picture 1 is the locked camera plate: wide medium shot from one side of the podium toward the whole '
     'class. The teacher from Picture 2 stands frozen at the podium, specimen still raised; the students from '
     'Picture 3 turn their heads row by row toward the last row by the window, some laughing, some swapping '
     'glances. Keep the classroom geometry, desk rows and light exactly as Picture 1. Photorealistic '
     'live-action film frame, 16:9.'),
    ('sw2_kf_s06',
     ['sw2_s06.png'],
     'Picture 1 is the locked camera plate of the blackboard: chalk formulas of blade theory, force-arm '
     'diagrams and a red chalk slogan filling the board, chalk dust floating in the sunbeam from the right. '
     'Render it as a photorealistic live-action film frame: keep every stroke, the red slogan clearly fresher '
     'than the formulas, the same dust and light. No people. 16:9.'),
    ('sw2_kf_s08',
     ['sw2_class_back.png', 'sw2_mengchao.png', 'sw2_yandongxing.png'],
     'Picture 1 is the locked camera plate of the classroom looking toward the last rows by the window. Over '
     'the shoulder and past the top of the head of the teenage boy from Picture 2, who sits in the last row, '
     'the face of the middle-aged teacher from Picture 3 fills most of the frame: he has walked to the desk, '
     'planted both hands on the desk edge and leans down, staring at the boy; the boy tilts his head up at '
     'him, throat moving, mouth opening. Camera slightly below the teachers eye line, looking up. Keep the '
     'classroom plate unchanged. Exactly two people. Photorealistic live-action film frame, 16:9.'),
]

HILL_BASE = (
    'Picture 1 is the locked camera plate of the hilltop: dry golden grass, autumn forest below the ridge, a '
    'lake with a wooden cabin, and a hazy future city skyline far below the mountains, soft late afternoon '
    'light. Keep this landscape exactly as Picture 1, same light direction and colour. '
    'Photorealistic live-action film frame, 16:9.'
)

HILL = [
    ('story_s11',
     ['eks_scene_hill.png', 'eks_char_mark.png', 'eks_char_julie.png'],
     'A moving-shot frame, camera behind and slightly to the side of the middle-aged man from Picture 2 as he '
     'walks slowly toward the young blonde woman from Picture 3, who waits ahead, fixed in place. In the near '
     'foreground his back and shoulder are readable, a lit smoking pipe in one hand; she is in the middle '
     'distance, facing him, white lace dress. Exactly two people, both on the same hilltop clearing. '
     'Photorealistic live-action film frame, 16:9.'),
    ('story_s12',
     ['eks_scene_hill.png', 'eks_char_julie.png'],
     'Medium close-up of the young blonde woman from Picture 2 standing on the hilltop, her face and eyes '
     'readable, the sky framing her slim outline, dry grass and autumn forest below; she is looking toward '
     'someone out of frame to the left, not speaking first, a calm, curious expression. Exactly one person. '
     'Photorealistic live-action film frame, 16:9.'),
    ('story_s17',
     ['eks_scene_hill.png'],
     'A wide high-angle insert shot looking down over the edge of the hilltop: the autumn forest spreads out '
     'toward the lowland, passes a small village a few miles away, and thins out near a distant border '
     'village; haze softens the jagged outline of the far city below the mountains, making it look almost '
     'like a medieval castle in a dream. No people. Photorealistic live-action film frame, 16:9.'),
]


def main():
    info = wait_ready()
    for name, images, prompt in SW2:
        run(info, images, prompt, name, seed=8801)
    for name, images, prompt in HILL:
        run(info, images, prompt, name, seed=8802)


if __name__ == '__main__':
    main()

