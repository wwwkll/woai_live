"""短剧 MCP stdio 桥：把标准 MCP 工具调用转发到本机控制服务。

业务实现位于 backend/drama/mcp_api.py；本文件只负责 JSON-RPC 协议、工具描述和
stdio 传输。控制服务未运行时返回 BACKEND_UNAVAILABLE，不缓存旧结果。

启动：python -m backend.drama.mcp_stdio [--config 配置路径]
"""
import argparse
import json
import os
import sys

import httpx

from ..config import load

PROTOCOL_VERSION = '2024-11-05'

SKILL_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'skill_id': {'type': 'string',
                     'description': '不传返回规则库中的短剧技能清单；传技能编号返回主体和子文件，并签发 20 分钟 rules_token'},
    },
}

QUERY_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['action'],
    'properties': {
        'action': {'type': 'string', 'enum': ['scopes', 'context', 'list', 'detail', 'search', 'grep', 'tree']},
        'resource': {'type': 'string', 'enum': [
            'project', 'episode', 'document', 'document_revision', 'segment', 'prompt',
            'prompt_revision', 'asset_request', 'role', 'asset', 'knowledge_item',
            'knowledge_revision', 'reference_source', 'reference_episode', 'reference_doc',
            'queue_job', 'edit_clip', 'generation_queue', 'reference_task', 'workflow_profile']},
        'project_id': {'type': 'string'},
        'episode_id': {'type': 'string'},
        'segment_id': {'type': 'string'},
        'prompt_id': {'type': 'string'},
        'document_id': {'type': 'string'},
        'request_id': {'type': 'string'},
        'role_id': {'type': 'string'},
        'asset_id': {'type': 'string'},
        'knowledge_id': {'type': 'string'},
        'job_id': {'type': 'string'},
        'bvid': {'type': 'string'},
        'id': {'type': 'string'},
        'ids': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 50},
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
        'v': {'type': 'integer'},
        'filters': {'type': 'object'},
        'detail_options': {'type': 'object'},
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
            'create_project', 'update_project', 'create_episode', 'update_episode',
            'create_document', 'edit_document', 'save_document', 'upload_document',
            'archive_document',
            'restore_document_revision', 'create_segment', 'update_segment', 'delete_segment',
            'set_segment_refs', 'set_segment_review_state', 'create_prompt', 'edit_prompt',
            'set_prompt_slots', 'save_prompt_version', 'restore_prompt_revision', 'delete_prompt',
            'select_prompt',
            'create_role', 'create_asset', 'create_knowledge_item', 'bind_knowledge_item',
            'edit_knowledge_item', 'restore_knowledge_revision', 'delete_knowledge_item',
            'unbind_knowledge_item',
            'edit_role', 'edit_asset',
            'create_workflow_profile', 'update_workflow_profile', 'delete_workflow_profile',
            'set_run_mode',
            'create_asset_request', 'update_asset_request', 'cancel_asset_request',
            'bind_asset_to_request', 'apply_asset_request', 'replace_asset_request',
            'submit_generation', 'generate_prompt', 'cancel_generation', 'pause_generation',
            'submit_refine', 'submit_workflow', 'compile_workflow',
            'validate_workflow', 'export_episode', 'fetch_reference',
            'create_reference_summary', 'edit_reference_summary', 'edit_reference_episode',
            'replace_timeline_clip']},
        'project_id': {'type': 'string'},
        'episode_id': {'type': 'string'},
        'segment_id': {'type': 'string'},
        'prompt_id': {'type': 'string'},
        'document_id': {'type': 'string'},
        'request_id': {'type': 'string'},
        'role_id': {'type': 'string'},
        'asset_id': {'type': 'string'},
        'knowledge_id': {'type': 'string'},
        'job_id': {'type': 'string'},
        'profile_id': {'type': 'string'},
        'slots': {'type': 'object', 'additionalProperties': {'type': 'string'}},
        'save': {'type': 'boolean'},
        'force': {'type': 'boolean'},
        'mode': {'type': 'string', 'enum': ['IDLE', 'LIVE', 'DRAMA', 'MAINTENANCE']},
        'model': {'type': 'string'},
        'stages': {'type': 'array', 'items': {'type': 'object'}},
        'shared_params': {'type': 'object'},
        'notes': {'type': 'string'},
        'v': {'type': 'integer'},
        'reason': {'type': 'string'},
        'paused': {'type': 'boolean'},
        'type': {'type': 'string'},
        'title': {'type': 'string'},
        'body': {'type': 'string'},
        'source_refs': {'type': 'array', 'items': {'type': 'string'}},
        'target': {'type': 'string'},
        'cookie': {'type': 'string'},
        'count': {'type': 'integer', 'minimum': 0},
        'start': {'type': 'integer', 'minimum': 1},
        'order': {'type': 'string'},
        'list_only': {'type': 'boolean'},
        'version': {'type': 'integer'},
        'expected_version': {'type': 'integer'},
        'revision': {'type': 'integer'},
        'expected_revision': {'type': 'integer'},
        'rules_token': {'type': 'string'},
        'rule_token': {'type': 'string'},
        'rule_tokens': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 30},
        'idempotency_key': {'type': 'string'},
        'dry_run': {'type': 'boolean'},
        'operation': {'type': 'string', 'enum': [
            'replace_line', 'replace_text', 'insert_lines', 'delete_lines',
            'append_lines', 'replace_all']},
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
        'file_path': {'type': 'string',
                      'description': '本机 .md 文件路径，仅 upload_document 使用；只读、最大 200KB / 50000 字'},
        'confirm_full_replace': {'type': 'boolean'},
        'payload': {'type': 'object'},
    },
}

