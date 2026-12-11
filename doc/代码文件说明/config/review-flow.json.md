# review-flow.json - 审核节点资料的本地配置文件

代码路径：`config/review-flow.json`。
适用业务版本：v1.6。
状态：配置契约，已实现；老轮次段（`stages`）已下掉，只保留节点资料；缺省节点字段用内置默认值补齐。

## 职责与需求依据

四阶段审核每个节点装入哪些资料，统一从这份文件的 `nodes` 段读取，后端不写死装配规则。由 `backend/drama/review_flow.py` 加载和校验，`backend/main.py` 启动时注入审核服务。依据 [v1.6 审核与文档需求总览](../../版本/v1.6/审核流程可配置/审核与文档需求总览.md)与 [配置说明](../../公共/技术规范/配置说明.md)。

## 配置结构

顶层只允许两个字段：

- `version`：整数，配置修订号，写入审核记录。
- `nodes`：阶段 → 线（`rule` / `suggestion`）→ `matrix` / `regression` → 资料槽位；缺省字段与内置默认值合并，空对象表示全部用默认。嵌套的 `skills`、`project_docs` 也按字段合并，只写部分开关时其余默认项保留。

节点字段：`candidate`、`upstream`、`rules`、`skills`、`project_docs`、`creation_reads`、`attachments`、`asset_requests`、`issues`、`suggestions`、`previous_round_issues`、`rule_changes`、`merge_requests`；含义与默认值见 `review_flow.py` 的 `default_node`。`upstream` 只能取当前阶段允许的上游；当前配置把转分镜四个节点的上游写成导演设计和前几集交接，不再装剧本。

## 当前配置

- 只保留 `version`（4）与 `nodes`；轮次相关顶层段（`stages`）已删除，出现即启动报错。
- 当前随仓库提供的配置只写了转分镜四个节点的 `upstream`（导演设计、前几集交接）；其余节点全部使用内置默认资料槽位。

## 约束与异常

- 修改后重启后端生效；进行中的审核继续使用启动时注入的配置。审核记录保存提交时的版本与校验值用于回溯，尚未按快照恢复执行。
- 非法 JSON、未知阶段、未知线、未知字段、非法资料槽位在启动时抛错，服务不启动，不静默回退；顶层出现 `stages` 等轮次段同样报错。
- 当前版本技能只支持 `mode=none|referenced`、`revision=current`；配置 `all_stage` 或 `referenced_first` 会在启动时报错，避免写入后不生效。
- `skills.trim=none` 表示容量不足时不裁剪、直接阻断；默认 `flexible_first` 沿用既有裁剪顺序。
- 缺少文件时使用内置默认并告警。
- 配置中不能出现写提示词建议线；`nodes` 只能使用已启用的阶段与线。
- 文件不保存密钥；不参与定时轮询。

## 验证与限制

`tests/test_review_flow.py` 覆盖加载、校验、合并与默认值。前端配置页、按项目覆盖配置和目标机实机调整未实现。
