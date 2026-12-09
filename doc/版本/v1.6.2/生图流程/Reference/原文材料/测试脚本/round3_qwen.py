# -*- coding: utf-8 -*-
"""第三轮 Qwen-Image 2.1 测试（任务 A/B/C），全部 2560x1440。

用法：
  python round3_qwen.py --list
  python round3_qwen.py --only A_JS_2x2
  python round3_qwen.py --batch A_PHASE1,B_PHASE1
"""
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

COMFY = 'http://127.0.0.1:8190'
TEMP = os.environ['TEMP']
OUT = os.path.join(TEMP, 'round3_qwen')
SIGMAS = '1.0, 0.978453, 0.954180, 0.926626, 0.895080, 0.845148, 0.704534, 0.414568, 0.150000, 0'
W, H = 2560, 1440
INP = r'D:\ComfyUI-aki-v1.5\input'
R_YAN = os.path.join(INP, '角色_严东兴.png')   # 年长男老师
R_MENG = os.path.join(INP, '角色_孟超.png')    # 年轻男学生
R_CLASS = os.path.join(INP, '角色_同班同学.png')

_cache = {}


def get_json(route, timeout=120):
    with urllib.request.urlopen(COMFY + route, timeout=timeout) as res:
        return json.loads(res.read().decode('utf-8'))


def upload(path):
    if path in _cache:
        return _cache[path]
    name = hashlib.sha256(open(path, 'rb').read()).hexdigest()[:16] + os.path.splitext(path)[1].lower()
    boundary = '----r3' + uuid.uuid4().hex
    head = ('--%s\r\nContent-Disposition: form-data; name="image"; filename="%s"\r\n'
            'Content-Type: image/png\r\n\r\n' % (boundary, name)).encode('utf-8')
    tail = ('\r\n--%s\r\nContent-Disposition: form-data; name="type"\r\n\r\ninput\r\n'
            '--%s\r\nContent-Disposition: form-data; name="overwrite"\r\n\r\ntrue\r\n'
            '--%s--\r\n' % (boundary, boundary, boundary)).encode('utf-8')
    data = head + open(path, 'rb').read() + tail
    req = urllib.request.Request(COMFY + '/upload/image', data=data, method='POST')
    req.add_header('Content-Type', 'multipart/form-data; boundary=' + boundary)
    with urllib.request.urlopen(req, timeout=300) as res:
        got = json.loads(res.read().decode('utf-8')).get('name')
    _cache[path] = got
    print('  上传 %s -> %s' % (os.path.basename(path), got), flush=True)
    return got


def base_nodes():
    return {
        '1': {'class_type': 'UNETLoader', 'inputs': {
            'unet_name': 'qwen_image_2.1_turbo_int8_convrot.safetensors', 'weight_dtype': 'default'}},
        '2': {'class_type': 'CLIPLoader', 'inputs': {
            'clip_name': 'qwen3vl_8b_int8_convrot.safetensors', 'type': 'qwen_image', 'device': 'default'}},
        '3': {'class_type': 'VAELoader', 'inputs': {'vae_name': 'qwen_image_2.1_vae_bf16.safetensors'}},
        '4': {'class_type': 'QwenImage21Cache', 'inputs': {
            'model': ['1', 0], 'device': 'auto', 'dtype': 'default'}},
        '9': {'class_type': 'RandomNoise', 'inputs': {'noise_seed': uuid.uuid4().int % (2 ** 50)}},
        '10': {'class_type': 'KSamplerSelect', 'inputs': {'sampler_name': 'euler'}},
        '11': {'class_type': 'ManualSigmas', 'inputs': {'sigmas': SIGMAS}},
        '13': {'class_type': 'VAEDecode', 'inputs': {'samples': ['12', 0], 'vae': ['3', 0]}},
        '14': {'class_type': 'SaveImage', 'inputs': {'images': ['13', 0], 'filename_prefix': 'r3qwen/x'}},
    }


