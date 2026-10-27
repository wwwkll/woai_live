# MuseTalk 对口型本地接口（Lipsync Service）

把「MuseTalk 对口型 + GFPGAN 人脸修复」封装成本地 HTTP 服务：**入参 = 视频 + 音频，出参 = 渲染后的视频**。

- 代码：`C:\models\live-services\musetalk\lipsync_service.py`
- 启动环境：`C:\models\live-services\musetalk\env`
- 默认地址：`http://127.0.0.1:8770`
- 交互式文档（FastAPI 自动生成）：`http://127.0.0.1:8770/docs`

> **与 TTS 的关系**：本服务只负责「视频 + 音频 → 视频」，TTS 是另一个独立服务（默认 `:8771`）。
> 常规流程是两步：① TTS 生成 wav → ② 在编排平台编辑音频后，调用本服务 `/v1/jobs`。
> 另提供可选的 `POST /v1/pipeline`（文本 + 视频 → 视频），仅用于快速联调，**不替代**上面的两步流程。

---

## 1 快速开始

### 1.1 启动

两个模型共用一张 16GB 显卡时，先启动**独立显存管理器**（`:8772`），再启动本服务：

```powershell
# 1) 显存管理器
C:\models\live-services\tts\env\Scripts\python.exe C:\models\live-services\gpu_manager.py ^
  --client tts=http://127.0.0.1:8771 ^
  --client musetalk=http://127.0.0.1:8770

# 2) MuseTalk（默认懒加载）
C:\models\live-services\musetalk\env\Scripts\python.exe -u C:\models\live-services\musetalk\lipsync_service.py ^
  --host 127.0.0.1 --port 8770
```

启动日志示例：

```
[service] lazy mode · 模型将在首次任务时加载到显存
[service] http://127.0.0.1:8770  docs: http://127.0.0.1:8770/docs
```

- **懒加载**：启动不占显存，首次任务时加载（约 9–12 秒）。
- 任务执行前会向显存管理器申请 GPU；如果 TTS 正空闲持有，TTS 会被自动挪到 CPU，本服务随后加载。
- 被 TTS 抢占时**默认直接释放权重**，下次任务重载约 9–12 秒；启动加 `--offload-to-cpu` 才会保留 CPU 副本（32GB 内存下不推荐）。
- 单独调试可传 `--preload` 启动即加载；`--gpu-manager ""` 可禁用管理器。

> 日常启停建议用控制台：双击 `C:\models\live-services\start_control_panel.bat` → http://127.0.0.1:8773。
> 32GB 内存下用“切到视频”独占切换（会先停掉 TTS），避免两个模型争内存；
> 日志在 `C:\models\live-services\logs\musetalk.log`。

> 显存管理器把两个服务串行化：同一时刻只有一个模型在 GPU 上，调用顺序任意。
> MuseTalk 旧实现稳态渲染（12fps + GFPGAN逐输出帧）实测 **11.3fps**；2026-10-27 改为按生成帧复用GFPGAN，新吞吐待复测。
> 模型刚重载后的第一个任务会略慢（约 6–7fps），属于 CUDA/掩码缓存冷启动。

> WebRTC 预览依赖 `aiortc` + `av`（已安装在 `C:\models\live-services\musetalk\env`）：
> `pip install aiortc`。未安装时服务仍可启动，仅 `/webrtc` 返回 501。

### 1.2 最简调用（本机路径）

```powershell
# 1) 提交任务
curl -X POST http://127.0.0.1:8770/v1/jobs `
  -H "Content-Type: application/json" `
  -d '{"video_path":"C:\\videos\\face.mp4","audio_path":"C:\\audio\\speech.wav"}'
# -> 202 {"job_id":"a1b2c3","status":"queued","status_url":"/v1/jobs/a1b2c3",...}

# 2) 轮询状态
curl http://127.0.0.1:8770/v1/jobs/a1b2c3
# -> {"status":"running","progress":37.5,...}  ->  {"status":"succeeded",...}

# 3) 下载结果
curl -o out.mp4 http://127.0.0.1:8770/v1/jobs/a1b2c3/result
```

### 1.3 上传文件调用（跨机器/跨项目更通用）

```bash
curl -X POST http://127.0.0.1:8770/v1/jobs/upload \
  -F "video=@face.mp4" \
  -F "audio=@speech.wav" \
  -F 'options={"gfpgan":true,"gfpgan_strength":0.5}'
```

> `options` 必须是 **无 BOM 的 UTF-8 JSON**。PowerShell 的 `Set-Content -Encoding utf8` 会写 BOM，导致解析失败，可用 `[System.IO.File]::WriteAllText(...)`。

### 1.4 网页演示

浏览器打开 **`http://127.0.0.1:8770/`** 即可使用内置演示页（无需额外依赖）：

- 支持两种入参：**服务器本地路径**（默认已填好示例文件）或**上传文件**
- 勾选「流式预览」后，页面用 **WebRTC** 边渲染边播，浏览器原生保证音画同步，并实时显示：渲染进度 / 服务端已写入字节 / 预览帧率
- 渲染慢于 25fps 时服务端按实测吞吐降速推流（音轨用 `atempo` 同步拉伸），预览是慢动作但不会卡顿或错位
- 预览结束（渲染完成）后不自动跳回开头，点「回看成品（含音轨）」以 1x 全分辨率重看
- 页面源码：`C:\models\live-services\musetalk\static\index.html`

### 1.5 预缓存视频素材（可选，加速后续任务）

