# test_mimo_tts.py

代码路径：`tests/test_mimo_tts.py`。适用版本：v0.5。依据[MiMo语音接口](../../公共/技术规范/MiMo语音接口.md)。

使用httpx.MockTransport截获请求，并以标准库wave生成24kHz测试WAV；不访问云端、不启动GPU、不使用真实密钥。audio_bytes生成测试音频，remote夹具注入响应/状态/超时，测试两种模型经正式SpeechModels入口后的请求角色、正文不变、语气/描述和48kHz S16单声道结果。

覆盖认证/权限/限额/服务/重定向错误、不重试及错误脱敏，非法JSON结构/Base64/非WAV响应，缺密钥、超时、旧Qwen参数及错误基础地址拒绝。API配置/音色迁移与真实文件桥分派测试位于test_core.py。输入输出为测试夹具与断言；全部网络为替身，不证明云端人声效果或性能。由pytest统一收集，无独立进程或持久资源。
