"""六镜第二轮：只重生成第一轮不合格的五张（S01/S02/S03/S04/S08）。

针对第一轮的具体违规加约束：
- S01/S04：所有人必须坐着，画面里不许有站立的学生；
- S02：全画面只有老师一个人；
- S03：视线朝前、不朝镜头；
- S08：老师俯身撑在孟超桌上，保持老师定妆脸，画面里只有两个人。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_multiref_experiments as X
import run_fix_master2 as F

STYLE = ('Full-color indoor photograph, late afternoon hard sunlight comes in from the tall windows on the '
         'right-hand wall, natural available light, 35mm lens, slight film grain, true skin texture with '
         'pores and fine lines, real imperfections. ')

ROOM = ('The room is one Chinese senior-high classroom: green blackboard on the front wall, low wooden '
        'podium in front of it slightly left of centre, tall windows along the right-hand wall, green door on '
        'the back wall, worn wooden desks in straight rows facing the blackboard. ')

TEACHER = ('The middle-aged male teacher keeps the exact face, short black hair and plain black high-collar '
           'jacket of Picture %d. ')

BOY = ('The teenage boy keeps the exact face, messy black hair and navy-blue track uniform with white collar '
       'stripes of Picture %d. ')

SHOTS = [
    ('final_s01', ['sw2_class_back.png', 'sw2_yandongxing.png', 'sw2_mengchao.png'],
     STYLE + TEACHER % 2 + BOY % 3 + ROOM +
     'Wide shot from the back-left corner of the room at standing eye level, looking toward the front wall. '
     'The teacher stands behind the podium, body turned toward the class, right hand raised holding a small '
     'monstrous skull specimen, left hand holding a polished alloy blade, eyes sweeping the room. '
     'About thirty classmates sit at their own desks WITH THEIR BODIES FACING THE PODIUM: most have their '
     'faces pressed into their folded arms asleep, a few prop their chins on one hand. '
     'STRICT: every student is SEATED on a chair; NOBODY STANDS in the aisles or between the desks; no '
     'standing student at all. In the last row by the windows the teenage boy sits with his body facing the '
     'podium, head lifted half out of his arms, red sleep crease on his cheek.'),
    ('final_s02', ['sw2_yandongxing.png', 'sw2_s02.png'],
     STYLE + TEACHER % 1 + ROOM +
     'Medium close-up from slightly below, the green blackboard filling the wall behind. '
     'ONLY ONE PERSON IN THE ENTIRE FRAME: the teacher, standing behind the podium, body turned toward the '
     'class, right hand raised holding the skull specimen beside his face, left hand holding the alloy blade '
     'at chest height, jaw set, eyes moving across the rows. '
     'STRICT: no student, no second adult, nobody else anywhere in the picture; the desks in the near corner '
     'are empty.'),
    ('final_s03', ['sw2_mengchao.png', 'sw2_s03.png'],
     STYLE + BOY % 1 + ROOM +
     'Close shot from behind and slightly above the teenage boy at his desk in the last row by the '
     'right-hand windows. His body still faces the front of the room; his shoulder and back snap up as he '
     'jerks awake; his head lifts half out of his folded arms; a deep red sleep crease is pressed from his '
     'cheekbone toward his ear. '
     'His eyes look toward the front of the room, off frame to the LEFT, unfocused; he is NOT looking at the '
     'camera. A classmate asleep at the neighbouring desk is blurred behind him; the blackboard is far away '
     'on the left; shallow depth of field.'),
    ('final_s04', ['sw2_class_front.png', 'sw2_yandongxing.png', 'sw2_classmates.png'],
     STYLE + TEACHER % 2 + ROOM +
     'Reverse wide shot: camera at the front-left of the room beside the podium, standing eye level, looking '
     'back over the desks toward the seated class; the blackboard is behind this camera. '
     'The teacher stands at the podium on the left edge of frame, body turned back toward the class, seen '
     'three quarters from behind, right arm raised so the skull specimen shows above his shoulder, blade in '
     'the other hand. '
     'The classmates sit at their own desks, bodies facing the blackboard, and turn only their heads and '
     'upper bodies toward the last row by the right-hand windows: two laughing, two whispering. '
     'STRICT: every student is SEATED; nobody stands up; nobody walks in the aisles.'),
    ('final_s08', ['sw2_mengchao.png', 'sw2_yandongxing.png', 'cr_s08_crop.png'],
     STYLE + BOY % 1 + TEACHER % 2 + ROOM +
     'Camera at the last row by the windows, close behind and slightly above the head and shoulder of the '
     'teenage boy at his desk, his dark hair and navy shoulder filling the lower right of the frame. '
     'Past his head the teacher leans down over the same desk, both hands planted on the desk edge, his face '
     'large and close in frame, staring down at the boy, keeping the exact face of Picture 2; the boy tilts '
     'his face up at him, throat moving, mouth opening. '
     'STRICT: exactly two people in frame, the teacher is the only adult; no other students in frame.'),
]


def main():
    info = F.wait_ready()
    for name, refs, prompt in SHOTS:
        X.run_multi(info, refs, prompt, name + '_r2', denoise=0.9, seed=5200 + len(name), mask='mk_blank_mask.png')
        print('done', name, flush=True)


if __name__ == '__main__':
    main()
