# video_groups.py

代码路径：`backend/video_groups.py`。适用版本：v0.5（MVP），状态：开发实现/隔离回归。

## 视频组共享字段助手

GROUP_FIELDS定义用途、类别、情绪、说明、首尾姿态、允许说话；shared补默认并规范情绪排序，singleton_id给历史/独立素材确定组编号。ensure_group只在写流程创建或校验归属；members列出未移除成员，sync_singleton允许单视频更新共享规则，多成员不一致则拒绝；group_key给纯规划/旧测试对象提供稳定兼容组编号。依赖数据库实体，不读取媒体。测试覆盖一致性、人物隔离、导入与历史迁移；MySQL实际效果待验证。

依据：同版业务需求与视频组、评分调度技术方案；执行步骤见根目录全局待办.md。
