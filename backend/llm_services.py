"""语言模型服务档案、模型目录与直播/审核场景绑定。

仅保存凭据引用，密钥由本机凭据库保管；目录获取和能力验证都由用户显式动作触发，
没有定时轮询。DeepSeek 直连保留原有 Chat Completions 链路，OpenCode Go 使用
官方 Go 推理基址、独立目录路径和稳定会话标识；Command Code 按目录端点分流。
另支持任意 OpenAI 格式（/v1/chat/completions，Bearer 鉴权）和 Anthropic 格式
（/v1/messages，x-api-key 鉴权）的兼容网关来源。
"""
import json
import secrets
import time
from datetime import datetime, timedelta, timezone

import httpx

from .database import Entity, dump

TZ = timezone(timedelta(hours=8))
SERVICE_KIND = 'llm_service'
MODEL_KIND = 'llm_model'
BINDING_KIND = 'llm_scene_binding'
SCENES = ('live_decision', 'review', 'sound_prompt')
SCENE_LABELS = {'live_decision': '直播决策', 'review': '审核',
                'sound_prompt': '声音提示词'}
PROVIDERS = ('deepseek', 'opencode_go', 'commandcode', 'openai_compatible',
             'anthropic_compatible')
PROVIDER_LABELS = {'deepseek': 'DeepSeek 直连', 'opencode_go': 'OpenCode Go',
                   'commandcode': 'Command Code',
                   'openai_compatible': 'OpenAI 格式（兼容网关）',
                   'anthropic_compatible': 'Anthropic 格式（兼容网关）'}
PROTOCOL_OPENAI = 'openai_chat'
PROTOCOL_ANTHROPIC = 'anthropic_messages'
PROTOCOLS = (PROTOCOL_OPENAI, PROTOCOL_ANTHROPIC)
PROTOCOL_LABELS = {PROTOCOL_OPENAI: 'OpenAI Chat Completions',
                   PROTOCOL_ANTHROPIC: 'Anthropic Messages'}
DEFAULT_TIMEOUT = 120
MAX_RESPONSE_BYTES = 2 * 1024 ** 2
# 流式响应的保护改为按“有效内容字符”判断：正文与思考字符合计上限，
# 另限制事件条数和单条事件大小，避免网关重复回传累计内容时误判。
MAX_CONTENT_CHARS = 2 * 1024 ** 2
MAX_STREAM_EVENTS = 200000
MAX_EVENT_BYTES = 1024 ** 2
STREAM_PROGRESS_SECONDS = 20
GO_DISCOVERY_PATH = '/v1/models'
GO_CALL_PATH = '/openai/v1/chat/completions'
DEEPSEEK_CALL_PATH = '/chat/completions'
COMMANDCODE_DISCOVERY_PATH = '/v1/models'
COMMANDCODE_CHAT_PATH = '/v1/chat/completions'
COMMANDCODE_MESSAGES_PATH = '/v1/messages'
GENERIC_OPENAI_DISCOVERY_PATH = '/v1/models'
GENERIC_OPENAI_CALL_PATH = '/v1/chat/completions'
GENERIC_ANTHROPIC_DISCOVERY_PATH = '/v1/models'
GENERIC_ANTHROPIC_MESSAGES_PATH = '/v1/messages'


