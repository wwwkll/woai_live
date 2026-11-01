# streaming.py - 把合成画面与PCM编码并推流到直播平台的输出器

代码路径：`workbench/streaming.py`。适用版本：v0.5当前增量F10。状态：开发实现及本机RTMP验证，真实平台/长时同步待验收。

## 入口与关系

StreamOutput由Bridge拥有，start冻结两平台之一的目标/规格，offer接收最终BGRA QImage和1920样本S16 PCM，status返回脱敏状态，stop回收。command生成FFmpeg参数；子进程参数不进入日志。依据直播推流方案，不启动LLM/TTS/口型或本地第二音频设备。

## 处理与资源

主线程非阻塞投递到8帧有界队列，工作线程将rawvideo及pcm_s16le通过PyAV封为NUT，单管道送FFmpeg，转H.264/AAC FLV到RTMP/RTMPS。PTS为25fps视频和48kHz音频统一时间线；正确处理PyAV行stride。输出尺寸/码率冻结，视频GOP50，音频128kbps。

看门狗检测2秒未投递或8秒写入停滞，队列满立即失败；只终止本模块拥有的进程。stderr丢弃，progress仅解析out_time_us；输出中不等于观众端已接通。停止终止进程并回收管道/线程及队列中的画面副本，迟到旧进度不覆盖新输出；不重播语音，不阻塞本地播放器。网络异常须手动重新开始。

## 验证

tests/test_live_output.py用本机FFmpeg RTMP服务验证H.264/AAC、像素/尺寸及音频，另测堵塞非阻塞和错误脱敏。目标机编码负载、Qt采样抖动、真实账号及长期漂移未验证。
