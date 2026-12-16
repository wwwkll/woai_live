# config.py - 加载并校验基础设施配置、路径隔离与媒体资源预算

ComfyUI增量：validate调用comfy_runtime.settings核对可选comfyui配置。本机HTTP地址、布尔开关、GPU编号、有限正数监控窗口及启动参数结构非法时拒绝；旧配置缺少该段兼容并默认关闭生成。完整默认值及语义见[队列方案](../../版本/v0.5/技术方案/ComfyUI视频生成队列方案.md)。

2026-10-24隔离修正：development=True（--simulation）除了SQLite和local存储，还固定使用data/simulation/objects及data/simulation/cache，避免模拟空库与正式MySQL共用原始媒体/运行缓存。不自动移动旧模拟数据；正式配置路径不变。依据[媒体目录隔离与误删防护](../../版本/v0.5/技术方案/媒体目录隔离与误删防护.md)，test_core验证隔离路径。

代码路径：`backend/config.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

校验基础设施配置、路径隔离和本地媒体v1预算。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

load、validate、database_url；默认值来自config/config.example.json。相对路径锚定项目根；SQLite仅允许simulation且位于本项目data内，MySQL数据库固定woai_live。环境变量缺失只报告变量名。

## 验证与限制

校验25fps/48kHz/S16/BGRA、启动门槛与主环加75帧静音预备及两份显示副本预算；此为静态下限，不代替真实模型内存测量。测试覆盖预算和越界数据库拒绝。

计数/槽位/端口/毫秒值要求正整数并显式拒绝布尔和小数；端口不超过65535，预算与超时拒绝布尔、非正数及非有限数；编排速度要求0.9≤最小值≤最大值≤1.1；新增`choreography.fit_speed_max`，缺失时补默认1.3，要求位于1.0～2.0且不低于`speed_max`，仅作为语音结束后底片尾段的本地加速上限。`scheduler.prepare_slots`限定1～5，默认3；`scheduler.render_ahead`限定1～8，默认3。新增18组非法配置回归，合法样例继续通过。


## F06完整目录与输入预算

models.llm.input_budget_bytes为可选基础设施字段，旧配置缺省32000；明确填写时只接受8192～4194304整数，不接受布尔/小数。运行中不热重载，后续接纳任务冻结配置；字节预算不是供应商token容量。 验证见tests/test_action_catalog.py及原核心/评分回归；真实模型和目标机待验收。

validate增加models.llm.planning_timeout_seconds，可省略回退120；必须为30～600整数，拒绝布尔/小数/字符串。只影响后续策划HTTP等待，不改直播默认30秒或输入预算。样例与公共配置说明同步，私有配置未修改；测试覆盖边界非法值。

## 日志、轮询与策划读取增量（2026-10-28）

validate新增可选logging.event_index_limit_mb（严格整数8～4096，默认128）和models.llm.planning_tools_enabled（严格布尔，默认true）校验。旧配置缺字段可正常加载；独立本地事件索引不属于业务SQLite部署，不放宽正式业务库MySQL约束。planning_timeout_seconds在主策划多轮及校验返修中作为总期限。

依据当前v0.5[日志与轮询方案](../../版本/v0.5/技术方案/运行日志与轮询优化方案.md)及[策划工具方案](../../版本/v0.5/技术方案/策划多轮文稿读取方案.md)。隔离回归及专项验证，MySQL无运行日志写入的现场确认、供应商function支持和目标机长时效果待验收。

## v1.2 原文与审核包容量（2026-11-04）

validate新增 `drama.source_max_chars`（默认2000000，100000～50000000）和 `drama.review_package_bytes`（默认1200000，100000～20000000）严格整数校验；旧配置缺字段时补齐默认值。两值分别控制原文导入和一次性审核资料包上限，超限在写入或组包前失败。

## v1.6.2 规则库维护

drama.admin_password 从本机配置加载并校验非空字符串，供规则库管理员工具鉴权。口令缺省时沿用开发兼容值，实际部署在私有配置中单独设置。见[配置说明](../../公共/技术规范/配置说明.md)。
