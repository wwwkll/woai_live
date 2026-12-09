# -*- coding: utf-8 -*-
"""第三轮 Qwen-Image 2.1 测试·扩充版（任务 A 10 张 / B 18 张 / C 2 张），全部 2560x1440。"""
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
OUT = os.path.join(TEMP, 'round3_qwen')
SIGMAS = '1.0, 0.978453, 0.954180, 0.926626, 0.895080, 0.845148, 0.704534, 0.414568, 0.150000, 0'
W, H = 2560, 1440
INP = r'D:\ComfyUI-aki-v1.5\input'
R_YAN = os.path.join(INP, '角色_严东兴.png')   # 年长男
R_MENG = os.path.join(INP, '角色_孟超.png')    # 年轻男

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
    print('  upload %s -> %s' % (os.path.basename(path), got), flush=True)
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


P = {}
REFS = {}
EDITS = []

# ======================= 任务 B：9 个场景 × （基准 + 反向） =======================
B_SCENES = [
    ('B01', '现代城市街道',
     '真实照片感的现代中国城市街道白天，沥青路面在画面下方近处、白色车道虚线向画面纵深处延伸，'
     '两侧各一排六层左右的楼房，右侧楼体一层挂着三块不同颜色的店招，左侧人行道立着两盏金属路灯、'
     '路边停着两辆白色轿车，两侧各有三棵行道树，远处是十字路口和斑马线，天空浅蓝有薄云。画面里没有人。',
     '把机位转到街道对面、朝反方向看同一条街：原来在画面右侧的那排楼房和店招现在出现在画面左侧，'
     '原来在左侧的两盏路灯和两辆轿车现在出现在画面右侧，行道树和车道虚线继续按同一条街的走向延伸，'
     '远处路口现在出现在画面纵深处、位置与原来相反。整张画面按这个反向机位重画。'),
    ('B02', '现代家庭客厅',
     '真实照片感的现代中国家庭客厅，浅灰色布艺三人沙发靠画面后方墙、正对镜头，沙发前三米处是一张木质长方形茶几，'
     '茶几上一个果盘和两只杯子，画面左侧墙是一扇白色木门、门框完整，画面右侧墙是落地窗、纱帘半拉开，'
     '茶几对面的墙上是电视柜和一台黑色电视，地面是浅色木地板，顶灯暖白光。画面里没有人。',
     '把机位转到电视柜那一侧、朝反方向看同一个客厅：电视柜现在在画面下方近处只露柜角，'
     '浅灰沙发现在出现在画面纵深处、正对镜头，左侧白门和右侧落地窗的位置互换到画面另一侧，'
     '茶几在画面中央、果盘仍在上方。整张画面按这个反向机位重画。'),
    ('B03', '城市公路',
     '真实照片感的中国城郊公路，两车道沥青路面从画面下方近处向画面纵深处延伸并在远处右弯，'
     '白色车道分界线清晰，画面右侧是连续金属护栏，左侧是土坡和两棵杨树，'
     '右侧路边立着一块蓝底白字路牌，远处是成片的高层住宅楼群，天空灰蓝。画面里没有车也没有人。',
     '把机位转到公路对面、朝反方向看同一段路：原来在画面右侧的金属护栏现在出现在画面左侧，'
     '原来在左侧的土坡和两棵杨树现在出现在画面右侧，路面继续向画面纵深处延伸、远处现在是另一片楼群，'
     '那块蓝底白字路牌出现在画面右侧近处、牌面朝向镜头。整张画面按这个反向机位重画。'),
    ('B04', '古代城市街市',
     '真实照片感的中国古代县城街市白天，青石板路在画面下方近处向画面纵深处延伸，'
     '两侧是木质两层店铺、深色木柱和格扇门，右侧店铺门口挑着三面蓝白幌子、檐下挂着两盏红灯笼，'
     '左侧店铺门口摆着两张长条木案，屋檐层层叠出、瓦当整齐，远处街口有一座木牌楼，天空灰白。画面里没有人。',
     '把机位转到街口另一头、朝反方向看同一条街：原来在画面右侧的幌子和红灯笼现在出现在画面左侧，'
     '原来在左侧的两张长条木案和店铺现在出现在画面右侧，青石板路继续向画面纵深处延伸，'
     '远处现在出现另一座木牌楼，屋檐和瓦当按同一条街的规制延续。整张画面按这个反向机位重画。'),
    ('B05', '古代客栈房间',
     '真实照片感的中国古代客栈房间，粗木梁横在画面上方、木柱在画面两侧，'
     '画面左侧墙是格扇纸窗、窗纸透进天光，画面右侧靠墙是一张木床榻、挂着粗布床帐，'
     '房间中央偏下是一张方木桌、桌上一只茶壶两只茶碗，后方墙上是木门和半卷的蓝布门帘，'
     '地面是青砖，油灯在桌上发暖光。画面里没有人。',
     '把机位转到房间另一头、朝房门方向看同一个房间：木门和蓝布门帘现在出现在画面纵深处正对镜头，'
     '原来在左侧的纸窗现在出现在画面右侧、天光方向不变，原来在右侧的床榻现在出现在画面左侧，'
     '方木桌现在在画面下方近处、茶壶在桌面上，房梁仍在画面上方。整张画面按这个反向机位重画。'),
    ('B06', '古代城墙',
     '真实照片感的中国古代城墙白天，青灰砖石墙体占画面下半部、砖缝和斑驳的苔痕清晰，'
     '墙顶一排整齐的垛口在画面上方，画面右侧是一段马道斜坡通向墙顶，'
     '画面左侧远处是城门洞、门洞上方嵌着一块石匾，墙根下一排矮灌木，天空灰蓝有成团的白云。画面里没有人。',
     '把机位转到城墙内侧、朝城外方向看同一段城墙：垛口现在出现在画面上方、从内侧看垛口的凹口更宽，'
     '马道斜坡现在出现在画面左侧、向上通向画面上方的墙顶，原来在左侧的城门洞现在出现在画面右侧、'
     '门洞内侧的石券清晰，墙根和灌木按同一段城墙延续。整张画面按这个反向机位重画。'),
    ('B07', '中国庭院',
     '真实照片感的中国古典园林庭院，回廊沿画面右侧向画面纵深处延伸、朱红廊柱和挂落清晰，'
     '画面左侧是一面白粉墙、墙上开一个月洞门，庭院中央偏下是一池水面、水面倒映回廊，'
     '水池对岸堆着一座太湖石假山，角落两株芭蕉和一株桂花，地面是青砖铺地，天光柔和。画面里没有人。',
     '把机位转到水池对岸、朝回廊方向看同一个庭院：回廊现在出现在画面左侧、向画面纵深处延伸，'
     '原来在左侧的月洞门白粉墙现在出现在画面右侧，太湖石假山现在出现在画面下方近处只露石顶，'
     '水面倒映出现在画面中央偏下，芭蕉和桂花在画面右侧角落。整张画面按这个反向机位重画。'),
    ('B08', '欧洲街道',
     '真实照片感的欧洲老城街道下午，石板路在画面下方近处向画面纵深处收窄，'
     '两侧是四层彩色外墙的联排建筑，右侧墙面是赭红色、一层有一道石砌拱券门洞，'
     '左侧墙面是浅黄色、一层是玻璃橱窗和深绿木门框，两侧各挂一盏黑色铁艺壁灯，'
     '远处街道尽头是一座石砌钟楼，天空浅灰。画面里没有人。',
     '把机位转到街道另一头、朝反方向看同一条街：原来在右侧的赭红墙面和石拱券现在出现在画面左侧，'
     '原来在左侧的浅黄墙和橱窗现在出现在画面右侧，两盏铁艺壁灯沿着同一条街继续排列，'
     '石板路继续向画面纵深处收窄，远处现在是另一组彩色外墙而不再是钟楼。整张画面按这个反向机位重画。'),
    ('B09', '美式郊区街道',
     '真实照片感的美国郊区住宅街道上午，沥青路面在画面下方、路缘石和草坪整齐，'
     '画面右侧是一栋两层独栋住宅、浅色壁板墙面、黑色坡屋顶、白色车库门，门前草坪上立着一个信箱，'
     '画面左侧同样是一栋独栋住宅但退得更远、门前两棵行道树，两侧草坪之间有水泥人行道，'
     '远处街道尽头是成排行道树，天空蓝色有薄云。画面里没有人也没有车。',
     '把机位转到街道对面、朝反方向看同一条郊区街：原来在画面右侧的那栋两层住宅现在出现在画面左侧，'
     '信箱和车库门跟着它到左侧，原来在左侧退得更远的住宅和两棵行道树现在出现在画面右侧，'
     '人行道和路缘石沿同一条街继续延伸，远处现在是街道另一头。整张画面按这个反向机位重画。'),
]
for code, name, p_base, p_rev in B_SCENES:
    P[code + '_1'] = p_base
    P[code + '_2'] = p_rev
    REFS[code + '_1'] = []
    EDITS.append({'tag': code + '_2', 'base': code + '_1'})