TOOLS = [
    {'name': 'skill',
     'description': '读取规则库里的 skill 类型条目。不传 skill_id 返回技能清单；传 skill_id 返回主体和子文件，并签发 20 分钟 rules_token。',
     'inputSchema': SKILL_SCHEMA, 'annotations': {'readOnlyHint': True}},
    {'name': 'query_drama',
     'description': '查询短剧项目、集、文档、分镜、提示词、素材需求、角色、素材、知识库、参考库、生成队列和剪辑映射；支持文档、提示词和知识条目的历史版本。读取普通规则详情会额外返回只对该规则当前修订有效的 rule_token，写剧本、转分镜或写提示词时要提交这些规则的凭证。action=grep 可按关键词和多个条件按行搜索正文；返回命中行号和原文。',
     'inputSchema': QUERY_SCHEMA, 'annotations': {'readOnlyHint': True}},
    {'name': 'write_drama',
     'description': '写入短剧项目、文档、分镜、提示词、角色、素材、知识库和素材需求；可保存和恢复文档、提示词、知识条目的历史版本。写剧本、分镜稿、提示词或规则前须先读取 skill 获取 rules_token；写剧本、转分镜、写提示词还须提交该任务全部创作前必读规则的 rule_tokens，缺一条会被拒绝。upload_document 按本机 .md 文件路径整篇替换文档、提示词或知识条目，旧内容自动存成历史版本；只支持 .md，文件不超过 200KB、正文不超过 50000 字，自动识别 UTF-8/GB18030。文档写操作只返回成功摘要，保存版本时可能附带交付前检查文档。',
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
            response = self.http.post(path, json=payload,
                                      headers={'x-control-token': self.control_token()})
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
                                                   'message': '本机控制服务未运行或读取超时',
                                                   'retryable': True}}
        if response.status_code != 200:
            return {'isError': True, 'error': {'code': 'INTERNAL_ERROR',
                                               'message': '控制服务返回错误状态 ' + str(response.status_code),
                                               'retryable': True}}
        return response.json()

    def tool_call(self, name, arguments):
        if name == 'skill':
            return self.call_backend('/api/drama-mcp/skill', arguments)
        if name == 'query_drama':
            return self.call_backend('/api/drama-mcp/query', arguments)
        if name == 'write_drama':
            return self.call_backend('/api/drama-mcp/write', arguments)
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
                                  'serverInfo': {'name': 'woai-drama-mcp', 'version': '1.1'}})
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
    parser = argparse.ArgumentParser()
    parser.add_argument('--config')
    args = parser.parse_args(argv)
    bridge = Bridge(load(args.config, False))
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            sys.stdout.write(json.dumps(failure(None, -32700, 'JSON 解析失败')) + '\n')
            sys.stdout.flush()
            continue
        try:
            response = handle(bridge, message)
        except Exception:
            response = failure(message.get('id'), -32603, '内部错误')
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + '\n')
            sys.stdout.flush()
    return 0


if __name__ == '__main__':
    os.environ.setdefault('PYTHONIOENCODING', 'utf-8')
    raise SystemExit(main())
