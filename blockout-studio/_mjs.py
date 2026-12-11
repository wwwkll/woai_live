import re
p = r"c:\woai_live\blockout-studio\render_all_empty.mjs"
s = open(p, encoding="utf-8").read()
print("总行数", len(s.split("\n")))
# 找相机数组
i = s.find("CAM")
if i < 0: i = s.find("camera")
print(s[:1200])
