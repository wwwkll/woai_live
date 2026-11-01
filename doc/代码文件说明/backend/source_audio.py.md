# source_audio.py - 从原片解码音效，按时间线叠加TTS并发布播放音轨

代码路径：`backend/source_audio.py`。适用版本：v0.5；开发实现。

职责：从受管原片恢复音效，生成独立48kHz单声道S16播放混音；依据v0.5业务需求“素材原片音效与TTS叠加”。不修改代理、prepare缓存、TTS对象或speech_start/speech_end。

入口：source_pcm(path,start,duration)探测音轨后用受管FFmpeg解码指定区间，无音轨返回零PCM；有音轨但损坏/超时显式失败。asset_pcm支持reverse_job冻结源片区间，旧无声倒放产物也可读取源音效。plan_pcm按source_indices、fps、speed和tail_speed映射裁剪、循环和尾段到计划PTS；连续区间按速度推进，不逐帧重启音效。attach_playback_audio在原片PCM上按speech_start+audio_start叠加TTS，饱和限幅，保存独立playback_audio对象。

依赖：PyAV探测、FFmpeg（解码最长60秒等待）、NumPy插值和LocalStore。每计划分配end_pts长度PCM，原片只解码涉及区间；取消在素材段边界检查。变速采用重采样，音效音调随速度改变；不加入降噪、语音识别或BGM分离。日志由调用方audio.source_mix阶段记录。

验证：tests/test_source_audio.py覆盖无音轨、原片加TTS、限幅、裁剪、循环、尾段变速、反向映射和代理不变；真实音频设备、目标机效果及长素材资源占用待验收。
