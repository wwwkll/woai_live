# schemas.py - 用Pydantic定义接口请求模型与字段边界

代码路径：`backend/schemas.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

Pydantic业务输入模型与边界校验。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

Avatar、Service、AssetEdit、PlaybackSettings、VoicePreview、VoiceRoll、VoiceDesignPreview、Message、TestPlan、PlaybackAck拒绝未知字段，裁剪字符串；约束人设/文本长度、记忆轮数、速度、情绪和测试时长。PlaybackSettings当前只有`fit_speed_max`，限定1.0～2.0，作为语音结束后底片尾段的本地加速上限。Avatar新增voice_mode（preset/design）与voice_params；设计音色时voice保存拼好的指令文本。VoicePreview限制200字与四种情绪；VoiceRoll只接受seed与占位参数；VoiceDesignPreview接收试听文本与参数。AssetEdit可携带manual_overrides；`purpose`接受idle/idle_breath/interaction/transition四值，待机呼吸沿用同一严格输入模型，是否静音等默认项由Service/上传流程决定。实际引用、会话锁、裁剪有效性由Service进一步校验。

## 验证与限制

Message空白/超长、冻结配置及API非法请求均有测试。AssetEdit新增`loop_start`、`loop_end`、`safe_ends`与`advanced_confirmed`，仅声明人工标记的内部循环区间和安全结束点候选；区间合法性、至少一帧、与裁剪变化后的确认失效由Service校验，编排器只在`advanced_confirmed=true`时使用。Service新增可选`render_fps`（12/25），IdleSelection用于待机选择上报。


Service.provider新增mimo_tts，模型名与HTTPS基础地址由业务服务进一步校验。VoicePreview增加可选voice_params字典，用于未保存的音色风格试听；MiMo仅接受description/instruct文本，拒绝本地抽卡参数。MiMo设计音色可将voice留空，实际描述保存在voice_params.description，音色模式及服务版本仍随任务冻结。对应API迁移与参数校验有离线回归，MiMo预置模型已通过本机真实短句播放，设计模型仍仅离线验证。

## 逐句提前开播与阶段诊断（2026-10-17）

PlaybackAck可选chunk_index用于逐句消费边界校验；PlaybackMetric限制阶段为playback.fetch、playback.boundary_wait、playback.decode_startup，耗时必须有限非负，句号索引0～7。旧整条播放器消费确认兼容，但逐句客户端必须按顺序回报chunk_index。


## 流式与动作完整性修正（2026-10-17）

PlaybackAck新增buffering布尔字段，只声明有限同步缓冲状态，不增加已消费位置。chunk_index和累计PTS的原校验继续生效；缓冲仍受超时和代次约束。

GFPGAN配置：Service.gfpgan为可省略的严格布尔字段（None表示本次未提交），不接受字符串或数字代替布尔；服务类别限制在Service.save_service执行，旧客户端省略字段兼容。

PlaybackAck.player_state为可省略PlayerState结构，包含固定实现revision、pid、提交/基准采样、设备微秒钟、视频供给、局部PTS、缓冲、停滞时间、设备状态、解码结束及队列长度。数值校验非负（设备枚举除外），队列0～50；拒绝额外字段。旧客户端省略兼容，新工作台需配套新控制服务。

## 多数字人档案（2026-10-18）

新增`AvatarCreate`，只含1～30字名称并去除首尾空白，供新建数字人；新增`StartSession`，可选`avatar_id`（≤64字符），省略时由Service使用默认数字人。`TestPlan`新增可选`avatar_id`，用于把编排测试限定到某个数字人的姿态、素材和自动候选；API在传给编排器前移除该字段。

`Avatar`新增`initial_idle`（默认空，≤64字符）和`render_resolution`（`original/1080p/720p/540p`，默认1080p），分别用于初始待机素材和统一转码分辨率。新增`ResolutionSetting`请求体，与`avatar.render_resolution`共用正则：允许四个默认预设或`custom:宽x高`（宽高2～5位数字），供`POST /api/avatars/{id}/resolution`校验；自定义宽高是否来自该数字人源视频由Service进一步检查。`idle_pool/speaking_pool`保留以兼容旧记录和客户端，上限放宽到1000；运行时由Service按已启用素材自动派生，后台不再要求用户提交具体池成员。

## 视频组与加权评分（2026-10-19）

新增ScoreWeights/SelectionWeights，分别配置group/video的llm/freshness/duration，默认60/25/15，有限0～100且每阶段总和>0，拒绝未知字段。PlaybackSettings增加selection_weights；TestPlan支持group_id；IdleSelection增加selection_id和choice证据用于去重与审计。既有请求缺字段按兼容默认补齐。

依据：[视频组与评分调度](../../版本/v0.5/技术方案/视频组与评分调度.md)。验证见tests/test_video_groups.py及既有核心/流式回归；运行环境初始化及真实播放仍待执行。


## 场景与白平衡

Avatar增加可兼容的scene_id；AssetEdit.scene_id省略时保留旧归属，跨场景移动必须走整组归类接口；StartSession接受可选scene_id以校验开播时所见场景。字段存在性不表示引用合法，归属和锁由Service/Materials核验。

依据同版《场景与素材白平衡方案》，验证及边界见《白平衡验证报告》。真实目标机及MuseTalk缓存性能未验收。

## 自定义采样位置

WhiteBalanceSettings为白平衡可选请求体：centers为四组坐标或None，复用regions校验；pose_id及64字符reference_checksum用于防止旧图点击提交。非法坐标422，引用一致性由Service返回409。

WhiteBalanceReview为单视频人工处置输入：version为≥1整数，mode仅current/original，继承Strict拒绝未知字段；不支持force增益或忽略其他就绪门槛。实际文件、会话、版本和在制检查由Materials完成。测试见test_color_matching.py人工处理用例。


## 原声字段契约

OriginalAudioFields供AssetEdit与策划Script复用has_original_audio严格bool/null、最多四种不重复原声类型和≤500字描述；有原声必须有类型/描述，无原声不能有类型。OriginalAudioEdit增加实体version；来源由服务端赋值，不允许客户端伪造确认来源。

依据：[原声控制方案](../../版本/v0.5/技术方案/原声标记与播放控制方案.md)。验证以相关隔离回归和前端类型/构建为准；真实设备、模型声音和目标机听感待验收。


## 视频链接入

AssetEdit增加严格bool的chain_only，缺省false；与允许对口型独立。组共享字段通过同模型校验，链自身严格输入模型定义在video_chains.py。

依据：[视频链方案](../../版本/v0.5/技术方案/视频链方案.md)。开发专项与隔离回归见当前版本实施状态；真实模型、真实人物接缝及目标机持续运行仍需验收。
