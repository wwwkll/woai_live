"""复杂场景测试：同一间教室、老师讲课、多名学生，三个机位。

输入：空教室（案例素材）+ 银发男生定妆拼板 + 紫发女生定妆拼板。
目的：检验“人物合成关键帧”在多人物、有背景人群的复杂场景里还成不成立。
"""
import json
import os
import sys
import time
import urllib.request
import urllib.parse
import uuid

COMFY = 'http://127.0.0.1:8190'
WF_PATH = r'C:\models\minimax\flux3_klein_base_bf16_mi2i.json'
OUT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, r'C:\woai_live')

from backend.drama.image_workflow import inject, compile_image, randomize_seeds  # noqa: E402


def get(url, timeout=120):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


BASE = (
    'Picture 1 is the empty classroom plate: a Japanese high-school classroom with big windows along the '
    'left wall letting in soft afternoon sunlight, a green blackboard across the front wall, rows of wooden '
    'desks and chairs with metal legs, school bags hanging on the desk sides, a clock and framed calligraphy '
    'above the blackboard. Keep the classroom exactly as in Picture 1: same window position, same blackboard, '
    'same desk rows, same floor, same light direction and colour temperature. Do not add windows, doors, '
    'blackboards, plants or any new furniture. The boy from Picture 2 has silver-grey messy hair, a white '
    'short-sleeved shirt, a dark navy tie and grey trousers. The girl from Picture 3 has long violet-purple '
    'hair with bangs and a white lace dress. Photorealistic live-action film frame, no text, no watermark.'
)

SHOTS = [
    ('01_wide', 'Shot 1, wide establishing shot from the back of the classroom at eye level: an adult male '
                'teacher in his forties, short dark hair, light blue shirt and dark trousers, stands at the '
                'blackboard facing the class with one hand raised as he speaks. About ten anonymous students '
                'in white shirts sit at the desks in rows, seen from behind and in three-quarter view. The boy '
                'from Picture 2 sits at a front-row desk on the left side of the aisle, taking notes; the girl '
                'from Picture 3 sits one desk behind him on the right side of the aisle, looking up at the '
                'teacher.'),
    ('02_ots', 'Shot 2, over-the-shoulder medium shot from behind the teacher on the right side: his shoulder '
               'and the side of his head in the near foreground, the class in front of him; the boy from '
               'Picture 2 in the middle distance at his desk, face readable, and the girl from Picture 3 one '
               'desk behind him, both in the same seats. A few anonymous students sit further back.'),
    ('03_closeup', 'Shot 3, medium close-up at eye level of the girl from Picture 3 at her desk: she looks up '
                   'toward the teacher, lips slightly parted, the boy from Picture 2 partly visible out of '
                   'focus in the left foreground, classroom desks and window light behind her.'),
]


def run(info, workflow, name, shot_text):
    text = BASE + shot_text
    wf = inject(workflow, text, '', 'eks_classroom.png', megapixels=2.0,
                aspect='16:9 (Widescreen)')
    by_id = {n['id']: n for n in wf['nodes']}
    by_id[133]['widgets_values'][0] = 'eks_classroom.png'
    by_id[147]['widgets_values'][0] = 'eks_boy.png'
    by_id[148]['widgets_values'][0] = 'eks_girl.png'
    by_id[148]['mode'] = 0
    by_id[149]['widgets_values'][0] = 'eks_classroom.png'
    by_id[149]['mode'] = 0
    by_id[28]['widgets_values'][0] = text
    overrides = {
        'UNETLoader': {'unet_name': 'flux3-image-klein-bf16.safetensors'},
        'CLIPLoader': {'clip_name': 'qwen3vl_4b_int8_convrot.safetensors'},
        'VAELoader': {'vae_name': 'flux2-vae.safetensors'},
    }
    graph = randomize_seeds(compile_image(wf, info, overrides=overrides)['graph'])
    payload = json.dumps({'prompt': graph, 'client_id': uuid.uuid4().hex}).encode('utf-8')
    req = urllib.request.Request(COMFY + '/prompt', data=payload,
                                 headers={'Content-Type': 'application/json'})
    prompt_id = json.loads(urllib.request.urlopen(req, timeout=120).read())['prompt_id']
    start = time.time()
    while time.time() - start < 1800:
        h = get(COMFY + '/history/' + prompt_id)
        if prompt_id in h:
            break
        time.sleep(5)
    hist = h[prompt_id]
    status = (hist.get('status') or {}).get('status_str')
    files = []
    for _n, out in (hist.get('outputs') or {}).items():
        for img in out.get('images') or []:
            q = urllib.parse.urlencode({'filename': img['filename'],
                                        'subfolder': img.get('subfolder', ''),
                                        'type': img.get('type', 'output')})
            blob = urllib.request.urlopen(COMFY + '/view?' + q, timeout=120).read()
            path = os.path.join(OUT_DIR, 'classroom_' + name + '.png')
            with open(path, 'wb') as f:
                f.write(blob)
            files.append(path)
    print(name, status, files, flush=True)


def main():
    info = get(COMFY + '/object_info')
    with open(WF_PATH, 'r', encoding='utf-8') as f:
        workflow = json.load(f)
    for name, text in SHOTS:
        run(info, workflow, name, text)


if __name__ == '__main__':
    main()
