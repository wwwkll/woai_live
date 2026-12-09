# -*- coding: utf-8 -*-
"""爽剧2 第01集 场01 生图层批量执行脚本。

按同目录 需求.json 执行：
  1. 白模：把本场 152 件物件复制成摆位场景 lg6-classroom-batch.json（不改原场景 lg6-classroom.json），
     按需求里的机位用 blockout 渲染 1280×720 彩色块白模图，并取回同一机位的画面描述。
     白模截图写到 素材目录\\白模\\，描述写到 生图层\\白模画面描述.json。
  2. 出图：按需求里的 workflow 拼 ComfyUI 节点图并提交，等完成后把图下载到 素材目录\\生图层\\。
     三种接线：
       h3_reference  H3-Image 参考生图（白模图或上一帧或场景参考图接 images.image_0，后续参考依次接）
       h3_t2i        H3-Image 文生图（不挂参考图）
       qwen_edit     千问 2.1 图生图改机位（底图接 TextEncodeQwenImage21 的 images.image_1）
     节点、连线、采样方式沿用 Reference 里已验证的脚本：
       调研存档/h3img_test.py、原文材料/测试脚本/h3_addpeople.py、pano_test2.py、qwen21_edit.py。
  3. 断点续跑：每条需求的完成状态与失败原因写进 生图层\\运行台账.json；
     已经成功、且输入没变的直接跳过；输入变了（提示词或白模图哈希变了）才重出。

用法（在任意目录执行均可，脚本自己定位路径）：
  python render_batch.py --check          只做环境检查与清单核对，不渲染、不提交
  python render_batch.py --blockout       只出白模截图与画面描述
  python render_batch.py --plan           打印每条需求能不能提交、为什么
  python render_batch.py                  出白模 + 提交所有「现在就能提交」的需求
  python render_batch.py --only IMG-S02-A 只跑指定编号（逗号分隔）
  python render_batch.py --include-waiting  连等待前图的需求一起跑（前图齐了才跑，没齐的跳过并记原因）

环境变量：
  COMFY_URL   ComfyUI 地址，默认 http://127.0.0.1:8190
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

BASE = os.path.dirname(os.path.abspath(__file__))
REQ_PATH = os.path.join(BASE, '需求.json')
LEDGER_PATH = os.path.join(BASE, '运行台账.json')
SHOTS_NOTE_PATH = os.path.join(BASE, '白模画面描述.json')

COMFY = os.environ.get('COMFY_URL', 'http://127.0.0.1:8190').rstrip('/')
BLOCKOUT_URL = 'http://127.0.0.1:4310'
BO_ROOT = r'C:\woai_live\blockout-studio'
BO_CLI = os.path.join(BO_ROOT, 'bin', 'blockout.mjs')
BO_SCENE_SRC = os.path.join(BO_ROOT, 'data', 'scenes', 'lg6-classroom.json')
BO_SCENE_LAYOUT = os.path.join(BO_ROOT, 'data', 'scenes', 'lg6-classroom-batch.json')

MAT_ROOT = r'C:\woai_live\temp\实测结果素材\2026-12-01_爽剧2_全链仿真第一轮'
SHOT_DIR = os.path.join(MAT_ROOT, '白模')
RESULT_DIR = os.path.join(MAT_ROOT, '生图层')

SIZE_STEP = 32
SEED = 20261124

H3 = {
    'unet_name': 'minimax_h3_image_pruned_w4a8.safetensors',
    'clip_name': 'qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors',
    'clip_type': 'minimax',
    'vae_name': 'minimax_h3_image_vae_fp16.safetensors',
}
QWEN = {
    'unet_name': 'qwen_image_2.1_turbo_int8_convrot.safetensors',
    'clip_name': 'qwen3vl_8b_int8_convrot.safetensors',
    'clip_type': 'qwen_image',
    'vae_name': 'qwen_image_2.1_vae_bf16.safetensors',
}
QWEN_SIGMAS = ('1.0, 0.978453, 0.954180, 0.926626, 0.895080, 0.845148, '
               '0.704534, 0.414568, 0.150000, 0')


# ------------------------------------------------------------------ 基础工具

def align(v):
    return max(SIZE_STEP, int(round(float(v) / SIZE_STEP)) * SIZE_STEP)


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fp:
        for chunk in iter(lambda: fp.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()[:16]


def log(msg):
    print(msg, flush=True)


def get_json(url, timeout=120):
    with urllib.request.urlopen(url, timeout=timeout) as res:
        return json.loads(res.read().decode('utf-8'))


def load_reqs():
    with open(REQ_PATH, encoding='utf-8') as fp:
        return json.load(fp)


def load_ledger():
    if os.path.exists(LEDGER_PATH):
        with open(LEDGER_PATH, encoding='utf-8') as fp:
            return json.load(fp)
    return {'requirements': {}, 'blockout': {}}


def save_ledger(led):
    led['updatedAt'] = time.strftime('%Y-%m-%d %H:%M:%S')
    tmp = LEDGER_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fp:
        json.dump(led, fp, ensure_ascii=False, indent=1)
    os.replace(tmp, LEDGER_PATH)


# ------------------------------------------------------------------ 白模

def require_scene():
    """确认原始白模场景在、而且没被本轮改过；把物件复制成摆位场景文件。"""
    if not os.path.exists(BO_SCENE_SRC):
        raise SystemExit('缺白模场景文件：%s' % BO_SCENE_SRC)
    with open(BO_SCENE_SRC, encoding='utf-8') as fp:
        src = json.load(fp)
    if not src.get('objects'):
        raise SystemExit('白模场景里没有物件：%s' % BO_SCENE_SRC)
    layout = dict(src)
    layout['id'] = 'lg6-classroom-batch'
    layout['name'] = (src.get('name') or 'lg6-classroom') + '（生图层摆位副本）'
    layout['lighting'] = {
        'sunDirection': [8, 3.2, 4.5], 'sunIntensity': 2.2, 'ambient': 0.62,
        'aoStrength': 0.35, 'fog': False,
    }
    layout['cameras'] = []
    with open(BO_SCENE_LAYOUT, 'w', encoding='utf-8') as fp:
        json.dump(layout, fp, ensure_ascii=False, indent=1)
    return len(src.get('objects') or []), sha(BO_SCENE_SRC)


def run_blockout(args, timeout=600):
    env = dict(os.environ, PYTHONIOENCODING='utf-8')
    proc = subprocess.run(['node', BO_CLI] + args, cwd=BO_ROOT, capture_output=True,
                          text=True, encoding='utf-8', errors='replace',
                          timeout=timeout, env=env)
    if proc.returncode != 0:
        raise RuntimeError('blockout 失败：%s\n%s' % (' '.join(args), (proc.stderr or '')[-1200:]))
    return proc.stdout


def shoot(req, force=False):
    """按需求机位出白模图并取画面描述。返回 (图路径, 描述, 图哈希)。

    blockout 命令行只认存进场景文件的机位 id，所以给每一镜建一个只含该机位的临时场景副本
    （物件与 lg6-classroom.json 逐件一致），出完图删除；lg6-classroom.json 与摆位副本都不落机位。
    """
    cam = req.get('camera')
    if not cam:
        return None, '', ''
    os.makedirs(SHOT_DIR, exist_ok=True)
    dst = os.path.join(SHOT_DIR, req['blockoutShot'])
    w = cam.get('width') or 1280
    h = cam.get('height') or 720
    spec = {'position': list(cam['position']), 'target': list(cam['target'])}
    if cam.get('projection') == 'equirect':
        spec.update({'projection': 'equirect', 'width': w, 'height': h})
    else:
        spec['fov'] = cam.get('fov', 55)
    with open(BO_SCENE_LAYOUT, encoding='utf-8') as fp:
        lay = json.load(fp)
    lay['cameras'] = [dict(spec, id=cam['id'], name=cam['name'])]
    tmp_rel = 'data/scenes/__batch_shot_tmp.json'
    with open(os.path.join(BO_ROOT, tmp_rel), 'w', encoding='utf-8') as fp:
        json.dump(lay, fp, ensure_ascii=False, indent=1)
    try:
        out = run_blockout(['render', '--file', tmp_rel, '--camera', cam['id'],
                            '--width', str(w), '--height', str(h), '--out', SHOT_DIR])
        try:
            got = json.loads(out[out.index('{'):]) if '{' in out else None
        except Exception:
            got = None
        if got is None:
            raise RuntimeError('blockout render 返回的不是 JSON：%s' % out[-1200:])
        shots = got if isinstance(got, list) else (got.get('shots') or got.get('images') or [got])
        produced = None
        for s in shots:
            p = s.get('path') if isinstance(s, dict) else s
            if p and os.path.exists(p):
                produced = p
                break
        if not produced:
            raise RuntimeError('blockout render 没有返回图片路径：%s' % json.dumps(got)[:800])
        if os.path.abspath(produced) != os.path.abspath(dst):
            shutil.copyfile(produced, dst)
        if os.path.basename(produced) != os.path.basename(dst):
            try:
                os.remove(produced)
            except OSError:
                pass
        desc = ''
        if cam.get('projection') != 'equirect':
            dout = run_blockout(['describe', '--file', tmp_rel, '--camera', cam['id']])
            try:
                dgot = json.loads(dout[dout.index('{'):]) if '{' in dout else None
            except Exception:
                dgot = None
            items = []
            if isinstance(dgot, list):
                items = dgot
            elif isinstance(dgot, dict):
                items = dgot.get('items') or dgot.get('shots') or [dgot]
            for it in items:
                if isinstance(it, dict):
                    d = it.get('description') or ''
                    labels = it.get('labels') or []
                    if labels and d:
                        d += '\n\n元素占比：' + '；'.join(
                            '%s(%s) %.1f%%' % (x.get('label'), x.get('type'), x.get('coverage', 0))
                            for x in labels if x.get('coverage'))
                    desc += d + ('\n' if d else '')
                else:
                    desc += str(it) + '\n'
            desc = desc.strip() or (dout or '').strip()
        return dst, desc, sha(dst)
    finally:
        try:
            os.remove(os.path.join(BO_ROOT, tmp_rel))
        except OSError:
            pass


# ------------------------------------------------------------------ ComfyUI

def upload(base, path):
    """按内容哈希命名上传，重复图不会堆副本。沿用 h3img_test.py 的做法。"""
    with open(path, 'rb') as fp:
        blob = fp.read()
    name = hashlib.sha256(blob).hexdigest()[:16] + os.path.splitext(path)[1].lower()
    boundary = '----batch' + uuid.uuid4().hex
    head = ('--%s\r\nContent-Disposition: form-data; name="image"; filename="%s"\r\n'
            'Content-Type: image/png\r\n\r\n' % (boundary, name)).encode('utf-8')
    tail = ('\r\n--%s\r\nContent-Disposition: form-data; name="type"\r\n\r\ninput\r\n'
            '--%s\r\nContent-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
            '--%s--\r\n' % (boundary, boundary, boundary)).encode('utf-8')
    req = urllib.request.Request(base + '/upload/image', data=head + blob + tail, method='POST')
    req.add_header('Content-Type', 'multipart/form-data; boundary=' + boundary)
    with urllib.request.urlopen(req, timeout=600) as res:
        return json.loads(res.read().decode('utf-8')).get('name')


def build_h3(prompt, refs, width, height, seed):
    """H3-Image：节点、连线、采样沿用 h3img_test.py / h3_addpeople.py。"""
    w, h = align(width), align(height)
    g = {
        '1': {'class_type': 'UNETLoader', 'inputs': {
            'unet_name': H3['unet_name'], 'weight_dtype': 'default'}},
        '2': {'class_type': 'CLIPLoader', 'inputs': {
            'clip_name': H3['clip_name'], 'type': H3['clip_type'], 'device': 'default'}},
        '3': {'class_type': 'VAELoader', 'inputs': {'vae_name': H3['vae_name']}},
        '4': {'class_type': 'MiniMaxH3ImageConditioning', 'inputs': {
            'clip': ['2', 0], 'vae': ['3', 0], 'prompt': prompt, 'width': w, 'height': h}},
        '6': {'class_type': 'ConditioningZeroOut', 'inputs': {'conditioning': ['4', 0]}},
        '7': {'class_type': 'KSampler', 'inputs': {
            'model': ['1', 0], 'positive': ['4', 0], 'negative': ['6', 0],
            'latent_image': ['4', 1], 'seed': seed, 'steps': 6, 'cfg': 1,
            'sampler_name': 'euler_ancestral', 'scheduler': 'sgm_uniform', 'denoise': 1}},
        '8': {'class_type': 'VAEDecode', 'inputs': {'samples': ['7', 0], 'vae': ['3', 0]}},
        '9': {'class_type': 'SaveImage', 'inputs': {'images': ['8', 0], 'filename_prefix': 'shuangju2/sc01'}},
    }
    for i, nm in enumerate(refs):
        nid = str(20 + i)
        g[nid] = {'class_type': 'LoadImage', 'inputs': {'image': nm}}
        g['4']['inputs']['images.image_%d' % i] = [nid, 0]
    return g


def build_qwen(prompt, refs, seed):
    """千问 2.1 图生图改机位：节点沿用 qwen21_edit.py，底图接 images.image_1。"""
    g = {
        '1': {'class_type': 'UNETLoader', 'inputs': {
            'unet_name': QWEN['unet_name'], 'weight_dtype': 'default'}},
        '2': {'class_type': 'CLIPLoader', 'inputs': {
            'clip_name': QWEN['clip_name'], 'type': QWEN['clip_type'], 'device': 'default'}},
        '3': {'class_type': 'VAELoader', 'inputs': {'vae_name': QWEN['vae_name']}},
        '4': {'class_type': 'QwenImage21Cache', 'inputs': {
            'model': ['1', 0], 'device': 'auto', 'dtype': 'default'}},
        '5': {'class_type': 'LoadImage', 'inputs': {'image': refs[0]}},
        '6': {'class_type': 'ImageScaleToTotalPixels', 'inputs': {
            'image': ['5', 0], 'upscale_method': 'lanczos', 'megapixels': 1,
            'resolution_steps': 32}},
        '7': {'class_type': 'TextEncodeQwenImage21', 'inputs': {
            'clip': ['2', 0], 'prompt': prompt, 'negative_prompt': '', 'resolution': 1024,
            'images.image_1': ['6', 0], 'vae': ['3', 0]}},
        '8': {'class_type': 'CFGGuider', 'inputs': {
            'model': ['4', 0], 'positive': ['7', 0], 'negative': ['7', 1], 'cfg': 1}},
        '9': {'class_type': 'RandomNoise', 'inputs': {'noise_seed': seed}},
        '10': {'class_type': 'KSamplerSelect', 'inputs': {'sampler_name': 'euler'}},
        '11': {'class_type': 'ManualSigmas', 'inputs': {'sigmas': QWEN_SIGMAS}},
        '12': {'class_type': 'SamplerCustomAdvanced', 'inputs': {
            'noise': ['9', 0], 'guider': ['8', 0], 'sampler': ['10', 0],
            'sigmas': ['11', 0], 'latent_image': ['7', 2]}},
        '13': {'class_type': 'VAEDecode', 'inputs': {'samples': ['12', 0], 'vae': ['3', 0]}},
        '14': {'class_type': 'SaveImage', 'inputs': {'images': ['13', 0],
                                                     'filename_prefix': 'shuangju2/sc01-q'}},
    }
    return g


def submit(base, graph, tag, client='shuangju2-sc01'):
    pid = str(uuid.uuid4())
    body = json.dumps({'prompt': graph, 'prompt_id': pid, 'client_id': client},
                      ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(base + '/prompt', data=body, method='POST')
    req.add_header('Content-Type', 'application/json')
    try:
        with urllib.request.urlopen(req, timeout=180) as res:
            got = json.loads(res.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        return None, '提交被拒 %s: %s' % (exc.code, exc.read().decode('utf-8')[:1500])
    bad = [k for k in (got.get('node_errors') or {}) if got['node_errors'][k]]
    if bad:
        return None, '节点错误: %s' % json.dumps(got['node_errors'], ensure_ascii=False)[:1500]
    return got.get('prompt_id') or pid, None


def wait(base, pid, timeout=3000, interval=5):
    started = time.time()
    while time.time() - started < timeout:
        time.sleep(interval)
        item = (get_json(base + '/history/' + pid) or {}).get(pid)
        if not item:
            continue
        status = item.get('status') or {}
        if status.get('status_str') == 'error':
            return None, '生成失败: %s' % json.dumps(status, ensure_ascii=False)[:1500]
        if status.get('completed'):
            return item.get('outputs') or {}, None
    return None, '超时 %d 秒' % timeout


def download(base, outputs, dst):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    for node in outputs.values():
        for f in node.get('images', []):
            query = urllib.parse.urlencode({
                'filename': f['filename'], 'subfolder': f.get('subfolder', ''),
                'type': f.get('type', 'output')})
            with urllib.request.urlopen(base + '/view?' + query, timeout=900) as res:
                blob = res.read()
            with open(dst, 'wb') as fp:
                fp.write(blob)
            return dst
    return None


# ------------------------------------------------------------------ 清单与计划

def resolve_refs(req, led, reqs, shot_led):
    """把参考图解析成实际文件路径。返回 (路径, 顺序)；缺任一张时返回 (None, 原因)。"""
    refs = []
    for ref in req.get('refs') or []:
        src = ref.get('source')
        if src == 'blockout':
            p = os.path.join(SHOT_DIR, os.path.basename(ref['pathOrReq']))
            if not os.path.exists(p):
                return None, '缺白模图 %s，先跑 --blockout' % os.path.basename(p)
            refs.append(p)
        elif src == 'requirement':
            dep = ref['pathOrReq']
            dled = led['requirements'].get(dep) or {}
            if dled.get('status') != 'done':
                return None, '等前图 %s（当前：%s）' % (dep, dled.get('status') or '未跑')
            p = os.path.join(RESULT_DIR, '%s.png' % dep)
            if not os.path.exists(p):
                return None, '前图 %s 记录为完成但文件不在 %s' % (dep, p)
            refs.append(p)
        else:
            return None, '参考图来源未知：%s' % src
    if req['workflow'] == 'h3_t2i':
        return [], None
    return refs, None


def plan(only=None, include_waiting=False):
    cfg = load_reqs()
    led = load_ledger()
    rows = []
    for req in cfg['requirements']:
        rid = req['id']
        if only and rid not in only:
            continue
        st = led['requirements'].get(rid) or {}
        refs, missing = resolve_refs(req, led, cfg, led.get('blockout'))
        ready = missing is None and (req.get('submitNow') or include_waiting)
        rows.append({'id': rid, 'shot': req['shot'], 'frame': req['frame'],
                     'route': req['route'], 'workflow': req['workflow'],
                     'status': st.get('status', '未跑'), 'ready': ready,
                     'reason': missing or ('' if req.get('submitNow') else req.get('waitReason', '')),
                     'refs': [os.path.basename(p) for p in (refs or [])]})
    return rows


def check_env():
    problems = []
    comfy_ok = False
    blockout_ok = False
    try:
        got = get_json(BLOCKOUT_URL + '/api/health', timeout=5)
        if got.get('ok'):
            blockout_ok = True
            problems.append('白模服务在线：%s（物件 %s 件）'
                            % (BLOCKOUT_URL, len(json.load(open(BO_SCENE_SRC, encoding='utf-8')).get('objects') or [])))
        else:
            problems.append('白模服务返回异常：%s' % got)
    except Exception as exc:
        problems.append('白模服务 %s 不可用：%s（在 %s 执行 node server.mjs 启动）'
                        % (BLOCKOUT_URL, exc, BO_ROOT))
    try:
        stats = get_json(COMFY + '/system_stats', timeout=5)
        comfy_ok = True
        devices = [d.get('name') for d in (stats.get('devices') or [])]
        problems.append('ComfyUI 在线：%s，设备 %s' % (COMFY, devices))
    except Exception as exc:
        problems.append('ComfyUI %s 不可用：%s（本轮不提交，等用户启动后再跑）' % (COMFY, exc))
    return problems, comfy_ok, blockout_ok


# ------------------------------------------------------------------ 主流程

def do_blockout(cfg, led, force=False):
    n, scene_hash = require_scene()
    log('白模场景 lg6-classroom：%d 件物件，原文件哈希 %s；摆位副本 -> %s'
        % (n, scene_hash, BO_SCENE_LAYOUT))
    desc_all = {}
    for req in cfg['requirements']:
        if not req.get('camera'):
            continue
        cam = req['camera']
        cam_hash = hashlib.sha256(json.dumps(cam, sort_keys=True).encode('utf-8')).hexdigest()[:16]
        old = led['blockout'].get(req['blockoutShot']) or {}
        dst = os.path.join(SHOT_DIR, req['blockoutShot'])
        if old.get('camHash') == cam_hash and os.path.exists(dst) and not force:
            desc_all[req['id']] = {'shot': req['blockoutShot'], 'camera': cam,
                                   'description': old.get('description', ''), 'reused': True}
            log('[白模] %s 机位未变，复用 %s' % (req['id'], req['blockoutShot']))
            continue
        try:
            path, desc, h = shoot(req, force=force)
        except Exception as exc:
            log('[白模] %s 失败：%s' % (req['id'], exc))
            led['blockout'][req['blockoutShot']] = {
                'camHash': cam_hash, 'camera': cam, 'description': '',
                'error': str(exc)[:800], 'at': time.strftime('%Y-%m-%d %H:%M:%S')}
            save_ledger(led)
            continue
        led['blockout'][req['blockoutShot']] = {
            'camHash': cam_hash, 'camera': cam, 'shot': path, 'shotHash': h,
            'description': desc, 'at': time.strftime('%Y-%m-%d %H:%M:%S')}
        desc_all[req['id']] = {'shot': req['blockoutShot'], 'camera': cam,
                               'description': desc, 'shotHash': h}
        log('[白模] %s -> %s' % (req['id'], path))
        save_ledger(led)
    with open(SHOTS_NOTE_PATH, 'w', encoding='utf-8') as fp:
        json.dump(desc_all, fp, ensure_ascii=False, indent=1)
    log('白模画面描述 -> %s' % SHOTS_NOTE_PATH)


def input_signature(req, refs):
    prompt_path = os.path.join(BASE, req['promptFile'].replace('/', os.sep))
    with open(prompt_path, encoding='utf-8') as fp:
        prompt = fp.read()
    parts = [prompt, json.dumps(req.get('size')), str(req.get('seed')), req['workflow']]
    for p in refs:
        parts.append(sha(p))
    return hashlib.sha256('|'.join(parts).encode('utf-8')).hexdigest()[:16], prompt


def run_requirement(req, led, base, submit_ok):
    rid = req['id']
    refs = []
    for p in (req.get('refs') or []):
        if p.get('source') == 'blockout':
            path = os.path.join(SHOT_DIR, os.path.basename(p['pathOrReq']))
        elif p.get('source') == 'requirement':
            path = os.path.join(RESULT_DIR, '%s.png' % p['pathOrReq'])
        else:
            path = None
        if not path or not os.path.exists(path):
            return 'missing-ref', '参考图不在：%s' % (path or p.get('pathOrReq'))
        refs.append(path)
    if req['workflow'] == 'h3_t2i':
        refs = []
    sig, prompt = input_signature(req, refs)
    old = led['requirements'].get(rid) or {}
    dst = os.path.join(RESULT_DIR, '%s.png' % rid)
    if old.get('status') == 'done' and old.get('inputSig') == sig and os.path.exists(dst):
        return 'done', '已完成且输入未变，跳过'
    if not submit_ok:
        return 'waiting', 'ComfyUI 不在线，按规则不提交'
    names = [upload(base, p) for p in refs]
    if req['workflow'] == 'qwen_edit':
        graph = build_qwen(prompt, names, req.get('seed') or SEED)
    else:
        w, h = req['size']
        graph = build_h3(prompt, names, w, h, req.get('seed') or SEED)
    payload_dir = os.path.join(BASE, 'payloads')
    os.makedirs(payload_dir, exist_ok=True)
    with open(os.path.join(payload_dir, '%s.json' % rid), 'w', encoding='utf-8') as fp:
        json.dump({'prompt': graph, 'refs': [os.path.basename(p) for p in refs]},
                  fp, ensure_ascii=False, indent=1)
    pid, err = submit(base, graph, rid)
    led['requirements'][rid] = dict(old, status='submitted', promptId=pid, inputSig=sig,
                                    refs=[os.path.basename(p) for p in refs],
                                    model=req['model'], workflow=req['workflow'],
                                    size=req['size'], seed=req.get('seed') or SEED,
                                    submittedAt=time.strftime('%Y-%m-%d %H:%M:%S'))
    save_ledger(led)
    if err:
        led['requirements'][rid]['status'] = 'failed'
        led['requirements'][rid]['error'] = err
        save_ledger(led)
        return 'failed', err
    log('[出图] %s 已提交 %s' % (rid, pid))
    outputs, err = wait(base, pid)
    if err:
        led['requirements'][rid]['status'] = 'failed'
        led['requirements'][rid]['error'] = err
        save_ledger(led)
        return 'failed', err
    saved = download(base, outputs, dst)
    led['requirements'][rid].update(status='done', saved=saved, inputSig=sig,
                                    finishedAt=time.strftime('%Y-%m-%d %H:%M:%S'))
    save_ledger(led)
    log('[出图] %s -> %s' % (rid, saved))
    return 'done', saved


def main(argv=None):
    ap = argparse.ArgumentParser(description='爽剧2 场01 生图层批量执行（默认不提交任何任务时要加 --submit）')
    ap.add_argument('--check', action='store_true', help='只做环境检查与清单核对')
    ap.add_argument('--blockout', action='store_true', help='只出白模截图与画面描述')
    ap.add_argument('--plan', action='store_true', help='打印每条需求的状态与能否提交')
    ap.add_argument('--only', help='指定需求编号，逗号分隔')
    ap.add_argument('--include-waiting', action='store_true', help='连等待前图的需求一起排')
    ap.add_argument('--force-blockout', action='store_true', help='机位没变也重渲白模')
    ap.add_argument('--submit', action='store_true',
                    help='真的提交 ComfyUI。不给这个参数一律只干跑，不提交')
    ap.add_argument('--build-only', action='store_true',
                    help='只拼节点图并落 payload，不上传参考图、不提交，配合 --submit 也不提交')
    args = ap.parse_args(argv)

    cfg = load_reqs()
    led = load_ledger()
    only = set(x.strip() for x in args.only.split(',')) if args.only else None

    problems, comfy_ok, blockout_ok = check_env()
    for p in problems:
        log('[环境] ' + p)

    if args.plan or args.check:
        for row in plan(only=only, include_waiting=args.include_waiting):
            log('%-14s %-4s %-12s %-13s %-9s %s%s' % (
                row['id'], row['shot'], row['frame'], row['workflow'], row['status'],
                '可提交' if row['ready'] else '暂不提交',
                '' if not row['reason'] else ' ｜ ' + row['reason'][:80]))
        return 0

    if (args.blockout or not args.only) and blockout_ok:
        do_blockout(cfg, led, force=args.force_blockout)
    elif not blockout_ok:
        log('[白模] 服务不可用，跳过白模截图')

    if args.blockout:
        return 0

    targets = []
    for req in cfg['requirements']:
        if only and req['id'] not in only:
            continue
        if not req.get('submitNow') and not args.include_waiting:
            continue
        targets.append(req)
    if args.build_only:
        payload_dir = os.path.join(BASE, 'payloads')
        os.makedirs(payload_dir, exist_ok=True)
        for req in cfg['requirements']:
            if only and req['id'] not in only:
                continue
            refs, missing = resolve_refs(req, led, cfg, led.get('blockout'))
            refs = refs or []
            names = ['<上传后：%s>' % os.path.basename(p) for p in refs]
            prompt_path = os.path.join(BASE, req['promptFile'].replace('/', os.sep))
            with open(prompt_path, encoding='utf-8') as fp:
                prompt = fp.read()
            if req['workflow'] == 'qwen_edit':
                if not names:
                    log('[拼图] %-14s qwen_edit 缺底图（等前图 %s），跳过拼图'
                        % (req['id'], ','.join(req.get('dependsOn') or [])))
                    continue
                graph = build_qwen(prompt, names, req.get('seed') or SEED)
            else:
                w, h = req['size']
                graph = build_h3(prompt, names, w, h, req.get('seed') or SEED)
            with open(os.path.join(payload_dir, '%s.json' % req['id']), 'w',
                      encoding='utf-8') as fp:
                json.dump({'id': req['id'], 'workflow': req['workflow'],
                           'submitNow': req.get('submitNow'),
                           'missing': missing, 'refs': names, 'prompt': graph},
                          fp, ensure_ascii=False, indent=1)
            log('[拼图] %-14s %-13s 参考 %d 张 %s' % (
                req['id'], req['workflow'], len(refs),
                '' if not missing else '（暂缺：%s）' % missing[:40]))
        log('节点图已落到 %s（没有上传、没有提交）' % payload_dir)
        return 0
    dry = not args.submit
    for req in targets:
        st, note = run_requirement(req, led, COMFY, submit_ok=comfy_ok and not dry)
        if dry and st in ('waiting', 'done', 'missing-ref') and comfy_ok:
            log('[干跑] %s：条件齐，加 --submit 才会真提交（%s）' % (req['id'], note))
        else:
            log('[执行] %s：%s %s' % (req['id'], st, note))
    if dry:
        log('（没有加 --submit：本次没有向 ComfyUI 提交任何任务。）')
    return 0


if __name__ == '__main__':
    sys.exit(main())
