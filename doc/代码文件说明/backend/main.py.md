# main.py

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

`/api/objects/{checksum}`的MIME识别新增`proxy`为`video/mp4`；素材数据中出现代理校验值时正确返回视频类型。编排测试的`sources`优先返回代理对象地址，使预览与实际运行时使用同一25fps文件。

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

POST /api/assets/{id}/white-balance兼容无请求体的既有重试，新增可选WhiteBalanceSettings传入自定义位置及参考图来源；沿用活动会话只读检查，委托request_color校验和排队。

素材查询可同时使用batch_id、group_id与color_warning，保持当前场景隔离。姿态新建与更新都只在同人物同场景内检查名称唯一，允许不同场景使用同名动作并编辑其说明。
