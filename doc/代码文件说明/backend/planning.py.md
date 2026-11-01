# planning.py - 管理策划批次、模型多轮对话、剧本修订和成品回收

## 待机呼吸用途（2026-10-31）

`PURPOSE`与`Brief.purposes`默认值加入`idle_breath`；模拟候选在该用途下保持首尾同姿态并默认`allow_speech=false`。Script校验、返修、上传归组与多提示词流程沿用原结构，不新增字段。`validate_script`把`idle`视为包含`idle_breath`，旧批次只登记idle时也能写入呼吸卡片；`initialize`用`migrate_purposes`给缺少`purpose_glossary_version`的旧批次补登`idle_breath`并写版本2，已迁移批次不再自动追加，保留显式排除。新建/修改批次写版本2。

## 上下文提示词去重（2026-10-27）

完整Script模式（auto/edit_list/edit_one/expand/revise）下，cards的prompts省略与script.prompt逐字相同的content，仅保留id/name/revision/source_revisions；讨论/推荐等未提供script.prompt的模式仍提供全部正文。prompt_updates校验只引用prompt id，落库数据、指纹、返还结构及检查流程不变。节省同一文稿重复占用输入预算，不改变不裁剪原则与超限报错。默认提示词版本升级为v0.5-planning-14-prompt-context，已保存自定义模板由current幂等追加PROMPT_CONTEXT_PROTOCOL。

## 列表交互修订（2026-10-27）

Turn新增可选visible_card_ids（最多20项），接纳时校验本批次归属与唯一性，模型快照提供visible_rows位置到id映射。旧幂等回执未保存该字段时按空列表兼容，内部batch_index及按created倒序、每页20条查询保持不变。

## 当前多提示词行为（2026-10-27）

多提示词关系由 planning_variants 管理：启动与首次查询幂等迁移，列表/详情提供 prompts、prompt_check 及成品 prompt_version_id，详情另含后台批量检查任务。普通模型上下文含全部提示词与检查问题，auto编辑也提供完整Script；独立变体操作核对公共信息不变、只推进指定提示词修订，CardUpdate 支持 new_prompts/prompt_updates；同事务应用并保存历史。公共编辑保留 Script.prompt 与提示词1兼容，任何修订重置文字检查。production_script/export/import_batch 接受指定提示词，导入快照和 record_upload 冻结提示词id/修订及完整 Script，保持固定正反组。启动标记未完成检查失败，不自动重试。

依据：[多提示词与一致性检查需求](../../版本/v0.5/业务需求/多提示词与一致性检查需求.md)。验证使用隔离库、内存模型/队列替身及前端构建；真实模型、生成效果与目标机另验收。以下旧单提示词约定以本节为准。

## 当前行为（2026-10-26）

cards与detail排除已removed的视频，成品计数及has_asset按存续视频计算，删除后两处列表同步。asset_summary也拒绝移除素材。旧planning_asset与采用接口保留历史兼容，当前前端没有采用/不采用和启停操作，旧状态不作为素材启用条件。

依据：视频素材交互与统一处理需求及方案（doc/版本/v0.5）。既有段落中的策划采用门槛、折叠明细和分散检查按钮由本节覆盖。

## 生产校验与人工确认解耦（2026-10-25）

production_script统一执行场景、废弃、参考图、Script字段/组及完整FL2VA校验，export/import_batch/review及ComfyQueue复用。confirmed_revision保留仅供旧客户端/历史读取，不再是生产门槛；旧confirm/select/waiting仍兼容，但新前端不调用confirm。新restore只恢复discarded为draft，恢复后由用户决定是否生成。

discard_waiting在已有服务锁/事务内移除该卡queued任务并更新全局队列version；人工废弃和模型deletes均调用，后续事务失败会连同取消一起回滚，ACTIVE任务仍禁止废弃。cards可选排除废弃，索引不复用。

import_batch可选version防止多窗口旧成品落到新版；新Receipt存request.version与response，同键异参拒绝，并兼容既有无包装回执。导入批次记录内容修订，固定正反组追加保持原规则。采用仍要求素材实际确认、来源修订等于当前修订及当前组一致，不自动启用。测试使用隔离库及真实小MP4/远端替身，非目标机验收。


## 真实功能验收修复（2026-10-25）

真实功能验收修复：asset_summary为策划列表/详情中的成品提供当前group_name/group_description，不依赖页面缓存目录；旧组已编辑时显示最新资料。缺失组仍返回空名，未关联素材仍兼容。

## ComfyUI生成锁

