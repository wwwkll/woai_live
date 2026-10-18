# Qwen3-TTS 实时热机服务（CUDA Graph）

把 Qwen3-TTS 封装成常驻 HTTP 服务：**文本 + 音色 + 情感指令 → 音频**，支持**流式输出**。

- 代码：`C:\models\tts\tts_service_fast.py`
- 启动环境：`C:\models\tts\env`
- 默认地址：`http://127.0.0.1:8771`
- 交互式文档：`http://127.0.0.1:8771/docs`
- 默认模型：`1.7B CustomVoice`（显存约 5.7GB）
- 与 MuseTalk 共用显卡时由独立显存管理器（`:8772`）调度，见 §2.1

> 旧版 `tts_service.py`（官方 Python 封装 + 手动优化）已作为 legacy 保留。
> 它的 RTF 约 3.1（比实时慢 3 倍）；本服务用 CUDA Graph 做到 **RTF 0.5 左右（约 2x 实时）**。

---

## 1 性能结论

RTX 4070 Ti SUPER 16GB、1.7B、bf16、CUDA Graph（以下均为**热机后**，不含首次加载）：

| 模式 | 耗时 | 音频时长 | 实时倍率 | 首包 |
|---|---|---|---|---|
| 非流式 `/v1/tts` | 1.52s | 2.96s | **1.95x** | — |
| 流式 `/v1/tts/stream` | 1.33s | 2.88s | **2.16x** | **380ms** |
| OpenAI 流式 | 1.36s | 3.20s | **2.35x** | **365ms** |

- `X-RTF` = 生成耗时 / 音频时长（越小越好，0.5 表示用 0.5 秒生成 1 秒音频）。
- `X-Realtime-X` = 音频时长 / 生成耗时（越大越好，2.0 表示 2 倍实时）。
- 已满足直播/实时对话需要：说完一句话的音频，通常在 1–2 秒内生成完，首包约 0.4 秒。

---

## 2 启动

两个模型共用一张 16GB 显卡，推荐用**独立显存管理器**串行调度（谁调用谁上 GPU，另一个自动让出）：

```powershell
# 1) 显存管理器（独立进程，不加载任何模型）
C:\models\tts\env\Scripts\python.exe C:\models\gpu_manager.py ^
  --client tts=http://127.0.0.1:8771 ^
  --client musetalk=http://127.0.0.1:8770

# 2) TTS 服务（默认懒加载，首次请求才上 GPU）
C:\models\tts\env\Scripts\python.exe -u C:\models\tts\tts_service_fast.py ^
  --model 1.7b --host 127.0.0.1 --port 8771
```

启动日志：

```
[tts] lazy mode · C:\models\tts\Qwen3-TTS-12Hz-1.7B-CustomVoice 将在首次请求时加载到显存
[tts] http://127.0.0.1:8771  docs: http://127.0.0.1:8771/docs
```

- **懒加载**：启动不占显存，首次 `/v1/tts` 请求时加载（约 22s + 预热 2s），之后复用。
- 被 MuseTalk 抢占时，TTS 权重会**挪到 CPU**（约 1s），并回收工作集到页面文件，避免拖慢视频渲染；
  下次 TTS 请求恢复约 **4–5s**（含 CUDA Graph 重建）。
- 单独调试 TTS 时可传 `--preload` 启动即加载；传 `--gpu-manager ""` 可完全禁用管理器。
- 可选参数：

| 参数 | 默认 | 说明 |
|---|---|---|
| `--model` | `1.7b` | `1.7b` / `0.6b` / 模型目录绝对路径 |
| `--dtype` | `bfloat16` | `bfloat16` / `float16` |
| `--max-seq-len` | `2048` | CUDA Graph 静态缓存长度（约 170 秒音频） |
| `--max-queue` | `8` | 排队上限，超过返回 429 |
| `--max-text-chars` | `1000` | 单请求文本上限 |
| `--api-key` | 空 / `TTS_API_KEY` | 设置后需 `Authorization: Bearer xxx` |
| `--no-warmup` | 关 | 跳过预热（不推荐） |
| `--gpu-manager` | `http://127.0.0.1:8772` | 显存管理器地址；空字符串禁用 |
| `--preload` | 关 | 启动时立即加载（默认懒加载） |

