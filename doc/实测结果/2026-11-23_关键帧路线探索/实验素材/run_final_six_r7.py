"""第六镜收尾：S01 三个种子把持物与人数写死；S08 换机位方向，背景改为窗墙，避开讲台。"""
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
       'Medium shot from the back-left corner of the room, looking down the rows toward the front. In the '
       'near foreground are the backs of two sleeping classmates and the edges of their desks. Beyond them '
       'the teacher stands BEHIND THE PODIUM facing the class, HIS RIGHT ARM LIFTED HIGH WITH A SMALL '
       'MONSTROUS SKULL SPECIMEN IN HIS HAND silhouetted against the blackboard, HIS LEFT HAND RAISED WITH A '
       'POLISHED ALLOY BLADE WHOSE EDGE THROWS A BRIGHT HIGHLIGHT — the two objects are the brightest small '
       'shapes at the front of the room. Every desk in every row is occupied by a student in the navy track '
       'uniform, all of them seated with their bodies facing the podium, most asleep with their faces in '
       'their folded arms. One boy in the last row by the windows has just lifted his head half out of his '
       'arms with a red sleep crease. '
       'STRICT: the teacher is NOT empty-handed; nobody stands; no empty desk in the middle rows; exactly '
       'one teacher.')

S08 = (STYLE + ROOM +
       'Camera at the last row by the right-hand windows, close behind the head and shoulder of the teenage '
       'boy at his desk, his dark hair and navy shoulder filling the lower right of the frame; the camera '
       'looks ALONG THE ROW TOWARD THE WINDOW WALL, so the background is the tall sunlit windows and the '
       'green door beyond, NOT the blackboard and NOT the podium. The middle-aged teacher (his face exactly '
       'as Picture 1, Chinese man in his forties, short black hair, plain black high-collar jacket) has come '
       'to this desk and leans down over it from the left side of frame, both hands on the desk edge, face '
       'large in frame, staring down at the boy; the boy tilts his face up toward him, throat moving, mouth '
       'opening, red sleep crease on his cheek. '
       'STRICT: exactly two people in the picture; no podium in frame; no second adult; the other desks are '
       'empty.')


def main():
    info = F.wait_ready()
    for i, seed in enumerate([10701, 10702, 10703]):
        X.run_multi(info, ['sw2_class_back.png', 'sw2_yandongxing.png', 'sw2_mengchao.png'], S01,
                    'final_s01_r7%s' % 'abc'[i], denoise=0.92, seed=seed, mask='mk_blank_mask.png')
    X.run_multi(info, ['sw2_yandongxing.png', 'sw2_mengchao.png'], S08, 'final_s08_r7',
                denoise=0.9, seed=10704, mask='mk_blank_mask.png')
    print('round7 done', flush=True)


if __name__ == '__main__':
    main()
