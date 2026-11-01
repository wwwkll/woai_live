# qwen.py - 封装Qwen3-TTS内核，按情绪指令生成单句语音音频

代码路径：`model_workers/qwen.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

Qwen3-TTS 1.7B CustomVoice句段封装内核。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

固定官方源码提交022e286b98fbec7e1e916cb940cdf532cd9f488e；QwenBackend从本地目录加载模型，查询音色，按情绪指令生成单句并通过PyAV重采样为48kHz单声道S16 WAV，返回实际样本数。

加载方式为先以CPU加载权重，再搬移到 `device` 并同步修正内部缓存的 `device`。原因是本机直接使用 `device_map='cuda:0'` 会触发访问冲突（0xC0000005）崩溃，属已知环境问题，不能改回。

## 验证与限制

不下载权重，串行模型访问，取消后拒收迟到音频；本机已有独立GPU模型环境与权重（路径见 `config/config.local.json` 的 `models.tts.model_path`），但本封装尚未接入控制服务和独立部署服务器，未在业务链路实机验证，不能标真实后端可用。

