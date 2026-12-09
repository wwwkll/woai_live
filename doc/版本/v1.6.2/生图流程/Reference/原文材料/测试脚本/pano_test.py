# -*- coding: utf-8 -*-
"""H3-Image 白模全景生图测试。

思路：一张 360 全景定下整个房间，再从全景切出不同朝向的普通镜头，
检验能否靠全景解决多机位空间一致性问题。

用法：
  python pano_test.py --list
  python pano_test.py --submit
  python pano_test.py --slice <生成的全景.png>   按朝向切镜头
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

COMFY = 'http://127.0.0.1:8190'
S = r'C:\woai_live\blockout-studio\data\shots'
OUT = os.path.join(os.environ['TEMP'], 'pano_out')
W, H = 4096, 2048  # 2:1 等距柱状，8.4MP，在 16MP 上限内

LEAD = (
    '图1 是一间教室的 360 度全景白模图（等距柱状投影，左右两端首尾相连），'
    '画面里所有东西都是占位用的方块，请完全按图1 的空间结构和物体位置，'
    '重画成一张真实的电影剧照级 360 度全景图：'
)
SCENE = (
    '八十年代中国乡镇中学教室，斑驳发黄的墙面，旧木课桌，深绿色黑板，'
    '窗框是旧白漆木料，水泥地面。'
)
PLACE = (
    '图1 里那块棕色方盒的位置是一张木质讲台；讲台后面墙上是整块深绿色黑板；'
    '红色人形的位置站着一个穿黑色立领中山装的中年男老师；'
    '每一块深蓝色方块的位置都坐着一个穿深蓝校服的学生，'
    '把上半身趴在桌面上、脸埋在双臂里，只有后背和后脑勺可见。'
)
TAIL = (
    '这是一张完整的 360 度全景：左右两端必须是同一个方向的画面、能首尾相接，'
    '不要出现重复的人或重复的课桌，不要出现接缝。'
    '图1 里所有方块都要变成真实的物体，画面里不能保留任何方块。'
)
PROMPT = LEAD + SCENE + PLACE + TAIL

CASES = [
    {'id': 'PN1', 'file': rf'{S}\classroom-pano-equirect-2048x1024.png',
     'note': '带人的白模全景'},
    {'id': 'PN2', 'file': rf'{S}\classroom-pano-empty-equirect-2048x1024.png',
     'note': '空场白模全景'},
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
    b = '----pn' + uuid.uuid4().hex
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


def build(prompt, names, seed=20261125, w=W, h=H):
    g = {
        '1': {'class_type': 'UNETLoader', 'inputs': {
            'unet_name': 'minimax_h3_image_pruned_w4a8.safetensors', 'weight_dtype': 'default'}},
        '2': {'class_type': 'CLIPLoader', 'inputs': {
            'clip_name': 'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors',
            'type': 'minimax', 'device': 'default'}},
        '3': {'class_type': 'VAELoader', 'inputs': {'vae_name': 'minimax_h3_image_vae_fp16.safetensors'}},
        '4': {'class_type': 'MiniMaxH3ImageConditioning', 'inputs': {
            'clip': ['2', 0], 'vae': ['3', 0], 'prompt': prompt, 'width': w, 'height': h}},
        '6': {'class_type': 'ConditioningZeroOut', 'inputs': {'conditioning': ['4', 0]}},
        '7': {'class_type': 'KSampler', 'inputs': {
            'model': ['1', 0], 'positive': ['4', 0], 'negative': ['6', 0],
            'latent_image': ['4', 1], 'seed': seed, 'steps': 6, 'cfg': 1,
            'sampler_name': 'euler_ancestral', 'scheduler': 'sgm_uniform', 'denoise': 1}},
        '8': {'class_type': 'VAEDecode', 'inputs': {'samples': ['7', 0], 'vae': ['3', 0]}},
        '9': {'class_type': 'SaveImage', 'inputs': {'images': ['8', 0], 'filename_prefix': 'pano/pn'}},
    }
    for i, nm in enumerate(names):
        nid = str(20 + i)
        g[nid] = {'class_type': 'LoadImage', 'inputs': {'image': nm}}
        g['4']['inputs']['images.image_%d' % i] = [nid, 0]
    return g


def run(case, seed=20261125):
    if not os.path.exists(case['file']):
        print('[%s] 缺素材' % case['id'])
        return
    nm = upload(case['file'])
    pid = str(uuid.uuid4())
    try:
        post_json('/prompt', {'prompt': build(PROMPT, [nm], seed),
                              'prompt_id': pid, 'client_id': 'pano'})
    except urllib.error.HTTPError as exc:
        print('[%s] 提交失败 %s: %s' % (case['id'], exc.code, exc.read().decode('utf-8')[:800]))
        return
    print('[%s] 已提交' % case['id'], flush=True)
    os.makedirs(OUT, exist_ok=True)
    started, deadline = time.time(), time.time() + 2400
    while time.time() < deadline:
        time.sleep(5)
        item = (get_json('/history/' + pid) or {}).get(pid)
        if not item:
            continue
        st = item.get('status') or {}
        if st.get('status_str') == 'error':
            print('[%s] 失败：%s' % (case['id'], json.dumps(st, ensure_ascii=False)[:800]))
            return
        if st.get('completed'):
            for node in (item.get('outputs') or {}).values():
                for f in node.get('images', []):
                    q = urllib.parse.urlencode({'filename': f['filename'],
                                                'subfolder': f.get('subfolder', ''),
                                                'type': f.get('type', 'output')})
                    with urllib.request.urlopen(COMFY + '/view?' + q, timeout=600) as res:
                        blob = res.read()
                    dst = os.path.join(OUT, '%s.png' % case['id'])
                    open(dst, 'wb').write(blob)
                    print('[%s] 完成 %.0f 秒 -> %s' % (case['id'], time.time() - started, dst), flush=True)
            return
    print('[%s] 超时' % case['id'])


# ---- 从全景切普通镜头 ----
FFMPEG = r'D:\ComfyUI-aki-v1.5\ffmpeg-7.0.2-essentials_build\bin\ffmpeg.exe'
# 水平视场角 60°，输出 16:9。等距柱状图上 60° 对应宽度 = 宽度/6
SLICES = [('front', 0.0), ('right', 90.0), ('back', 180.0), ('left', 270.0)]


def make_slice(pano, name, yaw_deg, hfov_deg=60, out_w=1600, pitch_deg=0.0):
    """等距柱状全景 → 透视镜头（球面重投影，不是横向裁剪）。"""
    import numpy as np
    from PIL import Image

    src = Image.open(pano).convert('RGB')
    arr = np.asarray(src).astype(np.float32)
    ph, pw = arr.shape[:2]

    out_h = int(round(out_w * 9 / 16))
    focal = (out_w / 2) / np.tan(np.radians(hfov_deg) / 2)

    xs = np.arange(out_w) - out_w / 2 + 0.5
    ys = np.arange(out_h) - out_h / 2 + 0.5
    gx, gy = np.meshgrid(xs, ys)
    dx, dy, dz = gx, -gy, np.full_like(gx, focal)

    p = np.radians(pitch_deg)
    dy2 = dy * np.cos(p) - dz * np.sin(p)
    dz2 = dy * np.sin(p) + dz * np.cos(p)

    yw = np.radians(yaw_deg)
    wx = dx * np.cos(yw) + dz2 * np.sin(yw)
    wz = -dx * np.sin(yw) + dz2 * np.cos(yw)
    wy = dy2

    norm = np.sqrt(wx * wx + wy * wy + wz * wz)
    lon = np.arctan2(wx, wz)
    lat = np.arcsin(wy / norm)

    u = np.mod((lon / (2 * np.pi) + 0.5) * pw - 0.5, pw)
    v = np.clip((0.5 - lat / np.pi) * ph - 0.5, 0, ph - 1.001)

    u0 = np.floor(u).astype(np.int32) % pw
    v0 = np.floor(v).astype(np.int32)
    u1 = (u0 + 1) % pw
    v1 = np.minimum(v0 + 1, ph - 1)
    fu = (u - np.floor(u))[..., None]
    fv = (v - np.floor(v))[..., None]

    top = arr[v0, u0] * (1 - fu) + arr[v0, u1] * fu
    bot = arr[v1, u0] * (1 - fu) + arr[v1, u1] * fu
    out = top * (1 - fv) + bot * fv

    dst = os.path.join(OUT, '%s_pitch%d_yaw%d.png' % (name, int(pitch_deg), int(yaw_deg)))
    Image.fromarray(np.clip(out, 0, 255).astype(np.uint8)).save(dst)
    print('  -> %s' % dst)
    return dst


# 朝向：0=正对黑板，90=右手边，180=背后，270=左手边
SLICES = [('front', 0.0), ('right', 90.0), ('back', 180.0), ('left', 270.0)]


def slice_all(pano):
    print('切镜头：%s' % pano)
    name = os.path.splitext(os.path.basename(pano))[0]
    os.makedirs(OUT, exist_ok=True)
    for tag, yaw in SLICES:
        make_slice(pano, name, yaw)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--list', action='store_true')
    ap.add_argument('--submit', action='store_true')
    ap.add_argument('--case')
    ap.add_argument('--slice')
    ap.add_argument('--seed', type=int, default=20261125)
    a = ap.parse_args()
    if a.slice:
        os.makedirs(OUT, exist_ok=True)
        slice_all(a.slice)
        sys.exit(0)
    todo = [c for c in CASES if not a.case or c['id'] == a.case]
    if not a.submit:
        for c in todo:
            print('%-5s %-24s %s %s' % (c['id'], c['note'],
                                        '素材OK' if os.path.exists(c['file']) else '缺素材', c['file']))
        print('合计 %d 例' % len(todo))
        sys.exit(0)
    for c in todo:
        run(c, a.seed)
