# backfill_original_audio.py - 停播后为历史素材补齐原声元数据的命令行工具

代码路径：`scripts/backfill_original_audio.py`。适用版本：v0.5。状态：开发实现。


## 停播历史补齐工具

run(config,apply,avatar_id,scene_id)复用Database、受管存储与Planning.backfill_audio；检查无活动会话，默认回滚预览。--apply先写data/backups原声补齐JSON（原字段/版本和结果）再提交，可限制人物/场景。只修改声音元数据与审计，不输出凭据/原文件路径，不启动模型；失败由事务回滚，其他写入应停稳。

依据：[原声控制方案](../../版本/v0.5/技术方案/原声标记与播放控制方案.md)。验证以相关隔离回归和前端类型/构建为准；真实设备、模型声音和目标机听感待验收。