同一个视频素材反复出片时，可先单独缓存「帧 / bbox / VAE latent」，**不做口型推理**。之后提交任务会自动命中，跳过约 45–60 秒的提特征阶段。

```bash
# 本机路径
curl -X POST http://127.0.0.1:8770/v1/avatars/prepare \
  -H "Content-Type: application/json" \
  -d '{"video_path":"C:\\videos\\face.mp4"}'

# 或 multipart 上传（临时文件用完即删）
curl -X POST http://127.0.0.1:8770/v1/avatars/upload -F "video=@face.mp4"
```

```json
{"ok":true,"key":"76175dc960d27b1b","cached":false,"seconds":58.57,
 "frames":120,"latents":120,"fps":25.0,
 "dir":"C:\\models\\live-services\\musetalk\\service_data\\avatars\\76175dc960d27b1b"}
```

- `cached: true` 表示之前已缓存过，本次**未加载模型、未占显存**，通常 100–200ms 返回。
- `cached: false` 表示本次真的做了提取，需要申请 GPU 并加载模型。
- 缓存 key = 视频内容 SHA1 + 版本 + `extra_margin` + VAE 类型，**文件改名/换路径/重新上传都能命中**；同一内容只算一次。key 不包含 `speed`，同一素材的不同速度共用缓存。
- 没有预缓存也可以照常提交任务（首次会现场提取，行为与之前一致）。

---

## 2 接口契约

### 2.1 接口一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 内置网页演示（WebRTC 流式预览） |
| GET | `/health` | 健康检查（模型/队列/缓存状态） |
| GET | `/v1/capabilities` | 能力描述 + options JSON Schema（便于客户端自描述） |
| POST | `/v1/jobs` | 提交任务（入参为**本机绝对路径**） |
| POST | `/v1/jobs/batch` | 批量提交（同一 FIFO 队列，整批校验通过后入队） |
| POST | `/v1/jobs/upload` | 提交任务（**multipart 上传**视频+音频） |
| GET | `/v1/jobs` | 列出最近任务（`?limit=20`） |
| GET | `/v1/jobs/{id}` | 查询任务状态 / 进度 / 结果地址 |
| POST | `/v1/jobs/{id}/cancel` | 取消未完成的任务 |
| GET | `/v1/jobs/{id}/result` | 下载成品视频（`video/mp4`） |
| GET | `/v1/jobs/{id}/stream` | **流式读取**（fMP4，仅视频轨，非浏览器客户端用） |
| GET | `/v1/jobs/{id}/audio` | 流式预览伴随音轨（原始音频，供 `/stream` 客户端对齐） |
| POST | `/v1/jobs/{id}/webrtc` | **WebRTC 预览信令**：提交 offer，返回 answer（音画原生同步） |
| POST | `/v1/avatars/prepare` | **预缓存视频素材**（本机绝对路径），只提取帧/bbox/latent，不出口型 |
| POST | `/v1/avatars/upload` | **预缓存视频素材**（multipart 上传） |
| GET | `/v1/avatars` | 列出已缓存素材（key / 缓存时间 / 帧数） |

### 2.2 POST /v1/jobs

请求体（`extra="forbid"`，未知字段直接 422）：

```json
{
  "video_path": "C:\\videos\\face.mp4",
  "audio_path": "C:\\audio\\speech.wav",
  "options": {
    "gfpgan": true,
    "gfpgan_strength": 0.5,
    "gfpgan_margin": 1.6,
    "crf": 12,
    "preset": "medium",
    "batch_size": 8,
    "render_fps": 25,
    "parsing_mode": "jaw",
    "stream": false,
    "speed": 1.0,
    "result_name": null
  }
}
```

响应 `202 Accepted`，同时带 `Location` 和 `Retry-After` 头：

```json
{
  "job_id": "a1b2c3d4e5f6",
  "status": "queued",
  "progress": 0.0,
  "message": "queued",
  "created_at": 1792206830.39,
  "started_at": null,
  "finished_at": null,
  "elapsed_s": 0.0,
  "error": null,
  "metrics": null,
  "result_url": null,
  "stream_url": "/v1/jobs/a1b2c3d4e5f6/stream",
  "audio_url": "/v1/jobs/a1b2c3d4e5f6/audio",
  "webrtc_url": "/v1/jobs/a1b2c3d4e5f6/webrtc",
  "status_url": "/v1/jobs/a1b2c3d4e5f6"
}
```

### 2.3 options 字段

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `gfpgan` | bool | `true` | 是否做 GFPGAN 人脸修复 |
| `gfpgan_strength` | float 0~1 | `0.5` | 修复强度；越大越锐、越容易失真 |
| `gfpgan_margin` | float 1~4 | `1.6` | 人脸裁剪框相对 bbox 的倍数 |
| `crf` | int 0~51 | `12` | x264 质量，越小越清晰、文件越大 |
| `preset` | enum | `medium` | x264 preset（ultrafast…veryslow） |
| `batch_size` | int 1~32 | `8` | UNet 批大小 |
| `render_fps` | enum | `25` | `25` 或 `12`。12 = 每两帧才跑一次 UNet；GFPGAN 对每个生成帧只执行一次，并复用到同组的第二个输出帧。输出仍是 25fps（身体画面 25fps，嘴型 12.5Hz） |
| `parsing_mode` | enum | `jaw` | 融合掩码模式：`jaw` / `mouth` / `raw` |
| `stream` | bool | `false` | 开启流式预览：WebRTC（`/webrtc`）+ fMP4 降级（`/stream` + `/audio`） |
| `speed` | float 0.5~2.0 | `1.0` | 源帧/姿态相对音频的推进倍率。只改变每个输出帧取用的源帧，不改变音频时长、输出帧率与帧数 |
| `result_name` | string? | `null` | 输出文件名（不含路径） |

