import re
p = r"c:\woai_live\doc\实测结果\2026-12-05_爽剧2_全链仿真第六轮\提示词\空景底图提示词_第01集.md"
s = open(p, encoding="utf-8").read()
print("字数", len(s))
print("=== 标题 ===")
for l in s.split("\n"):
    if l.startswith("#"): print(" ", l)
