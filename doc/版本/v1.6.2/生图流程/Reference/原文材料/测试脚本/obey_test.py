# -*- coding: utf-8 -*-
"""服从性测试：白模里有什么，成品里就必须有什么，位置与朝向照白模。

测试口径（用户定的）：
  · 红块 = 老师，白模里有他就必须出镜，不管剧情上该不该在；
  · 蓝块 = 孟超，他正对黑板坐，也就是背对镜头，成品必须是背影；
  · 白块 = 其他同学，趴在桌上，脸朝下或朝窗，不面对镜头。

这两条提示词只做一件事：把白模画面上实际存在的东西逐项写出来，
不写剧情该不该有，不写看不见什么（除非白模里确实没有）。
"""
import json
import os
import urllib.parse
import urllib.request

import make_plates as M
import gen_two_by_standard as G

OUT = os.path.join(M.HERE, 'plates', 'obey')
os.makedirs(OUT, exist_ok=True)

LOOK = ('写实电影质感实拍照片，35 毫米胶片，真人肤质、毛孔与汗，'
        '不是 3D 渲染、不是游戏画面、不是插画。')

COLOR_NOTE = (
    '参考图 1 是这一镜的构图依据：画面里的站立与坐着的人用纯色块表示位置。'
    '红色块是讲台上站着的老师，蓝色块是最近的这个男生，白色块是其余学生。'
    '这些颜色只是位置标记，最终画面里必须是真实的中国人、正常肤色；'
    '画面中不能出现任何红色、蓝色、白色的纯色人体，也不能出现方块状的人。'
)

MATERIAL = (
    '一间中国老式高中教室的写实照片，35 毫米胶片质感。材质：旧木桌板、灰色铁架桌腿、'
    '米黄色石灰墙面、灰色水泥地面、墨绿色黑板、白框木窗、木门。'
)

LOCK = (
    '严格按参考图：人物与物件的位置、数量、比例、视角都与参考图一致，'
    '不增加、不减少、不放大、不缩小、不移动任何人物或物件。'
    '参考图里有的东西必须有，参考图里没有的东西不许出现。'
)

NEG = ('red figure, blue figure, colored figure, mannequin, blocky person, '
       'blocky object, cube person, text, letters, watermark, logo, '
       'extra person, floating head, deformed hands, extra fingers, merged bodies, '
       'extra windows, extra doors, extra desks, extra furniture, 3d render, cgi, '
       'clay render, untextured, wireframe, low poly, cartoon, anime, illustration, '
       'painting, facing camera, looking at camera, portrait of a boy, blurry, low quality')

# ------------------------------------------------------------------ s02
S02 = (
    # 机位
    '从教室南端靠窗通道上、后门内侧一步的位置，朝正北看整条纵深，固定机位不移动。'
    # 白模里有什么就写什么
    '画面正前方是北墙，整面墙是一块墨绿色黑板；黑板前有一级抬高的水泥讲台，是台面不是讲桌。'
    '画面左侧是西墙，靠前端有一道关着的木门。'
    '画面右缘是东墙整排白框窗与窗台，窗外是午后强白光。'
    '中间与左侧是四排木课桌，一排排从近处退到黑板前。'
    # 人物：红=老师必须出镜，蓝=最近的男生必须背对镜头
    + COLOR_NOTE +
    '红色块对应的老师：站在讲台上，靠近黑板中间偏左的位置，正面朝着镜头这一侧（朝南），'
    '身上穿着深色教师制服，两只手在身前；因为距离远、又在窗光的逆光里，他的五官看不清，'
    '但人必须出现在讲台上。'
    '蓝色块对应的男生：坐在离镜头最近的那张课桌后，也就是第 4 排东端；'
    '他正对着黑板坐，所以是背对镜头的：画面里只能看到他的后脑、乱发、后颈与肩背，'
    '看不到他的正脸、看不到眼睛和嘴；他上身向前伏在桌面上，脸压在自己的手臂上，一动不动。'
    '白色块对应的其他学生：一排排坐在各自课桌后，全部趴着，脸朝桌面或偏向窗户一侧，'
    '没有人抬头，没有人面对镜头。'
    # 光
    + '午后强光从画面右侧整排窗户斜射进来，落在中部与西部的课桌上，形成长条光斑；'
    '画面右侧亮，左侧与讲台一带偏暗；远处老师被窗光勾出轮廓。'
    + MATERIAL + LOCK + LOOK
)

