# video_groups.py - 维护视频组共享字段、成员一致性及单视频组同步

代码路径：`backend/video_groups.py`。适用版本：v0.5（MVP），状态：开发实现/隔离回归。

## 视频组共享字段助手

GROUP_FIELDS定义用途、类别、情绪、说明、首尾姿态、允许说话；shared补默认并规范情绪排序，singleton_id给历史/独立素材确定组编号。`IDLE_PURPOSES`集中声明进入待机候选的用途（idle/idle_breath/transition），`SILENT_PURPOSES`声明默认不允许说话的用途（idle_breath/transition），供服务、上传和原声判定复用。ensure_group只在写流程创建或校验归属；members列出未移除成员，sync_singleton允许单视频更新共享规则，多成员不一致则拒绝；group_key给纯规划/旧测试对象提供稳定兼容组编号。依赖数据库实体，不读取媒体。测试覆盖一致性、人物隔离、导入与历史迁移；MySQL实际效果待验证。

依据：同版业务需求与视频组、评分调度技术方案；执行步骤见根目录全局待办.md。

## 场景与白平衡

共享编排字段含scene_id，缺失/None归一化为空字符串（历史待整理）；shared用于历史JSON的对称比较，避免旧0003迁移数据因缺少新字段误报不一致。组内素材不可跨场景，整个视频组归类由Materials执行。

依据同版《场景与素材白平衡方案》，验证及边界见《白平衡验证报告》。真实目标机及MuseTalk缓存性能未验收。


## 视频链接入

GROUP_FIELDS及DEFAULTS加入chain_only=false，缺字段旧JSON对称归一化。专用标记与组共享规则同步，不通过另建媒体库隔离。组规则编辑仍沿现有启用／确认失效机制。

依据：[视频链方案]()。开发专项与隔离回归见当前版本实施状态；真实模型、真实人物接缝及目标机持续运行仍需验收。
