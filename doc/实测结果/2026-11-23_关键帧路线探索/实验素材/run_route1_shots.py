"""路线 1 首轮：全景派生背景 + 每镜独立生成人物（不做任何拼接修补）。

背景取自教室 360 全景投影出的方向视图：
- 后侧过肩（朝向黑板）用 yaw 0；
- 反打（从讲台侧看全班）用 yaw 180。
"""
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_fix_master2 as F

D = F.OUT_DIR
INP = F.INPUT_DIR

STYLE = ('Full-color indoor photograph, late afternoon hard sunlight comes in from the tall windows, '
         'natural available light, true skin texture with pores and fine lines, slight film grain, real '
         'imperfections. ')

ROOM = ('Room, fixed: green blackboard on the front wall, low wooden podium in front of it slightly left '
        'of centre, tall windows along the right-hand wall, green door on the back wall, worn wooden desks '
        'in straight rows facing the blackboard. ')

PEOPLE_WIDE = (
    'An adult male teacher in his forties with short black hair and a plain black high-collar jacket STANDS '
    'BEHIND THE PODIUM, his body turned toward the back of the room so he faces the whole class, his right '
    'hand raised holding a small monstrous skull specimen, his left hand holding a polished alloy blade. '
    'About thirty senior-high students in navy-blue track uniforms with white collar stripes SIT AT THEIR '
    'OWN DESKS, every one of them with the body squarely facing the podium and the blackboard, nobody '
    'turned toward the windows or the back wall; most have their faces pressed into their own folded arms '
    'on the desk, asleep; a few prop their chins on one hand, still facing the front. '
    'In the last row by the right-hand windows one boy with messy black hair sits with his body facing the '
    'podium, his head just lifted half out of his folded arms, his eyes looking toward the podium, not '
    'toward the camera, a red sleep crease on his cheek. ')

CAM_WIDE = ('Camera: at the back-left corner of the room, standing eye level, looking straight toward the '
            'front wall; the blackboard and podium sit centre-left, the tall windows fill the right side, '
            'and the near foreground is the backs of two sleeping classmates and their desk edges. ')

TEACHER_ONLY = (
    'An adult male teacher in his forties with short black hair and a plain black high-collar jacket stands '
    'behind the low wooden podium, turned toward the class, right hand raised holding a small monstrous '
    'skull specimen, left hand holding a polished alloy blade; he is the only adult in the room. ')

CLASS_REVERSE = (
    'About thirty senior-high students in navy-blue track uniforms with white collar stripes SIT AT THEIR '
    'OWN DESKS in the rows between the camera and the blackboard; their bodies face the blackboard and the '
    'podium, so from this camera we see their faces turned toward the front; most are slumped asleep with '
    'their faces in their arms, some lift their heads and turn toward the last row by the window. '
    'No student stands up. ')

CAM_REVERSE = ('Camera: at the front-left of the room beside the podium, standing eye level, looking back '
               'toward the seated class; the blackboard is behind the camera, the tall windows run along '
               'the left side of the frame edge, and the rows of desks recede toward the back wall. ')


def main():
    for src, dst in (('classv_0.png', 'bg_front.png'), ('classv_180.png', 'bg_back.png')):
        shutil.copyfile(os.path.join(D, src), os.path.join(INP, dst))
    info = F.wait_ready()
    p1 = STYLE + ROOM + PEOPLE_WIDE + CAM_WIDE + 'Every student is seated on a chair with feet on the floor.'
    out1 = F.refine(info, 'bg_front.png', 'mk_students_mask.png', p1, 'route1_s01', denoise=0.75, seed=8801)
    print('s01 ->', out1, flush=True)
    p2 = STYLE + ROOM + 'The teacher stands at the podium beside the blackboard, turned toward the class, '
    p2 += 'specimen raised in his right hand, blade in his left, frozen mid-lecture, the only adult. '
    p2 += CLASS_REVERSE + CAM_REVERSE + 'Every student is seated with feet on the floor.'
    out2 = F.refine(info, 'bg_back.png', 'mk_blank_mask.png', p2, 'route1_s04', denoise=0.75, seed=8802)
    print('s04 ->', out2, flush=True)


if __name__ == '__main__':
    main()
