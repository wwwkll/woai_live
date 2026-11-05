# source.py - 管理项目原文版本、按行引用、改编进度与创作读取记录

代码路径：backend/drama/source.py。
适用业务版本：v1.2。
状态：已实现；长文性能与目标机数据库压力待验收。

## 职责与需求依据

实现 [v1.2 短剧创作流程需求](../../../版本/v1.2/业务需求/v1.2短剧创作流程需求.md)第 2、4 节：项目原文多文档、不可变版本、按真实换行编号的 1 基行范围读取、每集主要改编/上下文回查来源、覆盖与缺口进度，以及创作任务内成功读取资料的自动记账。

## 入口与输入输出

- 原文文档：`list_documents`、`create_document`、`create_from_upload`（分块读取 UTF-8 文件）、`document_detail`、`read_range`、`apply_text`（append/insert/replace）、`revisions`、`update_document`、`delete_document`。
- 每集来源：`save_ref`、`list_refs`、`delete_ref`、`progress`。
- 创作任务：`begin_task`、`resume_task`、`close_task`、`task_detail`、`attach_material`、`record_read`、`read_records`、`merge_reads`。`begin_task` 创建新任务时检查前置阶段：导演设计需要本集剧本，转分镜需要剧本和导演设计（旧项目可用 `allow_legacy_upstream` 例外），写提示词需要分镜稿；缺失返回 `PREREQUISITE_MISSING` 和下一步建议。写剧本没有原文来源时只返回警告，不硬阻断，兼容原创输入；恢复已有任务不重新阻断。
- 审核组包辅助：`source_text` 按保存的文档版本重建引用区间文本。

实体仍使用现有 `entities` 表：`drama_source_document`、`drama_source_ref`、`drama_creation_task`、`drama_read_record`。正文按 UTF-8/LF 规范化并保存完整版本列表；导入上限读取 `config.drama.source_max_chars`，超限原子失败。

## 处理流程与依赖

范围读取只返回请求区间和行数，不扫描或返回整篇；超界返回 `SOURCE_RANGE_INVALID`。来源引用锁定文档版本与区间，主要改编与上下文回查分开，进度按主要区间并集计算缺口，不用最大结束行冒充完成。正文变更后逐条比较引用区间前后文本：内容不变不失效；变化只标记待核对并保留旧行号与旧版本，不静默迁移。

读取记录只在平台查询成功返回时由 MCP 调用追加，同资源、版本与用途合并区间；列表与空结果不冒充正文已读。任务按项目、集、阶段隔离，活动任务恢复沿用它自己的记录。

## 约束、异常与日志

删除仍被引用的原文会被拒绝。写操作支持 `version`/`revision` 乐观并发校验。任务关闭后拒绝继续记账。实现不启动后台线程，不轮询数据库。

## 验证与限制

`tests/test_drama_v12.py` 覆盖多文档、范围、缺口、尾部追加不失效、前插后引用待核对、旧版本回读、任务读取并集与 MCP 读取记账，以及新任务前置阶段阻断和写剧本来源警告。尚未验证超长文件内存占用、并发追加与目标机 MySQL 大字段性能。
