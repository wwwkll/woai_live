# llm_services.py - 管理语言模型服务、模型档案与直播审核场景绑定

代码路径：backend/llm_services.py。
适用业务版本：v1.2。协议：OpenAI Chat Completions 与 Anthropic Messages；来源含 DeepSeek 直连、OpenCode Go、Command Code 及通用 OpenAI/Anthropic 格式。
状态：已实现；真实 DeepSeek/OpenCode Go/Command Code/通用网关账号与目标机待验收。

## 职责与需求依据

实现 [v1.2 语言模型管理需求](../../版本/v1.2/业务需求/v1.2语言模型管理与场景分配需求.md)和[场景路由方案](../../版本/v1.2/技术方案/语言模型管理与场景路由.md)：多个服务地址与凭据、模型目录获取、档案存档、最小调用验证、直播决策与审核两套独立绑定，以及旧单一语言服务配置的无损迁移。

## 2026-11-11 增量（服务端错误分类）

HTTP 5xx 从通用 `LLM_HTTP_ERROR` 细分为 `LLM_SERVER_ERROR`，与 `LLM_RATE_LIMIT`、`LLM_TIMEOUT`、`LLM_NETWORK_ERROR` 一起供审核重试判断；401、403、404、422 仍保持原错误码，不参与重试。其他调用、鉴权、目录和绑定行为不变。

## 入口与输入输出

- `LLMServices.migrate_legacy`：启动时把旧 `service/llm` 迁移为一个服务、模型档案和两个场景绑定；已有服务时不覆盖用户配置。
- `discover`：用户显式触发，DeepSeek 用 `GET <root>/models`，OpenCode Go 用 `GET <root>/v1/models`，Command Code 用 `GET <root>/v1/models`；返回模型编号、名称、上下文/输出元数据、`supported_endpoints` 和推断出的调用协议。重复获取按编号更新，不覆盖用户别名；手工协议覆盖记录 `protocol_source=manual`，目录刷新不覆盖。
- `verify_model`：发送固定测试文本的最小请求，按模型协议选择 Chat Completions 或 Anthropic Messages，验证鉴权、正文输出与 JSON 解析；输出配额 768（思考型模型如 GLM-5.3 Flash 会把 32 配额烧在 reasoning 段导致随机空正文），不发送业务剧情。
- `save_binding`：按场景校验服务启用和模型归属；模型未验证时自动执行一次最小调用验证，成功才标记并应用，失败按失败原因返回且绑定保持原状；输出预留全局跟随模型档案的 `max_output_tokens`，场景值仅作档案缺失时的兜底；审核场景必须填写上下文容量，且输出预留必须小于上下文容量。
- `resolve`：按场景取服务、模型、密钥、参数、协议和绑定修订号；不回落其他场景。
- `create_router`：`/api/llm` 下的服务、目录、模型、验证、存档、删除保护和场景绑定接口；模型删除为硬删除，被场景绑定的模型返回 409。
- `ChatClient`：统一文本调用；`chat(..., stream=False)` 默认非流式、`timeout` 为整体墙钟上限（直播决策继续使用）；`stream=True`（审核分段调用所用）按 SSE 双协议增量解析，没有整体墙钟时限，以 HTTP 读取超时充当空闲检测，持续出字视为仍在运行，只有空闲/错误才失败；`progress` 回调在首个内容/思考字节到达时立即回报一次（供审核派发作为缓存预热完成触发信号），之后每 20 秒一次累计字符计数（思考/正文分开），结束再回报一次 `final`，只含计数不含正文；本体正文超过 2MiB 仍拒绝；OpenAI 流式带 `stream_options.include_usage`，Anthropic 从 `message_start`/`message_delta` 聚合输入/输出与缓存读取用量，网关忽略 stream 参数整包返回时兼容解析。DeepSeek 支持 thinking 字段，OpenCode Go 自动携带 `x-opencode-session` 与自有 User-Agent；Command Code 按 `protocol` 走 OpenAI Chat Completions 或 Anthropic Messages，Claude 模型只走 Messages。通用 `openai_compatible` 固定走 `<root>/v1/chat/completions` 且使用 Bearer；通用 `anthropic_compatible` 固定走 `<root>/v1/messages`，鉴权头为 `x-api-key` 并带 `anthropic-version`，目录用 `<root>/v1/models`。返回正文、结束原因和 `usage`，包含输入/输出/总 token、缓存命中 token、未命中 token 与命中率。
- `usage_dict`：把供应商用量整理为统一字段；兼容 DeepSeek 的 `prompt_cache_hit_tokens`/`prompt_cache_miss_tokens`、OpenAI 的 `prompt_tokens_details.cached_tokens` 和 Anthropic 的 `input_tokens`/`output_tokens`/`cache_read_input_tokens`；字段缺失时返回空值，不猜测。
- `protocol_for_model`：优先读目录 `supported_endpoints`；同时支持两种端点时优先 Chat Completions，只支持 Messages 时走 Anthropic；手工档案缺元数据时仅 Claude 编号回退到 Anthropic，其他保持 OpenAI 兼容。
- `LiveDecisionModel`：把统一适配器接回直播决策，复用原消息组装、预算和结果校验。

