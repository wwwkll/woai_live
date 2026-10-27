# test_core.py

媒体隔离回归：test_simulation_storage_isolated_and_maintenance_keeps_foreign_objects验证--simulation使用独立对象/缓存目录，并构造共享目录中超过24小时、在当前空库无引用的对象，定时维护仍保留其字节。测试只在pytest临时目录执行，覆盖本次跨数据库误删风险，不使用正式媒体。

代码路径：`tests/test_core.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

开发模拟核心的自动化回归与真实文件处理验证。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

覆盖独立数据库隔离、图回路和20秒时长、路径映射、BlobStore边界、共享环及跨进程spawn、控制帧、API同源令牌、候选幂等与过期、配置冻结、暂停/结束/故障/重启、真实合成MP4导入与裁剪、凭据掩码、日志脱敏轮转、独立表演调用。

## 验证与限制

测试数据库使用data/test-随机编号，模型用MockModels；文件与数据库只在项目或测试临时目录。68项通过；其中两项用间接参数开启真实后台循环，分别验证从MP4上传到记录汇总的模拟API流程，以及事务故障注入后的停止/回填/显式恢复。其余新增覆盖逐素材速度、源帧裁剪、非法协议/模型类型、槽位长度、故障已播范围和迟到生成。JUnit报告生成于data/test-results/expanded.xml，详细证据见doc/版本/v0.5/测试报告.md。不连接其他项目MySQL、不运行GPU，不证明真实人脸、音色、设备时钟或30分钟性能。


2026-10-17 配置预警策略回归：空安装允许创建会话并返回预警；10秒未检查、未确认、lip_ready=false 的已启用视频可进入说话编排，未允许说话仍排除；真实模式素材检查不调用GPU、不要求口型准备、保留启用并返回预警，开始/暂停/恢复均可执行。原超长素材检查用例改验预警。


真实媒体桥新增使用实际24fps合成MP4、TTS/MuseTalk替身的全流程：校验25fps源帧编排、音色透传、视频对象MIME、就绪不冒充已播及消费确认后完成。VideoFrames测试覆盖四帧队列、时间消费、代次取消与文件关闭。MySQL时间舍入用例将实体created改为过早值，验证精确received_at仍能接纳；原TTL测试同步更新JSON接收时间。模型替身不等于真实GPU验证，实机结果见版本测试报告。


真实文件桥回归刻意将实际48帧的视频元数据误记为49帧，断言生成快照按视频轨修正并在degraded记录原因，覆盖真实002旧元数据导致末帧越界的问题。


尾帧对齐回归验证后端少一帧时补最后画面到计划末尾，并拒绝缺三帧的结果；没有延长、重复语音或提前完成任务。


MiMo扩展覆盖模型服务保存、跨提供商不沿用密钥、目录随模型切换、禁止云端抽卡、音色版本迁移、缺描述拒绝、缺Key错误释放试听锁、两种真实试听路由与检查。真实文件媒体桥以Qwen/MiMo分别参数化，验证工厂构造参数、TTS→MuseTalk→MP4和播放确认；云端/模型均用替身，HTTP契约单独见test_mimo_tts.py，不将离线测试算作MiMo真实效果验收。

## 逐句提前开播与阶段诊断（2026-10-17）

Windows隔离数据库删除前回收循环引用并dispose连接，避免已结束请求遗留SQLite游标造成WinError32；不改变生产凭据加密或把DPAPI改成明文。

## 视频编排需求回归（2026-10-17）

新增8项编排/模型请求回归：默认/仅情绪说话只在调用方传入的说话候选中选择，不在候选内的互动素材不会被当作可重复底片；明确非默认类别可让互动素材执行一次；情绪在候选内作为偏好；同意图优先减少入口/出口过渡段；无效精确编号写入“指定素材无效”，最近3片段窗口影响首选；累计使用次数少的候选优先；任务接纳快照包含说话候选优先的小动作目录。2026-10-18 起 Service 自动传入候选，测试中的显式候选参数仍用于验证编排器边界。另以MockTransport验证DeepSeek请求携带actions。测试不调用真实LLM，不能证明模型稳定按目录指定素材。

## 内部循环、安全结束点与口型帧率（2026-10-18）

新增内部循环回归：已确认区间时单条短素材可覆盖长语音，源帧只在区间帧内回绕；未确认时仍按完整片段合法复用。安全结束点回归：短语音只在人工标记且不小于语音需求的最小位置结束，未标记或未确认时保留完整动作。API回归验证高级切点未确认时409、合法区间持久化、越界终点拒绝，以及修改裁剪会清空循环/安全点/高级确认和端点确认。口型服务测试断言任务冻结的`render_fps`为12或25并透传到提交options，不证明真实12fps画质或加速效果。

## 任意视频导入与缓存流水线（2026-10-18）

新增23fps MP4与24fps MOV导入回归：导入返回`media_state=queued`，后台流水线完成后`proxy`为25fps、`frame_count`按25fps重算，`source_fps/source_frame_count`保留原片信息。新增导入→转码→缓存回归：替身MuseTalk的`prepare_avatar`被调用，素材从`queued`经过`transcoding/caching`到达`ready`，记录缓存key并保留`source_fps=24`；未缓存的发声素材不会被视为可用。测试使用真实小MP4和替身缓存客户端，不调用GPU/MuseTalk。2026-10-27修订03起口型缓存在GPU线程异步完成，该用例在`process_media`后增加`eventually`等待收尾再断言ready，断言内容不变。

## 先进先出与媒体代理期限（2026-10-18）

`test_expiry_oldest_first_and_freeze`验证最早候选被接纳后不因更晚消息替换，更晚候选才受60秒过期影响；`test_skip_does_not_generate_audio_then_selects_next_candidate`改为先处理较早的skip、再生成下一条候选。`test_live_media_first_chunk_uses_cold_start_timeout`用替身`LocalLipSync`断言`/api/live-media`首块使用`model_cold_start_seconds`、后续块使用`model_first_chunk_seconds`，防止MuseTalk冷启动时代理提前截断fMP4流。测试不调用真实MuseTalk。

## 播放设置（2026-10-18）

新增`test_playback_settings_validate_and_freeze_into_task_snapshot`：默认尾段加速上限为1.3，`PUT /api/playback-settings`可保存1.25，越界2.5返回422；随后创建会话和任务，断言新任务`snapshot.fit_speed_max=1.25`，验证设置只影响后续接纳任务。

## 多数字人档案（2026-10-18）

新增`test_resolution_presets_reuse_variants_and_keep_original`：导入720×1280竖屏视频，断言默认1080p代理为608×1080；`/api/avatars/avatar/resolutions`返回自定义`custom:720x1280`且计数为1；非来源自定义`custom:100x100`返回409；切到自定义720×1280后代理为720×1280；再切原始分辨率，`variant_states`同时保留1080p、original和custom；切回1080p时`queued=0`且代理校验和与首次1080p一致。切换前先启用素材，切换后等待新变体就绪，断言素材自动恢复为启用状态。测试使用真实小MP4和隔离SQLite，不证明真实MuseTalk多分辨率缓存耗时。

新增`test_auto_candidates_and_initial_idle`：在默认待机素材外增加 A→B、B→A、衔接和互动素材，保存人物时故意提交旧池值，断言服务端自动派生待机候选（含衔接）和说话候选（含允许说话的互动），`/api/pool-options`返回`purpose`；把初始待机设为互动素材返回409，设为B→A待机素材后开始会话，会话入口变为B且`status.initial_idle`返回该素材。测试使用隔离SQLite，不证明真实素材视觉连续性。

新增`test_upload_batch_assigns_asset_to_selected_avatar`：创建第二数字人后以其`avatar_id`建立导入批次，先调用批次默认值更新接口（模拟前端“仅补充未修改字段”），断言返回仍保留`avatar_id`；再上传视频并等待媒体就绪，断言素材只出现在第二数字人的素材列表，默认数字人列表不增加。该用例复现并防止“更新批次默认值清空归属导致素材回落到测试数字人”的缺陷。

新增`test_chinese_asset_name_uses_ascii_code`：以“中文测试素材.mp4”导入，断言显示名和原文件名保留中文、只读编码以`VID-`开头且全ASCII；等待媒体就绪后改为中文名称，断言编码不变、列表可按中文搜索。测试使用真实小MP4和隔离库，不证明含中文项目路径或第三方模型元数据。

新增`test_multiple_avatars_isolate_data_and_freeze_session`：默认数字人保留seed数据；新建第二数字人后素材列表隔离、默认姿态归属正确，重名创建409；以第二数字人开播时会话`avatar_id/avatar_name`和`/sessions/current.avatar`一致；运行中修改名称返回409，删除正在开播数字人返回409；结束会话后可删除，且删除最后一个数字人返回409。测试使用隔离SQLite与模拟模型，不证明真实MySQL存量回填或真实素材隔离。

单条素材检查回归同时验证不可解码的测试对象产生辅助识别失败预警，仍保持检查可用和原有启用授权；预警数随新增识别提示由两条变为三条。

新增`test_pose_description_can_be_updated`：更新姿态名称和说明并验证持久化，创建另一姿态后尝试重名被拒绝；说明变化不触发素材确认或启用。全量回归326通过、7跳过。

## 视频组与加权评分（2026-10-19）

动作目录断言改为单视频组的稳定组id；跨片段随机路径验证语音区间长度（speech_end-speech_start）而非假定前导静音一定为0，仍验证可达、速度合法与种子可重现。

依据：[视频组与评分调度](../../版本/v0.5/技术方案/视频组与评分调度.md)。验证见tests/test_video_groups.py及既有核心/流式回归；运行环境初始化及真实播放仍待执行。

模型决策现在由Service统一严格校验。部分消费后设备故障的测试替身使用目录内普通说话分类，继续验证只保留完整已播句，不以空action绕过模型输出协议。

开播检查用例覆盖编排测试/音色试听占用与实际POST开始的同一拒绝原因、释放后can_start恢复，以及已有会话阻塞。空安装仍允许开始并保留warnings，验证没有把素材/配置警告升级成门槛。
