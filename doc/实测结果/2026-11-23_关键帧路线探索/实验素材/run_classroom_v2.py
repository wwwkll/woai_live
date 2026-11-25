"""教室场景重做：先定“房间母版”，再按母版逐镜生成。

母版（M0）：相机在教室后左角，朝前墙。前墙=黑板+讲台（偏左），右墙=高窗+午后硬光，后墙=绿门；
           老师站讲台后，孟超坐最后一排靠右窗（画面右前）。

六镜全部以母版为图 1（锁定房间几何），再按分镜换机位描述，不从上一张链式。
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


def run(info, images, prompt, out_name, seed=7777):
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
               'inputs': {'model': ['10', 0], 'seed': seed, 'steps': 4, 'cfg': 1.0,
                          'sampler_name': 'euler', 'scheduler': 'simple',
                          'positive': ['11', 0], 'negative': ['13', 0],
                          'latent_image': ['8', 0], 'denoise': 1.0}},
        '14': {'class_type': 'VAEDecode', 'inputs': {'samples': ['12', 0], 'vae': ['4', 0]}},
        '15': {'class_type': 'SaveImage',
               'inputs': {'images': ['14', 0], 'filename_prefix': 'cr'}},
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
    started = time.time()
    prompt_id = post(COMFY + '/prompt', {'prompt': g, 'client_id': uuid.uuid4().hex})['prompt_id']
    hist = None
    while time.time() - started < 3600:
        h = get(COMFY + '/history/' + prompt_id)
        if prompt_id in h:
            hist = h[prompt_id]
            break
        time.sleep(3)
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
            shutil.copyfile(path, os.path.join(INPUT_DIR, out_name + '.png'))
            return path
    return None


ROOM = (
    'ROOM ANCHOR — this cannot change between shots: the green blackboard is on the FRONT wall (seen at '
    'the far end, slightly left of frame centre), the low wooden podium stands right in front of it, the '
    'right-hand wall is a row of tall windows with hard golden afternoon sunlight coming in, the back wall '
    'has a green door, and worn wooden desks stand in straight rows facing the blackboard. '
)

UNIFORM = (
    'The students wear navy-blue track uniforms with white collar stripes at the neck; exactly the seated '
    'students already in frame, nobody standing unless the shot says so. '
)

MASTER = (
    'Build the establishing wide shot of this classroom, camera at the back-left corner at eye level, '
    'looking toward the front wall. ' + ROOM +
    'In the room: a middle-aged Chinese male teacher in his forties, short black hair, plain black jacket, '
    'stands behind the podium facing the class (Picture 2 is his character sheet). There is exactly ONE adult in the room, the teacher; every other person is a seated student in navy uniform — never a second adult, never a second standing man. A teenage boy with messy '
    'black hair, about 17, sits at the LAST ROW by the right-hand windows, in the near right foreground, '
    'seen from behind at three-quarter angle over his desk (Picture 3 is his character sheet). About a dozen '
    'anonymous students sit in the other desks, several slumped asleep on their desks. ' + UNIFORM +
    'Photorealistic live-action film frame, natural window light, 16:9.'
)

S01 = (
    'Same camera as Picture 1: from the back-left corner of the classroom, at eye level, looking toward the '
    'front wall. In the very near foreground the backs of two classmates heads are slumped asleep over their '
    'desks. ' + ROOM +
    'At the front, the teacher from Picture 2 stands behind the podium holding up a small monstrous skull '
    'specimen in one hand and a polished alloy blade in the other, scanning the classroom; most students are '
    'slumped asleep, a few prop their heads on one hand. The boy who sat at the last row by the windows '
    'lies face-down across his own desk on the right. ' + UNIFORM +
    'Keep the room exactly as Picture 1, same desks, same windows, same light. Photorealistic live-action '
    'film frame, 16:9.'
)

S02 = (
    'Camera has moved closer: a medium close-up of the podium from a slightly low angle, the blackboard '
    'filling the wall behind. ' + ROOM +
    'The teacher from Picture 2 stands behind the podium as in Picture 1, alone (exactly one adult in the room), holding the small monstrous skull '
    'specimen up high in one hand and the alloy blade in the other, the blade catching a hard highlight, his '
    'eyes sweeping from the left rows to the right rows and finding nobody looking, mouth pressed down. '
    'Do not move the blackboard, podium, desks or windows. Photorealistic live-action film frame, 16:9.'
)

S03 = (
    'Camera has moved to the last row by the right-hand windows: a close shot from behind and slightly to the '
    'side of the teenage boy from Picture 2 at his desk, his nape, the wooden desk surface and the chair '
    'back in frame, shallow depth of field, the window light hard from the right, the blackboard far away on '
    'the left. ' + ROOM +
    'The boy jerks awake: shoulder and back snapping up, his face lifting out of the crook of his arm, a red '
    'sleep crease pressed from cheekbone to ear, eyes unfocused, first on the desk then toward the window. '
    'He stays in his own seat at the last row. Photorealistic live-action film frame, 16:9.'
)

S04 = (
    'Reverse angle: the camera is now at the front of the classroom, on the left side of the podium, at '
    'standing height, looking back toward the seated class. ' + ROOM +
    'The teacher from Picture 2 stands frozen at the podium, specimen still raised, and he is the only adult in the room. The seated students, '
    'still in their own desks, turn their heads and upper bodies toward the last row by the windows: some '
    'laughing, some whispering, some exchanging glances. Nobody stands up, nobody leaves a desk. Keep the '
    'same desk rows, the same green blackboard behind the camera edge, the same windows along the right '
    'wall, the same light. Photorealistic live-action film frame, 16:9.'
)

S06 = (
    'Camera has moved right up to the blackboard: a straight-on close shot of the green blackboard on the '
    'front wall, filling the frame. ' + ROOM +
    'The board is covered with chalk drawings of blade-force diagrams and physics formulas, and in the middle '
    'a red chalk slogan written in clear simplified Chinese characters: "决战高考50天" with a second line '
    '"好好学习 天天向上". The red chalk stroke is fresher than the white formulas, chalk dust floats in the '
    'sunbeam from the right-hand windows, the wooden podium edge is visible at the bottom of frame. All '
    'writing on the board must be simplified Chinese characters, no English words. No people. '
    'Photorealistic live-action film frame, 16:9.'
)

S08 = (
    'Camera at the last row by the windows, over the shoulder and past the top of the head of the teenage boy '
    'from Picture 2, who sits at his desk: the middle-aged teacher from Picture 3 — the only adult in the room — has walked over and fills '
    'most of the frame, both hands planted on the boy desk edge, leaning down and staring at him; the boy '
    'tilts his head up, throat moving, mouth opening. Slightly below the teachers eye line, looking up. '
    + ROOM +
    'Keep the same desk rows, the same windows on the right, the same blackboard far behind the teacher. '
    'Exactly two people in frame. Photorealistic live-action film frame, 16:9.'
)


def main():
    info = wait_ready()
    m0 = run(info, ['sw2_class_back.png', 'sw2_yandongxing.png', 'sw2_mengchao.png'], MASTER,
             'cr_master', seed=7101)
    print('master ->', m0, flush=True)
    if not m0:
        return
    shutil.copyfile(m0, os.path.join(INPUT_DIR, 'cr_master.png'))
    shots = [
        ('cr_s01', ['cr_master.png', 'sw2_yandongxing.png', 'sw2_classmates.png'], S01),
        ('cr_s02', ['cr_master.png', 'sw2_yandongxing.png'], S02),
        ('cr_s03', ['cr_master.png', 'sw2_mengchao.png'], S03),
        ('cr_s04', ['cr_master.png', 'sw2_yandongxing.png', 'sw2_classmates.png'], S04),
        ('cr_s06', ['cr_master.png'], S06),
        ('cr_s08', ['cr_master.png', 'sw2_mengchao.png', 'sw2_yandongxing.png'], S08),
    ]
    for name, images, prompt in shots:
        run(info, images, prompt, name, seed=7102)


if __name__ == '__main__':
    main()
