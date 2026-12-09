# -*- coding: utf-8 -*-
"""Qwen-Image 2.1 Turbo 9 步 图像编辑：按整合工作流的编辑组结构直接提交。

节点结构照搬用户工作流里 Qwen-image21-图像编辑 组：
UNET(turbo) → QwenImage21Cache → CFGGuider(cfg=1)
TextEncodeQwenImage21(带参考图) → positive/negative/latent
RandomNoise + KSamplerSelect(euler) + ManualSigmas(9 步) → SamplerCustomAdvanced → VAEDecode → SaveImage
提示词增强器（pe 模型）本机没有，按用户要求由本地大模型按它的规则直接写完整指令。
"""
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

COMFY = 'http://127.0.0.1:8190'
TEMP = os.environ['TEMP']
OUT = os.path.join(TEMP, 'qwen21_edit')
SIGMAS = '1.0, 0.978453, 0.954180, 0.926626, 0.895080, 0.845148, 0.704534, 0.414568, 0.150000, 0'


def get_json(route, timeout=120):
    with urllib.request.urlopen(COMFY + route, timeout=timeout) as res:
        return json.loads(res.read().decode('utf-8'))


def upload(path):
    name = hashlib.sha256(open(path, 'rb').read()).hexdigest()[:16] + os.path.splitext(path)[1].lower()
    boundary = '----q21' + uuid.uuid4().hex
    head = ('--%s\r\nContent-Disposition: form-data; name="image"; filename="%s"\r\n'
            'Content-Type: image/png\r\n\r\n' % (boundary, name)).encode('utf-8')
    tail = ('\r\n--%s\r\nContent-Disposition: form-data; name="type"\r\n\r\ninput\r\n'
            '--%s\r\nContent-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
            '--%s--\r\n' % (boundary, boundary, boundary)).encode('utf-8')
    data = head + open(path, 'rb').read() + tail
    req = urllib.request.Request(COMFY + '/upload/image', data=data, method='POST')
    req.add_header('Content-Type', 'multipart/form-data; boundary=' + boundary)
    with urllib.request.urlopen(req, timeout=180) as res:
        return json.loads(res.read().decode('utf-8')).get('name')


def build(source_image, prompt, prefix, seed=None, scale=True, resolution=1024, megapixels=1):
    seed = seed if seed is not None else uuid.uuid4().int % (2 ** 50)
    source = {'class_type': 'ImageScaleToTotalPixels', 'inputs': {
        'image': ['5', 0], 'upscale_method': 'lanczos', 'megapixels': megapixels,
        'resolution_steps': 32}} if scale else None
    image_input = ['6', 0] if scale else ['5', 0]
    graph = {
        '1': {'class_type': 'UNETLoader', 'inputs': {
            'unet_name': 'qwen_image_2.1_turbo_int8_convrot.safetensors', 'weight_dtype': 'default'}},
        '2': {'class_type': 'CLIPLoader', 'inputs': {
            'clip_name': 'qwen3vl_8b_int8_convrot.safetensors', 'type': 'qwen_image', 'device': 'default'}},
        '3': {'class_type': 'VAELoader', 'inputs': {'vae_name': 'qwen_image_2.1_vae_bf16.safetensors'}},
        '4': {'class_type': 'QwenImage21Cache', 'inputs': {
            'model': ['1', 0], 'device': 'auto', 'dtype': 'default'}},
        '5': {'class_type': 'LoadImage', 'inputs': {'image': source_image}},
        '7': {'class_type': 'TextEncodeQwenImage21', 'inputs': {
            'clip': ['2', 0], 'prompt': prompt, 'negative_prompt': '', 'resolution': resolution,
            'images.image_1': image_input, 'vae': ['3', 0]}},
        '8': {'class_type': 'CFGGuider', 'inputs': {
            'model': ['4', 0], 'positive': ['7', 0], 'negative': ['7', 1], 'cfg': 1}},
        '9': {'class_type': 'RandomNoise', 'inputs': {'noise_seed': seed}},
        '10': {'class_type': 'KSamplerSelect', 'inputs': {'sampler_name': 'euler'}},
        '11': {'class_type': 'ManualSigmas', 'inputs': {'sigmas': SIGMAS}},
        '12': {'class_type': 'SamplerCustomAdvanced', 'inputs': {
            'noise': ['9', 0], 'guider': ['8', 0], 'sampler': ['10', 0],
            'sigmas': ['11', 0], 'latent_image': ['7', 2]}},
        '13': {'class_type': 'VAEDecode', 'inputs': {'samples': ['12', 0], 'vae': ['3', 0]}},
        '14': {'class_type': 'SaveImage', 'inputs': {'images': ['13', 0], 'filename_prefix': prefix}},
    }
    if source:
        graph['6'] = source
    return graph


