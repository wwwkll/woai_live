# adapters.py - 封装大模型决策调用、提示词组装与本地语音口型客户端

## 实际语音超长返修

`decision_messages`仅当snapshot含`speech_duration_feedback`时，把反馈加入user上下文并在既有system规则之后局部追加`DURATION_REPAIR_RULE`，重复内容不追加。普通请求不增加该协议；原SYSTEM、READ_COMMENT_RULE、默认及数据库自定义正文保持原样。反馈要求只返回原目标段号，区分组模式自主重选／改写和链模式固定路径仅改写；仍使用原DeepSeek请求及完整目录预算。返修业务校验在speech_repair.py，测试见test_speech_repair；真实语义待验收。

当前直播协议版本v0.5-08-group-catalog。原SYSTEM正文及READ_COMMENT_RULE保持；decision_messages在核心模板之后、人设之前仅追加TTS_INSTRUCT_RULE，完整相同内容不重复追加，自定义存储正文不变。上下文tts_voice_style来自冻结voice_params.instruct；actions继续提供组情绪和介绍。validate_decision允许可选tts_instruct，存在时须为1～180字非空文本，旧四字段/before结构兼容。MockModels.speech接受该参数但不模拟真实听感。测试见test_prompts/test_multi_action/test_mimo_tts；真实模型和目标机待验收。旧请求重建也追加当前辅助协议，历史完整请求记录不重写。

直播默认版本现为v0.5-06-read-comment：READ_COMMENT_RULE在原SYSTEM正文之后追加，要求reply先用“弹幕说：”引出当前text原文，再按原规则回答；只引出一次，均写入segments.text，skip仍为空。自定义/任务冻结模板优先，未在decision_messages中强加规则；模拟替身保持原行为。tests/test_prompts.py验证追加与历史保留；真实模型朗读待验收。依据[需求](../../版本/v0.5/业务需求/回应弹幕样式与朗读需求.md)。下方v0.5-05说明为场景接入的此前基础版本。

2026-10-25直播场景上下文：直播版本v0.5-05-live-scene-context，固定规则补充背景和资料优先级。decision_messages保留system末尾persona，并把snapshot中的avatar_context/scene_context/pose_context加入user JSON；预算按完整消息计算，旧快照缺省不回填场景。素材生成无对白不影响直播实际台词输出。

策划结构返修：structured仅发送system/user纯文字，不增加图像请求。若JSON解码失败，将原始不合格文本封装为unparsed_model_output交给Planning的结构校验和有限返修；HTTP/超时错误仍直接失败，直播request_json/decide流程不变。tests/test_planning_scene_h3.py增加该边界验证。

H3策划输出：DeepSeek.structured最大输出8192 tokens，响应上限仍262144字节，预算/截断拒绝不变；直播decide仍4096。长分镜与六段式不再受原4096输出预算限制，但超出供应商容量或输出上限仍明确失败。tests/test_planning.py协议替身验证；真实质量待验收。

