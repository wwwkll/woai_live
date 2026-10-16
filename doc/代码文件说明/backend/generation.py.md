# generation.py

代码路径：`backend/generation.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

可脱离弹幕与展示层调用的表演生成模块。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

PerformanceRequest包含配置版本、音色、句段、起止状态与随机种子；PerformanceEngine.generate调用注入的speech后端、写音频对象，按真实样本数调用同一编排器，返回segments/plan/sample_count。

## 验证与限制

取消在句段边界及规划前检查，迟到结果由业务层再校验。独立调用测试不创建会话/任务或记忆。当前编排使用首段动作请求覆盖全部音频；逐句动作与真实口型帧输出尚未接入。