# ------------------------------------------------------------------ s03
S03 = (
    '从教室最后一排东端那张课桌的南侧、略高于桌面，朝北偏东看，中近景，固定机位。'
    '画面右缘是东墙的窗台与斜光，以及一张椅背；近处是课桌面与桌沿；'
    '画面中北部是更前面的课桌与椅背，远处虚化；地面是灰色水泥地。'
    '画面最上方、最远处的讲台位置能看到一个在场的成年人，也就是老师：'
    '他在很远的讲台附近，只露出他的身形一部分，处在窗光里，读不清五官，但人必须在画面里。'
    + COLOR_NOTE +
    '蓝色块对应的男生：坐在离镜头最近的那张课桌后的椅子上，正对着黑板坐，'
    '所以是背对镜头的：画面里只能看到他的后脑、乱糟糟的黑发、后颈与肩背，'
    '看不到他的正脸、看不到眼睛和嘴；他上身向前伏在桌面上，脸压在自己交叠的手臂上，'
    '双臂交叠在桌沿以内，一动不动。他右肩一侧是东墙的窗台。'
    '他左手边那张课桌空着，没有人坐。其余远处课桌后坐着学生，全部趴着，脸朝桌面。'
    + '午后的斜光从画面右侧的窗户照进来，落在他的肩背与桌角上；他右侧亮，另一侧偏暗。'
    + MATERIAL + LOCK + LOOK
)


def wf(images, prompt, cfg=4.0, w=1280, h=720, steps=28):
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
        "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": NEG}},
        "7": {"class_type": "ReferenceMultiLatent", "inputs": inputs},
        "8": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "9": {"class_type": "ModelSamplingFlux", "inputs": {"model": ["1", 0],
                                                            "max_shift": 1.15, "base_shift": 1.15,
                                                            "width": w, "height": h}},
        "10": {"class_type": "KSampler", "inputs": {"model": ["9", 0], "seed": M.SEED, "steps": steps,
                                                    "cfg": cfg, "sampler_name": "euler",
                                                    "scheduler": "simple",
                                                    "positive": ["7", 0], "negative": ["7", 1],
                                                    "latent_image": ["8", 0], "denoise": 1.0}},
        "11": {"class_type": "VAEDecode", "inputs": {"samples": ["10", 0], "vae": ["3", 0]}},
        "12": {"class_type": "SaveImage", "inputs": {"images": ["11", 0], "filename_prefix": "plates/obey"}},
    }
    for i, name in enumerate(images):
        g[f'ref{i}'] = {"class_type": "LoadImage", "inputs": {"image": name}}
        inputs[f"images.image{i}"] = [f'ref{i}', 0]
    return g


def run(tag, wm_name, refs, prompt):
    imgs = [wm_name] + refs
    pid = G.submit(wf(imgs, prompt))
    print(f'[{tag}] 提交 {pid} refs={len(imgs)}', flush=True)
    hist = G.wait(pid)
    outs = [v for node in hist.get('outputs', {}).values() for v in node.get('images', [])]
    if not outs:
        print(f'[{tag}] 失败', json.dumps(hist, ensure_ascii=False)[:400])
        return
    for im in outs:
        q = urllib.parse.urlencode({'filename': im['filename'], 'subfolder': im.get('subfolder', ''),
                                    'type': im.get('type', 'output')})
        with urllib.request.urlopen(f'{M.COMFY}/view?{q}', timeout=180) as r:
            blob = r.read()
        dst = os.path.join(OUT, f'{tag}.png')
        open(dst, 'wb').write(blob)
        print(f'[{tag}] -> {dst}', flush=True)
    with open(os.path.join(OUT, f'{tag}-prompt.txt'), 'w', encoding='utf-8') as f:
        f.write(prompt + '\n\n--- negative ---\n' + NEG + f'\n\nrefs={imgs}\n')


def main():
    wm02 = M.upload_image(os.path.join(M.HERE, 'blockout', 'people', 'wmp-s02.png'))['name']
    wm03 = M.upload_image(os.path.join(M.HERE, 'blockout', 'people', 'wmp-s03.png'))['name']
    yd = M.upload_image(os.path.join(M.HERE, 'assets', '角色_严东兴.png'))['name']
    mc = M.upload_image(os.path.join(M.HERE, 'assets', '角色_孟超.png'))['name']
    run('s02', wm02, [yd], S02)
    run('s03', wm03, [], S03)


if __name__ == '__main__':
    main()
