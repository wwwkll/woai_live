import io
# 1 实测结果 README
p = r"c:\woai_live\doc\实测结果\README.md"
s = open(p, encoding="utf-8").read()
anchor = "| 2026-12-05 | 爽剧2 全链仿真第六轮 |"
new_row = "| 2026-12-06 | 爽剧2 全链仿真第七轮 | 只做生图层：以已备好的 18 个机位空景底图与机位参数起跑，验规划表、底图复用、加人方位与兜底边界 | [使用说明](2026-12-06_爽剧2_全链仿真第七轮/使用说明.md)、[任务书](2026-12-06_爽剧2_全链仿真第七轮/任务书.md) |\n"
assert anchor in s
s = s.replace(anchor, new_row + anchor, 1)
open(p,"w",encoding="utf-8").write(s)
print("OK 实测结果 README")

# 2 文档导航
p2 = r"c:\woai_live\doc\文档导航.md"
s2 = open(p2, encoding="utf-8").read()
old = "| [爽剧2 全链仿真第六轮](实测结果/2026-12-05_爽剧2_全链仿真第六轮/使用说明.md) |"
i = s2.find(old)
line_start = s2.rfind("\n", 0, i) + 1
line_end = s2.find("\n", i)
nav_row = "| [爽剧2 全链仿真第七轮](实测结果/2026-12-06_爽剧2_全链仿真第七轮/使用说明.md) | 只做生图层：以已备好的 18 个机位空景底图与机位参数起跑，验规划表先出、底图被复用、加人守方位、兜底不被滥用 |"
s2 = s2[:line_start] + nav_row + "\n" + s2[line_start:]
open(p2,"w",encoding="utf-8").write(s2)
print("OK 文档导航")