### 2.1 显存管理器

管理器只维护“当前谁持有 GPU”的租约，不认识模型代码：

| 接口 | 说明 |
|---|---|
| `POST /v1/gpu/acquire` | `{"owner":"tts","wait_s":600}`，拿到 GPU 或超时 |
| `POST /v1/gpu/release` | 任务结束释放 |
| `POST /v1/gpu/evict` | 手动让持有方卸载 |
| `POST /v1/gpu/reset` | 维护用：清空租约（`active=0` 时） |
| `GET /v1/gpu/status` | 当前 owner、活动任务数、显存 |

规则：

- 调用顺序任意，谁先请求谁持有 GPU；
- 对方**空闲**时才抢占；正在生成/渲染的任务不会被中途踢掉，新请求会等它结束；
- 服务进程退出后，下一次 `acquire` 会自动收回过期租约；
- 两个推理服务仍可独立运行，只是没有管理器时会退化为单模型模式。

实测（RTX 4070 Ti SUPER 16GB）：

| 切换 | 耗时 |
|---|---|
| TTS → MuseTalk（TTS 卸载到 CPU） | 约 1.0s |
| MuseTalk → TTS（MuseTalk 从 CPU 卸载失败后释放） | 约 2.3s 释放 + 4–5s TTS 恢复 |
| MuseTalk 稳态渲染（12fps + GFPGAN） | **11.3fps**（与单独运行一致） |

> MuseTalk 权重约 8.6GB，和 TTS 的 CPU 副本无法同时放进 32GB 内存，因此它的卸载会自动降级为“彻底释放”，
> 下次任务从磁盘重载（约 9–12s）。TTS 的 CPU 卸载可以正常保留。


### 依赖版本（必须匹配）

```text
qwen-tts-hf==0.1.1.post1
transformers==5.15.1      # 5.20+ 会报 MimiConfig.rope_theta
faster-qwen3-tts==0.5.4
torch==2.6.0+cu124
```

> 本机 `winmgmt` 曾无响应导致 `import torch` 卡死，已通过
> `C:\models\tts\env\Lib\site-packages\sitecustomize.py` 跳过 WMI 查询。
> 重启机器后可删除该文件。

---

## 3 接口

### 3.1 GET /health

```json
{
  "status": "ok",
  "model_path": "C:\\models\\tts\\Qwen3-TTS-12Hz-1.7B-CustomVoice",
  "backend": "cuda_graph",
  "device": "cuda",
  "load_seconds": 11.8,
  "warmup_seconds": 1.9,
  "voices": 9,
  "sample_rate": 24000,
  "queue_depth": 0,
  "served": 0,
  "failed": 0
}
```

### 3.2 GET /v1/voices

9 个内置音色（标签由音色描述整理，用于 `gender/age` 筛选）：

| id | 说明 | 性别 | 年龄 | 口音/母语 |
|---|---|---|---|---|
| Vivian | 明亮年轻女声 | female | young | 普通话 |
| Serena | 温暖柔和年轻女声 | female | young | 普通话 |
| Uncle_Fu | 沉稳男声，音色醇厚 | male | middle | 普通话 |
| Dylan | 北京口音年轻男声 | male | young | 北京 |
| Eric | 成都口音活泼男声 | male | young | 四川/成都 |
| Ryan | 富有节奏感的男声 | male | young | 英语 |
| Aiden | 阳光美式男声 | male | young | 美式英语 |
| Ono_Anna | 活泼日语女声 | female | young | 日语 |
| Sohee | 温暖韩语女声 | female | young | 韩语 |

支持查询参数过滤，例如：

```
GET /v1/voices?gender=male&age=young&language=Chinese
```

返回 `items`，每项包含 `id`（显示名）、`model_id`（模型内部 id，小写）、`gender`、`age`、`accent`、`native_language`、`description`。

### 3.3 POST /v1/tts（非流式）

请求体：

