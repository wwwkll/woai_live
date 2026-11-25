# source.py - 管理项目原文版本、按行引用、改编进度与创作读取记录

代码路径：backend/drama/source.py。
适用业务版本：v1.2。
状态：已实现；长文性能与目标机数据库压力待验收。

## 职责与需求依据

实现 [v1.2 短剧创作流程需求](../../../版本/v1.2/业务需求/v1.2短剧创作流程需求.md)第 2、4 节：项目原文多文档、不可变版本、按真实换行编号的 1 基行范围读取、每集主要改编/上下文回查来源、覆盖与缺口进度，以及创作任务内成功读取资料的自动记账。

## 入口与输入输出

- 原文文档：`list_documents`、`create_document`、`create_from_upload`（分块读取 UTF-8 文件）、`document_detail`、`read_range`、`apply_text`（append/insert/replace）、`revisions`、`update_document`、`delete_document`、`search_text`（2026-11-14 新增）。
- 每集来源：`save_ref`、`list_refs`、`delete_ref`、`progress`。
- 创作任务：`begin_task`、`resume_task`、`close_task`、`task_detail`、`attach_material`、`record_read`、`read_records`、`merge_reads`。`begin_task` 创建新任务时检查前置阶段：导演设计需要本集剧本，转分镜只要求本集导演设计（2026-11-18 起不再要求剧本和原文，旧项目可用 `allow_legacy_upstream` 例外），写提示词需要分镜稿；缺失返回 `PREREQUISITE_MISSING` 和下一步建议。写剧本没有原文来源时只返回警告，不硬阻断，兼容原创输入；恢复已有任务不重新阻断。
- 项目读取记录（2026-11-22）：`record_project_read` 在没有创作任务时按项目记账，固定编号 `readproj-<项目>-<类型>-<编号>`，同一资料重复读只合并区间；`project_read_records` 汇总每条资料读过的行数、总行数与是否读完，供开工可参考清单和必读阅读门槛使用。
- 审核组包辅助：`source_text` 按保存的文档版本重建引用区间文本。

实体仍使用现有 `entities` 表：`drama_source_document`、`drama_source_ref`、`drama_creation_task`、`drama_read_record`。正文按 UTF-8/LF 规范化并保存完整版本列表；导入上限读取 `config.drama.source_max_chars`，超限原子失败。

## 处理流程与依赖

范围读取只返回请求区间和行数，不扫描或返回整篇；超界返回 `SOURCE_RANGE_INVALID`。来源引用锁定文档版本与区间，主要改编与上下文回查分开，进度按主要区间并集计算缺口，不用最大结束行冒充完成。正文变更后逐条比较引用区间前后文本：内容不变不失效；变化只标记待核对并保留旧行号与旧版本，不静默迁移。

读取记录只在平台查询成功返回时由 MCP 调用追加，同资源、版本与用途合并区间；列表与空结果不冒充正文已读。任务按项目、集、阶段隔离，活动任务恢复沿用它自己的记录。没有创作任务的读取按项目记账，用于跨任务追溯“他这段时间读过什么”。

## 约束、异常与日志

删除仍被引用的原文会被拒绝。写操作支持 `version`/`revision` 乐观并发校验。任务关闭后拒绝继续记账。实现不启动后台线程，不轮询数据库。

## 验证与限制

`tests/test_drama_v12.py` 覆盖多文档、范围、缺口、尾部追加不失效、前插后引用待核对、旧版本回读、任务读取并集与 MCP 读取记账，以及新任务前置阶段阻断和写剧本来源警告。尚未验证超长文件内存占用、并发追加与目标机 MySQL 大字段性能。

## 2026-11-14 增量（集范围与全文检索）

- **覆盖集范围**：原文记录新增 `episode_start`、`episode_end`。创建与更新都校验“同时填写、起始不大于结束”；只填一个或顺序颠倒返回 `INVALID_ARGUMENT`。两个字段为空表示未登记，不参与按集检索；`summary` 与列表一并返回。
- **全文检索**：`search_text` 在指定项目的原文正文中按行匹配，支持指定一份或多份原文、行号闭区间、单集、标题关键词、上下文行数与结果上限。结果按文件分组，每份含编号、标题、版本、集范围、行数与命中列表；每条命中带行号、命中行、匹配位置和可定位到的章节标题（找不到章节行时为空的，不推断）。
- **空结果原因**：返回 `empty_reason` 区分 `project_has_no_source`、`source_not_found`、`episode_range_missing`、`no_match`；按集检索时未登记集范围的文件不参与并计入 `skipped_no_range`，避免把“没登记”误报成“没有内容”。超过上限返回 `truncated=true`，不静默截断。
- **边界**：只读当前版本正文，不查历史版本；只在内存扫描，不写数据库、不触发审核、不新增轮询；关键词匹配复用全文查找的同一套规则。
- **验证**：`tests/test_mcp_grep.py` 新增原文检索用例，覆盖跨文件、指定文件、行范围、按集、未登记集范围、文件不存在、无命中、项目无原文和范围参数错误。

## 2026-11-23 增量（中文编码兼容）

- 原文导入按 UTF-8 优先、GB18030 兜底解码；记事本默认存的 GBK 原文不再被拒收。
