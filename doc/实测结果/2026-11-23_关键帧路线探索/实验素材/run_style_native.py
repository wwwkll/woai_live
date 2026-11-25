"""原生风格一致性实验：不做事后校色，用“风格锚定图”在生成时统一色调。

参考图顺序：图1 风格锚定（已定稿的同场镜头）、图2 人物定妆照、图3 该镜空景机位图。
提示词里把光、色温、反差、颗粒写成同一句话，并要求与图1一致。
生成后只统计与原图的色彩差异，不做任何修图。
"""
import json
import os
import shutil
import sys
import time
import urllib.parse
import urllib.request
import uuid

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_fix_master2 as F

STYLE = ('Full-color indoor photograph, hard late-afternoon sunlight through the tall windows on the right, '
         'warm amber highlights and cool blue-grey shadows, moderate contrast, fine film grain. '
         'The colour grade of this frame must match Picture 1 exactly: same warmth, same exposure, same '
         'shadow colour, same grain. ')

ROOM = ('Chinese senior-high classroom: green blackboard on the front wall, low wooden podium in front of it '
        'slightly left of centre, tall windows along the right-hand wall, green door on the back wall, worn '
        'wooden desks in straight rows facing the blackboard. ')

SHOTS = [
    ('st_s02', ['style_anchor_s01.png', 'sw2_yandongxing.png', 'sw2_s02.png'],
     STYLE + ROOM +
     'Picture 2 is the character; picture 3 is the empty camera plate whose desks, podium, blackboard and '
     'windows must stay exactly as they are. The teacher stands behind the podium facing the class, right '
     'hand raised holding a small monstrous skull specimen beside his face, left hand holding a polished '
     'alloy blade at chest height, jaw set, eyes moving over the rows. Only one person in frame.'),
    ('st_s03', ['style_anchor_s01.png', 'sw2_mengchao.png', 'sw2_s03.png'],
     STYLE + ROOM +
     'Picture 2 is the character; picture 3 is the empty camera plate whose desks and window must stay as '
     'they are. Close shot from behind and to the side of the teenage boy at his desk in the last row by the '
     'windows: we see the back of his head, nape, right shoulder and folded arms; his head just lifts out of '
     'his arms; red sleep crease on the cheek; he looks down at the desk and toward the window, not at the '
     'camera. A classmate asleep at the next desk is blurred behind him.'),
    ('st_s08', ['style_anchor_s01.png', 'sw2_yandongxing.png', 'sw2_mengchao.png'],
     STYLE + ROOM +
     'Picture 2 is the teacher, picture 3 is the boy. Camera behind the teacher right shoulder, we see his '
     'broad back and arm in the left foreground; beyond him, facing camera, the boy sits at his desk looking '
     'up at him, mouth open, red sleep crease on his cheek. Exactly two people in frame, the boy is seated, '
     'no other student, no podium in frame.'),
]


def stats(path):
    a = np.asarray(Image.open(path).convert('RGB').resize((320, 180))).astype(float)
    m = a.reshape(-1, 3).mean(0)
    sat = float((a.max(2) - a.min(2)).mean())
    return m, sat


def main():
    info = F.wait_ready()
    for name, refs, prompt in SHOTS:
        X = __import__('run_multiref_experiments')
        X.run_multi(info, refs, prompt, name, denoise=0.9, seed=17101 + len(name), mask='mk_blank_mask.png')
    ref_m, ref_s = stats(os.path.join(F.OUT_DIR, 'style_anchor_s01.png'))
    print('anchor mean', [round(v) for v in ref_m], 'sat', round(ref_s, 1), flush=True)
    for name, _, _ in SHOTS:
        p = os.path.join(F.OUT_DIR, name + '.png')
        if os.path.exists(p):
            m, s = stats(p)
            print(name, 'mean', [round(v) for v in m], 'sat', round(s, 1),
                  'colour distance', round(float(np.abs(m - ref_m).mean()), 1), flush=True)


if __name__ == '__main__':
    main()
