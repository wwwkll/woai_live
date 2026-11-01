# runtime_media.py - 编排逐句语音、动作底片和口型，发布流式媒体分块

## 实际语音超长返修

prepare_performance、render_performance和stream_performance透传同一个repair控制器；完整MP4分支也可复用已经预合成的audio。容量匹配／返修在本句口型提交前完成，原预取与后续句段文本不修改。后句返修失败发送generation_failed，停止新增句段并排空此前pending口型；首句失败或真正取消仍抛错。Service将最后已发布chunk封口，实际渲染和消费结束才标记任务failed，不发布失败段、不重置旧PTS。生成器最终释放原临时目录和队列；共享源媒体与prepare不主动删除。依据[方案](../../版本/v0.5/技术方案/语音超长反馈与重新生成方案.md)，test_speech_repair含真实文件／替身集成；真实TTS和GPU仍待验收。

SpeechModels.speech新增可选tts_instruct，与人物保存风格拼接；缺省仍生成“用{emotion}的语气说”。prepare_speech的串行/并行和stream_performance的逐句预取均传递本段指令；常规文件生成经PerformanceEngine传递。MiMo音色、设计描述与台词不变，指令不用于plan。test_multi_action与test_mimo_tts验证链路及旧字段兼容，真实听感待验收。

## 多段无声编排

依据[多段台词与动作编排方案](../../版本/v0.5/技术方案/多段台词与动作编排方案.md)。stream_performance从request.previous_asset_id开始保护跨任务重复；逐句传递上一段真实pose，中间句return_to_end=false，只有末句按请求收尾。每句before无声前缀由PerformanceEngine纳入完整底片，但位于该句speech_start之前，不送入口型服务。完整MP4和fMP4两条接口均由tests/test_multi_action.py替身覆盖，仍保留既有背压、取消、临时输入目录至任务终态的生命周期。真实模型与目标机未验收。

代码路径：`backend/runtime_media.py`。适用业务版本：v0.5（MVP）。状态：逐句fMP4桥与有界句内缓冲已实现，生产共享媒体桥尚未完成。

## 职责与入口

依据同版本语音、动作编排与最终画面需求。`SpeechModels.speech`按冻结音色配置调用Qwen或MiMo，重采样为48kHz单声道S16 WAV并读取真实样本数。`render_performance`保留独立完整表演调用，`stream_performance`对真实客户端提交fMP4任务并提前yield流描述，对兼容替身逐句调用完整生成；每句返回合法预留结束姿态，携带index、offset、final。

## 处理与依赖

编排前复制并核对素材真实视频轨帧数，校正信息只进入计划，不静默修改持久素材版本。使用PerformanceEngine与同一编排器，真实调用保留动作随机及硬约束；逐句路径启用`minimize_tail=True`，优先选时长更接近语音的素材，并只把语音结束后的底片尾段在`choreography.fit_speed_max`内加速，口型段保持原速。跨句记录上一片段，防止未批准的同片段直接回绕。

`write_plan`按source_indices解码，25fps编码；支持frame_range，仅生成发声区间底片，或replacement，把口型帧放回同一时间线。口型输入只含语音及不足一帧的对齐前缀静音；长前置过渡与无声收尾由原素材画面补全，不交神经网络处理。口型输入仍是原始逐句TTS，绝不重复或延长来填充画面；最终播放使用原片音效与TTS的独立混音。视频编码线程2、解码线程1，尺寸不同时等比留边。

`pad_result_tail`核对25fps和实际帧数；仅差一帧可补末帧、不超过40ms，并写degraded；更大缺帧失败。render_performance兼容路径在完整句MP4与WAV写入BlobStore后发布；stream_performance真实路径先发布原底片和WAV，再经fMP4渐进覆盖口型帧。临时目录在缓存根下，直到API任务终态后回收。

## 日志、异常与生命周期

report回调记录素材探测、TTS、重采样、编排、输入编码、口型请求、校验合成和存储耗时；stage使用单调时钟，异常阶段记录failed，后续阶段不伪造成功。LocalLipSync另拆提交、服务等待、结果下载及服务返回的渲染累计耗时。

