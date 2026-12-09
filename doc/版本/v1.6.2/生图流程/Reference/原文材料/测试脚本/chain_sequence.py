# -*- coding: utf-8 -*-
"""一帧带一段 · 四格连推：一次提交，脚本自动一张接一张跑。

第 1 格用现成的 s03-fix.png，后面三格依次以上一格的成品当参考图。
每一格都把相关定妆照接进去（老师、孟超、同学群像），避免人物长串。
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

F1 = os.path.join(OUT, 's03-fix.png')

S2 = (
    '这是同一间教室、同一个机位的下一个瞬间。画面里的门窗位置、课桌排数、光向都不变。'
    '参考图 1 是上一帧；参考图 2 是老师严东兴的长相与服装；参考图 3 是最后排这个男生孟超的长相与服装；'
    '参考图 4 是其余同学的长相与校服。三张定妆照只取长相与服装，不要照搬它们的构图与背景。'
    '老师已经走下讲台东侧的台阶，正沿着画面右侧靠窗的那条通道朝最后排走：'
    '他右手在身侧垂着握刀、刀尖朝下，左手提着灰白的颅骨标本；他边走边把脸转向最后排这个男生，'
    '身体侧对镜头。靠窗通道的地面上铺着一条窗光的长亮带，他的鞋底正踩在亮带上。'
    '全班仍然趴在桌面上，没有人抬头；最后排这个男生姿势不变，背对镜头，'
    '只看得见他的后脑、头发、后颈与后背。'
    '写实电影质感实拍照片，35 毫米胶片，真人肤质、毛孔与汗，不是 3D 渲染、不是游戏画面、不是插画。'
    '严格照参考图：窗与门的位置、课桌的数量与排布、光的方向都不变；不增加或减少任何人物与物件。'
)

S3 = (
    '还是同一间教室、同一个机位，紧接上一帧。参考图 1 是上一帧；参考图 2 是老师严东兴的长相与服装；'
    '参考图 3 是最后排男生孟超的长相与服装；参考图 4 是其余同学的长相与校服。'
    '老师已经停在最后排这个男生的右手边、也就是画面右侧的通道里：他不再走，身体转向这个男生，'
    '上半身向前俯下来，脸离这个男生不到一臂，满额是汗，眼睛看着他。'
    '他左手里仍旧提着那个灰白的颅骨标本，右手已经空着、垂在身侧，刀不在他手上。'
    '画面中央偏左是最后排这个男生，仍然坐在椅子上、背对镜头，只看得见后脑、头发与两肩；'
    '他右手边隔一个座位的那张空课桌上，横放着一把宽厚的合金战刀，刀面反着窗光。'
    '靠窗通道地面的窗光长亮带、全班趴着的人、窗与黑板的位置都跟上一帧一致。'
    '写实电影质感实拍照片，35 毫米胶片，真人肤质、毛孔与汗，不是 3D 渲染、不是游戏画面、不是插画。'
    '严格照参考图：不增加或减少任何人物与物件。'
)

S4 = (
    '同一场戏，镜头切到反打：机位换到这个男生的正前方偏西、平视略低，朝画面深处偏右看，'
    '特写，只取他的脸与两肩，固定机位。参考图 1 是上一帧；参考图 2 是孟超的长相与服装；'
    '参考图 3 是老师严东兴的长相与服装；定妆照只取长相与服装，不要照搬构图与背景。'
    '孟超已经抬起脸，脸转向画面右侧俯下身来的老师，眼睛睁大看着老师，嘴张开、像刚说出一句话；'
    '他左脸颊上一道深红的睡痕，额角与颊侧有汗，乱糟糟的头发被汗粘在额上。'
    '画面右缘是他对面老师俯下来的深色肩背，只露一条边、虚化，不露脸。'
    '他身后是同排的椅背与虚化的课桌，东墙的窗光从画面右侧照进来，照亮他朝窗那半边脸。'
    '写实电影质感实拍照片，35 毫米胶片，真人肤质、毛孔与汗，不是 3D 渲染、不是游戏画面、不是插画。'
    '严格照参考图：窗与门的位置、光的方向都不变；画面里清楚的人只有孟超一个。'
)


def run(tag, refs, prompt):
    imgs = list(refs)
    pid = G.submit(O.wf(imgs, prompt))
    print(f'[{tag}] 提交 {pid} refs={len(imgs)}', flush=True)
    hist = G.wait(pid)
    outs = [v for node in hist.get('outputs', {}).values() for v in node.get('images', [])]
    if not outs:
        print(f'[{tag}] 失败', json.dumps(hist, ensure_ascii=False)[:600], flush=True)
        return None
    saved = None
    for im in outs:
        q = urllib.parse.urlencode({'filename': im['filename'], 'subfolder': im.get('subfolder', ''),
                                    'type': im.get('type', 'output')})
        with urllib.request.urlopen(f'{M.COMFY}/view?{q}', timeout=180) as r:
            blob = r.read()
        dst = os.path.join(OUT, f'{tag}.png')
        open(dst, 'wb').write(blob)
        saved = dst
        print(f'[{tag}] -> {dst}', flush=True)
    with open(os.path.join(OUT, f'{tag}-prompt.txt'), 'w', encoding='utf-8') as f:
        f.write(prompt + '\n\n--- negative ---\n' + O.NEG + f'\n\nrefs={imgs}\n')
    return saved


def main():
    yd = M.upload_image(os.path.join(M.HERE, 'assets', '角色_严东兴.png'))['name']
    mc = M.upload_image(os.path.join(M.HERE, 'assets', '角色_孟超.png'))['name']
    cls = M.upload_image(os.path.join(M.HERE, 'assets', '角色_同班同学.png'))['name']

    prev = M.upload_image(F1)['name']
    f2 = run('seq-2-walk', [prev, yd, mc, cls], S2)
    if not f2:
        return
    prev = M.upload_image(f2)['name']
    f3 = run('seq-3-reach', [prev, yd, mc, cls], S3)
    if not f3:
        return
    prev = M.upload_image(f3)['name']
    run('seq-4-reverse', [prev, mc, yd], S4)


if __name__ == '__main__':
    main()
