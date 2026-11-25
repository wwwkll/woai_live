"""Video-first route v2: Wan2.1-I2V-14B (local GGUF) from classroom keyframe, then extract frames.
Single submission; ComfyUI queues, local post-processing afterwards."""
import json, time, urllib.request, urllib.error, os, subprocess

COMFY = "http://127.0.0.1:8190"
OUT = "temp/探索_2026-11-23/实验素材/video_first"
os.makedirs(OUT, exist_ok=True)

POS = ("Classroom interior, late afternoon sunlight through tall right-hand windows. Rows of students "
       "in navy track uniforms dozing with heads on folded arms at wooden desks. The boy in the last row "
       "by the windows slowly lifts his head half out of his arms and turns his face toward the front "
       "blackboard. The teacher behind the low wooden podium lifts a small skull specimen higher. "
       "Subtle breathing motion, faint light flicker. Static camera, no pan, no zoom.")
NEG = "morphing faces, extra people, standing students, empty room, camera movement, zoom, blur, text, watermark"

P = {
    "1": {"class_type": "LoadImage", "inputs": {"image": "classroom_final.png"}},
    "2": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": "wan2.1-i2v-14b-480p-Q3_K_M.gguf"}},
    "3": {"class_type": "CLIPLoader", "inputs": {"clip_name": "t5xxl_fp8_e4m3fn.safetensors", "type": "wan"}},
    "4": {"class_type": "CLIPTextEncode", "inputs": {"text": POS, "clip": ["3", 0]}},
    "5": {"class_type": "CLIPTextEncode", "inputs": {"text": NEG, "clip": ["3", 0]}},
    "6": {"class_type": "VAELoader", "inputs": {"vae_name": "Wan2_1_VAE_bf16.safetensors"}},
    "7": {"class_type": "CLIPVisionLoader", "inputs": {"clip_name": "clip_vision_h.safetensors"}},
    "8": {"class_type": "CLIPVisionEncode", "inputs": {"clip_vision": ["7", 0], "image": ["1", 0], "crop": "center"}},
    "9": {"class_type": "WanImageToVideo", "inputs": {"positive": ["4", 0], "negative": ["5", 0],
         "vae": ["6", 0], "width": 832, "height": 480, "length": 49, "batch_size": 1,
         "clip_vision_output": ["8", 0], "start_image": ["1", 0]}},
    "10": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["2", 0], "shift": 8.0, "multiplier": 1.0}},
    "11": {"class_type": "KSampler", "inputs": {"model": ["10", 0], "seed": 3391, "steps": 20,
         "cfg": 5.0, "sampler_name": "uni_pc", "scheduler": "simple", "denoise": 1.0,
         "positive": ["9", 0], "negative": ["9", 1], "latent_image": ["9", 2]}},
    "12": {"class_type": "VAEDecode", "inputs": {"samples": ["11", 0], "vae": ["6", 0]}},
    "13": {"class_type": "VHS_VideoCombine", "inputs": {"images": ["12", 0], "frame_rate": 16.0,
          "loop_count": 0, "filename_prefix": "video_first_classroom", "format": "video/h264-mp4",
          "pix_fmt": "yuv420p", "crf": 19, "pingpong": False, "save_output": True}},
}

def post(path, payload):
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
    time.sleep(15)
    try:
        with urllib.request.urlopen(COMFY + "/history/" + pid, timeout=30) as r:
            h = json.load(r)
    except Exception as e:
        print("history wait", e, flush=True)
        continue
    if pid in h:
        entry = h[pid]
        st = entry.get("status", {})
        if st.get("completed"):
            print("done in %.0fs" % (time.time() - t0), flush=True)
            break
        print("running %.0fs %s" % (time.time() - t0, json.dumps(st)[:200]), flush=True)
    if time.time() - t0 > 2400:
        print("TIMEOUT", flush=True)
        raise SystemExit(3)

print("=== post: download mp4 + extract frames locally ===", flush=True)
outs = entry.get("outputs", {}).get("13", {}).get("gifs", [])
if not outs:
    print("NO VIDEO OUTPUT", json.dumps(list(entry.get("outputs", {}).keys())), flush=True)
    raise SystemExit(4)
g = outs[0]
url = "%s/view?filename=%s&subfolder=%s&type=%s" % (COMFY, g["filename"], g.get("subfolder", ""), g.get("type", "output"))
mp4 = os.path.join(OUT, "video_first_classroom.mp4")
urllib.request.urlretrieve(url, mp4)
print("saved", mp4, os.path.getsize(mp4), flush=True)
for i, ss in enumerate([0.2, 0.7, 1.2, 1.7, 2.2]):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", str(ss), "-i", mp4,
                    "-frames:v", "1", os.path.join(OUT, "vf_frame_%d.png" % i)], check=True)
print("frames done", flush=True)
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