# ======================= 任务 A：5 场景 × 2 种格子 =======================
TEACHER = '穿黑色立领中山装的年长男老师'
STUDENT = '穿深蓝校服白领口的男学生'
CLASS_SHARED = ('同一间 1980 年代中国高中教室：灰色水泥地、北墙整面绿黑板、东墙整排白框窗、'
                '四排旧木课桌横平竖直排开，午后柔光从右侧窗户斜进来。')

A_JS_6 = (
    '一张 2 行 3 列的拼图，六格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，六格画风统一、光照统一。'
    + CLASS_SHARED + TEACHER + '和' + STUDENT + '是同一组人。'
    '第 1 格（第 1 行左）：教室后方机位朝讲台看，老师站在画面水平正中、纵向中段，学生在画面下方近处低头。'
    '第 2 格（第 1 行中）：老师从画面右后方沿走道走到画面水平正中，七分身，学生背影在画面下方近处。'
    '第 3 格（第 1 行右）：老师停在画面中央偏右的课桌旁，侧身低头看向坐着的学生。'
    '第 4 格（第 2 行左）：特写，老师的手掌按在旧木课桌桌面上，指节和作业本在画面中央，桌面木纹清晰。'
    '第 5 格（第 2 行中）：老师俯身，肩背与桌面接近平行，学生在画面右侧低头伏案。'
    '第 6 格（第 2 行右）：切到反打机位，从学生身后越过他的肩头看老师，学生抬头、脸部近景清晰，'
    '老师正面在画面中上部俯视下来。'
)
A_JS_9 = (
    '一张 3 行 3 列的拼图，九格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，九格画风统一、光照统一。'
    + CLASS_SHARED + TEACHER + '和' + STUDENT + '是同一组人。'
    '第 1 格（第 1 行左）：教室后方机位朝讲台看，老师站在画面水平正中、纵向中段，学生在画面下方近处低头。'
    '第 2 格（第 1 行中）：老师走下讲台，七分身，身体在画面水平正中，朝画面下方走来。'
    '第 3 格（第 1 行右）：老师沿走道前进，中景，画面下方近处是第一排课桌的桌角和学生背影。'
    '第 4 格（第 2 行左）：老师停在课桌旁，侧身低头，学生在画面下方偏右低头伏案。'
    '第 5 格（第 2 行中）：特写，老师的脸部近景，眉头压低、眼神向下看，背景是虚化的黑板与窗光。'
    '第 6 格（第 2 行右）：老师俯身，上身压到桌面上方，右手伸向画面中央的作业本。'
    '第 7 格（第 3 行左）：切到反打机位，从学生身后越过他的肩头看老师，学生后脑在画面左下角，'
    '老师正面俯视下来。'
    '第 8 格（第 3 行中）：反打特写，' + STUDENT + '抬起头直视前方，脸部近景清晰，两侧头发和校服领口完整。'
    '第 9 格（第 3 行右）：双人中近景，老师在画面左侧俯身，学生在画面右侧抬头，两人视线相接。'
)

