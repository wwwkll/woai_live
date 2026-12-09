# service.py - 管理单会话生命周期、任务队列、播放确认和媒体流水线

## 实际语音超长返修

prepare为每条回复创建共享两次额度的SpeechDurationRepair，使用原LLM、问题、冻结快照及记忆，透传模拟与真实逐句生成。audit保存duration_repairs业务历史和speech_repair中文状态；完整反馈及请求消息不进入普通事件，成功请求写model_call并标purpose=speech_duration_repair。取消／结束在返修边界拒收，终态不写迟到记录；finish_task同步失败／取消提示。

seal_failed_generation只封口已有可播放chunks并记录generation_error，且将已发布范围视为最终可播范围；若播放器已消费到该范围末尾，在同一事务内把任务标为failed、清理会话current、写入complete=false的记忆和playback.ended事件，避免停留在playing。acknowledge不再把终态任务改回playing。先前口型继续完成；首句返修失败不触发默认素材库故障，真实媒体故障仍走原fault。依据[方案](../../版本/v0.5/技术方案/语音超长反馈与重新生成方案.md)。test_speech_repair覆盖任务／记忆收尾，真实效果待验收。

## CPU/GPU媒体流水线（2026-10-27）

媒体处理改为两级流水线，覆盖旧"pipeline单线程串行"描述：`pipeline`线程只串行执行CPU段（reversing派生prepare、白平衡分析/复检、转码、代理落库），口型缓存prepare连同发布事务封装为闭包移交`gpu_pipeline`，由新增`gpu_thread`单线程串行执行；MuseTalk单卡约束不变，一次只prepare一条。CPU段交出GPU任务后立即处理下一条队列任务，上一条的发布、自动检查、停止确认与对账由`PostGpuCheck`尾段在GPU完成后回到CPU流水线执行（`_post_media_check`为直通与尾段共用）。`process_media`返回True表示已交GPU待尾段，False表示本条已完整结束；白平衡跳过缓存或模拟模式仍走直通路径。

GPU线程执行前和发布前均检查队列取消与`asset_update_cancelled`墓碑，晚返回结果照旧拒绝；异常走`AssetUpdates.fail`隔离。`gpu_busy()`供LipCache清理tick与`finish_idle_cancellations`作空闲门禁；`shutdown`同时停止两条线程。派发规则见[asset_updates.py](asset_updates.py.md)。专项tests/test_asset_update_queue.py覆盖流水线并行与停止语义；真实单卡吞吐未验收。

## 当前行为（2026-10-26）

enable_block_reason由素材列表和启用API共享，只检查普通素材失败及媒体就绪条件，移除策划采用门槛。process_asset保留已完成步骤，缺失媒体通过串行队列补齐；process_check_pending持久化，媒体线程发布后执行检查。健康白平衡不重复请求，候选允许缓存单步重试。后台检查不会替用户人工确认实际首尾。

依据：视频素材交互与统一处理需求及方案（doc/版本/v0.5）。既有段落中的策划采用门槛、折叠明细和分散检查按钮由本节覆盖。

## 离线ComfyUI关联

2026-10-26：start取消活动comfy_job拦截，生成、未知、恢复和回收失败均不拒绝新开播；会话仍冻结开播时的现有素材池，ComfyQueue在活动会话期间暂缓推进，新成品不加入本次会话。import_item遇到带comfy_job_id的批次时使用generation_reference_snapshots，避免生成期间姿态参考变化后把当前图冒作原生成输入；媒体、反向派生、Planning关联及人工采用流程沿用。需求及恢复边界见[队列方案](../../版本/v0.5/技术方案/ComfyUI视频生成队列方案.md)；生成/恢复实机验收未执行。

2026-10-25相关验证补充：首尾检查按原片、AssetEdit业务字段、归组、实际端点和姿态参考版本判断识别期间是否改变，不再因单纯媒体/口型缓存进度增加Entity.version而误报冲突。采用当前row.data合并识别结果，保留新缓存状态；源片/裁剪/姿态/人工元数据变化及已移除仍拒绝旧结果。

## 反向视频与策划上传（2026-10-25）

代码路径：`backend/service.py`。适用v0.5；依据《反向视频与策划上传需求/方案》。

导入batch带reverse_group_id时，在同一落库事务新增稳定ID反向成员和策划关联，再分别入队；派生视频不计外部上传文件数上限。上传按目标组当前共享规则及场景填充，不重写组资料。process_media先执行reversing.prepare，再走独立白平衡/代理/口型缓存；真实模式initialize恢复带reverse_job但尚无object的未完成成员。失败重试复用原成员，自动派生组不自动启用。


2026-10-25直播场景上下文：tick接纳直播task时，在同一事务将live_context结果放入snapshot，后续设置变更不影响旧任务；原动作目录/提示词版本/配置冻结顺序保持。

## 当前场景与策划增量（2026-10-24）

save_avatar仅保存当前场景，跨场景须使用专用切换接口；在原有可用素材校验后同步scene.initial_idle或legacy_scene入口，保留历史场景说明。avatar.initial_idle是当前场景兼容镜像，直播快照和既有调度继续读取该字段。

当前依据：场景与策划上下文需求/方案；专项tests/test_planning_scene_h3.py及既有回归。真实模型和目标机效果待验收。

