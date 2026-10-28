# test_live_stream.py

代码路径：`tests/test_live_stream.py`。适用业务版本：v0.5（MVP）。替身测试，无真实模型调用。

覆盖用户日志中第一句播完20秒、末句刚就绪就误超时的竞争；验证流描述在API渲染完成前发布，完整4秒动作在等长语音下不被截断，末尾源帧99保留；关闭生成器取消未完成任务。

本地ThreadingHTTPServer分阶段发送真实编码fMP4，故意扣住后半段：Qt软件播放器必须在整流完成前开播、画面供给不足时同步暂停、不推进消费PTS，恢复后播放原动作末帧。解码队列上限50帧；线程、HTTP服务器和播放器均在finally关闭。

控制API测试验证媒体转发的令牌、代次与任务引用限制，不接受未引用job。生命周期测试要求API成功与完整动作消费同时成立才completed，消费先完成时也不会丢失末句终态。

测试使用真实小MP4和单视频轨fMP4、软件时钟simulation。不能证明真实口型效果、GPU吞吐、物理音频设备suspend/resume或目标机长时稳定。

异速约束回归保证短台词正常播放策略不会覆盖原先必须减速才能覆盖语音的合法计划，音频末尾始终处于完整时间线内。

GFPGAN测试验证服务持久化、旧客户端省略兼容、布尔类型与服务分类、活动会话锁和任务冻结。MockTransport检查fMP4的options.gfpgan分别为true/false，未调用真实模型。

首包超时回归使用HTTP/1.1分块传输：首包延迟6秒、期限10秒仍可解码起播；期限0.5秒、首包延迟1.5秒则明确失败，验证等待有界。

收尾回归覆盖计划终点包含80采样的小数帧余量；设备替身提供processedUSecs和实际写入量，验证扣50ms延迟后仍到达194000采样终点、补充内容仅为静音；未完整供给则保持缓冲且不越界。设备替身不等于真实声卡验收。

设备时钟回归改用Qt QAudioFormat.durationForBytes的真实整数微秒转换，覆盖3个终点、2个会话基准、完整/欠载共12种组合；旧2400采样排空可复现end_pts-1停滞，新2401采样静音排空完成。日志测试验证遥测不冒充进展、限频、未知字段拒绝、watchdog保留故障前快照及JSONL/诊断包透传。

新增现场26.9秒句间等待回归：新句第一次零PTS确认获得独立有限阶段期限，重复确认及旧句迟到确认不能重置，超过新阶段无进展期限仍故障；流代理测试核对首块自定义47秒冷启动期限透传。

新增云端TTS句间流水线回归：两句任务在第一次`wait_stream`前都已`start_stream`提交，第二句TTS发生在第一句渲染等待之前；Service层在第一次wait阻塞时已发布两条media_chunks且`generation_complete`为false，释放后才按序完成。四句回归确认流水线受`scheduler.render_ahead`限制（默认3）：未消费句达到3条后暂停生成，消费第一句后才生成第四句，渲染完成事件在全部发布后按序收取。另以`parallel=True`替身和线程屏障验证两句TTS确实同时开始，且MuseTalk提交仍为第一句、第二句顺序；Service层同样用屏障替身验证并发预取后media_chunks顺序和最终完成。仍为替身客户端，不证明真实MuseTalk排队吞吐、MiMo并发限额或目标机连续播放。

冷启动回归验证：任务未开播且存在口型分片时，看门狗使用`model_cold_start_seconds`而非30秒句内阈值；超过冷启动宽限仍故障。另一个MockTransport用例验证口型服务返回failed时，异常文本包含服务`error`（如GpuBusy），便于现场定位。两者均不调用真实MuseTalk。

## 口型稳定源与帧率（2026-10-18）

口型提交测试断言options.render_fps取任务冻结值（25或12），不再写死25。新增`test_lip_source_cache_reuses_stable_file_for_non_natural_frames`：非自然源帧时`stable_lip_source`生成并复用`cache/lip-sources/<hash>.mp4`，不每句新建随机临时文件；25fps、自然帧、无裁剪的句子直接返回原素材路径，验证可命中MuseTalk按文件内容建立的缓存。新增待机选择事件回归，验证`POST /api/playback/idle`只接受当前代次和合法待机素材并写入`playback.idle_selected`。仍不调用真实MuseTalk，缓存命中率与12fps真实收益需目标机实测。

