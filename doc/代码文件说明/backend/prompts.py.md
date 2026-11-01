# prompts.py - 管理直播和策划提示词模板、修订历史、预览及调用快照

## 待机小幅呼吸与防放大（2026-10-29）

策划默认标识改为v0.5-planning-15-idle-breathing；current在STABILITY_PROTOCOL后幂等追加IDLE_BREATHING_PROTOCOL，允许极小幅平稳呼吸并抑制深呼吸/喘息放大。已保存自定义正文和历史任务快照不被改写，仅缺失该协议时原字末尾追加。

## 提示词正文去重说明（2026-10-27）

策划默认标识改为v0.5-planning-14-prompt-context；current在既有协议后幂等追加PROMPT_CONTEXT_PROTOCOL，说明cards中与script.prompt逐字相同的prompt content可省略，不覆盖已保存自定义正文、历史修订或旧任务快照。

## 列表交互修订（2026-10-27）

当前默认标识为v0.5-planning-13-page-index；current在既有协议后幂等追加PAGE_INDEX_PROTOCOL，不重复追加原变体协议，不覆盖已保存自定义正文或历史任务。

## 当前多提示词行为（2026-10-27）

策划默认标识改为v0.5-planning-12-variants；current 对既有自定义正文幂等追加 VARIANT_PROTOCOL，保留原文、历史与旧任务快照，不直接覆盖数据库模板。现有稳定动作/情绪协议行为不变。

依据：[多提示词与一致性检查需求](../../版本/v0.5/业务需求/多提示词与一致性检查需求.md)。验证使用隔离库、内存模型/队列替身及前端构建；真实模型、生成效果与目标机另验收。以下旧单提示词约定以本节为准。

正式语音指令拼接的只读说明更新为保存风格加模型tts_instruct、缺省按emotion回退。核心正文版本保存逻辑不变，实际预览调用decision_messages追加语气辅助协议，不覆写自定义模板；测试见test_prompts。

## 反向视频与策划上传（2026-10-25）

代码路径：`backend/prompts.py`。适用v0.5；依据《反向视频与策划上传需求/方案》。

默认策划版本planning-07-reversible。PromptEdit/PromptPreview全文上限40000字，为已保存满长旧模板追加新协议留出空间；模型输入预算仍独立校验，超限不截断。Planning.initialize负责独立新修订的可反向协议迁移，替换下文旧“无启动迁移”约定；历史和原自定义正文保留。


2026-10-25直播场景上下文：live预览与Service.tick共用service.live_context，预览和真实调用再共用decision_messages，保证当前人设和场景文字的拼接一致；明确无图片/不调用真实模型。

本轮原始清单复核补齐：策划示例预览增加两类工具的说明数据，仍声明未选批次，brief/列表/历史为空；真实任务快照保留完整批次上下文。

## 当前直播首尾帧适配（2026-10-25）

运行规范改为backend/skills/planning_rules/SKILL.md及同目录template.md，旧短剧原文只保留追溯。默认版本planning-06-live-fl2va；不传图片，所有底素材无对白/旁白/演唱，allow_speech仅控制后续直播对口型。首行明确Picture 1=0.00秒首帧、Picture 2=实际总时长尾帧，三个字段为integrated_multimodal_description、overall_soundscape、non_diegetic_music，不再要求分镜表/语速/六字段。校验顺序、时间一致、两个端点、单一Shot 1、锁定与无对白/禁乐标记，保留最多两次返修。旧脚本不自动改写；导出复核新格式，附generation_mode=FL2VA及frame_inputs两个角色槽位，同一姿态也保留首尾两个槽位。该说明覆盖下文旧原文注入/六字段约定。对应专项测试与前端构建验证，真实H3效果待人工验收。

## 当前场景与策划增量（2026-10-24）

默认策划模板版本为v0.5-planning-05-scene-h3-validation；预览展示当前人物/场景及全部姿态文字和has_reference，不发送图片。请求快照返回validation_attempts，包含每次结果、错误及返修反馈；首轮prompt_messages仍为接纳时冻结的文本。已有保存模板不在启动覆盖。

当前依据：场景与策划上下文需求/方案；专项tests/test_planning_scene_h3.py及既有回归。真实模型和目标机效果待验收。

列表修改增量默认标识v0.5-planning-04-list-edit，保留全文原文并追加LIST_EDIT_PROTOCOL。实际运行库通过原版本接口显式保存新修订，历史保留，不在启动时覆盖自定义模板。

