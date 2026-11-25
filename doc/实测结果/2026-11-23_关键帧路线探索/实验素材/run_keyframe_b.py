"""关键帧对照 B 组：更严格地要求“不改动背景”，检验场景能不能被锁住。

在 A 组（keyframe_image_flux3_klein_distilled_t2i_00001_.png）基础上只改提示词。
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


def get(url, timeout=60):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


PROMPT = (
    'Picture 1 is the location and the background plate. Do not change Picture 1 outside the two people: '
    'keep the same empty hillside, the same grass in the foreground, the same pale-yellow forest, the same '
    'lake, the same wooden cabin and the same fishing pier, the same soft afternoon light and the same '
    'colour temperature. Do not add a city, a skyline, buildings, roads, birds or any new landscape element. '
    'Only add the two people from Picture 2 and Picture 3: the man from Picture 2 stands on the left of the '
    'grass path in three-quarter view, the woman from Picture 3 stands three steps away facing him; both '
    'medium shot at eye level, feet on the same grass, correct scale and perspective. '
    'Photorealistic live-action film frame, no text, no watermark, no caption.'
)


def main():
    info = get(COMFY + '/object_info')
    with open(WF_PATH, 'r', encoding='utf-8') as f:
        workflow = json.load(f)
    workflow = inject(workflow, PROMPT, '', 'eks_scene_hill.png', megapixels=2.0,
                      aspect='16:9 (Widescreen)')
    by_id = {n['id']: n for n in workflow['nodes']}
    by_id[133]['widgets_values'][0] = 'eks_scene_hill.png'
    by_id[147]['widgets_values'][0] = 'eks_char_mark.png'
    by_id[148]['widgets_values'][0] = 'eks_char_julie.png'
    by_id[148]['mode'] = 0
    by_id[149]['widgets_values'][0] = 'eks_scene_hill.png'
    by_id[149]['mode'] = 0
    by_id[28]['widgets_values'][0] = PROMPT
    overrides = {
        'UNETLoader': {'unet_name': 'flux3-image-klein-bf16.safetensors'},
        'CLIPLoader': {'clip_name': 'qwen3vl_4b_int8_convrot.safetensors'},
        'VAELoader': {'vae_name': 'flux2-vae.safetensors'},
    }
    compiled = compile_image(workflow, info, overrides=overrides)
    graph = randomize_seeds(compiled['graph'])
    data = json.dumps({'prompt': graph, 'client_id': uuid.uuid4().hex}).encode('utf-8')
    req = urllib.request.Request(COMFY + '/prompt', data=data,
                                 headers={'Content-Type': 'application/json'})
    prompt_id = json.loads(urllib.request.urlopen(req, timeout=120).read())['prompt_id']
    print('prompt_id:', prompt_id)
    start = time.time()
    while time.time() - start < 1800:
        h = get(COMFY + '/history/' + prompt_id)
        if prompt_id in h:
            break
        time.sleep(5)
    hist = h[prompt_id]
    print('status:', (hist.get('status') or {}).get('status_str'))
    for node_id, out in (hist.get('outputs') or {}).items():
        for img in out.get('images') or []:
            q = urllib.parse.urlencode({'filename': img['filename'],
                                        'subfolder': img.get('subfolder', ''),
                                        'type': img.get('type', 'output')})
            blob = urllib.request.urlopen(COMFY + '/view?' + q, timeout=120).read()
            path = os.path.join(OUT_DIR, 'keyframeB_' + img['filename'])
            with open(path, 'wb') as f:
                f.write(blob)
            print('saved:', path)


if __name__ == '__main__':
    main()
