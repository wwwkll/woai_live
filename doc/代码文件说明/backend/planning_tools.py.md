# planning_tools.py

代码路径：backend/planning_tools.py。适用版本：v0.5。状态：开发实现。依据[策划读取方案](../../版本/v0.5/技术方案/策划多轮文稿读取方案.md)。

POLICY为运行时追加的只读权限/参考数据协议，TOOLS为原生read_planning_prompts函数定义。PlanningReader.catalog_for生成同avatar_id/scene_id非废弃策划的轻量白名单；实例冻结目录、版本和读取累计预算。__call__校验card_ids/group_ids及未知参数，每次1～4对象，组展开最多4卡，可选prompt_ids最多8项且须属于所选卡片；目录提供提示词id/修订/字节大小，支持分变体读取。读取前重查batch场景、源卡归属和version；拒绝跨人物/场景、废弃、未知或变化的数据。返回已有prompts，旧记录用原script.prompt回退，不调用写入/迁移或生成。

正文单次32KiB、累计64KiB；超限拒绝整次。trace只记录id、状态、字节数和错误，结果正文经tool消息交模型，不能当系统指令或自动修改他批次。总调用8次并与adapter的4轮/8次总计双重约束；失败为只读错误结构，过多调用终止。复用业务RLock和短事务，模型HTTP在外层事务外执行。专项覆盖跨批次读取而不写入、版本失效、未知/其他人物/场景、容量及真实HTTP消息闭环；真实供应商和文稿质量待验收。

## 逐轮模拟复核（2026-10-28）

POLICY原段保留，仅末尾追加多轮任务推进协议，明确唯一原生function、读后完成任务、耗尽后收尾及返修复用。Reader增加record_delivery/reject_delivery/reference_context，以实际加入后续消息的正文为准去重缓存（累计读取64KiB内），过输入预算的返回不冒充已投递。delivered不证明网络接收。 依据[逐轮验证报告](../../版本/v0.5/策划多轮调用模拟验证报告.md)。

## 其他调用链路复核（2026-10-28）

新增纯函数turn_request，构造/更新原messages第3条控制消息、工具定义、输入余量和model等封包；由实际调用与提示词预览共用，不发HTTP、不执行工具、不保存模板。Reader范围/额度及缓存不变。 对应[复核报告](../../版本/v0.5/其他模型调用链路复核报告.md)，替身验证不代替真实模型验收。
