"""六镜第四轮：S01 两个种子、S04 去掉群像参考（群像是站立姿态，导致学生都站着）、S08 定妆图放第一张。"""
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
       'Wide shot from the back-left corner of the room. The middle-aged teacher in the plain black '
       'high-collar jacket (face as Picture 2) stands behind the podium with his torso turned toward the '
       'class. HIS RIGHT ARM IS LIFTED HIGH AND HE HOLDS A SMALL MONSTROUS SKULL SPECIMEN UP BESIDE HIS '
       'HEAD; HIS LEFT HAND HOLDS A POLISHED ALLOY BLADE with a bright edge, clearly visible against his '
       'dark jacket. About thirty classmates in navy track uniforms SIT AT EVERY DESK, bodies facing the '
       'podium, most asleep with faces in their folded arms; every desk is occupied. In the last row by the '
       'right-hand windows the teenage boy (face as Picture 3) sits with head lifted half out of his arms, a '
       'red sleep crease on his cheek. '
       'STRICT: nobody stands; no empty desks in the middle rows; exactly one teacher.')

S04 = (STYLE + ROOM +
       'Reverse wide shot: camera at the front-left of the room beside the podium, standing eye level, '
       'looking back over the desks toward the class; the blackboard is behind this camera; the tall windows '
       'run along the LEFT edge of the frame. The teacher in the black high-collar jacket (face as Picture 2) '
       'stands at the podium on the left edge of frame, body turned back toward the class, seen three '
       'quarters from behind, right arm raised so the skull specimen shows above his shoulder, the alloy '
       'blade in the other hand. The students sit at their desks in the rows, bodies facing the blackboard, '
       'turning only their heads and upper bodies toward the last row by the right-hand windows: two '
       'laughing, two whispering, the rest still slumped asleep. '
       'STRICT: every student is SEATED on a chair behind a desk; NOBODY stands up; no student stands in '
       'the aisles.')

S08 = (STYLE + ROOM +
       'Camera at the last row by the windows, close behind and slightly above the head and shoulder of the '
       'teenage boy at his desk (his face and hair exactly as Picture 3), his dark hair and navy shoulder '
       'filling the lower right of the frame. Past his head the middle-aged teacher leans down over the same '
       'desk, both hands planted on the desk edge, his face large and close in frame, staring down at the '
       'boy — HIS FACE MUST BE EXACTLY THE MAN OF PICTURE 2 (Chinese man in his forties, short black hair, '
       'strong brows, plain black high-collar jacket), NOT a different actor. The boy tilts his face up at '
       'him, throat moving, mouth opening, red sleep crease on his cheek. '
       'STRICT: exactly two people in frame, one adult only.')


def main():
    info = F.wait_ready()
    X.run_multi(info, ['sw2_class_back.png', 'sw2_yandongxing.png', 'sw2_mengchao.png'], S01,
                'final_s01_r4a', denoise=0.9, seed=7401, mask='mk_blank_mask.png')
    X.run_multi(info, ['sw2_class_back.png', 'sw2_yandongxing.png', 'sw2_mengchao.png'], S01,
                'final_s01_r4b', denoise=0.9, seed=7402, mask='mk_blank_mask.png')
    X.run_multi(info, ['sw2_class_front.png', 'sw2_yandongxing.png'], S04,
                'final_s04_r4', denoise=0.88, seed=7403, mask='mk_blank_mask.png')
    X.run_multi(info, ['sw2_yandongxing.png', 'cr_s08_crop.png', 'sw2_mengchao.png'], S08,
                'final_s08_r4', denoise=0.9, seed=7404, mask='mk_blank_mask.png')
    print('round4 done', flush=True)


if __name__ == '__main__':
    main()
