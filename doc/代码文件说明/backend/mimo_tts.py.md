# mimo_tts.py - 适配MiMo云端语音合成并输出48kHz WAV音频

代码路径：`backend/mimo_tts.py`。适用业务版本：v0.5，已实现云端TTS适配。依据[MiMo语音接口](../../公共/技术规范/MiMo语音接口.md)。

`MIMO_MODELS`、`MIMO_VOICES`提供已实现模型与音色目录；`validate_endpoint`拒绝非HTTPS、内嵌凭据、查询串及完整请求路径；`validate_voice`约束模型对应模式、音色、描述与参数，拒绝沿用本地抽卡参数。基础地址允许根地址或/v1并规范化。

`MiMoTTS.synthesize`接受正文、voice、description、instruct，使用httpx独立客户端向chat/completions请求非流式WAV，assistant保存原文，user承载描述与语气，设计模型禁用文本润色。返回48kHz单声道S16 WAV字节与音色元数据，复用adapters.resample_wav；SpeechModels和后台试听调用此适配。`check`执行一次短句合成。

API Key仅放请求头，客户端不继承代理环境、不跟随重定向、不自动重试。超时120秒、响应64MiB上限。HTTP错误、网络/超时及无效Base64/WAV均转换为脱敏ValueError；不记录响应或原始凭据。客户端及响应通过上下文关闭，内存结果随调用结束释放。

`MiMoTTS.parallel=True` 声明云端服务支持并发合成；runtime_media据此在逐句发布时并行预取后续句段，MuseTalk提交和播放顺序不变。本地TTS不声明该能力，仍顺序合成。并发请求各自使用独立httpx客户端，不共享连接或可变状态。

测试见`tests/test_mimo_tts.py`：官方消息结构、两种模型、音频格式、错误、默认地址与参数隔离。预置模型已完成本机真实短句合成及文件桥播放；VoiceDesign目前仅离线验证，不承诺流式、音色设计稳定身份或目标机性能。
