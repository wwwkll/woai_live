"""路线矩阵：同一个镜头（S01 教室后侧过肩）用不同路线各生成一张，横向比较。

B = 路线3 多参考图直接生成（空景机位图 + 老师 + 群像）
C = 路线5 空景低强度细化（保留几何，加人）
D = 路线2 近义：全景方向图 + 老师 + 群像（多参考 + 全景背景）
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_fix_master2 as F

STYLE = ('Full-color indoor photograph, late afternoon hard sunlight comes in from the tall windows on the '
         'right, natural available light, true skin texture with pores and fine lines, slight film grain, '
         'real imperfections. ')
ROOM = ('A Chinese senior-high classroom: green blackboard on the front wall, low wooden podium in front of '
        'it slightly left of centre, tall windows along the right-hand wall, green door on the back wall, '
        'worn wooden desks in straight rows facing the blackboard. ')
TEACHER = ('An adult male teacher in his forties with short black hair and a plain black high-collar jacket '
           'comes first in the frame: he stands behind the podium, body turned toward the class, his right '
           'hand raised holding a small monstrous skull specimen, his left hand holding a polished alloy '
           'blade. ')
CLASS = ('Behind and around him about thirty senior-high students in navy-blue track uniforms with white '
         'collar stripes sit at their own desks, every body squarely facing the podium and the blackboard; '
         'most have their faces pressed into their folded arms asleep, a few prop their chins on one hand. '
         'In the last row by the right-hand windows one boy with messy black hair sits facing the podium, '
         'his head lifted half out of his arms, looking toward the podium, a red sleep crease on his cheek. ')
CAM = ('Camera at the back-left corner of the room, standing eye level, looking toward the front wall: the '
       'podium and teacher are centre-left, the windows fill the right side, the near foreground is two '
       'sleeping classmates seen from behind. ')

PROMPT = STYLE + TEACHER + CLASS + ROOM + CAM + 'Every student sits with feet on the floor.'


def main():
    info = F.wait_ready()
    out_b = F.refine(info, 'sw2_class_back.png', 'mk_blank_mask.png', PROMPT, 'matrix_B_direct',
                     denoise=0.8, seed=9101)
    print('B ->', out_b, flush=True)
    out_c = F.refine(info, 'sw2_class_back.png', 'mk_blank_mask.png', PROMPT, 'matrix_C_lowdenoise',
                     denoise=0.4, seed=9102)
    print('C ->', out_c, flush=True)
    out_d = F.refine(info, 'bg_front.png', 'mk_blank_mask.png', PROMPT, 'matrix_D_pano_refs',
                     denoise=0.8, seed=9103)
    print('D ->', out_d, flush=True)


if __name__ == '__main__':
    main()