ST_SHARED = ('同一条真实照片感的中国城市傍晚街道：沥青路面在画面下方，路面向画面纵深处延伸，'
             '两侧是多层楼房，右侧楼房外墙挂着三块不同颜色的招牌，左侧人行道立着两盏路灯、'
             '停着两辆汽车，远处路口有斑马线。')
YOUNG = '穿深灰夹克的年轻男人'
A_ST_6 = (
    '一张 2 行 3 列的拼图，六格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，六格画风统一、光照统一。'
    + ST_SHARED + YOUNG + '是同一个人。'
    '第 1 格（第 1 行左）：大远景，他在画面水平正中、纵向远处，人很小。'
    '第 2 格（第 1 行中）：中远景，他朝镜头走近，人物在画面水平正中、占画面纵向约三分之一。'
    '第 3 格（第 1 行右）：中景，他的上半身在画面中央，右侧招牌在画面上方虚化。'
    '第 4 格（第 2 行左）：中近景，他走到画面下方近处，抬起右臂伸手向画面右侧的车道拦车，动作清楚。'
    '第 5 格（第 2 行中）：侧面机位，他保持举手的姿势站在画面中央，身后一辆车的前灯在画面右侧发亮。'
    '第 6 格（第 2 行右）：特写，他的脸部近景在画面中央，侧头看向画面右侧的车，五官清晰。'
)
A_ST_9 = (
    '一张 3 行 3 列的拼图，九格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，九格画风统一、光照统一。'
    + ST_SHARED + YOUNG + '是同一个人。'
    '第 1 格（第 1 行左）：大远景，他在画面水平正中、纵向远处，人很小。'
    '第 2 格（第 1 行中）：远景，他朝镜头走近，占画面纵向约四分之一。'
    '第 3 格（第 1 行右）：中远景，他在画面中央，背景楼房占上半幅。'
    '第 4 格（第 2 行左）：中景，上半身在画面中央，双手插在夹克口袋里。'
    '第 5 格（第 2 行中）：低机位仰拍中景，路灯从画面下方伸向画面上方，他在画面水平正中。'
    '第 6 格（第 2 行右）：侧后方跟拍，他背对镜头往画面深处走。'
    '第 7 格（第 3 行左）：中近景，他走到画面下方近处、抬起右臂伸手拦车，动作清楚。'
    '第 8 格（第 3 行中）：侧面机位，他举手站在画面中央，一辆车在画面右侧亮着前灯驶近。'
    '第 9 格（第 3 行右）：脸部特写，他侧头看向画面右侧，五官清晰，背景虚化的车灯。'
)