```json
{
  "text": "大家好，欢迎来到今天的直播间。",
  "voice": "Vivian",
  "language": "Chinese",
  "instruct": "用特别开心的语气说",
  "response_format": "wav",
  "seed": 123,
  "do_sample": true,
  "top_k": 50,
  "top_p": 1.0,
  "temperature": 0.9,
  "repetition_penalty": 1.05,
  "max_new_tokens": null
}
```

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `text` | string | 必填 | 要合成的文本，≤ `--max-text-chars` |
| `voice` | string | `Vivian` | 音色 id，大小写不敏感；显式传入时优先级最高 |
| `gender` | string? | `null` | `male/female/any`；**不传 `voice` 时**按性别筛选 |
| `age` | string? | `null` | `child/teen/young/middle/senior/any`；**不传 `voice` 时**按年龄段筛选 |
| `language` | string | `Auto` | `Auto/Chinese/English/Japanese/Korean/German/French/Russian/Portuguese/Spanish/Italian` |
| `instruct` | string? | `null` | 自然语言情感/风格指令，≤200 字 |
| `response_format` | string | `wav` | `wav` / `pcm` / `mp3`（mp3 需要 ffmpeg） |
| `seed` | int? | `null` | 0–2147483647；相同 seed + 相同文本/音色/采样参数可复现 |
| `do_sample` | bool | `true` | 是否采样 |
| `top_k` | int | `50` | 1–200 |
| `top_p` | float | `1.0` | (0, 1] |
| `temperature` | float | `0.9` | (0, 2] |
| `repetition_penalty` | float | `1.05` | 1.0–2.0 |
| `max_new_tokens` | int? | 自动 | 16–2048；默认按文本长度估算 |

响应：二进制音频（`audio/wav` / `audio/pcm` / `audio/mpeg`），响应头：

| 响应头 | 示例 | 说明 |
|---|---|---|
| `X-Voice` | `Vivian` | 实际音色 |
| `X-Language` | `Chinese` | 实际语言 |
| `X-Sample-Rate` | `24000` | 采样率（单声道） |
| `X-Audio-Seconds` | `2.96` | 音频时长 |
| `X-Gen-Seconds` | `1.52` | 生成耗时 |
| `X-Queue-Seconds` | `0.0` | 排队耗时 |
| `X-RTF` | `0.51` | 生成耗时 / 音频时长 |
| `X-Realtime-X` | `1.95` | 音频时长 / 生成耗时 |
| `X-Backend` | `cuda_graph` | 推理后端 |
| `X-Seed` | `123` | 本次使用的 seed（未传则不返回） |
| `X-Voice-Auto` | `true` | 是否按 gender/age 自动选择 |
| `X-Voice-Candidates` | `2` | 符合条件的候选音色数量 |
| `X-Voice-Gender` | `male` | 实际性别 |
| `X-Voice-Age` | `young` | 实际年龄段 |
| `X-Voice-Accent` | `%E5%8C%97%E4%BA%AC` | 口音（URL 编码，解码后为“北京”） |

### 3.4 POST /v1/tts/stream（流式）

请求体：

```json
{
  "text": "大家好，欢迎来到今天的直播间。",
  "voice": "Vivian",
  "language": "Chinese",
  "instruct": "用特别开心的语气说",
  "response_format": "pcm",
  "chunk_size": 8,
  "seed": 123
}
```

| 字段 | 默认 | 说明 |
|---|---|---|
| `response_format` | `pcm` | `pcm`：原始 s16le 单声道；`wav`：带流式 WAV 头 |
| `chunk_size` | `8` | 每个音频包包含的 codec 步数；8 ≈ 0.67 秒音频 |
| `seed` | `null` | 与 §3.3 相同；同 seed 可复现 |

响应头：

- `X-Sample-Rate: 24000`
- `X-Chunk-Size: 8`
- `X-Response-Format: pcm|wav`
- `X-Backend: cuda_graph`
- `X-Seed: 123`（未传 seed 则不返回）
- `X-Voice` / `X-Voice-Auto` / `X-Voice-Candidates` / `X-Voice-Gender` / `X-Voice-Age` / `X-Voice-Accent`
- `Transfer-Encoding: chunked`

PCM 格式：**24kHz、单声道、16-bit little-endian**。WAV 流使用 `0xFFFFFFFF` 长度字段，可边收边播（部分播放器会显示未知时长）。

