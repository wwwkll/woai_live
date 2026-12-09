﻿﻿﻿# queue.py - 短剧生成队列、四类分组、直播互斥与成品回收

代码路径：`backend/drama/queue.py`。适用业务版本：v1.1，v1.3 增加生图、声音与分组。状态：已实现；真实 ComfyUI 生成待目标机验收。

图像任务回收、失败及取消提交后，`image_result_hooks` 通知等待生图结果的短剧工作流检查对应需求。订阅随连接关闭移除，空闲不定时查库。

## 声音任务（2026-11-08）

2026-11-10短剧视频声音接入：视频准备时读取已编译模板的`h3_audio_pipeline`策略；仅启用该策略时，`upload_refs`为`ref_audio_N`创建首段0.5秒PCM24 WAV临时副本后上传，图片照旧上传，原素材保持。短参考文件名包含原素材校验摘要和策略后缀，上传后的实际输入名与参考时长进入任务快照；失败停止准备，不偷偷用完整录音。独立声音设计任务不使用该策略。一采仍按原保存节点回收两份latent，但内容已来自二十步声音重采后的解码结果；二采沿用这份声音。真实验证证据与范围见[声音调研](../../../版本/v1.5/需求说明/声音优化/盛夏5对白情感与声音参考调研.md)第27节。

队列增加 `sound` 类型，默认大组顺序为生图、一采、二采、声音。

- `enqueue_sound` 校验类别属于配乐/环境底声/后配音效、时间不待核对、未重复入队、目标时长在 1～150 秒、已登记音频工作流；写入 `sound` 任务并把片段标为排队。
- `submit_sound_generations` 批量提交，逐条返回已提交和跳过原因。
- `prepare_sound` 在缺少 `audio_prompt` 时调用平台语言模型把简短需求转成最终提示词，加载音频画布、注入提示词与时长、编译 API 图后提交。
- `collect_sound` 回收 FLAC，用 ffprobe 读取实际时长（不可用时回退目标时长），写为片段候选音频；不自动覆盖已采用音频。
- 声音显存不足时按 8 → 6 → 4 采样步数降级重试，并标记“已降级”；仍失败则停止重试。
- 新增 `POST /episodes/{id}/sound-plan/clips/{clip_id}/generate` 和 `POST /episodes/{id}/sound-plan/generate-batch`；候选采用与试听在 `sound.py` 的路由。

## 三类任务分组与生图（2026-11-08）

队列增加 `kind`：`image`、`pass1`、`pass2`。状态保存 `type_order`，默认生图、一采、二采、声音；每次入队和重排都按大组顺序重建等待顺序，新任务落在自己组末尾。`POST /api/drama/queue/order` 可只传 `type_order` 调整大组，也可传完整 `order` 调整组内顺序；运行中任务不受影响。快照返回 `type_order`、`groups` 和每个任务的类型。

生图任务复用同一队列和显存互斥：

- `enqueue_image` 校验生图形式、提示词、主参考图、依赖文件和重复任务，写入 `image` 任务。
- `submit_images` 批量提交，逐条返回已提交和跳过原因。
- 生图入队按所属场次生成稳定种子，工作流使用并记录这一实际种子。同场后续任务和重跑沿用；旧需求缺场次时按该需求编号保留稳定种子，不与其他需求合并。
- `prepare_image` 读取生图工作流，上传主参考图，注入 16:9/2 百万像素并编译 API 图；本地 Prompt Upsampler 已旁路。2026-11-20 起文生图、图生图、参考生图都取素材需求的负面提示，不再只给参考生图传。
- `collect_image` 下载 SaveImage 结果，写入需求占位素材，需求状态转为 `uploaded`，等待确认入库。
- 生图显存不足时停止当前任务，按 2.0 → 1.5 → 1.0 百万像素降级重试两次，并标记“已降级”；视频任务保持原分块和缩放降级。
- 新增 `POST /asset-requests/{id}/generate` 和 `POST /asset-requests/generate-batch`。

## 合并调度与手动排序（2026-11-07）

派发不再只看直播会话：`dispatch_state(db)` 向 `generation_arbiter` 报告启用、暂停、运行模式阻塞、是否占用和队首等待任务的提交时间；`_tick` 与 `prepare` 认领前各裁决一次。2026-11-08 起改为“整边清空再换边”：第一次按两边队首提交时间选边，之后继续跑该边直到队列清空或不可运行，再换另一边；快照带出当前优先边。让位时清空活动标记、等待对方队列变化唤醒，不设定时兜底；`change`、`cancel`、`pause`、`enqueue`、`fail`、`collect` 后唤醒对方。

新增 `POST /api/drama/queue/order`（`reorder`）：按页面调整结果重排等待任务，要求完整包含当前全部等待任务且不重复，已在远端的任务保持原位置；快照新增 `version` 供并发校验、`defer_reason` 说明让位原因。`prepare` 把提示词和分镜段的“生成中”标记移到真正认领成功时，避免让位后残留错误状态。

