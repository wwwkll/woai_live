# video_chains.py - 约束视频链节点，检查路径并规划完整帧时间线

## 实际语音容量与成员锁定

plan_chain先在入口／收尾可达节点上计算剩余最大容量，有限容量不足时生成实际参考路径并抛SpeechCapacityError，媒体、入口或结构错误保持原PlanError。可选内存字段_locked_asset_ids限定每节点的实际成员，数量或可用性不一致拒绝；仅生成器返修使用，不写库、不开放客户端绕过。短台词重新评分也不能改变已锁定成员，原合法循环和完整收尾保持。验证见test_speech_repair及原视频链回归；真实模型待验收。

代码路径：`backend/video_chains.py`。适用v0.5。

ChainNode/ChainEdit约束24节点、每节点32组、名称40／60字及说明800字，拒绝未知字段。save在Service锁及事务内核对人物、当前场景、组引用和乐观版本，实体kind为video_chain，不新增DDL。listing动态inspect，不修改资源状态；日志通过video_chain.saved记录实体身份。

inspect计算节点层、对口型资格、连续说话区间和前向可达性。chain_assets仅在本次链内临时移除专用过滤，再检查普通媒体及所需口型缓存就绪，不修改原资产。repeatable要求短于3秒、说话、首尾同姿态、允许自循环及自然回绕确认。

plan_chain从尾部回推可达端点，并按剩余容量动态检查候选，再复用choose_grouped评分。节点内部不插外部素材，仅入口／外层收尾可走普通合法路径。以真实语音时长和现有速度范围规划完整帧时间线，长语音仅重复合法说话片段；短语音不截动作或收尾。语音最多300秒、循环最多1500次；资源不足抛PlanError，由普通plan分派包装ChainPlanError，Service不误停整个会话。

输出兼容原plan：source_indices、pts、48kHz语音区间、完整收尾及选择证据；附chain_id/version和节点序号。依赖schemas、database、video_groups、selection和choreography的媒体检查／寻路；不读取密钥、不访问GPU。

验证：tests/test_video_chains.py覆盖专用隔离、合法路径、循环容量、完整收尾、快照、API跨人物、版本冲突及真实合成文件流式源复用。真实模型选择与目标机性能未验收。

需求与数据契约：[视频链方案](../../版本/v0.5/技术方案/视频链方案.md)。
