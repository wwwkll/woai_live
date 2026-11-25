"""修两张：S02 桌椅乱、S04 学生坐反（坐在桌子错误一侧）。

S02：桌椅写成“笔直成排、椅子塞在桌下、桌面朝黑板”，并给该镜空景机位图当第二参考。
S04：写清“学生坐在课桌后方：桌子在人物与镜头之间，桌面朝着黑板”，避免坐反。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_multiref_experiments as X
import run_fix_master2 as F

STYLE = ('Full-color indoor photograph, late afternoon hard sunlight comes in from the tall windows on the '
         'right-hand wall, natural available light, 35mm lens, slight film grain, true skin texture with '
         'pores and fine lines, real imperfections. ')

ROOM = ('One Chinese senior-high classroom: green blackboard on the front wall, low wooden podium in front '
        'of it slightly left of centre, tall windows along the right-hand wall, worn wooden desks arranged '
        'IN STRAIGHT PARALLEL ROWS facing the blackboard, every chair tucked behind its own desk. ')

S02 = (STYLE + ROOM +
       'Medium close-up from slightly below of the middle-aged teacher (exactly the man of Picture 1: short '
       'black hair, plain black high-collar jacket) standing behind the podium at the front of the room, his '
       'body turned toward the class, his right hand raised holding a small monstrous skull specimen up '
       'beside his face, his left hand holding a polished alloy blade at chest height, jaw set, eyes moving '
       'across the rows. The green blackboard fills the wall behind him. '
       'The empty desks in the foreground stand in straight parallel rows, all facing the blackboard, chairs '
       'tucked neatly behind them. STRICT: only one person in frame; the desks are tidy and level; no desk '
       'floating, no desk turned sideways.')

S04 = (STYLE + ROOM +
       'Reverse wide shot: camera at the front-left of the room beside the podium, standing eye level, '
       'looking back over the desks toward the class; the blackboard is behind this camera; the tall windows '
       'run along the LEFT edge of the frame. The teacher (face as Picture 2) stands at the podium at the '
       'left edge, body turned back toward the class, seen three quarters from behind, right arm raised with '
       'the skull specimen, the blade in his other hand. The classmates (look: Picture 3) SIT BEHIND THEIR '
       'DESKS IN STRAIGHT ROWS: each student sits on the chair which is on the far side of his desk from this '
       'camera, so the desk top and desk edge are BETWEEN THE CAMERA AND THE STUDENT, and the student faces '
       'the blackboard behind the camera. They turn only their heads and upper bodies toward the last row by '
       'the windows: two laughing, two whispering, the rest slumped asleep. '
       'STRICT: every student seated behind a desk, desk in front of the chest, nobody sitting on the aisle '
       'side, nobody standing.')


def main():
    info = F.wait_ready()
    X.run_multi(info, ['sw2_yandongxing.png', 'sw2_s02.png'], S02, 'final_s02_r5',
                denoise=0.9, seed=14901, mask='mk_blank_mask.png')
    X.run_multi(info, ['sw2_yandongxing.png', 'sw2_class_front.png', 'sw2_classmates.png'], S04,
                'final_s04_r5', denoise=0.88, seed=14902, mask='mk_blank_mask.png')
    print('fix2 done', flush=True)


if __name__ == '__main__':
    main()