## 职责与需求依据

正式白模生图的实际截图必须匹配通过检查的派生版本及镜头帧点。H3-Image 可执行 API 图的多图输入。视频入队记录对应工作流的时长上限、确认图片和原输入槽位，后续确认换图只影响新任务。

正式生图入队按采用分镜的制作交接核对有编号的必需参考。缺项返回素材或需求编号。分多次生成时，仅从已完成任务且与实际输入文件匹配的结果继承来源。每次实际传图与中间图的上游参考分别保存，过期素材版本不能满足新提交。批量提交返回已入队、跳过原因和尚未尝试的需求；缺图时检查依赖环路并返回涉及编号。

生图入队冻结资产状态归属，回收成功时用实际保存的图片版本回填状态。如果归属在生成期间停用，图片仍进入素材库，需求保留挂载失败原因。H3-Image 正式帧缺省使用项目横竖屏分辨率，全景母版缺省使用 4096×2048。查询节点时按实际宽高确认保存前需要的裁边节点。

按需求选择生图工作流并冻结本次参考素材文件与用途，支持直接引用素材和依赖生图需求。多图输入按所选工作流的参考节点位置映射，数量超出或缺图时返回原因。

短剧生成使用独立的 `drama_job` 和 `drama_queue` 实体，不复用直播 `comfy_job`。同一时刻只运行一个短剧任务；直播运行中不派发短剧任务；短剧任务活动时直播队列让路。复用现有 ComfyUI HTTP 客户端、工作流编译器和内容寻址对象存储。

依据：[v1.1 业务需求](../../../版本/v1.1/业务需求/业务需求.md)第 4.6 节、[v1.1 技术方案](../../../版本/v1.1/技术方案/技术方案.md)第 5、6 节。

## 入口与输入输出

- `DramaQueue.initialize/ shutdown`：启动和停止后台串行线程；重启时把 `submitting/running` 标为 `unknown`，`preparing` 回到 `queued`；初始化时按队列顺序设置 `active_hint`，并标记需要一次完整刷新。
- `notify_change()` 由控制服务会话变化触发，置位 `session_dirty` 要求下一轮完整查库调度；其余时间若有活动任务，`loop` 每 `poll_seconds` 只经 `watch` 核对 ComfyUI，状态不变时不读写数据库。队列空闲时只等待 `wake`：入队、取消、暂停、会话变化或 ComfyUI WebSocket 推送。ComfyUI 推送由 `comfy_queue.push_hooks` 转发，但完成事件只发给提交客户端标识，因此不能只依赖推送。
- `enqueue(segment_id, payload)`：校验直播空闲、提示词可用、没有重复活动任务，写入 `drama_job` 和队列顺序；任务同时记录分镜段 `order` 和展示段号，重排后任务仍按分镜段编号关联。默认 `stage=pass1`，二采必须显式传 `stage=pass2`。一采固定 0.4 百万像素；二采要求该提示词已有一采视频和保存的 latent，否则直接拒绝。提交时冻结项目文档、项目绑定参考资料、按当前项目“风格与题材”匹配到的规则及其版本快照，之后改规则不影响已入队任务；`type=skill` 的条目只登记在知识快照里，不进入规则集注入。项目设置里旧的规则集勾选不再作为规则来源。
- `candidates(episode_id)`：按分镜段 `order` 列出本集可勾选生成的提示词和可批量二采的选中段，返回 `segment_order` 和 `segment_no`；跳过已删除的分镜段和提示词。
- `batch(episode_id, payload)`：只提交用户勾选且还没有视频的提示词，已有视频的跳过并说明原因。
- `second_pass(episode_id, payload)`：只对当前选中且已完成一采的镜头提交二采；二采执行图从一采保存的 latent 还原，不重新跑一采采样。
- `detail(job_id)`：按编号读取单个生成任务，能查到已离开最近历史窗口的旧任务，并返回提交时的 `context_snapshot`。
- `snapshot()`：返回运行模式、当前任务、等待任务、历史和健康状态；只读内存缓存，仅在任务或队列变化后才重建；`run_mode` 为 `LIVE/MAINTENANCE` 时暂停派发。
- `refresh()`：手动刷新入口 `POST /api/drama/queue/refresh`，只核对当前活动任务并返回最新快照，不派发新任务。
- `cancel(job_id)`、`pause(paused, reason)`。取消后把仍为 `generating` 的提示词和分镜段恢复为 `draft`（已有产物则为 `completed`），避免页面继续显示生成中。
- `tick()`：按队列顺序准备、提交、观察、回收；失败或 OOM 时更新任务状态。
- REST：`POST /api/drama/segments/{id}/generate`、`GET /api/drama/episodes/{id}/generation-candidates`、`POST /api/drama/episodes/{id}/generate-batch`、`POST /api/drama/episodes/{id}/second-pass-batch`、`GET /api/drama/queue`、`POST /api/drama/queue/refresh`、`POST /api/drama/queue/order`、`POST /api/drama/queue/{job_id}/cancel`、`POST /api/drama/queue/pause`。

