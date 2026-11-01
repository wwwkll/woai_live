# MiniMax-H3 首尾帧工作流 16G 显存问题 —— 交接文档

> 用途：把当前排查进度、日志、已做过的尝试、结论和下一步完整交给新的对话/新的 Agent。
> 生成时间：2026-10-21

---

## 1. 需求（目标）

- 在本机 **RTX 4070 Ti SUPER 16GB** 上跑通 `d:\ComfyUI-aki-v1.5\user\default\workflows\首尾帧 minimax.json`。
- 任务类型：**首尾帧（fl2va / text_keyframes）**，输入两张图作为首帧、尾帧，生成带音频的视频。
- 目标：**不爆显存**，产出 mp4（默认输出到 `d:\ComfyUI-aki-v1.5\output\MiniMaxH3`）。
- 用户早期明确要求：**先不要换模型**（沿用工作流作者指定的 int8 hybrid 模型）。后来说“你来搞，调整到不爆显存”，但换模型仍需先确认。
- 用户已放弃秋叶/绘世启动器，希望由 Agent 直接用命令行启动 ComfyUI 并提交任务。

**当前结果：尚未产出任何视频。最后一次任务仍卡在第 0 步。**

---

## 2. 环境

| 项 | 值 |
|---|---|
| 系统 | Windows，Python 3.10.11（非 embedded） |
| ComfyUI | 0.41.2（秋叶整合包 `D:\ComfyUI-aki-v1.5`） |
| PyTorch | 2.7.0+cu128 |
| GPU | RTX 4070 Ti SUPER，总显存 16376 MiB（约 17.17 GB） |
| 内存 | 32 GB（34094542848 B），页面文件 62.5 GB |
| 桌面/其他程序占用 | 空闲时约 1.0～2.6 GB 显存 |
| 其他 | xformers 0.0.30；flash attention 未安装；comfy-aimdo 0.5.6 已安装但**未启用** |

重要限制：

- **DynamicVRAM 不可用**：日志明确提示 `DynamicVRAM support requires Pytorch version 2.8 or later (2.12+ is recommended)`，当前 2.7 → 回退到 legacy `ModelPatcher`，显存估算/卸载不如新版精确。
- `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True` 在 Windows 上**不支持**（日志：`expandable_segments not supported on this platform`），不要再加。
- `--cuda-malloc` 与 `expandable_segments` 冲突；当前已改成 `--disable-cuda-malloc`（原生分配器），报错信息会更清晰。
- 启动耗时很长：**约 6～7 分钟**（ComfyUI-Manager 启动时会联网检查依赖，github 连接会超时）。不要以为卡死了。

---

## 3. 工作流与模型

### 3.1 主工作流

`d:\ComfyUI-aki-v1.5\user\default\workflows\首尾帧 minimax.json`（36 个节点，UI 格式，单行 JSON）

节点对照（界面显示名）：

| 节点 ID | 类型 / 显示名 | 作用 |
|---|---|---|
| 185 | `MiniMax-H3 智能一体化(GH)` | 首尾帧/提示词/分辨率/时长入口 |
| 124 | `MiniMax-H3 适配器(GH)` | 输出条件、AV latent、VAE、模型序号 |
| 78 | `加载扩散模型`（Load Diffusion Model） | 当前用 19.53 GB 的 int8 hybrid |
| 17 | `MiniMax H3 Mem Eff Sage Attention Patch` | 省 attention 显存 |
| 126 | `MiniMax-H3 双时钟-T8(GH)` | 8 步 turbo 采样、sigmas |
| 10 | `SamplerCustomAdvanced` | 一采（首采） |
| 127 | `MiniMax-H3解码-T8(GH)`（一采） | 解码一采 |
| 12 | `Video Combine`（前缀 MiniMaxH3/一采） | **保存一采视频**（save_output=true） |
| 244 | `Minimax H3 Latent 分块放大 (GH)` | 二采前 latent ×2 |
| 210 | `Minimax-H3二采分块采样器` | 二采分块采样 |
| 208 | `MiniMax-H3解码-T8(GH)`（二采） | 解码二采 |
| 207 | `Video Combine`（前缀 MiniMaxH3/二采） | 二采输出（save_output 由节点 232 控制） |
| 242 / 253 | 多余的 `加载扩散模型` | 未接线，建议删除/禁用 |

关键默认值（原始文件）：

