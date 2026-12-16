# package.json - 声明短剧插件挂载包名称、版本与挂载入口

代码路径：`scripts/drama-pipeline-plugin/package.json`。
适用业务版本：v1.6.2（《插件并行派工与续作需求》§6.1 B4）。状态：配置契约，已随本机插件安装生效。

## 职责与需求依据

本机 Harness 插件挂载包的清单文件。它声明包名 `@local/woai-drama-pipeline`、安装包版本、模块类型、导出入口、随包发布文件，以及 `dsh.bundle.patch` 指向的挂载补丁。插件管理按这份清单把短剧插件挂到桌面配置，后端与受控重启脚本按它读取安装包声明版本。

## 入口与输入输出

- 包名：`@local/woai-drama-pipeline`，与 `scripts/drama-pipeline-plugin/index.mjs` 和 `cordis.patch.yml` 中的名称一致。
- `version`：安装包声明版本，当前 `1.6.2`。
- `exports`：`.` 指向 `index.mjs`，`./locale/*.json` 指向中英文说明。
- `files`：随包文件清单（入口、补丁、语言文件）。
- `dsh.bundle.patch`：挂载补丁路径 `./cordis.patch.yml`。

## 处理流程与依赖

只被插件安装器、后端与受控重启脚本读取，本身不执行逻辑。后端 `backend/main.py`（[说明](../../backend/main.py.md)）的版本汇总把它作为插件声明版本的来源；`scripts/service_control.py`（[说明](../service_control.py.md)）在状态与就绪核对中展示它。

## 约束、异常与日志

版本号是**单一来源中的声明项**：插件派工时自报的版本在 `scripts/drama-pipeline-harness.mjs` 顶部导出的版本常量里，两处必须一致。安装包声明版本只作兜底，兼容判断优先用插件实际加载/自报版本，并由 `plugin_version_source` 标注来源；不要让声明版本落后或领先于实现版本，否则旧口径会把安装包声明误当实际版本。修改版本号时只改数值，不动包名、导出与挂载结构。

## 验证与限制

`tests/test_service_control.py` 中 `test_plugin_declaration_matches_implementation_version` 核对本文件版本与插件实现脚本导出的版本一致；`test_local_version_report_reads_existing_sources` 与 `test_bootstrap_prefers_reported_plugin_version_over_declaration` 核对后端与受控重启脚本读到的声明版本、实际版本和来源标注。安装器是否能识别新版本以插件管理实际重装为准，本文件不验证宿主加载结果。