def graph_t2i(prompt, refs):
    """文生图：2560x1440 空 latent，可挂参考图（定妆照）。"""
    g = base_nodes()
    nid = 20
    enc = {'clip': ['2', 0], 'prompt': prompt, 'negative_prompt': '',
           'resolution': 1024, 'vae': ['3', 0]}
    for i, p in enumerate(refs, 1):
        key = str(nid)
        g[key] = {'class_type': 'LoadImage', 'inputs': {'image': upload(p)}}
        enc['images.image_%d' % i] = [key, 0]
        nid += 1
    g['7'] = {'class_type': 'TextEncodeQwenImage21', 'inputs': enc}
    g['8'] = {'class_type': 'CFGGuider', 'inputs': {
        'model': ['4', 0], 'positive': ['7', 0], 'negative': ['7', 1], 'cfg': 1}}
    g['15'] = {'class_type': 'EmptyLatentImage', 'inputs': {'width': W, 'height': H, 'batch_size': 1}}
    g['12'] = {'class_type': 'SamplerCustomAdvanced', 'inputs': {
        'noise': ['9', 0], 'guider': ['8', 0], 'sampler': ['10', 0],
        'sigmas': ['11', 0], 'latent_image': ['15', 0]}}
    return g


def graph_edit(base_path, prompt, extra_refs=()):
    """整图编辑：底图缩到 3.69MP，编码器 resolution=1920，输出约 2560x1440。"""
    g = base_nodes()
    g['5'] = {'class_type': 'LoadImage', 'inputs': {'image': upload(base_path)}}
    g['6'] = {'class_type': 'ImageScaleToTotalPixels', 'inputs': {
        'image': ['5', 0], 'upscale_method': 'lanczos', 'megapixels': 3.69,
        'resolution_steps': 32}}
    enc = {'clip': ['2', 0], 'prompt': prompt, 'negative_prompt': '', 'resolution': 1920,
           'images.image_1': ['6', 0], 'vae': ['3', 0]}
    nid = 30
    for i, p in enumerate(extra_refs, 2):
        key = str(nid)
        g[key] = {'class_type': 'LoadImage', 'inputs': {'image': upload(p)}}
        enc['images.image_%d' % i] = [key, 0]
        nid += 1
    g['7'] = {'class_type': 'TextEncodeQwenImage21', 'inputs': enc}
    g['8'] = {'class_type': 'CFGGuider', 'inputs': {
        'model': ['4', 0], 'positive': ['7', 0], 'negative': ['7', 1], 'cfg': 1}}
    g['12'] = {'class_type': 'SamplerCustomAdvanced', 'inputs': {
        'noise': ['9', 0], 'guider': ['8', 0], 'sampler': ['10', 0],
        'sigmas': ['11', 0], 'latent_image': ['7', 2]}}
    return g


# ============================ 提示词 ============================

CLASS_SHARED = (
    '同一间 1980 年代中国高中教室：灰色水泥地、北墙整面绿黑板、东墙整排白框窗、'
    '四排旧木课桌横平竖直排开，午后柔光从右侧窗户斜进来。'
)
TEACHER = '穿黑色立领中山装的年长男老师'
STUDENT = '穿深蓝校服白领口的男学生'

P = {}