- `megapixels = 0.4`
- `duration_seconds = 5`
- `aspect = adaptive`（按首帧图片比例）
- `steps = 8`，`shift_video = 12`，`shift_audio = 3`
- 二采：`mode = scale by multiplier`、`scale = 2`、`force_unload = false`、`n_tiles = 8`、`tile_overlap = 128`

输入素材（工作流内已选）：

- 首帧：`温馨灯光下的直播肖像.png`
- 尾帧：`温馨房间里的轻柔肖像2.png`
- 提示词：工作流内嵌的长中文提示词（约 500 字，含字幕/动作/镜头描述）

### 3.2 模型文件（`C:\models\minimax\models`）

| 文件 | 大小 | 用途 |
|---|---|---|
| `diffusion_models\minimax_h3_hybrid_fl2va_ref2va_b20-49-int8.safetensors` | **19.53 GB** | 当前使用（fl2va + ref2va 混合） |
| `diffusion_models\minimax_h3_fl2va_pruned-Q4_K.gguf` | **10.64 GB** | 备选，需 `UnetLoaderGGUF` |
| `diffusion_models\minimax_h3_fl2va_pruned-Q3_K.gguf` | **8.16 GB** | 备选，需 `UnetLoaderGGUF` |
| `text_encoders\qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors` | **14.61 GB** | 当前使用（日志加载 14960 MB） |
| `text_encoders\qwen3vl_32b_minimax_h3_ultra_uncensored_heretic_int8_convrot.safetensors` | 24.55 GB | 太大，不要用 |
| `vae\minimax_h3_video_vae_int8_convrot.safetensors` | 2.62 GB | 视频 VAE（日志加载 3024 MB） |
| `vae\minimax_h3_audio_vae_fp32.safetensors` | 0.56 GB | 音频 VAE |
| `loras\minimax_h3_fl2v_turbo_8step_v1.0_768p_comfyui_bf16(1).safetensors` | 1.82 GB | 8 步 turbo LoRA（已接线） |

**权重总量约 37 GB（19.53 + 14.61 + 3.2），显存只有 16 GB。**

### 3.3 备选工作流（未测试）

`d:\ComfyUI-aki-v1.5\user\default\workflows\MiniMax_H3_FL2V_二采_低显存.json`（67 个节点）

- 用原生 `MiniMaxH3ImageToVideo`、`LTXVConcatAVLatent`、`MMH3TemporalSplitParams`（时间分块）、`MMH3UltimateUpscale` 等节点，结构和主工作流完全不同。
- 默认 `ResolutionSelector megapixels = 0.2`、`steps = 12`、`chunk_length = 153`、`temporal_overlap = 17`。
- 里面引用的素材（`椅子2.png`、`图片-流萤Q版三视图正脸图.jpeg` 等）与本任务无关，要替换。
- 未做任何验证，**仅作为低显存备选**。

---

## 4. 历史报错（用户提供的两份 Error Report）

### 4.1 报告 A：采样阶段 OOM

- Node ID 10，`SamplerCustomAdvanced`
- 启动参数：`--auto-launch --preview-method auto --use-sage-attention --cuda-malloc`
- 失败点：`comfy_kitchen/backends/eager/quantization.py int8_linear` → `chunk * chunk_scales` / `torch.cat`
- 关键日志：
  - TE：`loaded partially; 13489.67 MB usable, 13250.07 MB loaded, 1709.14 MB offloaded`
  - VAE：`loaded completely; 2665.86 MB`
  - 扩散：`loaded partially; 7873.36 MB usable, 7171.59 MB loaded, 12824.56 MB offloaded`
  - 显存汇总：Allocated 14528 MiB / Peak 15140 MiB
- 结论：权重把显存吃满，`int8_linear` 需要临时 buffer 时 OOM。

### 4.2 报告 B：文本编码阶段 OOM（`--highvram` 导致）

- Node ID 185，`MiniMaxH3IntegrationGH`
- 启动参数：`--auto-launch --preview-method auto --highvram --disable-cuda-malloc --cpu-vae --fast --disable-smart-memory --reserve-vram 1`
- 失败点：`comfy/text_encoders/qwen3vl.py preprocess_embed` → `qwen35.py: torch.cat(attn_outputs)`，只申请 20 MB
- 关键日志：
  - `Requested to load MiniMaxH3TEModel_` → `loaded completely; 14960.20 MB loaded, full load: True`
  - `GPU 0 ... 0 bytes is free. Of the allocated memory 14.71 GiB`
