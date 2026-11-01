# live_platforms.py - 接收B站与抖音直播事件，去重分流弹幕和礼物

代码路径：`backend/live_platforms.py`。适用版本：v0.5当前增量F01。状态：已实现接收核心、B站官方适配和抖音本地事件桥；真实平台未验收。

## 职责与入口

LiveConnection/LiveEvent严格定义配置和事件；ingest负责持久去重、普通弹幕与礼物分流；normalize处理B站官方消息、抖音OPEN_LIVE_DATA和版本1桥事件。LiveInputs提供settings/save/status/start/stop/shutdown，供main.py API及服务生命周期调用。依据为直播平台接入需求与方案。

## 流程与依赖

websockets同步线程每平台一个，HTTP请求使用httpx；B站signed_headers为直播开放平台1.0签名，packet/unpack处理16字节大端、多包及zlib/brotli。应用start获取场次/长连，认证后收取，20秒双心跳，退出end。桥仅连接本机，令牌放Authorization，不接受URL查询凭据。

ingest在service.lock和单事务内按SHA256来源主键创建live_event；普通评论只在运行会话、非测试、未过时且接纳未停止时创建原有message，复用5条候选容量。礼物写live_gift，累计连击取最大值，完全不调用生成。配置复用settings实体，敏感值只保存Vault引用；空值保留，显式清除，接收运行时拒绝改配置。

## 生命周期、异常与验证

最大消息/展开1MiB、嵌套3层、WebSocket队列8条；最多5次有界退避重连。断开设置取消事件并关闭socket，退出不自动恢复采集。错误使用固定脱敏提示，非法事件计rejected，来源记录按业务保留期清理。source_time不覆盖首次接收时间，暂停/无会话不回灌。测试采集不进AI。

tests/test_live_platforms.py覆盖去重、分流、礼物乱序、TTL边界、真实本机WebSocket、B站官方生命周期替身、签名/压缩及凭据。抖音原生PipeSDK插件、具体外部工具和真实账号均未落地，不能称已直接读取直播伴侣。
