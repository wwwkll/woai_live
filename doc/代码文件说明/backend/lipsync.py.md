# lipsync.py - 按启动门槛与容量管理单句口型音频的流式缓冲状态

代码路径：`backend/lipsync.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

本地口型流式的有界缓冲与欠载判定。依据 `doc/公共/技术规范/本地媒体协议v1.md` 的启动门槛、低水位与视频环容量，以及 `LIPSYNC_API.md` 的输出侧流式契约。

## 入口、处理与约束

`SegmentBuffer(startup_ms=1000, capacity_ms=2000)` 以48kHz tick计量单句缓冲，状态为 filling→ready→playing→done，另有 underrun。`push` 超过容量抛 `BufferFull`，要求生产者暂停拉流；`start` 未达启动门槛抛 `BufferEmpty`；`consume` 不足时清零并累计欠载；`finish` 用于区分正常结束与欠载。参数必须为整数毫秒且容量不小于门槛。

## 验证与限制

已有单元测试覆盖启动门槛、容量上限、满缓冲拒绝、欠载计数与状态迁移。该模块只描述缓冲语义，尚未接入媒体桥生产/消费线程；真实吞吐与欠载曲线需由 `scripts/lipsync_probe.py` 在目标机实测。
