# start.ps1 - 在项目根启动模拟后台或Qt工作台的PowerShell脚本

代码路径：`scripts/start.ps1`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

项目根锚定的模拟开发启动脚本。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

默认调用python -m backend --simulation；-Workbench调用python -m workbench，前置检查.venv存在，保留非零退出码。不自动安装或迁移。

## 验证与限制

后台和工作台用两个终端独立启动，关闭后台网页不停止服务。实际Python命令验证通过；脚本不启动任何其他项目服务。

新增-Config显式传入基础设施配置，省略仍为原模拟启动；-CheckOnly转发backend --check-only，不停止或接管已有服务。Workbench不能混用这两个控制服务参数。不读取、复制或持久化凭据，实际模式需要启动终端已有环境变量。
