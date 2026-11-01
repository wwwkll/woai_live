# bili_subs · B 站字幕抓取

从 B 站抓视频字幕，输出 `txt / srt / json`。独立工具，不依赖 BiliNote、不下载视频、不做语音识别。

两种用法：

| 场景 | 命令 |
|---|---|
| 给一个视频 → 抓字幕 | `video` |
| 给一个合集/剧 → 按集数顺序抓前 N 集 | `series` |
| 给一个 UP 主 → 遍历全部投稿 → 只抓有字幕的 | `up` |
| 只看 UP 主有哪些视频 | `list` |

---

## 1. 安装

只需要 `requests`：

```powershell
pip install requests
```

文件只有一个 `bili_subs.py`，丢进任何项目都能用。

## 2. Cookie（AI 字幕必须）

B 站把 AI 字幕绑在登录态上，不带 Cookie 时 `subtitles` 返回空数组（实测：匿名 / 仅带 `buvid3` 都是 0 条）。

Cookie 读取优先级：

1. 命令行 `--cookie "SESSDATA=...; ..."`
2. 环境变量 `BILI_COOKIE`
3. 同目录 `cookie.txt`（整段粘进去即可）

获取方式：浏览器登录 B 站 → F12 → Network → 点任意请求 → 复制 Request Headers 里的整段 `Cookie`，关键是 `SESSDATA`。

> 安全提醒：`SESSDATA` 等同登录凭证，`bili_jct` 还能执行点赞/评论/投币。别提交到 git、别发给别人。用完可在 B 站网页端退出登录使其失效。

Windows 里设置环境变量（当前会话）：

```powershell
$env:BILI_COOKIE = "SESSDATA=xxx; bili_jct=xxx; ..."
```

## 3. 命令行

```powershell
# 单个视频：支持完整链接 / b23 短链 / 纯 BV 号
python bili_subs.py video BV1wHxc6METL
python bili_subs.py video "https://www.bilibili.com/video/BV1wHxc6METL/" -o out

# 只看 UP 主有哪些投稿（不抓字幕，最省请求）
python bili_subs.py list 1805680 --limit 20

# 批量抓某个 UP 主有字幕的视频
python bili_subs.py up 1805680 --limit 50
python bili_subs.py up "https://space.bilibili.com/1805680/video" --limit 0 -o out

# 合集/剧集：给合集里任意一集，按顺序抓前 10 集
python bili_subs.py series BV18pxe61EcV --limit 10
python bili_subs.py series "https://www.bilibili.com/video/BV18pxe61EcV/" --start 11 --limit 5
```

`series` 的参数：

| 参数 | 说明 |
|---|---|
| `--limit N` | 抓几集，默认 10，`0` = 全部 |
| `--start N` | 从第几集开始，默认 1 |
| `--delay` | 每集间隔秒数，默认 1.2 |

输出按集号命名，方便对齐剧情：

```
out/躺赢宗的修仙生活/
├── 01_没点阅历都容易看不懂这一集.txt
├── 01_没点阅历都容易看不懂这一集.srt
├── 02_刚入宗门，就被宗门大师兄要求双休.txt
└── ...
```

实测（262 集的连载动画，抓前 10 集）：

```
合集《躺赢宗的修仙生活》共 262 集，本次抓第 1~10 集
01 BV1n7EvzYEyn  ✓  121 段 / 1306 字
02 BV1uFEWzjEqT  ✓  103 段 / 1073 字
...
完成：10/10 集有字幕
```

`up` 的参数：

| 参数 | 说明 |
|---|---|
| `--limit N` | 处理前 N 条投稿，`0` = 全部（默认 50） |
| `--order` | `pubdate` 最新 / `click` 播放量 / `stow` 收藏 |
| `--delay` | 每条间隔秒数，默认 1.2，别调太小 |
| `--force` | 忽略已有记录，重抓 |

实测输出：

```
UP 主 1805680：本次处理 3 条投稿

[1/3] BV1wHxc6METL ✓  621 段  偷偷在对手家门口造12口月亮井…
[2/3] BV1WvxF66EQQ ✓  482 段  对手骂我是图B，林瓜瓜打造神装…
[3/3] BV1FusX65EBE ✓  495 段  隐身剑刃风暴秒杀4口月亮井…
```

