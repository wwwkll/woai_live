# test_lip_cache.py

代码路径：`tests/test_lip_cache.py`。适用版本：v0.5；平台开发验证，不代表真实服务验收。

## 职责与依据

验证[强制重建与安全清理需求](../../公共/技术规范/MuseTalk强制重建素材缓存需求.md)对应的LocalLipSync、LipCache及颜色媒体候选重试。使用test_core.client隔离数据库/对象目录和httpx.MockTransport，不调用真实模型或删除真实缓存。

## 输入输出与关键约束

参数化构造能力不支持、忽略force、缺代次、完整清单标志/数量不一致、共享保留及占用延迟；断言强制失败不伪装成功，普通prepare保持旧请求，引用登记须响应确认。隔离绑定验证force传递、同键旧代次拒绝、全库历史引用保护、不登记不删除、远程失败独立持久化、冲突及未知结果仅凭明确归属恢复。候选重试禁止重新转码，核对force及发布证据。

## 依赖、异常与验证

依赖pytest、httpx、现有TestClient及项目数据库。测试停止素材后台线程以控制执行顺序，模拟清理状态与事务，无长期后台服务。预期异常用pytest.raises验证；真实源码契约另见test_musetalk_contract；运行服务的协议兼容、GPU耗时、磁盘回收和跨服务并发留待联调。

补充覆盖同代理服务算法换key时保留retired绑定，及本地清单/绑定/释放API在模拟模式不触达真实缓存。

实际服务适配专项还覆盖无引用回显、references二元数组、单次完整清单统计保留、清单不可达/代次变化时保留prepare成功但阻止删除、HTTP 200 conflict/failed以及reason错误映射。


## 队列控制与故障诊断（2026-10-27）

新增HTTP503 detail保留用例，分别覆盖管理器不可用、GPU租约及渲染锁等待，不把三者混为GPU超时。最后扩展回归按用户要求中止，已有专项结果与最终手测边界见队列方案。

## GPU线程异步收尾（2026-10-27修订03）

口型prepare改在GPU线程执行后，`process_color_media`调用点增加`eventually`等待GPU线程收尾再核对发布/失败结论，断言内容不变；替换媒体normalize/prepare为同步替身，不等待真实GPU。