## 处理流程与依赖

目录获取、验证和保存均为用户操作或任务接纳时触发，没有定时轮询。密钥由 `credentials.Vault` 本机保管，实体只存不透明引用；列表和编辑响应只返回 `has_key`。重复获取按 `service_id + provider_model_id` 更新元数据，本次未返回的模型只标记缺席，不删除档案或改绑定。

直播调用优先使用 `live_decision` 绑定，未绑定时回落到旧语言服务配置；策划、返修等既有调用仍走原配置。审核绑定被 `drama/review.py` 和 `drama/stage_review.py` 使用。

## 约束、异常与日志

鉴权失败、地址不存在、拒绝访问、无法处理、限流、超时、空目录和非法响应分别返回可公开错误码，不包含密钥、连接串或响应正文。在用服务/模型被场景引用时禁止停用或删除。模型能力未知时不猜上下文、输出或思考支持；审核场景缺少容量会阻止应用。Command Code 的模型协议必须来自目录声明或人工覆盖，不能把 Claude 发到 Chat Completions，也不能把 DeepSeek 专用字段透传给其他供应商。用量随调用结果返回，不写入业务表；阶段审核和提示词最后检查会把实际用量写入本地 JSONL 日志。

## 验证与限制

`tests/test_drama_v12.py` 覆盖旧配置迁移、手动模型、重复档案、场景绑定、在用保护和密钥不回显字段；`tests/test_llm_commandcode.py` 覆盖 Command Code 地址规范化、目录协议分流、OpenAI/Anthropic 请求体与响应解析、手工协议覆盖、通用 OpenAI/Anthropic 来源的地址/鉴权头/目录与调用路径、模型删除及在用阻止、场景绑定自动验证成功应用与失败阻止和错误码。前端语言模型页已做浏览器联调。真实 DeepSeek/OpenCode Go/Command Code 目录、真实推理、Go 业务流量适用性、Command Code 套餐权限、通用网关连通性、延迟与容量未验证。

## 2026-11-08 增量（流式响应保护改为有效内容计数）

原来流式读取按收到的原始 SSE 行字节累计，超过 2MB 就报 `stream too large`。网关若在事件里重复携带累计内容，正常审核也会被误杀。现在改为：

- 以正文与思考的有效字符总数判断（上限 2M 字符），原始字节只用于诊断；
- 单次流最多 200000 条事件，单条事件最多 1MB，防止异常重复回传撑爆内存；
- 超限错误的文案带 `content_chars`、`events`、`raw_bytes`、`max_event_bytes`，便于判断是内容真的过长还是网关重复回传；
- 非流式响应仍沿用原来的 2MB 字节上限。
