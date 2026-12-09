# -*- coding: utf-8 -*-
"""按《生图提示词怎么写》标准，用带人物的新白模出两张图。

选的镜头：
  s02 靠窗通道南端、后门内一步，朝正北看 —— 黑板、讲台、老师、全班、前景孟超后脑
  s03 孟超椅背与南墙之间那条窄走道，朝北偏东看 —— 孟超趴在桌上的睡相

严格按标准六段写：机位 / 空间实况 / 这一镜看不见什么 / 人 / 光 / 材质质感 / 锁定。
参考图顺序：白模第 1 张，人物定妆第 2 张起。
"""
import json
import os
import urllib.parse
import urllib.request

COMFY = 'http://127.0.0.1:8190'
HERE = os.path.dirname(os.path.abspath(__file__))
WM = os.path.join(HERE, 'blockout', 'people')
ASSETS = os.path.join(HERE, 'assets')
OUT = os.path.join(HERE, 'plates', 'std')
os.makedirs(OUT, exist_ok=True)

SEED = 20261123
STEPS = 28
CFG = 4.0
W, H = 1280, 720

# ---- 固定段（标准里的材质质感段，照抄） ----
MATERIAL = (
    '一间中国老式高中教室的写实照片，35 毫米胶片质感。材质：旧木桌板、灰色铁架桌腿、'
    '米黄色石灰墙面、灰色水泥地面、墨绿色黑板、白框木窗、木门。写实电影质感实拍照片，'
    '真人肤质、毛孔与汗，不是 3D 渲染、不是游戏画面、不是插画。'
)
# ---- 固定段（锁定段，一个字不能省） ----
LOCK = (
    '严格按参考图：所有物件的位置、数量、比例、视角、窗与门的位置都与参考图一致，'
    '不增加、不减少、不放大、不缩小、不移动任何物件。参考图里有的东西必须有，'
    '参考图里没有的东西不许出现。'
)
# ---- 色块说明（标准第 6 节固定写法） ----
COLOR_NOTE = (
    '参考图 1 是这一镜的位置与光的依据：画面里站着、坐着的人用纯色块表示位置。'
    '红色块是讲台上站着的老师，蓝色块是第 4 排东端趴着的男生，白色块是其余同学。'
    '这些颜色只是位置标记，最终画面里必须是真实的中国人、正常肤色；'
    '画面中不能出现任何红色、蓝色、白色的纯色人体，也不能出现方块状的人。'
)

NEG_BASE = (
    'text, letters, watermark, logo, extra windows, extra doors, extra desks, extra furniture, '
    'lectern, teacher desk, 3d render, cgi, clay render, untextured, wireframe, low poly, '
    'cartoon, anime, illustration, painting, blurry, low quality'
)
NEG_PEOPLE = ('extra person, floating head, deformed hands, extra fingers, merged bodies, '
              'colored figure, mannequin, blocky person')


def neg(blackboard_visible: bool) -> str:
    parts = [NEG_PEOPLE, NEG_BASE]
    if not blackboard_visible:
        parts.append('blackboard')
    return ', '.join(parts)


