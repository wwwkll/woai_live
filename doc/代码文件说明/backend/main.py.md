# main.py - 注册后端路由、本机校验与WebSocket事件补同步

## v1.6.2 启动就绪、版本上报与受控停止（B1、B2、B4）

`GET /api/bootstrap` 保留原有 token、simulation、version、warning、runtime_error 字段，向后兼容旧调用方；新增只读启动状态与版本信息，仍不查询业务库：

- `build_version`：后端构建版本，单一来源是本文件顶部的构建常量；`build_commit` 为当前代码副本的 git 描述，取不到时为 null。
- `started_at`：服务启动时间，ISO 8601 带本机时区、秒级；`started_at_epoch` 为同一时刻的 Unix 秒，便于与进程创建时间比对。
- `ready`：初始化与后台线程就绪后为 true，服务开始停止时降级为 false。
- `service`：`{name, instance, pid, project_root, host, port, mode}`，用于让受控重启脚本核对“响应的确实是本项目刚启动的目标进程”；不含控制凭证。
- `plugin`、`plugin_version`、`plugin_version_source`：插件版本信息。`plugin_version` 是兼容判断实际使用的版本，`plugin_version_source` 取 `loaded`（插件自报或实现文件版本常量）或 `declared`（只能退回安装包声明版本）；`plugin` 同时给出 `declared_version`、`implementation_version`、`reported_version`、`version`、`version_source`、`declaration_matches_implementation` 与兼容结论，便于区分“安装包写的版本”和“实际加载的版本”。`/api/bootstrap` 接受可选的 `plugin_version` 查询参数，由插件带上自己实际加载的版本；不带时按实现文件版本常量判断，不再把安装包声明当实际版本。
- `plugin_compat`：`{min_plugin_version, max_plugin_version, max_is_inclusive, compatible_major, rule, version, version_source, compatible}`，声明插件可派工的版本范围，并附带本次用于判断的版本、来源与兼容结论；后端只声明范围，插件实际加载版本优先由插件自报后比对。
- `workflow_version`、`workflow_digest`：当前工作流配置 `config/drama-pipeline.json` 的版本与规范化指纹（与工作流导出的 fingerprint 同一算法）；配置不可用时另给 `workflow_valid=false` 与 `workflow_error`，不影响控制服务启动。

新增 `POST /api/control/shutdown`：需要本机控制令牌，只在启动方式挂载了退出回调时把 uvicorn 的退出标志置位并返回 `{ok, stopping, pid, instance}`，供 [service_control.py](../scripts/service_control.py.md) 受控停止；未挂载回调时返回“不支持受控停止”。该入口在运行期故障停写白名单内，故障时仍可用于停止服务。

版本来源不新增独立版本文件：后端构建版本取本文件的构建常量；插件版本按“插件自报 → 实现文件版本常量 → 安装包声明”的顺序解析，实现版本常量读 `scripts/drama-pipeline-harness.mjs` 顶部导出的版本，安装包声明读 `scripts/drama-pipeline-plugin/package.json`，两者必须一致（回归用例会核对）；工作流版本与校验值读工作流配置。插件兼容判断只用解析出的实际版本，只有取不到实际版本时才退回安装包声明，并在 `plugin_version_source` 标注来源。字段与核对流程依据 [插件并行派工与续作需求](../../版本/v1.6.2/需求说明/工作流编排与DeepSeekHarness插件/业务需求/插件并行派工与续作需求.md) §6.1 与[技术方向](../../版本/v1.6.2/需求说明/工作流编排与DeepSeekHarness插件/技术方案/插件并行派工与续作技术方向.md) §6.1。验证见 `tests/test_service_control.py`。

## 注入合并调度裁决器（2026-11-07）

创建直播 `ComfyQueue` 与短剧 `DramaQueue` 后，建立 `GenerationArbiter` 并登记两个来源，再把同一实例注入两边。两边队列线程在派发前通过它按队首提交时间裁决，唤醒对方也经它转发；未注入时队列仍可单独运行，隔离测试不受影响。

## 空闲主循环不再空转查库（2026-10-31）

控制循环空闲时改用 `polling_interval(..., idle=30)` 并无限等待 `Service.wake`；只有新会话、弹幕或播放确认才唤醒，不再定时访问 MySQL。有活动会话时仍按 0.1/0.5 秒推进。`Service.wake_all()` 通过 `wake_hooks` 通知订阅的后台队列；直播与短剧队列注册的是 `notify_change`，会置位 `session_dirty` 要求下一轮完整刷新，而不是只做远端对账。工作台状态计时仍使用默认 1 秒，不受影响。

