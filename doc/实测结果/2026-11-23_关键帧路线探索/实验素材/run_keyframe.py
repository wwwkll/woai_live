"""生成一张“人物合成进场景”的关键帧对照图（FLUX.3 Klein 多图编辑）。

用法：& 'D:\\ComfyUI-aki-v1.5\\python\\python.exe' run_keyframe.py
只读平台资产，输出写到本目录。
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


def post(url, payload, timeout=120):
    data = json.dumps(payload).encode('utf-8')
    req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


def wait_ready(deadline=600):
    start = time.time()
    while time.time() - start < deadline:
        try:
            info = get(COMFY + '/object_info', timeout=30)
            if info:
                return info
        except Exception:
            pass
        time.sleep(3)
    raise SystemExit('ComfyUI 未就绪')


PROMPT = (
    'Picture 1 is an empty hilltop lookout in soft September afternoon light: a pale-yellow autumn '
    'forest below the summit, a small lake with a cabin and a fishing pier in the distance. '
    'Add the two people from Picture 2 and Picture 3 into Picture 1 as a keyframe for a film shot: '
    'a middle-aged man on the left of the grass path, seen in three-quarter view, hands relaxed at his '
    'sides; a young woman standing three steps away facing him; both medium shot, eye level, full body '
    'readable, consistent scale and perspective with Picture 1. Keep the hilltop, the path, the lake, the '
    'cabin and the fishing pier exactly as in Picture 1, same light direction and colour temperature. '
    'Photorealistic live-action frame, no text, no watermark.'
)


def main():
    info = wait_ready()
    with open(WF_PATH, 'r', encoding='utf-8') as f:
        workflow = json.load(f)

    workflow = inject(workflow, PROMPT, '', 'eks_scene_hill.png', megapixels=2.0,
                      aspect='16:9 (Widescreen)')

    # 手工指定三张参考：1=场景，2=男主，3=女主（第三张原本被静音，这里启用）。
    by_id = {n['id']: n for n in workflow['nodes']}
    by_id[133]['widgets_values'][0] = 'eks_scene_hill.png'
    by_id[147]['widgets_values'][0] = 'eks_char_mark.png'
    by_id[148]['widgets_values'][0] = 'eks_char_julie.png'
    by_id[148]['mode'] = 0
    # 第 4 槽被静音但在链路上，编译要求启用；给它同一张场景图，避免缺失。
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
    print('graph nodes:', len(graph), 'output:', compiled['output_node'])

    client = uuid.uuid4().hex
    res = post(COMFY + '/prompt', {'prompt': graph, 'client_id': client})
    prompt_id = res.get('prompt_id')
    print('prompt_id:', prompt_id, 'queued:', res.get('number'))

    start = time.time()
    history = None
    while time.time() - start < 1800:
        try:
            h = get(COMFY + '/history/' + prompt_id, timeout=60)
        except Exception as exc:
            print('history err', exc)
            h = {}
        if prompt_id in h:
            history = h[prompt_id]
            break
        time.sleep(5)
    if history is None:
        raise SystemExit('生成超时')

    status = (history.get('status') or {})
    print('status:', status.get('status_str'), 'completed:', status.get('completed'))
    if status.get('status_str') == 'error':
        print(json.dumps(status, ensure_ascii=False)[:2000])
        raise SystemExit('执行失败')

    saved = []
    for node_id, out in (history.get('outputs') or {}).items():
        for img in out.get('images') or []:
            query = urllib.parse.urlencode({'filename': img['filename'],
                                            'subfolder': img.get('subfolder', ''),
                                            'type': img.get('type', 'output')})
            data = urllib.request.urlopen(COMFY + '/view?' + query, timeout=120).read()
            path = os.path.join(OUT_DIR, 'keyframe_' + img['filename'])
            with open(path, 'wb') as f:
                f.write(data)
            saved.append(path)
    print('saved:', saved)


if __name__ == '__main__':
    main()
