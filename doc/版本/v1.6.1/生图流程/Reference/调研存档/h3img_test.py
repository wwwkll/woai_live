# -*- coding: utf-8 -*-
"""MiniMax H3-Image 测试台：文生图 / 参考编辑 / 裁切回贴局部重绘。

节点的输入输出按 0.46.3 的实际 schema 写死：
  MiniMaxH3ImageConditioning(clip, prompt, width, height, vae?, images?)  -> CONDITIONING, LATENT
  images 是自动扩展口，API 里按上传顺序写 images.image_0 … image_N。
注意本节点没有 mask 入口，所以「局部重绘」走裁切→编辑→羽化回贴，遮罩外是原始像素。

默认是干跑：只打印节点图并落一份 payload 到输出目录，不提交、不占 GPU。
确认节点图无误后再加 --submit 真跑。

用法：
  python h3img_test.py --list                      # 看用例清单
  python h3img_test.py --case A1                   # 干跑 A1，落 payload
  python h3img_test.py --case A1 --submit          # 真跑 A1
  python h3img_test.py --phase 2 --submit          # 跑第 2 阶段全部用例
  python h3img_test.py --case A1,F1 --submit --verify   # 跑完顺带比对像素
"""
import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(HERE, 'h3img_cases.json')
SIZE_STEP = 32


# ---------------------------------------------------------------- 基础工具

def get_json(base, route, timeout=120):
    with urllib.request.urlopen(base + route, timeout=timeout) as res:
        return json.loads(res.read().decode('utf-8'))


def upload(base, path):
    """按内容哈希命名上传，重复图不会堆一堆副本。"""
    with open(path, 'rb') as fp:
        blob = fp.read()
    name = hashlib.sha256(blob).hexdigest()[:16] + os.path.splitext(path)[1].lower()
    boundary = '----h3img' + uuid.uuid4().hex
    head = ('--%s\r\nContent-Disposition: form-data; name="image"; filename="%s"\r\n'
            'Content-Type: image/png\r\n\r\n' % (boundary, name)).encode('utf-8')
    tail = ('\r\n--%s\r\nContent-Disposition: form-data; name="type"\r\n\r\ninput\r\n'
            '--%s\r\nContent-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
            '--%s--\r\n' % (boundary, boundary, boundary)).encode('utf-8')
    req = urllib.request.Request(base + '/upload/image', data=head + blob + tail, method='POST')
    req.add_header('Content-Type', 'multipart/form-data; boundary=' + boundary)
    with urllib.request.urlopen(req, timeout=300) as res:
        return json.loads(res.read().decode('utf-8')).get('name')


def align(value):
    """潜在空间要求 32 的倍数。"""
    return max(SIZE_STEP, int(round(float(value) / SIZE_STEP)) * SIZE_STEP)


# ---------------------------------------------------------------- 节点图

