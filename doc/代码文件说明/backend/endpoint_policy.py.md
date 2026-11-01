# endpoint_policy.py - 校验素材首尾姿态与参考来源并生成可信端点标记

代码路径：`backend/endpoint_policy.py`。适用v0.5，依据[首尾帧来源信任与识别优化](../../版本/v0.5/技术方案/首尾帧来源信任与识别优化.md)。已开发，不声称视觉验收。

identity提取素材对象key、人物、场景、首尾姿态及裁剪范围；stamp深复制两侧参考和来源，构造endpoint_confirmation；trusted_updates输入素材JSON及可选批次JSON，返回可合并的来源通过字段或空字典。模块不读数据库、不访问文件、不调用视觉/生成模型，调用者负责持有正确的数据库记录。

已有标记必须与当前对象、端点、范围及参考完全一致，且未被endpoint_confirmation_invalidated撤销。没有标记时，仅策划批次的完整原范围、对应人物/场景/姿态、保存的批次参考可补记；普通上传、手动覆盖、倒放及不完整参考不直接补记。倒放由reversing验证冻结源后单独stamp。输出confirmed与endpoint_source明确说明来源通过，清除旧自动建议；不改变媒体就绪、启用、循环及口型缓存规则。

验证见tests/test_pose_matching.py、test_planning.py、test_planning_production.py和test_reversing.py，包含输入改变拒绝继承及历史参考保留。真实生成是否遵循参考仍是来源假设，未做视觉验证。