# ---------------------------------------------------------------- s02
S02 = {
    'src': 'wmp-s02.png',
    'refs': ['角色_严东兴.png', '角色_孟超.png'],
    'blackboard': True,
    'prompt':
    # 1 机位
    '从教室南端靠窗通道上、后门内侧一步的位置，朝正北看整条纵深，固定机位不移动；'
    '纵向景深拉开，焦点落在前景中段的课桌与后脑，远处的黑板与讲台上的老师被窗光照亮轮廓。'
    # 2 空间实况
    '画面右缘是东墙整排白框窗与窗台，窗框与窗台连成一条亮带，窗外是午后强白光；'
    '画面正前方是北墙，整面墙是一块墨绿色黑板；黑板前有一级抬高的水泥讲台，是台面不是讲桌；'
    '画面左前方是课桌桌沿、椅背与趴在桌上的学生，一排排向北退到黑板前；'
    '地面是灰色水泥地，天花板上有老式吊扇。'
    # 3 这一镜看不见什么
    '本镜看不到南墙与后门，它们都在机位身后；画面里没有讲桌，讲台只是一级台面；'
    '不出现第二扇门，不出现第二块黑板。'
    # 4 人
    + '画面左前方是第 4 排东端那个男生，背对镜头，只取到肩线以上：乱糟糟的黑发、'
    '趴伏的肩背，脸完全不在画面里，一动不动；他面前是自己那张课桌。'
    '更北面的第 1 到第 3 排，一排排学生全部趴在桌上，脸朝桌面或偏向东侧窗口，'
    '没有人抬头、没有人站起，背上是被汗贴住的校服衬衫。'
    '画面远端的讲台上站着一名中年男老师，处在窗光照亮的轮廓里，只有身形和手势能看清，'
    '五官读不清；他面朝南对着全班，两只手在身前划动。'
    '长相与服装：老师严格照参考图 2，趴着的男生照参考图 3，'
    '两名参考图的长相与服装是唯一的依据，不要照搬它们的构图与背景。'
    # 5 光
    + '午后强光从画面右侧整排窗户斜射进来，落在中部与西部的课桌上，形成长条光斑；'
    '空气里有浮尘；画面右侧亮，左侧与讲台一带偏暗，远处老师被逆光勾出轮廓。'
    # 6 材质质感 + 锁定
    + MATERIAL + LOCK,
}

# ---------------------------------------------------------------- s03
S03 = {
    'src': 'wmp-s03.png',
    'refs': ['角色_孟超.png'],
    'blackboard': False,
    'prompt':
    # 1 机位
    '从教室第 4 排椅背与南墙之间那条很窄的走道上、略高于桌面，朝北偏东看，中近景；'
    '机位固定，焦点落在这个男生的肩背与压在手臂上的小半张脸上。'
    # 2 空间实况
    '画面右缘是东墙的窗台与落进窗台的斜光，以及一张椅背；'
    '近处是这一排的课桌面、桌沿与椅背；画面中北部是更前面的课桌与椅背，远处虚化；'
    '地面是灰色水泥地，天花板上有老式吊扇。'
    # 3 这一镜看不见什么
    '本镜朝北偏东看，黑板不进画面，画面里没有黑板；看不见讲台与老师；'
    '不出现第二扇门，不出现第二块黑板。'
    # 4 人
    + '画面里只有这一个男生：他坐在第 4 排东端的椅子上，上身向前伏在桌面上，'
    '脸压在自己交叠在桌沿的左臂上，头朝桌面，双臂交叠在桌沿以内；'
    '他右手一侧是课桌外沿与东墙窗台；乱糟糟的黑发盖住半张脸，背上与额角有汗，'
    '左颊有一道深红的睡痕；他闭着眼，一动不动，没有抬头。'
    '他身旁西侧那张课桌空着，没有人。'
    '长相与服装严格照参考图 2，不要照搬参考图的构图与背景。'
    # 5 光
    + '午后的斜光从画面右侧的窗户照进来，落在他肩背与桌角上；'
    '他右手一侧亮，另一侧与身后偏暗；空气里有一点浮尘。'
    # 6 材质质感 + 锁定
    + MATERIAL + LOCK,
}


def upload(path):
    boundary = '----stdboundary'
    name = os.path.basename(path)
    with open(path, 'rb') as f:
        blob = f.read()
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="image"; filename="{name}"\r\n'
            f'Content-Type: image/png\r\n\r\n').encode('utf-8') + blob + \
           f'\r\n--{boundary}--\r\n'.encode('utf-8')
    req = urllib.request.Request(COMFY + '/upload/image', data=body, method='POST')
    req.add_header('Content-Type', f'multipart/form-data; boundary={boundary}')
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read().decode('utf-8')).get('name', name)