def build(case, cfg, refs):
    """refs 是已上传的图片名列表，按顺序对应图1、图2……"""
    m = cfg['model']
    d = cfg['defaults']
    mode = case['mode']
    width, height = align(case['width']), align(case['height'])
    seed = case.get('seed', d['seed'])
    steps = case.get('steps', d['steps'])

    g = {
        '1': {'class_type': 'UNETLoader', 'inputs': {
            'unet_name': m['unet_name'], 'weight_dtype': m['weight_dtype']}},
        '2': {'class_type': 'CLIPLoader', 'inputs': {
            'clip_name': m['clip_name'], 'type': m['clip_type'], 'device': m['clip_device']}},
        '3': {'class_type': 'VAELoader', 'inputs': {'vae_name': m['vae_name']}},
    }

    if mode == 'inpaint':
        # 局部重绘：底图 → 裁切 → 在裁切块上编辑 → 缩放回裁切尺寸 → 带羽化遮罩贴回底图
        crop = case['crop']
        x, y = align(crop['x']), align(crop['y'])
        cw, ch = align(crop['w']), align(crop['h'])
        f = int(crop.get('feather', 0))
        g['30'] = {'class_type': 'LoadImage', 'inputs': {'image': refs[0]}}
        g['31'] = {'class_type': 'ImageCrop', 'inputs': {
            'image': ['30', 0], 'width': cw, 'height': ch, 'x': x, 'y': y}}
        source = ['31', 0]
    else:
        source = None

    cond_inputs = {
        'clip': ['2', 0], 'vae': ['3', 0], 'prompt': case['prompt'],
        'width': width, 'height': height,
    }
    g['4'] = {'class_type': 'MiniMaxH3ImageConditioning', 'inputs': cond_inputs}

    if source:
        # 局部重绘只把裁切块交给模型当图1，整张底图不参与编码，避免模型把两图当两组参考
        g['4']['inputs']['images.image_0'] = source
    else:
        for i in range(len(refs)):
            cond_inputs['images.image_%d' % i] = ['%d' % (20 + i), 0]
        for i in range(len(refs)):
            g[str(20 + i)] = {'class_type': 'LoadImage', 'inputs': {'image': refs[i]}}

    g['5'] = {'class_type': 'ConditioningZeroOut', 'inputs': {'conditioning': ['4', 0]}}
    g['6'] = {'class_type': 'KSampler', 'inputs': {
        'model': ['1', 0], 'seed': seed, 'steps': steps, 'cfg': d['cfg'],
        'sampler_name': d['sampler_name'], 'scheduler': d['scheduler'],
        'positive': ['4', 0], 'negative': ['5', 0],
        'latent_image': ['4', 1], 'denoise': d['denoise']}}
    g['7'] = {'class_type': 'VAEDecode', 'inputs': {'samples': ['6', 0], 'vae': ['3', 0]}}

    if mode == 'inpaint':
        g['32'] = {'class_type': 'ImageScale', 'inputs': {
            'image': ['7', 0], 'upscale_method': 'lanczos',
            'width': cw, 'height': ch, 'crop': 'disabled'}}
        g['33'] = {'class_type': 'SolidMask', 'inputs': {
            'value': 1.0, 'width': cw, 'height': ch}}
        g['34'] = {'class_type': 'FeatherMask', 'inputs': {
            'mask': ['33', 0], 'left': f, 'top': f, 'right': f, 'bottom': f}}
        g['35'] = {'class_type': 'ImageCompositeMasked', 'inputs': {
            'destination': ['30', 0], 'source': ['32', 0], 'x': x, 'y': y,
            'resize_source': False, 'mask': ['34', 0]}}
        g['8'] = {'class_type': 'SaveImage', 'inputs': {
            'images': ['35', 0], 'filename_prefix': '%s/%s' % (m['filename_prefix'], case['id'])}}
    else:
        g['8'] = {'class_type': 'SaveImage', 'inputs': {
            'images': ['7', 0], 'filename_prefix': '%s/%s' % (m['filename_prefix'], case['id'])}}
    return g


def resolve_refs(case, args):
    refs = list(case.get('refs') or [])
    out = []
    for r in refs:
        if r == '__B1_OUT__':
            if not args.b1_out:
                raise SystemExit('用例 %s 需要 B1 的产出图，用 --b1-out 指定路径' % case['id'])
            r = args.b1_out
        if not os.path.exists(r):
            raise SystemExit('用例 %s 的素材不存在：%s' % (case['id'], r))
        out.append(r)
    return out


def resolve_prompt(case, by_id):
    seen = set()
    cur = case
    while 'prompt' not in cur:
        src = cur.get('prompt_from')
        if not src or src in seen or src not in by_id:
            raise SystemExit('用例 %s 的提示词无法解析（prompt_from=%s）' % (case['id'], src))
        seen.add(src)
        cur = by_id[src]
    return cur['prompt']


# ---------------------------------------------------------------- 提交 / 等待 / 下载