2026-10-25起，revise、人工action和模型删除调用comfy_queue.assert_card_editable。准备/提交/回执未知/执行/回收/回收失败/恢复中的卡片不可修改或放弃，模型整批修改仍原子回滚；queued卡片修订后由队列执行前拒绝旧版本。Planning本身继续只负责策划及导入，远端生成由独立队列负责。现有import_batch被队列复用，生成批次另冻结首尾参考图；需求、API与验证见[队列方案](../../版本/v0.5/技术方案/ComfyUI视频生成队列方案.md)。

## 反向视频与策划上传（2026-10-25）

代码路径：`backend/planning.py`。适用v0.5；依据《反向视频与策划上传需求/方案》。

Script增加reversible及reverse_name/description/category/emotion/allow_speech；缺省兼容旧卡片，可反向时验证独立反向资料及衔接组禁说话。import_group_id/reverse_group_id持久固定弱关联；首次创建采用策略元数据，后续只追加，不比较原策略资料决定是否重建。上传batch快照保存双组ID。review按来源批次两个组之一与当前共享字段核对，仍检查人物、实际端点确认及剧本确认版本。模型上下文提供双组关联，返修和落库校验识别已有弱关联。initialize追加反向协议到已保存自定义提示词并通过PromptEdit/save保留历史、幂等升级，不覆盖其原正文。


2026-10-25错误兼容修正：normalize_model_result仅移除顶层且精确值为json_object的type传输标记，返回新对象不改原始结果；其余未知顶层/嵌套字段仍由Strict拒绝。validation_attempts保留原result和normalizations，供审计。字段错误反馈改为路径明确的中文，模式/总数错误分开说明。

本轮原始清单复核补齐：旧记录无prompt_format且prompt/说明为空、reason含中文时，同样保存原版本后将理由整理为group_description，完整文本留legacy_description；避免仅由界面回退显示，保留幂等迁移与新版确认规则。

## 当前直播首尾帧适配（2026-10-25）

运行规范改为backend/skills/planning_rules/SKILL.md及同目录template.md，旧短剧原文只保留追溯。默认版本planning-06-live-fl2va；不传图片，所有底素材无对白/旁白/演唱，allow_speech仅控制后续直播对口型。首行明确Picture 1=0.00秒首帧、Picture 2=实际总时长尾帧，三个字段为integrated_multimodal_description、overall_soundscape、non_diegetic_music，不再要求分镜表/语速/六字段。校验顺序、时间一致、两个端点、单一Shot 1、锁定与无对白/禁乐标记，保留最多两次返修。旧脚本不自动改写；导出复核新格式，附generation_mode=FL2VA及frame_inputs两个角色槽位，同一姿态也保留首尾两个槽位。该说明覆盖下文旧原文注入/六字段约定。对应专项测试与前端构建验证，真实H3效果待人工验收。

## 当前场景与策划增量（2026-10-24）

当前协议增加edit_one和deletes，统一avatar/scene/全部场景姿态文字及工具说明，不向模型传图片、URL或对象元数据。允许端点仍由brief限定。模型结果先检查模式/目标/版本、Script及H3，真实模式最多两次返修，validation_attempts记录结果/错误/实际反馈；传输失败不重试。整批事务落库、删除置discarded并保留历史和媒体，单条修改只能更新指定id。旧无H3标记中文提示词一次迁移为说明，原文及版本完整保留，清除确认；新卡片/修订带prompt_format，避免重启误改新草稿。详情/列表提供validation_errors，确认阶段强制H3检查，人工可暂存空prompt。

当前依据：场景与策划上下文需求/方案；专项tests/test_planning_scene_h3.py及既有回归。真实模型和目标机效果待验收。

当前对话列表修改：auto允许新增/修改/删除混合，edit_list只修改/删除，PlanResult.updates元素为card_id/version/完整Script。接纳上下文提供稳定batch_index及冻结版本；详情与筛选列表提供相同序号。结果在单事务内验证范围、重复、快照/当前版本、合法字段及数量（总增删改≤10/新增≤批次候选数/批次≤100），复用revise原位更新并保留历史；已确认或已有成品的策略变为draft、清除确认，成品文件与原版本链接不变。原expand/revise范围不扩大。mock模式明确模拟当前首条修改，非语义理解证据。tests/test_planning.py覆盖多条/历史/确认/跨对话/冲突/原子回滚与混合新增。

H3短剧增量：SYSTEM由planning_prompt导入，保持原导出接口。Script.prompt最大20000字符，仍与group_description分离，不增加结构字段、图片输入或外部生成调用；卡片保存、确认、版本与成品关联保持原流程。默认策划规则升级及源模板适配见[短剧H3策划规则](../../公共/提示词规范/短剧H3策划规则.md)，tests/test_planning.py验证新默认与长文稿读写。模拟输出仍是明确标识的流程替身，不冒充H3模型生成。

