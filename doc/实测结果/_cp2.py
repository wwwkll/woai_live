import re, os
src = r"c:\woai_live\doc\实测结果\2026-12-05_爽剧2_全链仿真第六轮"
dst = r"c:\woai_live\doc\实测结果\2026-12-06_爽剧2_全链仿真第七轮"

# ---- 分镜 ----
s = open(os.path.join(src, "分镜", "第01集_分镜.md"), encoding="utf-8").read()
lines = s.split("\n")
new_head = [
 "# 分镜稿（全稿）",
 "",
 "范围：场「高三6班教室 午后」的设计单元 01—17，全稿完成。本稿止于剧本截断处，不补演其后反应。",
 "执行条件：画幅 16:9；按平台 MiniMax H3 的 2—10 秒整数生成段做拟分组并标未核；无录音。",
 "全稿构成：G01—G17 依次对应 S01—S17，共 17 组 17 镜；采用总时长合计 195 秒（各镜估算值相加，未实测）；制作交接见 2.1。",
 "物理世界依据：`参考图/场地与人物记录.md`。采用场地 LOC-EP01-01、人物 CHR-EP01-01/02/03、道具 PROP-EP01-01/02/04/06/07/08/09；记忆画面另引用 CHR-EP01-06/07、PROP-EP01-10/11、CON-EP01-02。",
]
body = "\n".join(lines[6:])
body = body.replace("第01集", "本场")
s2 = "\n".join(new_head) + "\n" + body
open(os.path.join(dst, "分镜", "分镜.md"), "w", encoding="utf-8").write(s2)
print("分镜已写，第01集残留：", s2.count("第01集"), " 字数：", len(s2))

# ---- 物理世界整理 ----
p = open(os.path.join(src, "过程记录", "物理世界整理_第01集.md"), encoding="utf-8").read()
pl = p.split("\n")
out = ["# 场地与人物记录", ""]
skip_keys = ("- 采用剧本：", "- 采用导演稿：", "- 集次：")
for l in pl[1:]:
    if l.startswith(skip_keys):
        continue
    out.append(l)
p2 = "\n".join(out)
p2 = p2.replace("爽剧2 第01集", "本场").replace("第01集", "本场").replace("本集", "本场")
open(os.path.join(dst, "参考图", "场地与人物记录.md"), "w", encoding="utf-8").write(p2)
print("场地与人物记录已写，第01集残留：", p2.count("第01集"), " 字数：", len(p2))
