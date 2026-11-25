"""多帧关键帧链测试：同一场景、同一批人、三个不同机位，检验“图+描述→多张连贯关键帧”。

输入：山景空景 + 马克定妆拼板 + 朱莉定妆拼板（平台现有素材）。
输出：storyboard_01_wide.png / _02_ots.png / _03_closeup.png
每一张都用同一张空景作画布、同两张定妆图作参考，只改机位与构图描述。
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
    'Picture 1 is the location plate: an empty hilltop lookout in soft September afternoon light, '
    'pale-yellow autumn forest below, a small lake with a wooden cabin and a fishing pier in the distance. '
    'Do not change Picture 1 outside of the two people: keep the same grass, the same forest, the same lake, '
    'the same cabin, the same pier, the same light direction and colour temperature. Do not add cities, '
    'buildings, roads, birds or any new landscape element. '
    'The man from Picture 2 wears the same brown tweed suit and has the same wavy greying hair; the woman '
    'from Picture 3 wears the same white lace dress and has the same long blonde hair. '
    'Photorealistic live-action film frame, no text, no watermark. '
)

SHOTS = [
    ('01_wide', 'Shot 1, wide two-shot from eye level: both people stand on the grass path in the middle '
                'distance, the man on the left facing right, the woman on the right facing left, full bodies '
                'readable, the lake and cabin visible behind them.'),
    ('02_ots', 'Shot 2, over-the-shoulder medium shot from behind the woman: her shoulder and hair in the '
               'near foreground on the right edge, the man facing camera three steps away, waist-up, his face '
               'readable, the forest and lake softly out of focus behind him.'),
    ('03_closeup', 'Shot 3, tight close-up on the woman at eye level: her face fills the middle of the frame, '
                   'soft afternoon light from frame left, the hillside grass out of focus behind her.'),
]


def run(info, workflow, name, shot_text):
    wf = inject(workflow, BASE + shot_text, '', 'eks_scene_hill.png', megapixels=2.0,
                aspect='16:9 (Widescreen)')
    by_id = {n['id']: n for n in wf['nodes']}
    by_id[133]['widgets_values'][0] = 'eks_scene_hill.png'
    by_id[147]['widgets_values'][0] = 'eks_char_mark.png'
    by_id[148]['widgets_values'][0] = 'eks_char_julie.png'
    by_id[148]['mode'] = 0
    by_id[149]['widgets_values'][0] = 'eks_scene_hill.png'
    by_id[149]['mode'] = 0
    by_id[28]['widgets_values'][0] = BASE + shot_text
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
    for _node, out in (hist.get('outputs') or {}).items():
        for img in out.get('images') or []:
            q = urllib.parse.urlencode({'filename': img['filename'],
                                        'subfolder': img.get('subfolder', ''),
                                        'type': img.get('type', 'output')})
            blob = urllib.request.urlopen(COMFY + '/view?' + q, timeout=120).read()
            path = os.path.join(OUT_DIR, 'storyboard_' + name + '.png')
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
