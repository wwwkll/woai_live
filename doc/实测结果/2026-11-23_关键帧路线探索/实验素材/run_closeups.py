"""定妆照驱动的近景测试：主角孟超近景、老师近景，检验身份保持与电影质感。

每组两张参考图：第一张是人物定妆照（身份依据），第二张是所在场景/机位。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_multiref_experiments as X
import run_fix_master2 as F

STYLE = ('Full-color indoor photograph, late afternoon hard sunlight from the tall windows on the right, '
         'natural available light, 50mm lens, shallow depth of field, true skin texture with pores and fine '
         'lines, slight film grain, real imperfections. ')

IDENT_NOTE = ('Picture 1 is this character, keep his face shape, eyes, nose, mouth, hairstyle and the exact '
              'same clothing; do not copy the reference framing, do not turn him into a different person, '
              'no other adult in frame. ')

SHOTS = [
    ('cu_mengchao_a', ['sw2_mengchao.png', 'sw2_class_back.png'],
     STYLE + IDENT_NOTE +
     'Medium close-up, three-quarter back view of the teenage boy sitting at a desk in the last row of a '
     'Chinese classroom, beside the tall windows on the right. His body faces the front of the room, his head '
     'is just lifted half out of his folded arms, his eyes look toward the podium off frame left, his mouth '
     'slightly open, a deep red sleep crease pressed from his cheekbone toward his ear, his hair messy. The '
     'worn wooden desk surface and his folded arms are in the near foreground, a classmate asleep at the next '
     'desk is blurred behind him. Warm window rim light on his hair and shoulder.'),
    ('cu_mengchao_b', ['sw2_mengchao.png'],
     STYLE + IDENT_NOTE +
     'Close-up of the same teenage boy at his desk in the last row, his head lifted from his arms, staring '
     'toward the front of the room in shock, red sleep crease on his cheek, a bead of cold sweat at his '
     'temple, his lips parted as if about to speak. Blurred classroom and window light behind him, the sun '
     'grazing the side of his face.'),
    ('cu_teacher_a', ['sw2_yandongxing.png', 'sw2_class_back.png'],
     STYLE + IDENT_NOTE +
     'Medium close-up from slightly below of the middle-aged male teacher standing behind the low wooden '
     'podium at the front of the classroom, his body turned toward the class, his right hand raised holding '
     'a small monstrous skull specimen up beside his face, his left hand holding a polished alloy blade at '
     'chest height, his eyes sweeping the room, his jaw set. The green blackboard is a dark mass behind him, '
     'window light from the right rims his shoulder and the blade.'),
    ('cu_teacher_b', ['sw2_yandongxing.png'],
     STYLE + IDENT_NOTE +
     'Close-up of the same teacher, half his face lit by hard window light from the right, the skull '
     'specimen held up in his right hand near his cheek, the alloy blade in his left hand catching a bright '
     'edge, his eyes hard and fixed on someone off frame, thin sweat sheen on his forehead, dark classroom '
     'behind him.'),
]


def main():
    info = F.wait_ready()
    for name, refs, prompt in SHOTS:
        X.run_multi(info, refs, prompt, name, denoise=0.9, seed=8300 + len(name), mask='mk_blank_mask.png')
        print('done', name, flush=True)


if __name__ == '__main__':
    main()