#### speed 渲染语义（v1.1.0 起）

- 输出时长 = 音频时长，输出帧率 = 素材自身 fps（平台代理固定 25fps）；`speed` 不影响两者。
- 对输出帧 `n`，源帧绝对位置为 `floor(n * speed)`；超出素材长度后沿用原有的 forward/reverse（正放→倒放）循环。
- **latent / bbox / 原图裁剪使用同一个源帧索引**，脸和身体不会来自不同帧。
- `render_fps=12` 时 UNet 仍每 2 个输出帧执行一次，输出仍为 25fps；姿态按输出帧 × `speed` 推进，`step` 不变。GFPGAN 也只在每个生成帧执行一次，第二步复用修复后的脸裁片。
- `stream=true` 时 fMP4 仍为 25fps，帧数与时间戳不变，仅取用的源帧不同。
- 不传 `speed` 等价 `1.0`，与旧版本行为一致；非法类型/越界返回 422。
- `speed` **不参与**素材缓存 key，同一源视频的 0.9/1.0/1.1 共用同一份 `avatar.pkl`。

### 2.4 GET /v1/jobs/{id}

```json
{
  "job_id": "a1b2c3d4e5f6",
  "status": "succeeded",
  "progress": 100.0,
  "message": "done",
  "started_at": 1792206830.39,
  "finished_at": 1792206883.71,
  "elapsed_s": 53.3,
  "error": null,
  "metrics": {
    "frames": 88,
    "elapsed": 9.07,
    "fps": 9.7,
    "unet_s": 4.14,
    "post_s": 8.68,
    "width": 720,
    "height": 960,
    "fps_video": 25.0,
    "render_fps": 12,
    "speed": 1.0,
    "source_loops": 0,
    "gen_frames": 44,
    "frame_cache": true,
    "queue_wait_s": 3.21,
    "dispatch_gap_s": 0.012,
    "setup_s": 0.004,
    "avatar_load_s": 0.001,
    "prefetch_hit": true,
    "gpu_lease_wait_s": 0.0
  },
  "result_url": "/v1/jobs/a1b2c3d4e5f6/result",
  "stream_url": "/v1/jobs/a1b2c3d4e5f6/stream",
  "audio_url": "/v1/jobs/a1b2c3d4e5f6/audio",
  "webrtc_url": "/v1/jobs/a1b2c3d4e5f6/webrtc"
}
```

**状态机**：`queued → running → succeeded | failed | cancelled`

- `elapsed_s` = 任务总耗时（含素材准备）
- `metrics.elapsed` = 纯渲染耗时；`metrics.fps` = 渲染吞吐
- `metrics.unet_s` / `post_s` = UNet 段 / 后处理段（融合+GFPGAN+编码）累计耗时
- `metrics.speed` = 本次实际使用的速度倍率；`metrics.source_loops` = 源素材 forward/reverse 循环次数（0 表示音频未超出素材覆盖范围）
- `metrics.queue_wait_s` = 从入队到开始渲染的等待时间（提前提交的 Job 会包含前序 Job 的渲染时间）
- `metrics.dispatch_gap_s` = 上一个 Job 结束到本 Job 开始的空档，用于衡量 Job 间开销
- `metrics.setup_s` = 工作目录 / 输出路径 / 输入复制耗时（入队后后台完成，可与前一个 Job 重叠）
- `metrics.avatar_load_s` = `avatar.pkl` 与帧清单加载耗时（命中预取时接近 0）
- `metrics.prefetch_hit` = 是否命中上一个 Job 渲染期间对下一 Job 的预取
- `metrics.gpu_lease_wait_s` = 本次等待 GPU 租约的时间（连续排队 Job 通常为 0）
- `metrics.render_fps` / `gen_frames` = 实际推理帧率与 UNet 生成帧数（12fps 时为输出帧数的一半）
- `metrics.gfpgan_frames` = 实际执行 GFPGAN 的帧数；12fps 下按生成帧执行，约为输出帧数的一半，无人脸帧不计
- `metrics.read_s` / `face_s` / `encode_s` = 后处理内部的源帧读取复制、脸部处理（嘴型缩放+蒙版+融合+GFPGAN）、写编码器累计耗时，用于定位数据搬运/编码瓶颈；三者与 `post_s` 同段统计，不能与 `unet_s` 相加当作总耗时
- `metrics.frame_cache` = 后处理是否使用 `frames.dat` raw 帧缓存（true 时不再逐帧解 PNG）

### 2.5.1 raw 帧缓存与实时编码（2026-10-18）

`prepare` 在提帧/关键点后把原始 BGR 帧写成 `service_data/avatars/<key>/frames.dat`，`avatar.pkl` 记录 `frames_raw`/`frames_shape`。后处理优先用 `numpy.memmap` 读取并在每帧复制后融合，不再对每个输出帧执行 `cv2.imread(PNG)`。旧缓存首次被 `/v1/jobs` 或 `/v1/avatars/prepare` 命中时，会从现有 PNG 构建一次 `frames.dat` 并回写 `avatar.pkl`；该构建只发生一次，不重复提帧/关键点/VAE。

