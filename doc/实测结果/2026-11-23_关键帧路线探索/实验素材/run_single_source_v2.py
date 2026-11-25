"""教室母版（按物理空间规则重写）：写清世界方位、谁坐谁站、身体朝向、头与目光、接触支撑、机位。

复用 run_single_source 的生成与裁切逻辑，只换提示词。
"""
import sys

import os

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_single_source as S

S.MASTER = (
    'Full-color indoor photograph, late afternoon hard sunlight comes in from the tall windows along the '
    'right-hand wall. Room layout, fixed: the green blackboard is on the FRONT wall (the far side of the '
    'room), the low wooden podium stands in front of the blackboard slightly left of the frame centre, the '
    'right-hand wall is a row of tall windows, the green door is on the BACK wall behind the camera, and the '
    'worn wooden desks stand in straight rows facing the blackboard. '
    'People and their facing, fixed: the adult male teacher in his forties, short black hair, plain black '
    'high-collar jacket, STANDS BEHIND THE PODIUM, his BODY TURNED TOWARD THE BACK OF THE ROOM so he faces '
    'the whole class, his FACE toward the camera, his right hand raised holding a small monstrous skull '
    'specimen, his left hand holding a polished alloy blade. About thirty senior-high students in navy-blue '
    'track uniforms with white collar stripes SIT AT THEIR OWN DESKS; EVERY STUDENT SITS WITH HIS BODY '
    'FACING THE PODIUM AND THE BLACKBOARD — nobody turns his body toward the windows, toward the back wall, '
    'or toward the camera. Most of them have their faces pressed into their own folded arms on the desk, '
    'asleep; a few prop their chins on one hand, still facing the front. '
    'In the last row by the right-hand windows one boy with messy black hair sits with his body facing the '
    'podium too, his head just lifted half out of his folded arms, his eyes looking toward the podium, NOT '
    'toward the camera, a red sleep crease pressed on his cheek. '
    'Camera: at the back-left corner of the room, standing eye level, looking straight toward the front '
    'wall; the blackboard and podium are in the centre-left of the frame, the tall windows fill the right '
    'side, and the near foreground is the backs of two sleeping classmates and their desk edges. '
    'Contact and support: every student is seated on a chair with feet on the floor and forearms on the '
    'desk; the teacher stands on the floor behind the podium. '
    'Natural available light, true skin texture with pores and fine lines, slight film grain, real '
    'imperfections.'
)

if __name__ == '__main__':
    S.main()
