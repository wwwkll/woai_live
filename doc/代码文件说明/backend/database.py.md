# database.py

代码路径：`backend/database.py`。适用版本：v0.5，状态：开发实现。

定义SQLAlchemy的Base、Entity、Event、Receipt和VideoGroup；Database封装本项目连接池、事务与增改查询，不在启动时建表。Entity为版本化JSON业务实体，asset额外通过group_id可空外键关联video_groups；非asset实体关系留空。VideoGroup保存人物、组名、共享编排JSON、版本和双精度时间。Event保存任务/会话事件，Receipt按scope/key唯一保存幂等结果。

`dump`仅为asset输出物理group_id，JSON与身份字段保持既有兼容；`change`递增版本/更新时间。SQLite使用NullPool，MySQL地址由公共配置约束，时间字段双精度。0003通过显式迁移建组表并回填，不使用metadata.create_all升级真实库。测试fixture可用Base.metadata创建隔离库。

验证包括组关系、迁移及核心事务回归；MySQL部署和生产并发仍需运行环境验证。依据：同版业务需求、视频组与评分调度方案、公共配置说明。
