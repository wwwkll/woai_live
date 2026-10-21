# planning.py

代码路径：backend/planning.py。适用版本：v0.5已确认F03；开发实现，真实模型质量待验证。

## 职责与依据

依据[素材策划需求](../../版本/v0.5/业务需求/素材策划需求.md)及[素材策划方案](../../版本/v0.5/技术方案/素材策划方案.md)，管理离线生产批次、有限候选、剧本修订确认和成品回收；不执行视频生成或直播编排。

## 入口与数据

Brief、Script、Turn、PlanResult、CardEdit、CardAction、AssetReview提供严格输入/输出结构，验证姿态范围、有限候选、时长与文字长度。Script的`prompt`和`group_description`为必填且不得完全相同；prompt是图生视频平台的详细生成指令，group_description是素材库/选组用的短描述。SYSTEM提示词在recommend阶段也要求两段完整文字，并规定固定机位、人物一致性、动作起势/主体/收尾、手部/头部/躯干变化、眼神/嘴角/呼吸等微表情，以及不切镜、不新增人物/文字/水印。策划上下文中的姿态包含名称和说明，视频组包含动作描述，供模型参考并避免重复。Planning由main.create_app持有，list/create/update/detail管理批次，launch异步请求，edit/state/revisions/export管理卡片，import_batch/review接既有素材链路。record_upload由service.import_item在同一事务调用，按成品ID派生稳定关联ID。

新增`cards()`跨批次策略列表，按当前人物批次隔离，支持`q/status/purpose/category/emotion/batch_id/has_asset`筛选和每页20条分页；返回卡片script、references、版本、状态及planning_asset关联的素材公开摘要，不触发模型调用，不修改卡片状态。

复用Entity各种planning_*记录、Receipt幂等和VideoGroup；没有新表。卡片保留script_revision、confirmed_revision、参考图checksum/版本和历史版本。成品关联记录来源剧本版本、验收状态和原因，按当前版本已采用结果计算卡片状态。

## 处理与约束

真实模式从既有llm实体及Vault取配置，调用DeepSeek.structured；模拟模式显式mock_result。上下文包括人物、所选姿态文字、已有组摘要、历史对话和卡片，没有图像。单请求有限候选，不枚举姿态对；结构或任一候选非法时整批回滚。展开/修订只写选定草稿，禁止改变其编排属性或覆盖确认卡。

服务锁保护一次一个工作线程，working批次不能修改。消息幂等同键异参拒绝；输入预算超限不裁剪、不自动重试。每批最多100消息/100卡片。线程HTTP返回后检查closed；shutdown短时join，启动时遗留任务失败恢复，避免自动重复计费。失败写planning_job并恢复batch，记录模型来源、时间和服务版本；凭据不进入公开结果。

人工编辑使用version乐观检查并存旧版，清除确认。确认/导出/入库准备/采用重新验证当前人物姿态参考图。上传准备创建编排规则兼容的组与auto_enable=false批次，组的`description`取剧本`group_description`，批次默认说明与该组一致。采用要求原批次来源、当前确认版本、实际首尾已确认、未失败/删除和组规则相符；拒绝会禁用素材，历史仍保留。原会话素材写入锁继续生效。

## 验证

tests/test_planning.py共15项覆盖状态、引用、版本、幂等、并发、恢复、配置复用、HTTP预算和成品回收。全量322通过、7跳过；真实模型调用为替身验证，外部平台与目标机效果未验证。


## 场景与白平衡

策划姿态必须属于当前人物及场景，planning_batch、导入batch和新视频组保存scene_id；当前引用校验及成品共享规则比较包含场景，防止通过素材策划入口绕过普通上传的场景隔离。缺少场景的旧策划记录保持历史待整理兼容。

依据同版《场景与素材白平衡方案》，验证及边界见《白平衡验证报告》。真实目标机及MuseTalk缓存性能未验收。

group_rules同时纳入剧本group_description与批次scene_id，保持生成提示词、组动作描述的区分，并按冻结场景校验既有组及成品。