## 短剧生成、参考库与导出（2026-10-31）

在短剧基础路由之后注册 `DramaQueue`（`/api/drama/queue*` 和 `/api/drama/segments/{id}/generate`）、`PromptReviewService`、`ReferenceWorker`（`/api/drama/reference/*`）和导出路由（`/api/drama/episodes/{id}/export`、`/api/drama/exports/{name}`）。`drama_queue`、`prompt_review` 和 `drama_reference` 实例挂在 `app.state` 供测试；生命周期与 ComfyQueue 一致，初始化在 Service 之后，停止时等待后台线程退出再关闭数据库。`PromptReviewService` 在启动时把中断的审核标记为异常，审核通过后调用短剧生成队列；短剧 MCP 路由接收队列、参考库和审核服务，支持查询审核记录、提交单条生成、取消、导出和抓取参考。直播 ComfyQueue 通过 `drama_active` 让路。

依据 [v1.1 短剧技术方案](../../版本/v1.1/技术方案/技术方案.md)。专项测试 `tests/test_drama_runtime.py` 和 `tests/test_drama_review.py`。

## 短剧路由（2026-10-31）

在 ComfyUI 路由之后注册 `backend.drama.api.create_router(service)`（前缀 `/api/drama`）和 `backend.drama.mcp_api.create_router(service)`（前缀 `/api/drama-mcp`），不新增端口、不改直播路由。新增 `DramaError` 异常处理器，统一返回 `{ok:false,error:{code,message}}` 和对应状态码；仍由本文件的安全中间件校验本机 Host/Origin 和写请求控制令牌。

依据 [v1.1 短剧技术方案](../../版本/v1.1/技术方案/技术方案.md)。专项测试 `tests/test_drama.py`。

## 审核全局并发调度注入（2026-11-11）

启动时创建唯一的审核调用调度器，读取 `review_ai_concurrency`（默认 50）、`review_ai_concurrency_max`（默认 100）和 `review_ai_overshoot_max`（默认 10），把同一实例同时交给提示词审核和阶段审核。两套审核的真实模型调用统一经此排队，矩阵包允许有限临时超出。调度器挂在 `app.state.review_scheduler`，关闭时在两个审核服务停止后释放；新增只读 `GET /api/drama/review-scheduler` 返回在途、排队和临时超出快照，不查数据库。启动时按 `app.interface_threads`（默认 200）放大同步接口线程额度，避免等待型请求在接口层排队。调度器不访问数据库，不新增定时查询。

依据 [AI审核全局并发调度方案](../../版本/v1.5/需求说明/AI审核并发调度/技术方案/AI审核全局并发调度方案.md)。验证见 `tests/test_review_scheduler.py` 及短剧审核回归。

## 短剧 MCP 调用日志注入（2026-11-10）

注册短剧 MCP 路由时传入一个零参取值函数，在请求发生时读取启动期创建的诊断实例（`app.state.diagnostics`），交给 `backend.drama.mcp_api` 记录每次技能读取、查询和写入的开始、完成与审核等待。路由注册时诊断实例尚未创建，因此使用惰性取值而不是直接传对象；诊断未创建时跳过日志，不影响工具调用。日志字段仍由诊断白名单过滤，不写 MySQL、不新增定时查询。

依据 [短剧MCP调用纠错与交付诊断需求](../../版本/v1.5/需求说明/MCP调用优化/业务需求/短剧MCP调用纠错与交付诊断需求.md)。验证见 `tests/test_drama_mcp.py`。

## 待机呼吸用途（2026-10-31）

导入批次创建接受`purpose=idle_breath`；批次更新或导入时未人工覆盖`allow_speech`的素材按`SILENT_PURPOSES`自动关闭允许说话。其他路由、校验与鉴权不变。

## 素材策划 MCP 接口（2026-10-29）

在ComfyUI路由之后注册`create_mcp_router(service, planning, comfy_queue)`，新增`POST /api/mcp/query`与`POST /api/mcp/write`，业务实现在`backend/mcp_api.py`，stdio桥为`backend/mcp_stdio.py`。这两个路由沿用本文件的Host/Origin检查与控制令牌，不额外监听端口，也不新增鉴权。依据[素材策划MCP接口需求](../../版本/v0.5/业务需求/素材策划MCP接口需求.md)，专项`tests/test_mcp_api.py`。

## 当前多提示词行为（2026-10-27）