class LLMError(ValueError):
    """可公开的语言模型配置错误；不包含密钥、地址凭据或响应正文。"""

    def __init__(self, code, message, status=400, extra=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.extra = extra or {}


def now_iso():
    return datetime.now(TZ).isoformat(timespec='seconds')


def _text(value, limit=200):
    return str(value or '').strip()[:limit]


def _tokens(value, default=None):
    if value in (None, ''):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def service_root(provider, endpoint):
    """把用户填写的地址规范化为服务根，避免重复拼接版本段。"""
    base = _text(endpoint, 500).rstrip('/')
    if not base:
        raise LLMError('ENDPOINT_REQUIRED', '请填写服务地址')
    if not base.startswith(('http://', 'https://')):
        raise LLMError('ENDPOINT_INVALID', '服务地址必须以 http:// 或 https:// 开头')
    for suffix in ('/chat/completions', '/messages', '/models', '/openai/v1', '/v1'):
        if base.endswith(suffix):
            base = base[:-len(suffix)]
    if provider == 'opencode_go' and base.endswith('/inference'):
        base += '/go'
    if provider == 'commandcode' and base.rstrip('/') in (
            'https://api.commandcode.ai', 'http://api.commandcode.ai'):
        base = base.rstrip('/') + '/provider'
    return base.rstrip('/')


def paths(provider, endpoint):
    """返回目录获取与实际调用地址；各类来源的路径规则不同。"""
    root = service_root(provider, endpoint)
    if provider == 'opencode_go':
        return root, root + GO_DISCOVERY_PATH, root + GO_CALL_PATH
    if provider == 'commandcode':
        return root, root + COMMANDCODE_DISCOVERY_PATH, root + COMMANDCODE_CHAT_PATH
    if provider == 'openai_compatible':
        return (root, root + GENERIC_OPENAI_DISCOVERY_PATH,
                root + GENERIC_OPENAI_CALL_PATH)
    if provider == 'anthropic_compatible':
        return (root, root + GENERIC_ANTHROPIC_DISCOVERY_PATH,
                root + GENERIC_ANTHROPIC_MESSAGES_PATH)
    return root, root + '/models', root + DEEPSEEK_CALL_PATH


def call_url(provider, endpoint, protocol=PROTOCOL_OPENAI):
    """按来源与模型协议返回实际调用地址；Anthropic 格式始终走 Messages。"""
    if provider == 'anthropic_compatible':
        return service_root(provider, endpoint) + GENERIC_ANTHROPIC_MESSAGES_PATH
    if provider == 'commandcode' and protocol == PROTOCOL_ANTHROPIC:
        return service_root(provider, endpoint) + COMMANDCODE_MESSAGES_PATH
    return paths(provider, endpoint)[2]


def supported_endpoints(model_data):
    """读取目录声明的可用端点，统一为小写字符串列表。"""
    data = model_data or {}
    metadata = data.get('metadata') if isinstance(data.get('metadata'), dict) else {}
    value = metadata.get('supported_endpoints') or data.get('supported_endpoints')
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [str(item).strip().lower() for item in value if str(item).strip()]


def protocol_for_model(provider, model_data=None):
    """决定模型走 OpenAI Chat 还是 Anthropic Messages。

    优先使用目录的 supported_endpoints；手工档案缺元数据时，只有 Claude
    编号回退到 Anthropic，其余保持 OpenAI 兼容，不推断其他能力。
    """
    if provider == 'anthropic_compatible':
        return PROTOCOL_ANTHROPIC
    if provider != 'commandcode':
        return PROTOCOL_OPENAI
    data = model_data or {}
    explicit = data.get('protocol')
    if explicit in PROTOCOLS:
        return explicit
    endpoints = supported_endpoints(data)
    if endpoints:
        has_chat = any('/chat/completions' in item for item in endpoints)
        has_messages = any('/messages' in item for item in endpoints)
        if has_messages and not has_chat:
            return PROTOCOL_ANTHROPIC
        return PROTOCOL_OPENAI
    model_id = str(data.get('provider_model_id') or data.get('id') or '').lower()
    if model_id.startswith('claude'):
        return PROTOCOL_ANTHROPIC
    return PROTOCOL_OPENAI


def _headers(key, session_id=None, provider='deepseek', protocol=PROTOCOL_OPENAI):
    if provider == 'anthropic_compatible':
        # Anthropic 格式使用 x-api-key 鉴权并要求版本头；不再叠加 Bearer。
        headers = {'x-api-key': key or '', 'Accept': 'application/json',
                   'anthropic-version': '2023-06-01'}
        return headers
    headers = {'Authorization': 'Bearer ' + (key or ''), 'Accept': 'application/json'}
    if provider == 'opencode_go':
        headers['User-Agent'] = 'woai-live/1.2'
        headers['x-opencode-session'] = session_id or new_session_id()
    if provider == 'commandcode' and protocol == PROTOCOL_ANTHROPIC:
        headers['anthropic-version'] = '2023-06-01'
    return headers



def new_session_id():
    """平台生成的不透明会话标识，不含用户身份、剧情或密钥。"""
    return 'woai-' + secrets.token_hex(16)


def _error_code(status):
    if status == 401:
        return 'LLM_AUTH'
    if status == 403:
        return 'LLM_FORBIDDEN'
    if status == 404:
        return 'LLM_NOT_FOUND'
    if status == 422:
        return 'LLM_UNPROCESSABLE'
    if status == 429:
        return 'LLM_RATE_LIMIT'
    if 500 <= status < 600:
        return 'LLM_SERVER_ERROR'
    return 'LLM_HTTP_ERROR'


def _message(status):
    return {
        'LLM_AUTH': '鉴权失败，请检查密钥权限',
        'LLM_FORBIDDEN': '服务拒绝请求，请检查账号套餐、密钥权限、模型区域或内容策略',
        'LLM_NOT_FOUND': '服务不支持该目录或调用地址',
        'LLM_UNPROCESSABLE': '服务无法处理该请求，请检查模型能力或请求参数',
        'LLM_RATE_LIMIT': '服务限流，请稍后重试',
        'LLM_SERVER_ERROR': '模型服务暂时不可用，请稍后重试',
    }.get(_error_code(status), '服务返回 HTTP %d' % status)


def discover_models(provider, endpoint, key):
    """显式获取目录；返回服务端模型编号与可用元数据，不推断上下文大小。"""
    root, discover_url, _ = paths(provider, endpoint)
    try:
        with httpx.Client(timeout=httpx.Timeout(20, connect=5)) as client:
            response = client.get(discover_url, headers=_headers(key, provider=provider))
    except httpx.TimeoutException:
        raise LLMError('LLM_TIMEOUT', '获取模型目录超时，未更改已有档案') from None
    except httpx.HTTPError:
        raise LLMError('LLM_NETWORK_ERROR', '无法连接模型目录，未更改已有档案') from None
    if response.status_code != 200:
        raise LLMError(_error_code(response.status_code),
                       _message(response.status_code) + '；未更改已有目录', 502)
    if len(response.content) > MAX_RESPONSE_BYTES:
        raise LLMError('LLM_RESPONSE_INVALID', '模型目录响应过大，未保存', 502)
    try:
        value = response.json()
    except ValueError:
        raise LLMError('LLM_RESPONSE_INVALID', '模型目录不是合法 JSON，未保存', 502) from None
    rows = value.get('data') if isinstance(value, dict) else None
    if rows is None and isinstance(value, dict):
        rows = value.get('models')
    if not isinstance(rows, list):
        raise LLMError('LLM_RESPONSE_INVALID', '模型目录缺少模型列表，未保存', 502)
    models = []
    for item in rows:
        if isinstance(item, str):
            item = {'id': item}
        if not isinstance(item, dict):
            continue
        model_id = _text(item.get('id') or item.get('model'), 200)
        if not model_id:
            continue
        metadata = {key: item[key] for key in
                    ('owned_by', 'created', 'description', 'supported_endpoints',
                     'type', 'capabilities')
                    if item.get(key) not in (None, '')}
        models.append({
            'provider_model_id': model_id,
            'name': _text(item.get('name') or item.get('display_name') or model_id, 200),
            'context_tokens': _tokens(item.get('context_tokens') or item.get('context_length')
                                      or item.get('max_context_tokens')),
            'max_output_tokens': _tokens(item.get('max_output_tokens')
                                         or item.get('max_tokens')),
            'metadata': metadata,
            'protocol': protocol_for_model(provider, {'provider_model_id': model_id,
                                                       'metadata': metadata}),
        })
    if not models:
        raise LLMError('LLM_EMPTY_CATALOG', '服务返回空模型列表；已保留原有档案')
    return {'endpoint': root, 'models': models, 'fetched_at': now_iso()}


def _chat_payload(protocol, model, system, user, max_tokens, temperature):
    """按协议组装请求；Anthropic 的 system 是顶层字段。"""
    if protocol == PROTOCOL_ANTHROPIC:
        return {
            'model': model, 'max_tokens': max_tokens, 'temperature': temperature,
            'system': system, 'messages': [{'role': 'user', 'content': user}],
        }
    return {
        'model': model,
        'messages': [{'role': 'system', 'content': system},
                     {'role': 'user', 'content': user}],
        'max_tokens': max_tokens, 'temperature': temperature,
    }


def _chat_content(value, protocol):
    """从 OpenAI 或 Anthropic 响应中取出文本正文和结束原因。"""
    if protocol == PROTOCOL_ANTHROPIC:
        blocks = value.get('content') if isinstance(value, dict) else None
        if not isinstance(blocks, list):
            raise ValueError('no content')
        parts = []
        for block in blocks:
            if isinstance(block, dict) and block.get('type', 'text') == 'text':
                text = block.get('text')
                if isinstance(text, str):
                    parts.append(text)
        content = ''.join(parts)
        if not content:
            raise ValueError('no content')
        return content, value.get('stop_reason')
    choice = value['choices'][0]
    content = choice['message']['content']
    if not isinstance(content, str):
        raise ValueError('no content')
    return content, choice.get('finish_reason')


def usage_dict(value):
    """把供应商返回的用量整理成统一字段；缺失时返回空值，不猜测。"""
    usage = value if isinstance(value, dict) else {}
    hit = usage.get('prompt_cache_hit_tokens')
    if hit is None:
        details = usage.get('prompt_tokens_details')
        if isinstance(details, dict):
            hit = details.get('cached_tokens')
    if hit is None:
        hit = usage.get('cache_read_input_tokens')
    try:
        hit = int(hit or 0)
        prompt = int(usage.get('prompt_tokens') or usage.get('input_tokens') or 0)
        miss = usage.get('prompt_cache_miss_tokens')
        miss = int(miss) if miss is not None else max(0, prompt - hit)
        completion = int(usage.get('completion_tokens') or usage.get('output_tokens') or 0)
        total = int(usage.get('total_tokens') or 0) or (prompt + completion)
    except (TypeError, ValueError):
        return {}
    return {'prompt_tokens': prompt, 'completion_tokens': completion,
            'total_tokens': total, 'cache_hit_tokens': hit,
            'cache_miss_tokens': miss,
            'cache_hit_rate': round(hit / prompt, 4) if prompt else 0.0}


def _stream_content_events(resp, protocol, progress=None):
    """读取流式响应，返回(正文, 结束原因, 用量原始值, 计数与诊断)。

    以 HTTP 读取超时作为空闲检测：持续有字节流动视为仍在运行；
    只有连接空闲、错误或流终止才算失败。网关若忽略 stream 参数而直接
    返回完整 JSON，也兼容解析。progress 在每个间隔回调一次累计进度，
    只含字符计数，不含输出正文，避免日志膨胀。
    保护阈值按正文与思考的有效字符总数、事件条数和单条事件大小判断；
    原始接收字节只用于诊断，不再作为中止依据。
    """
    parts, finish, usage = [], None, {}
    cached = None
    raw_bytes = 0
    events = 0
    max_event_bytes = 0
    text_chars = 0
    reasoning_chars = 0
    started = time.time()
    last_progress = started
    progress_started = False
    for line in resp.iter_lines():
        if not line:
            continue
        if not line.startswith('data:'):
            continue
        data = line[5:].strip()
        if data == '[DONE]':
            break
        try:
            value = json.loads(data)
        except ValueError:
            continue
        if not isinstance(value, dict):
            continue
        if protocol == PROTOCOL_ANTHROPIC:
            event_type = value.get('type')
            if event_type == 'message_start':
                message = value.get('message') or {}
                source_usage = message.get('usage') or {}
                usage = {**source_usage, 'prompt_tokens': source_usage.get('input_tokens')}
                cached = source_usage.get('cache_read_input_tokens')
            elif event_type == 'content_block_delta':
                delta = value.get('delta') or {}
                if delta.get('type') == 'thinking_delta':
                    reasoning_chars += len(str(delta.get('text') or ''))
                elif delta.get('type', 'text_delta') == 'text_delta':
                    text = delta.get('text')
                    if isinstance(text, str):
                        parts.append(text)
                        text_chars += len(text)
            elif event_type == 'message_delta':
                delta = value.get('delta') or {}
                finish = delta.get('stop_reason') or finish
                delta_usage = value.get('usage') or {}
                usage = {**usage, **delta_usage,
                         'completion_tokens': delta_usage.get('output_tokens')}
            elif event_type == 'error':
                raise ValueError('stream error event')
        else:
            choice = next(iter(value.get('choices') or [{}]), {})
            delta = choice.get('delta') or choice.get('message') or {}
            thinking = delta.get('reasoning_content')
            if isinstance(thinking, str):
                reasoning_chars += len(thinking)
            text = delta.get('content')
            if isinstance(text, str) and text:
                parts.append(text)
                text_chars += len(text)
            if choice.get('finish_reason'):
                finish = choice.get('finish_reason')
            stream_usage = value.get('usage')
            if isinstance(stream_usage, dict) and stream_usage:
                usage = {**usage, **stream_usage}
        if usage.get('cache_read_input_tokens') is not None and cached is None:
            cached = usage.get('cache_read_input_tokens')
        elif usage.get('prompt_tokens_details') and cached is None:
            cached = (usage.get('prompt_tokens_details') or {}).get('cached_tokens')
        events += 1
        line_bytes = len(line)
        raw_bytes += line_bytes
        max_event_bytes = max(max_event_bytes, line_bytes)
        content_chars = text_chars + reasoning_chars
        if (content_chars > MAX_CONTENT_CHARS or events > MAX_STREAM_EVENTS
                or line_bytes > MAX_EVENT_BYTES):
            raise ValueError(
                'stream too large: content_chars=%d events=%d raw_bytes=%d '
                'max_event_bytes=%d' % (content_chars, events, raw_bytes,
                                        max_event_bytes))
        if progress is not None:
            current = time.time()
            # 首个内容字节立即回报一次（供调用方作缓存预热完成的触发信号），
            # 之后每 2 分钟回报一次累计进度。
            if text_chars or reasoning_chars:
                if not progress_started:
                    progress_started = True
                    last_progress = current
                    progress({'elapsed_seconds': int(current - started),
                              'text_chars': text_chars, 'reasoning_chars': reasoning_chars})
                elif current - last_progress >= STREAM_PROGRESS_SECONDS:
                    last_progress = current
                    progress({'elapsed_seconds': int(current - started),
                              'text_chars': text_chars, 'reasoning_chars': reasoning_chars})
    if progress is not None:
        progress({'elapsed_seconds': int(time.time() - started), 'final': True,
                  'text_chars': text_chars, 'reasoning_chars': reasoning_chars})
    if cached is not None:
        usage = {**usage, 'prompt_tokens_details': {'cached_tokens': cached}}
    return (''.join(parts), finish, usage,
            {'text_chars': text_chars, 'reasoning_chars': reasoning_chars,
             'events': events, 'raw_bytes': raw_bytes,
             'max_event_bytes': max_event_bytes})


def probe_chat(provider, endpoint, model, key, timeout=DEFAULT_TIMEOUT, session_id=None,
               max_tokens=768, protocol=None):
    """最小真实请求验证；只发送固定测试文本，不发送剧情或项目资料。

    输出配额取 768 而非 32：思考型模型（如 GLM-5.3 Flash）会先把配额烧在
    reasoning 段，32 会随机得到空正文；配额足以容纳思考与最终 JSON。
    """
    protocol = protocol or protocol_for_model(provider, {'provider_model_id': model})
    url = call_url(provider, endpoint, protocol)
    payload = _chat_payload(protocol, model, '只输出JSON：{"ok":true}',
                            '请返回 {"ok":true}', max_tokens, 0)
    if provider == 'deepseek':
        payload['thinking'] = {'type': 'disabled'}
        payload['response_format'] = {'type': 'json_object'}
    try:
        with httpx.Client(timeout=httpx.Timeout(timeout, connect=5)) as client:
            response = client.post(url, json=payload,
                                   headers=_headers(key, session_id, provider, protocol))
    except httpx.TimeoutException:
        raise LLMError('LLM_TIMEOUT', '验证请求超时，未修改场景绑定', 504) from None
    except httpx.HTTPError:
        raise LLMError('LLM_NETWORK_ERROR', '验证请求无法连接，未修改场景绑定', 502) from None
    if response.status_code != 200:
        raise LLMError(_error_code(response.status_code),
                       _message(response.status_code) + '；未修改场景绑定', 502)
    if len(response.content) > MAX_RESPONSE_BYTES:
        raise LLMError('LLM_RESPONSE_INVALID', '验证响应过大', 502)
    try:
        value = response.json()
        content, _ = _chat_content(value, protocol)
        start, end = content.find('{'), content.rfind('}')
        if start < 0 or end <= start:
            raise ValueError('no json')
        json.loads(content[start:end + 1])
    except (ValueError, KeyError, IndexError, TypeError):
        raise LLMError('LLM_RESPONSE_INVALID', '验证请求未返回可解析的 JSON 正文', 502) from None
    return {'ok': True, 'summary': '鉴权、正文输出与 JSON 解析通过', 'checked_at': now_iso()}


class LiveDecisionModel:
    """把统一文本适配器接到直播决策；保持原有消息、预算和结果校验。"""

    def __init__(self, client, provider, model_name):
        self.client = client
        self.provider = provider
        self.model_name = model_name

    def decide(self, text, snapshot, memory, playing=None):
        from .adapters import decision_messages, parse_model_json, validate_decision
        messages = decision_messages(text, snapshot, memory, playing)
        result = self.client.chat(messages[0]['content'], messages[1]['content'],
                                  temperature=0.2)
        actions = snapshot.get('actions', [])
        return validate_decision(parse_model_json(result['content']),
                                 actions if snapshot.get('action_catalog_version') == 2 else None,
                                 chains=snapshot.get('video_chains', []))


class ChatClient:
    """统一文本调用；供应商差异只在请求头、地址和协议内处理。"""

    def __init__(self, provider, endpoint, model, key, *, timeout=120, max_tokens=4096,
                 thinking=None, session_id=None, protocol=None):
        self.provider = provider
        self.endpoint = endpoint
        self.model = model
        self.key = key
        self.timeout = timeout
        self.max_tokens = max_tokens
        self.thinking = thinking
        self.session_id = session_id or new_session_id()
        self.protocol = protocol or protocol_for_model(
            provider, {'provider_model_id': model})

    def chat(self, system, user, *, temperature=0.2, response_format=True,
             stream=False, progress=None, http_client=None):
        url = call_url(self.provider, self.endpoint, self.protocol)
        payload = _chat_payload(self.protocol, self.model, system, user,
                                self.max_tokens, temperature)
        if response_format and self.provider == 'deepseek':
            payload['response_format'] = {'type': 'json_object'}
        if self.provider == 'deepseek' and self.thinking is not None:
            payload['thinking'] = {'type': 'enabled' if self.thinking else 'disabled'}
        if stream:
            payload['stream'] = True
            if self.protocol == PROTOCOL_OPENAI:
                payload['stream_options'] = {'include_usage': True}
        headers = _headers(self.key, self.session_id, self.provider, self.protocol)
        try:
            if stream:
                # 流式：无总时限；read 超时仅作为空闲检测，持续出字视为仍在运行。
                # http_client 由调用方共享复用（连接级缓存亲和实验），调用方负责关闭。
                client = http_client
                owned = client is None
                if owned:
                    client = httpx.Client(timeout=httpx.Timeout(self.timeout, connect=5))
                result = None
                try:
                    with client.stream('POST', url, json=payload, headers=headers) as resp:
                        if resp.status_code != 200:
                            resp.read()
                            raise LLMError(_error_code(resp.status_code),
                                           _message(resp.status_code), 502)
                        content, finish_reason, stream_usage, stream_stats = \
                            _stream_content_events(resp, self.protocol, progress=progress)
                        if not content:
                            usage_stats = usage_dict(stream_usage)
                            raise LLMError(
                                'LLM_RESPONSE_INVALID',
                                '模型流式响应缺少文本正文（结束原因：%s；思考 %s 字符、正文 %s 字符；'
                                '输出 %s token、输入 %s token、命中 %s token）'
                                % (str(finish_reason) if finish_reason else '未给出，流已结束',
                                   stream_stats['reasoning_chars'], stream_stats['text_chars'],
                                   usage_stats.get('completion_tokens') if usage_stats else '-',
                                   usage_stats.get('prompt_tokens') if usage_stats else '-',
                                   usage_stats.get('cache_hit_tokens') if usage_stats else '-'),
                                502)
                        if len(content.encode('utf-8')) > MAX_RESPONSE_BYTES:
                            raise LLMError('LLM_RESPONSE_INVALID', '模型响应过大', 502)
                        result = {'content': content, 'finish_reason': finish_reason,
                                  'model': self.model, 'session_id': self.session_id,
                                  'protocol': self.protocol,
                                  'usage': usage_dict(stream_usage)}
                finally:
                    if owned:
                        client.close()
                return result
            with httpx.Client(timeout=httpx.Timeout(self.timeout, connect=5)) as client:
                response = client.post(url, json=payload, headers=headers)
        except LLMError:
            raise
        except httpx.TimeoutException:
            raise LLMError('LLM_TIMEOUT', '模型请求超时', 504) from None
        except httpx.HTTPError:
            raise LLMError('LLM_NETWORK_ERROR', '模型请求无法连接', 502) from None
        if response.status_code != 200:
            raise LLMError(_error_code(response.status_code),
                           _message(response.status_code), 502)
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise LLMError('LLM_RESPONSE_INVALID', '模型响应过大', 502)
        try:
            value = response.json()
            content, finish_reason = _chat_content(value, self.protocol)
        except (ValueError, KeyError, IndexError, TypeError):
            raise LLMError('LLM_RESPONSE_INVALID', '模型响应缺少文本正文', 502) from None
        return {'content': content, 'finish_reason': finish_reason,
                'model': self.model, 'session_id': self.session_id,
                'protocol': self.protocol,
                'usage': usage_dict(value.get('usage') if isinstance(value, dict) else {})}


def _service_row(db, service_id):
    row = db.get(Entity, service_id)
    if row is None or row.kind != SERVICE_KIND or row.status == 'deleted':
        raise LLMError('NOT_FOUND', '语言模型服务不存在', 404)
    return row


def _model_row(db, model_id):
    row = db.get(Entity, model_id)
    if row is None or row.kind != MODEL_KIND or row.status == 'deleted':
        raise LLMError('NOT_FOUND', '模型档案不存在', 404)
    return row


def _binding(db, scene):
    row = db.get(Entity, 'scene-' + scene)
    return row if row is not None and row.kind == BINDING_KIND else None


class LLMServices:
    def __init__(self, service):
        self.service = service
        self.db = service.db

    # ------------------------------------------------------------ 迁移
    def migrate_legacy(self, db):
        """把旧单一语言服务迁移为一个 DeepSeek 服务、模型档案与两场景绑定。

        幂等：已有服务或绑定时不覆盖用户新配置。旧凭据只复制引用，不复制明文。
        """
        if self.db.list(db, SERVICE_KIND):
            return {'migrated': False, 'reason': 'already'}
        legacy = db.get(Entity, 'llm')
        if legacy is None:
            return {'migrated': False, 'reason': 'no_legacy'}
        info = legacy.data or {}
        provider = 'deepseek' if info.get('provider') == 'deepseek' else 'mock'
        endpoint = info.get('endpoint') or ''
        model_name = info.get('model') or ''
        service_row = self.db.add(db, SERVICE_KIND, {
            'name': '原语言模型配置', 'provider': provider, 'endpoint': endpoint,
            'key_ref': info.get('key_ref'), 'enabled': bool(endpoint),
            'revision': 1, 'last_discovery': None, 'migrated_from': 'service/llm',
            'created_at': now_iso(),
        }, 'active' if endpoint else 'disabled', id='llm-service-legacy')
        model_row = None
        if model_name:
            model_row = self.db.add(db, MODEL_KIND, {
                'service_id': service_row.id, 'provider_model_id': model_name,
                'name': model_name, 'archived': True, 'source': 'migrated',
                'context_tokens': None, 'max_output_tokens': None,
                'verified': False, 'verification': None,
                'last_seen_at': now_iso(), 'missing': False,
            }, 'active', parent=service_row.id, id='llm-model-legacy')
        for scene in SCENES:
            self.db.add(db, BINDING_KIND, {
                'scene': scene, 'service_id': service_row.id,
                'model_id': model_row.id if model_row else '',
                'params': {'timeout_seconds': DEFAULT_TIMEOUT,
                           'max_output_tokens': 4096 if scene == 'live_decision' else 32768,
                           'thinking': False, 'context_tokens': None},
                'revision': 1, 'updated_at': now_iso(),
                'migrated': True,
            }, 'active', parent=service_row.id, id='scene-' + scene)
        return {'migrated': True, 'service_id': service_row.id,
                'model_id': model_row.id if model_row else ''}

    # ------------------------------------------------------------ 服务
    def public_service(self, row, db=None):
        data = dump(row)
        data['has_key'] = bool(data.pop('key_ref', None))
        data['provider_label'] = PROVIDER_LABELS.get(data.get('provider'), data.get('provider'))
        if db is not None:
            models = self.models_of(db, row.id)
            data['model_count'] = len(models)
            data['archived_count'] = len([m for m in models if m.get('archived')])
        return data

    def models_of(self, db, service_id):
        rows = [row for row in self.db.list(db, MODEL_KIND, service_id)
                if row.status != 'deleted']
        rows.sort(key=lambda row: (row.data.get('name') or '', row.id))
        return [dump(row) for row in rows]

    def list_services(self, db):
        return [self.public_service(row, db) for row in self.db.list(db, SERVICE_KIND)
                if row.status != 'deleted']

    def create_service(self, db, payload):
        name = _text(payload.get('name'), 60)
        provider = payload.get('provider') or 'deepseek'
        if not name:
            raise LLMError('INVALID_ARGUMENT', '请填写服务名称')
        if provider not in PROVIDERS and not (provider == 'mock' and self.service.simulation):
            raise LLMError('INVALID_ARGUMENT',
                           '仅支持 DeepSeek 直连、OpenCode Go、Command Code 以及 OpenAI/Anthropic 格式来源')
        root = service_root(provider, payload.get('endpoint'))
        key_ref = None
        if payload.get('api_key'):
            key_ref = self.service.vault.put(str(payload['api_key']))
        row = self.db.add(db, SERVICE_KIND, {
            'name': name, 'provider': provider, 'endpoint': root, 'key_ref': key_ref,
            'enabled': True, 'revision': 1, 'last_discovery': None,
            'created_at': now_iso(),
        })
        return self.public_service(row, db)

    def update_service(self, db, service_id, payload):
        row = _service_row(db, service_id)
        data = {**row.data}
        if 'name' in payload:
            name = _text(payload.get('name'), 60)
            if not name:
                raise LLMError('INVALID_ARGUMENT', '服务名称不能为空')
            data['name'] = name
        provider = data.get('provider')
        if 'provider' in payload and payload['provider'] != provider:
            raise LLMError('INVALID_ARGUMENT', '不能直接修改已建档服务的供应商类型')
        if 'endpoint' in payload:
            data['endpoint'] = service_root(provider, payload.get('endpoint'))
        if payload.get('clear_key'):
            data['key_ref'] = None
        elif payload.get('api_key'):
            data['key_ref'] = self.service.vault.put(str(payload['api_key']))
        if 'enabled' in payload:
            enabled = bool(payload['enabled'])
            if not enabled:
                self._assert_unbound(db, service_id=service_id)
            data['enabled'] = enabled
        data['revision'] = int(data.get('revision') or 1) + 1
        self.db.change(row, data, 'active' if data.get('enabled') else 'disabled')
        return self.public_service(row, db)

    def delete_service(self, db, service_id):
        row = _service_row(db, service_id)
        self._assert_unbound(db, service_id=service_id)
        for model in self.db.list(db, MODEL_KIND, service_id):
            self.db.change(model, {**model.data}, 'deleted')
        self.db.change(row, {**row.data, 'deleted_at': now_iso()}, 'deleted')
        return {'id': service_id, 'deleted': True}

    def _assert_unbound(self, db, service_id=None, model_id=None):
        for scene in SCENES:
            binding = _binding(db, scene)
            if binding is None:
                continue
            if service_id and binding.data.get('service_id') == service_id:
                raise LLMError('BINDING_IN_USE',
                               '该服务正被“%s”场景使用，请先更换绑定' % SCENE_LABELS[scene], 409)
            if model_id and binding.data.get('model_id') == model_id:
                raise LLMError('BINDING_IN_USE',
                               '该模型正被“%s”场景使用，请先更换绑定' % SCENE_LABELS[scene], 409)

    # ------------------------------------------------------------ 目录
    def discover(self, db, service_id, api_key=None):
        row = _service_row(db, service_id)
        key = str(api_key) if api_key else self._key(row)
        if not key:
            raise LLMError('LLM_KEY_REQUIRED', '请先填写密钥再获取模型目录')
        result = discover_models(row.data.get('provider'), row.data.get('endpoint'), key)
        existing = {item.data.get('provider_model_id'): item
                    for item in self.db.list(db, MODEL_KIND, service_id)
                    if item.status != 'deleted'}
        seen = []
        added = updated = 0
        fetched_at = result['fetched_at']
        for item in result['models']:
            seen.append(item['provider_model_id'])
            current = existing.get(item['provider_model_id'])
            if current is None:
                self.db.add(db, MODEL_KIND, {
                    'service_id': service_id,
                    'provider_model_id': item['provider_model_id'],
                    'name': item['name'], 'catalog_name': item['name'],
                    'archived': False, 'source': 'discovered',
                    'context_tokens': item.get('context_tokens'),
                    'max_output_tokens': item.get('max_output_tokens'),
                    'metadata': item.get('metadata') or {},
                    'protocol': item.get('protocol') or PROTOCOL_OPENAI,
                    'protocol_source': 'catalog',
                    'verified': False, 'verification': None,
                    'last_seen_at': fetched_at, 'missing': False,
                }, 'active', parent=service_id)
                added += 1
            else:
                data = {**current.data}
                # 不覆盖用户别名；目录名称单独记录，供识别官方改名。
                for key_name in ('catalog_name', 'context_tokens', 'max_output_tokens',
                                 'metadata'):
                    if item.get(key_name) not in (None, '', {}):
                        data[key_name] = item[key_name]
                if data.get('protocol_source') != 'manual':
                    data['protocol'] = item.get('protocol') or PROTOCOL_OPENAI
                    data['protocol_source'] = 'catalog'
                if not data.get('name'):
                    data['name'] = item['name']
                data.update({'last_seen_at': fetched_at, 'missing': False})
                self.db.change(current, data, 'active')
                updated += 1
        for provider_model_id, current in existing.items():
            if provider_model_id not in seen and not current.data.get('missing'):
                self.db.change(current, {**current.data, 'missing': True, 'missing_at': fetched_at},
                               current.status)
        data = {**row.data, 'last_discovery': {
            'at': fetched_at, 'count': len(seen), 'added': added, 'updated': updated,
            'missing': sorted(set(existing) - set(seen))}}
        self.db.change(row, data, 'active' if row.data.get('enabled') else 'disabled')
        return {'service_id': service_id, 'fetched_at': fetched_at,
                'added': added, 'updated': updated,
                'missing': sorted(set(existing) - set(seen)),
                'models': self.models_of(db, service_id)}

    def archive_model(self, db, model_id, archived=True):
        row = _model_row(db, model_id)
        if archived:
            self._assert_unbound(db, model_id=model_id)
        data = {**row.data, 'archived': bool(archived)}
        if archived:
            data['archived_at'] = now_iso()
        else:
            data.pop('archived_at', None)
        self.db.change(row, data, 'active')
        return dump(row)

    def delete_model(self, db, model_id):
        row = _model_row(db, model_id)
        self._assert_unbound(db, model_id=model_id)
        self.db.change(row, {**row.data, 'deleted_at': now_iso()}, 'deleted')
        return {'id': model_id, 'deleted': True}

    def update_model(self, db, model_id, payload):
        row = _model_row(db, model_id)
        data = {**row.data}
        if 'name' in payload:
            data['name'] = _text(payload.get('name'), 200) or data.get('provider_model_id')
        for key in ('context_tokens', 'max_output_tokens'):
            if key in payload:
                value = _tokens(payload.get(key))
                data[key] = value
        if 'protocol' in payload:
            service_row = _service_row(db, data.get('service_id'))
            protocol = str(payload.get('protocol') or '').strip()
            if protocol:
                if protocol not in PROTOCOLS:
                    raise LLMError('INVALID_ARGUMENT', '不支持的调用协议')
                data['protocol'] = protocol
                data['protocol_source'] = 'manual'
            else:
                data.pop('protocol', None)
                data['protocol'] = protocol_for_model(service_row.data.get('provider'), data)
                data['protocol_source'] = 'auto'
        if 'manual' in payload and payload['manual']:
            data['source'] = 'manual'
        self.db.change(row, data, 'active')
        return dump(row)

    def add_manual_model(self, db, service_id, payload):
        service_row = _service_row(db, service_id)
        model_id = _text(payload.get('provider_model_id') or payload.get('model'), 200)
        if not model_id:
            raise LLMError('INVALID_ARGUMENT', '请填写模型编号')
        protocol = str(payload.get('protocol') or '').strip()
        protocol_source = 'auto'
        if protocol:
            if protocol not in PROTOCOLS:
                raise LLMError('INVALID_ARGUMENT', '不支持的调用协议')
            protocol_source = 'manual'
        else:
            protocol = protocol_for_model(service_row.data.get('provider'),
                                          {'provider_model_id': model_id})
        existing = next((row for row in self.db.list(db, MODEL_KIND, service_id)
                         if row.data.get('provider_model_id') == model_id
                         and row.status != 'deleted'), None)
        if existing is not None:
            raise LLMError('MODEL_EXISTS', '该模型已在当前服务档案中', 409)
        row = self.db.add(db, MODEL_KIND, {
            'service_id': service_row.id, 'provider_model_id': model_id,
            'name': _text(payload.get('name'), 200) or model_id,
            'archived': bool(payload.get('archived', True)), 'source': 'manual',
            'context_tokens': _tokens(payload.get('context_tokens')),
            'max_output_tokens': _tokens(payload.get('max_output_tokens')),
            'protocol': protocol,
            'protocol_source': protocol_source,
            'verified': False, 'verification': None,
            'last_seen_at': now_iso(), 'missing': False,
        }, 'active', parent=service_row.id)
        return dump(row)

    def verify_model(self, db, model_id):
        """显式最小请求验证；成功后只更新该模型验证状态，不自动改场景绑定。"""
        row = _model_row(db, model_id)
        service_row = _service_row(db, row.data.get('service_id'))
        key = self._key(service_row)
        if not key:
            raise LLMError('LLM_KEY_REQUIRED', '服务没有可用密钥，无法验证')
        protocol = protocol_for_model(service_row.data.get('provider'), row.data)
        result = probe_chat(service_row.data.get('provider'),
                            service_row.data.get('endpoint'),
                            row.data.get('provider_model_id'), key,
                            session_id=new_session_id(), protocol=protocol)
        data = {**row.data, 'protocol': protocol, 'verified': True, 'verification': result,
                'verification_error': None}
        self.db.change(row, data, 'active')
        return dump(row)

    def _key(self, service_row):
        ref = service_row.data.get('key_ref')
        if not ref:
            return ''
        try:
            return self.service.vault.get(ref)
        except Exception:
            return ''

    # ------------------------------------------------------------ 场景绑定
    def list_bindings(self, db):
        result = []
        for scene in SCENES:
            row = _binding(db, scene)
            result.append(self.public_binding(db, row, scene))
        return result

    def public_binding(self, db, row, scene):
        data = dump(row) if row is not None else {'scene': scene, 'service_id': '', 'model_id': ''}
        data.setdefault('params', {})
        data['label'] = SCENE_LABELS[scene]
        service_row = db.get(Entity, data.get('service_id')) if data.get('service_id') else None
        model_row = db.get(Entity, data.get('model_id')) if data.get('model_id') else None
        data['service_name'] = service_row.data.get('name') if service_row is not None else '未绑定'
        data['provider'] = service_row.data.get('provider') if service_row is not None else None
        data['model_name'] = model_row.data.get('name') if model_row is not None else '未绑定'
        data['ready'] = bool(service_row is not None and service_row.data.get('enabled')
                             and model_row is not None and model_row.data.get('verified'))
        return data

    def save_binding(self, db, scene, payload):
        if scene not in SCENES:
            raise LLMError('INVALID_ARGUMENT', '只支持直播决策和审核两个场景')
        service_row = _service_row(db, payload.get('service_id'))
        model_row = _model_row(db, payload.get('model_id'))
        if not service_row.data.get('enabled'):
            raise LLMError('SERVICE_DISABLED', '该服务未启用')
        if model_row.data.get('service_id') != service_row.id:
            raise LLMError('INVALID_ARGUMENT', '模型不属于所选服务')
        if not model_row.data.get('verified'):
            # 保存即自动验证：先对该模型发起一次最小真实请求，成功后标记已验证再应用。
            self.verify_model(db, model_row.id)
        params = self._params(scene, payload.get('params') or {}, model_row.data)
        data = {
            'scene': scene, 'service_id': service_row.id, 'model_id': model_row.id,
            'params': params, 'revision': 1, 'updated_at': now_iso(),
        }
        row = _binding(db, scene)
        if row is None:
            row = self.db.add(db, BINDING_KIND, data, 'active', parent=service_row.id,
                              id='scene-' + scene)
        else:
            data['revision'] = int(row.data.get('revision') or 1) + 1
            self.db.change(row, data, 'active')
        return self.public_binding(db, row, scene)

    def _params(self, scene, raw, model_data):
        context = _tokens(raw.get('context_tokens') or model_data.get('context_tokens'))
        # 输出预留全局跟随模型档案；场景值仅作为档案缺失时的兜底，不覆盖全局配置。
        output = _tokens(model_data.get('max_output_tokens') or raw.get('max_output_tokens'))
        timeout = _tokens(raw.get('timeout_seconds'), DEFAULT_TIMEOUT)
        if scene == 'review':
            if not context:
                raise LLMError('CAPACITY_REQUIRED',
                               '请补充所选模型的上下文容量，再应用到审核场景')
            if not output:
                raise LLMError('CAPACITY_REQUIRED',
                               '请先在模型档案里填写该模型的最大输出，再应用到审核场景')
            if output >= context:
                raise LLMError('INVALID_ARGUMENT', '输出预留必须小于上下文容量')
        if not 10 <= timeout <= 1800:
            raise LLMError('INVALID_ARGUMENT', '超时时间必须在 10～1800 秒之间')
        return {
            'timeout_seconds': timeout,
            'max_output_tokens': output or 4096,
            'thinking': bool(raw.get('thinking', False)),
            'context_tokens': context,
        }

    # ------------------------------------------------------------ 解析
    def resolve(self, db, scene):
        """读取场景绑定并返回可调用配置；不修改、不回落其他场景。"""
        row = _binding(db, scene)
        if row is None:
            return None
        service_row = db.get(Entity, row.data.get('service_id'))
        model_row = db.get(Entity, row.data.get('model_id'))
        if (service_row is None or service_row.status == 'deleted'
                or not service_row.data.get('enabled')):
            return None
        if model_row is None or model_row.status == 'deleted':
            return None
        key = self._key(service_row)
        if not key:
            return None
        params = dict(row.data.get('params') or {})
        return {
            'scene': scene, 'binding_id': row.id,
            'binding_revision': row.data.get('revision'),
            'service_id': service_row.id,
            'service_name': service_row.data.get('name'),
            'provider': service_row.data.get('provider'),
            'endpoint': service_row.data.get('endpoint'),
            'model_id': model_row.id,
            'model': model_row.data.get('provider_model_id'),
            'model_name': model_row.data.get('name'),
            'protocol': protocol_for_model(service_row.data.get('provider'), model_row.data),
            'key': key, 'key_ref': service_row.data.get('key_ref'),
            'params': params,
            'verified': bool(model_row.data.get('verified')),
        }

    def client_for(self, resolved, session_id=None):
        params = resolved.get('params') or {}
        return ChatClient(resolved['provider'], resolved['endpoint'], resolved['model'],
                          resolved['key'],
                          timeout=int(params.get('timeout_seconds') or DEFAULT_TIMEOUT),
                          max_tokens=int(params.get('max_output_tokens') or 4096),
                          thinking=params.get('thinking'), session_id=session_id,
                          protocol=resolved.get('protocol'))


def create_router(service):
    from fastapi import APIRouter
    from fastapi.responses import JSONResponse

    api = APIRouter(prefix='/api/llm')
    llm = LLMServices(service)

    def run(fn):
        try:
            with service.db.transaction() as db:
                return {'ok': True, 'data': fn(db)}
        except LLMError as exc:
            return JSONResponse(status_code=exc.status, content={
                'detail': exc.message, 'code': exc.code, **exc.extra})
        except ValueError as exc:
            return JSONResponse(status_code=400, content={'detail': str(exc),
                                                          'code': 'INVALID_ARGUMENT'})

    @api.get('/services')
    def list_services():
        return run(lambda db: {'services': llm.list_services(db),
                               'bindings': llm.list_bindings(db)})

    @api.post('/services')
    def create_service(payload: dict):
        return run(lambda db: llm.create_service(db, payload))

    @api.put('/services/{service_id}')
    def update_service(service_id: str, payload: dict):
        return run(lambda db: llm.update_service(db, service_id, payload))

    @api.delete('/services/{service_id}')
    def delete_service(service_id: str):
        return run(lambda db: llm.delete_service(db, service_id))

    @api.post('/services/{service_id}/discover')
    def discover(service_id: str, payload: dict | None = None):
        return run(lambda db: llm.discover(db, service_id, (payload or {}).get('api_key')))

    @api.get('/services/{service_id}/models')
    def list_models(service_id: str):
        return run(lambda db: llm.models_of(db, service_id))

    @api.post('/services/{service_id}/models')
    def add_model(service_id: str, payload: dict):
        return run(lambda db: llm.add_manual_model(db, service_id, payload))

    @api.put('/models/{model_id}')
    def update_model(model_id: str, payload: dict):
        return run(lambda db: llm.update_model(db, model_id, payload))

    @api.post('/models/{model_id}/archive')
    def archive_model(model_id: str, payload: dict | None = None):
        return run(lambda db: llm.archive_model(db, model_id,
                                                bool((payload or {}).get('archived', True))))

    @api.post('/models/{model_id}/verify')
    def verify_model(model_id: str):
        return run(lambda db: llm.verify_model(db, model_id))

    @api.delete('/models/{model_id}')
    def delete_model(model_id: str):
        return run(lambda db: llm.delete_model(db, model_id))

    @api.get('/bindings')
    def bindings():
        return run(lambda db: llm.list_bindings(db))

    @api.put('/bindings/{scene}')
    def save_binding(scene: str, payload: dict):
        return run(lambda db: llm.save_binding(db, scene, payload))

    return api