本机同一101帧缓存素材、104帧音频、`render_fps=12`、关闭 GFPGAN 的 A/B：默认 `medium/crf12` 为13.41fps、`post_s=6.8s`；`veryfast/crf20` 为19.28fps、`post_s=3.27s`；加入 raw 帧缓存后 warm Job 为28.19fps、`post_s=1.15s`。因此平台直播流固定提交 `preset=veryfast、crf=20`（可由 `lip_sync.stream_preset/stream_crf` 覆盖），并把 raw 帧缓存作为默认后处理路径。

### 2.5.2 12fps 下 GFPGAN 按生成帧复用（2026-10-27）

`render_fps=12` 时 UNet 每 2 个输出帧生成一次嘴型，两个输出帧共用同一份嘴型 latent。原实现仍对两个输出帧分别执行 GFPGAN，导致后处理仍是完整 25fps 成本。现改为：同一生成帧只在第一个输出帧执行一次 GFPGAN，第二个输出帧复用第一次修复后的脸裁片；嘴型、bbox 和 GFPGAN 都使用该生成帧的源帧，身体底图仍取当前输出帧的源帧保持 25fps。复用时不按当前帧 bbox 缩放脸裁片，避免 12.5Hz 的缩放抖动；只有裁片尺寸不一致时才回退重新执行 GFPGAN。

第二个输出帧进一步直接复用第一帧最终融合好的脸块（含嘴型、蒙版和 GFPGAN 结果），只把它贴回当前身体底图，跳过第二次嘴型缩放、蒙版计算和融合。这样每对输出帧只做一次完整脸部处理，减少 CPU 数据搬运和内存带宽；身体底图仍逐帧更新。复用脸块固定在生成帧的裁片几何上，不随第二帧 bbox 缩放，避免抖动。

该改动只减少 GFPGAN 调用次数，不改变音频、输出帧率、帧数、`speed`、嘴型 latent 或素材缓存 key。画质预期优于直接关闭 GFPGAN；第二个输出帧的人脸增强来自同一生成帧，与 12fps 嘴型本身的一帧滞后一致。真实吞吐提升比例、边缘闪烁和目标机观感尚未实测，不能把旧表 `12fps+GFPGAN=6.71s` 当作修改后的结果。

### 2.5 视频素材预缓存

只做「提帧 → 关键点/bbox → VAE latent」，不跑 UNet，不产出视频。命中缓存后，后续 `/v1/jobs`、`/v1/jobs/upload`、`/v1/pipeline` 都会自动复用。

**POST /v1/avatars/prepare**（本机路径）

```json
{
  "video_path": "C:\\videos\\face.mp4"
}
```

**POST /v1/avatars/upload**（multipart）

| 字段 | 类型 | 说明 |
|---|---|---|
| `video` | file | 视频文件（mp4 / avi / mov / mkv） |

```bash
curl -X POST http://127.0.0.1:8770/v1/avatars/upload -F "video=@face.mp4"
```

**响应（两个接口一致）**

```json
{
  "ok": true,
  "key": "76175dc960d27b1b",
  "cached": false,
  "seconds": 58.57,
  "frames": 120,
  "latents": 120,
  "fps": 25.0,
  "dir": "C:\\models\\live-services\\musetalk\\service_data\\avatars\\76175dc960d27b1b"
}
```

| 字段 | 说明 |
|---|---|
| `key` | 素材缓存 key；后续可用它对照 `dir` 排查 |
| `cached` | `true` = 本次命中缓存，**没有加载模型、没有占显存**（通常 100–200ms）；`false` = 本次实际提取 |
| `seconds` | 本次请求耗时 |
| `frames` / `latents` | 提取到的帧数与 latent 数（无人脸帧不参与 latent） |
| `fps` | 源视频帧率 |

**缓存规则**

- key = `SHA1(视频内容) + 版本(v15) + extra_margin + vae_type`，与文件名、路径、上传方式无关；
- **key 不包含 `speed`**：同一源视频只准备一次，不同速度（如 0.9 / 1.0 / 1.1）的 job 共用同一份缓存；
- 内存 + 磁盘双级：服务重启后仍能命中 `service_data\avatars\<key>\avatar.pkl`；
- 未命中时会申请 GPU 租约并懒加载模型（与渲染任务共用 `render_lock`，不会并发写坏同一个缓存目录）；
- 只有渲染时会用到 GFPGAN；预缓存**不会**加载 GFPGAN 权重。

**GET /v1/avatars**

```json
{
  "count": 39,
  "items": [
    {"key": "1012b4fc35f79f88", "cached_at": 1792293207.8, "frames": 144}
  ]
}
```

只读目录，不加载权重；`frames` 为 `frames/` 下的文件数。

#### 2026-10-26 缓存代次与引用扩展

`GET /v1/capabilities` 顶层新增 `avatar_prepare_force`、`avatar_cache_inventory`、`avatar_cache_delete`，均为 true。

本机路径 prepare 请求示例：

```json
{"video_path":"C:\\videos\\face.mp4","force":true,"owner_id":"woai","reference_id":"asset:123:proxy:v2"}
```

`force` 只接受 JSON 布尔，默认 false；未知字段返回 422。`owner_id` 与 `reference_id` 必须同时提供或同时省略。引用登记幂等，一个 key 可以登记多个引用。调用方身份由现有服务 Bearer 鉴权控制，owner_id 是协作客户端命名空间，不是独立账号认证凭据。

成功响应保留旧字段，新增 `rebuilt`、`cache_generation`。同内容 force 保持 key，完整执行提帧、关键点/bbox、VAE 和 raw 帧构建，新代次发布成功后才返回 `cached=false, rebuilt=true`；普通命中返回原代次及 `cached=true, rebuilt=false`。旧格式无代次返回 null，不宣称已重建。

