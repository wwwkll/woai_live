"""爽剧2 场01 六镜正式生产：定妆照保证身份，空景机位图锁定场景。

每镜参考图顺序：人物定妆照优先（身份依据），随后该镜空景机位图（场景依据）。
所有镜次按导演提示词 5.1 写全：世界方位、谁站谁坐、相对位置、身体朝向、头与目光、接触支撑、机位。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_multiref_experiments as X
import run_fix_master2 as F

STYLE = ('Full-color indoor photograph, late afternoon hard sunlight comes in from the tall windows on the '
         'right-hand wall, natural available light, 35mm lens, slight film grain, true skin texture with '
         'pores and fine lines, real imperfections. ')

IDENT = ('The people in the pictures keep their own faces, hairstyles and clothing exactly: the middle-aged '
         'male teacher with short black hair and a plain black high-collar jacket; the teenage boy with messy '
         'black hair in the navy-blue track uniform with white collar stripes. Pictures are look references '
         'only: do not copy their framing into the scene, do not add a second teacher, exactly one adult in '
         'frame unless the shot says otherwise. ')

ROOM = ('The room is one Chinese senior-high classroom in late afternoon: green blackboard on the front '
        'wall, low wooden podium in front of it slightly left of centre, tall windows along the right-hand '
        'wall, green door on the back wall, worn wooden desks in straight rows facing the blackboard. ')

SHOTS = [
    ('final_s01', ['sw2_class_back.png', 'sw2_yandongxing.png', 'sw2_mengchao.png'],
     STYLE + IDENT + ROOM +
     'The teacher STANDS BEHIND THE PODIUM at the front, his body turned toward the back of the room so he '
     'faces the whole class, his right hand raised holding a small monstrous skull specimen, his left hand '
     'holding a polished alloy blade; his eyes sweep the room. About thirty classmates in navy-blue track '
     'uniforms SIT AT THEIR OWN DESKS, every body squarely facing the podium and the blackboard, nobody '
     'turned toward the windows or the back wall; most have their faces pressed into their folded arms on '
     'the desk, asleep, a few prop their chins on one hand. In the last row by the right-hand windows the '
     'teenage boy sits with his body facing the podium, his head lifted half out of his folded arms, a red '
     'sleep crease on his cheek. Camera at the back-left corner of the room, standing eye level, looking '
     'toward the front wall; the podium and teacher sit centre-left, the windows fill the right side, the '
     'near foreground is the backs of two sleeping classmates and their desk edges.'),
    ('final_s02', ['sw2_yandongxing.png', 'sw2_s02.png'],
     STYLE + IDENT + ROOM +
     'Medium close-up from slightly below of the teacher standing behind the podium at the front of the '
     'room, his body turned toward the class, his right hand raised holding the small monstrous skull '
     'specimen up beside his face, his left hand holding the polished alloy blade at chest height, his jaw '
     'set, his eyes moving from the left rows to the right rows and finding nobody looking. The green '
     'blackboard fills the wall behind him, chalk formulas on it. Camera in front of the podium at chest '
     'height, tilted slightly upward.'),
    ('final_s03', ['sw2_mengchao.png', 'sw2_s03.png'],
     STYLE + IDENT + ROOM +
     'Close shot from behind and slightly above the teenage boy at his desk in the last row by the '
     'right-hand windows: his body faces the front of the room, his shoulder and back snapping up as he '
     'jerks awake, his head lifting half out of his folded arms, his eyes unfocused toward the window, a '
     'deep red sleep crease pressed from his cheekbone toward his ear, his hair messy. The worn desk '
     'surface, his folded arms and the chair back are in frame; a classmate asleep at the neighbouring desk '
     'is blurred behind him; the blackboard is far away on the left. Camera behind his shoulder, slightly '
     'above his head, shallow depth of field.'),
    ('final_s04', ['sw2_yandongxing.png', 'sw2_class_front.png', 'sw2_classmates.png'],
     STYLE + IDENT + ROOM +
     'Reverse angle: the teacher stands at the podium on the left of the frame, his body turned back toward '
     'the class, turned three quarters away from this camera, his right arm raised so the skull specimen is '
     'visible above his shoulder, the alloy blade in his other hand. The seated classmates, still in their '
     'own desks with bodies facing the blackboard, turn their heads and upper bodies toward the last row by '
     'the right-hand windows: two are laughing, two whisper to each other, nobody stands up. Camera at the '
     'front-left of the room beside the podium, standing eye level, looking back over the desks toward the '
     'students; the blackboard is behind this camera.'),
    ('final_s06', ['sw2_s06.png'],
     STYLE + ROOM +
     'Straight-on close shot of the green blackboard filling the frame, covered with chalk formulas, force '
     'diagrams and two lines of red chalk written in clear simplified Chinese characters: "决战高考50天" on '
     'the first line and "好好学习 天天向上" on the second. The red stroke is fresher than the white '
     'formulas, chalk dust floating in the sunbeam from the right-hand windows, the wooden podium edge '
     'visible at the bottom of the frame. All writing must be simplified Chinese characters, no English '
     'words. No people in frame.'),
    ('final_s08', ['sw2_mengchao.png', 'sw2_yandongxing.png', 'cr_s08_crop.png'],
     STYLE + IDENT + ROOM +
     'Camera at the last row by the right-hand windows, close behind and slightly above the head and '
     'shoulder of the teenage boy at his desk, so his dark hair and navy shoulder fill the lower right of '
     'the frame. Past his head the teacher stands right in front of that desk, leaning down with both hands '
     'planted on the desk edge, his face large and close in frame, staring down at the boy; the boy tilts '
     'his face up toward him, throat moving, mouth opening, the red sleep crease still on his cheek. Camera '
     'slightly below the teacher eye line; the classroom rows, the tall windows on the right and the distant '
     'blackboard stay behind him. Exactly two people in frame.'),
]


def main():
    info = F.wait_ready()
    for name, refs, prompt in SHOTS:
        X.run_multi(info, refs, prompt, name, denoise=0.9, seed=4200 + len(name), mask='mk_blank_mask.png')
        print('done', name, flush=True)


if __name__ == '__main__':
    main()
