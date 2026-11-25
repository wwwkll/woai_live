"""
bili_subs —— B 站字幕抓取工具（可独立于 BiliNote 使用）

两个能力：
  1. 单个视频：给链接 / BV 号 → 拿到字幕（txt / srt / json）
  2. UP 主：给 mid / 空间链接 → 分页列出全部投稿 → 批量抓取"有字幕"的视频

依赖：requests
    pip install requests

鉴权（AI 字幕必须登录态）按以下顺序读取 Cookie：
    1) 命令行 --cookie
    2) 环境变量 BILI_COOKIE
    3) 本文件同目录下的 cookie.txt（整段粘贴即可）

命令行用法：
    python bili_subs.py video BV1wHxc6METL
    python bili_subs.py video "https://www.bilibili.com/video/BV1wHxc6METL/" -o out
    python bili_subs.py list 297151 --limit 20
    python bili_subs.py up 297151 --limit 50 --only-with-subs
    python bili_subs.py up "https://space.bilibili.com/297151/video" --limit 0 -o out
    python bili_subs.py video BV1wHxc6METL --cookie "SESSDATA=xxx; ..."
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Iterable, Optional
from urllib.parse import urlencode

import requests

# 中文 Windows 默认 GBK 窗口直接打印 UTF-8 中文会乱码；尽量固定成 UTF-8，失败也不影响落盘文件。
try:
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    if hasattr(sys.stderr, 'reconfigure'):
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

# WBI 签名用的混淆表（B 站前端固定表，见 bilibili-API-collect）
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]


@dataclass
class Segment:
    start: float
    end: float
    text: str


@dataclass
class Transcript:
    bvid: str
    cid: int
    title: str = ""
    pubdate: int = 0
    mid: int = 0
    lan: str = ""
    is_ai: bool = False
    segments: list[Segment] = field(default_factory=list)

    @property
    def text(self) -> str:
        return "\n".join(s.text for s in self.segments)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["full_text"] = " ".join(s.text for s in self.segments)
        return d


# ---------------------------------------------------------------- url helpers

def parse_bvid(raw: str) -> Optional[str]:
    """从链接/短链文本里取出 BV 号。"""
    if not raw:
        return None
    m = re.search(r"(BV[0-9A-Za-z]{10})", raw)
    return m.group(1) if m else None


def parse_mid(raw: str) -> Optional[int]:
    """从 UP 主空间链接或纯数字里取出 mid。"""
    if not raw:
        return None
    raw = raw.strip()
    if raw.isdigit():
        return int(raw)
    m = re.search(r"space\.bilibili\.com/(\d+)", raw)
    return int(m.group(1)) if m else None


def parse_p(raw: str) -> Optional[int]:
    """分 P 序号（?p=3）。"""
    m = re.search(r"[?&]p=(\d+)", raw or "")
    return int(m.group(1)) if m else None


def resolve_short_url(url: str) -> str:
    """b23.tv 短链展开。"""
    if "b23.tv" not in url:
        return url
    try:
        r = requests.get(url, headers={"User-Agent": UA}, allow_redirects=True, timeout=10)
        return r.url or url
    except Exception:
        return url


# ---------------------------------------------------------------- client

class BiliClient:
    def __init__(self, cookie: str | None = None, timeout: int = 15):
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": UA})
        self.cookie = cookie or ""
        if self.cookie:
            self.session.headers["Cookie"] = self.cookie
        self._mixin_key: Optional[str] = None

    # -- 基础
    def _get(self, url: str, params: dict | None = None, referer: str = "https://www.bilibili.com") -> dict:
        headers = {"Referer": referer}
        r = self.session.get(url, params=params, headers=headers, timeout=self.timeout)
        return r.json()

    # -- WBI 签名
    def _init_mixin_key(self):
        if self._mixin_key:
            return self._mixin_key
        try:
            nav = self._get("https://api.bilibili.com/x/web-interface/nav", referer="https://www.bilibili.com")
            wbi = nav["data"]["wbi_img"]
            img_key = wbi["img_url"].rsplit("/", 1)[1].split(".")[0]
            sub_key = wbi["sub_url"].rsplit("/", 1)[1].split(".")[0]
        except Exception:
            return None
        raw = img_key + sub_key
        self._mixin_key = "".join(raw[i] for i in MIXIN_KEY_ENC_TAB)[:32]
        return self._mixin_key

    def _sign(self, params: dict) -> dict:
        mixin = self._init_mixin_key()
        if not mixin:
            return params
        p = dict(params)
        p["wts"] = int(time.time())
        p = {k: "".join(ch for ch in str(v) if ch not in "!'()*") for k, v in sorted(p.items())}
        query = urlencode(p)
        p["w_rid"] = hashlib.md5((query + mixin).encode()).hexdigest()
        return p

    # -- 视频基础信息
    def video_info(self, bvid: str, p: Optional[int] = None) -> Optional[dict]:
        data = self._get("https://api.bilibili.com/x/web-interface/view", {"bvid": bvid})
        if data.get("code") != 0:
            return None
        d = data["data"]
        pages = d.get("pages") or []
        cid = d.get("cid")
        if pages and p and 1 <= p <= len(pages):
            cid = pages[p - 1].get("cid")
        elif pages:
            cid = pages[0].get("cid")
        return {
            "bvid": bvid,
            "cid": int(cid) if cid else None,
            "title": d.get("title", ""),
            "pubdate": d.get("pubdate", 0),
            "mid": (d.get("owner") or {}).get("mid", 0),
        }

    # -- 字幕轨列表
    def subtitle_tracks(self, bvid: str, cid: int) -> list[dict]:
        params = {"bvid": bvid, "cid": cid}
        data = self._get("https://api.bilibili.com/x/player/wbi/v2", params,
                         referer=f"https://www.bilibili.com/video/{bvid}")
        if data.get("code") != 0:
            data = self._get("https://api.bilibili.com/x/player/wbi/v2", self._sign(params),
                             referer=f"https://www.bilibili.com/video/{bvid}")
        if data.get("code") != 0:
            return []
        return ((data.get("data") or {}).get("subtitle") or {}).get("subtitles") or []

    @staticmethod
    def _pick_track(tracks: list[dict]) -> Optional[dict]:
        """人工中文 > AI 中文 > 任意中文 > 第一条。"""
        def is_zh(t):
            lan = (t.get("lan") or "").lower()
            return lan.startswith("zh") or lan == "ai-zh"

        for t in tracks:
            if is_zh(t) and not str(t.get("lan", "")).lower().startswith("ai"):
                return t
        for t in tracks:
            if is_zh(t):
                return t
        return tracks[0] if tracks else None

    def _download_subtitle(self, track: dict) -> list[dict]:
        url = track.get("subtitle_url") or ""
        if url.startswith("//"):
            url = "https:" + url
        if not url:
            return []
        try:
            r = self.session.get(url, headers={"Referer": "https://www.bilibili.com"}, timeout=self.timeout)
            return r.json().get("body") or []
        except Exception:
            return []

    # -- 对外：抓单个视频字幕
    def fetch(self, url_or_bvid: str) -> Optional[Transcript]:
        url = resolve_short_url(url_or_bvid)
        bvid = parse_bvid(url)
        if not bvid:
            return None
        info = self.video_info(bvid, parse_p(url))
        if not info or not info["cid"]:
            return None
        tracks = self.subtitle_tracks(bvid, info["cid"])
        if not tracks:
            return None
        track = self._pick_track(tracks)
        body = self._download_subtitle(track)
        if not body:
            return None
        segs = [
            Segment(start=float(i.get("from", 0)), end=float(i.get("to", 0)),
                    text=(i.get("content") or "").strip())
            for i in body if (i.get("content") or "").strip()
        ]
        if not segs:
            return None
        lan = track.get("lan") or ""
        return Transcript(
            bvid=bvid, cid=info["cid"], title=info["title"], pubdate=info["pubdate"],
            mid=info["mid"], lan=lan, is_ai=lan.lower().startswith("ai"), segments=segs,
        )

    # -- 对外：合集 / 剧集
    def season_info(self, url_or_bvid: str) -> tuple[str, list[dict]]:
        """返回 (合集名, 有序分集列表)。不属于任何合集时返回 ("", [])。"""
        url = resolve_short_url(url_or_bvid)
        bvid = parse_bvid(url)
        if not bvid:
            return "", []
        d = self._get("https://api.bilibili.com/x/web-interface/view", {"bvid": bvid},
                      referer=f"https://www.bilibili.com/video/{bvid}")
        data = d.get("data") or {}
        season = data.get("ugc_season") or {}
        eps = []
        for sec in season.get("sections") or []:
            for e in sec.get("episodes") or []:
                eps.append({"bvid": e.get("bvid"), "title": e.get("title") or ""})
        return season.get("title") or data.get("title", ""), eps

    # -- 对外：UP 主全部投稿
    def list_up_videos(self, mid: int, order: str = "pubdate", page_size: int = 30,
                       limit: int = 0) -> Iterable[dict]:
        """按页拉取 UP 主投稿，yield {bvid,title,pubdate,length}。limit=0 表示全部。"""
        pn = 1
        got = 0
        referer = f"https://space.bilibili.com/{mid}/video"
        while True:
            params = self._sign({"mid": mid, "ps": page_size, "pn": pn, "order": order,
                                 "platform": "web", "web_location": 1550101})
            data = self._get("https://api.bilibili.com/x/space/wbi/arc/search", params, referer=referer)
            if data.get("code") != 0:
                raise RuntimeError(f"获取 UP 主视频列表失败: code={data.get('code')} msg={data.get('message')}")
            d = data.get("data") or {}
            vlist = ((d.get("list") or {}).get("vlist") or [])
            total = (d.get("page") or {}).get("count", 0)
            if not vlist:
                return
            for v in vlist:
                yield {
                    "bvid": v.get("bvid"),
                    "title": v.get("title"),
                    "pubdate": v.get("created"),
                    "length": v.get("length"),
                    "play": v.get("play"),
                }
                got += 1
                if limit and got >= limit:
                    return
            if limit and got >= limit:
                return
            if got >= total:
                return
            pn += 1


# ---------------------------------------------------------------- writers

def to_srt(segments: list[Segment]) -> str:
    def fmt(t: float) -> str:
        ms = int(round(t * 1000))
        h, ms = divmod(ms, 3600000)
        m, ms = divmod(ms, 60000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    return "\n".join(f"{i}\n{fmt(s.start)} --> {fmt(s.end)}\n{s.text}\n"
                     for i, s in enumerate(segments, 1))


def safe_filename(name: str, limit: int = 40) -> str:
    """把标题变成安全的文件名片段。"""
    return re.sub(r'[\\/:*?"<>|\r\n\t]', "_", name or "").strip()[:limit]


def save(transcript: Transcript, outdir, stem: str | None = None) -> dict:
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    stem = stem or transcript.bvid
    txt = outdir / f"{stem}.txt"
    srt = outdir / f"{stem}.srt"
    js = outdir / f"{stem}.json"
    txt.write_text(transcript.text, encoding="utf-8")
    srt.write_text(to_srt(transcript.segments), encoding="utf-8")
    js.write_text(json.dumps(transcript.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    return {"txt": str(txt), "srt": str(srt), "json": str(js)}


# ---------------------------------------------------------------- cli

def load_cookie(cli_cookie: Optional[str]) -> str:
    if cli_cookie:
        return cli_cookie.strip()
    env = os.environ.get("BILI_COOKIE")
    if env:
        return env.strip()
    f = Path(__file__).with_name("cookie.txt")
    if f.exists():
        return f.read_text(encoding="utf-8").strip()
    return ""


def cmd_video(args, client: BiliClient) -> int:
    t = client.fetch(args.target)
    if not t:
        print(f"[失败] 没拿到字幕：{args.target}")
        return 1
    paths = save(t, Path(args.out))
    print(f"[成功] {t.bvid} {t.title[:40]}")
    print(f"       字幕：{len(t.segments)} 段，{len(t.text)} 字，语言 {t.lan}"
          f"{'（AI 字幕）' if t.is_ai else ''}")
    print(f"       → {paths['txt']}")
    return 0


def cmd_list(args, client: BiliClient) -> int:
    mid = parse_mid(args.target)
    if not mid:
        print("无法解析 mid")
        return 1
    n = 0
    for v in client.list_up_videos(mid, order=args.order, limit=args.limit):
        n += 1
        print(f"{n:03d} {v['bvid']}  {v['title']}")
    print(f"共 {n} 条")
    return 0


def cmd_up(args, client: BiliClient) -> int:
    mid = parse_mid(args.target)
    if not mid:
        print("无法解析 mid")
        return 1
    outdir = Path(args.out) / str(mid)
    outdir.mkdir(parents=True, exist_ok=True)
    index_path = outdir / "_index.json"
    index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}

    videos = list(client.list_up_videos(mid, order=args.order, limit=args.limit))
    print(f"UP 主 {mid}：本次处理 {len(videos)} 条投稿\n")

    ok = skipped = 0
    for i, v in enumerate(videos, 1):
        bvid = v["bvid"]
        if bvid in index and index[bvid].get("has_subtitle"):
            if not args.force:
                skipped += 1
                continue
        t = client.fetch(bvid)
        if t:
            paths = save(t, outdir)
            index[bvid] = {"title": v["title"], "pubdate": v["pubdate"], "has_subtitle": True,
                           "lan": t.lan, "segments": len(t.segments), "files": paths}
            ok += 1
            print(f"[{i}/{len(videos)}] {bvid} ✓ {len(t.segments):>4} 段  {v['title'][:36]}")
        else:
            index[bvid] = {"title": v["title"], "pubdate": v["pubdate"], "has_subtitle": False}
            print(f"[{i}/{len(videos)}] {bvid} - 无字幕  {v['title'][:36]}")
        index_path.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
        time.sleep(args.delay)

    print(f"\n完成：{ok} 条抓到字幕，{skipped} 条已存在跳过，清单 → {index_path}")
    return 0


def cmd_series(args, client: BiliClient) -> int:
    name, eps = client.season_info(args.target)
    if not eps:
        print("该视频不属于任何合集，请用 video 命令单独抓")
        return 1
    outdir = Path(args.out) / safe_filename(name, 60)
    sel = eps[args.start - 1:] if not args.limit else eps[args.start - 1: args.start - 1 + args.limit]
    end = args.start + len(sel) - 1
    print(f"合集《{name}》共 {len(eps)} 集，本次抓第 {args.start}~{end} 集\n")

    ok = 0
    for i, e in enumerate(sel, args.start):
        t = client.fetch(e["bvid"])
        if not t:
            print(f"{i:02d} {e['bvid']}  ✗ 无字幕  {e['title'][:30]}")
            continue
        stem = f"{i:02d}_{safe_filename(e['title'])}"
        save(t, outdir, stem=stem)
        ok += 1
        print(f"{i:02d} {e['bvid']}  ✓ {len(t.segments):>4} 段 / {len(t.text):>5} 字  {e['title'][:30]}")
        time.sleep(args.delay)

    print(f"\n完成：{ok}/{len(sel)} 集有字幕 → {outdir}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="B 站字幕抓取")
    ap.add_argument("--cookie", default=None, help="整段 Cookie；也可用环境变量 BILI_COOKIE 或 cookie.txt")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_video = sub.add_parser("video", help="抓单个视频字幕")
    p_video.add_argument("target", help="视频链接 / b23 短链 / BV 号")
    p_video.add_argument("-o", "--out", default="out")
    p_video.set_defaults(func=cmd_video)

    p_list = sub.add_parser("list", help="只列 UP 主投稿，不抓字幕")
    p_list.add_argument("target", help="mid 或空间链接")
    p_list.add_argument("--limit", type=int, default=20, help="条数，0 为全部")
    p_list.add_argument("--order", default="pubdate", help="pubdate/click/stow")
    p_list.set_defaults(func=cmd_list)

    p_up = sub.add_parser("up", help="抓 UP 主全部（或前 N 条）有字幕的视频")
    p_up.add_argument("target", help="mid 或空间链接")
    p_up.add_argument("--limit", type=int, default=50, help="条数，0 为全部")
    p_up.add_argument("--order", default="pubdate")
    p_up.add_argument("--delay", type=float, default=1.2, help="每条间隔秒数，别设太小")
    p_up.add_argument("--force", action="store_true", help="忽略已抓记录，重抓")
    p_up.add_argument("-o", "--out", default="out")
    p_up.set_defaults(func=cmd_up)

    p_series = sub.add_parser("series", help="抓合集/剧集：按合集顺序抓前 N 集")
    p_series.add_argument("target", help="合集里任意一集的链接或 BV 号")
    p_series.add_argument("--limit", type=int, default=10, help="抓几集，0 为全部")
    p_series.add_argument("--start", type=int, default=1, help="从第几集开始")
    p_series.add_argument("--delay", type=float, default=1.2, help="每集间隔秒数")
    p_series.add_argument("-o", "--out", default="out")
    p_series.set_defaults(func=cmd_series)

    args = ap.parse_args(argv)
    cookie = load_cookie(args.cookie)
    if not cookie:
        print("[提示] 未提供 Cookie，AI 字幕通常抓不到（人工 CC 字幕可能仍可）。\n")
    return args.func(args, BiliClient(cookie))


if __name__ == "__main__":
    raise SystemExit(main())
