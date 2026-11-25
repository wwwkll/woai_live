"""六镜第三轮：只重生成仍不合格的 S01/S03/S04/S08。

换策略：
- S01：空景机位图放第一张（锁构图），提示词把持物与人排写死；
- S03：按分镜改成“侧后方近景”，主要看后颈与侧脸，不要求看脸、不要求看镜头；
- S04：空景反打机位图放第一张，所有人必须坐着；
- S08：座位机位图放第一张锁构图，老师俯身、只有两个人。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_multiref_experiments as X
import run_fix_master2 as F

STYLE = ('Full-color indoor photograph, late afternoon hard sunlight comes in from the tall windows, '
         'natural available light, 35mm lens, slight film grain, true skin texture with pores and fine '
         'lines, real imperfections. ')

ROOM = ('One Chinese senior-high classroom: green blackboard on the front wall, low wooden podium in front '
        'of it slightly left of centre, tall windows along the right-hand wall, green door on the back wall, '
        'worn wooden desks in straight rows facing the blackboard. ')

SHOTS = [
    ('final_s01', ['sw2_class_back.png', 'sw2_yandongxing.png', 'sw2_mengchao.png'],
     STYLE + ROOM +
     'Wide shot from the back-left corner of the room. The middle-aged teacher in the plain black high-collar '
     'jacket (look: Picture 2) stands behind the podium, body turned toward the class, HIS RIGHT HAND RAISED '
     'HOLDING A SMALL MONSTROUS SKULL SPECIMEN UP BESIDE HIS HEAD, HIS LEFT HAND HOLDING A POLISHED ALLOY '
     'BLADE at chest height. About thirty classmates in navy track uniforms (look: Picture 3 for the one in '
     'the last row) SIT AT EVERY DESK with bodies facing the podium, most asleep with faces in their folded '
     'arms. '
     'STRICT: every student SEATED, nobody standing; every desk in the middle and far rows is occupied by a '
     'sleeping student; the boy of Picture 3 sits in the last row by the right-hand windows, head lifted '
     'half out of his arms, red sleep crease on his cheek.'),
    ('final_s03', ['sw2_mengchao.png', 'sw2_s03.png'],
     STYLE + ROOM +
     'Close shot from BEHIND AND TO THE SIDE of the teenage boy in the navy track uniform (look: Picture 1) '
     'sitting at his desk in the last row by the right-hand windows. The camera is behind his right shoulder: '
     'we see mostly the back of his head, his nape, his right shoulder and his folded arms on the desk; only '
     'a sliver of his profile is visible as his head lifts out of his arms, a deep red sleep crease on the '
     'cheek, his hair messy. He is looking down at the desk and then toward the window, NOT at the camera. '
     'A classmate asleep at the neighbouring desk is blurred behind him; the blackboard is far away on the '
     'left; shallow depth of field.'),
    ('final_s04', ['sw2_class_front.png', 'sw2_yandongxing.png', 'sw2_classmates.png'],
     STYLE + ROOM +
     'Reverse wide shot: camera at the front-left of the room beside the podium, standing eye level, looking '
     'back over the desks toward the class; the blackboard is behind this camera; tall windows run along the '
     'LEFT edge of the frame. The teacher in the black high-collar jacket (look: Picture 2) stands at the '
     'podium at the left edge, body turned back toward the class, seen three quarters from behind, his right '
     'arm raised so the skull specimen shows above his shoulder, the alloy blade in the other hand. '
     'The classmates (look: Picture 3) SIT AT THEIR DESKS in the rows, bodies facing the blackboard, turning '
     'only their heads and upper bodies toward the last row by the right-hand windows: two laughing, two '
     'whispering. '
     'STRICT: every student is SEATED on a chair behind a desk; NOBODY stands in the aisles; no standing '
     'student at all; the front desks are empty.'),
    ('final_s08', ['cr_s08_crop.png', 'sw2_yandongxing.png', 'sw2_mengchao.png'],
     STYLE + ROOM +
     'Camera at the last row by the windows, close behind and slightly above the head and shoulder of the '
     'teenage boy at his desk (look: Picture 3), his dark hair and navy shoulder filling the lower right of '
     'the frame. Past his head the middle-aged teacher in the black high-collar jacket (look: Picture 2) '
     'leans down over the same desk, both hands planted on the desk edge, his face large and close in frame, '
     'staring down at the boy; the boy tilts his face up at him, throat moving, mouth opening, red sleep '
     'crease on his cheek. Camera slightly below the teacher eye line. '
     'STRICT: exactly two people in frame, the teacher is the only adult, nobody else in the room.'),
]


def main():
    info = F.wait_ready()
    for name, refs, prompt in SHOTS:
        X.run_multi(info, refs, prompt, name + '_r3', denoise=0.88, seed=6300 + len(name), mask='mk_blank_mask.png')
        print('done', name, flush=True)


if __name__ == '__main__':
    main()
