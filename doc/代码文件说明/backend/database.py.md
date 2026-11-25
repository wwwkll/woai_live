# database.py - 定义业务实体模型并封装数据库连接、事务与运行事件索引

代码路径：`backend/database.py`。适用版本：v0.5，状态：开发实现。

定义SQLAlchemy的Base、Entity、Event、Receipt、FeedbackIssue和VideoGroup；Database封装本项目连接池、事务与增改查询，不在启动时建表。Entity为版本化JSON业务实体，asset额外通过group_id可空外键关联video_groups；非asset实体关系留空。VideoGroup保存人物、组名、共享编排JSON、版本和双精度时间。Event为旧MySQL运行事件兼容表，只读用于迁移前历史；新运行日志不再写入该表。Receipt按scope/key唯一保存幂等结果。FeedbackIssue对应独立表drama_feedback_issue，保存用户反馈问题、核查结论、解决进度、未解决、已解决、解决方案和版本快照；数组字段用JSON列，正文用text列。

`dump`仅为asset输出物理group_id，JSON与身份字段保持既有兼容；`change`递增版本/更新时间；`delete`用于明确要求物理删除的需求记录和未响应占位素材，其他业务对象仍用状态软删除。SQLite使用NullPool，MySQL地址由公共配置约束，时间字段双精度。0003通过显式迁移建组表并回填，不使用metadata.create_all升级真实库。测试fixture可用Base.metadata创建隔离库。反馈问题表与旧entities类型分离，旧记录迁移后删除。

验证包括组关系、迁移及核心事务回归；MySQL部署和生产并发仍需运行环境验证。依据：同版业务需求、视频组与评分调度方案、公共配置说明。

## 日志、轮询与策划读取增量（2026-10-28）

Database.initialize_events在业务schema核对后初始化本地RuntimeEvents，按模式/库配置指纹隔离，旧events最大seq作为边界；新本地游标不复用，启动时只读导入旧MySQL历史事件。event不再是静态方法：本地预留seq并挂到当前transaction的runtime_events清单，成功提交后可见、回滚删除；所有运行事件均不写业务Event，也不再区分审计白名单。events合并本地与旧MySQL历史事件，按seq去重，保持500条及过滤契约。旧表不删除，无DDL；SQLite在这里仅作独立运行索引，不改变业务库部署约束。失败不写回MySQL，提交后本地可见失败及极端崩溃窗口边界见日志方案。

依据当前v0.5[日志与轮询方案](../../版本/v0.5/技术方案/运行日志与轮询优化方案.md)及[策划工具方案](../../版本/v0.5/技术方案/策划多轮文稿读取方案.md)。隔离回归及专项验证，MySQL无运行日志写入的现场确认、供应商function支持和目标机长时效果待验收。

## 大JSON实体的列表读取（2026-10-31）

`Database.list`改为先按`created, id`只查主键，再用主键批量取整行并在Python中恢复顺序。短剧文档把整篇正文和历史版本放在`data` JSON里，MySQL对含大字段的整行做filesort会触发`Out of sort memory`；拆分后排序只处理主键，不再依赖服务器排序缓冲大小。`tests/test_core.py`与短剧回归通过，直播查询语义和返回顺序不变。

