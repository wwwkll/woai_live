# review_flow.py - 加载校验节点资料配置，供组包按节点裁剪装配

代码路径：`backend/drama/review_flow.py`。
适用业务版本：v1.6。
状态：已实现；配置只在启动时读取一次，不做运行时热加载。

## 职责与需求依据

四阶段审核每个节点（阶段×线×矩阵/回归）装入哪些资料（上游、规则裁剪、Skill、项目文档等），统一从 `config/review-flow.json` 的 `nodes` 段读取；新链路 `stage_review.build` 用 `flow.node` 取上游、项目文档与 Skill 裁剪，后端不写死装配口径。老的多轮矩阵/回归、阈值与放行口径已整体下掉，本文件不再解析轮次。依据 [v1.6 审核与文档需求总览](../../../版本/v1.6/审核流程可配置/审核与文档需求总览.md)与 [配置说明](../../../公共/技术规范/配置说明.md)。

没有配置文件时使用内置默认节点资料，并在启动日志说明；文件存在但校验失败时抛 `ValueError`，启动直接失败，不静默回退；写提示词建议线在产品层禁用，出现即报错。

## 入口与输入输出

- `load_review_flow(config)`：读取 `config/review-flow.json`，返回 `ReviewFlow`；文件缺失返回内置默认实例，JSON 非法或结构非法抛 `ValueError`。
- `default_node(stage, line, kind)`：单个节点的资料槽位默认值；规则线矩阵 `rules=segment`、回归 `full`，建议线只收建议不收问题。
- `default_nodes()`：全部 7 条可用线（写提示词无建议线）×矩阵/回归的默认节点表。
- `ReviewFlow`：`nodes`（阶段→线→矩阵/回归节点）、`version`、`policy_hash`（规范化配置的 SHA-256）。查询方法 `node`、`enabled_lines`、`line_enabled`、`canonical`。
- `DEFAULT_FLOW`：内置默认实例，供旧测试与兼容摘要使用；运行时以 `main.py` 注入的活动流程为准。

已删除（老轮次下掉，不再提供）：`LineFlow`、`default_rounds`、`default_thresholds`、`default_release`、`STRICT_LIMITS`、`STEP_TYPES`、`JUDGES`、`SEVERITIES`、`_validate_steps`、`_validate_thresholds`、`position_round_step`，以及 `ReviewFlow` 的 `stages` 属性与 `line`、`steps`、`matrix_limit`、`regression_limit`、`thresholds_for`、`release_blocking`、`node_steps`、`manifest` 方法。

## 处理流程与依赖

1. 启动时 `main.py` 调 `load_review_flow`，再 `stage_review.set_active_flow` 注入，并传给 `StageReviewService`。
2. `ReviewFlow` 只认顶层 `version`、`nodes`；出现 `stages` 等未知顶层字段直接报错。`nodes` 逐阶段/线校验：未知阶段、未知线、写提示词建议线均报错。
3. 节点配置与默认值逐字段合并后校验：`skills`、`project_docs` 内部也按字段合并，只写部分开关时未写的默认项保留；`candidate` 必须为 true；`upstream` 只能是该阶段允许的上游；`rules` 只能是 `segment`/`full`/`none`；`skills` 校验 `mode`、`sources`（`stage`/`used`/`read`/`segment`/`converted_to_rule`）、`include_children`、`revision`、`trim`；当前版本只支持 `mode=none|referenced`、`revision=current`，`all_stage` 和 `referenced_first` 在启动时报错；`project_docs` 校验 `scopes`（`project`/`episode`）与开关；其余开关必须为布尔值；未知字段报错。
4. 规范化配置（`canonical`，即 `version` 与全量节点）计算 `policy_hash`；审核提交时把版本与哈希写入记录，便于回溯。
5. 配置只在启动时读取一次；执行中的审核使用当前进程注入的流程，记录里保存提交时版本与哈希用于回溯（尚未按快照恢复执行）。

## 约束、异常与日志

- 非法配置直接抛 `ValueError`，消息包含具体阶段、线或字段，不允许静默回退。
- 缺少配置文件写 `drama.review_flow` 日志；加载成功记录版本与哈希前 12 位。
- 不做定时读库或文件轮询；读取只发生在启动。
- 节点配置不能跨阶段增加上游（如写剧本不能装剧本、写提示词不能装原文）。

## 验证与限制

`tests/test_review_flow.py` 覆盖默认 7 线 14 节点、写提示词建议线禁用、缺文件回退、非法配置失败、节点合并与校验、未实现 Skill 选项拒绝、`policy_hash` 稳定性；组包与资料过滤用例直接调 `stage.build` 与 `_filter_package` 验证。经 `/stage-reviews/prepare` 接口的 4 个用例当前受 `stage_review.py` 另一路 Harness 交接改造影响（接口改为返回交接形态，不再含原预览字段），属改造中状态，不由本文件解决。前端配置页和目标机真实审核未验证。