- 结论：`--highvram` 强制 15 GB 文本编码器常驻显存，视觉塔连 20 MB 都申请不到。**`--highvram` 必须去掉**，且与 `--disable-smart-memory` 语义冲突。

---

## 5. 本次接管做了什么（时间线）

### 5.1 启动方式（命令行，不经启动器）

第一次（对应 run1）：

```powershell
$env:PYTORCH_CUDA_ALLOC_CONF='expandable_segments:True'
D:\ComfyUI-aki-v1.5\python\python.exe -u D:\ComfyUI-aki-v1.5\main.py `
  --disable-cuda-malloc --cpu-vae --disable-smart-memory --reserve-vram 1 `
  --lowvram --use-sage-attention --preview-method none *> "$env:TEMP\comfy_run.log"
```

第二次（对应 run2，当前进程 PID 5452）：

```powershell
$env:TRITON_CACHE_DIR="$env:TEMP\triton_cache"
D:\ComfyUI-aki-v1.5\python\python.exe -u D:\ComfyUI-aki-v1.5\main.py `
  --disable-cuda-malloc --cpu-vae --disable-smart-memory --reserve-vram 3 `
  --lowvram --use-sage-attention --preview-method none *> "$env:TEMP\comfy_run2.log"
```

说明：

- `--lowvram` 在 DynamicVRAM 不可用时生效：**文本编码器放 CPU**，扩散模型按显存部分加载。
- `--cpu-vae`：VAE 放 CPU（省 3 GB 显存，但解码慢）。
- `--reserve-vram 3`：给激活值留约 3 GB（run1 是 1 GB）。
- `pytorch` 的 expandable_segments 在 Windows 无效，已从 run2 去掉。
- run2 加了 `TRITON_CACHE_DIR`，**修好了 SageAttention 的 Triton 缓存权限错误**（详见 5.3）。

### 5.2 UI 工作流 → API 提交

ComfyUI 命令行模式不能直接跑 UI 格式的 workflow，所以写了一个转换脚本：

- 脚本：`C:\Users\j\AppData\Local\Temp\post_api2.py`
- 生成的 API prompt：`C:\Users\j\AppData\Local\Temp\minimax_api.json`
- 转换内容：
  - 解析 `nodes` / `links`，把 KJNodes 的 `SetNode`/`GetNode` 虚拟连接还原成真实来源（`minimax`、`V-image_1`、`audio1`、`V-image_2`、`放大倍数`）。
  - 过滤前端专用节点（Note / Label / MarkdownNote / 忽略多组孤海 / Fast Bypasser 等）。
  - 用 `/object_info` 的 schema 过滤 UI 专用 widget（`control_after_generate`、`videopreview` 等）。
  - 处理 V3 动态输入 `GoohaiMinimaxH3LatentUpscalerGH`：必须同时提交 `mode` 和 `mode.scale` 两个扁平 key，否则执行到 `mode["scale"]` 会 KeyError。
  - 最终生成 23 个节点。
- **本次没有修改用户的 workflow 文件**，只改了提交给 API 的参数。

提交时的覆盖值：

| 节点 | 参数 | 原值 | 提交值 |
|---|---|---|---|
| 185 | `megapixels` | 0.4 | **0.2**（节点允许的最小值） |
| 185 | `duration_seconds` | 5 | **3**（第 3 次改为 **2**） |
| 244 | `force_unload` | false | **true** |
| 210 | `tile_overlap` | 128 | **64** |

### 5.3 run1（reserve 1）结果：采样第 0 步 OOM

日志：`C:\Users\j\AppData\Local\Temp\comfy_run.log`

- TE：CPU，`14960.20 MB`，`load device: cpu`
- VAE：CPU，`3024.04 MB`
- 扩散：`loaded partially; 13062.79 MB usable, 12430.75 MB loaded, 7565.40 MB offloaded, 918.83 MB buffer reserved`
- **SageAttention 失败**：
  ```
  Error running sage attention: [WinError 5] 拒绝访问。:
  '\\?\C:\Users\j\.triton\cache\57FLVTEWKQBRFGPN6T365CVZ247GFU76SCLV53DTIDZFLYTFDSFA'
  using pytorch attention instead.
  ```
  连续两次，回退到 pytorch attention（显存占用更高）。
- 采样第 0 步 OOM：
  ```
  CUDA out of memory. Tried to allocate 498.00 MiB.
  GPU 0 total 15.99 GiB, 0 bytes free.
  Of the allocated memory 14.97 GiB is allocated by PyTorch.
  ```
- `Prompt executed in 251.70 seconds`