ROOM_SHARED = ('同一间真实照片感的现代家庭客厅：浅灰色布艺三人沙发靠后方墙、正对镜头，沙发前是木质长方形茶几，'
               '画面左侧墙是白色木门，画面右侧墙是落地窗、纱帘半拉开，茶几对面是电视柜和一台黑色电视，'
               '浅色木地板，暖白顶灯。')
MAN_A = '穿黑色立领中山装的年长男人'
MAN_B = '穿深蓝夹克的年轻男人'
A_RM_6 = (
    '一张 2 行 3 列的拼图，六格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，六格画风统一、光照统一。'
    + ROOM_SHARED + MAN_A + '和' + MAN_B + '是两个固定人物，全程面对面坐在沙发上。'
    '第 1 格（第 1 行左）：双人中景，两人在浅灰沙发上相对而坐，年长男人在画面左侧、年轻男人在画面右侧。'
    '第 2 格（第 1 行中）：年长男人的中景，他在画面中央偏右，身体朝向画面左侧。'
    '第 3 格（第 1 行右）：切到反打机位，从年轻男人身后越过他的肩头看年长男人，'
    '年轻男人的肩和后脑在画面左下角，年长男人正脸在画面中央偏右。'
    '第 4 格（第 2 行左）：切到另一个反打机位，从年长男人身后越过他的肩头看年轻男人，'
    '年长男人的肩和后脑在画面右下角，年轻男人正脸在画面中央偏左。'
    '第 5 格（第 2 行中）：特写，年轻男人的脸部近景在画面中央，抬头直视前方，五官清晰。'
    '第 6 格（第 2 行右）：双人中近景，两人同时前倾，年长男人伸手指向画面右侧，两人脸都清晰。'
)
A_RM_9 = (
    '一张 3 行 3 列的拼图，九格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，九格画风统一、光照统一。'
    + ROOM_SHARED + MAN_A + '和' + MAN_B + '是两个固定人物，全程面对面坐在沙发上。'
    '第 1 格（第 1 行左）：双人中景，两人在浅灰沙发上相对而坐，年长男人在画面左侧、年轻男人在画面右侧。'
    '第 2 格（第 1 行中）：年长男人的中景，他在画面中央偏右，身体朝向画面左侧。'
    '第 3 格（第 1 行右）：年轻男人的中景，他在画面中央偏左，身体朝向画面右侧。'
    '第 4 格（第 2 行左）：反打机位，从年轻男人身后越过他的肩头看年长男人，'
    '年轻男人的肩和后脑在画面左下角，年长男人正脸在画面中央偏右。'
    '第 5 格（第 2 行中）：反打机位，从年长男人身后越过他的肩头看年轻男人，'
    '年长男人的肩和后脑在画面右下角，年轻男人正脸在画面中央偏左。'
    '第 6 格（第 2 行右）：特写，年长男人的脸部近景在画面中央偏右，眉头压低，五官清晰。'
    '第 7 格（第 3 行左）：特写，年轻男人的脸部近景在画面中央偏左，抬头直视前方，五官清晰。'
    '第 8 格（第 3 行中）：手部特写，一只手把一只杯子推到茶几边缘，木纹清晰。'
    '第 9 格（第 3 行右）：双人中近景，两人同时前倾说话，两人脸都清晰。'
)