取消在句边界、编码检查点与口型轮询检查；Service负责总期限、消费背压、终态拒绝发布和后段失败。外部API被取消或返回失败不回退mock。`stable_lip_source`返回`(口型源路径, 提交给MuseTalk的speed)`：25fps素材的语音自然前缀直接复用原视频/代理并把本句速度交给服务端，同一素材所有速度共用一份`prepare`缓存；非自然帧、多段、裁剪起点非0、内部循环或非25fps存量素材仍生成按源帧序列散列的逐句派生文件，速度已烘焙到源帧索引，提交speed=1.0。语音结束后的尾段加速帧不参与自然前缀判断。

## 24fps素材口型缓存修正（2026-10-18）

现场任务两个口型分片均使用24fps素材（4.06秒97帧、10.08秒242帧），`lipsync.logs`中第一句`lipsync.wait`985ms、第二句23906ms：第一句恰好吃到已有缓存，第二句每句都新建逐句派生25fps文件，内容哈希随句长/帧范围变化，MuseTalk的`prepare`素材缓存无法命中。现在导入流水线把素材统一转为25fps代理，运行时`media_object`优先使用代理；自然前缀直接提交代理，服务端只准备一次。存量24fps且无代理的素材仍走逐句派生，速度烘焙、speed=1.0，不冒充缓存命中。

## 导入代理优先（2026-10-18）

新增`media_object(asset)`：优先返回`asset['proxy']`，没有代理的存量素材回退`asset['object']`。`write_plan`、`prepare_performance`的素材探测和`stable_lip_source`都通过该函数取源文件，因此新导入素材的底片、口型输入和运行时元数据全部基于25fps代理；存量素材保持原有源帧索引兼容。代理由导入阶段生成，运行时不再需要24fps特殊处理。

## 变速交给服务端（2026-10-18）

MuseTalk v1.1.0 已支持`options.speed`，速度只改变每个输出帧取用的源帧，不改变音频时长、输出帧率和帧数；`prepare`缓存key不包含speed。`LocalLipSync.start_stream`把本句速度透传；`stable_lip_source`对25fps自然前缀返回原代理和本句速度，服务端用同一份`avatar.pkl`渲染0.9/1.0/1.1等不同速度。多段、裁剪、内部循环和非25fps存量素材仍由平台逐句派生并烘焙速度，提交speed=1.0，避免重复变速。

## 底片直出与并行编码（2026-10-18）

新增`direct_base_object(timeline, assets)`：只有单段、口型段、25fps、从素材第0帧开始、速度1.0、源帧连续且计划终点不超出素材帧数时，直接把`proxy`（或原片）作为`video`发布，完全不重新编码底片。播放器按`plan.end_pts`在计划终点停止，代理比计划长不受影响。

`prepare_performance`启用`minimize_tail=True`并接收`fit_speed_max`：每句优先选时长更接近的素材，语音范围内的口型保持原速，只把`speech_end`之后的底片尾段在配置上限内加速；超过上限或没有更近候选时保留剩余尾巴，不中途截断。该策略让3.68秒语音优先使用4.04秒素材而不是10.04秒素材。

`stream_performance`改为先提交MuseTalk、再编码底片：GPU开始渲染后，CPU并行执行`write_plan`，两边都完成后才发布media chunk；若底片编码失败会取消已提交的口型任务。非直出底片使用`max_height=720`、`preset=ultrafast`、`crf=23`，完整MP4兼容路径和口型派生文件仍保留原分辨率与`fast/crf20`。

008素材4.04秒/101帧基准：原`fast`全分辨率1.500秒；`ultrafast`+720p为1.281秒（约15%提速，文件更大）；单段自然前缀直出为0秒。真正的收益主要来自直出和并行重叠，720p/ultrafast是剩余路径的次要优化。多段、变速、裁剪和非25fps素材仍需编码；720p底片的主观画质待现场确认。

## 验证与限制

`tests/test_streaming.py`使用真实小MP4、替身模型和Qt软件消费时钟验证逐句发布、播放、背压、迟到结果、故障和静音收尾绕过推理。新增tests/test_live_stream.py覆盖渐进读取与可控欠载；尚未验证真实GPU/线上TTS性能、嘴型质量和硬件音频时钟；原有真实整条短句证据不代表本轮逐句链路已完成目标机验收。


## 流式与动作完整性修正（2026-10-17）