人物人设图与avatar.data分离，不进入配置快照；delete_avatar在既有锁/事务内同时删除parent为该人物的avatar_image记录，底层共享对象仍由引用回收管理。上传不修改人物版本、不触发会话或生成处理。依据[人物人设图上传方案](../../版本/v0.5/技术方案/人物人设图上传方案.md)，tests/test_avatar_images.py验证。

提示词管理：tick在接纳直播任务时冻结当前live模板正文与版本到snapshot；prepare按该快照和实际裁剪记忆构造prompt_messages，在调用前持久化并标记模拟状态。model_call记录任务冻结版本，不用当前全局修订替换旧任务。真实模式预算不变，模拟模式保存解释性快照不新增供应商预算失败门槛。消息正文不写普通诊断事件，随任务保留期清理；依据[方案](../../版本/v0.5/技术方案/语音超长反馈与重新生成方案.md)，验证tests/test_prompts.py。

## 多段编排间隔诊断

publish_chunk合并逐句计划时，以本句全局speech_start减前句speech_end统计全部无声间隔，包含上句收尾、before和自动衔接；超过2秒在degraded中注明实际秒数及保留完整动作原因。原audio_start映射与媒体分块消费/完成规则保持。依据[多段台词与动作编排方案](../../版本/v0.5/技术方案/多段台词与动作编排方案.md)；相关核心与流式回归，真实模型短间隔效果待验收。

