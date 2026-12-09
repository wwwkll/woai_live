# -*- coding: utf-8 -*-
"""第04集成品顺序提交驱动：F2-B/F3-C/F4-D/F6-F/F7-G/F8-H/F9-H2/F10-I。

F1-A、F5-E 已出并备入 input；每帧成功后把成品拷入 input 供下一帧当前帧参考。
每帧只出一张，失败记原因不重出。
"""
import os
import shutil
import subprocess
import sys

BASE = r"C:\woai_live"
SCRIPT = os.path.join(BASE, r"doc\实测结果\2026-12-07_蒲公英女孩_全链仿真第一轮\过程记录\生图提交.py")
KEYDIR = os.path.join(BASE, r"temp\实测结果素材\2026-12-07_蒲公英女孩_全链仿真第一轮\关键帧")
INDIR = r"D:\ComfyUI-aki-v1.5\input"
SEED = 20261206
FRAMES = ["F2-B", "F3-C", "F4-D", "F6-F", "F7-G", "F8-H", "F9-H2", "F10-I"]

for f in FRAMES:
    print(">>> FRAME %s" % f, flush=True)
    r = subprocess.run([sys.executable, SCRIPT, "--frame", f, "--seed", str(SEED)])
    if r.returncode != 0:
        print("FRAME %s 脚本异常退出码 %d（记失败，不重出）" % (f, r.returncode), flush=True)
        continue
    short = f.replace("-", "")
    out = os.path.join(KEYDIR, "PG4_%s_v1_seed%d.png" % (short, SEED))
    if os.path.exists(out):
        shutil.copy(out, os.path.join(INDIR, "F04-%s-chengpin-2560x1440.png" % f))
        print("copied %s for next frame" % f, flush=True)
    else:
        print("NO OUTPUT for %s（记失败，不重出）" % f, flush=True)
print("ALL DONE", flush=True)
