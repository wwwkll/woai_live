# -*- coding: utf-8 -*-
"""修「找不到男主」：把孟超的定妆图接进去，并在提示词里指明哪个块对应哪张参考图。

上一轮的问题：白模里蓝块只是位置标记，成品里那个男生跟其他同学长得一模一样，
因为提示词只说了「蓝色块对应的男生」，没说他长什么样，也没把他的定妆图接进去。
"""
import json
import os
import urllib.parse
import urllib.request

import make_plates as M
import gen_two_by_standard as G
import obey_test as O

OUT = os.path.join(M.HERE, 'plates', 'obey2')
os.makedirs(OUT, exist_ok=True)

IDENT = (
    '参考图 2 是老师的定妆照，参考图 3 是主角孟超的定妆照。'
    '红色块对应的那个人就是参考图 2 里的老师，五官、发型、服装严格照参考图 2；'
    '蓝色块对应的那个人就是参考图 3 里的孟超，五官、发型、服装严格照参考图 3。'
    '不要照搬这两张定妆照的构图与背景，只用它们的长相与服装。'
)

S02 = (
    '从教室南端靠窗通道上、后门内侧一步的位置，朝正北看整条纵深，固定机位不移动。'
    '画面正前方是北墙，整面墙是一块墨绿色黑板；黑板前有一级抬高的水泥讲台，是台面不是讲桌。'
    '画面左侧是西墙，靠前端有一道关着的木门。'
    '画面右缘是东墙整排白框窗与窗台，窗外是午后强白光。'
    '中间与左侧是四排木课桌，一排排从近处退到黑板前。'
    + O.COLOR_NOTE +
    '红色块对应的老师：站在讲台上，靠近黑板中间偏左的位置，面朝镜头这一侧，'
    '身上穿深色教师制服，两只手叠在身前；距离远、又处在窗光逆光里，五官看不清，但人必须在讲台上。'
    '蓝色块对应的孟超：坐在离镜头最近的那张课桌后（第 4 排东端），正对黑板坐，所以背对镜头——'
    '画面里只看到他的后脑、乱发、后颈与肩背，看不到正脸、眼睛和嘴；'
    '他的头发是整间教室里最乱的一个，明显比其他同学的头发更蓬乱；'
    '上身向前伏在桌面上，脸压在自己交叠的手臂上，一动不动；'
    '他的长相、发型、服装照参考图 3，要和周围同学区分得开。'
    '白色块对应的其他学生：一排排坐在各自课桌后，全部趴着，脸朝桌面或偏向窗户一侧，'
    '没有人抬头，没有人面对镜头。'
    + IDENT +
    '午后强光从画面右侧整排窗户斜射进来，落在中部与西部的课桌上，形成长条光斑；'
    '画面右侧亮，左侧与讲台一带偏暗；远处老师被窗光勾出轮廓。'
    + O.MATERIAL + O.LOCK + O.LOOK
)

S03 = (
    '从教室最后一排东端那张课桌的南侧、略高于桌面，朝北偏东看，中近景，固定机位。'
    '画面右缘是东墙的窗台与斜光，以及一张椅背；近处是课桌面与桌沿；'
    '画面中北部是更前面的课桌与椅背，远处虚化；地面是灰色水泥地。'
    '画面最上方、最远处的讲台位置能看到一个在场的成年人，也就是老师：'
    '他在很远的讲台附近，只露出身形的一部分，处在窗光里，读不清五官，但人必须在画面里。'
    + O.COLOR_NOTE +
    '蓝色块对应的孟超：坐在离镜头最近的那张课桌后的椅子上，正对黑板坐，所以背对镜头——'
    '画面里只看到他的后脑、乱糟糟的黑发、后颈与肩背，看不到正脸、眼睛和嘴；'
    '他的长相、发型、服装照参考图 2，是这间教室里最乱的头发；'
    '上身向前伏在桌面上，脸压在自己交叠的手臂上，双臂交叠在桌沿以内，一动不动。'
    '他右肩一侧是东墙的窗台。他左手边那张课桌空着，没有人坐。'
    '其余远处课桌后坐着学生，全部趴着，脸朝桌面。'
    + IDENT.replace('参考图 2 是老师的定妆照，参考图 3 是主角孟超的定妆照。'
                    '红色块对应的那个人就是参考图 2 里的老师，五官、发型、服装严格照参考图 2；'
                    '蓝色块对应的那个人就是参考图 3 里的孟超，五官、发型、服装严格照参考图 3。',
                    '参考图 2 是主角孟超的定妆照；蓝色块对应的那个人就是参考图 2 里的孟超，'
                    '五官、发型、服装严格照参考图 2。')
    .replace('不要照搬这两张定妆照的构图与背景，只用它们的长相与服装。',
             '不要照搬这张定妆照的构图与背景，只用它的长相与服装。')
    + '午后的斜光从画面右侧的窗户照进来，落在他的肩背与桌角上；他右侧亮，另一侧偏暗。'
    + O.MATERIAL + O.LOCK + O.LOOK
)


def run(tag, wm_name, refs, prompt):
    imgs = [wm_name] + refs
    pid = G.submit(O.wf(imgs, prompt))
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
        f.write(prompt + '\n\n--- negative ---\n' + O.NEG + f'\n\nrefs={imgs}\n')


def main():
    wm02 = M.upload_image(os.path.join(M.HERE, 'blockout', 'people', 'wmp-s02.png'))['name']
    wm03 = M.upload_image(os.path.join(M.HERE, 'blockout', 'people', 'wmp-s03.png'))['name']
    yd = M.upload_image(os.path.join(M.HERE, 'assets', '角色_严东兴.png'))['name']
    mc = M.upload_image(os.path.join(M.HERE, 'assets', '角色_孟超.png'))['name']
    run('s02', wm02, [yd, mc], S02)
    run('s03', wm03, [mc], S03)


if __name__ == '__main__':
    main()
