# __main__.py

代码路径：`backend/__main__.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

读取显式配置并启动单所有者FastAPI控制进程。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

命令行--simulation使用项目data/development.sqlite3；--config读取指定基础设施配置。data/control.lock使用Windows字节锁或POSIX flock，拒绝第二进程；uvicorn固定一个worker。

## 验证与限制

启动前须显式迁移；启动失败保持错误退出，不自动建库。开发服务已启动检查；MySQL实际启动未验证。