代码路径：`backend/service.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

单会话业务所有者，管理人物版本、素材、检查、候选接纳和播放确认。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

Service方法以RLock加数据库事务保护状态；模型/测试音在事务外线程生成。selected冻结人设音色和版本，会话保存`current`与`queue`等待队列，默认最多3条已接纳任务同时处于判断/生成/待播阶段；候选60秒过期、容量5、按接收时间先进先出，同次提交Receipt去重。暂停排空已接纳任务，结束取消全部等待任务并冻结期限。

模型服务按llm/tts/lip_sync保存：tts允许mock、qwen3_tts与mimo_tts，lip_sync允许mock与musetalk；本地服务保存时校验http(s)地址，检查时分别调用TTS的`/health`和对口型的`/v1/capabilities`判定可用性。

素材导入不自动识别，批量选择的起/终姿态参考图直接作为 head/tail，未选择可手动上传或点击检查提取实际端点；导入失败仍保留已上传对象与可读元数据。`upload_endpoint` 允许逐项手动上传首/尾帧，上传后清除错误但必须重新确认端点。

音色为选填：readiness不再强制voice，仅在预设音色且已选择时校验模拟音色与服务版本。voice_catalog返回预设音色目录与抽卡参数；roll_voice随机生成voice/gender/age/accent/language/instruct/seed/temperature/top_k/top_p，按seed可复现；preview_design优先调用本地TTS服务并把24kHz结果重采样到48kHz，同时回传服务实际选用的音色标签，未配置真实服务时才退回模拟测试音。

## 验证与限制

tick只发播放offer，不凭生成完成标已播；acknowledge按epoch/task/消费PTS确认开播、句段及完成，记忆只取实际完整播出内容。消费停滞/超时报错，重启不重播。真实模式显式禁止走模拟生成。测试覆盖生命周期和故障；滚动生成、实际待机游标预约、准备位GPU优先级尚未接入。本地对口型已接入文件式会话链路，完整流式媒体桥尚未完成。

携带fault的确认也先校验单调/范围并保存该次消费位置和完整句段，再进入失败终态，保留最新实际已播内容；不合法的倒退故障回报不会改变任务。已有完整模拟API后台循环、事务故障、部分句段与迟到生成测试。

消息收据在活动会话状态校验前检查：已成功提交在暂停后的重试返回原编号，同键不同内容明确拒绝；新提交仍只允许运行中。并发同键及不同键开始测试证明不创建重复会话。重启未完成任务标失败时同步关联消息终态；模型调用前按任务冻结的memory_rounds裁剪完整问答，0表示传空上下文。上述边界均有回归测试。


检查为可选诊断：readiness 返回 ok（诊断是否无预警）、can_start=true、warnings 与空 errors；开始/恢复保存预警但不据此拒绝。检查失败会预警，实际媒体请求失败明确回报。check_asset 仅文件读取失败影响可用性，首尾未确认和超过3秒写入 warnings，保留已启用开关；真实模式不再要求预先口型准备，lip_ready 仅兼容旧数据。


真实任务现经DeepSeek生成决策、冻结音色参数调用LocalTTS、经runtime_media编排源视频并交LocalLipSync生成口型视频，不再无条件拒绝真实模式。视频对象持久写入task.video，simulation按实际模式记录；迟到结果仍以任务状态拒绝。status提供idle_clips受管视频清单及task_error，前台能显示实际失败原因。文件下载/待机片段切入在首次播放前有最多60秒宽限，开播后恢复原消费停滞阈值；失败不伪装成模拟成功。弹幕候选排序和TTL使用JSON内received_at精确时间，规避已有MySQL FLOAT时间列舍入导致新弹幕立即过期；未迁移或修复历史时间列。


## 云端TTS与音色能力

tts同时支持mimo_tts、qwen3_tts和模拟后端。tts_client统一构造真实客户端，服务检查、设计试听和正式prepare共用该工厂；MiMo检查执行最小短句合成。voice_catalog按MiMo模型返回单一支持模式与对应目录，roll_voice拒绝MiMo抽卡。save_avatar核对MiMo配置版本、模式、音色及参数；save_service校验MiMo模型和基础地址，切换提供商清除旧凭据引用，相同提供商密钥留空沿用。MiMo实际生成失败明确报错，不回退模拟。离线API及链路分派测试通过；预置模型已用真实凭据完成本机短句播放，VoiceDesign与目标机效果仍待实测。

## 逐句提前开播与阶段诊断（2026-10-17）

真实模式改用stream_performance逐自然句发布。media_chunks携带index/offset/final、局部plan、音频与video；任务plan与segments仅追加已发布内容，末句发布及API成功渲染后设置generation_complete；不能只凭流描述发布就宣称全部生成完成。首句ready即可转current，后句继续生成；当前任务未生成完前不占用第二个准备位。最多两句未消费，生产者按消费PTS背压；生成和背压均有期限。逐句ack使用累计PTS及chunk_index，不能跳过前句、倒退或超出已发布范围；generation_complete之前不会完成任务或提交完整记忆。后段失败将当前会话置故障，保留已播句段；取消与停机拒绝迟到结果。后句未及时就绪时仅在预留合法出口转待机，等待超过model_first_chunk_seconds按无进展故障处理；结束会话时未生成完的当前回复使用hard limit，不以首句长度误判排空期限。playing_chunk_index避免后句预生成导致弹幕提前显示。工作线程有界跟踪并在shutdown中停止后续发布。

## 视频组说明、批量编辑与自动启用（2026-10-19）

`GROUP_FIELDS`新增`description`。`assets()`把组共享字段合并进素材视图，旧组缺说明时回退首个成员的说明，并输出`group_description`供动作目录使用。`video_groups()`、`save_video_group()`和新增的`batch_save_video_groups()`统一返回组字典；批量编辑不修改组名，修改共享规则会同步全部成员并取消确认/启用。多成员组禁止通过单视频编辑修改共享字段；单视频组仍兼容素材API并同步回组。`import_item()`加入已有组时用组规则覆盖批次默认值，新组尚无成员时说明回退批次默认说明。

媒体流水线在转码和口型缓存就绪后调用`auto_check_ready()`；仅当批次`auto_enable`为真、素材未启用且媒体/口型状态均为ready/skipped时自动调用`check_asset()`。检查无错误则启用，存在错误或缓存失败保持未启用并保留原因。该路径不在事务内重复持锁，避免与素材编辑/检查请求相互阻塞。


## 流式与动作完整性修正（2026-10-17）

修正灰屏：当前句末等待与generation_complete解耦；后句刚发布时从submitted_at起重新计切入宽限，不把生成等待误作设备停滞。ack.buffering可启用有限缓冲宽限，仍不得凭心跳伪造PTS。流式生成迭代器既处理流描述也处理render_complete事件；complete_chunk在末句API成功后封口，若完整动作已被消费，仅重用持久化消费确认结束任务。status返回stream_settings供工作台使用。speech.stream_submitted/ready_at是媒体描述就绪，buffer_ready_at才是客户端解码缓冲到齐；原speech.segment_ready仅用于完整单句兼容分支。

GFPGAN配置：lip_sync服务保存gfpgan，public_service为旧记录补默认false；未提交时保留旧值，其他服务提交该字段明确拒绝。沿用unlocked会话锁。tick在接纳快照冻结lip_sync_options.gfpgan和服务版本，prepare将该值交给LocalLipSync，防止任务配置漂移；不改TTS或现场配置。

ACK持久化最近player_state及接收时间，每秒最多一条playback.device_state（故障回报可额外记录）；状态遥测不会刷新消费heartbeat。无进展故障前记录playback.watchdog，包括累计played_pts/end_pts、超时年龄、最新遥测及ACK年龄，便于区分设备停滞与确认断联。

## 云端TTS句间流水线（2026-10-17）

prepare的流式分支不再用`pending_render`跳过消费背压。发布一句后立即拉取下一句；只有当全部句段发布完，才持续拉取`render_complete`事件并调用complete_chunk。这样云端TTS/底片编码可与上一句MuseTalk渲染重叠；未消费句上限由`scheduler.render_ahead`控制（默认3），防止MuseTalk排队无限增长。

迭代器在`finally`中显式`close()`，异常、取消或任务终态都会触发生成器清理未完成口型任务及临时目录。每个`next(iterator)`前仍设置完整请求期限；背压等待仍受`model_request_total_seconds`约束。末句`generation_complete`继续要求API渲染完成，不能用流描述发布代替。

## 回复边界只等提交（2026-10-18）

现场4条回复的MuseTalk任务在回复边界出现3～4秒空档：上一条最后一句已提交，但`wait_generation`仍等它的`generation_complete`，而该字段只在最后一句口型渲染完成后才置真。现`publish_chunk`在发布`final=true`的末句时写入`planning_complete=true`，`wait_generation`优先用它返回；提交顺序仍由MuseTalk FIFO和平台逐句发布保证，后一条回复可以立即入队渲染。任务完成条件不变，仍要求末句API成功且完整动作被消费。

`status.idle_clips`增加`purpose`字段，工作台据此在等待下一句/下一条回复时对同评分候选偏好`transition`或短待机；组/成员评分和硬约束先于该平手规则。

## 逐句时长贴合配置（2026-10-18）

prepare构造`stream_performance`时从任务快照读取`fit_speed_max`，缺失时回退`choreography.fit_speed_max`（默认1.3）。Service不直接选择素材或速度，只把全局尾段加速上限传给逐句编排；数组/会话/播放状态结构不变。新增`playback_settings`实体与`/api/playback-settings`读写接口，接纳任务时把当前值冻结进`snapshot.fit_speed_max`，只影响后续任务。工作台跨回复预载使用现有`status.next`完整任务数据和`/api/live-media`已允许current/next的限制，无需新增后端媒体端点。

## 编排游标、近期片段与动作目录（2026-10-17）

接纳任务时actions由action_catalog.build_catalog构建当前人物全部未移除视频介绍，按组组织且保留所有成员完整描述，不再按24项或80字符截断。冻结action_catalog_version=2及llm_input_budget_bytes。ContextBudgetError只记录一次CONTEXT_BUDGET_EXCEEDED并明确终止，不重复调用模型或继续语音；其他模型结构错误仍沿用有限重试。实际选择保留原组/视频评分及衔接约束。

prepare以会话`cursor`（上次任务结束姿态）作为规划起点，以会话冻结`entry`作为合法结束姿态；任务完成后把plan.end写回cursor。`recent`保存最近3个有声主体素材编号，`usage`累计各主体实际播放次数：任务完成时从实际时间线的lip段追加，逐句生成时runtime_media也会在句间传递。这样跨任务和同一回复内部都遵守近期避重与累计使用次数，而不是只靠单次plan内的used集合。

## 冷启动首块宽限（2026-10-17）

任务尚未开播且已有口型分片时，`tick`的看门狗使用`timeouts.model_cold_start_seconds`（默认90，旧配置缺失按90读取），覆盖MuseTalk懒加载、首帧预处理和冷缓存；后续分片仍按`model_first_chunk_seconds`（默认30）处理。`status.stream_settings`新增`cold_start_seconds`供工作台对首个口型分片设置读取期限。只放宽开播前首块，不改变开播后的消费停滞阈值。

## 句段播放阶段计时

前句完整消费后，第一次收到新chunk_index的合法确认设置playback_phase_started并记录playback.chunk_started，不增加PTS或刷新消费heartbeat。watchdog同时考虑最后消费进展和最近一次真实句段切换，防止新句零PTS确认瞬间沿用前句等待年龄误报；重复确认不能延长阶段期限。相同PTS的旧句迟到ACK返回stale且不回退playing_chunk_index；原倒退/越界校验保留。

## 口型帧率与高级切点（2026-10-18）

`save_service`接受lip_sync的`render_fps`，只允许12或25，其他服务提交该字段明确拒绝；未提交时保留旧值，`public_service`为旧记录补25。接纳任务快照冻结`lip_sync_options={gfpgan,render_fps}`，prepare据此设置LocalLipSync，任务执行期间不读取后续配置变化。prepare同时从lip_sync实体读取可选的`stream_preset`/`stream_crf`，缺省为`veryfast`/`20`，交给LocalLipSync随流式任务提交；它们只影响编码速度与画质，不改变帧数、音频、口型推理或prepare缓存键。

`edit_asset`校验内部循环区间和安全结束点：区间必须满足`0≤起点＜终点≤有效片段时长`且至少一帧，安全点必须位于有效片段内；存在任一高级切点时必须`advanced_confirmed=true`。裁剪或有效终点变化会清空循环区间、安全结束点和高级确认，并要求重新确认端点，避免把旧帧位置套到新裁剪上。`idle_selected`在活动会话代次匹配、素材仍启用且用途为待机/待机呼吸或该素材在会话`idle_pool`中时记录`playback.idle_selected`，供重放工作台实际选择的待机片段。允许`idle_pool`中的互动素材作为待机使用，是因为工作台实际按姿态回路播放它；此前只校验`purpose='idle'`会拒绝4.04秒短视频的选择记录，日志只剩10.04秒长片段。

## 任意视频导入与缓存流水线（2026-10-18）

`import_item`接受常见视频容器（MP4/MOV/MKV/WebM/AVI/MTS等），上传后只保存原片和源元数据，返回`media_state='queued'`，不再同步阻塞转码。后台`pipeline`线程串行执行：原片→25fps CFR代理→MuseTalk `/v1/avatars/prepare`素材缓存；状态依次为`queued/transcoding/caching/ready/failed`。发声素材还记录`lip_cache_state`、缓存key、帧数、耗时和服务版本；非发声素材或模拟模式跳过口型缓存。

只有`media_state='ready'`且发声素材`lip_cache_state`为`ready/skipped`时，素材才允许启用并进入编排；`check_asset`、`/api/assets/{id}/enabled`、`/api/pool-options`和编排器都会拒绝未完成项。失败保留原片和错误，可用`POST /api/assets/{id}/cache`重新排队。真实模式启动时把缺少状态的存量素材和中断在`queued/transcoding/caching`的素材重新排队；单卡下缓存串行，避免并发准备MuseTalk素材。

## 回答、语音与渲染队列（2026-10-18）

回答队列由候选消息组成，`scheduler.candidate_limit`默认5，超出时淘汰最早候选；尚未接纳的弹幕按接收顺序保留。`tick`在等待队列未满（默认`scheduler.prepare_slots=3`）时接纳新候选，不再等待当前任务`generation_complete`，因此当前回复仍在渲染时就能为后续多条回复做LLM和语音准备。会话数据同时保存`queue`列表和`next`别名（`queue[0]`），旧接口与工作台仍可读取`next`。

每条新任务的`depends_on`指向等待队列最后一条（队列为空时指向`current`），形成严格的渲染提交链。`prepare`分为两段：语音准备和渲染提交。云端TTS（`parallel=True`）且任务有`depends_on`时，先用`prepare_speech`并发合成整条回复；该函数返回按句序排列的`(音频对象, 样本数)`元组列表，写库时转成`prepared_audio`字典列表，传给`stream_performance`时仍使用原始元组列表，不能再按字典键索引。多条等待任务的语音预合成由`speech_lock`串行进入，避免同时打满云端或本地资源。随后调用`wait_generation`等待依赖任务完成全部句段规划，才按句序向MuseTalk提交。这样语音可以与上一条渲染重叠，而MuseTalk队列顺序仍与播放顺序一致。本地单线程TTS仍走逐句合成，避免首句被后句TTS拖慢；没有依赖的任务也保持原逐句流式路径。

`stream_performance`的未消费句上限由`scheduler.render_ahead`（默认3）控制，比原固定2更深，便于在播放消费前保持MuseTalk队列非空。`status()`新增`queues.reply/waiting/speech/render`：reply列出候选弹幕，waiting列出当前`queue`中的已接纳任务，speech列出尚未发布为句段的已决策句子及预合成状态，render列出已提交但未完成渲染的口型任务。结束会话会取消全部waiting任务；故障和退出同样清空队列。

## 多数字人档案（2026-10-18）

`avatar(db, avatar_id)`未指定时优先活动会话的`avatar_id`，否则取创建最早的默认数字人；显式编号严格校验。`create_avatar`要求名称1～30字且全局不重复，创建空`Avatar`和本人物默认姿态；`delete_avatar`要求无活动会话且至少保留一个，素材标记`removed`并停用、姿态删除、原对象与历史保留。`initialize`把缺少`avatar_id`的存量素材、姿态和批次回填到默认数字人；`owner_id`在读取时也把缺失归属当作默认数字人，兼容旧数据和直接写入的测试数据。

`assets`、`check_library`、`readiness`、`start`均按数字人取素材；导入批次创建时冻结`avatar_id`，批次素材继承该归属。`save_avatar`只锁定正在开播数字人的名称和初始待机动作，其他人物的配置可继续编辑但不改变会话。会话数据新增`avatar_id/avatar_name`，`prepare`显式按会话数字人取素材和候选，`status`返回的`avatar`与`idle_clips`也随之切换。新增回归覆盖第二数字人开播、素材隔离、运行中改名/删除拒绝、结束后删除及至少保留一个。

`auto_pools(db, avatar, exclude=None)`按素材自动派生候选：待机候选为可用的待机、待机呼吸和衔接素材，说话候选为可用且允许说话的素材；保存人物时覆盖旧池字段，`check_library`、任务快照、待机看门狗和素材移除检查统一使用。`initial_idle`保存时校验为可用的待机、待机呼吸或衔接素材；开始会话时若仍在可达待机集合内，就用其起始姿态作为入口，否则回退自动入口并写入预警。会话保存`initial_idle`，`status`把它交给工作台，工作台只在第一次待机选择时优先该片段，之后仍实时避重编排。

## 多分辨率代理与口型缓存（2026-10-18）

素材数据新增`resolution`（当前预设）和`variants`（每个预设的代理、宽高、帧数、时长及口型缓存状态）。`process_media(id, resolution=None)`按指定预设从原片转码并调用MuseTalk `prepare_avatar`，把结果写入对应变体；只有任务预设仍等于素材当前预设时才更新顶层`proxy/width/height/fps/duration/frame_count/lip_cache_*`，播放、编排和启用继续使用顶层字段。`assets()`用`public_asset`把`variants`压成`variant_states`摘要，避免列表返回多份代理对象。`available_resolutions(db, avatar_id)`按当前数字人素材的`source_width/source_height`去重，返回默认预设和自定义分辨率计数；当前自定义值若对应源素材已移除也保留并标注。`set_resolution(avatar_id, resolution)`更新人物`render_resolution`，已就绪变体直接切换、未就绪变体排队重转码并停用素材；旧变体保留，切回时不重复转码。切换时记录`restore_enabled`，新变体音视频和口型缓存完成后自动恢复原来的启用状态；失败保留标记，重试成功后再恢复，启动恢复流程也会处理未完成的标记。自定义`custom:宽x高`必须匹配该数字人某个源视频的宽高；`process_media`用`media.resolution_box`解析预设和自定义值。流水线队列传`(asset_id, resolution)`，新导入读取人物当前预设。`retry_media`与`initialize`同样按变体恢复；旧素材启动时把当前代理补成对应预设变体。

## 素材中文名与英文编码（2026-10-18）

导入时`name`仍取原文件名（允许中文），`filename`保存原文件名；`import.item_*`事件同时记录素材实际归属的`avatar_id`，用于追查批次落点。新增只读`code=VID-<id的SHA-256前12位大写>`，内部id、对象key和缓存键继续使用ASCII。`assets()`为旧记录按同一规则补算`code`，不写回数据库。`status()`新增`asset_labels`，把当前数字人素材的`name/code`映射给工作台；播放队列优先显示中文名。素材改名只改变`name`，不改编码、对象或缓存。回归覆盖中文文件名导入、中文改名、编码ASCII稳定及中文搜索。

## 单条检查的姿态建议

`check_asset` 对未确认素材调用 `pose_matching.recognize`：只读取同数字人参考图，锁内冻结素材/参考版本，事务外解码原视频并比较，写回前核对素材版本和完整参考集合；变化则返回冲突，禁止旧结果覆盖新编辑。结果保存于 `endpoint_recognition`，`observed_head/observed_tail` 单独保存真实端点。只填空白或此前自动填写且未人工覆盖的姿态；手动或批次设置、已存在 head/tail 保留。确认后跳过识别；识别不会设置 confirmed、循环确认或新启用授权。识别失败清除旧建议并增加预警，保留手动处理入口。

`edit_asset` 人工确认时将起止姿态纳入 overrides；裁剪清除旧识别证据、auto_endpoint_sides 标记的自动端点图片与自动标记并使确认失效，手动图片保留。`upload_endpoint` 记录手动上传侧。`asset.checked` 事件记录算法、候选、相似分、实际位置、应用情况或失败提示，不记录文件系统路径和凭据。验证见 tests/test_pose_matching.py；生成模型输出的实际命中率尚未验证。

## 待机呼吸用途（2026-10-31）

导入和批次默认在`purpose=idle_breath`时自动关闭`allow_speech`，检查仅为待机类片段给出超过3秒的切入等待提示；自动待机池、初始待机与`playback.idle_selected`均接受待机呼吸。内部规则和后台选项见[视频组与评分调度](../../版本/v0.5/技术方案/视频组与评分调度.md)。

## 视频组与加权评分（2026-10-19）

视频组CRUD、上传归组、移组/拆组与共享字段保护通过VideoGroup/video_groups助手实现；单视频编辑同步组，多成员共享字段只允许组统一改动，规则改变后取消成员确认和启用。辅助识别多成员组仅展示建议，不单独改共享规则。实际消费以played_asset_indices去重记录所有片段；完成和故障不再重复计数。待机使用selection_id收据去重。scheduling_history把前面非终态任务未消费计划作为临时预约，刷新后续请求；实际usage和临时预约分开。动作目录按组去重，评分配置冻结到接纳快照，状态提供当前待机权重与组映射。

依据：[视频组与评分调度](../../版本/v0.5/技术方案/视频组与评分调度.md)。验证见tests/test_video_groups.py及既有核心/流式回归；运行环境初始化及真实播放仍待执行。

## 策划成品上传关联

import_item从批次defaults额外预填description，仍由原链路处理实际视频。落库事务中调用planning.record_upload，按planning_card_id与planning_script_revision保存成品关联，浏览器关闭后也可恢复验收入口。策划批次auto_enable=false，预填首尾不能替代真实端点检查与人工confirmed。共享组规则继续由原归组检查保证。相关验证见tests/test_planning.py的上传、来源/版本和人工验收测试。


## 场景与白平衡

Service继承Materials；assets/poses/groups/候选按选中场景过滤，会话冻结scene_id。新导入素材自动标记颜色管理，编辑首次补选、裁剪和检查识别落库后提交颜色待办；已成功后改动作不重复校色。后台队列超时轮询持久化待办，启动恢复color_building中断任务；颜色素材由process_color_media完整发布，未启用颜色管理的历史素材继续旧流水线。分辨率变体校验color_fingerprint，旧色不被复用；场景、起始动作和批次均校验人物归属。

依据同版《场景与素材白平衡方案》，验证及边界见《白平衡验证报告》。真实目标机及MuseTalk缓存性能未验收。

组编辑与批量编辑共用_group_common/_apply_group，保留description与scene_id，首尾姿态必须与组同场景；批量请求拒绝其他场景组，整批事务回滚。共享规则改变后提交color_request，首次补齐参考图触发校准，已有成功版本不重复处理。

## 列表反向资格

assets先一次获取全部asset并调用reversing.relations，再做当前人物/场景过滤，每条结果附加can_reverse、reverse_disabled_reason和reverse_asset_ids；只在返回JSON中派生，不持久化。关联不受组、分页及启用状态影响。策划上传由enqueue统一写原片关联，不再在上传分支重复写reverse_asset_id；删除后重新查询自动恢复资格，无额外历史标志迁移。相关反向/视频组及生产回收专项使用隔离库，不访问运行媒体。

## 可用性检查记录

check_asset新增asset_check={state,errors,warnings}，state由现有文件/媒体/缓存就绪错误决定，非画质模型结果；顶层available/unavailable与原启用逻辑不变。错误明细供列表说明前置处理为何未就绪。人工编辑仍按原status失效规则处理，旧asset_check不独自作为可用许可。后台处理阶段进度字段继续不参与端点识别输入冲突判断；相关姿态回归覆盖。

## 原片音效叠加（2026-10-26）

播放音轨：完整任务和media_chunks发布可选playback_audio对象；保留segments中的原始TTS及语音时标。idle_clips额外携带reverse_job冻结来源，供工作台恢复既有反向视频音效。

本轮专项与播放回归验证见业务/技术主文档；真实设备和目标机仍待验收。

## 决策边界与有限返修

prepare对所有模型适配器的decide结果统一调用validate_decision，按冻结目录校验后才记录完成并进入语音/编排。格式失败最多两次，第二次在临时快照加入decision_validation_feedback并由decision_messages写入user上下文，任务原快照不变，prompt_messages保留实际返修请求。ContextBudgetError和ModelRequestError不重试，model_call保留对应错误码，llm.retrying只在确实还有一次格式返修时记录。专项验证畸形结果只失败当前未开播任务、下一条消息仍ready且失败内容不入记忆，见tests/test_model_boundaries.py。

## 开播条件检查

start_blockers提取test_active、preview_active及已有活动会话的真实冲突；readiness返回can_start及errors，start在幂等回执之后复用相同规则。warnings/library保留配置素材诊断，ok保留完整诊断语义；预警本身不阻止开播。音色试听与编排测试使用各自明确说明。tests/test_core.py验证检查与真正开始拒绝原因一致、占用释放后可开始及已有会话阻塞。2026-10-31增加短剧任务检查：存在排队、生成、提交、运行或回收中的 `drama_job` 时拒绝开播，避免短剧与直播同时占用同一台机器。


## 自动校正通过后的人工处理提示

新增静态needs_color_review作为本片是否需要人工处理的统一判断：已人工接受及在制先排除，白平衡步骤review/failed优先提示；applied/unchanged不因保留的参考图诊断再报警；review/failed/waiting_reference待人工处理，queued/analyzing/matched等待处理或应用；旧缺状态记录有warnings时保守保留告警。public_asset新增派生color_needs_review，不改数据库和原始warnings。

导入策划批次视频时调用endpoint_policy.trusted_updates，完整参考和原规则满足则写confirmed及planning_generation来源；check_asset对历史合格素材补记并跳过recognize，仍检查文件/媒体/缓存。参考快照不会随图库换图改变。组首尾/场景、视频首尾/裁剪、手动端点上传会设置endpoint_confirmation_invalidated，避免旧授权复活。更新确认后不再产生未确认警告。

强制更新入口：process_asset(id,force=True)分派_force_process_asset；事务中校验素材/会话和在途处理，color_request(force=True)更新代次、清空复用候选，标记完整媒体/检查待办并排队。处理暂时停用，restore_enabled记录原状态，成功媒体发布后恢复；process_force_pending阻止旧批次auto_enable再次启用原本停用的视频，最终check_asset清除标记。普通处理保留原补缺逻辑；原片、首尾来源/人工确认、自然循环授权不重置。事件asset.force_process记录提交，不代表完成。

统一更新队列：构造AssetUpdates但不另起线程，材料初始化后恢复等待记录/标记重启中断；媒体线程空闲派发一个持久化任务，成功派发后直接消费已有pipeline，避免颜色待办重复加入。媒体发布和check_asset之后reconcile，异常调用fail标记对应任务；持久化异常不会结束媒体线程。队列入口复用普通/force处理，未改变单视频接口。


## 多素材口型描述

publish_chunk原样持久化生成端lip_parts；自然句仍只有一个media_chunk和原始segments音频，所有子作业由runtime_media统一完成后再调用complete_chunk。原有消费背压仍按句段，render队列条目仍代表未完成自然句，不是服务端子job数量。首次流式判断继续使用lip_job兼容标识，不以首子job成功提前结束整个自然句。


## 声音资料保存及分轨发布

导入无音轨资料标记为no_track。普通素材编辑未提交声音字段时保留旧值，显式提交时记录人工确认或未知。完整任务与media_chunks发布保留audio_layout和original_audio_regions，播放状态将成员原声字段提供给待机选择；成员资料不随组共享字段同步。媒体、启用、口型缓存不因独立声音资料保存失效。

依据：[原声控制方案](../../版本/v0.5/技术方案/原声标记与播放控制方案.md)。验证以相关隔离回归和前端类型/构建为准；真实设备、模型声音和目标机听感待验收。

## 正反视频联动删除（2026-11-01）

`reverse_pair`按`reverse_job.source_asset_id`和`reverse_asset_id`计算同一条正向/反向视频集合；`remove_assets`在一个事务内按人物重新计算待机/说话候选，仍被使用且移除后兜底回路不成立时整批拒绝，否则统一置为removed并逐条写`asset.removed`。删除视频只处理正反成员，不删除同组其他视频；删除策略复用该入口。活动会话未结束时仍由`unlocked`拒绝。验证见tests/test_asset_processing.py新增正反删除与同组保留用例。

## 强制缓存与安全释放调度

Service初始化LipCache；既有素材线程空闲时调用tick，沿用串行处理。旧process_media路径同样通过LipCache.prepare传递process_force_pending，保存缓存命中/重建/代次及media_ready事件证据；初始化兼容变体和切换分辨率同步这些字段。颜色路径由Materials负责。清理独立失败不恢复已删视频，直播等占用时暂停；具体引用与重试见[lip_cache.py](lip_cache.py.md)。无新增数据库表；口型prepare自2026-10-27起经GPU线程执行，见文首流水线小节。缓存专项、核心与批量回归替身通过，运行服务需重载，真实接口与磁盘回收待验收。


## 队列控制与故障诊断（2026-10-27）

媒体线程在执行前、媒体返回后、检查前后确认停止，空闲线程收尾待停止项；取消后跳过旧内存任务，显式处理/重试清除取消标记。旧媒体路径在转码及缓存发布边界检查，事务标记media_published。暂停只影响统一队列派发，不强杀外部prepare；GPU线程内的prepare与发布同样在安全边界确认停止，见文首流水线小节。

## 素材空闲维护事件化（2026-11-01）

`pipeline` 线程的 2 秒超时分支不再查库：新增 `material_wake` 事件。素材任务出队、统一更新队列提交/暂停/停止时置位；取消收尾、更新派发、LipCache 清理和颜色待处理扫描只在置位时执行，不设时间兜底。无变化的空闲期只剩内存判断，不再定时扫描 `asset`/`asset_update_job`。口型缓存清理也从固定每分钟改为随素材变化执行。处理顺序、GPU 线程和取消语义不变。

## 空闲会话写库收敛（2026-10-27）

`tick` 只有在会话数据实际变化时才调用`db.change`写回，避免会话运行但无操作时每100ms提交一次无意义UPDATE（version/updated）。有current、queue、candidate或状态变化时仍照常写回。后台100ms轮询和工作台250ms status读取保留用于实时推进；结束会话或关闭工作台后读取会明显下降。tests/test_core.py 103项通过；需重载控制服务生效，真实MySQL读写速率待复核。

## 日志、轮询与策划读取增量（2026-10-28）

initialize先初始化本地事件索引；ACK设备遥测最多每秒或故障时通过本地playback.device_state保存，task不再持续持有player_state/接收/日志时间；watchdog从本地最新遥测计算诊断年龄。played_pts、归属、缓冲状态、起止及合法出口仍按原业务约束持久化；重复ACK数据无变化时不改写task/session。所有运行事件经Database.event进入本地索引，任何日志都不写MySQL。模型请求快照与低频模型调用记录作为任务诊断业务数据保留，不属于运行日志；未移动实际消费时钟或错误恢复规则。

依据当前v0.5[日志与轮询方案](../../版本/v0.5/技术方案/运行日志与轮询优化方案.md)及[策划工具方案](../../版本/v0.5/技术方案/策划多轮文稿读取方案.md)。隔离回归及专项验证，MySQL无运行日志写入的现场确认、供应商function支持和目标机长时效果待验收。

## 其他调用链路复核（2026-10-28）

prepare仅在可安全分类的DecisionValidationError时，把固定原因放入下一次decision_validation_feedback.error；未知异常只给通用结构说明，不把第三方错误原文/URL带入模型。原弹幕、冻结system、动作目录、最多两次与网络不重试保持。 对应[复核报告](../../版本/v0.5/其他模型调用链路复核报告.md)，替身验证不代替真实模型验收。


## 视频链接入

接纳snapshot.video_chains冻结合法可说话链；PerformanceRequest透传，模型返回二次校验同一目录。assets根据组标记及端点专用类型计算有效chain_only，组与素材保存禁止普通组引用专用关键帧。ChainPlanError只终结当前任务，不因链时长不匹配触发默认路径故障暂停。

依据：[视频链方案](../../版本/v0.5/技术方案/视频链方案.md)。开发专项与隔离回归见当前版本实施状态；真实模型、真实人物接缝及目标机持续运行仍需验收。


2026-10-28超时规则修正：待播背压改用playback_queue_wait_seconds（缺省600秒），按任务状态/已播位置变化重置无进展时钟，不累计正常播放时间。全部句段发布后等待render_complete不再受model_request_total_seconds总期限约束；发布前本地准备仍有限时，取消/终态拒收不变。

## 控制锁占用修正（2026-11-01）

现场播放开始后1～2秒即被判“播放器消费无进展或连接中断”，工作台记录到消费确认请求`Operation timed out`。核对发现控制推进每0.1秒执行一次，每次都通过`auto_pools`全量构建素材列表（当时332个素材，逐个读取启用原因、组、首尾、资格并输出公开字段），并且在持有控制锁的整段事务内完成；单次推进占用共用锁数秒，状态查询与其他请求排队，消费确认超过5秒超时，最终触发无进展看门狗。

修正：开播时把待机池中最长片段时长写入会话`idle_wait_seconds`，控制推进只读该冻结值，不再重算素材池；工作台状态查询改用会话冻结的`idle_pool`生成待机片段清单，不再调用`check_library`；状态包里的素材标签和待机清单改为只读素材行本身的少量字段，不再走带启用原因、组规则和资格计算的完整素材输出。素材变更仍通过开播时的池冻结生效，不会在播放过程中改动当前会话的候选池。修复后同一现场状态查询由2～5秒降到0.12～0.17秒，相邻两条回复的播放间隔由2～3秒缩短到约1秒；真实长时播放与目标机观感待验收。

## v1.2 直播决策场景（2026-11-04）

新增 `live_decision_model`：优先读取语言模型管理的“直播决策”场景绑定，按会话生成稳定不透明 Go 会话标识并复用未绑定的旧 DeepSeek 配置；直播消息、预算、结果校验和重试逻辑保持原样。策划、返修等内部调用仍走旧配置。真实 Go 账号与目标机延迟待验收。