新增`test_stable_lip_source_passes_speed_for_25fps_proxy`：素材有25fps代理时，1.0和0.9倍速自然前缀都返回同一代理路径，0.9时同时返回speed=0.9，验证同一份prepare缓存可服务不同速度。新增`test_stable_lip_source_bakes_speed_for_legacy_24fps`：无代理的24fps存量素材仍生成逐句派生文件，speed=1.0，速度已烘焙到源帧索引。`test_fmp4_submission_uses_selected_face_enhancement`同时断言`options.speed=0.9`透传。测试不调用真实MuseTalk，服务端速度渲染效果需联调。

新增`test_stream_performance_reuses_proxy_as_base_for_natural_prefix`：单段自然前缀、速度1.0时，media chunk的`video`直接引用原素材/代理对象，不生成新的底片文件；同时验证口型源仍是该对象。覆盖底片直出快路径。

## 语音预合成与渲染队列（2026-10-18）

新增`test_prepare_speech_synthesizes_all_segments_concurrently`：`parallel=True`的TTS替身配合线程屏障，断言两句语音都在任一结束前开始，结果按句序返回`(音频对象, 样本数)`。新增`test_stream_performance_uses_prepared_audio_without_calling_tts`：传入`prepared_audio`后TTS替身一旦被调用即失败，验证渲染直接使用预合成音频，仍按第一句、第二句顺序提交并产出`render_complete`。新增`test_service_prepares_second_reply_speech_without_type_error`：当前回复存在时接纳第二条，走Service的整条语音预合成路径，断言第二条进入`ready`且`prepared_audio`长度与句子数一致，防止把元组当字典索引。三者均为替身，不证明真实MiMo并发或MuseTalk吞吐。

## 时长贴合后的等长语音回归（2026-10-18）

逐句编排启用`minimize_tail`和`fit_speed_max`后，短语音会优先选更近素材，并只加速语音结束后的底片尾段。`test_tail_acceleration_reuses_full_proxy_for_speech_prefix`用同一50帧25fps素材和两种语音长度（0.4/0.8秒）、均带1.3倍尾段加速，断言`stable_lip_source`都返回完整代理和speed=1.0：尾段跳帧不参与自然前缀判断，同素材不同句长不再生成新的逐句源文件。测试同时保留`end_pts > speech_end`和`tail_speed=1.3`，确认尾段仍由底片本地加速。为继续验证“自然前缀直出”和“完整4秒动作保留”，`test_stream_performance_reuses_proxy_as_base_for_natural_prefix`与`test_live_generator_hands_off_before_render_completes_and_keeps_full_tail`的TTS替身改为4秒等长语音，使速度稳定在1.0；短语音尾段加速由本文件和`test_streaming.py`的时长贴合用例覆盖。

## 流式编码参数与服务端阶段（2026-10-18）

`test_fmp4_submission_uses_selected_face_enhancement`新增断言`options.preset='veryfast'`、`options.crf=20`，确认平台不再使用MuseTalk默认的`medium/crf12`。新增`test_stream_wait_reports_server_stage_metrics`：MockTransport返回`queue_wait_s/elapsed/unet_s/post_s`，断言`wait_stream`分别记录为`lipsync.server_queue/render/unet/postprocess`毫秒阶段，同时保留`lipsync.wait`总等待。测试不调用真实MuseTalk，不能证明目标机编码吞吐。


## 多素材语音拆分验证

test_multi_asset_speech_splits_pcm_and_reuses_original_sources使用13秒非零PCM与5秒真实小MP4：检查原代理路径、原速度范围、切片PCM重拼逐字节相同、仅末帧零填充、无lip-sources派生、所有job完成才发一次自然句完成，以及第二次提交失败时取消首job并清理输入。裁剪映射拒绝自然复用。test_player_decodes_each_lip_part_on_one_continuous_timeline使用独立HTTP红/蓝视频，验证两个子流分别解码、10帧PTS连续、最终供给完整；受控接口用例覆盖part越界/负数、合法映射及原安全校验。属于小视频/软件时钟测试，不代表真实GPU或目标机实时性验收。

补充验证：分段等待第二个job失败及生成器发布后关闭时，均取消其余未完成子任务并清理共享输入；先请求所有取消，再删除对应目录。


2026-10-28超时规则修正：新增正常状态轮询累计超过300秒仍成功及超长轮询后显式取消的替身回归；不依赖真实模型。
