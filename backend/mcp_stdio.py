"""素材策划 MCP stdio 桥：把标准 MCP 工具调用转发到本机控制服务。

只读工具 skill、query_materials 和写入工具 write_materials 的业务实现位于 backend/mcp_api.py；
本文件仅负责 JSON-RPC 协议、工具描述和不监听端口的 stdio 传输。控制服务未运行时
返回 BACKEND_UNAVAILABLE，不缓存旧结果。

启动：python -m backend.mcp_stdio [--config 配置路径]
"""
import argparse
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import httpx

from .config import load


def _ensure_utf8_stdio():
    """把 stdio 固定成 UTF-8：MCP 协议按 UTF-8 传中文，不跟窗口代码页走。"""
    for stream_name in ('stdin', 'stdout'):
        stream = getattr(sys, stream_name, None)
        reconfigure = getattr(stream, 'reconfigure', None)
        if callable(reconfigure):
            try:
                reconfigure(encoding='utf-8')
            except Exception:
                pass

PROTOCOL_VERSION = '2024-11-05'

QUERY_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['action'],
    'properties': {
        'action': {'type': 'string', 'enum': ['scopes', 'context', 'list', 'detail', 'job', 'grep']},
        'resource': {'type': 'string', 'enum': ['batch', 'card', 'revision', 'group', 'asset', 'generation_job']},
        'avatar_id': {'type': 'string'},
        'scene_id': {'type': 'string'},
        'batch_id': {'type': 'string'},
        'card_id': {'type': 'string'},
        'prompt_id': {'type': 'string'},
        'include_all_scenes': {'type': 'boolean'},
        'ids': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 50},
        'id': {'type': 'string'},
        'q': {'type': 'string'},
        'keywords': {'type': ['string', 'array'], 'items': {'type': 'string'}, 'maxItems': 20},
        'mode': {'type': 'string', 'enum': ['all', 'any']},
        'regex': {'type': 'boolean'},
        'case_sensitive': {'type': 'boolean'},
        'context_lines': {'type': 'integer', 'minimum': 0, 'maximum': 3},
        'resources': {'type': 'array', 'items': {'type': 'string'}},
        'title_contains': {'type': 'string'},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 500},
        'offset': {'type': 'integer', 'minimum': 0},
        'status': {'type': 'string'},
        'type': {'type': 'string'},
        'purpose': {'type': 'string'},
        'emotion': {'type': 'string'},
        'category': {'type': 'string'},
        'filters': {'type': 'object'},
        'detail_options': {'type': 'object'},
        'job_id': {'type': 'string'},
        'page': {'type': 'integer', 'minimum': 1},
        'page_size': {'type': 'integer', 'minimum': 1, 'maximum': 50},
        'sort': {'type': 'string'},
    },
}

WRITE_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['action'],
    'properties': {
        'action': {'type': 'string', 'enum': [
            'create_batch', 'update_batch', 'save_cards', 'edit_prompt', 'add_prompt', 'delete_prompt',
            'set_state', 'check_prompt', 'check_prompts', 'generate']},
        'avatar_id': {'type': 'string'},
        'batch_id': {'type': 'string'},
        'card_id': {'type': 'string'},
        'prompt_id': {'type': 'string'},
        'expected_version': {'type': 'integer'},
        'expected_prompt_revision': {'type': 'integer'},
        'rules_token': {'type': 'string'},
        'idempotency_key': {'type': 'string'},
        'dry_run': {'type': 'boolean'},
        'operation': {'type': 'string', 'enum': ['replace_line', 'replace_text', 'insert_lines', 'delete_lines']},
        'line_no': {'type': 'integer'},
        'line_count': {'type': 'integer'},
        'expected_line': {'type': 'string'},
        'expected_anchor': {'type': 'string'},
        'expected_lines': {'type': 'array', 'items': {'type': 'string'}},
        'anchor_line': {'type': ['integer', 'null']},
        'position': {'type': 'string', 'enum': ['before', 'after']},
        'lines': {'type': 'array', 'items': {'type': 'string'}},
        'old_text': {'type': 'string'},
        'new_text': {'type': 'string'},
        'occurrence': {'type': 'integer'},
        'content': {'type': 'string'},
        'prompts': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 10},
        'payload': {'type': 'object'},
    },
}

SKILL_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'skill_id': {'type': 'string',
                     'description': '不传返回技能清单；传目录名返回该技能主体与全部子文件并签发 90 分钟 rules_token'},
    },
}