真实客户端支持start_stream时，先prepare_performance冻结素材与实际音频，再写完整动作底片和仅发声区间输入；POST options.stream=true后立即yield流描述，不等成品。发布lip_job、首尾口型帧号和render_complete=false；后续句段提交完毕后按序等待API成功，再yield render_complete事件。临时目录保留到任务渲染结束；生成器被关闭或取消时取消API任务。video引用此时是静音原动作底片，不能当作最终口型成品。真实运行启用minimize_tail；短台词只加速语音结束后的底片尾段，口型输入和语音仍保持原速。

完整MP4兼容路径不再写死关闭GFPGAN，options.gfpgan读取lips.gfpgan，缺失该属性的旧替身按false兼容；fMP4路径由LocalLipSync使用同一任务冻结值。增强只处理口型区间，原素材无声收尾仍直接复用。

## 云端TTS句间流水线（2026-10-17）

非直通路径的动作底片不再使用`max_height=720`和`ultrafast/crf23`二次压缩，改为沿用当前代理分辨率并使用`veryfast/crf20`；避免720×1280竖屏底片被压成405×720。口型输入`stable_lip_source`本身使用代理全分辨率。

`stream_performance`不再在每句`yield`后立即调用`wait_stream`。每句完成TTS、底片/发声区间编码并`start_stream`取得job_id后，立即继续准备下一句；云端TTS和本地MuseTalk因此可以重叠。全部句段发布后，再按提交顺序调用`wait_stream`并`yield render_complete`，保证完成事件顺序与发布顺序一致。

每句输入目录由`mkdtemp`创建，保留到该任务终态后再删除；任务提交前异常立即清理。生成器关闭、取消或任一等待失败时，`finally`统一`cancel_stream`并清理所有未完成任务的目录。等待仍使用`cancelled`回调、300秒上限和逐句`lipsync.wait`日志。

流水线只改变提交顺序，不改变消费背压：Service按`scheduler.render_ahead`（默认3）限制未消费句，MuseTalk单worker串行时队列深度有界。兼容路径（客户端无`start_stream`）仍逐句完整生成。

## 整条语音预合成（2026-10-18）

新增`prepare_speech(request, snapshot, tts, store, cancelled, report)`：按句并发调用TTS（仅当`tts.parallel=True`，最多2路），返回按句序排列的`(音频对象, 样本数)`；音频对象写入在调用线程串行完成，避免并发创建同一内容对象时的目录竞争。该函数不依赖姿态和编排，供Service在当前回复仍渲染时为下一条回复预合成语音。

`stream_performance`新增可选`prepared_audio`：长度必须与`request.segments`一致，存在时不再调用TTS，直接按句序使用预合成音频提交MuseTalk；音频输入仍先写成本句WAV，速度、底片、背压和完成顺序不变。预合成只减少等待，不改变每句帧数、音频时长或缓存key。

Service对本地单线程TTS仍不预合成整条回复，避免首句被后句TTS拖慢；没有`depends_on`的首条回复也保持原逐句路径。

## 逐句动作与近期片段（2026-10-17）

`stream_performance` 为每句分别调用plan，使用该句自己的`action`和`emotion`；首句从任务入口姿态开始，后续句以上一句时间线的实际结束姿态作为起点，并把已选有声主体追加到最近3个片段窗口和会话累计使用次数。非流式兼容分支同样按句维护起点、recent和usage。这样同一回复内不会再用首句的动作意图覆盖全部句段，也不会只依赖单次plan内的去重集合。

## 云端TTS并发预取（2026-10-17）

`MiMoTTS.parallel=True`时，`stream_performance`在开始处用两个线程并发合成前两句，并在处理第i句后提前提交第i+2句，保持最多约两句TTS在途。预取的音频先写入BlobStore，`prepare_performance`通过`precomputed`交给`PerformanceEngine`，不再重复请求或重复存储。TTS完成顺序可以不同，但底片编排、`start_stream`提交、句段发布和`wait_stream`仍严格按句序；TTS失败在轮到该句时抛出，未开始的预取在生成器关闭时取消，已在途请求等待自然结束。本地Qwen未声明parallel，保持顺序合成。

## 逐句时长贴合（2026-10-18）