### 5.4 run2 第一次提交：被外部中断

- 启动参数见 5.1，`duration=2`
- 日志：`comfy_run2.log`
- 结果：`Global interrupt (no prompt_id specified)` → `Processing interrupted`，`Prompt executed in 108.89 seconds`
- 用户确认：**是自己在 UI 上点错了**（点到取消/中断）。

### 5.5 run2 第二次提交：采样第 0 步被中断

- 扩散：`loaded partially; 11219.80 MB usable, 10665.44 MB loaded, 9330.71 MB offloaded, 918.83 MB buffer reserved`
- 已进入采样：`0/8 [01:53]`
- 再次 `Global interrupt (no prompt_id specified)` → `Prompt executed in 311.18 seconds`
- **这次没有 OOM**，但没跑完。SageAttention 没再报 Triton 错误（`TRITON_CACHE_DIR` 修复生效）。
- 中断来源：HTTP `POST /interrupt`（不带 prompt_id）。极可能是另一个打开的 ComfyUI 页面点的“取消”，或有客户端在调接口。

### 5.6 run2 第三次提交（同一进程）：显存被前一次占着

- TE 输出命中缓存，跳过了文本编码（很快进入加载扩散）。
- 扩散：`loaded partially; 8706.55 MB usable, 8127.80 MB loaded, 11868.35 MB offloaded, 918.83 MB buffer reserved`
- 原因：上一次中断后 PyTorch 缓存没有完全释放，可用显存从 11219 MB 掉到 8706 MB。
- 当前状态：`0/8 [00:00]`，GPU `16006 MiB used / 56 MiB free`，**基本必然再次 OOM**。
- 用户反馈：“还是爆”。

---

## 6. 当前状态（交接时）

- ComfyUI 进程：`python.exe` PID **5452**，监听 `127.0.0.1:8188`，参数：
  ```
  --disable-cuda-malloc --cpu-vae --disable-smart-memory --reserve-vram 3 --lowvram --use-sage-attention --preview-method none
  ```
- 最后一个 prompt：`740c7f0a-115e-46cf-ba04-405d5201e718`，卡在采样 0/8，显存仅剩 56 MB。
- GPU：约 16 GB 已占用（含上一次中断遗留的 PyTorch 缓存）。
- 输出目录 `d:\ComfyUI-aki-v1.5\output\MiniMaxH3`：**空，没有任何视频**。
- `comfy_run2.log` 里没有出现新的 OOM 堆栈（因为还卡在第 0 步），但用户已看到爆显存。

> 建议新对话接手时：**先杀掉 PID 5452，确认 `nvidia-smi` 回到 1～2 GB，再重新干净启动**。不要复用这个进程。

---

## 7. 根因分析

1. **模型组合本身超过 16 GB**：
   - 扩散 19.53 GB + 文本编码器 14.61 GB + VAE 3.2 GB ≈ 37 GB。
   - 即使 `--lowvram` 把 TE/VAE 放 CPU，扩散模型仍有 7.5～12 GB 需要实时换入换出。
   - ComfyUI 的 `int8_linear`（comfy_kitchen eager 后端）会为每个 chunk 申请几百 MB 的临时 buffer；16 GB 卡在权重占满后拿不出这 0.5 GB。
2. **教程能跑是因为跑在 RunningHub 云端**：
   - 工作流里的成品预览视频链接是 `rh-images.xiaoyaoyou.com` / `/data/ComfyUI/personal/...`。
   - 作者说的“低显存也能玩”指的是**二采分块采样**，不是首采。
3. **`--highvram` 是第二次报错的直接原因**：把 15 GB TE 全塞进显存。
4. **SageAttention 之前没生效**：Triton 缓存目录 `C:\Users\j\.triton\cache` 权限被拒（WinError 5），回退到 pytorch attention，峰值显存更高。run2 用 `TRITON_CACHE_DIR=%TEMP%\triton_cache` 已修复，但还没在“干净进程 + 不被打断”的条件下跑过完整 8 步。
5. **中断会留下显存缓存**：legacy ModelPatcher + `--disable-smart-memory` 在 `POST /interrupt` 后没有把 PyTorch 缓存完全释放，导致下一次提交的可用显存更低（11219 → 8706 MB）。
6. **32 GB 内存 + CPU 上的 15 GB TE + 3 GB VAE + 模型 offload**：RAM 压力也很大，靠 62 GB 页面文件撑着，速度慢。

---

## 8. 已排除 / 不要做的事

