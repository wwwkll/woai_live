# requirements.txt - 固定控制服务、工作台与测试使用的Python依赖版本清单

代码路径：`requirements.txt`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

开发控制服务、工作台及测试的直接依赖版本清单。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

固定FastAPI/SQLAlchemy/Alembic/PySide6/FFmpeg/PyAV等版本；不包含GPU模型的整套依赖。安装到本项目.venv。

MySQL使用PyMySQL[rsa]==1.1.2，安装其cryptography认证支持，兼容MySQL的sha256_password/caching_sha2_password完整认证流程；缺少该依赖会在启动数据库连接时失败。锁定文件同时固定cryptography/cffi/pycparser的已解析版本。2026-10-24已补齐本机环境并验证现有配置只读连接与数据库修订0003；不改变数据库账号或认证方式。

## 验证与限制

已安装并执行API测试、Vue外的Python功能与Qt启动检查；完整已解析依赖在requirements.lock.txt，模型独立环境尚未锁定。


## 直播平台接收与输出（2026-10-19）

新增websockets==15.0.1与brotli==1.1.0，分别用于同步本机/官方WebSocket和B站压缩协议；锁定清单同步记录。未安装抖音原生PipeSDK或任何外部弹幕软件。


## 场景与白平衡

颜色统计新增固定NumPy==2.3.4，与现有Pillow/PyAV/FFmpeg配合执行CPU分析；不引入GPU模型、图像生成服务或远端视频上传。已安装本项目虚拟环境并运行实际编码测试。

依据同版《场景与素材白平衡方案》，验证及边界见《白平衡验证报告》。真实目标机及MuseTalk缓存性能未验收。
