# planning_variants.py - 管理多提示词迁移、编辑删除及文字一致性检查修复

代码路径：`backend/planning_variants.py`。适用版本：v0.5，2026-10-27。

保存同策划多个提示词，按旧版及任务快照原文迁移、解析成品来源、管理文字一致性检查，并删除无关联视频的提示词。依据v0.5多提示词与一致性检查需求/方案。ensure/selected/link_prompt是Planning和ComfyQueue使用的来源入口；edit接收version/content，保存旧卡片、仅修改指定提示词，重置检查。fingerprint覆盖公共Script与全部提示词id/content/revision，不含视频数量。

linked_videos按与ComfyQueue相同的link_prompt口径统计某提示词仍关联、未移除的视频，旧记录缺少prompt_version_id时按script_revision来源解析；remove要求服务锁与事务，校验版本、废弃状态、在途生成、至少保留一条和视频为空，再保存旧版本、移除目标提示词并把新首条正文同步到script.prompt。

start_check接收version/repair并冻结模板、卡片与配置来源，run_check最多执行检查、仅修复失败id、独立复检三个阶段；校验id完整唯一、修复范围与H3时长，最终核对指纹后一次写入。模拟模式标明不做真实语义判断，网络/结构失败不重试或保存半成品。原文模板只在本次请求尾部追加CHECK_INSTRUCTION，凭据从Vault取用，不写日志。

start_bulk校验同批次选择与版本，跳过passed/issues且指纹有效的项；planning_check_batch保存选择、跳过及逐项结果，run_bulk后台逐项启动检查并记录错误。关闭浏览器不停止；Planning.closed结束协调线程，重启由Planning.initialize标记遗留检查失败。普通生成/结果恢复仍使用策划级编辑锁，检查与普通策划共享单请求限制。

验证：tests/test_planning_variants.py覆盖迁移、独立编辑、补足、来源、修复三阶段、单条复查及批量跳过。真实语义及实际生成差异未验收。


CHECK_INSTRUCTION增加原声字段与各提示词声音段的一致性检查；冲突逐条报问题，修复仅限冲突局部。fingerprint纳入audio-consistency-v1规则标识，旧检查结论失效，批量检查可重新纳入。此检查不分析真实波形。

## 其他调用链路复核（2026-10-28）

start_check保存avatar身份并按批次pose_notes优先构造端点说明，冻结已有模板和局部追加的CHECK_INSTRUCTION阶段补充。run_check三阶段共用总期限，每次调用前保存实际system/user快照及attempts；修复提示词1后同步script.prompt，独立复检删除previous_checks/failed_ids。失败保留原文，不发布局部修复，保留job_id/阶段证据及网络/预算错误码；快照不等于供应商确认。 对应[复核报告](../../版本/v0.5/其他模型调用链路复核报告.md)，替身验证不代替真实模型验收。
