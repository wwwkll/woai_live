# MuseTalk 队列与预取需求（供服务端评估）

> 适用：`C:\models\musetalk\lipsync_service.py` v1.1.0 及以后（`POST /v1/jobs` 异步 Job 模型）。
> 目标：平台已经按播放顺序提前提交多条口型任务，但连续 Job 之间仍有约 1～2 秒的空档，GPU 没有持续满载。本需求只改服务端调度与预取，不改变现有接口语义、渲染参数和 FIFO 顺序。

> **实施状态（2026-10-18）**：服务端 v1.2.0 已实现批量提交、队列非空保持 GPU 租约、空闲宽限、下一 Job 预取和 Job 间指标。本机实测同批 Job2/Job3 的 `dispatch_gap_s=0.0`、`prefetch_hit=true`、`avatar_load_s=0`，`stream=false/true` 均成立；验收细节见[测试报告](../../版本/v0.5/测试报告.md)。

## 1 现状与问题

服务端已经具备：

- 内存中的 FIFO `JobManager.queue`，单 worker 串行执行；
- `avatar.pkl` 内存 + 磁盘缓存，命中后跳过提帧/bbox/VAE；
- 每个 Job 独立的 `work/<job_id>` 工作目录；
- 每个 Job 开始前 `gpu.acquire()`，结束后 `gpu.release()`。

现场观察与代码路径对应：

1. 上一个 Job 结束后才 `release` GPU 租约，下一个 Job 再 `acquire`。如果中间有 TTS 或其他客户端，GPU 租约可能被重新竞争；即使没有竞争， acquire/release、目录创建、输入复制也发生在 Job 之间。
2. `engine.prepare()` 在 `render()` 内按 Job 调用。内存命中时很快，但首次或换素材时仍从磁盘加载 `avatar.pkl` 和帧清单；这段时间 GPU 空闲。
3. 每个 Job 开始时才复制预览音频、创建工作目录、设置输出路径；这些 CPU/磁盘操作没有和上一个 Job 的渲染重叠。
4. 平台已经按句提前提交（当前最多 3 条未消费句），所以队列通常非空；空档主要来自服务端 Job 之间的准备，而不是平台没提交。

## 2 需求

### 2.1 队列非空时保持 GPU 租约

- `JobManager` 在队列从空变为非空时获取一次 GPU 租约；连续执行多个排队 Job 时不再逐 Job release/acquire。
- 队列为空后保留租约 `idle_grace_seconds`（建议 2～5 秒）；超时仍无新 Job 再 release。
- `GET /health` 返回 `gpu_lease_held`、`queue_depth`、`running_job_id`。
- 如果显存管理器必须抢占（例如 TTS 请求），仍按现有规则让出；让出后下一次 acquire 允许冷启动，但不能因为“每个 Job 都让出”制造额外空档。

### 2.2 下一个 Job 预取

在 Job N 开始渲染后、结束前，异步准备 Job N+1：

- **素材缓存预取**：调用现有 `load_cached_avatar(key)` 把 N+1 的 `avatar.pkl`、帧清单、bbox、latent 读入内存；不要重新提特征。建议在 N 的 UNet 阶段启动，避免和 N 的后处理/编码抢 CPU。
- **输入预取**：提前把 N+1 的 `video_path`、`audio_path` 读入页缓存或复制到 `work/<job_id>`；流式预览的音频复制也在这里完成，而不是等 Job 开始。
- **显存预取（可选）**：如果 `torch.cuda.mem_get_info()` 显示余量足够，可在 N 的后处理阶段把 N+1 的 latent 预传到 GPU；余量不足时只做内存预取，禁止为了预取而触发 OOM 或拖慢当前 Job。
- 预取线程必须可取消；N+1 被取消或队列为空时停止，不产生副作用。
- 预取失败不能导致 N 失败，也不能导致 N+1 失败；N+1 开始时回退到现有加载路径。

### 2.3 减少 Job 间固定开销

- 工作目录、输出路径、预览音频路径在 Job 入队后即可创建/复制，不必等 worker 取到 Job。
- Job 结束后的 `shutil.rmtree(workdir)` 可移到后台清理，不阻塞下一个 Job 开始。
- 编码器/ffmpeg 进程按 Job 创建，暂不要求复用；如果复用能稳定降低启动开销，可作为后续优化。

### 2.4 批量提交（建议）

平台当前逐条 `POST /v1/jobs`，服务端只能看到已到达的 Job。为了让服务端提前知道后续队列并做更积极的预取，建议增加：

```http
POST /v1/jobs/batch
Content-Type: application/json

{"jobs": [
  {"video_path": "...", "audio_path": "...", "options": {...}},
  {"video_path": "...", "audio_path": "...", "options": {...}}
]}
```

- 响应 `202`，按提交顺序返回 `job_ids`；校验失败整批拒绝（或明确返回逐项错误，由平台决定）。
- 语义与单条 `/v1/jobs` 完全一致：同一 FIFO 队列、同一单 worker、同一返回结构。
- 平台只在同一回复内批量提交；跨回复仍按播放顺序调用，不要求服务端理解业务顺序。

如果暂不增加批量接口，至少保证单条提交尽快返回 `202`（当前已是异步），并对已入队 Job 做 2.2 的预取。

### 2.5 可观测指标

每个 Job 的 `metrics` 增加（不改变现有字段）：

- `queue_wait_s`：从入队到开始渲染；
- `setup_s`：工作目录/输入复制/路径准备；
- `avatar_load_s`：`avatar.pkl` 与帧清单加载；
- `prefetch_hit`：本 Job 是否命中上一 Job 的预取；
- `gpu_lease_wait_s`：等待 GPU 租约的时间。

`GET /health` 增加：

```json
{
  "queue_depth": 2,
  "running_job_id": "a1b2c3",
  "gpu_lease_held": true,
  "avatar_cache_entries": 12,
  "next_prefetched": true
}
```

## 3 验收标准

在 12fps、关闭 GFPGAN、素材已预热、平台连续提交 3 条以上 Job 的条件下：

1. 相邻 Job 的 `queue_wait_s + setup_s + avatar_load_s` 合计不超过 0.5 秒；
2. 队列非空期间 GPU 利用率 ≥ 90%，不出现超过 1 秒的持续空档；
3. 首条 Job 的首帧时间不因预取而变慢；
4. 预取失败、取消、显存不足时，渲染结果与现有行为一致；
5. 单条 `/v1/jobs` 的请求/响应格式保持兼容，现有平台无需改动即可受益；批量接口为可选增强。

## 4 平台侧配合（已实施或计划）

- 回答队列：最多保留 5 条待处理弹幕；平台默认有 3 个准备位，即当前任务之外最多再准备 3 条回复，按接纳顺序形成提交链。
- 语音队列：云端 TTS 支持并发时，后续回复可在当前回复渲染期间完成整条语音预合成；多条回复的预合成串行进入，避免同时打满资源。本地单线程 TTS 仍逐句合成，避免首句被后句拖慢。
- 渲染队列：`scheduler.render_ahead` 默认 3，允许当前任务最多 3 条未被播放消费的句段提前提交给 MuseTalk；提交顺序严格等于播放顺序。
- 播放队列：工作台展示当前口型、待机、衔接及后续待播视频，渲染完成的句段进入播放队列。

平台不会并发调用多张卡，也不会要求服务端改变单 worker 串行模型；目标只是让服务端在队列非空时不再把时间花在 Job 之间的准备上。
