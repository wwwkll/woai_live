# test_live_platforms.py

代码路径：`tests/test_live_platforms.py`。适用版本：v0.5当前增量F01/F10。使用test_core.client隔离SQLite、对象与Vault，不接真实直播平台。

覆盖来源跨平台去重、不同事件相同文本、礼物不进入AI或调用模型、累计乱序、候选容量、暂停/无会话/旧事件/测试数据、官方事件映射、压缩协议头和签名。真实本机WebSocket验证连接、收取、去重、断开；B站HTTP/长连替身验证start、op7/op8认证、双心跳及end，重复开始不重复创建场次。

推流设置检查GET不回显、POST解析须控制认证及运行会话、校验错误不包含凭据、房间不匹配拒绝。Windows真实Vault测试需同用户DPAPI能力。测试通过不能代替官方账号授权、抖音外部插件/工具接入或目标房间验收。