代码路径：`backend/adapters.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

模拟模型、DeepSeek非思考结构化客户端和本地MuseTalk对口型HTTP服务客户端。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

提示词管理：decision_messages统一构造正式调用及后台预览的system/user消息；snapshot.llm_system_prompt优先于代码默认，人设追加到system，输入预算与记忆裁剪不变。enforce_budget=false仅供模拟任务记录解释性快照，真实DeepSeek始终检查预算。模板版本由接纳方冻结，保存全局模板不会改变进行中任务。依据[提示词管理方案](../../版本/v0.5/技术方案/提示词管理方案.md)，验证tests/test_prompts.py。

MockModels返回明确simulation能力，/skip跳过、/fail故障、/long约20秒提示音；speech输出48kHz单声道测试音WAV。DeepSeek显式thinking.disabled、JSON输出和4096 token限制，完整问答裁剪、拒绝截断及异常结构。validate_decision限制8段/800字及情绪动作结构。QWEN_VOICES保存Qwen3-TTS CustomVoice的9个固定音色目录（名称、描述、母语），供预设音色下拉使用。VOICE_INSTRUCTS是抽卡用的情绪/风格指令池。

LocalTTS按 `doc/公共/技术规范/TTS_API.md` 调用常驻服务：`check()`读`/health`，`synthesize()`提交`/v1/tts`并返回WAV字节与响应头。支持voice、gender/age自动选音色、language、instruct、seed及采样参数；可选Bearer密钥，非200统一抛ValueError。服务输出24kHz单声道，`resample_wav()`用PyAV转成项目统一使用的48kHz S16。

LocalLipSync按 LIPSYNC_API.md 调用本地服务：`capabilities()`读`/v1/capabilities`，`check()`供后台服务检查，`render()`提交`/v1/jobs`、轮询`/v1/jobs/{id}`，成功后下载`/result`返回mp4字节；失败/取消/超时均抛ValueError，且超时会调用`/cancel`。可选Bearer密钥。

模型句段必须是完整字段对象，段号为不重复的正整数（拒绝布尔/列表/零）；动作类别与素材编号必须为有界非空文本。原因文本也限类型与长度。所有这些结构错误均按ValueError处理，避免异常类型绕过有限重试；恶意/畸形结果测试已通过。

F06提示词按组组织完整视频目录，组包含共享说明、情绪、首尾姿态及组级时长/原声/可用性摘要，不再列出成员名称、编码或逐条媒体信息；模型选择组或分类，不直接选成员。旧保存模板若仍描述逐条成员目录，只在其末尾追加一次`CATALOG_RULE`，不重写用户正文。

## 验证与限制

模拟不包含真实人声或嘴部推理。DeepSeek已接入真实任务决策；模型调用用量和上下文裁剪证据仍待补。LocalLipSync.render已接入runtime_media的文件式测试桥，并支持轮询取消；本地TTS和MuseTalk请求使用trust_env=false，避免loopback请求被环境代理转发。结构校验与模拟链路已测试，真实业务调用验证状态以版本测试报告为准，不能用健康接口通过代替实际推理成功。

## 逐句提前开播与阶段诊断（2026-10-17）

LocalLipSync.render 增加 report 回调，分别记录提交、等待、下载时间，轮询间隔为0.2秒。按服务文档转发 metrics.elapsed/unet_s/post_s 为毫秒阶段值；服务并行阶段可能重叠，不得相加冒充墙钟耗时。render保留完整MP4兼容调用；真实链路使用start_stream/wait_stream/stream_bytes接入fMP4。


## 流式与动作完整性修正（2026-10-17）

start_stream验证服务job_id并提交stream=true、任务冻结的render_fps（默认25）、GFPGAN开关；wait_stream轮询成功/失败及取消，stream_bytes通过持有认证的HTTP客户端逐4KiB转发单视频轨。无原始路径、密钥进入媒体描述。读取超时30秒、连接5秒；生成任务的配置总期限与终态判断由Service管理，取消方法只操作本次job。流式服务必须提供既有API，不静默降级为原音频/假口型。

LocalLipSync.gfpgan默认false，由Service在真实准备时设为任务快照值；start_stream将其传到options.gfpgan。外部API默认开启，不影响这里的显式请求值；本项目不修改外部权重加载策略。

LocalLipSync.render_fps默认25，由Service在真实准备时设为任务冻结值；start_stream与完整MP4 render都在options.render_fps透传。测试替身断言提交值为12或25，不接受其他值；真实12fps加速效果与画质仍需目标机验证。

新增`prepare_avatar(video)`调用`POST /v1/avatars/prepare`，用本机路径预缓存素材的帧/bbox/VAE latent，不做口型推理；返回`key/cached/seconds/frames/latents/fps`。缓存key由服务端按文件内容计算，素材改名、换路径或重新上传同内容仍可命中。超时600秒，401/503和非200分别给出鉴权、GPU等待和HTTP错误；该调用由导入缓存流水线串行执行，不进入逐句渲染流程。

`start_stream`新增`speed=1.0`参数，并在`options.speed`透传。MuseTalk v1.1.0把速度作为渲染参数：只改变每个输出帧取用的源帧，不改变音频时长、输出帧率和帧数；`prepare`缓存key不包含speed，同一素材不同速度共用一份素材缓存。多段/裁剪/内部循环的逐句派生视频已在平台侧烘焙速度，调用时传1.0，避免重复变速。

## 流式编码参数与服务端耗时（2026-10-18）

MuseTalk的`RenderOptions`默认`preset=medium`、`crf=12`，面向离线质量；现场流式任务后处理只有13～19fps，低于25fps播放线。`LocalLipSync`新增`stream_preset='veryfast'`、`stream_crf=20`，`start_stream`随`options`提交；Service在准备任务时读取`lip_sync`实体的同名字段，缺省使用这两个值。本机同一素材A/B：`medium/crf12`为13.41fps、post 6.8秒；`veryfast/crf20`为19.28fps、post 3.27秒；`ultrafast/crf23`没有进一步收益。该参数只影响流式fMP4的编码速度与画质，不改变帧数、音频或口型推理。

`wait_stream`成功后读取服务端返回的`metrics`，把`queue_wait_s`、`elapsed`、`unet_s`、`post_s`分别记录为`lipsync.server_queue/render/unet/postprocess`，保留原有`lipsync.wait`总等待。这样日志能区分“排队/素材准备”和“实际渲染”，避免把单句12～26秒的prepare误判成渲染耗时。服务端仍未单独返回prepare耗时，需结合`avatar.pkl`时间或后续服务指标补充。

stream_bytes新增可选timeout（默认30秒），用于HTTP读取期限，连接期限不超过5秒或该期限；控制服务传入已配置的model_first_chunk_seconds，避免工作台延长期限后代理仍固定30秒提前截流。

## 动作候选目录（2026-10-17）

DeepSeek发送Service冻结的完整actions组级目录，共享完整组说明及组级时长/原声/可用性摘要；无组数或描述截断。提示词要求每段说话动作及每个before动作只选当前目录内group_id或category，具体成员由系统选择；version=2快照校验未知编号/分类、同时指定两者和asset_id。旧快照仍走通用结构校验，兼容历史调用。真实模型选组稳定性待目标机验证。

`wait_stream`在服务状态为failed/cancelled时把返回的`error`或`message`截断后附在异常文本中（最多300字符），便于区分GPU抢占、服务重启和真实渲染失败；不输出密钥或请求路径。

## 视频组与加权评分（2026-10-19）

提示修订标识更新为v0.5-02-groups，便于区分旧素材目录。组动作目录和模型提示改为group_id，asset_id仅兼容旧请求；动作结构允许category/group_id/asset_id有界文本，不能同时指定组和视频。目录由Service按组去重并冻结，模型意图转换为评分指标，不覆盖可用性或衔接硬约束。模型真实选择效果仍需联调。

依据：[视频组与评分调度](../../版本/v0.5/技术方案/视频组与评分调度.md)。验证见tests/test_video_groups.py及既有核心/流式回归；运行环境初始化及真实播放仍待执行。

## F06完整目录与输入预算

DeepSeek按实际messages JSON的UTF-8字节加4096计算预算，包含完整组级目录/persona/text/playing/转义，只裁剪最旧完整记忆轮次。默认32000，任务可冻结其他有效预算；固定输入超限抛ContextBudgetError，消息包含估算字节数与预算且不请求HTTP，供应商明确上下文超限同样转换为该错误，不回显供应商原始敏感信息。validate_decision(result,catalog=None)保留旧接口；有catalog时只接受当前组或分类。 验证见tests/test_action_catalog.py及原核心/评分回归；真实模型和目标机待验收。

## 素材策划结构化调用

DeepSeek.structured复用同一实例endpoint/model/密钥，输入system和策划数据；完整UTF-8消息加4096字节须在共享预算内，超限抛ContextBudgetError，不剪资料。request_json统一HTTP、状态码、响应大小和finish_reason检查；策划max_tokens=8192、响应262144字节，直播decide为max_tokens=4096、响应65536字节并调用validate_decision。配置复用、HTTP契约与预算由test_planning替身验证，未以真实模型验证策划质量。

before可省略，兼容原四字段句段；有值时必须为≤4个单组/分类意图，总计≤8，带目录时要求匹配组silent_selectable=true。提示明确总无声间隔通常1～2秒、避免3～4秒，首尾姿态逐个匹配，不任意剪动作；这些提示不代替运行时硬校验。依据[多段编排方案](../../版本/v0.5/技术方案/多段台词与动作编排方案.md)，专项tests/test_multi_action.py。

## 模型请求等待与安全错误

DeepSeek构造可选request_timeout（默认30），request_json读取该值、连接仍5秒；Planning传入其冻结的120秒缺省，直播不变。ModelRequestError(ValueError)带code与可公开消息，分类连接超时、HTTP等待超时、网络、HTTP状态及外层响应缺字段/非JSON。异常消息不拼入原始异常/响应正文/凭据。structured仍仅把模型文本的JSONDecodeError作为unparsed_model_output返回，HTTP层错误直接终止、不自动重试；输入预算与内容返修规则不变。相关MockTransport测试覆盖各类型、30/120秒请求参数及保密边界，未调用真实供应商。

## 当前模型异常边界

parse_model_json仅兼容完整JSON围栏/BOM，拒绝重复键、非有限数字、过深结构和非法Unicode。request_json外层响应也检查严格JSON与UTF-8；structured对正文解析错误保留有限返修接口。bounded_post在读取时限制解压后大小，LLM/策划沿用65536/262144字节，本地TTS为64MiB；逐块检查总期限并关闭连接，单次读取仍受httpx超时约束。重建响应移除已解码的压缩头，避免重复解压。resample_wav拒绝空/无音轨和超过300秒解码结果，防止累积无限帧。LocalTTS健康响应须为对象，错误不拼接上游正文。LocalLipSync两种任务模式统一校验ASCII任务编号和五态状态，可选metrics异常忽略；prepare的ok须是真布尔值。专项验证tests/test_model_boundaries.py；真实模型和目标机待验收。


## 原声程序控制提示

SOURCE_AUDIO_RULE局部追加到直播核心正文及TTS指令之后，说明成员四字段、来源、人物/TTS互斥和30秒冷却；模型只选动作，不可输出开关或冷却。与真实请求共用decision_messages，保留原自定义正文及JSON返回边界。

依据：[原声控制方案](../../版本/v0.5/技术方案/原声标记与播放控制方案.md)。验证以相关隔离回归和前端类型/构建为准；真实设备、模型声音和目标机听感待验收。

## 强制缓存与引用接口

LocalLipSync的cache_reference为owner_id/reference_id，prepare_avatar支持force；强制前检查avatar_prepare_force，核验cached=false、rebuilt=true及非空cache_generation。按迁移后实际源码，inventory/delete能力均开启时发送引用；不要求不存在的avatar_cache_references，也不要求prepare回显引用。随后GET完整清单，以key/代次及references中的[owner_id,reference_id]确认登记。清单失败或证据不匹配保留prepare成功，返回本地待核对标记/错误，不授予删除资格。普通无引用旧请求仍只发video_path。

avatar_inventory在avatar_cache_inventory能力门槛后单次GET /v1/avatars，要求complete=true、next_cursor=null和count一致；原样保留total_bytes、statistics_complete及运行引用未知诊断。当前服务不分页、不提供snapshot_id。

release_avatar检查avatar_cache_delete，key为16位小写十六进制、代次为32位小写十六进制、owner/reference为1～200字。按key/期望代次/owner/reference发DELETE JSON，HTTP 200也按ok/key/status区分conflict/failed；服务reason映射本地error。保留unknown_ownership及freed_bytes，不把共享保留或延迟当作空间已释放。

协议来源为C:\models\live-services\musetalk源码快照，详见[交接第6、7节](../../公共/技术规范/MuseTalk强制重建素材缓存需求.md)。test_lip_cache验证HTTP替身，test_musetalk_contract显式指定源码目录后使用真实FastAPI路由及替身构建器验证，不启动端口或GPU。迁移完成及真实服务验收尚待确认。


## 队列控制与故障诊断（2026-10-27）

prepare_avatar的HTTP503保留服务JSON detail并限制长度/换行，明确管理器不可达、租约等待及渲染锁等待等真实原因；非JSON失败给通用503提示，不再统一误报GPU超时。调用方不绕过租约。

## 日志、轮询与策划读取增量（2026-10-28）

DeepSeek将request_message（有界HTTP/choice.message）与原request_json（最终文本JSON）分开；普通直播/structured保持原路径。仅绑定tool_handler的策划实例执行原生tools/function多轮消息，真实assistant.tool_calls与role=tool配对，不伪造调用。保留原system逐字前缀，仅末尾追加planning_tools.POLICY；每次完整payload重新校验字节预算。4轮、总8次、单轮4次，共用剩余总期限；最终坏JSON仍包装供既有结构返修，网络/截断失败不自动重试。request_timeout余量不足5秒时连接期限随之收紧。prompt_messages记录实际发出消息；关闭在后续请求/读工具前检查。

依据当前v0.5[日志与轮询方案](../../版本/v0.5/技术方案/运行日志与轮询优化方案.md)及[策划工具方案](../../版本/v0.5/技术方案/策划多轮文稿读取方案.md)。隔离回归及专项验证，MySQL无运行日志写入的现场确认、供应商function支持和目标机长时效果待验收。

## 逐轮模拟复核（2026-10-28）

tool_conversation固定第三条system为逐轮PLANNING_TURN_STATE，保留原system/user及累计工具消息。额度/读取字节耗尽即finish_only；完整工具返回放不下时用预算错误代替，预留后续并行调用配对空间及控制消息余量，允许缩范围继续。tool_stats.requests记录每次发送的输入字节、阶段和角色，不写原文运行日志。POLICY仅在原只读段后局部追加任务推进规则，不改自定义模板。 依据[逐轮验证报告](../../版本/v0.5/策划多轮调用模拟验证报告.md)。

## 其他调用链路复核（2026-10-28）

validate_decision的固定业务原因改用DecisionValidationError（仍属ValueError），供安全直播反馈区分第三方错误；解析/网络/预算边界不变。tool_conversation的纯请求构造抽到planning_tools.turn_request，字段、工具额度、历史和预算行为保持，便于预览复用。 对应[复核报告](../../版本/v0.5/其他模型调用链路复核报告.md)，替身验证不代替真实模型验收。


## 视频链接入

新增独立CHAIN_RULE，仅有可用链目录时在decision_messages运行时末尾幂等追加，原SYSTEM及用户保存正文不改写。上下文附链说明与节点；validate_decision接受chain_id并校验目录归属及字段互斥，DeepSeek和Service共享此边界。无链任务不追加该规则，原组／分类协议兼容。

依据：[视频链方案](../../版本/v0.5/技术方案/视频链方案.md)。开发专项与隔离回归见当前版本实施状态；真实模型、真实人物接缝及目标机持续运行仍需验收。


2026-10-28超时规则修正：LocalLipSync.wait_stream取消硬编码300秒累计上限；queued/running状态正常响应时继续轮询。单次HTTP读取30秒、连接5秒及显式取消、服务失败仍有效。流读取仍按连续无数据期限保护，不限制流的累计时长。
