# test_action_catalog.py

代码路径：`tests/test_action_catalog.py`。适用版本：v0.5当前增量F06。测试使用隔离数据库和httpx.MockTransport，不访问真实模型。

覆盖35组/37视频、组级共享说明、未启用/衔接可见且不可用于说话、元数据白名单与原输入不修改。通过Service任务验证当前人物隔离、已移除排除及快照冻结；验证完整目录确实进入HTTP请求，模型可选组或分类，不能编造目录或选择成员。成员不再单独携带description，组说明优先取group_description并回退旧成员说明。

预算测试涵盖完整playing/messages、记忆按轮次裁剪、固定目录超限不发请求、Service不重复重试/进入语音阶段、供应商上下文拒绝及配置整数范围。组和分类意图分别走原plan两阶段评分，并避开已播组内成员。依赖既有test_core.client、MockModels及配置；真实LLM选组稳定性和目标机效果未验证。