## 4. Python 里调用

```python
from bili_subs import BiliClient, save

client = BiliClient(cookie="SESSDATA=xxx; ...")   # 或 BiliClient(BILI_COOKIE)

# 单个视频
t = client.fetch("BV1wHxc6METL")
if t:
    print(t.title, t.lan, len(t.segments))
    print(t.text[:200])
    save(t, "out")        # 写 txt / srt / json

# UP 主全部投稿
for v in client.list_up_videos(1805680, order="pubdate", limit=20):
    print(v["bvid"], v["title"])

# 只要字幕文本，不落盘
t = client.fetch("https://www.bilibili.com/video/BV1wHxc6METL/")
full_text = " ".join(s.text for s in t.segments)
```

`Transcript` 对象：

```python
t.bvid      # "BV1wHxc6METL"
t.cid       # 43158274654
t.title     # 视频标题
t.lan       # "ai-zh"（AI 字幕） / "zh-CN"（人工上传）
t.is_ai     # True
t.segments  # [Segment(start=0.4, end=2.1, text="瓜瓜解说"), ...]
t.text      # 按行拼接的全文
```

## 5. 输出结构

```
out/
├── BV1wHxc6METL.txt      # 纯文本，一行一句
├── BV1wHxc6METL.srt      # 带时间轴
├── BV1wHxc6METL.json     # 结构化（含 segments）
└── 1805680/
    ├── _index.json       # 清单：哪些有字幕、抓了几段、文件路径
    ├── BV1wHxc6METL.txt
    └── ...
```

`_index.json` 用于增量：已抓到字幕的视频下次自动跳过，不重复请求。

## 6. 实现要点

```
列出 UP 主投稿：x/space/wbi/arc/search（需要 WBI 签名，已内置）
字幕轨：       x/web-interface/view 取 cid → x/player/wbi/v2 取 subtitles[]
字幕内容：     下载 subtitle_url 返回的 JSON，字段 body[{from,to,content}]
选轨优先级：   人工中文 > AI 中文 > 任意中文 > 第一条
```

WBI 签名：从 `/x/web-interface/nav` 取 `img_url` / `sub_url` 的 key，按固定 64 位混淆表重排后截 32 位作为 `mixin_key`，请求参数加 `wts` 后 MD5 得 `w_rid`。

## 7. 已知限制

- 只支持 BV 号，`av` 号不支持
- 分 P 视频：链接里带 `?p=N` 才取第 N 集，否则取第 1 集
- 视频没有字幕轨时返回 `None`（不是报错）——该视频确实没开字幕，或未登录
- 无 Cookie 时 AI 字幕拿不到，人工 CC 字幕也常在登录后才返回
- 充电专属 / 付费课程视频拿不到

## 8. 风控与合规

- `--delay` 默认 1.2 秒，几百条视频别改成 0
- 高频请求会被限流（返回 412 / `-352` / 空 JSON），遇到就停一会儿
- 用不常用的小号，别用有收益的主号
- 只读字幕，不做点赞/评论/关注等写操作
- **合规提示**：《哔哩哔哩弹幕网用户使用协议》5.6(3) 禁止未经书面许可用脚本/爬虫获取平台内容。本工具属于该条款覆盖范围，仅供个人学习研究，风险自担。

## 9. 包内容

```
bili-subs/
├── bili_subs.py          # 核心模块（库 + 命令行）
├── demo.py               # 库调用示例，可直接运行
├── README.md             # 本文档
├── requirements.txt      # 依赖：requests
├── cookie.txt.example    # 复制成 cookie.txt 后粘贴 Cookie
├── .gitignore            # 已忽略 cookie.txt / out / demo_out
└── examples/
    └── sample_output/    # 真实跑出来的产物样例
        ├── BV1wHxc6METL.txt
        ├── BV1wHxc6METL.srt
        └── BV1wHxc6METL.json
```

快速跑一遍：

```powershell
pip install -r requirements.txt
copy cookie.txt.example cookie.txt      # 然后把整段 Cookie 粘进去
python bili_subs.py video BV1wHxc6METL
python demo.py 1805680 2
```