INN_SHARED = ('同一间真实照片感的中国古代客栈房间：粗木梁横在画面上方，画面左侧墙是格扇纸窗、窗纸透进天光，'
              '画面右侧靠墙是一张木床榻和粗布床帐，房间中央偏下是一张方木桌、桌上一只茶壶两只茶碗，'
              '后方墙上是木门和半卷的蓝布门帘，青砖地面，桌上油灯发暖光。')
GA = '穿深灰色长袍、束发髻的年长男人'
GB = '穿深褐色短打、束发髻的年轻男人'
A_INN_6 = (
    '一张 2 行 3 列的拼图，六格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，六格画风统一、光照统一。'
    + INN_SHARED + GA + '和' + GB + '是两个固定人物。'
    '第 1 格（第 1 行左）：双人中景，两人隔着方木桌对峙，年长男人在画面左侧、年轻男人在画面右侧，两人都站着。'
    '第 2 格（第 1 行中）：年长男人的中近景，他在画面中央偏右，下颌收紧，眼神凌厉。'
    '第 3 格（第 1 行右）：切到反打机位，从年轻男人身后越过他的肩头看年长男人，'
    '年轻男人的肩在画面左下角，年长男人正脸在画面中央偏右。'
    '第 4 格（第 2 行左）：年轻男人猛地上半身前倾、右手探向桌面，画面偏左，动作清楚。'
    '第 5 格（第 2 行中）：特写，两只手在桌面上扭打，茶碗翻倒，茶水溅在桌面上。'
    '第 6 格（第 2 行右）：反打机位，从年长男人身后越过他的肩头看年轻男人，'
    '年轻男人正脸在画面中央偏左、挥拳向前，年长男人的肩在画面右下角。'
)
A_INN_9 = (
    '一张 3 行 3 列的拼图，九格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，九格画风统一、光照统一。'
    + INN_SHARED + GA + '和' + GB + '是两个固定人物。'
    '第 1 格（第 1 行左）：双人中景，两人隔着方木桌对峙，年长男人在画面左侧、年轻男人在画面右侧。'
    '第 2 格（第 1 行中）：年长男人的中景，他在画面中央偏右、下颌收紧。'
    '第 3 格（第 1 行右）：年轻男人的中景，他在画面中央偏左、身体前倾。'
    '第 4 格（第 2 行左）：反打机位，从年轻男人身后越过他的肩头看年长男人，年轻男人的肩在画面左下角，'
    '年长男人正脸在画面中央偏右。'
    '第 5 格（第 2 行中）：反打机位，从年长男人身后越过他的肩头看年轻男人，年轻男人正脸在画面中央偏左、'
    '挥拳向前，年长男人的肩在画面右下角。'
    '第 6 格（第 2 行右）：特写，年长男人的脸部近景，眉骨绷紧，五官清晰。'
    '第 7 格（第 3 行左）：特写，年轻男人的脸部近景，咬牙、额角出汗，五官清晰。'
    '第 8 格（第 3 行中）：手部特写，两只手在桌面上扭打，茶碗翻倒，茶水溅在桌面。'
    '第 9 格（第 3 行右）：双人中近景，年轻男人被推得后退半步，背撞到画面右侧的床榻边上。'
)

