# player.py - 唯一音频输出、消费时钟与原声冷却混音控制

## 句间静音

append_segment_audio(buffers, segment, pcm)按相对首句发声的audio_start填充零PCM再追加48kHz单声道S16音频，防止无声插入期间下一句提前发声。缺省偏移兼容旧顺序拼接，非法或重叠偏移报ValueError；调用方负责WAV格式校验。唯一设备与媒体消费时钟不变。专项tests/test_multi_action.py验证零PCM区间、精确时长及重叠拒绝，目标机物理音频仍待验收。依据[编排方案](../../版本/v0.5/技术方案/多段台词与动作编排方案.md)。

代码路径：`workbench/player.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

唯一QAudioSink音频输出和消费位置估算。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

48kHz单声道S16；会话期间持续零PCM，任务按局部偏移混入生成语音或模拟测试音；提交窗口≤100ms，每次最多20ms。processedUSecs扣保守50ms延迟后标estimated，不称硬件实测；software-clock标simulation。

## 验证与限制

音频设备/欠载/时钟停滞触发failure，停止输出；不以累计提交量直接确认已播。目标机须校准延迟及设备格式映射。当前持续设备输出未在音频硬件验证。



## 流式与动作完整性修正（2026-10-17）

新增availability回调和buffering。提交PCM不超过已解码视频供给；接近供给边界时suspend唯一QAudioSink，软件时钟也扣除暂停区间；至少恢复200ms供给或完整尾部就绪时resume。缓冲上限来自stream_settings.stall_seconds，默认30秒，超时明确失败。消费PTS不因缓冲等待增长，不重复语音，不以静音替代未生成内容。任务只在完整end_pts完成，语音长度结束不终止动作。物理设备暂停恢复尚需现场验证。

流式视频完整就绪后，允许额外提交2401采样（50ms加1采样取整余量）的零PCM，供扣除设备延迟后的消费钟到达end_pts；确认仍取设备时钟且上限为end_pts。未完整就绪不放宽供给。避免最后50ms永远无法消费的死锁。

微秒转换使用整数运算；Qt微秒钟向下取整后，2400采样恰好排空可能使消费停在end_pts-1。额外的1采样是静音余量，不增加任务PTS或伪造已播。diagnostic_state输出固定revision=stream-drain-2、pid、提交/基准采样、processed_us、局部PTS、视频供给、buffering、停滞毫秒与设备状态/错误码。

## 直播平台接收与输出（2026-10-19）

新增pcmPresented信号，从消费区间复制48kHz单声道S16含待机零PCM，供推流输出，不增加音频设备。消费计数取单调最大值，修正暂停时刻采样舍入造成的一采样倒退；缓冲消费不前进时不重复发语音。测试见test_live_output及原流式回归。

## 原片音效叠加（2026-10-26）

播放混音：任务含playback_audio时PCM从计划0开始，旧任务继续从speech_start开始；语音展示时间标记保持不变。待机音效也经同一Player/设备和pcmPresented推流副本输出。

本轮专项与播放回归验证见业务/技术主文档；真实设备和目标机仍待验收。


## 唯一输出的原声冷却

playback_segments/read_playback_wav识别tts-source-stereo-v1分轨，旧混音回退原始TTS并保留句间偏移。Player.offer在真正开始片段时调用OriginalAudioGate，tick按全局设备消费推进冷却，最终仅单声道PCM进入设备及推流。预加载不更新gate，新会话重建时钟。

依据：[原声控制方案](../../版本/v0.5/技术方案/原声标记与播放控制方案.md)。验证以相关隔离回归和前端类型/构建为准；真实设备、模型声音和目标机听感待验收。


同一会话设备重启保留剩余原声冷却，start_session接收稳定session_id；新会话才清空。