当前planning默认版本v0.5-planning-03-h3-verbatim，SYSTEM完整包含用户技能、模板和禁乐说明原文；替代此前planning-02-h3适配默认。本机通过正常版本接口显式保存到修订3，已有历史仍保留，启动不自动覆盖其他自定义提示词。

planning默认标识为v0.5-planning-02-h3，正文由planning导出的SYSTEM获取；默认更新不静默覆盖既有system_prompt记录，本次通过原版本保存接口显式启用并保留旧历史。模块数仍为live/planning两套，直播不变。规则来源见[短剧H3策划规则](../../公共/提示词规范/短剧H3策划规则.md)。

代码路径：backend/prompts.py。适用版本v0.5，状态：开发实现。

职责依据：[提示词管理需求](../../版本/v0.5/业务需求/提示词管理需求.md)、[技术方案](../../版本/v0.5/技术方案/提示词管理方案.md)。提供live/planning两套全局模板的当前值、保存、最近50版历史、辅助提示来源、无模型调用的消息预览及最近任务快照查询。

PromptEdit/PromptPreview沿用Strict输入校验，固定模块白名单，内容≤40000字、备注≤300字、版本为非布尔整数。current未保存时读取代码默认模板与版本0；defaults对planning延迟导入。save在service.lock及数据库事务内检查版本，原子写system_prompt、prompt_revision和不含正文的prompt.updated事件；首次保存记录默认v0，恢复通过保存旧内容产生新修订。无新增表、无启动覆盖或迁移。

preview复用adapters.decision_messages，直播使用所选人物/当前场景目录与同人物会话记忆，预算规则与正式调用一致；planning示例明确brief/姿态/历史/卡片未填，用户上下文组字段使用白名单。辅助信息只读，不修改人物或语音参数。traces仅查询task/planning_job的新prompt_messages，旧记录无快照报ValueError；列表只返回摘要，详情不附凭据或请求头。

版本冲突/未知模块/空白等明确报错，HTTP层由main映射；历史不因列表上限删除，快照随原业务记录生命周期。tests/test_prompts.py覆盖版本、鉴权、预览和实际链路冻结；真实模型效果、长期容量及目标机待验收。

2026-10-25默认策划模板基线升级为v0.5-planning-08-production，对齐无人工策略确认；模板编辑、历史/请求快照、辅助来源及预览接口保持。已保存正文不会因读取默认值而覆盖，新增生产交互协议由Planning初始化按标记追加新修订。


## 安静稳定素材规则

策划默认版本09-stability。current对已保存正文幂等追加稳定补充协议，数据库原文和历史任务不改写；预览复用Planning.inventory。

验证：相关策划、提示词、动作目录回归；真实模型与目标机效果待验收。


## 原声规则版本与透明度

策划默认版本v0.5-planning-10-original-audio，current幂等追加v2声音补充，保留原用户正文及历史。辅助资料展示SOURCE_AUDIO_RULE；直播预览与真实请求共用decision_messages。策划预览复用轻量声音库存。

依据：[原声控制方案](../../版本/v0.5/技术方案/原声标记与播放控制方案.md)。验证以相关隔离回归和前端类型/构建为准；真实设备、模型声音和目标机听感待验收。


## 情绪覆盖与微表情

策划默认版本为v0.5-planning-11-emotion。current依次幂等附加STABILITY_PROTOCOL与EMOTION_PROTOCOL，已有正文逐字保留；版本接口保存会记录原文历史，仅影响后续任务。

适用v0.5，依据同版素材策划/提示词管理需求及素材策划方案；真实模型遵循度、成品表情与目标机待验收。


current幂等追加SILENT_AUDIO_PROTOCOL，不覆盖已保存自定义正文或历史任务；默认正文同样包含该补充。

## 其他调用链路复核（2026-10-28）

planning预览在工具开启时用turn_request附加只读POLICY、reference_catalog和首轮控制消息，返回native_tools，预算按完整payload；仍为无批次示例、不请求模型、不保存草稿。关闭工具保持两条消息。traces追加check_attempts/tool_turns可选字段，旧记录默认空；普通辅助条目仍6项，核心模板仍两套。 对应[复核报告](../../版本/v0.5/其他模型调用链路复核报告.md)，替身验证不代替真实模型验收。


## 视频链接入

正式直播提示词预览同接纳快照一样加载可用链目录，复用decision_messages附加链协议；辅助指令列表展示CHAIN_RULE来源。仅请求封包追加，不覆盖或迁移已存自定义提示词正文。

依据：[视频链方案](../../版本/v0.5/技术方案/视频链方案.md)。开发专项与隔离回归见当前版本实施状态；真实模型、真实人物接缝及目标机持续运行仍需验收。