CT_SHARED = ('同一座真实照片感的中国古典园林庭院：回廊沿画面右侧向画面纵深处延伸、朱红廊柱和挂落清晰，'
             '画面左侧是一面白粉墙、墙上开一个月洞门，庭院中央偏下是一池水面，水池对岸堆着太湖石假山，'
             '角落两株芭蕉，青砖铺地，天光柔和。')
CA = '穿月白色长衫、束发髻的青年男人'
CB = '穿藕荷色襦裙、挽发的年轻女子'
A_CT_6 = (
    '一张 2 行 3 列的拼图，六格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，六格画风统一、光照统一。'
    + CT_SHARED + CA + '和' + CB + '是两个固定人物，隔着庭院水面远远对望。'
    '第 1 格（第 1 行左）：大远景，两人隔着庭院对望，青年男人在画面左侧、女子在画面右侧，都很小。'
    '第 2 格（第 1 行中）：中景，青年男人站在画面中央偏左的月洞门前，身体朝向画面右侧。'
    '第 3 格（第 1 行右）：切到反打机位，从女子身后越过她的肩头看青年男人，'
    '女子的肩和发在画面左下角虚化，青年男人远在画面中央，隔着一池水。'
    '第 4 格（第 2 行左）：中景，女子站在画面中央偏右的廊柱旁，身体朝向画面左侧。'
    '第 5 格（第 2 行中）：切到反打机位，从青年男人身后越过他的肩头看女子，'
    '青年的肩在画面右下角虚化，女子在画面中央偏左的廊下。'
    '第 6 格（第 2 行右）：特写，女子的脸部近景在画面中央，抬眼望向画面左侧，五官清晰。'
)
A_CT_9 = (
    '一张 3 行 3 列的拼图，九格尺寸相同，格与格之间是清晰均匀的细深灰分隔线，九格画风统一、光照统一。'
    + CT_SHARED + CA + '和' + CB + '是两个固定人物，隔着庭院水面远远对望。'
    '第 1 格（第 1 行左）：大远景，两人隔着庭院对望，青年男人在画面左侧、女子在画面右侧，都很小。'
    '第 2 格（第 1 行中）：中景，青年男人站在画面中央偏左的月洞门前，身体朝向画面右侧。'
    '第 3 格（第 1 行右）：中景，女子站在画面中央偏右的廊柱旁，身体朝向画面左侧。'
    '第 4 格（第 2 行左）：反打机位，从女子身后越过她的肩头看青年男人，女子的肩和发在画面左下角虚化，'
    '青年男人远在画面中央，隔着一池水。'
    '第 5 格（第 2 行中）：反打机位，从青年男人身后越过他的肩头看女子，青年的肩在画面右下角虚化，'
    '女子在画面中央偏左的廊下。'
    '第 6 格（第 2 行右）：特写，女子的脸部近景在画面中央，抬眼望向画面左侧，五官清晰。'
    '第 7 格（第 3 行左）：特写，青年男人的脸部近景在画面中央，眉头微蹙，望向画面右侧，五官清晰。'
    '第 8 格（第 3 行中）：手部特写，青年的手握着一枝桂花，背景是虚化的月洞门。'
    '第 9 格（第 3 行右）：双人中近景，两人在回廊下走得更近，隔着画面中央的廊柱对望。'
)