- ❌ `--highvram`、`--gpu-only`：会把模型常驻显存，16 GB 必爆。
- ❌ `--cuda-malloc` + `expandable_segments`：Windows 不支持 expandable_segments。
- ❌ 用 24.55 GB 的 `qwen3vl_32b_..._int8_convrot` 文本编码器。
- ❌ 在 Agent 跑任务时打开 ComfyUI 页面点“取消/中断”：会触发 `Global interrupt`。
- ❌ 只调 `cfg`：这套是 `BasicGuider`，本来就没有 CFG 双批。
- ❌ 调步数：只影响时间，不影响峰值显存。
- ⚠️ 二采 `scale = 2` 在 0.4 MP 首采下会到 1.6 MP；即使首采过了，二采也很可能爆。

---

## 9. 建议的下一步（按优先级）

### 方案 1（不改模型，最接近成功，尚未真正验证）

在**干净进程**里，保持 run2 的参数，用**独立端口**避免被 UI 中断：

```powershell
# 先杀掉旧进程，确认显存回到 1~2 GB
Get-Process python | Where-Object {$_.Path -like 'D:\ComfyUI-aki-v1.5\*'} | Stop-Process -Force

$env:TRITON_CACHE_DIR="$env:TEMP\triton_cache"
D:\ComfyUI-aki-v1.5\python\python.exe -u D:\ComfyUI-aki-v1.5\main.py `
  --port 8190 --disable-cuda-malloc --cpu-vae --disable-smart-memory `
  --reserve-vram 3 --lowvram --use-sage-attention --preview-method none
```

- 用 8190 端口，**不要打开这个端口的网页**，避免 `/interrupt`。
- 提交同一份 API prompt（`post_api2.py`，`megapixels=0.2`、`duration=2`）。
- 干净进程的可用显存应回到 ~11219 MB，SageAttention 已能工作。
- 观察：第 0 步是否能过。之前两次都在第 0 步被打断，**从未真正验证过能否跑完一步**。
- 如果 8 步能跑完，再逐步把 `duration` 提到 3、5，`megapixels` 提到 0.3。

### 方案 2（最可靠）：换 GGUF Q4_K

- 把节点 78 `加载扩散模型` 换成 `UnetLoaderGGUF`，选 `minimax_h3_fl2va_pruned-Q4_K.gguf`（10.64 GB）。
- 这是 **fl2va**（首尾帧），正好匹配当前任务；以后要玩参考图 ref2va 才需要大模型。
- ComfyUI-GGUF 已安装，虚拟环境里可用。
- 10.6 GB 权重 + 2～3 GB 激活，16 GB 卡可以基本全量加载，速度和稳定性都会好很多。
- 若仍紧张，换 `Q3_K`（8.16 GB）。
- 注意：改的是 API prompt 里节点 78 的 `class_type`/`inputs`，**不要动用户的 UI 工作流文件**，除非用户同意。

### 方案 3：`--novram`

- 极端卸载，能塞进 16 GB，但速度会非常慢（每层都换入换出）。只作为最后手段。

### 方案 4：升级 PyTorch 到 ≥2.8（可选，风险高）

- 当前 2.7 导致 DynamicVRAM 不可用；升级后可能获得更好的动态卸载。
- 但秋叶整合包 + 大量自定义节点，升级 PyTorch 风险较大，需先备份环境。

### 方案 5：改用 `MiniMax_H3_FL2V_二采_低显存.json`

- 原生节点 + 时间分块 + 0.2 MP，理论上更省显存。
- 需要替换里面的素材和提示词，且未验证；作为备选。

---

## 10. 复现命令 / 转换脚本

### 10.1 启动

```powershell
$env:TRITON_CACHE_DIR="$env:TEMP\triton_cache"
& D:\ComfyUI-aki-v1.5\python\python.exe -u D:\ComfyUI-aki-v1.5\main.py `
  --port 8190 --disable-cuda-malloc --cpu-vae --disable-smart-memory `
  --reserve-vram 3 --lowvram --use-sage-attention --preview-method none
```

等待日志出现 `To see the GUI go to` 或 `/system_stats` 返回 200（约 6～7 分钟）。

### 10.2 提交脚本（核心逻辑）

脚本文件：`C:\Users\j\AppData\Local\Temp\post_api2.py`（如丢失，可按下面逻辑重写）

