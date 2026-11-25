"""Video-first route: LTX-V2B I2V from classroom keyframe, then extract frames."""
import json, time, urllib.request, urllib.error, os

COMFY = "http://127.0.0.1:8190"
OUT = "temp/探索_2026-11-23/实验素材/video_first"
os.makedirs(OUT, exist_ok=True)

POS = ("Classroom interior, late afternoon. Rows of students in navy track uniforms dozing "
       "with heads on folded arms at wooden desks. The boy in the last row by the tall right-hand "
       "windows slowly lifts his head half out of his arms and turns his face toward the front blackboard. "
       "The teacher behind the low wooden podium lifts a small skull specimen higher. "
       "Subtle breathing motion, faint sunlight flicker through windows. Static camera, no pan, no zoom.")
NEG = "morphing faces, extra people, standing students, empty room, camera movement, zoom, blur, text, watermark"

def nid(s):
    return str(s)

P = {
    "1": {"class_type": "LoadImage", "inputs": {"image": "classroom_final.png"}},
    "2": {"class_type": "LTXVLoader", "inputs": {"ckpt_name": "ltx-video-2b-v0.9.1.safetensors", "dtype": "bfloat16"}},
    "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": "t5xxl_fp8_e4m3fn.safetensors", "type": "ltxv"}},
    "4": {"class_type": "CLIPTextEncode", "inputs": {"text": POS, "clip": ["3", 0]}},
    "5": {"class_type": "CLIPTextEncode", "inputs": {"text": NEG, "clip": ["3", 0]}},
    "6": {"class_type": "LTXVConditioning", "inputs": {"positive": ["4", 0], "negative": ["5", 0], "frame_rate": 25.0}},
    "7": {"class_type": "LTXVImgToVideo", "inputs": {"positive": ["6", 0], "negative": ["6", 1],
         "vae": ["2", 1], "image": ["1", 0], "width": 768, "height": 432,
         "length": 49, "batch_size": 1, "strength": 1.0}},
    "8": {"class_type": "KSampler", "inputs": {"model": ["2", 0], "seed": 3391, "steps": 25,
         "cfg": 3.0, "sampler_name": "euler", "scheduler": "sgm_uniform", "denoise": 1.0,
         "positive": ["6", 0], "negative": ["6", 1], "latent_image": ["7", 2]}},
    "11": {"class_type": "VAEDecode", "inputs": {"samples": ["8", 0], "vae": ["2", 1]}},
    "12": {"class_type": "VHS_VideoCombine", "inputs": {"images": ["11", 0], "frame_rate": 25.0,
          "loop_count": 0, "filename_prefix": "video_first_classroom", "format": "video/h264-mp4",
          "pix_fmt": "yuv420p", "crf": 19, "pingpong": False, "save_output": True}},
}

def post(path, payload):
    import urllib.error
    req = urllib.request.Request(COMFY + path, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        print("HTTP", e.code, e.read()[:3000].decode("utf-8", "replace"), flush=True)
        raise SystemExit(2)

t0 = time.time()
print("queueing...", flush=True)
resp = post("/prompt", {"prompt": P})
pid = resp["prompt_id"]
print("prompt_id", pid, flush=True)
while True:
    time.sleep(10)
    try:
        with urllib.request.urlopen(COMFY + "/history/" + pid, timeout=30) as r:
            h = json.load(r)
    except Exception as e:
        print("history wait", e, flush=True)
        continue
    if pid in h:
        entry = h[pid]
        if entry.get("status", {}).get("completed"):
            print("done in %.0fs" % (time.time() - t0), flush=True)
            print(json.dumps(entry.get("outputs", {}).keys().__str__() if False else list(entry.get("outputs", {}).keys())), flush=True)
            for nn, out in entry.get("outputs", {}).items():
                print(nn, json.dumps(out.get("gifs", out.get("mp4s", out)), ensure_ascii=False)[:600], flush=True)
            break
        st = entry.get("status", {})
        print("running %.0fs %s" % (time.time() - t0, json.dumps(st)[:200]), flush=True)
    if time.time() - t0 > 1500:
        print("TIMEOUT", flush=True)
        raise SystemExit(3)

print("=== post: download mp4 + extract frames locally ===", flush=True)
import subprocess
outs = entry.get("outputs", {}).get("12", {}).get("gifs", [])
if not outs:
    print("NO VIDEO OUTPUT", json.dumps(entry.get("outputs", {}).keys()), flush=True)
    raise SystemExit(4)
g = outs[0]
url = "%s/view?filename=%s&subfolder=%s&type=%s" % (COMFY, g["filename"], g.get("subfolder", ""), g.get("type", "output"))
mp4 = os.path.join(OUT, "video_first_classroom.mp4")
urllib.request.urlretrieve(url, mp4)
print("saved", mp4, os.path.getsize(mp4), flush=True)
# extract 5 evenly spaced frames
for i, ss in enumerate([0.2, 0.6, 1.0, 1.4, 1.8]):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", str(ss), "-i", mp4,
                    "-frames:v", "1", os.path.join(OUT, "vf_frame_%d.png" % i)], check=True)
print("frames done", flush=True)
# contact sheet: source keyframe + 5 extracted frames
try:
    from PIL import Image
    src = Image.open("temp/探索_2026-11-23/实验素材/classroom_final.png").convert("RGB")
    thumbs = [src] + [Image.open(os.path.join(OUT, "vf_frame_%d.png" % i)).convert("RGB") for i in range(5)]
    w, h = 640, 360
    thumbs = [t.resize((w, h)) for t in thumbs]
    sheet = Image.new("RGB", (w * 6, h))
    for i, t in enumerate(thumbs):
        sheet.paste(t, (i * w, 0))
    sheet.save(os.path.join(OUT, "vf_sheet.jpg"), quality=88)
    print("sheet done", flush=True)
except Exception as e:
    print("sheet skip", e, flush=True)
print("TOTAL %.0fs" % (time.time() - t0), flush=True)