# ---------- 任务 A：格子分镜 ----------
P['A_JS_2x2'] = (
    '一张 2 行 2 列的拼图，四格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，四格画风统一、光照统一。' + CLASS_SHARED + STUDENT + '和' + TEACHER + '是同一组人。'
    '第 1 格（左上）：教室后方机位朝讲台看，' + TEACHER + '站在画面水平正中、纵向中段，' + STUDENT + '坐在画面下方近处的课桌后低着头。'
    '第 2 格（右上）：中景，老师从画面右上方走到画面水平正中偏右的课桌旁，侧身朝向学生，学生低头伏在桌面。'
    '第 3 格（左下）：老师俯身，上身压到桌面上方，右手停在画面中央的作业本上方，老师在画面左侧、学生在画面右侧，两人中近景。'
    '第 4 格（右下）：切到反打机位，从学生身后越过他的肩头看老师，学生的后脑和肩在画面左下角，老师正面在画面中上部俯视下来。'
)
P['A_JS_2x3'] = (
    '一张 2 行 3 列的拼图，六格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，六格画风统一、光照统一。' + CLASS_SHARED + TEACHER + '和' + STUDENT + '是同一组人。'
    '第 1 格（第 1 行左）：教室后方机位朝讲台看，老师站在画面水平正中、纵向中段，学生在画面下方近处低头。'
    '第 2 格（第 1 行中）：老师从画面右后方走到画面水平正中的走道上，全身七分身，学生背影在画面下方近处。'
    '第 3 格（第 1 行右）：老师停在画面中央偏右的课桌旁，侧身低头看向坐着的学生。'
    '第 4 格（第 2 行左）：特写，老师的手掌按在旧木课桌桌面上，指节和作业本在画面中央，桌面木纹清晰。'
    '第 5 格（第 2 行中）：侧后机位，老师俯身，肩背与桌面接近平行，学生低头伏在画面右侧。'
    '第 6 格（第 2 行右）：切到反打机位，从学生身后越过他的肩头看老师，学生抬头，脸部近景清晰，老师正面在画面中上部俯视下来。'
)
P['A_JS_3x3'] = (
    '一张 3 行 3 列的拼图，九格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，九格画风统一、光照统一。' + CLASS_SHARED + TEACHER + '和' + STUDENT + '是同一组人。'
    '第 1 格（第 1 行左）：教室后方机位朝讲台看，老师站在画面水平正中、纵向中段，学生坐在画面下方近处低头。'
    '第 2 格（第 1 行中）：老师走下讲台，全身七分身，身体在画面水平正中，朝画面下方走来。'
    '第 3 格（第 1 行右）：老师沿走道前进，中景，画面下方近处是第一排课桌的桌角和学生背影。'
    '第 4 格（第 2 行左）：老师停在课桌旁，侧身低头，学生在画面下方偏右低头伏案。'
    '第 5 格（第 2 行中）：特写，老师的脸部近景，眉头压低、眼神向下看，背景是虚化的黑板与窗光。'
    '第 6 格（第 2 行右）：老师俯身，上身压到桌面上方，右手伸向画面中央的作业本。'
    '第 7 格（第 3 行左）：切到反打机位，从学生身后越过他的肩头看老师，学生后脑在画面左下角，老师正面俯视下来。'
    '第 8 格（第 3 行中）：反打特写，' + STUDENT + '抬起头直视前方，脸部近景清晰，两侧头发和校服领口完整。'
    '第 9 格（第 3 行右）：双人中近景，老师在画面左侧俯身，学生在画面右侧抬头，两人视线相接。'
)

STREET_SHARED = (
    '同一条真实照片感的中国城市傍晚街道：沥青路面在画面下方，路面向画面纵深处延伸，'
    '两侧是多层楼房，右侧楼房外墙挂着三块不同颜色的招牌，左侧人行道立着两盏路灯、停着两辆汽车，'
    '远处路口有斑马线。'
)
YOUNG = '穿深灰夹克的年轻男人'

