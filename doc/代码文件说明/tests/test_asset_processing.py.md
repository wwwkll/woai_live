# test_asset_processing.py

代码路径：`tests/test_asset_processing.py`。适用v0.5，依据[统一处理方案](../../版本/v0.5/技术方案/视频素材交互与统一处理方案.md)。

复用test_core.client/seed及test_planning.create/turn，在隔离SQLite、对象目录和FastAPI TestClient中验证：健康步骤不重复、批量asset_ids交集、重复启用跳过、异常筛选和group_counts一致、阻塞原因与启用错误一致、策划成品无需采用即可启用、移除后卡片/批次/有无成品/素材列表同步消失，以及媒体线程发布后执行process_check_pending检查。

部分用例停止工人后用替身精确控制阶段，其他用例使用实际串行队列并限定3秒等待。测试数据库与对象由fixture回收，未访问真实模型或用户运行数据。当前四项开发测试通过，真实GPU、口型服务和目标机未验收。

强制更新用例验证已完成选中项目仍入队、颜色代次更新和候选清除、未选中项目不变、重复在途请求拒绝、force类型与空选择校验、选择与筛选交集、媒体发布后再次检查，以及旧批次auto_enable不会重新启用原停用视频。均为隔离数据和队列/媒体替身，不调用真实模型。
