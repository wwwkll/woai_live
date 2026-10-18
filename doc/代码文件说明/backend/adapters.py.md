# adapters.py

代码路径：`backend/adapters.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

模拟模型、DeepSeek非思考结构化客户端和本地MuseTalk对口型HTTP服务客户端。 当前范围依据仓库根目录 AGENTS.md、doc/版本/v0.5/业务需求/业务需求.md、同版技术方案及公共配置/媒体规范。

## 入口、处理与约束

MockModels返回明确simulation能力，/skip跳过、/fail故障、/long约20秒提示音；speech输出48kHz单声道测试音WAV。DeepSeek显式thinking.disabled、JSON输出和1024 token限制，完整问答裁剪、拒绝截断及异常结构。validate_decision限制8段/800字及情绪动作结构。QWEN_VOICES保存Qwen3-TTS CustomVoice的9个固定音色目录（名称、描述、母语），供预设音色下拉使用。VOICE_INSTRUCTS是抽卡用的情绪/风格指令池。

LocalTTS按 `doc/公共/技术规范/TTS_API.md` 调用常驻服务：`check()`读`/health`，`synthesize()`提交`/v1/tts`并返回WAV字节与响应头。支持voice、gender/age自动选音色、language、instruct、seed及采样参数；可选Bearer密钥，非200统一抛ValueError。服务输出24kHz单声道，`resample_wav()`用PyAV转成项目统一使用的48kHz S16。

LocalLipSync按 LIPSYNC_API.md 调用本地服务：`capabilities()`读`/v1/capabilities`，`check()`供后台服务检查，`render()`提交`/v1/jobs`、轮询`/v1/jobs/{id}`，成功后下载`/result`返回mp4字节；失败/取消/超时均抛ValueError，且超时会调用`/cancel`。可选Bearer密钥。

模型句段必须是完整字段对象，段号为不重复的正整数（拒绝布尔/列表/零）；动作类别与素材编号必须为有界非空文本。原因文本也限类型与长度。所有这些结构错误均按ValueError处理，避免异常类型绕过有限重试；恶意/畸形结果测试已通过。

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

DeepSeek用户消息新增`actions`，来源是Service在接纳任务时冻结的小规模可用动作目录（自动说话候选优先，最多24项，含编号、类别、情绪、用途和可选描述）。系统提示明确asset_id必须取自actions，不得编造；模型仍可只给category或emotion，由编排器选择。目录不是全量素材描述，控制上下文体积；旧任务或模拟快照缺少actions时传空列表。仅在测试中验证请求包含目录，真实模型是否稳定使用编号仍需目标机联调。

`wait_stream`在服务状态为failed/cancelled时把返回的`error`或`message`截断后附在异常文本中（最多300字符），便于区分GPU抢占、服务重启和真实渲染失败；不输出密钥或请求路径。