P['A_ST_2x2'] = (
    '一张 2 行 2 列的拼图，四格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，四格画风统一、光照统一。' + STREET_SHARED + YOUNG + '是同一个人。'
    '第 1 格（左上）：大远景，' + YOUNG + '在画面水平正中、纵向远处，人很小，街道结构占满画面。'
    '第 2 格（右上）：中远景，他从画面中纵深处朝镜头走来，人物在画面水平正中，占画面纵向约三分之一。'
    '第 3 格（左下）：中景，他的上半身到膝盖在画面中央，身体比上一格更大更近，背景楼房和招牌虚化。'
    '第 4 格（右下）：特写，他的脸部近景占据画面中央，五官清晰，背景是虚化的路灯和店铺灯光。'
)
P['A_ST_2x3'] = (
    '一张 2 行 3 列的拼图，六格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，六格画风统一、光照统一。' + STREET_SHARED + YOUNG + '是同一个人。'
    '第 1 格（第 1 行左）：大远景，人在画面水平正中、纵向远处，人很小。'
    '第 2 格（第 1 行中）：中远景，他从画面纵深处走近，人物在画面水平正中，占画面纵向约三分之一。'
    '第 3 格（第 1 行右）：中景，上半身在画面中央，背景店铺招牌虚化。'
    '第 4 格（第 2 行左）：侧后跟拍，他在画面水平正中偏右、背对镜头往前走，路面在画面下方。'
    '第 5 格（第 2 行中）：特写，他的脸部近景在画面中央，五官清晰。'
    '第 6 格（第 2 行右）：中近景，他在画面中央站定看向镜头，两侧路灯和招牌形成对称。'
)
P['A_ST_3x3'] = (
    '一张 3 行 3 列的拼图，九格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，九格画风统一、光照统一。' + STREET_SHARED + YOUNG + '是同一个人。'
    '第 1 格（第 1 行左）：大远景，人在画面水平正中、纵向远处，人很小。'
    '第 2 格（第 1 行中）：远景，他从画面纵深处走近，人物占画面纵向约四分之一。'
    '第 3 格（第 1 行右）：中远景，人物在画面中央，背景楼房占上半幅。'
    '第 4 格（第 2 行左）：中景，上半身在画面中央，双手插在夹克口袋里。'
    '第 5 格（第 2 行中）：低机位仰拍中景，路灯从画面下方伸向画面上方，人物在画面水平正中。'
    '第 6 格（第 2 行右）：侧后方跟拍，他背对镜头往画面深处走。'
    '第 7 格（第 3 行左）：环境特写，右侧楼房的三块招牌在画面中央，霓虹灯文字清晰。'
    '第 8 格（第 3 行中）：脸部特写，他直视镜头，五官清晰，背景虚化的车灯。'
    '第 9 格（第 3 行右）：中近景，他在画面中央站定，两侧路灯对称，路面在画面下方近处。'
)

ROOM_SHARED = (
    '同一间真实照片感的室内房间：深木色的门在画面左侧墙上，白色窗帘半拉开的窗在画面右侧墙上，'
    '房间中央偏下是一张木桌、桌边两把木椅相对，桌上有一盏台灯和两只杯子，后方墙上挂着一幅旧挂历，木地板，暖色顶灯。'
)
MAN_A = '穿黑色立领中山装的年长男人'
MAN_B = '穿深蓝夹克的年轻男人'

P['A_RM_2x2'] = (
    '一张 2 行 2 列的拼图，四格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，四格画风统一、光照统一。' + ROOM_SHARED + MAN_A + '和' + MAN_B + '是两个固定人物，全程面对面坐着。'
    '第 1 格（左上）：双人中景，两人隔着木桌相对而坐，年长男人在画面左侧、年轻男人在画面右侧，两人都在画面纵向中段。'
    '第 2 格（右上）：切到反打机位，从年轻男人身后越过他的肩头看年长男人，年轻男人的肩和后脑在画面左下角，年长男人正脸在画面中央偏右。'
    '第 3 格（左下）：切到另一个反打机位，从年长男人身后越过他的肩头看年轻男人，年长男人的肩和后脑在画面右下角，年轻男人正脸在画面中央偏左。'
    '第 4 格（右下）：反打特写，年轻男人的脸部近景在画面中央偏左，抬头直视前方，五官清晰。'
)
P['A_RM_2x3'] = (
    '一张 2 行 3 列的拼图，六格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，六格画风统一、光照统一。' + ROOM_SHARED + MAN_A + '和' + MAN_B + '是两个固定人物，全程面对面坐着。'
    '第 1 格（第 1 行左）：双人中景，两人隔桌相对，年长男人在画面左侧、年轻男人在画面右侧。'
    '第 2 格（第 1 行中）：年长男人的中景，他在画面中央偏右，身体朝向画面左侧。'
    '第 3 格（第 1 行右）：反打机位，从年轻男人身后越过他的肩头看年长男人，年轻男人的肩在画面左下角，年长男人正脸在画面中央偏右。'
    '第 4 格（第 2 行左）：反打机位，从年长男人身后越过他的肩头看年轻男人，年长男人的肩在画面右下角，年轻男人正脸在画面中央偏左。'
    '第 5 格（第 2 行中）：特写，年轻男人的脸部近景在画面中央，抬头直视前方，五官清晰。'
    '第 6 格（第 2 行右）：双人中近景，两人同时前倾隔着桌子说话，两人都在画面内、脸部清晰。'
)
P['A_RM_3x3'] = (
    '一张 3 行 3 列的拼图，九格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，九格画风统一、光照统一。' + ROOM_SHARED + MAN_A + '和' + MAN_B + '是两个固定人物，全程面对面坐着。'
    '第 1 格（第 1 行左）：双人中景，两人隔桌相对，年长男人在画面左侧、年轻男人在画面右侧。'
    '第 2 格（第 1 行中）：年长男人的中景，他在画面中央偏右，身体朝向画面左侧。'
    '第 3 格（第 1 行右）：年轻男人的中景，他在画面中央偏左，身体朝向画面右侧。'
    '第 4 格（第 2 行左）：反打机位，从年轻男人身后越过他的肩头看年长男人，年轻男人的肩和后脑在画面左下角，年长男人正脸在画面中央偏右。'
    '第 5 格（第 2 行中）：反打机位，从年长男人身后越过他的肩头看年轻男人，年长男人的肩和后脑在画面右下角，年轻男人正脸在画面中央偏左。'
    '第 6 格（第 2 行右）：特写，年长男人的脸部近景在画面中央偏右，眉头压低，五官清晰。'
    '第 7 格（第 3 行左）：特写，年轻男人的脸部近景在画面中央偏左，抬头直视前方，五官清晰。'
    '第 8 格（第 3 行中）：手部特写，两只手在桌面上推过一只杯子，木桌纹理清晰。'
    '第 9 格（第 3 行右）：双人中近景，两人同时前倾隔着桌子说话，脸部都清晰。'
)