`prepare_performance`、`render_performance`、`stream_performance`新增可选`fit_speed_max`（默认1.3），由Service从任务快照或`choreography.fit_speed_max`传入。逐句路径固定使用`minimize_tail=True`，短语音优先匹配时长接近的素材；语音范围内的口型保持原速，只把语音结束后的底片尾段加速。`stable_lip_source`对带尾段加速的时间线仍提交完整25fps代理，MuseTalk只按音频长度渲染语音范围内的帧，尾段由播放端底片本地加速。新增回归覆盖“3.68秒语音选4秒素材”“10秒素材尾部最多加速1.3倍”和“不同句长复用同一完整代理”。

## 尾段加速不再击穿prepare缓存（2026-10-18）

现场8个句段只使用3个素材，素材侧全量`prepare`缓存均已就绪（`lip_cache_state=ready`），但8个句段里只有1个命中，其余因尾段加速生成了新的逐句源文件，MuseTalk按内容SHA1重新执行提帧、关键点和VAE，单句多花12～26秒。

原因是旧判断要求`source_indices`（含`speech_end`之后的尾段加速帧）与完整`expected`序列相等。尾段跳过帧改变了列表，整段被判为非自然前缀，于是走`write_plan`逐句派生并重新编码。现改为只比较`frame_range`覆盖的语音帧前缀：语音范围内自然、素材从第0帧开始、`trim_start=0`、`lead_ticks`帧对齐且为25fps时，直接返回完整代理；尾段加速只影响平台底片，不参与缓存键。这样同一素材的不同句长共享同一份服务端`avatar.pkl`，同时保留“传整段视频、服务端只返回语音长度画面、剩余尾段本地加速”的既有行为。

## 视频组与加权评分（2026-10-19）

逐句生成的临时usage/recent计入时间线所有实际片段（含静音连接），后续句段传递同一评分快照；不把临时计划预约写成实际消费。底片仍按具体视频与版本取帧，组不持有媒体缓存。

依据：[视频组与评分调度](../../版本/v0.5/技术方案/视频组与评分调度.md)。验证见tests/test_video_groups.py及既有核心/流式回归；运行环境初始化及真实播放仍待执行。

## 原片音效叠加（2026-10-26）

原片音效：完整及fMP4路径在口型提交后调用attach_playback_audio生成独立playback_audio WAV；口型输入仍仅为TTS，缓存键和无声底片不变。流式混音失败走原有取消job及临时目录清理。

本轮专项与播放回归验证见业务/技术主文档；真实设备和目标机仍待验收。


## 多素材缓存复用

`cached_lip_parts`仅对多段自然25fps代理生成子段映射；校验trim_start、源帧自然推进和完整语音帧范围。实际编码累积帧数确定音频切点，不能用未对齐40ms的变速pts代替。stream_performance将整句48kHz PCM切为子WAV，各自提交原代理及speed，末子段模型输入仅补不足一帧零PCM；原始播放音频不变。lip_parts保存job及半开帧范围，lip_job保留首任务兼容标识。所有子任务成功后只发布一次句段完成；共享临时目录保留至所有子任务终态，异常/取消请求回收其余任务。非法自然映射回退既有派生路径，不冒充命中。完整MP4路径未改。

验证：test_live_stream的13秒真实小视频替身验证PCM逐字节重拼、合法速度、原代理路径、无派生文件和中途提交失败清理；真实MuseTalk三子任务未触发landmark准备。主观接缝和目标机实时性待验证。

补充验证：分段等待第二个job失败及生成器发布后关闭时，均取消其余未完成子任务并清理共享输入；先请求所有取消，再删除对应目录。

## 素材参数读取缓存（2026-11-01）

现场第一条回复从受理到出声约55秒，日志显示每句编排前都会逐个打开全部已启用素材读取实际帧数、帧率和时长。当时已启用素材212个，每句约4～5秒，两句就重复约9秒。新增`cached_probe`：以文件路径、修改时间（纳秒）和大小作为缓存键，命中时复用上次读取结果，文件被替换后自动重新读取；缓存上限1024条，超出后整体清空。该缓存只作用于准备阶段的参数核对，不改变素材版本、编排结果、口型输入或播放内容；文件缺失仍按原异常处理。真实目标机的素材规模与磁盘状态仍待验收。

