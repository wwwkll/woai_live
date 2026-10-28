# test_planning_turns.py

代码路径：tests/test_planning_turns.py。适用版本：v0.5。状态：离线模拟验证。对应[逐轮验证报告](../../版本/v0.5/策划多轮调用模拟验证报告.md)。

使用真实DeepSeek HTTP请求构造及httpx.MockTransport逐轮读取payload，断言原任务/系统前缀、目标、历史工具正文、call_id配对、阶段、剩余额度及大小。七组场景覆盖连续读取、四轮/八次耗尽收尾、误调用纠正、大结果改小范围、并行预算错误配对，以及用完工具后的PlanResult/H3校验返修。在最后一组中复用隔离策划API及实际默认模板，验证完整正文跨attempt保留、零读取轮数仍可完成、未写入不合格卡片。

Reader是仅用于模拟的替身；集成组复用PlanningReader和隔离业务库。不连接真实模型、运行库、凭据或生成服务。所有答案由脚本给出，不能将流程模拟视作真实模型语义质量、遵循性或抗注入保证；模拟只证明请求内容、边界及可继续/可收尾路径。超预算本身无法传输的任务仍明确失败。测试复用test_core/test_planning/test_runtime_changes助手，fixture负责结束和回收。
