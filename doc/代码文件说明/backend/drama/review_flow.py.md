# review_flow.py - 加载并校验审核流程配置，解析步骤、阈值与节点资料

代码路径：`backend/drama/review_flow.py`。
适用业务版本：v1.6。
状态：已实现；配置只在启动时读取一次，不做运行时热加载。

## 职责与需求依据

把四阶段审核的“跑几次矩阵、几次回归、什么顺序、每轮阈值、放行口径、每个节点装哪些资料”从审核服务里抽出来，集中到 `config/review-flow.json`。依据 [v1.6 审核与文档需求总览](../../../版本/v1.6/审核流程可配置/审核与文档需求总览.md)第 4 节与 [审核流程可配置技术方案](../../../版本/v1.6/审核流程可配置/审核流程可配置/技术方案/审核流程可配置技术方案.md)。

没有配置文件时使用内置默认值（与 v1.6 改造前的现行行为一致），启动日志说明；文件存在但校验失败时抛 `ValueError`，启动直接失败，不静默回退。缺某个阶段或某条线时用默认值补齐并告警；写提示词建议线在产品层禁用，出现即报错。

## 入口与输入输出

- `load_review_flow(config)`：读取 `config/review-flow.json`，返回 `ReviewFlow`；文件缺失返回内置默认实例，JSON 非法或结构非法抛 `ValueError`。
- `default_rounds(stage, line)`：内置默认跨提交步骤表，所有可用阶段/线都是“矩阵；回归”，写提示词建议线返回 `None`。仓库随附的 `config/review-flow.json` 会覆盖默认值：导演设计两次矩阵后一次回归，写提示词只一次矩阵。
- `default_thresholds(stage, line)`：规则线只保留第 1 轮严格阈值（P0=0、P1=0、P2≤3）；建议线不按阈值判定。
- `default_node(stage, line, kind)`：单个节点（阶段×线×矩阵/回归）的资料槽位默认值，与改造前装配行为一致；2026-11-18 起转分镜的默认上游为导演设计和前几集交接，不再含剧本。
- `ReviewFlow`：`stages`（阶段→线→`LineFlow`）、`nodes`（阶段→线→矩阵/回归节点）、`version`、`policy_hash`（规范化配置的 SHA-256）。查询方法 `line`、`steps`、`matrix_limit`、`regression_limit`、`thresholds_for`、`release_blocking`、`node`、`node_steps`、`manifest`、`canonical`。
- `LineFlow`：保存 `rounds`（轮次→步骤表）、`judge`（`thresholds` / `p0_pending`）、`thresholds`、`release`，并派生扁平 `steps`、`matrix_total`、`regression_total`。
- `position_round_step(steps, position)`：扁平步进位置换算成（轮次下标，轮内步骤下标）。
- `DEFAULT_FLOW`：内置默认实例，供旧测试与兼容摘要使用；运行时以 `main.py` 注入的活动流程为准。

## 处理流程与依赖

1. 启动时 `main.py` 调 `load_review_flow`，再 `stage_review.set_active_flow` 注入，并传给 `StageReviewService`。
2. `ReviewFlow` 逐阶段校验：未知顶层字段、阶段、线、步骤字段报错；缺线补默认并告警；每个步骤校验类型（`matrix`/`regression`）、矩阵轮次、回归 `when`（`always`/`open_items`）与 `on_fail`（`continue`/`block`）；只配回归不配矩阵时告警但允许；规则线阈值必须至少覆盖第一轮矩阵，缺少某一轮沿用前一轮并告警。
3. 节点配置与默认值逐字段合并后校验：`skills`、`project_docs` 内部也按字段合并，只写部分开关时未写的默认项保留；`candidate` 必须为 true；`upstream` 只能是该阶段允许的上游；`rules` 只能是 `segment`/`full`/`none`；`skills` 校验 `mode`、`sources`（`stage`/`used`/`read`/`segment`/`converted_to_rule`）、`include_children`、`revision`、`trim`；当前版本只支持 `mode=none|referenced`、`revision=current`，`all_stage` 和 `referenced_first` 在启动时报错；`project_docs` 校验 `scopes`（`project`/`episode`）与开关；其余开关必须为布尔值；未知字段报错；`nodes` 只能指向已启用的阶段与线。
4. 规范化配置（`canonical`）计算 `policy_hash`；审核提交时把 `version`、`policy_hash`、步骤和节点资料说明写入审核记录，便于回溯。
5. 配置只在启动时读取一次；执行中的审核使用当前进程注入的流程，记录里保存提交时版本与哈希用于回溯（尚未按快照恢复执行）。

## 约束、异常与日志

- 非法配置直接抛 `ValueError`，消息包含具体阶段、线、步骤或字段，不允许静默回退。
- 缺少配置文件、缺少阶段/线、只配回归不配矩阵均写 `drama.review_flow` 日志；加载成功记录版本与哈希前 12 位。
- 不做定时读库或文件轮询；读取只发生在启动。
- 节点配置不能跨阶段增加上游（如写剧本不能装剧本、写提示词不能装原文）。

## 验证与限制

`tests/test_review_flow.py` 覆盖默认步骤与阈值、缺文件回退、非法配置失败、写提示词建议线禁用、节点合并与校验、未知字段与阈值缺口拒绝、跳过回归后的位置推进、`policy_hash` 稳定性和 `position_round_step` 换算；`tests/test_drama_dual_line.py`、`tests/test_drama_v12.py`、`tests/test_drama_issues.py`、`tests/test_drama_review.py` 在默认配置下全部通过，确认与改造前行为一致。前端配置页和目标机真实审核未验证。