> 首包延迟（TTFA）由客户端测量；本机实测 **≈380ms**。

### 3.5 POST /v1/audio/speech（OpenAI 兼容）

```json
{
  "model": "tts-1",
  "input": "Hello, this is a test.",
  "voice": "Vivian",
  "response_format": "mp3",
  "instructions": "用开心的语气说",
  "speed": 1.0,
  "stream": false,
  "seed": 123
}
```

- `input` → `text`
- `instructions` → `instruct`
- `voice` / `response_format` / `seed` 与原生接口一致
- `stream: true` 时返回 chunked PCM/WAV（mp3 不支持流式）
- `speed` 目前只接受 `1.0`
- `model` 仅为兼容，实际使用启动时加载的模型

### 3.6 抽卡与复现

`voice` 是 9 个预置音色名之一，**不是种子**；`seed` 才是随机种子。一次“抽卡”由这些参数共同决定：

| 维度 | 作用 |
|---|---|
| `voice` | 选哪个预置音色（身份） |
| `instruct` | 情感/风格（开心、压低声音、语速慢……） |
| `seed` | 随机数种子（同 seed 复现） |
| `temperature` / `top_k` / `top_p` / `do_sample` | 采样随机性 |

实测：`seed=123` 连续两次生成的 wav SHA256 完全一致；`seed=124` 或把 `temperature` 从 0.9 改成 1.3，结果不同。

抽卡推荐流程（在调用方做即可，不需要改服务）：

1. 从 9 个音色里随机选 `voice`；
2. 从情感词池随机选 `instruct`；
3. 随机一个 `seed`；
4. 调 `/v1/tts`，把 `voice / instruct / seed / temperature / top_k / top_p` 一起存库；
5. 要复现同一条时，原样重发这些参数（文本也要相同）。

> 当前 CustomVoice 模型抽的是**表演**（语气、节奏、细节），不是全新的音色身份。
> 要抽“全新音色”，需要 VoiceDesign 模型；要固化第三方音色，需要 Base 模型做参考音频克隆。

### 3.7 按性别/年龄选择音色

不传 `voice`、改传 `gender`/`age`/`language` 时，服务会从 9 个预置音色里筛选，并用 `seed` 取模决定选哪一个（连续 seed 会轮换）：

```json
{
  "text": "大家好，欢迎来到直播间。",
  "gender": "male",
  "age": "young",
  "language": "Chinese",
  "seed": 1
}
```

实测：

- `seed=1` → **Eric**（四川/成都）
- `seed=2` → **Dylan**（北京）
- `gender=male&age=middle&language=Chinese` → **Uncle_Fu**
- 显式传 `voice` 时优先，`gender/age` 被忽略
- 什么标签都不传 → 默认 **Vivian**（兼容旧调用）
- 没有匹配组合 → `400`，响应里会列出可用组合

当前覆盖：

| 组合 | 音色 |
|---|---|
| female/young | Vivian、Serena、Ono_Anna（日）、Sohee（韩） |
| male/young | Dylan（北京）、Eric（四川）、Ryan（英）、Aiden（美英） |
| male/middle | Uncle_Fu |
| child/teen/senior | 无 |

> “男青年 + 标准普通话”没有精确匹配（Dylan/Eric 都带口音），这是 9 个预置音色的固有限制。
> 需要儿童/老年或全新音色，得用 VoiceDesign 模型。

### 3.8 错误码

| HTTP | 场景 |
|---|---|
| 400 | 文本过长、音色/语言不支持、标签无匹配音色、流式 mp3、`speed != 1.0` |
| 401 | 配置了 API key 但未带 Bearer |
| 422 | 参数类型/范围错误 |
| 429 | 队列已满 |
| 500 | 推理异常（流式请求开始后只能写日志，无法改状态码） |

---

## 4 调用示例

### 4.1 非流式（Python）

```python
import requests

r = requests.post("http://127.0.0.1:8771/v1/tts", json={
    "text": "大家好，欢迎来到今天的直播间。",
    "voice": "Serena",
    "instruct": "温柔一点，语速慢一些",
})
r.raise_for_status()
open("reply.wav", "wb").write(r.content)
print(r.headers["X-Gen-Seconds"], r.headers["X-Audio-Seconds"], r.headers["X-Realtime-X"])
```

