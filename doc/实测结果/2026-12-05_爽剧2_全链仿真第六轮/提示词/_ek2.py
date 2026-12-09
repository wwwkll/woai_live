import re
p = r"c:\woai_live\doc\实测结果\2026-12-05_爽剧2_全链仿真第六轮\提示词\空景底图提示词_第01集.md"
s = open(p, encoding="utf-8").read()
print("md 链接：", len(re.findall(r"\[[^\]]+\]\([^)]+\)", s)))
print("盘符路径：", len(re.findall(r"[A-Za-z]:\\\\", s)))
print("第01集 出现：", s.count("第01集"))
print()
print("=== S01 一节全文 ===")
i = s.find("## S01（")
j = s.find("## S01K2（")
print(s[i:j])