构建独立代次目录，校验帧/bbox/latent/raw 一致性，原子替换 current.json；失败保留旧成功代次。当前实现等待渲染完成再重建，GPU 租约及 render_lock 等待分别限制 120 秒（不限制模型实际计算时间）。旧代次在成功发布后回收，失败的磁盘删除及崩溃遗留由每 5 秒回收器重试，重启后继续。仅支持单服务进程/单 worker 独占 data_dir，不允许多个进程共用写入。

算法身份升级意味着旧算法 key 不再由普通请求自动复用；旧记录仍列入清单，归属未知，不自动删除。首次新算法请求会重新准备。原始 key 不包含 speed、文件名和路径。

`GET /v1/avatars` 返回完整列表，不分页，保留 count/items；`complete=true, next_cursor=null`，扫描与缓存写入串行。每项包含 source_sha1、parameters、cache_generation、created/cached 与 last_used 时间、size_bytes、retired_bytes、total_bytes、references、ownership、delete_pending、state。总占用包含全部代次及临时构建，`statistics_complete=false`、`runtime_references=null` 明确表示暂不提供精确运行引用计数；扫描会等待正在构建的请求。服务不加载模型。历史源摘要/参数未知时返回 null。

释放调用方精确引用并尝试删除：

```http
DELETE /v1/avatars/76175dc960d27b1b
Content-Type: application/json

{"cache_generation":"32位代次字符串","owner_id":"woai","reference_id":"asset:123:proxy:v2"}
```

返回 `ok,key,status,freed_bytes`。status 为 deleted、not_found、retained_shared、deferred_in_use、conflict 或 failed；冲突及失败为 ok=false。代次比较先于引用释放；释放最后一个引用后，渲染忙则持久化待删并由回收器重试，新 prepare 原子取消待删。磁盘失败不虚报 freed_bytes。unknown 归属始终保留，可通过 retained_shared 的 unknown_ownership 诊断。

不带归属的 prepare/upload 和现行 jobs 客户端持久保护为 unknown（包括入队时保护已存在缓存），因此不能被其他 owner 的删除请求回收。要实现平台使用 jobs 后也能自动释放全部业务引用，还需双方扩展 jobs 的 owner/reference 契约；本版不会猜测归属或自动认领历史缓存。本平台force透传、引用映射及安全释放已按源码对齐，详见[MuseTalk缓存交接](MuseTalk强制重建素材缓存需求.md)第6、7节；真实服务启动后仍需验收。

验证：test_avatar_cache.py 使用替身构建器，覆盖普通命中、强制代次、并发、失败保留、重载、共享、延迟及冲突；不代表真实 GPU 重建或吞吐验收。服务需重启后新接口才生效。

本平台核对补充：prepare响应不提供reference_registered或owner/reference回显，登记结果从完整清单的references确认；其格式为[[owner_id,reference_id],...]。capabilities不提供avatar_cache_references字段。删除冲突及失败当前均可返回HTTP 200，须检查ok/status，失败原因字段为reason。

### 2.6 错误码

| HTTP | 场景 |
|---|---|
| 400 | 路径不是绝对路径 / 文件不存在 / 视频解码失败 |
| 401 | 配置了 `LIPSYNC_API_KEY` 但未带 `Authorization: Bearer xxx` |
| 404 | job 不存在 |
| 409 | job 未成功却请求 `/result`，或任务失败后请求 `/stream`，或预览尚未就绪时请求 `/audio` / `/webrtc` |
| 501 | 请求 `/webrtc` 但未安装 `aiortc` |
| 503 | 预缓存时等待 GPU 租约超时（另一个模型长时间占用显卡） |
| 422 | options 校验失败（未知字段 / 越界 / 非法枚举） |

### 2.7 认证（可选）

```powershell
$env:LIPSYNC_API_KEY = "your-token"
```

之后所有请求需带 `Authorization: Bearer your-token`。

### 2.8 批量提交（v1.2.0 起）

平台按播放顺序一次提交多条 Job 时，用批量接口可让服务端提前看到后续队列并做预取。

```http
POST /v1/jobs/batch
Content-Type: application/json

{"jobs": [
  {"video_path": "C:\\videos\\face.mp4", "audio_path": "C:\\audio\\s1.wav", "options": {"render_fps": 12}},
  {"video_path": "C:\\videos\\face.mp4", "audio_path": "C:\\audio\\s2.wav", "options": {"render_fps": 12}}
]}
```

```json
{
  "count": 2,
  "job_ids": ["a1b2c3d4e5f6", "f6e5d4c3b2a1"],
  "jobs": [ { "job_id": "a1b2c3d4e5f6", "status": "queued", "...": "..." } ]
}
```

- `202 Accepted`，`job_ids` 按请求顺序返回；与单条 `/v1/jobs` 共用同一 FIFO 队列和单 worker。
- 先全量校验路径/options：任意一条不合法则整批拒绝（400/422），不会出现“部分入队”。
- 单批最多 64 条；单条 `/v1/jobs` 的请求/响应格式完全不变。

### 2.9 队列、GPU 租约与预取（v1.2.0 起）

调度行为（不改变 FIFO 与单 worker 语义）：