新增提示词新增/独立编辑、单策划一致性检查与同批次多选后台检查API，全部复用原控制鉴权与业务异常处理。export 与 import-batch 支持 prompt_version_id；缺省兼容原入口，实际校验与后台生命周期交由 Planning/planning_variants。

依据：[多提示词与一致性检查需求](../../版本/v0.5/业务需求/多提示词与一致性检查需求.md)。验证使用隔离库、内存模型/队列替身及前端构建；真实模型、生成效果与目标机另验收。以下旧单提示词约定以本节为准。

## 当前行为（2026-10-26）

素材GET新增group_counts与abnormal筛选；启用读取Service统一阻塞原因，策划来源不再检查采用状态。新增单条/批量process接口及asset_ids交集；批量启用跳过状态已一致项。原check/cache接口兼容保留。删除沿用原活动会话和兜底保护，策划页复用同一入口。

依据：视频素材交互与统一处理需求及方案（doc/版本/v0.5）。既有段落中的策划采用门槛、折叠明细和分散检查按钮由本节覆盖。

## 素材批量处理与概览（2026-10-25）

新增`POST /api/assets/batch/check`、`/api/assets/batch/cache`、`/api/assets/batch/enabled`。三者共用`batch_scope_rows`，按`avatar_id`、关键词、用途、可用状态、情绪、启用筛选、批次、白平衡告警及可选`group_ids`重新解析素材范围，不接收前端素材编号清单，避免绕过筛选或陈旧勾选。批量检查逐条调用既有`check_asset`，单条异常只记入`failed`；批量缓存只对`needs_media_rebuild`命中的素材调用`retry_media`，已就绪缓存计入`skipped`；批量启停校验布尔值后逐条复用`enabled`，被拒绝原因放入`skipped`。`GET /api/assets`在原返回中增加`counts`（总数、已启用、待检查、待缓存、白平衡需复查），并把共用判定抽为`needs_media_rebuild`/`has_color_warning`。

白平衡诊断与告警不参与启用判断：`enabled`仍只校验导入失败、媒体就绪及策划采用等既有条件。批量接口按范围串行执行，长任务仍由后台流水线处理，不声称事务原子。

## 无人工策略确认与前端生产闭环（2026-10-25）

策划cards查询新增exclude_discarded布尔参数（默认false兼容旧客户端），新前端日常查询传true；stable batch_index及分页按过滤后的数据返回。import-batch兼容无body旧请求，支持新body {version}，通过ImportPrepare严格校验实体版本，幂等回执绑定请求版本。

策划成品enabled=true增加来源批次/当前策略修订、素材实际confirmed和planning_asset accepted检查；采用不隐式启用，普通外部素材原启用规则保留。未改控制鉴权、服务生命周期或真实生成配置。Planning/ComfyQueue的生产校验已取消人工confirmed_revision前置，仍完整校验当前内容及快照；接口替身闭环见tests/test_planning_production.py。


## ComfyUI后端队列

2026-10-25新增ComfyQueue实例与/api/comfyui路由，app.state.comfy_queue供隔离测试。生命周期在Service/Planning初始化后恢复队列，enabled且background时启动独立执行及显卡线程；停止时先等待ComfyQueue退出再关闭Service数据库。所有写接口沿用控制令牌和Origin/Host检查。前端接入见顶部更新；默认不启用生成，预检只读，真实提交及恢复未执行。依据[队列方案](../../版本/v0.5/技术方案/ComfyUI视频生成队列方案.md)，tests/test_comfyui.py验证接口及权限。

## 反向视频与策划上传（2026-10-25）

代码路径：`backend/main.py`。适用v0.5；依据《反向视频与策划上传需求/方案》。

POST /api/assets/{id}/reverse使用ReverseRequest严格字段验证，调用reversing.create只创建倒放任务、独立组并入队，沿用控制令牌与直播编辑锁；实际耗时处理在后台。既有import-batch/upload/cache路由复用，不新增视频生成外部接口。


## 当前场景与策划增量（2026-10-24）

场景POST/PUT接收appearance/background和编辑version，__legacy__为历史说明编辑标识；策划批次列表与卡片列表按数字人/当前场景隔离。既有模型调用仍由Planning管理，不在HTTP路由直接生成视频。

当前依据：场景与策划上下文需求/方案；专项tests/test_planning_scene_h3.py及既有回归。真实模型和目标机效果待验收。

