# feedback.py - 用户反馈问题库的编号、创建、列表与更新

代码路径：`backend/drama/feedback.py`。
适用业务版本：v1.6。
状态：已实现服务与四条 REST 接口；2026-11-22 起经 MCP `feedback_query`/`feedback_create`/`feedback_update` 与前端“问题反馈”页共用同一批记录。

## 职责与需求依据

记录用户对成片或流程的反馈、agent 核查结论，以及问题产生时相关文档、提示词、规则和技能的版本快照。与审核问题库 `drama_issue` 分开：本库不参与审核流程，不自动判定问题是否成立。

依据：[用户反馈问题库业务需求](../../../版本/v1.6/问题反馈库/业务需求.md)、[技术方案](../../../版本/v1.6/问题反馈库/技术方案.md)。

## 入口与结构

类 `FeedbackService(service)`，只依赖 `service.db`，不调用模型。

| 方法 | 说明 |
| --- | --- |
| `create(db, payload)` | 校验 title、user_report，分配 `FB-%06d`，写入一条 `drama_feedback_issue` |
| `list(db, project_id, episode_id, status, category)` | 按项目、集、状态、分类过滤，按创建时间倒序 |
| `detail(db, issue_id)` | 支持内部 id 或 `FB-*` 编号 |
| `update(db, issue_id, payload)` | 更新状态、结论、下一步、解决进度、未解决、已解决、解决方案和快照，版本号加一 |

## 字段

业务字段存在独立表 `drama_feedback_issue` 的列里（不是 `entities.data`）：`code`、`title`、`project_id`、`episode_id`、`stage`、`category`、`severity`、`status`、`user_report`、`agent_findings`、`evidence`、`affected_segments`、`snapshots`、`next_actions`、`progress`、`unresolved`、`resolved`、`solution`、`reporter`、`resolution`、`version`、`created`、`updated`。

`progress` 记解决进度文字，`unresolved` 和 `resolved` 记未解决与已解决条目，`solution` 记实际解决方案；更新时解决项可从未解决移到已解决，不覆盖原描述。

快照每项记录 `type`、`id`、`skill_id`、`title`、`version`、`revision`、`digest`、`note`；取不到的版本写空，不猜。

## 约束

- 使用独立表 `drama_feedback_issue`，模型定义在 `backend/database.py` 的 `FeedbackIssue`。
- 编号首次入库后不变。
- 状态只允许 open、investigating、fixed、verified、ignored；分类与严重度有固定枚举，未知分类归入“其他”。
- 不复制文档或提示词正文，只记编号和版本。

## 验证与限制

- 第一条记录已通过脚本写入，包含十三组核查结论和 27 条版本快照，并带有解决进度、未解决、已解决和解决方案字段。
- `tests/test_drama_feedback.py` 覆盖编号分配、必填校验、状态/分类筛选、按编号读详情、更新解决字段、非法状态拒绝，以及页面接口与 MCP 共用同一批记录。
- 未找到本次创作任务记录，快照按当前文档和规则库版本记录，已在记录中注明；快照自动采集仍未实现。
- 独立表不在启动时自动创建；模拟环境需要显式建表（与 `backend/database.py` 其它独立表一致）。