# ---------- 任务 B：复杂场景能否替代白模 ----------
P['B_ST_B1'] = (
    '真实照片感的中国城市傍晚街道，沥青路面在画面下方近处向画面纵深处延伸，'
    '右侧是多层楼房、外墙上挂着三块不同颜色的招牌，左侧人行道立着两盏路灯、路边停着两辆汽车，'
    '远处路口有斑马线，天空是蓝调时刻的深蓝色，店铺暖光刚亮。画面里没有人。'
)
P['B_ST_B2'] = (
    '把机位沿画面水平方向向左平移大约两米再看同一条街道：原本在画面右下方的那段人行道和路灯移到画面水平正中偏左，'
    '原本在右侧的楼房和招牌移到画面中央，远处路口的斑马线移到画面纵向远处偏右，左侧的两辆汽车被推到画面最左边缘只露一半。'
    '整张画面按这个新的观察点重画。'
)
P['B_ST_B3'] = (
    '把机位降到贴近路面的高度仰看同一条街道：路面只占画面最下方一条，'
    '两侧楼房的檐口在画面上方向画面水平正中汇聚，路灯从画面下方伸向画面上方、灯头接近画面顶部，'
    '远处路口的斑马线被路面挡住只露一小截。整张画面按这个低机位重画。'
)
P['B_ST_B4'] = (
    '把机位转到街道对面、朝反方向看同一条街道：原来在画面右侧的那排楼房现在出现在画面左侧，'
    '原来在左侧的两盏路灯和两辆汽车现在出现在画面右侧，招牌的正面朝向镜头，'
    '远处路口现在出现在画面纵向远处、位置与原来相反。整张画面按这个反向机位重画。'
)
P['B_RM_B1'] = (
    '真实照片感的室内房间，深木色的门在画面左侧墙上，白色窗帘半拉开的窗在画面右侧墙上，'
    '房间中央偏下是一张木桌、桌边两把木椅相对，桌上有一盏台灯和两只杯子，后方墙上挂着一幅旧挂历，'
    '木地板，暖色顶灯。画面里没有人。'
)
P['B_RM_B2'] = (
    '把机位沿画面水平方向向左平移大约两米再看同一个房间：画面左侧的木门被推到画面最左边缘只露一半，'
    '木桌和两把椅子移到画面水平正中，右侧的窗户移到画面中央偏右，后方墙上的旧挂历移到画面中央偏左。'
    '整张画面按这个新的观察点重画。'
)
P['B_RM_B3'] = (
    '把机位升高到接近天花板俯视同一个房间：木桌和两把椅子出现在画面下方近处、从上往下看，'
    '门框和窗框在画面两侧被压成斜线，地板占画面大部分，后方墙上的旧挂历在画面上方被压扁。'
    '整张画面按这个俯视机位重画。'
)
P['B_RM_B4'] = (
    '把机位转到房间的另一端、朝相反方向看同一个房间：木桌现在在画面下方近处，'
    '两把椅子背对镜头，原来的门和窗现在在镜头背后，正前方是原来机位背后那面墙，'
    '墙面、踢脚线和地板按同一房间的结构自然延续。整张画面按这个反向机位重画。'
)

