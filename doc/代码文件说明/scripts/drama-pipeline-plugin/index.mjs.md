# index.mjs - 把挂载包导出到真实插件实现并保持相对路径不变

代码路径：`scripts/drama-pipeline-plugin/index.mjs`。
适用业务版本：v1.6.2（《插件并行派工与续作需求》§6.1 B4）。状态：已实现，随本机插件安装生效。

## 职责与需求依据

插件挂载包的唯一模块入口。它只把 `../drama-pipeline-harness.mjs` 的全部导出重新导出，不复制、不改写业务代码。这样插件安装后虽然从挂载包入口加载，`import.meta.url` 仍指向仓库里的真实实现文件，`temp/` 暂存目录与 `blockout-studio` 等依赖才能按原相对路径解析。

## 入口与输入输出

`export * from '../drama-pipeline-harness.mjs';`。没有参数、没有额外导出、没有初始化副作用。

## 处理流程与依赖

挂载包 `package.json`（[说明](package.json.md)）的 `exports["."]` 指向本文件；宿主加载插件时经本文件转到真实实现。真实实现的工具定义、派工逻辑和版本常量都在 `scripts/drama-pipeline-harness.mjs`（[说明](../drama-pipeline-harness.mjs.md)），本文件不重复声明版本。

## 约束、异常与日志

保持一行重新导出；不要在这里新增逻辑或修改导出名单，否则会出现两套入口行为。真实实现文件缺失或路径变化时，插件加载会直接失败，需要同步调整本文件路径。

## 验证与限制

插件语法与导入路径以插件管理实际安装、重启宿主后工具可用为准；本文件本身不承载业务测试。版本一致性回归见本目录 `package.json.md` 所述用例。
