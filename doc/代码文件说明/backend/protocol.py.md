# protocol.py - 定义本地媒体控制封包、共享内存环和消费时钟校验

代码路径：`backend/protocol.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

本地媒体v1的控制封包、共享内存槽位基础和消费时钟校验。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

encode/receive使用4字节小端长度、UTF-8 JSON、1MiB上限与整体读取期限。SharedRing为单生产者/消费者，Condition/RLock同步FREE→WRITING→READY→READING→FREE；epoch与generation拒绝旧通知，满环有期限等待，abort唤醒等待者。ConsumptionClock只接受消费量或提交量减排队量。

控制封包要求JSON对象，message_id/type/epoch为非空字符串，payload为对象。共享环另保存每槽有效长度，读取和释放验证描述符长度与标识类型；伪造长度被拒绝且不改变状态，不能跨槽读取。分包UTF-8、半包断连、错误长度/释放和满环取消均有测试。

## 验证与限制

所有者close负责unlink；子进程只close映射。测试有真实spawn跨进程写读、满环、重复释放、旧通知、取消和时钟倒退。完整OFFER/ACCEPT/START握手、Worker到Qt主媒体桥尚未实现；不能把基础类测试当完整协议验收。