# ---------- 任务 C：正反打落地 ----------
P['C1_OVER'] = (
    '真实照片感的 1980 年代中国高中教室，镜头在课桌这一侧、高度与坐着的人眼齐平，正面朝向老师：'
    + TEACHER + '站在画面上方偏近处，身体前倾俯视画面下方，他的脸在画面上半部占据主要位置、五官清晰；'
    '画面下方近处是一张旧木课桌，坐着的' + STUDENT + '低着头只露出部分头顶和肩；'
    '背景是虚化的绿黑板与窗光，浅景深。'
)
P['C1_REV'] = (
    '真实照片感的教室反打特写，过肩构图：前景是' + TEACHER + '的肩膀和后脑，占画面左下方约三分之一并虚化；'
    '画面中央偏右是坐着的' + STUDENT + '抬起的脸，脸部近景清晰、五官锐利、眼神看向前方（老师方向），'
    '校服白领口和头发完整；背景是虚化的课桌和右侧窗户的高光，浅景深。'
)
P['C2_WIDE'] = (
    '真实照片感的一间教室宽幅画面，两个人在同一张图里：'
    + TEACHER + '在画面左侧、侧背影，身体俯向画面中央偏右；'
    + STUDENT + '坐在画面中央偏右的旧木课桌后抬着头看向左侧的老师，两人的脸都清晰可见；'
    '背景是绿黑板与右侧窗户的窗光，浅景深，木课桌在画面下方。'
)

ORDER = ['A_JS_2x2', 'A_JS_2x3', 'A_JS_3x3',
         'A_ST_2x2', 'A_ST_2x3', 'A_ST_3x3',
         'A_RM_2x2', 'A_RM_2x3', 'A_RM_3x3',
         'B_ST_B1', 'B_RM_B1',
         'C1_OVER', 'C1_REV', 'C2_WIDE']

REFS = {
    'A_JS_2x2': [R_YAN, R_MENG], 'A_JS_2x3': [R_YAN, R_MENG], 'A_JS_3x3': [R_YAN, R_MENG],
    'A_ST_2x2': [R_MENG], 'A_ST_2x3': [R_MENG], 'A_ST_3x3': [R_MENG],
    'A_RM_2x2': [R_YAN, R_MENG], 'A_RM_2x3': [R_YAN, R_MENG], 'A_RM_3x3': [R_YAN, R_MENG],
    'B_ST_B1': [], 'B_RM_B1': [],
    'C1_OVER': [R_YAN, R_MENG], 'C1_REV': [R_YAN, R_MENG], 'C2_WIDE': [R_YAN, R_MENG],
}

# B 的编辑用例：依赖 B1 出图
EDITS = [
    {'tag': 'B_ST_B2', 'base': 'B_ST_B1'},
    {'tag': 'B_ST_B3', 'base': 'B_ST_B1'},
    {'tag': 'B_ST_B4', 'base': 'B_ST_B1'},
    {'tag': 'B_RM_B2', 'base': 'B_RM_B1'},
    {'tag': 'B_RM_B3', 'base': 'B_RM_B1'},
    {'tag': 'B_RM_B4', 'base': 'B_RM_B1'},
]


def out_path(tag):
    return os.path.join(OUT, tag + '.png')


