# -*- coding: utf-8 -*-
"""全景二次测试：H3-Image 能否出真 360，以及全景能否当美术设定参考。

结论方向：
  1. 图生图给 2:1 输入，模型是否输出真正的等距柱状 360 全景。
  2. 已经生成的全景，能不能反过来当参考图，用来锁定后续单机位镜头的材质和光。

用法：
  python pano_test2.py --submit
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
S = r'C:\woai_live\blockout-studio\data\shots'
T = os.environ['TEMP']
OUT = os.path.join(T, 'pano_out2')
W, H = 2560, 1440

PANO_STRICT = (
    '请生成一张真正的 360 度全景图，采用等距柱状投影：'
    '画面最上端和最下端必须有强烈的极点拉伸（天花板在正上方收成一个点、地面在正下方收成一个点），'
    '画面最左端和最右端必须是完全相同的内容、可以无缝首尾相接；'
    '画面中部一条水平线以上的上半部分全部是天花板，以下的全部是地面。'
    '内容：八十年代中国乡镇中学教室，斑驳发黄的墙面，旧木课桌，深绿色黑板，旧白漆木窗框，水泥地面。'
    '教室正前方是整块深绿色黑板，黑板前一张木质讲台，讲台右侧站着一个穿黑色立领中山装的中年男老师；'
    '教室里成排的旧木课桌，每张桌子后面坐着一个穿深蓝校服的学生，把上半身趴在桌面上、'
    '脸埋在双臂里，只有后背和后脑勺可见。'
)

# 用已经生成的全景当参考图
REF = r'C:\Users\j\AppData\Local\Temp\dsh-nAj4Ki\pano_out\PN2.png'

LEAD = (
    '图1 是一间教室的空间结构参考图（占位方块白模），请完全按图1 的相机位置、透视和物体位置，'
    '重画成一张真实的电影剧照：'
)
LOOK = (
    '图2 是同一个教室的全景参考，画面里的墙面质感、墙面色调、窗框样式、课桌材质、'
    '黑板颜色和整体光线氛围必须严格照图2，让这张剧照看起来和图2 出自同一个教室的同一场戏。'
)
SCENE = (
    '八十年代中国乡镇中学教室，旧木课桌，深绿色黑板，右墙整排白框窗透进午后阳光，水泥地面上有长长的窗光带。'
)
PLACE = (
    '图1 那块棕色方盒的位置是一张讲台；讲台后面墙上是整块深色黑板；'
    '讲台右侧红色人形的位置站着一个穿黑色立领中山装的中年男老师，正对镜头；'
    '画面里每一块深蓝色方块的位置都坐着一个穿深蓝校服的学生，'
    '全部把上半身趴在桌面上、脸埋在双臂里、只有后背和后脑勺朝向镜头。'
)
TAIL = '图1 里所有方块都要变成真实的物体，画面里不能保留任何方块。'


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
    b = '----p2' + uuid.uuid4().hex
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


def build(prompt, names, w, h, seed=20261125):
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
        '9': {'class_type': 'SaveImage', 'inputs': {'images': ['8', 0], 'filename_prefix': 'pano2/pq'}},
    }
    for i, nm in enumerate(names):
        nid = str(20 + i)
        g[nid] = {'class_type': 'LoadImage', 'inputs': {'image': nm}}
        g['4']['inputs']['images.image_%d' % i] = [nid, 0]
    return g


CASES = [
    {'id': 'PQ1', 'files': [], 'w': 4096, 'h': 2048, 'prompt': PANO_STRICT,
     'note': '严格指明的 360 全景（纯文生，无参考）'},
    {'id': 'PQ2', 'files': [rf'{S}\classroom-pano-equirect-2048x1024.png'], 'w': 4096, 'h': 2048,
     'prompt': PANO_STRICT, 'note': '严格 360 + 白模全景参考'},
    {'id': 'PA1', 'files': [rf'{S}\classroom-overview-1280x720.png', REF], 'w': W, 'h': H,
     'prompt': LEAD + SCENE + PLACE + LOOK + TAIL, 'note': '白模 + 全景参考 → 单机位'},
    {'id': 'PA2', 'files': [rf'{S}\classroom-a-2-1280x720.png', REF], 'w': W, 'h': H,
     'prompt': LEAD + SCENE + PLACE + LOOK + TAIL, 'note': '换个白模机位 + 全景参考'},
]


def run(case):
    for p in case['files']:
        if not os.path.exists(p):
            print('[%s] 缺素材 %s' % (case['id'], p))
            return
    names = [upload(p) for p in case['files']]
    pid = str(uuid.uuid4())
    try:
        post_json('/prompt', {'prompt': build(case['prompt'], names, case['w'], case['h']),
                              'prompt_id': pid, 'client_id': 'pano2'})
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


if __name__ == '__main__':
    for c in CASES:
        run(c)