人物人设图：GET/POST /api/avatars/{id}/images提供列表与单张原样上传，多选由前端逐张提交；GET /api/avatars/{id}/images/{image_id}/file在核对人物归属后返回原图及实际MIME，使用inline文件名响应。复用已有控制令牌，不调用参考姿态图片转码入口。依据[人物人设图上传方案](../../版本/v0.5/技术方案/人物人设图上传方案.md)，tests/test_avatar_images.py验证。

提示词管理入口：GET /api/prompts返回两套模板与辅助说明，PUT /api/prompts/{id}保存带版本的修订，GET history查最近50版，POST preview只做本地拼接，GET traces及单记录详情展示调用前消息快照。复用现有Host/Origin和写入控制令牌，不创建新模型或读取供应商密钥。id白名单与请求字段由prompts的Pydantic类型校验，业务ValueError沿用409。依据[提示词管理方案](../../版本/v0.5/技术方案/提示词管理方案.md)，专项tests/test_prompts.py；真实部署待验收。

代码路径：`backend/main.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

FastAPI路由、同源本机安全校验、事件补同步与管理静态资源入口。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

create_app可注入测试配置。lifespan只校验schema并初始化业务，不建表；生成本地令牌、驱动调度/诊断。提供avatar/playback-settings/model-services/voices/voices-roll/import-batches/assets/assets-endpoints/pose-states/sessions/messages/choreography-tests/records/events/playback/ack等API，dist存在时挂载管理页面。

## 验证与限制

本机Host与Origin校验，写接口验证x-control-token；开始/消息要求Idempotency-Key。对象接口只服务数据库引用checksum，不接受绝对路径。WebSocket握手令牌与seq补同步。批次默认覆盖、试听互斥、消息直接详情和事件时间/任务/会话筛选已接入。诊断导出保留计划选择证据；完整原文必须显式指定单任务及full_content=true。API测试通过；所有变更接口的通用幂等及完整查询UI尚未完成。

WebSocket握手必须为对象、token为字符串、after为非负整数；畸形输入以1008关闭，不抛未处理类型异常。Origin与HTTP一致接受同端口127.0.0.1/localhost。已有非法握手和两次连接按seq只补新事件的测试。新增`/api/voices`目录、`/api/voices/roll`抽卡与`/api/voices/preview`试听接口；试听会按当前TTS服务配置调用本地8771服务，并把`X-Voice`/性别/年龄/口音/seed等实际标签回传到响应头；未配置时模拟模式返回测试音。


pool-options 返回 `purpose` 和 `allow_speech`，供后台筛选初始待机动作和显示自动候选数量；不再返回 lip_ready 作为选材门槛，仍仅列出已启用、非导入失败/已移除素材。sessions/check 的诊断 ok 不再决定是否允许开始，新增 can_start 与 warnings；未检查不拒绝开始或恢复。

视频组API新增`POST /api/video-groups/batch`，接收ids、avatar_id和共享字段，批量修改用途、类别、说明、情绪、首尾姿态与允许说话但不改组名；`/api/assets`新增`batch_id`筛选，供上传结果“只看本次上传”。`PUT /api/import-batches/{id}`的批次默认字段增加description和allow_speech，写入批次默认值供后续导入使用。

素材策划新增`GET /api/planning/cards`，按当前人物跨批次返回策略卡片和关联成品，支持q/status/purpose/category/emotion/batch_id/has_asset筛选及分页；沿用既有控制鉴权，只读不触发模型。

姿态新增`PUT /api/pose-states/{id}`，可更新名称和说明，校验当前人物、名称长度和重名；说明变化不撤销素材确认或启用。`GET /api/planning/cards`与素材策划列表配合，固定批次时按当前对话展示策略/视频。


task.video通过既有对象引用授权接口返回video/mp4；HTTP仍只开放数据库实际引用的checksum，不接受客户端任意绝对路径。sessions/current增加idle_clips、task_error和queues，供真实待机视频、可见错误及回答/语音/渲染队列展示。`/api/live-media`首块（index=0）使用`model_cold_start_seconds`（默认90秒）代理MuseTalk fMP4，后续块使用`model_first_chunk_seconds`（默认30秒）；此前首块也用30秒，MuseTalk冷启动超过30秒时代理截断HTTP流，工作台报`InvalidDataError`并触发整体fault。


## 真实语音试听

/api/voice-preview在真实模式经当前TTS工厂与SpeechModels生成预置音色音频，支持请求中的voice_params以试听未保存风格；模拟模式保持测试音。/api/voices/preview同时支持Qwen抽卡及MiMo文字设计，失败通过finally释放试听互斥，客户端构造失败不会占锁。X-Voice等非ASCII元数据编码为百分号形式；既有ASCII与已编码值不重复编码。X-Simulation反映实际运行模式，预置与设计接口不创建互动任务。MiMo API配置和缺Key失败/重试已离线验证。

## 逐句提前开播与阶段诊断（2026-10-17）

任务详情包含model_calls与阶段事件。新增受控POST /api/playback/metrics，仅接收当前epoch/任务、合法句段和三类有限非负耗时；每句每类只记录一次，旧任务回报不落库。事件接口优先返回JSON recorded_at，诊断导出允许阶段、耗时与句段编号。关闭时先shutdown生成线程，拒绝迟到写入后再释放数据库。

## 播放设置接口（2026-10-18）

新增GET/PUT `/api/playback-settings`，读写全局尾段加速上限`fit_speed_max`。请求体由`PlaybackSettings`校验为1.0～2.0；GET在实体缺失时返回配置默认1.3。该接口不直接改写任务，保存后由Service在接纳下一条任务时冻结进`snapshot.fit_speed_max`，现有任务保持原值。管理页面新增“播放设置”页使用这两个接口。


## 流式与动作完整性修正（2026-10-17）

GET /api/live-media/{task_id}/{index}也强制本地控制令牌，验证epoch、活动会话、已接纳current/next任务与实际lip_job引用；仅代理服务端已冻结配置的口型视频轨，不接受任意上游URL。响应无缓存，客户端断开/读取超时后释放HTTP上下文。播放decode_startup指标落buffer_ready_at，区分元数据提交与实际可播缓冲。

诊断导出与JSONL转发白名单保留经过PlayerState校验的player_state，以及played_pts/end_pts/ack_age_ms；不开放任意客户端字典或原文。

live-media代理将timeouts.model_first_chunk_seconds传入stream_bytes，保持代理与工作台开流/缓冲配置一致；不新增任意客户端上游或超时参数。

## 待机选择上报与预取指标（2026-10-18）

新增`POST /api/playback/idle`（模型IdleSelection）：仅接受当前会话epoch，校验素材仍为已启用、可用的待机片段，记录`playback.idle_selected`及起止/时长，供重放实际待机选择。`/api/playback/metrics`由只接受current任务改为接受current或next任务，使工作台在当前句播放时预取/预解码下一句仍能回报阶段耗时；服务端仍按键去重并拒绝旧代次。

`/api/objects/{checksum}`的MIME识别新增`proxy`为`video/mp4`；素材数据中出现代理校验值时正确返回视频类型。编排测试的`sources`优先返回代理对象地址，使预览与实际运行时使用同一25fps文件。对象引用校验改为在数据库中按允许的记录类型/状态和JSON文本一次筛选，只加载命中的记录，不再为每次缩略图或视频分片请求加载并序列化整张实体表。

新增`POST /api/assets/{id}/cache`重新排队转码/口型缓存，供失败或中断后重试。`/api/pool-options`只返回`media_ready`的素材，`/api/assets/{id}/enabled`在媒体或口型缓存未完成时拒绝启用。

## 多数字人档案（2026-10-18）

上传接口只接受ASCII字母数字`item_id`作为重试键（中文文件名不作为内部编号），但`file.filename`原样传给Service作为中文显示名来源；对象存储使用checksum，不使用用户文件名作路径。创建导入批次时写入`import.batch_created`事件，记录批次和实际`avatar_id`。更新批次默认值（`PUT /api/import-batches/{id}`）时合并`defaults/auto_enable`并保留已有`avatar_id`，不能整体替换批次数据，否则前端“仅补充未修改字段”会把归属清空并让素材回落到默认数字人。API元数据响应（对象和live-media除外）增加`Cache-Control: no-store`，防止数字人、素材等列表被浏览器缓存后继续按旧归属显示；管理页面HTML增加`no-cache`，重建后每次重新验证并加载新的哈希脚本。新增`GET /api/avatars`、`POST /api/avatars`、`DELETE /api/avatars/{id}`。新增`GET /api/avatars/{id}/resolutions`，返回默认预设和当前数字人源视频去重后的自定义分辨率及素材数量；新增`POST /api/avatars/{id}/resolution`，由`ResolutionSetting`校验预设或`custom:宽x高`并调用`Service.set_resolution`，返回实际分辨率、排队素材数和是否复用已就绪变体。`/api/pool-options`返回`purpose`，供后台筛选初始待机动作（待机/衔接）。`DELETE /api/assets/{id}`按自动候选重新计算移除后的待机/说话集合，移除会破坏兜底回路时拒绝。`GET/PUT /api/avatar`、`/api/assets`、`/api/pool-options`、`/api/pose-states`、`/api/sessions/check`接受可选`avatar_id`查询参数，缺省时由Service选择活动会话人物或默认人物。`POST /api/import-batches`在请求体中冻结`avatar_id`；`POST /api/sessions/start`接受可选`StartSession`请求体，把所选数字人写入会话。`POST /api/pose-states`和批次姿态默认值校验归属；`DELETE /api/assets/{id}`按素材自己的数字人重新计算自动候选，而不是固定使用默认人物。`/api/choreography-tests`的`TestPlan.avatar_id`限定本次测试的姿态、素材和自动候选，且不把`avatar_id`传给编排器。删除接口在会话期间返回409；创建重名或删除最后一个数字人同样失败。

## 视频组与加权评分（2026-10-19）

新增GET/POST video-groups、PUT video-groups/{id}、POST assets/{id}/group，素材查询支持group_id，批次可固定上传目标组，组归属与编辑由Service校验；批次更新同步单视频组，禁止造成多成员规则分歧。pool-options保留视频id兼容并附group_id/group_name，前端按组展示初始待机。编排测试使用当前评分设置；诊断白名单增加组/评分/待机choice证据，仍不导出凭据。

依据：[视频组与评分调度](../../版本/v0.5/技术方案/视频组与评分调度.md)。验证见tests/test_video_groups.py及既有核心/流式回归；运行环境初始化及真实播放仍待执行。

## 直播平台接收与输出（2026-10-19）

新增LiveInputs单所有者与退出清理；/api/live-inputs和/live-records提供配置、连接与礼物/来源分页。/api/streaming/settings读写两平台脱敏输出设置，POST resolve仅在本机令牌和正常会话下返回一次私有目标。新凭据入口的422去除Pydantic原始input防回显。真实平台权限待验收。

## 素材策划API与生命周期

create_app持有Planning实例并暴露app.state.planning；服务初始化后恢复未完成策划状态，关闭时先停止策划工作再关闭服务资源。/api/planning提供人物批次分页/保存/详情、异步消息、卡片版本编辑/状态、历史/导出、成品上传准备与验收。写操作沿用控制鉴权；消息与上传准备要求Idempotency-Key，编辑要求version。请求结构在planning.py定义，异常沿用统一处理；不会通过策划接口自动触发TTS或外部视频服务。tests/test_planning.py覆盖鉴权、路由与状态流程。


## 场景与白平衡

场景接口提供列表、新建/改名、人物场景选择及整组素材归类；white-balance接口显式重校准，单条检查、批次修改、参考图首次补齐均可自动提交首次校准。姿态/视频组/素材按所选场景隔离，assets支持color_warning筛选及当前查询告警数。avatars附当前scene_id/scene_name；开播核对客户端看到的scene_id。旧Avatar请求省略场景时沿用已有选择；所有写入口沿用本机令牌与会话只读。

依据同版《场景与素材白平衡方案》，验证及边界见《白平衡验证报告》。真实目标机及MuseTalk缓存性能未验收。

## 自定义采样位置

POST /api/assets/{id}/white-balance保留无请求体重试，携带centers的旧独立改点请求返回409。POST /api/avatars/{id}/scenes/{scene_id}/white-balance使用WhiteBalanceSettings设置四个统一位置，委托save_scene_sampling核对人物/场景、展示图校验和、会话锁及在制状态后批量排队；历史场景路径__legacy__映射空scene_id，缺少centers返回409，坐标格式错误返回422。

素材查询可同时使用batch_id、group_id与color_warning，保持当前场景隔离。姿态新建与更新都只在同人物同场景内检查名称唯一，允许不同场景使用同名动作并编辑其说明。

## 白平衡人工处理接口

POST /api/assets/{id}/white-balance/review使用WhiteBalanceReview，传version及current/original，委托review_color保存人工选择或排队原色处理。现有enabled入口不新增白平衡门槛，仍检查导入失败、媒体就绪及策划采用等；人工处理不修改这些门槛。assets的color_warning筛选/计数改为未人工接受的告警，普通列表保留诊断和color_review字段。409表示会话只读、过期或处理状态冲突，422表示输入格式不合法。


## 换图后使用最新参考图

姿态换图接口跳过removed视频，防止逻辑删除的素材复活；相关策划通过Planning.current_refs同步新首尾图，保留状态和文字修订。其他端点已无效的历史策划不阻断换图保存，下次生产仍拒绝缺图。不会改写已提交任务快照。


## 自动校正通过后的人工处理提示

has_color_warning改为调用Service.needs_color_review。顶部counts.color_warning、color_warning_count、白平衡告警筛选、available/abnormal及批量范围采用同一语义；自动已应用/无需校正的参考图诊断提示不再计作本视频未处理异常，已人工接受仍排除。不重校色、不改启用。

批量处理新增force严格布尔参数，true必须显式传非空asset_ids/group_ids，不能以空选择触发全库。选中项继续与当前筛选及人物/场景取交集，逐项记录processed/failed。GET assets的force_process_supported能力标记供前端阻止向旧后端提交会被忽略的force。普通请求保持兼容。

统一批量更新：POST /assets/batch/process的queue:true需要Idempotency-Key，范围解析后调用asset_updates.submit返回持久化批次回执；queue类型严格校验，省略保留旧客户端直调。GET /assets/update-queue读取真实状态、批次进度及历史；GET assets增加update_queue_supported能力标记，防止旧后端忽略新参数。force的显式选中要求和筛选交集仍适用。


## 多素材口型子流

受控live_media接口新增可选整数part，仅索引已接纳media_chunk.lip_parts；负数、越界和缺失列表拒绝，仍校验控制令牌、当前/next、代次与会话故障状态。无part保留lip_job单流行为。不得将客户端参数作为上游job或URL。专项测试验证旧代次/缺令牌拒绝及part映射。


## 原声独立保存与补齐接口

PUT /api/assets/{id}/original-audio按OriginalAudioEdit版本、停播及源文件存在检查保存视频级资料，写本地运行事件/旧元数据，不触发媒体或口型重建。POST /api/assets/original-audio/backfill限当前人物/场景、停播后补齐。沿用控制鉴权、Origin/Host约束与原事务处理；旧版本或已移除视频明确失败。

依据：[原声控制方案](../../版本/v0.5/技术方案/原声标记与播放控制方案.md)。验证以相关隔离回归和前端类型/构建为准；真实设备、模型声音和目标机听感待验收。


## 网页直接启动与窗口复用

新增POST /api/workbench/open，通过app.state.workbench_launcher调用固定启动器，沿用Host/Origin/本机令牌限制。存储故障状态仍可打开工作台查看，不调用service.unlocked，不修改会话或触发模型。

依据：[开发部署说明](../../版本/v0.5/技术方案/开发部署说明.md)。输入输出、依赖和异常按上文入口约定；18项启动/稳定性回归通过，前端类型/构建通过，真实Windows前台展示及目标机待验收。

## 口型缓存诊断与释放API

新增GET /api/lip-cache（当前服务完整远端清单及本库绑定）、GET /api/lip-cache/bindings（只读本库状态，服务离线也可查看）、POST /api/lip-cache/reconcile（至多执行一个安全引用释放/未知结果恢复）。复用现有本地控制令牌保护；不接受任意key或服务URL来删除，操作对象只来自平台已登记绑定。模拟模式不查询/删除真实缓存；远端无能力明确失败。已按迁移后服务源码快照对齐实际字段，待运行服务联调；接口暂未新增前端页面。


## 队列控制与故障诊断（2026-10-27）

GET /api/assets/update-queue新增request_key查询持久回执；POST /api/assets/update-queue/control提供pause/resume/stop，显式job_ids或all，由AssetUpdates严格校验并持久化。复用本地控制令牌，不增加模型或服务启停接口。

## 日志、轮询与策划读取增量（2026-10-28）

后台JSONL转发只读取RuntimeEvents，不再轮询业务events表；本地错误进入原持久化故障路径，恢复先探测本地待重试提交，spool重放按event_id只进本地。事件API/WebSocket、详情及诊断导出调用Database.events；详情合并本地playback_metrics/最新player_state，指标接口不再将耗时写进任务JSON，仅首次decode_startup保存业务buffer_ready_at。后台sleep通过polling.interval按active/current/准备队列返回1秒/500ms/100ms，维护与媒体时钟不变。旧MySQL events仅只读兼容查询，新事件不再写入。

依据当前v0.5[日志与轮询方案](../../版本/v0.5/技术方案/运行日志与轮询优化方案.md)及[策划工具方案](../../版本/v0.5/技术方案/策划多轮文稿读取方案.md)。隔离回归及专项验证，MySQL无运行日志写入的现场确认、供应商function支持和目标机长时效果待验收。


## 视频链接入

增加视频链列表、创建、版本更新、草稿检查、目标时长试编排及软删除API，复用控制鉴权和会话写锁。pose-states支持include_chain=false，创建／更新严格布尔专用类型并检查普通组引用；pool-options不展示专用素材。试编排不调用TTS，返回帧时间线和底片对象供浏览器静音预览。

依据：[视频链方案](../../版本/v0.5/技术方案/视频链方案.md)。开发专项与隔离回归见当前版本实施状态；真实模型、真实人物接缝及目标机持续运行仍需验收。

## 删除视频联动正反成员（2026-11-01）

`DELETE /api/assets/{id}`改为调用`Service.reverse_pair`和`remove_assets`，同一事务内移除该视频及其正向/反向成员，返回`removed_ids`；同组其他视频保留。活动会话未结束或移除后兜底回路不成立时整次拒绝，不写删除事件。

## v1.2 剧情剪辑路由（2026-11-07）

注册 `backend.drama.edit.create_router`（`GET/PUT /api/drama/episodes/{id}/edit-timeline` 与 initialize/sync）和 `backend.drama.edit_export.create_router`（`POST .../edit-export`、`GET /api/drama/exports/{name}`）。两者沿用现有 DramaError 处理器与本机安全中间件，不新增端口或鉴权，也没有新增定时查询。依据 [v1.2 剧情剪辑需求](../../版本/v1.2/业务需求/剧情剪辑需求.md)，专项测试 `tests/test_drama_edit.py`，路由覆盖见 `tests/test_drama_api_full.py`。

## v1.2 语言模型与创作审核路由（2026-11-04）

启动时在 `Service.initialize()` 后执行一次语言模型配置迁移，注册 `/api/llm`、四阶段审核、声音方案路由，并把同一个 `StageReviewService` 实例同时交给 REST 与短剧 MCP，保证审核队列一致。关闭时停止审核线程。新增路由不影响直播原有路由和启动顺序。

## v1.4 审核问题库路由（2026-11-09）

启动时创建 `IssueService` 并同时交给 `StageReviewService`（回归确认写回、矩阵新发现落库、未关闭清单注入）和短剧 MCP（问题查询、提交修改声明、合并申请动作），注册 `/api/drama/issues*` 后台 REST 入口。问题复用 `entities` 表不建新表；关闭与合并裁决只在后台 REST，MCP 不能关闭问题。专项测试 `tests/test_drama_issues.py`。

## v1.5 建议库路由（2026-11-11，阶段 1—5）

启动时创建 `SuggestionService`，注册 `/api/drama/suggestions*` 后台 REST 入口，并把同一实例以 `suggestions` 注入短剧 MCP 的独立 `suggestion` 工具和 `StageReviewService`。阶段审核据此写入建议线矩阵产出、读取未确认清单、执行建议回归并统计 P0 放行阻断。建议复用 `entities` 表不建新表，与问题库分开统计。专项测试 `tests/test_drama_suggestions.py`、`tests/test_drama_dual_line.py`。

同一启动阶段在语言模型迁移后执行一次规则题材分类迁移：旧项目范围按迁移时点项目分类去重转换，异常关联整条标为待迁移确认，已保存新分类的规则跳过。该迁移幂等，只在启动时读取一次，不新增定时查库。随后执行一次 H3 提示词技能转文档迁移：把 `short-drama-h3-prompt` 及其直接子技能改为写提示词必读规则，正文与附属文件原样合并保留，原技能快照写入历史；已转换记录跳过，重复启动不重复追加。

## v1.6 审核流程配置注入（2026-11-18）

`create_app` 启动时调用 `review_flow.load_review_flow(config)` 读取 `config/review-flow.json`，再 `stage_review.set_active_flow(flow)` 设为活动流程，并把同一实例以 `flow=` 注入 `StageReviewService`。文件缺失时使用内置默认并告警；配置非法时抛出 `ValueError`，启动直接失败，不静默回退；只在启动时读取一次，不做热加载或定时查库。测试 `tests/test_review_flow.py` 覆盖加载、校验与默认值。

## v1.6.2 项目资料与工作流

正常后台启动时，在规则迁移的同一事务读取[知识中心使用](../../版本/v1.6.2/提示词/知识中心使用.md)，交由 DramaService 检查登记。已有同名、同编号、已移除或停用的记录均不覆盖。缺少随包文件时跳过登记。关闭后台任务的隔离服务不自动登记。
