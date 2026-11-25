import os
def files(d):
    exts = ('.png','.jpg','.jpeg')
    return sorted([f for f in os.listdir(d) if f.lower().endswith(exts)])
GROUPS = [
 ('一、盛夏新底17张（教室＋5外景，约5分40秒全覆盖）', 'C:/woai_live/temp/探索_2026-11-23/实验素材',
  ['summer_classroom_pano_2k.png','summer_classroom_shot_blackboard.png','summer_classroom_shot_door.png',
   'summer_grove_pano_2k.png','summer_grove_shot_a.png','summer_grove_shot_b.png',
   'summer_coast_path_pano_2k.png','summer_coast_path_shot_a.png','summer_coast_path_shot_b.png',
   'summer_beach_pano_2k.png','summer_beach_shot_a.png','summer_beach_shot_b.png',
   'summer_shore_trees_pano_2k.png','summer_shore_trees_shot_a.png','summer_shore_trees_shot_b.png',
   'summer_rain_trail_pano_2k.png','summer_rain_trail_shot_a.png','summer_rain_trail_shot_b.png']),
 ('二、真人版教室4张', 'C:/woai_live/work/shengxia_classroom',
  ['shengxia_pano_v2_shengxia_pano_v2_00001_.png','shengxia_shotA_shengxia_shotA_00001_.png',
   'shengxia_shotB_shengxia_shotB_00001_.png','shengxia_pano_shengxia_pano_00001_.png']),
 ('三、原生统一12张（教室/树荫/海边/雨街各3机位）', 'C:/woai_live/work_native_test/multi', None),
 ('四、原生统一3张（旧教室连拍）', 'C:/woai_live/temp/flux_native_2026-11-23', None),
 ('五、固定范式四组26张（教室/树林/海岸/树荫）', 'C:/woai_live/temp/keyframes_2026-11-23', None),
 ('六、结构先行7张', 'C:/woai_live/temp/struct_first',
  ['S04_struct_first_pass.png','S05_struct_class_sit.png','S05_struct_class_board.png','S05_struct_beach_two.png',
   'S05_struct_hill_walk.png','S05_struct_sunset_faceoff.png','S05_struct_rain_run.png']),
 ('七、旧教室六镜定稿6张', 'C:/woai_live/temp/探索_2026-11-23/实验素材',
  ['matrix_B_direct.png','final_s02_r2.png','final_s03_r3.png','final_s04_r6b.png','final_s06.png','final_s08_r9.png']),
 ('八、全景过程5张', 'C:/woai_live/temp/探索_2026-11-23/实验素材',
  ['pano_class_erp.png','classv_180.png','panobench_E_4k.png','panobench_A_2048.png','final_six_sheet.jpg']),
]
BAD = {
 'summer_beach_pano_2k.png':'注意：全景里带了个奔跑女孩，要纯空底可重抽。',
 'panobench_E_4k.png':'翻车：画法错＋越级＋提示词打架，咱们的锅，修法掩膜版。',
 'pano_class_erp.png':'门在115°该在180°＋双黑板＋接缝，咱们没钉位。',
 'classv_180.png':'空墙无门＋接缝线，不可用。',
 'S05_struct_class_sit.png':'要坐画成蹲＋黑板乱码，方向词和空黑板没写死。',
 'S05_struct_beach_two.png':'没锁服装画成泳装，咱们的锅。',
 'S05_struct_rain_run.png':'要跑画成劈叉，动词得写进正文。',
 'shengxia_shotB_shengxia_shotB_00001_.png':'像木屋没黑板，黑板权重被压住，模型的锅，分区画。',
 'shengxia_shotA_shengxia_shotA_00001_.png':'黑板乱码字，咱们没写空黑板，后贴解决。',
}
parts = []
n = 0
for title, d, lst in GROUPS:
    if lst is None:
        lst = files(d)
    figs = []
    for f in lst:
        p = os.path.join(d, f)
        if not os.path.exists(p):
            continue
        n += 1
        note = f"<div class='note'>{BAD[f]}</div>" if f in BAD else ''
        figs.append(f"<figure><img loading='lazy' src='file:///{d}/{f}'><figcaption>{f}</figcaption>{note}</figure>")
    parts.append(f'<h2>{title}（{len(figs)}张）</h2><div>{"".join(figs)}</div>')
html = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<title>全部关键帧效果总览（全量）</title>
<style>body{{font-family:"Microsoft YaHei",sans-serif;max-width:1200px;margin:24px auto;padding:0 16px;font-size:15px;line-height:1.7}}
h1{{font-size:23px}}h2{{font-size:18px;margin-top:34px;background:#f6f1e7;padding:8px 12px}}
figure{{display:inline-block;width:31%;vertical-align:top;margin:8px 1%}}img{{width:100%;border:1px solid #ddd}}
figcaption{{font-size:12px;color:#333;word-break:break-all}}.note{{font-size:13px;background:#fff3e0;border-left:4px solid #e65100;padding:6px 8px;margin-top:4px}}</style>
</head><body><h1>全部关键帧效果总览（全量{n}张）</h1>
<p>旧教室在前、新教室（盛夏）在后。有问题的图下面黄条写了谁的锅和修法。</p>
{''.join(parts)}</body></html>"""
open('C:/woai_live/temp/探索_2026-11-23/实验素材/总览_全部效果.html','w',encoding='utf-8').write(html)
print('total', n)