P['A01_6'] = A_JS_6
P['A01_9'] = A_JS_9
P['A02_6'] = A_ST_6
P['A02_9'] = A_ST_9
P['A03_6'] = A_RM_6
P['A03_9'] = A_RM_9
P['A04_6'] = A_INN_6
P['A04_9'] = A_INN_9
P['A05_6'] = A_CT_6
P['A05_9'] = A_CT_9

REFS['A01_6'] = [R_YAN, R_MENG]
REFS['A01_9'] = [R_YAN, R_MENG]
REFS['A02_6'] = [R_MENG]
REFS['A02_9'] = [R_MENG]
REFS['A03_6'] = [R_YAN, R_MENG]
REFS['A03_9'] = [R_YAN, R_MENG]
REFS['A04_6'] = [R_YAN, R_MENG]
REFS['A04_9'] = [R_YAN, R_MENG]
REFS['A05_6'] = [R_YAN, R_MENG]
REFS['A05_9'] = [R_YAN, R_MENG]

# ======================= 任务 C：C1 两段式 =======================
P['C1_OVER'] = (
    '真实照片感的 1980 年代中国高中教室，镜头在课桌这一侧、高度与坐着的人眼齐平，正面朝向老师：'
    + TEACHER + '站在画面上方偏近处，身体前倾俯视画面下方，他的脸在画面上半部占据主要位置、五官清晰；'
    '画面下方近处是一张旧木课桌，坐着的' + STUDENT + '低着头只露出部分头顶和肩；'
    '背景是虚化的绿黑板与窗光，浅景深。'
)
P['C1_REV'] = (
    '真实照片感的教室反打特写，过肩构图：前景是' + STUDENT + '的侧后脑和肩膀，占画面左下方约三分之一并虚化；'
    '画面中央偏右是' + TEACHER + '抬起的正脸，他在画面右侧偏上、低头看向前景的学生，'
    '脸部近景清晰、五官锐利、眼神向下；黑色立领中山装领口完整；背景是虚化的课桌和右侧窗户的高光，浅景深。'
)
REFS['C1_OVER'] = [R_YAN, R_MENG]
REFS['C1_REV'] = [R_YAN, R_MENG]

ORDER = ([c + '_1' for c, _, _, _ in B_SCENES] + [c + '_2' for c, _, _, _ in B_SCENES]
         + ['A01_6', 'A01_9', 'A02_6', 'A02_9', 'A03_6', 'A03_9',
            'A04_6', 'A04_9', 'A05_6', 'A05_9',
            'C1_OVER', 'C1_REV'])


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


def submit(tag, seeds=None):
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
    bad = {k: v for k, v in (got.get('node_errors') or {}).items() if v}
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
            open(out_path(tag), 'wb').write(blob)
            print('[%s] -> %.2f MB' % (tag, len(blob) / 1048576.0), flush=True)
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
                print('[%s] 失败: %s' % (info['tag'], json.dumps(status, ensure_ascii=False)[:1000]), flush=True)
                del pending[pid]
                continue
            if status.get('completed'):
                download(item, info['tag'])
                print('[%s] 完成 %.0f 秒' % (info['tag'], time.time() - info['start']), flush=True)
                del pending[pid]
    for info in pending.values():
        print('[%s] 超时' % info['tag'], flush=True)


if __name__ == '__main__':
    argv = sys.argv[1:]
    if '--list' in argv:
        for t in ORDER:
            print(t)
        sys.exit(0)
    if '--only' in argv:
        tags = [a for a in argv[argv.index('--only') + 1].split(',') if a]
    else:
        tags = list(ORDER)
    print('用例数 %d' % len(tags), flush=True)
    run(tags)