提示词管理：launch读取planning当前模板并随planning_job冻结prompt_content、prompt_version、完整system/user消息和prompt_simulation；run从该任务读取正文传给DeepSeek.structured，因此运行中编辑不改写旧请求。用户上下文与原策划字段保持，旧记录缺省回退内置SYSTEM；任务快照不包含凭据，模拟消息明确不代表真实调用。依据[方案](../../版本/v0.5/技术方案/提示词管理方案.md)，tests/test_prompts.py验证运行中编辑与实际传参一致。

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

新任务冻结request_timeout_seconds（models.llm.planning_timeout_seconds缺省120）；run按快照创建DeepSeek，普通直播请求不受影响。失败保存安全error_code、异常类型及cause类型，已知ModelRequestError显示具体消息；ContextBudgetError单独标CONTEXT_BUDGET_EXCEEDED，未知内部异常固定脱敏。传输错误不进入3次内容返修循环、不自动HTTP重试、不写半份策略；原消息/策略保留。旧任务通用错误不能反推出原异常。测试使用隔离库与Fake Vault/MockTransport，生产只做一次轻量服务检查，未重试用户实际策划。


## 换图后使用最新参考图

current_refs在人物、场景、首尾姿态及图片存在校验后，将卡片使用的首尾参考图同步为姿态最新图片；仅实际图片对象变化时保存planning_revision并更新references，不改文字、script_revision或废弃状态。导出持有service.lock及事务。原引用快照留在历史修订，已提交ComfyUI任务仍读取自己的冻结快照。缺图、跨人物/场景继续拒绝。


## 安静稳定素材规则

inventory读取当前人物/场景跨批次策划及非移除素材，按组折叠关联，只发送基础字段、当前版成品数和未知声音标记。普通策划省略当前卡片prompt/process/constraints；显式编辑保留原稿。跨批次仅只读，不改变原编辑授权、预算和事务校验。

验证：相关策划、提示词、动作目录回归；真实模型与目标机效果待验收。


## 声音库存与精确版本补齐

Script含预期原声字段。record_upload、initialize/backfill_audio通过生成任务snapshot或精确script_revision读声音意图，无法匹配不采用新稿。无音轨可确认，提示词永远只标推断；失败/移除记录跳过，人工值保留。补齐写asset_audio_revision而不改文件、状态或启用。inventory组内按成员提供四字段摘要，未归组策划提供预期，不传完整声音剧本文稿。

依据：[原声控制方案](../../版本/v0.5/技术方案/原声标记与播放控制方案.md)。验证以相关隔离回归和前端类型/构建为准；真实设备、模型声音和目标机听感待验收。

## 日志、轮询与策划读取增量（2026-10-28）

主策划接纳时生成同人物/同场景reference_catalog，冻结跨批次只读目录及version。run绑定PlanningReader，只在planning_tools_enabled默认true时给该模型实例启用工具；模拟不读、不调用模型，false沿用单次structured。工具总轮数/次数、正文累计预算及原校验返修共用任务总期限；读取追踪写job.tool_reads及attempt，实际发送消息存prompt_messages；最终写入仍受原current cards/模式/版本/当前批次约束。未改自定义模板、默认正文或跨批次数据；仅运行时追加只读协议。

依据当前v0.5[日志与轮询方案](../../版本/v0.5/技术方案/运行日志与轮询优化方案.md)及[策划工具方案](../../版本/v0.5/技术方案/策划多轮文稿读取方案.md)。隔离回归及专项验证，MySQL无运行日志写入的现场确认、供应商function支持和目标机长时效果待验收。

## 逐轮模拟复核（2026-10-28）

H3返修将Reader的已加入后续请求的成功完整正文放入request_context.read_reference_results，原任务及反馈保留，共享工具额度不重置。job.tool_turns保存跨返修的逐轮摘要，失败也保留；请求快照仍为实际最后发送消息。 依据[逐轮验证报告](../../版本/v0.5/策划多轮调用模拟验证报告.md)。


## 视频链接入

普通策划references/current_refs及全姿态文字上下文拒绝／排除chain_only关键帧，inventory不展示专用组。防止仅前端隐藏后仍被模型或历史参考绕过；现有策划正文和生产流程不重写。

依据：[视频链方案](../../版本/v0.5/技术方案/视频链方案.md)。开发专项与隔离回归见当前版本实施状态；真实模型、真实人物接缝及目标机持续运行仍需验收。

## 删除策略同时移除视频（2026-11-01）

`discard`在取消等待任务后读取该策略的`planning_asset`关联，经`Service.reverse_pair`展开正反成员并调用`remove_assets`；同组其他视频不受影响。任一视频不满足活动会话或兜底回路保护时整次事务回滚，策略保持原状。人工废弃、恢复按钮和模型`deletes`共用该入口；恢复策略只恢复策划文字，不恢复已删除视频。等待任务取消后唤醒生成队列重建快照。