- **租约保持**：队列从空变为非空时获取一次 GPU 租约；连续执行排队 Job 期间不再逐 Job `release/acquire`。
- **空闲宽限**：队列为空后保留租约 `idle_grace` 秒（启动参数 `--idle-grace`，默认 3 秒）；仍无新 Job 才释放。
- **被抢占**：队列空且宽限期结束后先 `release`，显存管理器即可按现有规则抢占（调用本服务 `/v1/gpu/evict` 卸载模型）；下一个 Job 到达时重新 `acquire`，必要时冷启动。
- **入队即准备**：工作目录、输出路径、预览音轨、主音频拷贝在入队后由后台线程完成，不等 worker 取 Job；Job 结束后工作目录后台清理。
- **下一 Job 预取**：当前 Job 进入 UNet 阶段后，后台读取下一 Job 的 `avatar.pkl`（只加载已有缓存，不重新提特征）并完成输入预热；预取失败、取消或缓存未命中都不影响两个 Job 的正常流程。
- 预取只做素材缓存与输入预热，不额外触发显存搬运；latent 随 `avatar.pkl` 按现有加载路径一并载入。

`GET /health` 新增调度字段（原有字段保留）：

```json
{
  "queue_depth": 2,
  "running_job_id": "a1b2c3d4e5f6",
  "gpu_lease_held": true,
  "avatar_cache_entries": 12,
  "next_prefetched": true
}
```

| 字段 | 说明 |
|---|---|
| `queue_depth` | 等待执行的 Job 数（不含正在渲染） |
| `running_job_id` | 当前正在渲染的 Job，空闲为 `null` |
| `gpu_lease_held` | 服务端当前是否持有 GPU 租约（未配置显存管理器时恒为 `false`） |
| `avatar_cache_entries` | 内存中的素材缓存条数（兼容旧字段 `avatar_cache`） |
| `next_prefetched` | 队首 Job 是否已完成预取 |

---

## 3 流式预览：WebRTC（主）+ fMP4（备）

### 3.1 结论

浏览器预览走 **WebRTC**（服务端 aiortc 推流），音画同步交给 RTP 时间戳和抖动缓冲；`/stream` fMP4 + `/audio` 保留给 curl / VLC 等非浏览器客户端。

之前用 MSE 做过一版，能播但同步要自己维护，因此改成 WebRTC：

1. Chrome 不会渐进播放「chunked + 无 Content-Length」的 mp4，只能上 MSE；
2. MSE 要求单轨，音轨只能外挂 `<audio>` 手动对齐（漂移、暂停、seek 都要自己校正）；
3. 产出速度低于 25fps 时 MSE 会反复 stall，只能靠 `playbackRate` 降速。
   WebRTC 则是两条独立轨道 + 原生同步，服务端只需把「发送节奏」控制好。

### 3.2 实现方式

| 环节 | 做法 |
|---|---|
| 信令 | `POST /v1/jobs/{id}/webrtc`，请求 `{sdp, type}`，响应 answer SDP + `rate` |
| 视频轨 | 后处理完成的 BGR 帧进 `Queue(32)`，按 `0.04/rate` 秒节奏发送，PTS 同步递增；高度 >720 时降采样 |
| 音频轨 | ffmpeg `atempo` 按 `1/rate` 拉伸（保持音调）→ 16k 单声道 s16le，20ms/包发送 |
| 预览速率 | 前 16 帧实测吞吐 × 0.7 ÷ 25fps，钳制 [0.2, 1.0]；音视频共用同一时间轴 |
| 抗抖动 | 队列空时复用最后一帧占位（PTS 继续推进），时间轴不断 |
| 收尾 | 渲染结束 `-c:v copy -c:a aac` 封装成品 mp4，前端显示「回看成品」 |
| 降级 | 非浏览器客户端：`/stream`（fMP4，单视频轨）+ `/audio` 自行对齐 |

### 3.3 实测数据（720×960 / 88 帧 / 3.52 秒）

| 指标 | 实测 |
|---|---|
| 协商速率 | **0.29x**（目标 7.25fps） |
| 视频 | 88 帧解码，**0 丢帧 / 0 丢包**，jitter 11ms |
| 音频 | 12.27s（WebRTC 内部 48k），concealed 4739 samples ≈ **0.8%** |
| 音视频时长 | 均为 12.2s，时间轴一致 |
| 预览分辨率 | 540×720（软件 VP8；全尺寸 720×960 实测只有 5–7fps） |
| 首帧等待 | 冷启动约 11s（含 CUDA 预热），热启动约 2s |

浏览器侧日志（真实抓取）：

```
WebRTC 收到 video 轨道
WebRTC 收到 audio 轨道
WebRTC 协商完成 · 预览速率 0.29x
WebRTC 连接状态: connected
渲染完成 · 88 帧 · 6.71 fps · 用时 13.11s
```

### 3.4 播放端要求

- 浏览器需支持 **WebRTC**（Chrome / Edge / Firefox / Safari 均可），不再依赖 MSE / HLS。
- 预览是**慢动作**：渲染吞吐低于 25fps 时 `rate < 1`，音画严格同步；成品 mp4 始终是 1x 全分辨率。
- WebRTC 预览画面最高 720p（受软件 VP8 编码能力限制）；`/stream` 的 fMP4 按源分辨率编码且不含音轨，成片仍为原分辨率。
- 声音自动播放可能被浏览器拦截，页面会提示点击播放器 ▶。
- 非浏览器客户端用 `/stream` + `/audio`，需自行按时间轴对齐。

### 3.5 局限（必须知道）

