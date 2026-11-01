# musetalk.py - 封装MuseTalk口型推理内核与按索引取帧的有界帧提供器

代码路径：`model_workers/musetalk.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

MuseTalk 1.5动态帧映射封装内核与有界FrameProvider。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

固定上游0a89dec45a0192b824e3cf4daf96c239440c5ed8；FrameProvider以(asset_version,source_frame_index)统一获取原图/框/遮罩/潜变量，按字节LRU淘汰。MuseTalkBackend按计划索引取数据、分批推理贴回，yield带PTS帧，不自动正反循环或反序遍历。

## 验证与限制

素材准备时临时PNG适配上游检测函数，不载入不可信pickle；无脸帧报错而非错位跳索引。依赖上游当前目录布局，真实环境、缓存持久化、共享内存发送器与GPU效果未实现验证；当前仅语法检查，不是可部署后端。