def make_graph(tag):
    if tag in REFS:
        return graph_t2i(P[tag], REFS[tag])
    for e in EDITS:
        if e['tag'] == tag:
            base = out_path(e['base'])
            if not os.path.exists(base):
                raise SystemExit('缺少底图：' + base)
            return graph_edit(base, P[tag])
    raise SystemExit('未知用例：' + tag)


def submit(tag):
    pid = str(uuid.uuid4())
    graph = make_graph(tag)
    body = json.dumps({'prompt': graph, 'prompt_id': pid, 'client_id': 'r3qwen'}).encode('utf-8')
    req = urllib.request.Request(COMFY + '/prompt', data=body, method='POST')
    req.add_header('Content-Type', 'application/json')
    try:
        with urllib.request.urlopen(req, timeout=180) as res:
            got = json.loads(res.read().decode('utf-8'))
    except urllib.error.HTTPError as exc:
        print('[%s] 提交被拒 %s: %s' % (tag, exc.code, exc.read().decode('utf-8')[:1500]), flush=True)
        return None
    if got.get('node_errors'):
        bad = {k: v for k, v in got['node_errors'].items() if v}
        if bad:
            print('[%s] 节点错误: %s' % (tag, json.dumps(bad, ensure_ascii=False)[:1500]), flush=True)
            return None
    print('[%s] 已提交' % tag, flush=True)
    return got.get('prompt_id') or pid


def download(item, tag):
    os.makedirs(OUT, exist_ok=True)
    for node in (item.get('outputs') or {}).values():
        for f in node.get('images', []):
            q = urllib.parse.urlencode({'filename': f['filename'],
                                        'subfolder': f.get('subfolder', ''),
                                        'type': f.get('type', 'output')})
            with urllib.request.urlopen(COMFY + '/view?' + q, timeout=600) as res:
                blob = res.read()
            dst = out_path(tag)
            open(dst, 'wb').write(blob)
            print('[%s] -> %s (%.2f MB)' % (tag, dst, len(blob) / 1048576.0), flush=True)
            return True
    print('[%s] 完成但没有输出图' % tag, flush=True)
    return False


def run(tags):
    os.makedirs(OUT, exist_ok=True)
    pending = {}
    for tag in tags:
        pid = submit(tag)
        if pid:
            pending[pid] = {'tag': tag, 'start': time.time()}
    deadline = time.time() + 5400
    done = {}
    while pending and time.time() < deadline:
        time.sleep(4)
        for pid in list(pending):
            info = pending[pid]
            try:
                item = (get_json('/history/' + pid) or {}).get(pid)
            except Exception:
                continue
            if not item:
                continue
            status = item.get('status') or {}
            if status.get('status_str') == 'error':
                print('[%s] 失败: %s' % (info['tag'], json.dumps(status, ensure_ascii=False)[:1200]), flush=True)
                done[info['tag']] = {'ok': False, 'sec': time.time() - info['start']}
                del pending[pid]
                continue
            if status.get('completed'):
                ok = download(item, info['tag'])
                done[info['tag']] = {'ok': ok, 'sec': round(time.time() - info['start'], 1)}
                print('[%s] 完成 %.0f 秒' % (info['tag'], done[info['tag']]['sec']), flush=True)
                del pending[pid]
    for pid, info in pending.items():
        print('[%s] 超时' % info['tag'], flush=True)
        done[info['tag']] = {'ok': False, 'sec': -1}
    open(os.path.join(OUT, 'timing.json'), 'a', encoding='utf-8').write(
        json.dumps({'at': time.strftime('%Y-%m-%d %H:%M:%S'), 'done': done}, ensure_ascii=False) + '\n')
    return done


if __name__ == '__main__':
    argv = sys.argv[1:]
    if '--list' in argv:
        for t in ORDER:
            print(t)
        sys.exit(0)
    tags = []
    if '--only' in argv:
        tags = [a for a in argv[argv.index('--only') + 1].split(',') if a]
    else:
        tags = [t for t in ORDER]
    print('用例：' + ', '.join(tags), flush=True)
    run(tags)
