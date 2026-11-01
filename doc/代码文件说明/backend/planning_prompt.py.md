# planning_prompt.py - 组装策划系统提示词，加载技能原文并追加运行协议

## 待机呼吸用途（2026-10-31）

仅在平台输出协议的剧本字段列举中把purpose扩为idle/idle_breath/transition/interaction；技能正文新增“用途取值与待机呼吸”小节，说明idle_breath的定义、建议时长、静音/双唇闭合约束、平台约10秒呼吸节奏及60秒换姿态，并补充模板填写要点。其余提示词、协议顺序和既有原文保持不变。

## 技能库迁移（2026-10-29）

`ACTIVE_ROOT` 改为 `backend/skills/planning_rules`，`ACTIVE_FILES` 改为 `SKILL.md` 与 `template.md`；策划技能正文不再从 `doc/公共/提示词规范` 读取。MCP 的 `planning_rules` 详情也读取同一目录，避免系统提示词与对外技能副本分叉。`SOURCE_ROOT`（`doc/公共/提示词原文`）仍只用于历史核对，不注入 `SYSTEM`。

## 待机小幅呼吸与防放大（2026-10-29）

新增独立IDLE_BREATHING_PROTOCOL，在STABILITY_PROTOCOL之后注入SYSTEM，并纳入prompts.current的幂等追加列表。协议局部覆盖技能、模板和安静素材规则中把自然呼吸写成深呼吸的表述：待机、互动、衔接及对口型底素材允许极小幅、缓慢、均匀的平静呼吸，仅表现为轻微胸肩起伏；明确排除深呼吸、喘息、叹气和明显起伏，短视频不得用呼吸填充时长，头部姿态与尺度保持稳定。英文示例使用slow shallow breathing with only slight chest movement并限定deep breath/panting/gasping等；音景仍保留No audible breathing。原技能、模板、JSON与三字段结构不变；已保存自定义正文仅在缺失该协议时追加原字末尾。此规则为文字生成约束，实际起伏与喘息仍需生成后人工验收。

## 提示词正文去重协议（2026-10-27）

SYSTEM末尾追加PROMPT_CONTEXT_PROTOCOL：说明cards的prompts在content与script.prompt逐字相同时省略content，Crossref含义按script.prompt读取，不是资料缺失或截断；prompt_updates仍按prompt id引用，不因正文省略重建或改写该提示词。完整Script未提供的讨论/推荐模式仍提供全部正文。协议幂等拼接，用于提示词正文去重后的上下文自解释。

## 列表交互修订（2026-10-27）

新增独立PAGE_INDEX_PROTOCOL，仅追加当前页1～20与visible_rows定位规则；未改原有VARIANT_PROTOCOL、技能、模板或其他系统提示词段落。无映射时不猜测页内位置。

## 当前多提示词行为（2026-10-27）

新增独立 VARIANT_PROTOCOL 段并在SYSTEM末尾追加，介绍共享策划、多条动作变体、new_prompts/prompt_updates、检查状态、修复后复检及逐条补足语义。原有全部协议、技能与模板原文和顺序保留；CHECK_INSTRUCTION仅用于独立检查的请求快照，位于planning_variants。

依据：[多提示词与一致性检查需求](../../版本/v0.5/业务需求/多提示词与一致性检查需求.md)。验证使用隔离库、内存模型/队列替身及前端构建；真实模型、生成效果与目标机另验收。以下旧单提示词约定以本节为准。

## 反向视频与策划上传（2026-10-25）

代码路径：`backend/planning_prompt.py`。适用v0.5；依据《反向视频与策划上传需求/方案》。

SYSTEM最后增加REVERSE_PROTOCOL，说明动作可逆判定、反向元数据字段、首尾对调、仅生成正向FL2VA文稿、双组稳定追加及不覆盖组编辑。默认版本planning-07-reversible；原有直播技能和模板完整保留。已保存模板通过Planning.initialize追加新协议并保存新修订。


2026-10-25错误兼容修正：RESULT_ENVELOPE_PROTOCOL明确顶层仅reply/cards/updates/deletes，type/response_format/instruction不是业务字段；仅管理列表需要新增时应在reply说明改用auto，不擅自新增。默认注入该边界说明，已有保存模板通过版本接口追加并留历史。

本轮原始清单复核补齐：SYSTEM组装顺序改为直播项目背景与执行协议、平台输出协议、列表管理协议、直播技能与模板，确保项目总说明在编辑框开头可见。原文辅助读取只供历史校验，不声称原文注入。

## 当前直播首尾帧适配（2026-10-25）

运行规范改为backend/skills/planning_rules/SKILL.md及同目录template.md，旧短剧原文只保留追溯。默认版本planning-06-live-fl2va；不传图片，所有底素材无对白/旁白/演唱，allow_speech仅控制后续直播对口型。首行明确Picture 1=0.00秒首帧、Picture 2=实际总时长尾帧，三个字段为integrated_multimodal_description、overall_soundscape、non_diegetic_music，不再要求分镜表/语速/六字段。校验顺序、时间一致、两个端点、单一Shot 1、锁定与无对白/禁乐标记，保留最多两次返修。旧脚本不自动改写；导出复核新格式，附generation_mode=FL2VA及frame_inputs两个角色槽位，同一姿态也保留首尾两个槽位。该说明覆盖下文旧原文注入/六字段约定。对应专项测试与前端构建验证，真实H3效果待人工验收。

## 当前场景与策划增量（2026-10-24）

