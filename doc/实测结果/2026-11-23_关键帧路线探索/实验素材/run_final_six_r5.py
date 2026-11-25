"""六镜第五轮：S01 两个种子把持物写死；S08 去掉背景里第二个老师。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_multiref_experiments as X
import run_fix_master2 as F

STYLE = ('Full-color indoor photograph, late afternoon hard sunlight comes in from the tall windows on the '
         'right-hand wall, natural available light, 35mm lens, slight film grain, true skin texture with '
         'pores and fine lines, real imperfections. ')

ROOM = ('One Chinese senior-high classroom: green blackboard on the front wall, low wooden podium in front '
        'of it slightly left of centre, tall windows along the right-hand wall, green door on the back wall, '
        'worn wooden desks in straight rows facing the blackboard. ')

S01 = (STYLE + ROOM +
       'Wide establishing shot from the back-left corner. The middle-aged teacher (face as Picture 2) stands '
       'BEHIND THE PODIUM, torso turned toward the class. IN HIS RAISED RIGHT HAND HE HOLDS A SMALL MONSTROUS '
       'SKULL SPECIMEN, clearly lit and clearly visible above his shoulder; IN HIS LEFT HAND HE HOLDS A '
       'POLISHED ALLOY BLADE with a bright edge angled across his chest; both objects are obvious. His mouth '
       'is open as he shouts at the class. About thirty classmates in navy track uniforms sit at every desk, '
       'bodies facing the podium, most asleep with faces in their folded arms; no empty desk in the middle '
       'rows. The teenage boy of Picture 3 sits in the last row by the right-hand windows, head lifted half '
       'out of his arms, red sleep crease on his cheek. '
       'STRICT: every student seated, nobody standing, exactly one teacher.')

S08 = (STYLE + ROOM +
       'Camera at the last row by the windows, close behind and slightly above the head and shoulder of the '
       'teenage boy at his desk (hair and uniform as Picture 3), his dark hair and navy shoulder filling the '
       'lower right of the frame. Past his head the middle-aged teacher (face exactly as Picture 2) leans '
       'down over the same desk, both hands planted on the desk edge, his face large and close in frame, '
       'staring down at the boy; the boy tilts his face up at him, throat moving, mouth opening, red sleep '
       'crease on his cheek. '
       'STRICT: exactly two people in the whole room — the teacher at the desk and the boy; THE PODIUM AT THE '
       'FRONT IS EMPTY AND NO OTHER ADULT IS VISIBLE ANYWHERE; no students in the background, the other '
       'desks away from this one are empty.')


def main():
    info = F.wait_ready()
    X.run_multi(info, ['sw2_class_back.png', 'sw2_yandongxing.png', 'sw2_mengchao.png'], S01,
                'final_s01_r5a', denoise=0.9, seed=8501, mask='mk_blank_mask.png')
    X.run_multi(info, ['sw2_class_back.png', 'sw2_yandongxing.png', 'sw2_mengchao.png'], S01,
                'final_s01_r5b', denoise=0.92, seed=8502, mask='mk_blank_mask.png')
    X.run_multi(info, ['sw2_yandongxing.png', 'cr_s08_crop.png', 'sw2_mengchao.png'], S08,
                'final_s08_r5', denoise=0.9, seed=8503, mask='mk_blank_mask.png')
    print('round5 done', flush=True)


if __name__ == '__main__':
    main()
