# player.py

代码路径：`workbench/player.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

唯一QAudioSink音频输出和消费位置估算。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

48kHz单声道S16；会话期间持续零PCM，任务按局部偏移混入测试音；提交窗口≤100ms，每次最多20ms。processedUSecs扣保守50ms延迟后标estimated，不称硬件实测；software-clock标simulation。

## 验证与限制

音频设备/欠载/时钟停滞触发failure，停止输出；不以累计提交量直接确认已播。目标机须校准延迟及设备格式映射。当前持续设备输出未在音频硬件验证。