继续逐字加载三份原文。当前附加平台协议描述直播素材背景、纯文字人设/场景/全部姿态输入、两类结构化执行工具及cards/updates/deletes、edit_one限定、中文说明和完整H3交付、validation_feedback返修。原文中的对白节奏仅适用于明确要求的对白短剧，默认直播底素材不预录对白。不得声称已看图。

当前依据：场景与策划上下文需求/方案；专项tests/test_planning_scene_h3.py及既有回归。真实模型和目标机效果待验收。

LIST_EDIT_PROTOCOL独立追加在原文与平台封装之后，声明auto/edit_list及updates结构、当前对话id/version/batch_index引用、目标澄清、数量和原视频边界。三份用户原文仍逐字保留；SYSTEM组合增加本段协议，当前默认版本v0.5-planning-04-list-edit。新增能力不通过修改用户skill或模板实现。

当前已替换为原文加载器：SOURCE_ROOT指向doc/公共/提示词原文，SOURCE_FILES列三份原文；original使用newline=''读取UTF-8，保持原始换行和空白。SYSTEM仅添加原文开始/结束标记并串联三份全文，再附独立PLATFORM_PROTOCOL，不再运行下述早期整理摘要。文件缺失直接报错，不静默退回缩水版；部署需包含三份原文。tests/test_planning.py固定核对技能/模板SHA256和完整块包含关系，默认版本v0.5-planning-03-h3-verbatim。平台正文外收尾去空白用于匹配管理接口，不触碰原文块。

代码路径：backend/planning_prompt.py。适用v0.5，开发实现。依据：[短剧H3策划规则](../../公共/提示词规范/短剧H3策划规则.md)。

SYSTEM保存用户指定short-drama-h3-prompt及模板的适配规则：JSON卡片协议、探查与参考编号、分镜和时间计算、人物三层/空间锁定、H3六段式、说话锁人及无BGM。由planning导入并重新导出SYSTEM，兼容现有提示词管理；prompts使用v0.5-planning-02-h3默认标识。

每份card.prompt固定三层禁乐：overall_soundscape逐段包含NO BACKGROUND MUSIC/NO MUSICAL SCORE/NO INSTRUMENTAL AUDIO及全时段严格禁乐说明，non_diegetic_music为N/A，summary重复全程无背景音乐。结束时刻由该卡target_seconds换算，不固定5秒；音效按实际场景列出，保留环境/动作/必要对白。No dialogue仅限无对白段，不把打斗或无旁白要求套到所有题材。这些是模型提示与自检要求，不是已接入外部H3音轨硬开关。

运行不读取用户D盘文件，部署可独立；内容仍可在提示词管理编辑，任务接纳时冻结，不强行覆盖已保存自定义版本。处理源模板5.2字/秒矛盾时采用正文禁则。明确模型没有看到图片，资料图不自动传入；信息不足先澄清。

tests/test_planning.py验证字段顺序/关键规则、默认版本及长文稿保存，既有提示词测试验证实际传参与冻结。真实LLM遵循与H3生成效果待验收，不用模拟内容冒充真实短剧输出。

2026-10-25生产交互更新：默认LIST_EDIT_PROTOCOL与REVERSE_PROTOCOL取消人工策略确认描述，新增PRODUCTION_PROTOCOL（策略生产交互v1）明确覆盖旧审批流程、用户主动生成/废弃及实际成品检查/采用/启用边界。完整直播技能/模板保持，SYSTEM末尾纳入新协议；已保存自定义模板在Planning.initialize中仅追加缺失协议并保留历史，重复初始化幂等。默认模板版本planning-08-production，未直接写用户当前数据库。


## 安静稳定素材规则

人物发声素材明确使用界面“仅静音”状态（allow_speech=false，取消“允许后续对口型”），此状态不删除原片声音。STABILITY_PROTOCOL局部追加安静音景、发声素材约20%～30%建议上限、对口型头稳及跨批次目录解释；保留原JSON与三字段模板。

验证：相关策划、提示词、动作目录回归；真实模型与目标机效果待验收。


## 声音预期与对口型资格独立

STABILITY_PROTOCOL v2明确预期三字段和视频实际确认的区别；取消此前人物发声必须allow_speech=false的笼统要求，画面对口型资格独立。明显叹气嘴型仍不宜常规对口型。保留头稳、安静待机、20%～30%建议及原JSON/FL2VA结构；已有正文通过补充规则覆盖，不改历史任务。

依据：[原声控制方案](../../版本/v0.5/技术方案/原声标记与播放控制方案.md)。验证以相关隔离回归和前端类型/构建为准；真实设备、模型声音和目标机听感待验收。


## 情绪覆盖与微表情

新增EMOTION_PROTOCOL，在原结构末尾局部补充整体平静最多、四种其他情绪不可遗漏、按姿态/用途/库存补缺及标签与动作一致。明确各情绪用克制眉眼嘴角表达，可辅以极小手部变化；稳头、支撑触点和无人物发声规则保留。补缺轮不机械凑平静，单卡/小批次不强制五类。规则指导模型，不替代成品验收。

适用v0.5，依据同版素材策划/提示词管理需求及素材策划方案；真实模型遵循度、成品表情与目标机待验收。


补充SILENT_AUDIO_PROTOCOL，局部追加预期无原声不得要求人物/环境/动作/特效声；区分动作分类、对口型资格与原声字段，文字通过不代表实际音轨验收。原规则及自定义正文保持。
