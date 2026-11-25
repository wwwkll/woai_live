"""教室 360 全景母版：从教室空景机位图补全成 360，再投影出前后左右四个方向。

产物即路线 1 的“场景母版”：所有机位背景都从它派生，几何天然一致。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_pano_erp as P

P.SCENE = (
    'A Chinese senior-high classroom in late afternoon: green blackboard on one wall, a low wooden podium '
    'in front of it, worn wooden desks in straight rows facing the blackboard, a row of tall windows with '
    'hard golden sunlight on the opposite wall, a green door on the back wall, dusty yellow plaster walls, '
    'chalk dust in the air. Continue the same room all around, no people.'
)
P.TRIGGER = ('Fill the green spaces according to the image. Outpaint as a seamless 360 equirectangular '
             'panorama (2:1). Keep the horizon level. Match left and right edges. Continue the same '
             'classroom, same wall colours and same light direction all around. ')

if __name__ == '__main__':
    info = P.wait_ready()
    src = os.path.join(P.INPUT_DIR, 'sw2_class_back.png')
    P.erp_control(src, yaw_deg=0.0, pitch_deg=2.0, hfov_deg=70.0)
    pano = P.run(P.build(info, 'erp_control_hill.png'), 'pano_class_erp')
    print('pano ->', pano, flush=True)
    if pano:
        P.project(pano, 'classv', fov=68, ow=1344, oh=756)
