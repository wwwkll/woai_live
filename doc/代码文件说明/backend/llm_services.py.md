# llm_services.py - 管理语言模型服务、模型档案与直播审核场景绑定

代码路径：backend/llm_services.py。
适用业务版本：v1.2。协议：OpenAI Chat Completions 与 Anthropic Messages（Command Code 双协议）。
状态：已实现；真实 DeepSeek/OpenCode Go/Command Code 账号与目标机待验收。

## 职责与需求依据

实现 [v1.2 语言模型管理需求](../../版本/v1.2/业务需求/v1.2语言模型管理与场景分配需求.md)和[场景路由方案](../../版本/v1.2/技术方案/语言模型管理与场景路由.md)：多个服务地址与凭据、模型目录获取、档案存档、最小调用验证、直播决策与审核两套独立绑定，以及旧单一语言服务配置的无损迁移。

## 入口与输入输出

- `LLMServices.migrate_legacy`：启动时把旧 `service/llm` 迁移为一个服务、模型档案和两个场景绑定；已有服务时不覆盖用户配置。
- `discover`：用户显式触发，DeepSeek 用 `GET <root>/models`，OpenCode Go 用 `GET <root>/v1/models`，Command Code 用 `GET <root>/v1/models`；返回模型编号、名称、上下文/输出元数据、`supported_endpoints` 和推断出的调用协议。重复获取按编号更新，不覆盖用户别名；手工协议覆盖记录 `protocol_source=manual`，目录刷新不覆盖。
- `verify_model`：发送固定测试文本的最小请求，按模型协议选择 Chat Completions 或 Anthropic Messages，验证鉴权、正文输出与 JSON 解析；不发送业务剧情。
- `save_binding`：按场景校验服务启用、模型归属和验证状态；审核场景必须填写上下文容量与输出预留。
- `resolve`：按场景取服务、模型、密钥、参数、协议和绑定修订号；不回落其他场景。
- `create_router`：`/api/llm` 下的服务、目录、模型、验证、存档、删除保护和场景绑定接口。
- `ChatClient`：统一文本调用；DeepSeek 支持 thinking 字段，OpenCode Go 自动携带 `x-opencode-session` 与自有 User-Agent；Command Code 按 `protocol` 走 OpenAI Chat Completions 或 Anthropic Messages，Claude 模型只走 Messages。返回正文、结束原因和 `usage`，包含输入/输出/总 token、缓存命中 token、未命中 token 与命中率。
- `usage_dict`：把供应商用量整理为统一字段；兼容 DeepSeek 的 `prompt_cache_hit_tokens`/`prompt_cache_miss_tokens` 和 OpenAI 的 `prompt_tokens_details.cached_tokens`；字段缺失时返回空值，不猜测。
- `protocol_for_model`：优先读目录 `supported_endpoints`；同时支持两种端点时优先 Chat Completions，只支持 Messages 时走 Anthropic；手工档案缺元数据时仅 Claude 编号回退到 Anthropic，其他保持 OpenAI 兼容。
- `LiveDecisionModel`：把统一适配器接回直播决策，复用原消息组装、预算和结果校验。

## 处理流程与依赖

目录获取、验证和保存均为用户操作或任务接纳时触发，没有定时轮询。密钥由 `credentials.Vault` 本机保管，实体只存不透明引用；列表和编辑响应只返回 `has_key`。重复获取按 `service_id + provider_model_id` 更新元数据，本次未返回的模型只标记缺席，不删除档案或改绑定。

直播调用优先使用 `live_decision` 绑定，未绑定时回落到旧语言服务配置；策划、返修等既有调用仍走原配置。审核绑定被 `drama/review.py` 和 `drama/stage_review.py` 使用。

## 约束、异常与日志

鉴权失败、地址不存在、拒绝访问、无法处理、限流、超时、空目录和非法响应分别返回可公开错误码，不包含密钥、连接串或响应正文。在用服务/模型被场景引用时禁止停用或删除。模型能力未知时不猜上下文、输出或思考支持；审核场景缺少容量会阻止应用。Command Code 的模型协议必须来自目录声明或人工覆盖，不能把 Claude 发到 Chat Completions，也不能把 DeepSeek 专用字段透传给其他供应商。用量随调用结果返回，不写入业务表；阶段审核和提示词最后检查会把实际用量写入本地 JSONL 日志。

## 验证与限制

`tests/test_drama_v12.py` 覆盖旧配置迁移、手动模型、重复档案、场景绑定、在用保护和密钥不回显字段；`tests/test_llm_commandcode.py` 覆盖 Command Code 地址规范化、目录协议分流、OpenAI/Anthropic 请求体与响应解析、手工协议覆盖和错误码。前端语言模型页已做浏览器联调。真实 DeepSeek/OpenCode Go/Command Code 目录、真实推理、Go 业务流量适用性、Command Code 套餐权限、延迟与容量未验证。
