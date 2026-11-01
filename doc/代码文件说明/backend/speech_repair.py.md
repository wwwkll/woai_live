# speech_repair.py - 语音超长时调用模型改写句段，并复核时长和修改范围

代码路径：`backend/speech_repair.py`。适用v0.5。对应[语音超长返修需求](../../版本/v0.5/业务需求/语音超长反馈与重新生成需求.md)及[方案](../../版本/v0.5/技术方案/语音超长反馈与重新生成方案.md)。状态：开发实现，真实模型与目标机待验收。

## 职责与入口

`SpeechDurationRepair`由Service每任务创建一次，`__call__(segment, error, assets)`接收当前未发布句段和结构化容量错误，返回经校验的新句段；`accepted`在新TTS及编排成功后记录实际时长。`SpeechRepairError`表示不可恢复的语义返修失败，不代表默认素材库失效。调用方可独立注入取消和audit，不依赖数据库或GPU。

## 输入输出与约束

保留原问题、冻结模板／场景／目录／记忆及固定的完整回复上下文。反馈含实际视频总时长、可说话容量、TTS时长、容量90%目标、模式和可改范围，沿用decision_messages及validate_decision；视频组可选组或分类并改词，视频链只改词。只允许一个原段号，保护emotion、tts_instruct、before、原问题引用、链意图及整条800字预算。字节超限直接失败，不裁剪目录或重写用户正文。

任务共享2次，首次返修起固定总期限；本地DeepSeek副本的单次请求期限收窄到剩余窗口。check在调用前后及accepted复核取消和期限，不能取消在途HTTP但拒绝迟到结果。非法结构、无变化或网络失败不盲目重发。audit阶段为started/proposed/rejected/completed/failed，完整文本只由Service保存业务记录；本模块不输出凭据或日志正文。

## 验证

`tests/test_speech_repair_context.py`保留真实DeepSeek HTTP封包，验证13次初始／返修请求的上下文、两轮新时长、组／链修改范围及业务快照一致性，含Service多句路径。详细证据见[上下文模拟报告](../../版本/v0.5/语音超长返修上下文模拟验证报告.md)。

`tests/test_speech_repair.py`验证原问题与模板保留、实际TTS复检、重选语音复用、链成员锁定、跨段额度、越界修改、取消及网络不重试。模拟和HTTP替身不能证明真实模型的语义保真、逐字文稿遵循或目标机等待体验。