def workflow(images, prompt, negative, w=W, h=H):
    inputs = {"positive": ["4", 0], "negative": ["5", 0], "vae": ["3", 0],
              "resolution": "resize", "resolution.megapixels": 1.0}
    g = {
        "1": {"class_type": "UNETLoader",
              "inputs": {"unet_name": "flux3-image-klein-bf16.safetensors", "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader",
              "inputs": {"clip_name": "qwen3vl_4b_int8_convrot.safetensors", "type": "flux3",
                         "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "flux2-vae.safetensors"}},
        "4": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": prompt}},
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": negative}},
        "7": {"class_type": "ReferenceMultiLatent", "inputs": inputs},
        "8": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "9": {"class_type": "ModelSamplingFlux", "inputs": {"model": ["1", 0],
                                                            "max_shift": 1.15, "base_shift": 1.15,
                                                            "width": w, "height": h}},
        "10": {"class_type": "KSampler", "inputs": {"model": ["9", 0], "seed": SEED, "steps": STEPS,
                                                    "cfg": CFG, "sampler_name": "euler",
                                                    "scheduler": "simple",
                                                    "positive": ["7", 0], "negative": ["7", 1],
                                                    "latent_image": ["8", 0], "denoise": 1.0}},
        "11": {"class_type": "VAEDecode", "inputs": {"samples": ["10", 0], "vae": ["3", 0]}},
        "12": {"class_type": "SaveImage", "inputs": {"images": ["11", 0], "filename_prefix": "plates/std"}},
    }
    for i, name in enumerate(images):
        nid = f'ref{i}'
        g[nid] = {"class_type": "LoadImage", "inputs": {"image": name}}
        inputs[f"images.image{i}"] = [nid, 0]
    return g


def submit(wf):
    data = json.dumps({'prompt': wf}, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(COMFY + '/prompt', data=data, method='POST')
    req.add_header('Content-Type', 'application/json')
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode('utf-8'))['prompt_id']


def wait(pid, timeout=1800):
    import time
    t0 = time.time()
    while time.time() - t0 < timeout:
        with urllib.request.urlopen(f'{COMFY}/history/{pid}', timeout=30) as r:
            h = json.loads(r.read().decode('utf-8'))
        if pid in h:
            return h[pid]
        time.sleep(3)
    raise TimeoutError(pid)


def run(tag, job):
    imgs = [upload(os.path.join(WM, job['src']))]
    for ref in job['refs']:
        imgs.append(upload(os.path.join(ASSETS, ref)))
    pid = submit(workflow(imgs, job['prompt'], neg(job['blackboard'])))
    print(f'[{tag}] 提交 {pid}', flush=True)
    hist = wait(pid)
    outs = [v for node in hist.get('outputs', {}).values() for v in node.get('images', [])]
    if not outs:
        print(f'[{tag}] 失败', json.dumps(hist, ensure_ascii=False)[:500])
        return
    for im in outs:
        q = urllib.parse.urlencode({'filename': im['filename'], 'subfolder': im.get('subfolder', ''),
                                    'type': im.get('type', 'output')})
        with urllib.request.urlopen(f'{COMFY}/view?{q}', timeout=180) as r:
            blob = r.read()
        dst = os.path.join(OUT, f'{tag}.png')
        open(dst, 'wb').write(blob)
        print(f'[{tag}] -> {dst} ({len(blob)}B)', flush=True)
    with open(os.path.join(OUT, f'{tag}-prompt.txt'), 'w', encoding='utf-8') as f:
        f.write(job['prompt'] + '\n\n--- negative ---\n' + neg(job['blackboard']) +
                f'\n\n参考图: {imgs}\nsteps={STEPS} cfg={CFG} seed={SEED} size={W}x{H}\n')


def main():
    run('s02', S02)
    run('s03', S03)


if __name__ == '__main__':
    main()
