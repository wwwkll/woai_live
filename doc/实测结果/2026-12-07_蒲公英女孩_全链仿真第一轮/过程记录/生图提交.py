# -*- coding: utf-8 -*-
"""蒲公英女孩第一轮生图提交脚本（按任务书「提交脚本要自己补」第 1—5 条写）。

用法：
  python 生图提交.py --control              开工对照：同种子、同提示词，挂定妆照与不挂各一张
  python 生图提交.py --frame S10-落点        单帧提交
  python 生图提交.py --frames S10-落点,S04-起幅,S16-落点   多帧顺序提交

做法（按《工作流接线说明》）：
  - 骨架取 `参考图/工作流_可跑通_K02_v5.json`，先删掉模板里所有 LoadImage 节点，按本次图序重建；
  - 参考图用点号逐项挂：`images.image_0`、`images.image_1`……，顺序即提示词图号；
  - 底图加人这一路：底图先加高斯噪声 σ=6 再上传，经 VAEEncode 编码进画面，重绘 1.0；
    采样器的 latent_image 指到编码节点，不用条件节点第 1 个输出的空画面；
  - 宽高写死 2560×1440，6 步、CFG 1、euler_ancestral、sgm_uniform；
  - 上传、提交、轮询历史、按输出文件名落盘一条链跑完；每张图的输入文件名、prompt_id、耗时、输出文件名都落盘；
  - 提交被拒时把服务端返回原文打出来。
"""
import argparse
import hashlib
import io
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import numpy as np
from PIL import Image

COMFY = "http://127.0.0.1:8190"
BASE = r"C:\woai_live"
BATCH = os.path.join(BASE, r"doc\实测结果\2026-12-07_蒲公英女孩_全链仿真第一轮")
TEMPLATE = os.path.join(BATCH, r"参考图\工作流_可跑通_K02_v5.json")
PROMPT_FILE = os.path.join(BATCH, r"提示词\逐帧提示词_第04集.md")
ASSET = os.path.join(BASE, r"temp\实测结果素材\2026-12-07_蒲公英女孩_全链仿真第一轮")
OUTDIR = os.path.join(ASSET, "关键帧")
LEDGER = os.path.join(BATCH, r"过程记录\生成记录.md")
W, H = 2560, 1440
SIGMA = 6.0


# ---------- 提示词与图序 ----------

def section(frame):
    t = open(PROMPT_FILE, encoding="utf-8").read()
    m = None
    for part in t.split("\n## "):
        if part.startswith(frame + "\n"):
            m = part
            break
    if m is None:
        raise SystemExit("找不到这一帧：" + frame)
    return m


def prompt_for(frame):
    import re
    blocks = re.findall(r"```text\n(.*?)```", section(frame), re.S)
    if not blocks:
        raise SystemExit("这一帧没有提示词正文：" + frame)
    return blocks[0].strip()


def ref_rows(frame):
    """返回 [(用途说明, 文件绝对路径)]，第一项是底图。"""
    import re
    sec = section(frame)
    rm = re.search(r"### 参考图\n(.*?)(?=\n### |\n---)", sec, re.S)
    rows = []
    for line in rm.group(1).split("\n"):
        if not line.startswith("| "):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2 or cells[0] in ("图号", "") or cells[0].startswith("---"):
            continue
        desc = cells[1]
        m = re.search(r"(F01-[^\s）:]+\.png)", desc)
        if m:
            rows.append((desc, os.path.join(ASSET, "空景", m.group(1))))
            continue
        m = re.search(r"([A-Za-z0-9][A-Za-z0-9_\-]*\.png)", desc)
        if not m:
            raise SystemExit("认不出这一项参考图：" + desc)
        rows.append((desc, os.path.join(r"D:\ComfyUI-aki-v1.5\input", m.group(0))))
    return rows


# ---------- 图片处理 ----------

