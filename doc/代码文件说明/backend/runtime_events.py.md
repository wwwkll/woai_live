# runtime_events.py - 在本地SQLite索引运行事件，支持查询、重放和清理

代码路径：backend/runtime_events.py。适用版本：v0.5。状态：开发实现。依据[日志与轮询方案](../../版本/v0.5/技术方案/运行日志与轮询优化方案.md)。

RuntimeEvents用标准库sqlite3在受管日志目录建立独立事件索引，序号/关联id/时间索引和JSON数据与业务MySQL分离。reserve产生未提交记录，finish按业务提交/回滚标记可见或移除；query止于最早未确认seq，支持任务、会话、kind前缀、时间及500条查询。latest提供最新设备诊断；replay按event_id去重；import_audit仅把旧MySQL已提交历史事件只读导入本地索引。

所有运行事件都只写本地索引和JSONL，不写业务events表；原AUDIT_KINDS白名单已移除。redact递归移除凭据字段；单条最多1MiB，主文件默认128MiB且文件保留期限可配置。cleanup定期或满容量后按旧已提交事件淘汰并回收页、记录pruned_through以允许查询旧历史；sqlite_sequence保留不复用。满后仅一次清理重试，不转写MySQL。temporary journal另计，文件由部署账户目录继承权限，不提供网络数据库入口。

每次连接显式关闭，线程共享RLock。error反馈主控制循环；finish失败记pending_finishes，probe先重试后探测。启动丢弃崩溃遗留未确认运行事件，旧MySQL历史事件可只读补齐；本地与业务库非分布式原子提交，极端崩溃窗口可缺普通运行日志，不能推断业务未执行。专项验证提交/回滚、顺序屏障、重启、历史、清理、硬容量淘汰、spool去重及写入恢复；目标机真满盘/断电及长期吞吐待验收。
