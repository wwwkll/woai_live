# test_source_audio.py

代码路径：`tests/test_source_audio.py`。适用版本：v0.5；开发实现。

职责：原片音效恢复与TTS混音专项测试，适用v0.5。使用本地生成的常量/斜坡WAV、无声小MP4及临时LocalStore，不调用真实模型或音频设备。

入口：test_mix_and_silent_cache验证前置/收尾原音、TTS仅在语音区间叠加、S16限幅、原TTS与时间标记不变、既有代理字节不变及无音轨返回零；test_trim_loop_speed_tail_and_reverse验证裁剪、循环回绕、不同速度及反向源区间。

依赖：NumPy、wave、test_streaming.video及backend.source_audio。pytest断言失败即报告，不写入正式媒体库；临时对象由pytest回收。真实模型/音频设备和目标机性能不在测试范围。

播放器兼容：test_player_uses_plan_origin_for_mix_and_keeps_legacy_offset用Qt软件时钟验证新混音从计划0开始、旧TTS仍从speech_start开始，语音展示标记不变。


## 分轨文件与最后混音

原片/TTS分别封装双通道，OriginalAudioGate最终混为单声道，验证音量饱和与时间偏移；原代理字节不变。仍覆盖裁剪、内部循环、速度/尾速、反向映射、无音轨及旧偏移。

依据：[原声控制方案](../../版本/v0.5/技术方案/原声标记与播放控制方案.md)。验证以相关隔离回归和前端类型/构建为准；真实设备、模型声音和目标机听感待验收。


增加人物混合原声/TTS重叠时不解码原声、双通道原声全零而TTS采样不变的真实WAV专项。