- 当前仍是**输出侧**流式：入参一次性提交完整视频 + 完整音频。
- 真正的「音频边进、视频边出」需要 WebSocket / 分块上传，把音频按 0.5–1 秒切片喂入，属于第二阶段改造。
- 首帧等待 = 前 16 帧的吞吐测量（冷启动含 CUDA 预热，会更久）。
- 预览编码是 **CPU 软件 VP8**，会与渲染争 CPU；已用降采样 + 0.7 安全系数缓解。
- 要 1x 实时预览，GPU 吞吐必须 ≥25fps；当前 +GFPGAN 为 7–10fps，关掉 GFPGAN 也只有 12–20fps。

---

## 4 性能实测

测试条件：RTX 4070 Ti SUPER 16GB、720×960、88 帧（3.52 秒音频）、`crf=18 preset=medium`、服务独占 GPU。

| 配置 | 耗时 | 吞吐 | 相对实时 |
|---|---|---|---|
| `render_fps=25` + GFPGAN | 8.5–12 s | 7.2–10.4 fps | 0.30–0.42x |
| `render_fps=25`，关 GFPGAN | 4.3–7.3 s | 12–20.5 fps | 0.48–0.82x |
| `render_fps=12` + GFPGAN | **6.71 s** | **13.1 fps** | **0.52x** |
| `render_fps=12`，关 GFPGAN | **2.95 s** | **29.9 fps** | **1.19x（快于实时）** |

> 12fps 模式的实现：UNet 只跑 44 帧，生成结果写进两个连续输出帧；后处理仍逐帧读取原视频，
> 所以身体/背景是 25fps，只有嘴型按 12.5Hz 更新。
>
> 下表是 2026-10-27 前“GFPGAN逐输出帧执行”的旧数据；新版按生成帧复用GFPGAN（见2.5.2），
> 吞吐应高于下表，真实结果待复测。

### 4.1 结论

- **12fps + 关 GFPGAN 已经快于实时**（3.52 秒视频 2.95 秒渲染），适合直播/实时预览。
- **12fps + GFPGAN** 旧实现约 1.9 倍实时；新版复用GFPGAN后待复测，画质和速度的折中点。
- **25fps + GFPGAN** 在单张 16GB 卡上无法稳定 25fps；GFPGAN 单帧 32ms + UNet 45ms 是硬约束。
- 16GB 显存下，1.7B TTS + MuseTalk + GFPGAN + 其他桌面程序会超限；
  需要同时跑时用 0.6B TTS，或关闭 ComfyUI 等占显存的程序。

### 4.2 优化过的点（已生效）

| 优化 | 效果 |
|---|---|
| 预计算逐帧融合掩码（复用 MuseTalk 实时脚本思路） | 去掉每帧 BiSeNet 人脸解析，后处理 37→19 ms/帧 |
| numpy 原地混合替代 PIL `paste` | 同上，节省约 18 ms/帧 |
| `memoryview(frame)` 写管道，避免 `.tobytes()` 拷贝 | 小幅 |
| 帧直接管道进 ffmpeg（不落 PNG） | 显著 |
| GFPGAN 只构建 `GFPGANv1Clean` 网络，跳过检测/解析模型 | 启动 146s → **8.9s** |
| GFPGAN fp32（`fp16` 会输出纯色、`autocast` 更慢） | 质量正确 |
| 流水线：UNet 主线程 + 后处理 worker 线程 | 重叠 CPU/GPU |
| `render_fps=12`（每两帧渲染一次） | 耗时约减半，输出仍 25fps |

### 4.3 更快的方案（调研）

- **官方 realtime_inference**：V100 上 30+fps，但只算 256×256 人脸生成，不含 720p 融合/编码/GFPGAN。
- **OpenTalking / OmniRT**：RTX 3090 上 28.9fps @ 512×512，显存约 5GB；依赖它自己的推理运行时。
- **FlashHead（CyberVerse）**：1.3B 模型，RTX 4090 Lite 模式 96fps；但不是 MuseTalk，需要换模型和口型验收。
- **Ditto（蚂蚁）**：TensorRT + 10 步 DiT，实时可控；同样需要换模型。
- 若必须 **25fps + GFPGAN**，可行方向是 TensorRT/ONNX 化 UNet 与 GFPGAN，或换更轻的人脸修复网络。

---

## 5 设计说明（为什么这样设计）

### 5.1 为什么用异步 Job 而不是同步请求

渲染耗时远超普通 HTTP 请求的合理时长，业界（Runway / Replicate / Zvid / Azure Video 等）统一采用：

```
POST 提交 -> 202 + job_id (+ Location / Retry-After)
GET  /jobs/{id} 轮询 -> queued / running / succeeded / failed / cancelled + progress
GET  /jobs/{id}/result -> 取产物
```

好处：不会因请求超时导致「重复提交、重复计费/重复渲染」；可查询进度、可取消、可重试。

### 5.2 为什么单 worker 串行

只有一张 GPU。多任务并发只会互相抢占算力（实测 GFPGAN 与 UNet 并发时，两段耗时都显著上升），因此队列化 + 单 worker 是更稳的选择。需要更高吞吐时，横向加实例/加卡，而不是在同一卡上并发。

### 5.3 为什么入参支持两种形态

- **路径模式**：同机集成最简单，零拷贝；
- **上传模式**：跨机器/跨项目可用，不依赖共享文件系统。

### 5.4 通用性设计

