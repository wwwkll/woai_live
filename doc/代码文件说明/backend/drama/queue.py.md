﻿﻿﻿﻿# queue.py - 短剧生成队列、直播互斥、OOM 降级与成品回收

代码路径：`backend/drama/queue.py`。适用业务版本：v1.1。状态：已实现；真实 ComfyUI 生成待目标机验收。

## 职责与需求依据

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
- REST：`POST /api/drama/segments/{id}/generate`、`GET /api/drama/episodes/{id}/generation-candidates`、`POST /api/drama/episodes/{id}/generate-batch`、`POST /api/drama/episodes/{id}/second-pass-batch`、`GET /api/drama/queue`、`POST /api/drama/queue/refresh`、`POST /api/drama/queue/{job_id}/cancel`、`POST /api/drama/queue/pause`。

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

## 验证与限制

`tests/test_drama_runtime.py` 覆盖入队、快照、取消、MCP 生成动作、提交上下文冻结、二采自动切换和导出；快照用例同时验证同题材分类规则进入生成快照、其他分类规则不进入；`tests/test_drama_api_full.py` 覆盖候选列表、按提示词批量生成、二采批次、重复任务和暂停/继续。已用本机 ComfyUI `/object_info` 实际编译第一集 v4 工作流并渲染 API 图，未提交真实生成。二采单独阶段的真实 latent 加载、OOM 真实降级、目标机显存和长时任务仍需验收。