## 处理流程与依赖

1. `prepare` 读取分镜、提示词、集和项目；分镜段未逐段登记画布时读取工作流档案里的模板，从对象存储或导入源目录读取 v4 工作流，调用 `workflow.compile_template` 编译，整理 `ref_image_N/ref_audio_N`，做静态校验；提示词引用的素材文件通过 ComfyUI 上传接口写入其 input 目录，图中使用实际上传文件名，不依赖用户手工拷贝；一采用固定 0.4 百万像素，二采从提示词记录的一采 latent 取文件，缺失时明确拒绝。
2. 先落库预分配 `remote_prompt_id`，再提交 ComfyUI，避免响应丢失时重发。
3. `watch` 轮询 `/queue` 和 `/history`；成功进入 `collecting`，明确 OOM 进入 `retry_oom`，其他错误标记失败。
4. `retry_oom` 先加 `n_tiles`，再降 `mode.scale`，最多 3 次；仍失败标记 `oom`。同一工作流连续两次 OOM 暂停队列。分块开关随块数一起打开，`refine_seams` 始终为 True；只改块数不打开开关等于整幅申请显存。ComfyUI 进程由用户管理，平台不自动重启或杀进程，只取消当前任务并按降级参数重试。
5. `collect` 下载节点 12/207 的视频，写入对象存储并创建 `drama_asset`（类型“视频”），把结果写回提示词和分镜段；二采优先作为最终视频。新视频回收后清除“建议重跑”标记；若该段时间线当前采用一采，二采完成后自动切到二采并保留原采用状态，用户仍可选回一采。
6. 阶段拆分：一采执行图只保留一采成片节点，并额外加两个保存 latent 的节点；回收时把 latent 复制到 ComfyUI 输入目录并记在提示词上。二采执行图移除一采成片节点，用两份 latent 还原后放大精修，不重新跑一采采样。
7. 直播队列通过 `drama_active()` 检测短剧活动任务并让路。

## 约束、异常与日志

- 未启用 ComfyUI、直播运行中、重复提示词或队列已满时拒绝入队，返回 `DramaError`；分镜段或提示词已删除时按不存在处理。
- 提交结果未知时保留远端编号，状态 `unknown`，不自动重发。
- 准备失败不提交、不消耗 GPU；下载完成才算完成。
- 运行事件写入 `drama.generation.*`；不记录 Cookie、绝对媒体路径或提示词完整内容。
- 本模块只做串行队列，不并发抽卡；一条提示词一次生成。

## 2026-11-09 未知任务释放与快照刷新

现场问题：ComfyUI 崩溃重启后历史被清空，昨天 16:21 提交的一条一采任务在 16:30 被标为“提交结果未知”；该任务之后一直没有释放，今天 08:37 提交的 10 条任务虽然已进入等待顺序，但调度器始终停在旧未知任务上，ComfyUI 队列为空。另有队列页面短暂显示“没有等待任务”，实际是快照重建窗口内入队被清掉了刷新标记。

修正两点：

- 未知任务也纳入总期限判断：远端运行队列和历史都找不到、且状态已是 `unknown` 时，继续等到 `task_timeout_seconds`（默认 2 小时）后按失败结束并释放当前位，后续排队任务可以继续派发。未知任务仍不会自动重发。
- 快照重建改为先清刷新标记再重建；重建期间入队、取消等变化会重新置位，下一次读取必然重新构建，不再长期显示旧的等待列表。

验证：`tests/test_drama_runtime.py` 新增未知任务超时释放和重建期间变化保留用例。现场本次 10 条任务的恢复由人工取消旧未知任务后按正常队列派发，代码修正在后台重新加载后生效。

## 验证与限制

`tests/test_drama_runtime.py` 覆盖入队、快照、取消、MCP 生成动作、提交上下文冻结、二采自动切换和导出；快照用例同时验证同题材分类规则进入生成快照、其他分类规则不进入；`tests/test_drama_api_full.py` 覆盖候选列表、按提示词批量生成、二采批次、重复任务和暂停/继续。已用本机 ComfyUI `/object_info` 实际编译第一集 v4 工作流并渲染 API 图，未提交真实生成。二采单独阶段的真实 latent 加载、OOM 真实降级、目标机显存和长时任务仍需验收。

`tests/test_drama_v12.py::test_sound_generation_queue_and_candidate_apply` 覆盖声音入队、四组快照、重复任务、150 秒上限、候选采用与音频字段保留；`tests/test_drama_image_workflow.py` 覆盖音频画布注入与编译。真实音频提交、FLAC 回收、ffprobe 实际时长和显存降级待目标机验收。
