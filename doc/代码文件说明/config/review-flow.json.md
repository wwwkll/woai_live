# review-flow.json - 审核流程与节点资料的本地配置文件

代码路径：`config/review-flow.json`。
适用业务版本：v1.6。
状态：配置契约，已实现；内置默认值保持 v1.6 改造前口径，仓库随附配置按当前采用流程定制。

## 职责与需求依据

四阶段审核的轮次、顺序、阈值、放行口径和每个节点装入哪些资料，统一从这份文件读取；后端不写死这些规则。由 `backend/drama/review_flow.py` 加载和校验，`backend/main.py` 启动时注入审核服务。依据 [v1.6 审核与文档需求总览](../../版本/v1.6/审核流程可配置/审核与文档需求总览.md)与 [配置说明](../../公共/技术规范/配置说明.md)。

## 配置结构

顶层：

- `version`：整数，配置修订号，写入审核记录。
- `stages`：阶段 → 线（`rule` / `suggestion`）→ 流程。
- `nodes`：阶段 → 线 → `matrix` / `regression` → 资料槽位；缺省字段与内置默认值合并，空对象表示全部用默认。嵌套的 `skills`、`project_docs` 也按字段合并，只写部分开关时其余默认项保留。

流程字段：

- `judge`：`thresholds`（规则线按 P0/P1/P2 阈值）或 `p0_pending`（建议线只按 P0 未确认阻断）。
- `rounds`：跨提交步骤表，每轮是非空步骤数组；步骤 `type` 为 `matrix`（可带 `round`）或 `regression`（`when=always|open_items`、`on_fail=continue|block`）。
- `thresholds`：矩阵轮次 → `{P0, P1, P2}` 上限；只用于规则线。
- `release`：`blocking`（阻断等级）与 `record`（只记录等级）。

节点字段：`candidate`、`upstream`、`rules`、`skills`、`project_docs`、`creation_reads`、`attachments`、`asset_requests`、`issues`、`suggestions`、`previous_round_issues`、`rule_changes`、`merge_requests`；含义与默认值见 `review_flow.py` 的 `default_node`。`upstream` 只能取当前阶段允许的上游；当前配置把转分镜四个节点的上游写成导演设计和前几集交接，不再装剧本。

## 当前配置

- 写剧本、转分镜：规则线与建议线均为“矩阵；回归”（矩阵 1 次、回归最多 1 次），规则线阈值只保留第 1 轮 P0=0、P1=0、P2≤3。
- 导演设计：规则线与建议线均为“矩阵→矩阵→回归”（矩阵 2 次、回归最多 1 次）；规则线第 2 轮阈值为 P0=0、P1≤1、P2≤4。
- 写提示词：只有规则线，只保留“矩阵”一步（矩阵 1 次、不跑回归）；建议线产品层禁用。
- 放行默认只阻断 P0，未关闭的 P1/P2 写入放行清单。
- 当前随仓库提供的配置只写了转分镜四个节点的 `upstream`（导演设计、前几集交接）；其余节点全部使用内置默认资料槽位。

## 约束与异常

- 修改后重启后端生效；进行中的审核继续使用启动时注入的配置。审核记录保存提交时的版本与校验值用于回溯，尚未按快照恢复执行。
- 非法 JSON、未知阶段、未知字段、非法步骤/阈值/资料槽位在启动时抛错，服务不启动，不静默回退。顶层只允许 `version`、`stages`、`nodes`；阶段线只允许 `judge`、`rounds`、`thresholds`、`release`；步骤只允许 `type`、`when`、`on_fail`、`round`。
- 规则线阈值必须至少覆盖第一轮矩阵；缺少某一轮时沿用前一轮配置并告警，完全无可用阈值时启动失败。
- 当前版本技能只支持 `mode=none|referenced`、`revision=current`；配置 `all_stage` 或 `referenced_first` 会在启动时报错，避免写入后不生效。
- `skills.trim=none` 表示容量不足时不裁剪、直接阻断；默认 `flexible_first` 沿用既有裁剪顺序。
- 缺少文件时使用内置默认并告警；缺少某个阶段或线时用默认补齐并告警。
- 配置中不能出现写提示词建议线；`nodes` 只能指向已启用的阶段与线。
- 文件不保存密钥；不参与定时轮询。

## 验证与限制

`tests/test_review_flow.py` 覆盖加载、校验与默认值；默认配置下 `tests/test_drama_dual_line.py`、`tests/test_drama_v12.py`、`tests/test_drama_issues.py`、`tests/test_drama_review.py` 全部通过。前端配置页、按项目覆盖配置和目标机实机调整未实现。