def submit(graph, tag):
    pid = str(uuid.uuid4())
    body = json.dumps({'prompt': graph, 'prompt_id': pid, 'client_id': 'qwen21-edit'}).encode('utf-8')
    req = urllib.request.Request(COMFY + '/prompt', data=body, method='POST')
    req.add_header('Content-Type', 'application/json')
    try:
        with urllib.request.urlopen(req, timeout=120) as res:
            got = json.loads(res.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        print('[%s] 提交被拒 %s: %s' % (tag, exc.code, exc.read().decode('utf-8')[:1200]), flush=True)
        return None
    keys = [k for k in (got.get('node_errors') or {}) if got['node_errors'][k]]
    if keys:
        print('[%s] 节点错误: %s' % (tag, json.dumps(got['node_errors'], ensure_ascii=False)[:1500]), flush=True)
    print('[%s] 已提交 %s' % (tag, got.get('prompt_id') or pid), flush=True)
    return got.get('prompt_id') or pid


def wait(pid, tag, timeout=900):
    deadline = time.time() + timeout
    started = time.time()
    while time.time() < deadline:
        time.sleep(3)
        item = (get_json('/history/' + pid) or {}).get(pid)
        if not item:
            continue
        status = item.get('status') or {}
        if status.get('status_str') == 'error':
            print('[%s] 失败: %s' % (tag, json.dumps(status, ensure_ascii=False)[:1500]), flush=True)
            return None
        if status.get('completed'):
            print('[%s] 完成 %.0f 秒' % (tag, time.time() - started), flush=True)
            return item.get('outputs') or {}
    print('[%s] 超时' % tag, flush=True)
    return None


def download(outputs, tag):
    os.makedirs(OUT, exist_ok=True)
    saved = []
    for node in outputs.values():
        for f in node.get('images', []):
            query = urllib.parse.urlencode({'filename': f['filename'],
                                            'subfolder': f.get('subfolder', ''),
                                            'type': f.get('type', 'output')})
            with urllib.request.urlopen(COMFY + '/view?' + query, timeout=300) as res:
                blob = res.read()
            dst = os.path.join(OUT, '%s.png' % tag)
            open(dst, 'wb').write(blob)
            saved.append(dst)
            print('[%s] -> %s (%d 字节)' % (tag, dst, len(blob)), flush=True)
    return saved


def run(source_path, prompt, tag, prefix, scale=True, resolution=1024, megapixels=1):
    uploaded = upload(source_path)
    print('[%s] 底图已上传 %s' % (tag, uploaded), flush=True)
    graph = build(uploaded, prompt, prefix, scale=scale, resolution=resolution,
                  megapixels=megapixels)
    pid = submit(graph, tag)
    if not pid:
        return None
    outputs = wait(pid, tag)
    if outputs is None:
        return None
    return download(outputs, tag)


if __name__ == '__main__':
    cfg = json.load(open(sys.argv[1], encoding='utf-8'))
    for item in cfg:
        run(item['source'], item['prompt'], item['tag'], item['prefix'],
            scale=item.get('scale', True), resolution=item.get('resolution', 1024),
            megapixels=item.get('megapixels', 1))