```python
import json, urllib.request, uuid
WF = r"d:\ComfyUI-aki-v1.5\user\default\workflows\首尾帧 minimax.json"
API = "http://127.0.0.1:8190"
wf = json.load(open(WF, encoding="utf-8"))
oi = json.load(urllib.request.urlopen(API + "/object_info", timeout=120))
nodes = {n["id"]: n for n in wf["nodes"]}
links = {l[0]: (l[1], l[2]) for l in wf["links"]}
sets = {n["widgets_values_named"]["Constant"]: n for n in wf["nodes"] if n["type"] == "SetNode"}

def resolve(lid):
    o, s = links[lid]
    on = nodes[o]
    if on["type"] == "GetNode":
        name = on["widgets_values_named"]["Constant"]
        return resolve(sets[name]["inputs"][0]["link"])
    return str(o), s

skip = {"SetNode", "GetNode", "MarkdownNote", "Note", "Label (rgthree)",
        "孤海注释", "忽略多组孤海", "Fast Groups Bypasser (rgthree)",
        "Fast Bypasser (rgthree)"}
ov = {185: {"megapixels": 0.2, "duration_seconds": 2},
      244: {"force_unload": True},
      210: {"tile_overlap": 64}}

api = {}
for n in wf["nodes"]:
    t = n["type"]
    if t in skip or n.get("mode", 0) != 0 or t not in oi:
        continue
    sch = oi[t]["input"]
    names = list(sch.get("required", {}).keys()) + list(sch.get("optional", {}).keys())
    named = n.get("widgets_values_named") or {}
    linked = {i["name"]: resolve(i["link"]) for i in (n.get("inputs") or []) if i.get("link") is not None}
    inp = {}
    for name in names:
        if name in linked:
            inp[name] = list(linked[name])
        elif name in named:
            inp[name] = named[name]
    # 动态子输入（如 mode.scale）不在 schema 顶层，必须补上
    for name, val in linked.items():
        if name not in inp:
            inp[name] = list(val)
    for name, val in named.items():
        if name not in inp and "." in name:
            inp[name] = val
    for k, v in ov.get(n["id"], {}).items():
        inp[k] = v
    api[str(n["id"])] = {"class_type": t, "inputs": inp, "_meta": {"title": n.get("title") or t}}

body = json.dumps({"prompt": api, "client_id": str(uuid.uuid4())}).encode()
req = urllib.request.Request(API + "/prompt", data=body, headers={"Content-Type": "application/json"})
print(urllib.request.urlopen(req, timeout=60).read().decode())
```

### 10.3 监控

- 服务端日志：
  - run1：`C:\Users\j\AppData\Local\Temp\comfy_run.log`
  - run2：`C:\Users\j\AppData\Local\Temp\comfy_run2.log`
- 任务状态：`GET http://127.0.0.1:8190/history/<prompt_id>`
- 显存：`nvidia-smi --query-gpu=memory.used,memory.free --format=csv,noheader`
- 输出：`d:\ComfyUI-aki-v1.5\output\MiniMaxH3`

---

## 11. 关键事实速查

- 一采必须至少能完成 1 步；目前记录里**没有任何一次完整跑完 1 步**（两次都是被 `/interrupt` 打断）。
- 干净进程 + reserve 3 的最佳显存账：`usable 11219 MB`，模型 `10665 MB`，offload `9330 MB`，buffer `918 MB`。
- reserve 1 的账：`usable 13062 MB`，模型 `12430 MB`，offload `7565 MB`，但第 0 步申请 498 MB 时 OOM。
- 中断后不重启的账：`usable 8706 MB`（更差，别复用进程）。
- CPU 文本编码一次约 3～5 分钟；中断后如果 TE 节点已完成，重提交会命中缓存、跳过编码。
- 单步耗时在第 0 步约 2 分钟（在 9～12 GB offload 的情况下），8 步预计 ≥15 分钟。
- 桌面程序占用 1～2.6 GB 显存；关掉浏览器/壁纸/录屏可多出 1～2 GB。

---

## 12. 需要用户确认的问题

1. 是否允许换 `minimax_h3_fl2va_pruned-Q4_K.gguf`（10.64 GB）？这是最稳的方案，但与你最初“先不改模型”的要求冲突。
2. 首采最终要多少分辨率/时长？（0.2 MP / 2 s 只是测试值；原工作流是 0.4 MP / 5 s）
3. 二采是否必须出？（0.4 MP ×2 = 1.6 MP，16 GB 很难；可以只出一采）
4. 是否接受 CPU 编码/解码带来的速度（每次 5～15 分钟以上）？
