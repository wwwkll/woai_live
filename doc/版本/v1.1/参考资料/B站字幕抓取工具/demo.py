"""
最小示例：把 bili_subs 当库用，而不是当命令行工具。

运行：
    set BILI_COOKIE=SESSDATA=xxx; ...
    python demo.py [mid] [limit]
"""

import os
import sys

from bili_subs import BiliClient, save

MID = int(sys.argv[1]) if len(sys.argv) > 1 else 1805680
LIMIT = int(sys.argv[2]) if len(sys.argv) > 2 else 2

client = BiliClient(cookie=os.environ.get("BILI_COOKIE", ""))

print(f"== UP 主 {MID} 最近的 {LIMIT} 条投稿 ==")
videos = list(client.list_up_videos(MID, order="pubdate", limit=LIMIT))
for v in videos:
    print(f"  {v['bvid']}  {v['title'][:40]}")

print("\n== 逐条尝试抓字幕 ==")
hit = 0
for v in videos:
    t = client.fetch(v["bvid"])
    if not t:
        print(f"  {v['bvid']}  无字幕")
        continue
    hit += 1
    print(f"  {v['bvid']}  {len(t.segments)} 段 / {len(t.text)} 字  {t.lan}")
    print(f"    开头：{t.segments[0].text}")

print(f"\n命中 {hit}/{len(videos)}")

# 演示落盘（只对第一条）
if hit:
    t = client.fetch(videos[0]["bvid"])
    paths = save(t, "demo_out")
    print("已写出：", paths["txt"])