def submit(base, graph, tag):
    pid = str(uuid.uuid4())
    body = json.dumps({'prompt': graph, 'prompt_id': pid,
                       'client_id': 'h3img-test'}).encode('utf-8')
    req = urllib.request.Request(base + '/prompt', data=body, method='POST')
    req.add_header('Content-Type', 'application/json')
    try:
        with urllib.request.urlopen(req, timeout=180) as res:
            got = json.loads(res.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        print('[%s] 提交被拒 %s: %s' % (tag, exc.code, exc.read().decode('utf-8')[:1500]), flush=True)
        return None
    bad = [k for k in (got.get('node_errors') or {}) if got['node_errors'][k]]
    if bad:
        print('[%s] 节点错误: %s' % (tag, json.dumps(got['node_errors'], ensure_ascii=False)[:1800]),
              flush=True)
    print('[%s] 已提交 %s' % (tag, got.get('prompt_id') or pid), flush=True)
    return got.get('prompt_id') or pid


def wait(base, pid, tag, timeout=1800, interval=5):
    started = time.time()
    deadline = started + timeout
    while time.time() < deadline:
        time.sleep(interval)
        item = (get_json(base, '/history/' + pid) or {}).get(pid)
        if not item:
            continue
        status = item.get('status') or {}
        if status.get('status_str') == 'error':
            print('[%s] 失败: %s' % (tag, json.dumps(status, ensure_ascii=False)[:1800]), flush=True)
            return None
        if status.get('completed'):
            print('[%s] 完成 %.0f 秒' % (tag, time.time() - started), flush=True)
            return item.get('outputs') or {}
    print('[%s] 超时 %d 秒' % (tag, timeout), flush=True)
    return None


def download(base, outputs, out_dir, tag):
    os.makedirs(out_dir, exist_ok=True)
    saved = []
    for node in outputs.values():
        for f in node.get('images', []):
            query = urllib.parse.urlencode({
                'filename': f['filename'], 'subfolder': f.get('subfolder', ''),
                'type': f.get('type', 'output')})
            with urllib.request.urlopen(base + '/view?' + query, timeout=600) as res:
                blob = res.read()
            dst = os.path.join(out_dir, '%s.png' % tag)
            with open(dst, 'wb') as fp:
                fp.write(blob)
            saved.append(dst)
            print('[%s] -> %s (%.1fMB)' % (tag, dst, len(blob) / 1048576.0), flush=True)
    return saved


# ---------------------------------------------------------------- 结果核对

def verify_outside(base_img, out_img, box, feather=0):
    """局部重绘的硬指标：裁切框以外必须一个像素都没变。"""
    from PIL import Image, ImageChops, ImageDraw
    a = Image.open(base_img).convert('RGB')
    b = Image.open(out_img).convert('RGB')
    if a.size != b.size:
        return '尺寸不一致 %s vs %s' % (a.size, b.size)
    diff = ImageChops.difference(a, b)
    mask = Image.new('L', a.size, 255)
    x, y, w, h = box
    ImageDraw.Draw(mask).rectangle([x, y, x + w, y + h], fill=0)
    diff = ImageChops.multiply(diff, Image.merge('RGB', (mask, mask, mask)))
    bbox = diff.getbbox()
    worst = max(e[1] for e in diff.getextrema())
    hist = diff.convert('L').histogram()
    changed = sum(hist[1:])
    total = a.size[0] * a.size[1]
    return ('框外最大通道差 %d，框外改动像素 %d / %d (%.4f%%)，框外差异区域 %s'
            % (worst, changed, total, changed * 100.0 / total, bbox))


def verify_pair(img_a, img_b):
    """同种子重跑的复现性：整图平均差与最大差。"""
    from PIL import Image, ImageChops, ImageStat
    a = Image.open(img_a).convert('RGB')
    b = Image.open(img_b).convert('RGB')
    if a.size != b.size:
        return '尺寸不一致 %s vs %s' % (a.size, b.size)
    diff = ImageChops.difference(a, b)
    stat = ImageStat.Stat(diff)
    mean = sum(stat.mean) / 3.0
    worst = max(e[1] for e in diff.getextrema())
    return '平均通道差 %.2f，最大通道差 %d（0 表示完全一致）' % (mean, worst)


# ---------------------------------------------------------------- 主流程

def pick_cases(cfg, wanted, phases):
    by_id = {c['id']: c for c in cfg['cases']}
    out = []
    for c in cfg['cases']:
        if wanted and c['id'] not in wanted:
            continue
        if phases and c.get('phase') not in phases:
            continue
        if not c.get('enabled', True) and not wanted:
            continue
        out.append(c)
    return out, by_id


def print_list(cfg):
    print('%-4s %-6s %-8s %-12s %-10s %s' % ('编号', '阶段', '模式', '尺寸', '参考图', '说明'))
    for c in cfg['cases']:
        size = '%dx%d' % (align(c['width']), align(c['height']))
        refs = len(c.get('refs') or [])
        print('%-4s %-6s %-8s %-12s %-10s %s%s' % (
            c['id'], c.get('phase', '-'), c['mode'], size,
            ('%d 张' % refs) if refs else '-', c.get('note', ''),
            '' if c.get('enabled', True) else '（默认关闭）'))


def main(argv=None):
    ap = argparse.ArgumentParser(description='MiniMax H3-Image 测试台（默认干跑）')
    ap.add_argument('--config', default=DEFAULT_CONFIG)
    ap.add_argument('--case', help='用例编号，逗号分隔，例如 A1,B1')
    ap.add_argument('--phase', help='阶段号，逗号分隔，例如 1,2')
    ap.add_argument('--list', action='store_true', help='只打印用例清单')
    ap.add_argument('--submit', action='store_true', help='真提交；不加则只干跑并落 payload')
    ap.add_argument('--verify', action='store_true', help='跑完顺带比对像素（局部框外 / 同种子复现）')
    ap.add_argument('--b1-out', dest='b1_out', help='B4 链式用例要用的 B1 产出图路径')
    ap.add_argument('--out', help='产出目录，默认 %TEMP%/h3img_test')
    args = ap.parse_args(argv)

    with open(args.config, encoding='utf-8') as fp:
        cfg = json.load(fp)
    base = cfg.get('comfy', 'http://127.0.0.1:8190').rstrip('/')
    out_dir = args.out or os.path.join(os.environ.get('TEMP', '.'), cfg.get('out_dir', 'h3img_test'))

    if args.list:
        print_list(cfg)
        return 0

    wanted = set(x.strip() for x in args.case.split(',')) if args.case else None
    phases = set(int(x.strip()) for x in args.phase.split(',')) if args.phase else None
    cases, by_id = pick_cases(cfg, wanted, phases)
    if not cases:
        print('没有匹配的用例', flush=True)
        return 1

    os.makedirs(out_dir, exist_ok=True)
    report = []
    for case in cases:
        tag = case['id']
        c = dict(case)
        c['prompt'] = resolve_prompt(case, by_id)
        try:
            refs_local = resolve_refs(c, args)
        except SystemExit as exc:
            print('[%s] 跳过：%s' % (tag, exc), flush=True)
            continue

        if args.submit:
            refs = [upload(base, p) for p in refs_local]
            if refs:
                print('[%s] 素材已上传 %s' % (tag, ', '.join(refs)), flush=True)
        else:
            refs = ['DRYRUN_%d.png' % (i + 1) for i in range(len(refs_local))]

        graph = build(c, cfg, refs)
        payload = os.path.join(out_dir, '%s_payload.json' % tag)
        with open(payload, 'w', encoding='utf-8') as fp:
            json.dump({'prompt': graph}, fp, ensure_ascii=False, indent=1)
        print('[%s] %s %dx%d 节点 %d 个，payload -> %s' % (
            tag, c['mode'], align(c['width']), align(c['height']), len(graph), payload), flush=True)

        if not args.submit:
            report.append((tag, '干跑', payload))
            continue

        pid = submit(base, graph, tag)
        if not pid:
            report.append((tag, '提交失败', ''))
            continue
        outputs = wait(base, pid, tag, timeout=case.get('timeout', cfg['defaults']['timeout']))
        if outputs is None:
            report.append((tag, '生成失败/超时', ''))
            continue
        saved = download(base, outputs, out_dir, tag)
        note = ''
        if args.verify and saved:
            if c['mode'] == 'inpaint' and refs_local:
                cr = c['crop']
                note = verify_outside(refs_local[0], saved[0],
                                      (align(cr['x']), align(cr['y']),
                                       align(cr['w']), align(cr['h'])))
            elif saved:
                note = '产出 %s' % saved[0]
            print('[%s] 核对：%s' % (tag, note), flush=True)
        report.append((tag, '完成', saved[0] if saved else ''))

    print('\n===== 汇总 =====', flush=True)
    for row in report:
        print('%-4s %-10s %s' % row, flush=True)
    if not args.submit:
        print('\n（干跑模式：没有提交任何任务。确认节点图无误后加 --submit 真跑。）', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
