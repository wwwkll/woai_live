# schemas.py

代码路径：`backend/schemas.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

Pydantic业务输入模型与边界校验。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

Avatar、Service、AssetEdit、VoicePreview、Message、TestPlan、PlaybackAck拒绝未知字段，裁剪字符串；约束人设/文本长度、记忆轮数、速度、情绪和测试时长。VoicePreview限制200字与四种情绪；AssetEdit可携带manual_overrides。实际引用、会话锁、裁剪有效性由Service进一步校验。

## 验证与限制

Message空白/超长、冻结配置及API非法请求均有测试。当前只接受完整片段循环与末尾结束，不支持内部安全切点字段。