### 4.2 流式（Python，边收边播）

```python
import numpy as np
import requests
import sounddevice as sd

with requests.post("http://127.0.0.1:8771/v1/tts/stream", json={
    "text": "大家好，欢迎来到今天的直播间。",
    "voice": "Vivian",
    "response_format": "pcm",
    "chunk_size": 8,
}, stream=True) as r:
    r.raise_for_status()
    with sd.RawOutputStream(samplerate=24000, channels=1, dtype="int16") as stream:
        for chunk in r.iter_content(chunk_size=None):
            if chunk:
                stream.write(chunk)
```

> 流式播放要用一个持续打开的音频流；每包单独 `play()` 会产生间隙。

### 4.3 流式（curl）

```powershell
curl.exe -N -X POST http://127.0.0.1:8771/v1/tts/stream ^
  -H "Content-Type: application/json" ^
  -d "{\"text\":\"你好，这是流式测试。\",\"voice\":\"Vivian\",\"response_format\":\"pcm\"}" ^
  --output stream.pcm
```

### 4.4 与 MuseTalk 串联

```python
import requests

tts = requests.post("http://127.0.0.1:8771/v1/tts", json={
    "text": "欢迎使用数字人系统。", "voice": "Vivian",
    "instruct": "热情一点",
})
open(r"C:\models\tts\reply.wav", "wb").write(tts.content)

job = requests.post("http://127.0.0.1:8770/v1/jobs", json={
    "video_path": r"C:\models\musetalk\MuseTalk\results\input\outputxxx_test.mp4",
    "audio_path": r"C:\models\tts\reply.wav",
    "options": {"gfpgan": True, "stream": True},
}).json()
print(job["job_id"])
```

TTS 输出为 24kHz 单声道 wav，可直接作为 MuseTalk 的 `audio_path`。

---

## 5 实现说明

| 设计 | 说明 |
|---|---|
| CUDA Graph | predictor 和 talker 各捕获一张图，逐 token replay；这是 RTF 从 3.1 降到 0.5 的关键 |
| 常驻热机 | 模型、图和声码器都在启动时准备好；请求只做推理 |
| 流式解码 | 每 `chunk_size` 步解一次码，带 25 帧左侧上下文，避免拼接处的爆音 |
| 串行推理 | 全局 `threading.Lock` + 单 worker，避免两个请求同时 replay 同一张 CUDA Graph |
| 音频格式 | 24kHz 单声道 PCM16；wav 用 soundfile 封装，流式 wav 用 `0xFFFFFFFF` 头 |
| 文本长度 | 默认 1000 字；更长请按标点切分，单次 100–200 字延迟更可控 |

**已知限制**

- `instruct` 在 0.6B 上会被上游忽略；要情感控制请用 1.7B。
- 流式请求会持续占用模型直到生成结束（单 GPU 串行）。
- 1.7B 约 5.7GB；与 MuseTalk（约 8GB）同时常驻可能超过 16GB。需要并存时用 `--model 0.6b`。
- `--max-seq-len 2048` 约对应 170 秒音频；更长的文本请分段。

---

## 6 故障排查

| 现象 | 原因 / 处理 |
|---|---|
| 加载时报 `MimiConfig has no attribute rope_theta` | transformers 版本过新；固定 `transformers==5.15.1` |
| `import torch` 卡几十秒 | Windows WMI 无响应；保留 `sitecustomize.py`，或重启机器 |
| 启动 14 秒 | 正常：模型加载 + CUDA Graph 捕获 + 预热 |
| 首包慢于 0.5s | 检查是否冷启动、是否有其他 GPU 程序在抢占 |
| 与 MuseTalk 同时跑显存不足 | 用 `--model 0.6b`，或停掉其中一个服务 |
| 日志出现 `SoX could not be found` | librosa 的可选提示，不影响合成 |
| 旧 `tts_service.py` 启动失败 | 环境已升级到 transformers 5；请改用 `tts_service_fast.py` |