def add_noise(path, sigma=SIGMA):
    """底图先加高斯噪声再上传（接线说明第 3 节）。写进临时目录，保留原图不动。"""
    tmp = os.path.join(BASE, "temp", "_pg_noised")
    os.makedirs(tmp, exist_ok=True)
    im = Image.open(path).convert("RGB")
    a = np.asarray(im).astype(np.float32) / 255.0
    rng = np.random.default_rng(int(hashlib.sha256(path.encode("utf-8")).hexdigest()[:8], 16))
    a = np.clip(a + rng.normal(0, sigma / 255.0, a.shape), 0, 1)
    out = os.path.join(tmp, "noised_" + os.path.basename(path))
    Image.fromarray((a * 255).round().astype(np.uint8)).save(out)
    return out


def upload(path):
    name = os.path.basename(path)
    boundary = "----ap" + uuid.uuid4().hex
    head = ("--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"%s\"\r\n"
            "Content-Type: image/png\r\n\r\n" % (boundary, name)).encode("utf-8")
    tail = ("\r\n--%s\r\nContent-Disposition: form-data; name=\"type\"\r\n\r\ninput\r\n"
            "--%s\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n"
            "--%s--\r\n" % (boundary, boundary, boundary)).encode("utf-8")
    data = head + open(path, "rb").read() + tail
    req = urllib.request.Request(COMFY + "/upload/image", data=data, method="POST")
    req.add_header("Content-Type", "multipart/form-data; boundary=" + boundary)
    with urllib.request.urlopen(req, timeout=300) as res:
        return json.loads(res.read().decode("utf-8")).get("name")


# ---------- 工作流 ----------

def build(prompt, names, seed, prefix, encode_first=True):
    """在你的模板上改：只做图节点重建 + 底图编码进画面，其余一律沿用模板里的原值。"""
    wf = json.load(open(TEMPLATE, encoding="utf-8"))
    for k in [k for k, v in wf.items() if v.get("class_type") == "LoadImage"]:
        del wf[k]
    wf["4"]["inputs"] = {k: v for k, v in wf["4"]["inputs"].items()
                         if not (k == "images" or k.startswith("images."))}
    for i, nm in enumerate(names):
        nid = str(9 + i)
        wf[nid] = {"class_type": "LoadImage", "inputs": {"image": nm}}
        wf["4"]["inputs"]["images.image_%d" % i] = [nid, 0]
    wf["4"]["inputs"]["prompt"] = prompt          # 只换提示词文字
    wf["6"]["inputs"]["seed"] = seed              # 只换种子
    wf["8"]["inputs"]["filename_prefix"] = prefix  # 只换输出前缀
    if encode_first and names:                    # 接线说明第 3 节：底图加人这一路
        wf["100"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["9", 0], "vae": ["3", 0]}}
        wf["6"]["inputs"]["latent_image"] = ["100", 0]
        wf["6"]["inputs"]["denoise"] = 1.0
    return wf


