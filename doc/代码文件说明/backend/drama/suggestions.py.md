# suggestions.py - 审核建议库：固定编号、响应确认与放行统计

代码路径：`backend/drama/suggestions.py`。
适用业务版本：v1.5（见 [审核双线与Skill接入实施契约](../../../版本/v1.5/需求说明/审核双线与Skill接入/技术方案/实施契约.md) 第 3.1、3.2、4.1、4.2 节）。
状态：已实现阶段 1—2（建议存储、REST、MCP 三动作、建议协议与回归）；建议页面、真实模型质量与目标机效果未完成。

## 职责与需求依据

建议线用于记录“还有别的演法”，与缺陷问题库分开。本文件把每条建议变成可响应、可确认、可追溯的实体，数据复用 `entities` 表（不建新表），按 kind 区分：

- `drama_suggestion`：一条建议一行，记录当前状态与响应/确认结果；`parent` 为所属集。
- `drama_suggestion_event`：每次发现、响应或确认一行，只增不改；`parent` 为所属建议。

需求依据见 [审核双线与Skill接入需求](../../../版本/v1.5/需求说明/审核双线与Skill接入/业务需求/审核双线与Skill接入需求.md)：建议与缺陷分离、P0 未确认不得放行、每条建议必须响应、采纳后须经回归审核确认。实施决策见契约 K1（逻辑独立表、物理复用 entities）与 K2（独立 `suggestion` MCP 工具）。

## 入口与结构

- 常量：`STAGES`（写剧本、导演设计、转分镜，提示词阶段不建建议线）、`TARGET_TYPES`、`RANGE_TYPES`、`SEVERITIES`、`STATUSES`、`PENDING_STATUSES`、`FINAL_STATUSES`、`STAGE_FIELDS`。
- `SuggestionService`：
  - `create()`：新建建议，编号 `SUG-%06d` 由平台分配、终身不变。阶段、等级、目标类型和范围类型属硬校验；其他字段缺失不拒绝入库，写入 `missing_fields` 并置 `incomplete=true`，对应契约“不完整仍入库”。
  - `append_event()` / `events()`：记录并读取发现、响应、确认事件，只增不改。
  - `list()` / `detail()`：按项目、集、阶段、状态、等级、目标对象和轮次过滤；详情附带事件流。
  - `summary_counts()`：按状态与等级汇总，给出 P0/P1/P2 未确认数；P0 未确认时 `release_blocked=true`。P1 阈值属于规则线同轮口径，本文件只提供数量，不在阶段 1 判定。
  - `respond()`：修改方响应。`adopt` 进入“已采纳待修改”；`reject` 必须写理由并进入“已响应不采纳”；不直接放行。
  - `confirm()`：回归审核确认。`confirmed` 在已响应不采纳时进入“保留原案”，其他情况进入“已确认”；`rejected` 退回“已采纳待修改”。已确认、保留原案、目标已变更为终态，不能再响应或确认。
- `create_router()`：REST `/api/drama/suggestions*` 列表、详情、响应与确认入口；注册在 [main.py](../main.py.md)。

## 输入输出

输入为建议载荷：项目、集、阶段、目标对象与修订、轮次、范围、当前表现、证据、方案、代价、必须保留的边界、待补资料、验证方式、参考 Skill/版本、等级和追溯版本信息。输出为建议摘要（含状态、`incomplete`、`missing_fields`）与事件流。自由文本按字段上限截断；结构化字段只接受对象或数组，不猜测字符串内容。

## 依赖与调用关系

- [service.py](service.py.md)：事务与时区。
- [mcp_api.py](mcp_api.py.md)：`suggestion` 工具的 query、respond、confirm 动作调用本服务；建议不进入 `issues` 的问题统计。
- [main.py](../main.py.md)：创建实例、注册 REST，并把同一实例交给短剧 MCP。
- 后续阶段：建议线提示词、阶段审核装配与两轮矩阵会读取本服务的清单和统计，本文件不自行调用模型。

## 关键约束

- 编号不随内容或措辞变化；建议与缺陷分开存放，互不混用查询。
- P0 未确认阻断放行；确认和退回都要留事件，不能只改状态。
- 阶段 1 未做调用方身份校验：confirm 的“只有回归审核可调用”依赖 MCP 客户端分工，服务端只记录 operator，尚未接入凭据；这是已知限制，后续阶段与审核侧凭证一起补。
- 不写运行日志到数据库，不做定时查询。

## v1.5 阶段 2 增量（2026-11-11，建议线与回归）

- 新增 `SUGGESTION_PROTOCOL`、`SUGGESTION_PHRASES` 与 `PROTOCOL_VERSION=suggestion-v1`，由阶段审核追加到建议线系统提示词；每条建议记录协议版本。协议明确 `stage_fields` 按阶段填写：写剧本场景号、节拍起止、人物与是否触及台词；导演设计场景号、节拍起止、设计单元与戏剧意图；转分镜镜头、分镜段、组范围与切点。
- 新增 `parse_suggestions_tolerant()`：整体 JSON、截取括号、逐对象切分三级容错；缺字段的建议仍返回，入库时标记不完整。兼容模型用 `problem`/`fix` 表达当前表现与可选修改。
- 建建议时 `severity` 允许为空（缺项进 `missing_fields`），非空时仍只接受 P0/P1/P2；`range_type` 为空时按阶段取默认（转分镜 shot，其余 beat），便于不完整输出入库。
- 事件增加 `seq`，与创建时间一起排序，避免同一秒内发现、响应、确认顺序漂移。
- 阶段审核通过本服务写入矩阵建议、读取未确认清单、执行建议回归确认并统计 P0 放行阻断；本文件不调用模型。

## 相关验证

`tests/test_drama_suggestions.py` 覆盖编号固定递增、阶段/等级/目标/范围校验、不完整建议入库、采纳与不采纳、确认与退回、终态拦截、P0 放行阻断、建议不进问题库、列表过滤与事件顺序、REST 与 MCP 三动作、stdio 工具声明。
