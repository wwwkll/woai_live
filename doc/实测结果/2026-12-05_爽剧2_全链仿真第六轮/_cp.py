s = open(r"c:\woai_live\doc\实测结果\2026-12-05_爽剧2_全链仿真第六轮\分镜\第01集_分镜.md", encoding="utf-8").read()
print("总字数：", len(s))
for kw in ["第01集","场01","导演","LOC-EP01","CHR-EP01","PROP-EP01","第五轮","第六轮"]:
    print("%-10s 出现 %d 次" % (kw, s.count(kw)))
p2 = r"c:\woai_live\doc\实测结果\2026-12-05_爽剧2_全链仿真第六轮\过程记录\物理世界整理_第01集.md"
s2 = open(p2, encoding="utf-8").read()
print("\n物理世界整理 字数：", len(s2))
for kw in ["第01集","场01","EP01"]:
    print("%-10s 出现 %d 次" % (kw, s2.count(kw)))
print("\n=== 物理世界整理 前 12 行 ===")
print("\n".join(s2.split("\n")[:12]))