| 设计 | 作用 |
|---|---|
| `GET /v1/capabilities` 返回 options 的 JSON Schema | 客户端可自动发现参数，不用硬编码 |
| `Pydantic` `extra="forbid"` | 拼错参数名直接 422，而不是静默忽略 |
| 输入先复制到 ASCII 工作目录 | **天然修复 Windows 下中文/空格路径导致 `cv2.imread` 失败的问题** |
| avatar 素材缓存（内存 + 磁盘 `avatar.pkl`） | 同一视频再次请求只做推理，跳过拆帧/关键点/VAE 编码（约 50 秒） |
| `POST /v1/avatars/*` 预缓存接口 | 可提前把视频素材缓存好，领任务时直接命中；命中不加载模型、不占显存 |
| `--api-key` / `LIPSYNC_API_KEY` | 可选鉴权，防止局域网误用 |
| 所有路径可配置（`--repo/--data-dir/--ffmpeg/--gfpgan-model/--unet/--whisper-dir`） | 换目录/换机器只需改启动参数 |
| Job 状态机 + 取消 + 错误信息带 ffmpeg 尾部日志 | 便于上层排障 |

### 5.5 目录与产物

```
C:\models\live-services\musetalk\
├── lipsync_service.py          # 服务本体
├── LIPSYNC_API.md              # 本文档
├── face_restore_fast.py        # 单独的脸部修复 CLI（复用同一套快链路）
├── make_variants.py            # 方案对比脚本
├── static\index.html           # 网页演示（WebRTC 流式预览）
├── service_data\
│   ├── avatars\<hash>\         # 素材缓存：frames/ + source.* + avatar.pkl + masks_<mode>/
│   ├── work\<job_id>\          # 单次任务临时文件（结束后删除）
│   └── outputs\<job_id>.mp4    # 带音轨成品
│       ├── <job_id>.fmp4       # 流式视频轨（stream=true 时）
│       ├── <job_id>.audio.*    # 流式预览音轨（stream=true 时，供 /audio）
│       └── <job_id>.preview_*.pcm  # WebRTC 用的变速音轨（rate 决定文件名）
└── weights\GFPGANv1.4.pth
```

---

## 6 已知限制

1. **吞吐**：旧实现MuseTalk+GFPGAN约10fps（见§4），2026-10-27起12fps按生成帧复用GFPGAN，新吞吐待复测；MuseTalk单独约20fps。
2. **必须在仓库根目录语义下运行**：MuseTalk 用相对路径加载 `./models/*`，服务启动时已自动 `chdir` 到 `--repo`。
3. **单卡串行**：同一时间只处理一个任务，其余排队。
4. **任务状态在内存**：服务重启后 Job 列表丢失（成品文件仍在 `outputs/`）。
5. **视频长度**：素材帧数与显存/内存相关；建议源视频 ≤ 30 秒。长视频请先裁剪。
6. **流式仅输出侧**：暂不支持「音频分块进、视频分块出」的全双工流式。
7. **中文文件名**：输入已通过 ASCII 工作目录规避；但 `result_name` 仍会落到 `outputs/`，建议用英文。

---

## 7 验收记录

| 项 | 结果 |
|---|---|
| 服务启动 | `models ready in 9–11s` |
| 路径模式提交 | 202 + job_id，成功产出 720×960 / 25fps / 88 帧 mp4 |
| 上传模式提交 | 成功，下载成品并用 `ffprobe` 校验 88 帧 |
| 音轨 | 成品含 `h264` + `aac`（24kHz 单声道），非静音 |
| 异步轮询 | `queued → running（progress 0→100）→ succeeded` |
| 结果下载 | HTTP 200，`video/mp4`，TTFB 10 ms |
| 流式（curl） | 44% 进度时落第一片 262KB，随后 524KB→786KB→1.0MB→1.5MB |
| 流式（浏览器 WebRTC） | 协商 0.29x；540×720 预览，88 帧解码，0 丢帧 / 0 丢包，jitter 11ms；音频 12.27s 与视频时长一致 |
| 流式音画同步 | WebRTC 原生同步：同一时间轴发送，音频 concealed 约 0.8%，无累积漂移 |
| 网页演示 | `http://127.0.0.1:8770/` 正常加载，两种入参均可用 |
| 参数校验 | 未知字段 / 越界 → 422 |
| 取消 | `POST /cancel` 后任务标记 `cancelled`，不再产出 |
| 预缓存（已缓存视频） | 138ms，`cached:true`，`model_state` 仍为 `unloaded`（未占显存） |
| 预缓存（新视频 120 帧） | 58.6s，`cached:false`；服务重启后提交任务日志出现 `avatar loaded from disk cache`，渲染段仅 9.58s |

---

## 8 附：Python 客户端示例

```python
import time, requests

BASE = "http://127.0.0.1:8770"

# 可选：先预缓存素材（重复调用会命中，秒回）
c = requests.post(f"{BASE}/v1/avatars/prepare",
                  json={"video_path": r"C:\videos\face.mp4"}, timeout=600).json()
print("cache", c["key"], "hit" if c["cached"] else "built", c["frames"], "frames")

r = requests.post(f"{BASE}/v1/jobs", json={
    "video_path": r"C:\videos\face.mp4",
    "audio_path": r"C:\audio\speech.wav",
    "options": {"gfpgan": True, "gfpgan_strength": 0.5},
}, timeout=30)
r.raise_for_status()
job = r.json()
print("job", job["job_id"])

while True:
    s = requests.get(f"{BASE}/v1/jobs/{job['job_id']}", timeout=10).json()
    print(s["status"], s["progress"])
    if s["status"] in ("succeeded", "failed", "cancelled"):
        break
    time.sleep(2)

if s["status"] == "succeeded":
    data = requests.get(f"{BASE}{s['result_url']}", timeout=60).content
    open("out.mp4", "wb").write(data)
    print("saved", len(data), "bytes", s["metrics"])
```
