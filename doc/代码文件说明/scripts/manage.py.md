# manage.py - 提供迁移、样片、备份恢复与文档校验的项目命令

代码路径：`scripts/manage.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

项目显式维护命令：迁移、样片、开发备份恢复和文档校验。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

migrate委托Alembic；sample生成2秒合成MP4；backup使用SQLite backup API及对象SHA256清单写新zip；restore-check验证清单，restore只解到data内不存在的新目录并核对schema；check-docs检查逐文件说明与本地链接。

## 验证与限制

备份不包含凭据、权重和缓存，不覆盖现有数据。MySQL备份明确拒绝自动执行，按部署说明使用专用账号。迁移、样片和开发备份/恢复已实际执行；生产S3与MySQL备份还原未验证。

备份媒体清单与活动状态取自同一SQLite一致性快照，新增数据库SHA256/大小字段；异常路径也finally释放SQLAlchemy连接池，避免Windows文件占用。对象校验使用流式hash。

validate_archive在创建恢复目录前验证重复成员名、内容寻址key/大小/校验和、实际数据库schema、quick_check和数据库引用对象齐备；恢复对同一已打开zip验证后提取，避免二次打开替换。旧版缺少数据库hash的备份继续核对实际schema/对象/完整性，并提示该校验边界。备份恢复往返、损坏、越界、schema不一致、既有目录保护和旧备份兼容测试通过。

## 逐句提前开播与阶段诊断（2026-10-17）

新增0002时间精度迁移后，备份从一致性SQLite快照读取实际revision；备份和恢复接受0001与0002，清单必须与库中实际revision一致。不会把新库假写成0001，不覆盖旧库；MySQL仍按既有专用备份流程处理。

## 视频组与加权评分（2026-10-19）

迁移目标head包含0003；migrate根据显式--simulation参数设定环境，正式--config不会被遗留WOAI_SIMULATION=1覆盖；备份/恢复允许0001～0003。ensure_stopped仅查询旧schema已有kind/status，支持用新代码先备份没有group_id的旧库。新增check-video-groups，只读输出asset总数、组总数、缺组、跨人物与未移除成员共享规则不一致列表，发现问题失败退出，不自动修复；支持同现有命令的--config/--simulation语义。组说明加入共享字段后，旧组缺description时跳过该字段的一致性比较，避免把尚未回填的成员说明判为迁移失败。

依据：[视频组与评分调度](../../版本/v0.5/技术方案/视频组与评分调度.md)。验证见tests/test_video_groups.py及既有核心/流式回归；运行环境初始化及真实播放仍待执行。


## 场景与白平衡

check-video-groups用shared同时归一化成员与视频组JSON，缺失scene_id的历史0003数据仍能只读核验，不修改迁移历史或运行数据；check-docs继续验证所有受管代码对应说明及本地链接。

依据同版《场景与素材白平衡方案》，验证及边界见《白平衡验证报告》。真实目标机及MuseTalk缓存性能未验收。
