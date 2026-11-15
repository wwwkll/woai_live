# issues.py - 审核问题库：固定编号、状态机与合并申请

代码路径：`backend/drama/issues.py`。
适用业务版本：v1.4（见 [审核问题库与回归确认方案](../../../版本/v1.4/技术方案/审核问题库与回归确认方案.md)）。
状态：已实现（REST 与服务端能力），回归确认与矩阵注入的实际调用见 stage_review.py。

## 职责与需求依据

阶段矩阵审核产出的过去只是当轮报告；本文件把每条“问题”变成跨轮可追踪的实体：谁提的、修改方是否已提交、回归是否确认关闭。数据仍复用 `entities` 表（不建新表），按_kind 区分：

- `drama_issue`：一条问题一行，记录当前认定状态；`parent` 为所属集。
- `drama_issue_event`：每次发现、裁决或人工操作一行，只增不改；`parent` 为所属问题。

需求依据见 v1.4 [审核问题库与回归确认需求](../../../版本/v1.4/业务需求/审核问题库与回归确认需求.md)第 3 节与[技术方案](../../../版本/v1.4/技术方案/审核问题库与回归确认方案.md)第 3—8 节：两张表（问题表＋发现记录表）、状态机（open、submitted、closed、reopened、merged、uncertain）、固定编号、合并“提出—确认”流。

## 入口与结构

- 常量：`ISSUE_TYPES`（13 类人工冻结名单，和 [stage_review.py](stage_review.py.md) 的注入提示词共用），`SEVERITIES`、`STATUSES`、`OPEN_STATES`、`CONCLUSIONS`。
- `IssueService`：
  - `create()`：新建问题，编号 `ISS-%06d` 由平台分配、终身不变。类型不在 13 类名单内直接拒绝，防止模型自创类型让统计失效。
  - `append_event()`：写发现/裁决/人工事件，只增不改；每条带自增 `seq`，与创建时间一起排序，避免同一秒内事件顺序漂移。
  - `list()` / `open_list()` / `detail()`：按项目、集、阶段、状态、类型、等级、来源过滤；`open_list` 附带首次发现时的来源键（规则标题＋段序），供矩阵段区分“本段提过的”。
  - `mark_submitted()`：修复方声明已提交修改，只是主张、不关闭。
  - `ruling()`：回归结论逐条写回；只有这里能关闭问题（fixed / not_applicable → closed，present → reopened 或 open，uncertain → uncertain 保持未解决），不意味着由本文件自身调用模型。
  - `request_merge()` / `decide_merge()`：合并申请由修复方提交，状态不变；裁决批准后原问题标记 merged、`merged_into` 指向目标，原编号与事件记录保留。
- `create_router()`：REST `/api/drama/issues*` 列表、详情、提交、合并申请与裁决入口；注册在 [main.py](../main.py.md)。

## 输入输出

输入为审核/回归/修复方提交的问题载荷：类型、等级、位置、描述、证据、建议、轮次、文档与规则版本。输出提供问题汇总（含状态、合并请求、事件流）。所有自由文本截断至字段上限；原文不落库。

## 依赖与调用关系

- [service.py](service.py.md)：事务与时区。
- [stage_review.py](stage_review.py.md)：`main.py` 把本服务注入 StageReviewService，用于回归确认写回、矩阵新发现落库、未关闭清单注入。
- [mcp_api.py](mcp_api.py.md)：修复方经 MCP 的查询、提交修改与合并申请动作会调用到本文件的实例方法。

## 关键约束

- 不允许 MCP 直接关闭问题；关闭只能由回归确认产生。
- `first_round`、`occurrences` 等字段为模型判定的结论缓存，只能展示使用，不能当考核口径。
- 编号不随内容变化；匹配与其裁决由审核模型负责，本文件只负责记账和追溯。

## 相关验证

- `tests/test_drama_issues.py` 覆盖编号固定递增、类型名单校验、状态流转（关闭、复发、不确定）、提交不关闭、合并申请—裁决、清单过滤、事件只增和 MCP 动作；2026-11-15 起增加批量声明修改（成功、跳过已关闭、失败）用例。

## 2026-11-15 增量（批量声明已修改）

新增 `MAX_BATCH = 100` 与 `mark_submitted_many(db, items)`：一次提交多条问题声明，每项传问题编号和可选说明。逐条调用单条声明逻辑，已关闭或已合并的问题返回 `skipped` 和原因，单条失败（缺编号、编号不存在）返回 `failed`，不影响其他条目；返回 `updated`、`skipped`、`failed` 计数和逐条结果。同一请求内编号不得重复。只声明已修改，不关闭问题；关闭仍只能由回归确认产生。
