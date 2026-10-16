# requirements.txt

代码路径：`requirements.txt`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

开发控制服务、工作台及测试的直接依赖版本清单。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

固定FastAPI/SQLAlchemy/Alembic/PySide6/FFmpeg/PyAV等版本；不包含GPU模型的整套依赖。安装到本项目.venv。

## 验证与限制

已安装并执行API测试、Vue外的Python功能与Qt启动检查；完整已解析依赖在requirements.lock.txt，模型独立环境尚未锁定。

