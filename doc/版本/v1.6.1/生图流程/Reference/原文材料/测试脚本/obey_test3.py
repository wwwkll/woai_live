# -*- coding: utf-8 -*-
"""服从性测试第三轮（修复版）：s03 白模 + 三张定妆（孟超、严东兴、同班同学群像）。

本轮只改提示词的方位表述与主角朝向写法（见 问题记录_S03主角朝向.md），
白模、种子、参考图、步数、CFG、尺寸都不动。
"""
import json
import os
import urllib.parse
import urllib.request

import make_plates as M
import gen_two_by_standard as G
import obey_test as O

OUT = r'C:\woai_live\_obey3'
os.makedirs(OUT, exist_ok=True)

COLOR_NOTE = (
    '参考图 1 是这一镜的构图与光位依据：画面里的站立与坐着的人用纯色块表示位置。'
    '红色块是画面最深处讲台上站着的老师，蓝色块是离镜头最近、趴在桌上的这个男生，'
    '白色块是其余学生。这些颜色只是位置标记，最终画面里必须是真实的中国人、正常肤色；'
    '画面中不能出现任何红色、蓝色、白色的纯色人体，也不能出现方块状的人。'
)

REF_ROLES = (
    '参考图 2 是最近这个男生（孟超）的长相与服装，不要照搬它的构图与背景；'
    '参考图 3 是画面最深处讲台上老师（严东兴）的长相与服装，不要照搬它的构图与背景；'
    '参考图 4 是其余同学的长相、校服与趴伏姿态，不要照搬它的构图与背景。'
)

S03 = (
    # 机位
    '从离镜头最近这个男生的背后、略高于桌面，朝画面深处偏右看，中近景，固定机位、整镜不移动，'
    '焦点在这个男生的后脑、乱发与两肩。'
    # 空间实况
    '画面右缘是整排白框窗、窗台与落下来的一道斜光，右缘还带一张椅背；'
    '画面下方最近处是最后排这张课桌的桌面与桌沿；'
    '画面中部往深处，是一排排更前面的课桌与椅背，越远越小、远处虚化；'
    '地面是灰色水泥地；画面最深处是整面墨绿色黑板，黑板前有一级抬高的水泥讲台，讲台是台面、不是讲桌。'
    # 这一镜看不见什么
    '本镜画面里没有门；除画面右缘这四扇窗外，不出现第二组窗；画面里没有讲桌。'
    # 人
    + COLOR_NOTE +
    '蓝色块对应的男生就是孟超：他坐在离镜头最近的那张椅子上，整个人背对镜头，脸朝着画面深处那面黑板。'
    '镜头就在他背后，画面里只出现他的后脑勺、乱蓬蓬的黑发、后颈、后背和两肩；'
    '他的脸朝下，压在他身体前方那张桌面上，被他的头和手臂挡住——'
    '画面里看不到他的脸，看不到眼睛，看不到鼻子和嘴。'
    '他的课桌在离镜头远的一侧、在他身体前方，不在他和镜头之间；'
    '他的两条前臂压在那张桌面上，被他的身体挡住。'
    '他的校服衬衫被汗贴在背上，头发是整间教室里最乱的一个。'
    '他右手边隔一个座位的那张课桌空着，没有人坐；他右手一侧就是画面右缘的窗台与斜光。'
    '红色块对应的老师：站在画面最深处的讲台正中，面朝镜头这一侧、朝着全班，'
    '身体略偏向自己的左手一侧；他右手握刀、左手提着一个灰白的标本，'
    '因为距离远、又在窗光的逆光里，五官读不清，但人必须站在讲台上。'
    '白色块对应的其他同学：分四排坐在各自的课桌后，全部趴伏在桌面上，'
    '脸朝桌面或偏向自己右手边的窗户，没有人抬头，没有人面对镜头。'
    + REF_ROLES +
    # 光
    '午后的强光从画面右缘整排窗户斜射进来，在靠窗通道的地面上铺出一条长亮带，'
    '并落在中西部课桌的桌角上；画面右缘亮，左侧与讲台一带偏暗；'
    '他靠窗那一侧的头发与肩背被窗光勾亮，脸仍被他自己挡住。'
    # 材质 + 锁定
    + O.MATERIAL + O.LOCK + O.LOOK
)


def run(tag, wm_name, refs, prompt):
    imgs = [wm_name] + refs
    pid = G.submit(O.wf(imgs, prompt))
    print(f'[{tag}] 提交 {pid} refs={len(imgs)}', flush=True)
    hist = G.wait(pid)
    outs = [v for node in hist.get('outputs', {}).values() for v in node.get('images', [])]
    if not outs:
        print(f'[{tag}] 失败', json.dumps(hist, ensure_ascii=False)[:600], flush=True)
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
    wm03 = M.upload_image(os.path.join(M.HERE, 'blockout', 'people', 'wmp-s03.png'))['name']
    yd = M.upload_image(os.path.join(M.HERE, 'assets', '角色_严东兴.png'))['name']
    mc = M.upload_image(os.path.join(M.HERE, 'assets', '角色_孟超.png'))['name']
    cls = M.upload_image(os.path.join(M.HERE, 'assets', '角色_同班同学.png'))['name']
    run('s03-fix', wm03, [mc, yd, cls], S03)


if __name__ == '__main__':
    main()