def post_json(path, payload, timeout=180):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(COMFY + path, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.loads(res.read().decode("utf-8"))


def get_json(path, timeout=120):
    with urllib.request.urlopen(COMFY + path, timeout=timeout) as res:
        return json.loads(res.read().decode("utf-8"))


def submit(wf):
    try:
        return post_json("/prompt", {"prompt": wf, "client_id": "r7"})
    except urllib.error.HTTPError as exc:
        print("提交被拒 %s，服务端原文：" % exc.code, flush=True)
        print(exc.read().decode("utf-8", "ignore")[:2000], flush=True)
        raise


def wait(pid, out_path, timeout=1800):
    started = time.time()
    while time.time() - started < timeout:
        time.sleep(5)
        item = (get_json("/history/" + urllib.parse.quote(pid, safe="")) or {}).get(pid)
        if not item:
            continue
        st = item.get("status") or {}
        if st.get("status_str") == "error":
            print("执行失败：", json.dumps(st, ensure_ascii=False)[:1200], flush=True)
            return None, round(time.time() - started, 1)
        if st.get("completed"):
            for node in (item.get("outputs") or {}).values():
                for f in node.get("images", []):
                    q = urllib.parse.urlencode({"filename": f["filename"],
                                                "subfolder": f.get("subfolder", ""),
                                                "type": f.get("type", "output")})
                    with urllib.request.urlopen(COMFY + "/view?" + q, timeout=600) as res:
                        data = res.read()
                    os.makedirs(os.path.dirname(out_path), exist_ok=True)
                    open(out_path, "wb").write(data)
                    return out_path, round(time.time() - started, 1)
            print("任务完成但没取到图", flush=True)
            return None, round(time.time() - started, 1)
    print("超时", flush=True)
    return None, None


def log(row):
    new = not os.path.exists(LEDGER)
    with open(LEDGER, "a", encoding="utf-8", newline="\n") as f:
        if new:
            f.write("# 生成记录（第七轮）\n\n"
                    "| 时间 | 帧 | 种子 | 重绘 | 尺寸 | 参考图（按传入顺序，第一张为底图） | prompt_id | 耗时 | 成品 |\n"
                    "| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n")
        f.write(row + "\n")


def run_one(frame, seed, tag, with_portraits=True, dry=False):
    prompt = prompt_for(frame)
    rows = ref_rows(frame)
    if not with_portraits:
        rows = rows[:1]          # 只留底图，用于开工对照
    paths = []
    for _, p in rows:
        if not os.path.exists(p):
            raise SystemExit("缺图：" + p)
        paths.append(p)
    upload_paths = [add_noise(paths[0])] + paths[1:]
    prefix = "PG4_%s_%s_seed%d" % (frame.split()[0].replace("-", ""), tag, seed)
    print("[%s] 帧=%s 种子=%d 图=%d 重绘=1.0" % (time.strftime("%H:%M:%S"), frame, seed, len(paths)), flush=True)
    for i, p in enumerate(paths):
        print("   image_%d <- %s%s" % (i, os.path.basename(p),
                                       "（已加噪声 σ=6 后上传）" if i == 0 else ""), flush=True)
    if dry:
        return None
    names = [upload(p) for p in upload_paths]
    wf = build(prompt, names, seed, prefix, encode_first=True)
    res = submit(wf)
    pid = res.get("prompt_id")
    if not pid:
        print("没拿到 prompt_id：", json.dumps(res, ensure_ascii=False)[:600], flush=True)
        return None
    out_path = os.path.join(OUTDIR, prefix + ".png")
    got, dur = wait(pid, out_path)
    if got:
        print("   已落盘 %s（%s 秒）" % (os.path.basename(got), dur), flush=True)
    log("| %s | %s | %d | 1.0 | %dx%d | %s | %s | %s | %s |" % (
        time.strftime("%H:%M"), frame, seed, W, H,
        " / ".join(os.path.basename(p) for p in paths), pid[:8], dur,
        os.path.basename(got) if got else "失败"))
    return got


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--frame")
    ap.add_argument("--frames")
    ap.add_argument("--seed", type=int, default=20261206)
    ap.add_argument("--control", action="store_true")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    if a.control:
        # 开工对照：同种子、同提示词、同底图，一次挂定妆照，一次不挂，两张逐像素比
        f = a.frame or "S10-落点"
        run_one(f, a.seed, "对照_挂照", True, a.dry)
        run_one(f, a.seed, "对照_不挂照", False, a.dry)
        return 0
    frames = a.frames.split(",") if a.frames else ([a.frame] if a.frame else [])
    if not frames:
        raise SystemExit("需要 --frame、--frames 或 --control")
    for f in frames:
        try:
            run_one(f, a.seed, "v1", True, a.dry)
        except SystemExit as exc:
            print("跳过 %s：%s" % (f, exc), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