TOOLS = [
    {'name': 'skill',
     'description': '读取技能库。不传 skill_id 返回总体说明和全部技能目录；传 skill_id 返回该技能主体及全部子文件正文，并签发 90 分钟 rules_token。',
     'inputSchema': SKILL_SCHEMA, 'annotations': {'readOnlyHint': True}},
    {'name': 'query_materials',
     'description': '查询素材策划：人物/场景、批次、策略、历史版本、视频组、视频素材、生成任务及检查任务。action=grep 可按关键词和多个条件按行搜索人设、规则、提示词、素材说明等正文，返回命中行号和原文。',
     'inputSchema': QUERY_SCHEMA, 'annotations': {'readOnlyHint': True}},
    {'name': 'write_materials',
     'description': '写入素材策划：批次、策略、多提示词（save_cards 的 extra_prompts/new_prompts、edit_prompt 新增或行级编辑、add_prompt 追加多条、delete_prompt 删除无关联视频的提示词）、状态、检查和生成提交。写提示词前须先调用 skill 获取技能清单，再传 skill_id 读取详情获取 rules_token。',
     'inputSchema': WRITE_SCHEMA, 'annotations': {'readOnlyHint': False}},
]


class Bridge:
    def __init__(self, config):
        self.base = 'http://%s:%s' % (
            '127.0.0.1' if config['app']['host'] == 'localhost' else config['app']['host'],
            config['app']['port'])
        self.token = None
        self.http = httpx.Client(base_url=self.base, timeout=30.0)

    def control_token(self):
        if self.token:
            return self.token
        response = self.http.get('/api/bootstrap')
        response.raise_for_status()
        self.token = response.json()['token']
        return self.token

    def call_backend(self, path, payload):
        try:
            response = self.http.post(path, json=payload, headers={'x-control-token': self.control_token()})
        except httpx.HTTPError:
            return {'isError': True, 'error': {'code': 'BACKEND_UNAVAILABLE',
                                               'message': '本机控制服务未运行或读取超时', 'retryable': True}}
        if response.status_code == 403:
            self.token = None
            try:
                response = self.http.post(path, json=payload,
                                          headers={'x-control-token': self.control_token()})
            except httpx.HTTPError:
                return {'isError': True, 'error': {'code': 'BACKEND_UNAVAILABLE',
                                                   'message': '本机控制服务未运行或读取超时', 'retryable': True}}
        if response.status_code != 200:
            return {'isError': True, 'error': {'code': 'INTERNAL_ERROR',
                                               'message': '控制服务返回错误状态 ' + str(response.status_code),
                                               'retryable': True}}
        return response.json()

    def tool_call(self, name, arguments):
        if name == 'skill':
            return self.call_backend('/api/mcp/skill', arguments)
        if name == 'query_materials':
            return self.call_backend('/api/mcp/query', arguments)
        if name == 'write_materials':
            return self.call_backend('/api/mcp/write', arguments)
        return {'isError': True, 'error': {'code': 'INVALID_ARGUMENT', 'message': '未知工具',
                                           'retryable': False}}


def reply(message_id, result):
    return {'jsonrpc': '2.0', 'id': message_id, 'result': result}


def failure(message_id, code, message):
    return {'jsonrpc': '2.0', 'id': message_id, 'error': {'code': code, 'message': message}}


def handle(bridge, message):
    method = message.get('method')
    message_id = message.get('id')
    if method == 'initialize':
        return reply(message_id, {'protocolVersion': PROTOCOL_VERSION,
                                  'capabilities': {'tools': {'listChanged': False}},
                                  'serverInfo': {'name': 'woai-live-material-mcp', 'version': '0.5'}})
    if method in ('notifications/initialized', 'notifications/cancelled'):
        return None
    if method == 'ping':
        return reply(message_id, {})
    if method == 'tools/list':
        return reply(message_id, {'tools': TOOLS})
    if method == 'tools/call':
        params = message.get('params') or {}
        result = bridge.tool_call(params.get('name'), params.get('arguments') or {})
        return reply(message_id, {'content': [{'type': 'text', 'text': json.dumps(result, ensure_ascii=False)}],
                                  'isError': bool(result.get('isError'))})
    if message_id is None:
        return None
    return failure(message_id, -32601, '不支持的 MCP 方法：' + str(method))


def main(argv=None):
    _ensure_utf8_stdio()
    parser = argparse.ArgumentParser()
    parser.add_argument('--config')
    args = parser.parse_args(argv)
    bridge = Bridge(load(args.config, False))
    out_lock = threading.Lock()
    # MCP 只负责及时受理；业务层自行排队和串行。这里用并发池接收所有工具调用。
    tool_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix='material-tool')

    def write(response):
        if response is None:
            return
        with out_lock:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + '\n')
            sys.stdout.flush()

    def run_call(message):
        try:
            write(handle(bridge, message))
        except Exception:
            write(failure(message.get('id'), -32603, '内部错误'))

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            write(failure(None, -32700, 'JSON 解析失败'))
            continue
        if message.get('method') == 'tools/call':
            tool_pool.submit(run_call, message)
            continue
        try:
            write(handle(bridge, message))
        except Exception:
            write(failure(message.get('id'), -32603, '内部错误'))
    tool_pool.shutdown(wait=False)
    return 0


if __name__ == '__main__':
    os.environ.setdefault('PYTHONIOENCODING', 'utf-8')
    raise SystemExit(main())
