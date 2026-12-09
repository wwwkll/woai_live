# -*- coding: utf-8 -*-
"""H3-Image 测试：有场景底图时直接加人（对应「参考生图加人」这条工作流）。

场景底图用前面白模生图产出的成品教室空景，人物用定妆照。
本轮验证三件事：
  W1 一张场景底图 + 一张定妆照，把人加进去
  W2 一张场景底图 + 两张定妆照，两人同场
  W3 一张场景底图 + 文字指定站位，不加定妆照
"""
import hashlib
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

COMFY = 'http://127.0.0.1:8190'
T = os.environ['TEMP']
CH = r'D:\ComfyUI-aki-v1.5\input'
OUT = os.path.join(T, 'addpeople_out')
W, H = 2560, 1440
SEED = 20261125

BASE = r'C:\Users\j\AppData\Local\Temp\dsh-nAj4Ki\probe_out\K0.png'
P1 = rf'{CH}\角色_严东兴.png'
P2 = rf'{CH}\角色_同班同学.png'

LEAD = '图1 是一间已经拍好的教室剧照，请在这张照片里加入人物，场景本身不要重画：'

W1 = (
    LEAD +
    '一个穿黑色立领中山装的中年男老师走进画面，站在黑板前的讲台上、'
    '身体略微转向镜头，双手自然垂在身侧，脸和发型严格照图2。'
    '只锁图2 的长相和服装，不要照搬图2 的构图和背景。'
    '教室里趴着睡觉的学生保持原样，不进也不减。'
)
W2 = (
    LEAD +
    '一个穿黑色立领中山装的中年男老师站在黑板前的讲台旁，正对镜头；'
    '前排靠过道的座位上坐着一个穿深蓝校服的男学生，抬头看向讲台。'
    '男老师的脸和发型严格照图2，男学生的脸照图3。'
    '两人的长相和服装只锁图2、图3，不要照搬这两张的构图和背景。'
    '其他趴着睡觉的学生保持原样。'
)
W3 = (
    LEAD +
    '画面中间那条过道上，一个穿黑色立领中山装的中年男老师正朝镜头走来，'
    '全身入画、双脚踩在地面上，脸转向画面右侧。'
    '教室里趴着睡觉的学生保持原样，不进也不减。'
)

CASES = [
    ('W1', '场景底图 + 一张定妆照', W1, [BASE, P1]),
    ('W2', '场景底图 + 两张定妆照', W2, [BASE, P1, P2]),
    ('W3', '场景底图 + 只用文字指定', W3, [BASE]),
]


def get_json(r, timeout=120):
    with urllib.request.urlopen(COMFY + r, timeout=timeout) as res:
        return json.loads(res.read().decode('utf-8'))


def post_json(r, p, timeout=180):
    body = json.dumps(p, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(COMFY + r, data=body, method='POST')
    req.add_header('Content-Type', 'application/json')
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.loads(res.read().decode('utf-8'))


def upload(path):
    name = hashlib.sha256(open(path, 'rb').read()).hexdigest()[:16] + os.path.splitext(path)[1].lower()
    b = '----ap' + uuid.uuid4().hex
    head = ('--%s\r\nContent-Disposition: form-data; name="image"; filename="%s"\r\n'
            'Content-Type: image/png\r\n\r\n' % (b, name)).encode('utf-8')
    tail = ('\r\n--%s\r\nContent-Disposition: form-data; name="type"\r\n\r\ninput\r\n'
            '--%s\r\nContent-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
            '--%s--\r\n' % (b, b, b)).encode('utf-8')
    data = head + open(path, 'rb').read() + tail
    req = urllib.request.Request(COMFY + '/upload/image', data=data, method='POST')
    req.add_header('Content-Type', 'multipart/form-data; boundary=' + b)
    with urllib.request.urlopen(req, timeout=300) as res:
        return json.loads(res.read().decode('utf-8')).get('name')


def build(prompt, names):
    g = {
        '1': {'class_type': 'UNETLoader', 'inputs': {
            'unet_name': 'minimax_h3_image_pruned_w4a8.safetensors', 'weight_dtype': 'default'}},
        '2': {'class_type': 'CLIPLoader', 'inputs': {
            'clip_name': 'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors',
            'type': 'minimax', 'device': 'default'}},
        '3': {'class_type': 'VAELoader', 'inputs': {'vae_name': 'minimax_h3_image_vae_fp16.safetensors'}},
        '4': {'class_type': 'MiniMaxH3ImageConditioning', 'inputs': {
            'clip': ['2', 0], 'vae': ['3', 0], 'prompt': prompt, 'width': W, 'height': H}},
        '6': {'class_type': 'ConditioningZeroOut', 'inputs': {'conditioning': ['4', 0]}},
        '7': {'class_type': 'KSampler', 'inputs': {
            'model': ['1', 0], 'positive': ['4', 0], 'negative': ['6', 0],
            'latent_image': ['4', 1], 'seed': SEED, 'steps': 6, 'cfg': 1,
            'sampler_name': 'euler_ancestral', 'scheduler': 'sgm_uniform', 'denoise': 1}},
        '8': {'class_type': 'VAEDecode', 'inputs': {'samples': ['7', 0], 'vae': ['3', 0]}},
        '9': {'class_type': 'SaveImage', 'inputs': {'images': ['8', 0], 'filename_prefix': 'addpeople/w'}},
    }
    for i, nm in enumerate(names):
        nid = str(20 + i)
        g[nid] = {'class_type': 'LoadImage', 'inputs': {'image': nm}}
        g['4']['inputs']['images.image_%d' % i] = [nid, 0]
    return g


def run(cid, note, prompt, files):
    for p in files:
        if not os.path.exists(p):
            print('[%s] 缺素材 %s' % (cid, p))
            return
    names = [upload(p) for p in files]
    pid = str(uuid.uuid4())
    try:
        post_json('/prompt', {'prompt': build(prompt, names), 'prompt_id': pid, 'client_id': 'addpeople'})
    except urllib.error.HTTPError as exc:
        print('[%s] 提交失败 %s: %s' % (cid, exc.code, exc.read().decode('utf-8')[:600]))
        return
    print('[%s] 已提交 %s' % (cid, note), flush=True)
    os.makedirs(OUT, exist_ok=True)
    started, deadline = time.time(), time.time() + 1800
    while time.time() < deadline:
        time.sleep(5)
        item = (get_json('/history/' + pid) or {}).get(pid)
        if not item:
            continue
        st = item.get('status') or {}
        if st.get('status_str') == 'error':
            print('[%s] 失败' % cid)
            return
        if st.get('completed'):
            for node in (item.get('outputs') or {}).values():
                for f in node.get('images', []):
                    q = urllib.parse.urlencode({'filename': f['filename'],
                                                'subfolder': f.get('subfolder', ''),
                                                'type': f.get('type', 'output')})
                    with urllib.request.urlopen(COMFY + '/view?' + q, timeout=600) as res:
                        blob = res.read()
                    open(os.path.join(OUT, '%s.png' % cid), 'wb').write(blob)
                    print('[%s] 完成 %.0f 秒' % (cid, time.time() - started), flush=True)
            return
    print('[%s] 超时' % cid)


if __name__ == '__main__':
    for c in CASES:
        run(*c)
