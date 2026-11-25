"""Video-first route v3: WanVideoWrapper (local) I2V from classroom keyframe, then extract frames.
Single submission; ComfyUI queues, local post-processing afterwards. Logs to file."""
import json, time, urllib.request, urllib.error, os, subprocess, sys

COMFY = "http://127.0.0.1:8190"
OUT = "temp/探索_2026-11-23/实验素材/video_first"
os.makedirs(OUT, exist_ok=True)
LOG = os.path.join(OUT, "run_v3.log")
logf = open(LOG, "a", buffering=1)
def log(*a):
    msg = " ".join(str(x) for x in a)
    print(msg, flush=True)
    logf.write(msg + "\n")

POS = ("Classroom interior, late afternoon sunlight through tall right-hand windows. Rows of students "
       "in navy track uniforms dozing with heads on folded arms at wooden desks. The boy in the last row "
       "by the windows slowly lifts his head half out of his arms and turns his face toward the front "
       "blackboard. The teacher behind the low wooden podium lifts a small skull specimen higher. "
       "Subtle breathing motion, faint light flicker. Static camera, no pan, no zoom.")
NEG = "morphing faces, extra people, standing students, empty room, camera movement, zoom, blur, text, watermark"

P = {
    "1": {"class_type": "LoadImage", "inputs": {"image": "classroom_final.png"}},
    "2": {"class_type": "WanVideoModelLoader", "inputs": {"model": "wan2.1-i2v-14b-480p-Q3_K_M.gguf",
         "base_precision": "bf16", "quantization": "disabled", "load_device": "offload_device"}},
    "3": {"class_type": "LoadWanVideoT5TextEncoder", "inputs": {"model_name": "umt5-xxl-enc-fp8_e4m3fn.safetensors",
         "precision": "bf16"}},
    "4": {"class_type": "WanVideoVAELoader", "inputs": {"model_name": "Wan2_1_VAE_bf16.safetensors",
         "precision": "bf16"}},
    "5": {"class_type": "CLIPVisionLoader", "inputs": {"clip_name": "clip_vision_h.safetensors"}},
    "6": {"class_type": "WanVideoClipVisionEncode", "inputs": {"clip_vision": ["5", 0], "image_1": ["1", 0],
         "strength_1": 1.0, "strength_2": 1.0, "crop": "center", "combine_embeds": "average",
         "force_offload": True}},
    "7": {"class_type": "WanVideoTextEncode", "inputs": {"positive_prompt": POS, "negative_prompt": NEG,
         "t5": ["3", 0]}},
    "8": {"class_type": "WanVideoImageToVideoEncode", "inputs": {"width": 832, "height": 480,
         "num_frames": 49, "noise_aug_strength": 0.0, "start_latent_strength": 1.0,
         "end_latent_strength": 1.0, "force_offload": True, "vae": ["4", 0],
         "clip_embeds": ["6", 0], "start_image": ["1", 0]}},
    "9": {"class_type": "WanVideoSampler", "inputs": {"model": ["2", 0], "image_embeds": ["8", 0],
         "text_embeds": ["7", 0], "steps": 20, "cfg": 5.0, "shift": 5.0, "seed": 3391,
         "force_offload": True, "scheduler": "unipc", "riflex_freq_index": 0}},
    "10": {"class_type": "WanVideoDecode", "inputs": {"vae": ["4", 0], "samples": ["9", 0],
          "enable_vae_tiling": False, "tile_x": 272, "tile_y": 272,
          "tile_stride_x": 144, "tile_stride_y": 128}},
    "11": {"class_type": "VHS_VideoCombine", "inputs": {"images": ["10", 0], "frame_rate": 16.0,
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
        log("HTTP", e.code, e.read()[:3000].decode("utf-8", "replace"))
        raise SystemExit(2)

t0 = time.time()
log("queueing...")
resp = post("/prompt", {"prompt": P})
pid = resp["prompt_id"]
log("prompt_id", pid)
while True:
    time.sleep(20)
    try:
        with urllib.request.urlopen(COMFY + "/history/" + pid, timeout=30) as r:
            h = json.load(r)
    except Exception as e:
        log("history wait", e)
        continue
    if pid in h:
        entry = h[pid]
        st = entry.get("status", {})
        if st.get("completed"):
            log("done in %.0fs" % (time.time() - t0))
            break
        log("running %.0fs %s" % (time.time() - t0, json.dumps(st)[:150]))
    if time.time() - t0 > 3600:
        log("TIMEOUT")
        raise SystemExit(3)

log("=== post: download mp4 + extract frames locally ===")
outs = entry.get("outputs", {}).get("11", {}).get("gifs", [])
if not outs:
    log("NO VIDEO OUTPUT", json.dumps(list(entry.get("outputs", {}).keys())))
    raise SystemExit(4)
g = outs[0]
url = "%s/view?filename=%s&subfolder=%s&type=%s" % (COMFY, g["filename"], g.get("subfolder", ""), g.get("type", "output"))
mp4 = os.path.join(OUT, "video_first_classroom.mp4")
urllib.request.urlretrieve(url, mp4)
log("saved", mp4, os.path.getsize(mp4))
for i, ss in enumerate([0.2, 0.9, 1.6, 2.2, 2.8]):
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", str(ss), "-i", mp4,
                    "-frames:v", "1", os.path.join(OUT, "vf_frame_%d.png" % i)], check=True)
log("frames done")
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
    log("sheet done")
except Exception as e:
    log("sheet skip", e)
log("TOTAL %.0fs" % (time.time() - t0))
logf.close()
