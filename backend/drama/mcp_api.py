"""短剧 MCP 业务实现：skill、query_drama、write_drama 三个工具。

由 backend/drama/mcp_stdio.py 转发到 /api/drama-mcp，不监听端口。
查询和写入复用 DramaService；除整篇上传只读取本机 .md 外，MCP 不写文件、不执行脚本。
"""
import codecs
import hashlib
import re
import secrets
import time
from pathlib import Path

from fastapi import APIRouter

from ..database import Database, Entity, dump
from .service import DramaError, DramaService, alive, normalize_tasks

SKILL_MAIN = 'SKILL.md'
TOKEN_TTL = 1200
DELIVERY_WINDOW = 1800
DELIVERY_LIMIT = 3
MAX_UPLOAD_BYTES = 200 * 1024
MAX_UPLOAD_CHARS = 50000
_TOKENS = {}
_RULE_TOKENS = {}

RULE_ACTIONS = {'create_document', 'edit_document', 'save_document', 'upload_document',
                'create_prompt', 'edit_prompt', 'set_prompt_slots',
                'save_prompt_version', 'restore_prompt_revision', 'delete_prompt',
                'create_knowledge_item', 'restore_knowledge_revision'}
TASK_LABELS = {'script': '写剧本', 'storyboard': '转分镜', 'prompt': '写提示词'}


def now():
    return time.time()


def error_response(code, message, retryable=False):
    return {'isError': True, 'error': {'code': code, 'message': message, 'retryable': retryable}}


def _decode_markdown(raw):
    """按 BOM、UTF-8、GB18030 顺序解码；都失败时要求调用方先转码。"""
    if raw.startswith(codecs.BOM_UTF8):
        return raw.decode('utf-8-sig'), 'utf-8-sig'
    if raw.startswith(codecs.BOM_UTF16_LE) or raw.startswith(codecs.BOM_UTF16_BE):
        return raw.decode('utf-16'), 'utf-16'
    for encoding in ('utf-8', 'gb18030'):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise DramaError('INVALID_ARGUMENT', '文件不是 UTF-8 或 GB18030 文本，请先转成 UTF-8')


def read_markdown_file(file_path):
    """读取本机 .md 文件：限制大小、统一换行、拒绝二进制和空内容。"""
    value = str(file_path or '').strip()
    if not value:
        raise DramaError('INVALID_ARGUMENT', 'file_path 不能为空')
    if '\x00' in value:
        raise DramaError('INVALID_ARGUMENT', 'file_path 不合法')
    path = Path(value).expanduser()
    if path.suffix.lower() != '.md':
        raise DramaError('INVALID_ARGUMENT', '只支持 .md 文件')
    try:
        if not path.is_file():
            raise DramaError('INVALID_ARGUMENT', '文件不存在或不是普通文件')
        size = path.stat().st_size
    except OSError:
        raise DramaError('INVALID_ARGUMENT', '文件不存在或无法读取')
    if size > MAX_UPLOAD_BYTES:
        raise DramaError('PAYLOAD_TOO_LARGE', '文件不能超过 200KB，请拆分或精简后重试')
    try:
        raw = path.read_bytes()
    except OSError:
        raise DramaError('INVALID_ARGUMENT', '文件无法读取')
    if len(raw) > MAX_UPLOAD_BYTES:
        raise DramaError('PAYLOAD_TOO_LARGE', '文件不能超过 200KB，请拆分或精简后重试')
    text, encoding = _decode_markdown(raw)
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if '\x7f' in text or any(ord(char) < 32 and char not in '\n\t' for char in text):
        raise DramaError('INVALID_ARGUMENT', '文件包含二进制控制字符，不是纯文本')
    if not text.strip():
        raise DramaError('INVALID_ARGUMENT', '文件内容为空')
    if len(text) > MAX_UPLOAD_CHARS:
        raise DramaError('PAYLOAD_TOO_LARGE', '正文不能超过 50000 字，请拆分后重试')
    return {'text': text, 'encoding': encoding, 'bytes': len(raw), 'name': path.name}


def _skill_rows(database, db):
    """skill 类型规则就是技能库，读取不再依赖后端文件目录。"""
    return [row for row in alive(database.list(db, 'drama_knowledge_item'))
            if row.data.get('kind') == 'rule' and row.data.get('type') == 'skill']


def _skill_entries(row):
    body = row.data.get('body') or ''
    entries = [{'name': SKILL_MAIN, 'bytes': len(body.encode('utf-8')),
                'content': body, 'main': True}]
    for item in row.data.get('files') or []:
        name = str(item.get('name') or '').strip()
        if not name or name == SKILL_MAIN:
            continue
        content = str(item.get('content') or '')
        entries.append({'name': name, 'bytes': len(content.encode('utf-8')),
                        'content': content, 'main': False})
    return entries


def skill_catalog(database, db):
    skills = []
    for row in _skill_rows(database, db):
        entries = _skill_entries(row)
        skills.append({'skill_id': row.data.get('skill_id') or row.id,
                       'name': row.data.get('title') or row.id,
                       'main_file': SKILL_MAIN,
                       'files': [item['name'] for item in entries]})
    content = '# 短剧技能库\n\n按任务读取对应技能；写剧本、分镜、提示词或规则前必须先读取技能详情。'
    return {'content': content, 'skills': skills}


def skill_detail(database, db, skill_id):
    name = str(skill_id or '').strip()
    row = next((item for item in _skill_rows(database, db)
                if (item.data.get('skill_id') or item.id) == name), None)
    if row is None:
        raise DramaError('NOT_FOUND', '技能不存在', 404)
    entries = _skill_entries(row)
    content = '\n\n'.join('<!-- file: %s -->\n%s' % (item['name'], item['content'])
                          for item in entries)
    digest = hashlib.sha256(content.encode('utf-8')).hexdigest()
    token = 'rt_' + secrets.token_urlsafe(24)
    expires = now() + TOKEN_TTL
    _TOKENS[token] = {'expires': expires, 'skill_id': name, 'digest': digest}
    return {'skill_id': name, 'name': row.data.get('title') or row.id,
            'main_file': SKILL_MAIN, 'content': content, 'files': entries,
            'digest': digest, 'rules_token': token,
            'expires_at': time.strftime('%Y-%m-%dT%H:%M:%S+08:00', time.localtime(expires))}


CHAPTER_PATTERN = re.compile(r'^(#{1,6})\s+(.+?)\s*$')


def split_chapters(body):
    """按 Markdown 标题切分章节；没有标题时返回空列表。"""
    lines = (body or '').split('\n')
    heads = []
    for index, line in enumerate(lines):
        match = CHAPTER_PATTERN.match(line)
        if match:
            heads.append({'index': len(heads) + 1, 'title': match.group(2),
                          'level': len(match.group(1)), 'line': index})
    if not heads:
        return []
    for position, head in enumerate(heads):
        end = heads[position + 1]['line'] if position + 1 < len(heads) else len(lines)
        text = '\n'.join(lines[head['line']:end]).strip()
        head['text'] = text
        head['chars'] = len(text)
    return heads


def read_knowledge(row, payload):
    """按条目的读取方式返回正文，避免模型默认拿到整篇长文。"""
    data = dump(row)
    mode = data.get('read') or 'full'
    body = data.get('body') or ''
    if mode == 'summary':
        limit = 300
        data['body'] = body[:limit] + ('…' if len(body) > limit else '')
        data['body_truncated'] = len(body) > limit
        data['body_length'] = len(body)
        return data
    if mode == 'chapters':
        chapters = split_chapters(body)
        if not chapters:
            data['chapters'] = []
            data['body_truncated'] = len(body) > 300
            data['body'] = body[:300] + ('…' if len(body) > 300 else '')
            return data
        wanted = payload.get('chapter')
        if wanted is None:
            data['chapters'] = [{key: item[key] for key in ('index', 'title', 'level', 'chars')}
                                for item in chapters]
            data['body'] = ''
            data['body_truncated'] = True
            return data
        target = next((item for item in chapters if item['index'] == wanted), None)
        if target is None:
            raise DramaError('NOT_FOUND', '章节不存在，请先读取章节目录', 404)
        data['chapter'] = {'index': target['index'], 'title': target['title'],
                           'chars': target['chars']}
        data['body'] = target['text']
        data['chapters'] = [{key: item[key] for key in ('index', 'title', 'level', 'chars')}
                            for item in chapters]
        return data
    return data


def require_rules_token(payload):
    token = payload.get('rules_token')
    if not token:
        raise DramaError('RULES_NOT_READ', '请先调用 skill 工具读取短剧技能并获取 rules_token')
    value = _TOKENS.get(token)
    if value is None or value['expires'] <= now():
        raise DramaError('RULES_TOKEN_EXPIRED', '规则凭证不存在或已过期，请重新读取技能')
    return value


def issue_rule_token(row):
    """读取一条规则正文时签发只对该规则和修订号有效的写前凭证。"""
    token = 'rr_' + secrets.token_urlsafe(24)
    _RULE_TOKENS[token] = {'rule_id': row.id, 'revision': row.data.get('revision', 1),
                           'expires': now() + TOKEN_TTL}
    return token


def _rule_token_list(payload):
    values = payload.get('rule_tokens') or []
    if isinstance(values, str):
        values = [values]
    single = payload.get('rule_token')
    if single:
        values = [*values, single]
    return [str(item) for item in values if item]


def _merged(payload):
    value = {key: item for key, item in payload.items()
             if key not in ('action', 'rules_token', 'idempotency_key', 'dry_run', 'payload')}
    value.update(payload.get('payload') or {})
    return value


class DramaMcp:
    def __init__(self, service, queue=None, reference=None):
        self.service = service
        self.db = service.db
        self.drama = DramaService(service)
        self.queue = queue
        self.reference = reference

    # ---------------------------------------------------------------- query
    def _project(self, db, project_id):
        return self.drama._row(db, project_id, 'drama_project')

    def _episode(self, db, episode_id):
        return self.drama._row(db, episode_id, 'drama_episode')

    def _segment(self, db, segment_id):
        return self.drama._row(db, segment_id, 'drama_segment')

    def _document(self, db, document_id):
        return self.drama._row(db, document_id, 'drama_document')

    def project_summary(self, db, row):
        episodes = self.db.list(db, 'drama_episode', row.id)
        segments = sum(len(alive(self.db.list(db, 'drama_segment', e.id))) for e in episodes)
        return {'id': row.id, 'name': row.data.get('name'), 'format': row.data.get('format'),
                'status': row.status, 'episodes': len(episodes), 'segments': segments,
                'version': row.version, 'updated': row.updated}

    def episode_summary(self, db, row):
        segments = alive(self.db.list(db, 'drama_segment', row.id))
        return {'id': row.id, 'no': row.data.get('no'), 'title': row.data.get('title'),
                'status': row.status, 'segments': len(segments),
                'duration': row.data.get('duration'), 'version': row.version}

    def document_summary(self, row):
        return {'id': row.id, 'type': row.data.get('type'), 'title': row.data.get('title'),
                'episode_id': row.data.get('episode_id'), 'revision': row.data.get('revision', 0),
                'saved_versions': len(row.data.get('versions') or []),
                'preview': (row.data.get('draft') or '')[:200],
                'archived': bool(row.data.get('archived')), 'status': row.status,
                'version': row.version}

    def segment_summary(self, db, row):
        prompts = alive(self.db.list(db, 'drama_prompt', row.id))
        return {'id': row.id, 'no': row.data.get('no'), 'duration': row.data.get('duration'),
                'intro': row.data.get('intro'), 'status': row.status,
                'prompts': len(prompts), 'selected_prompt_id': row.data.get('selected_prompt_id'),
                'version': row.version}

    def prompt_summary(self, row):
        return {'id': row.id, 'pid': row.data.get('pid'), 'intro': row.data.get('intro'),
                'status': row.status, 'selected': bool(row.data.get('selected')),
                'refs': row.data.get('refs') or [], 'revision': row.data.get('revision', 0),
                'version': row.version}

    def request_summary(self, row):
        return {'id': row.id, 'slot': row.data.get('slot'), 'type': row.data.get('type'),
                'need': row.data.get('need'), 'desc': row.data.get('desc'),
                'segment_ids': row.data.get('segment_ids') or [],
                'prompt_ids': row.data.get('prompt_ids') or [],
                'priority': row.data.get('priority'), 'status': row.status,
                'asset_id': row.data.get('asset_id'), 'version': row.version}

    def query(self, db, payload):
        action = payload.get('action')
        resource = payload.get('resource')
        project_id = payload.get('project_id')
        if action == 'scopes':
            rows = self.db.list(db, 'drama_project')
            return {'projects': [self.project_summary(db, row) for row in rows]}
        if action == 'context':
            project = self._project(db, project_id)
            episodes = [self.episode_summary(db, x) for x in self.db.list(db, 'drama_episode', project.id)]
            documents = [self.document_summary(x) for x in self.db.list(db, 'drama_document')
                         if x.data.get('project_id') == project.id]
            roles = [{'id': x.id, 'name': x.data.get('name'), 'kind': x.data.get('kind')}
                     for x in self.db.list(db, 'drama_role', project.id)]
            bindings = [x.data.get('knowledge_id') for x in self.db.list(db, 'drama_binding', project.id)]
            return {'project': self.project_summary(db, project), 'episodes': episodes,
                    'documents': documents, 'roles': roles, 'knowledge_ids': bindings}
        if action == 'tree':
            project = self._project(db, project_id)
            episodes = []
            for episode in self.db.list(db, 'drama_episode', project.id):
                segments = [{'id': x.id, 'no': x.data.get('no'), 'intro': x.data.get('intro')}
                            for x in alive(self.db.list(db, 'drama_segment', episode.id))]
                episodes.append({'id': episode.id, 'no': episode.data.get('no'),
                                 'title': episode.data.get('title'), 'segments': segments})
            return {'project': {'id': project.id, 'name': project.data.get('name')},
                    'episodes': episodes}
        if action == 'search':
            return self.search(db, payload)
        if action == 'grep':
            return self.grep(db, payload)
        if resource == 'generation_queue':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            return self.queue.snapshot()
        if resource == 'reference_task':
            if self.reference is None:
                raise DramaError('NOT_IMPLEMENTED', '参考库未启用')
            return self.reference.detail(payload.get('id') or payload.get('task_id'))
        if resource == 'reference_episode':
            rows = [x for x in alive(self.db.list(db, 'drama_knowledge_item'))
                    if x.data.get('kind') == 'reference']
            if project_id:
                bound = {x.data.get('knowledge_id')
                         for x in self.db.list(db, 'drama_binding', project_id)
                         if x.status != 'deleted'}
                rows = [x for x in rows if x.id in bound
                        or project_id in (x.data.get('bound_projects') or [])]
            if action == 'detail':
                row = self.drama._row(db, payload.get('id') or payload.get('knowledge_id'),
                                      'drama_knowledge_item')
                if project_id and not any(x.id == row.id for x in rows):
                    raise DramaError('NOT_BOUND', '该参考文档未绑定到当前项目', 403)
                return dump(row)
            return [{'id': x.id, 'title': x.data.get('title'), 'type': x.data.get('type'),
                     'source': x.data.get('source'), 'segments': len(x.data.get('segments') or []),
                     'status': x.status} for x in rows]
        if resource == 'reference_source':
            rows = [x for x in alive(self.db.list(db, 'drama_knowledge_item'))
                    if x.data.get('kind') == 'reference' and x.data.get('source')]
            sources = {}
            for row in rows:
                source = row.data.get('source') or {}
                key = source.get('bvid') or source.get('url') or row.id
                item = sources.setdefault(key, {
                    'id': key, 'platform': source.get('platform') or 'bilibili',
                    'bvid': source.get('bvid'), 'title': source.get('title'),
                    'url': source.get('url'), 'mid': source.get('mid'),
                    'pubdate': source.get('pubdate'), 'documents': 0})
                item['documents'] += 1
            if action == 'detail':
                item = sources.get(payload.get('id') or payload.get('bvid'))
                if item is None:
                    raise DramaError('NOT_FOUND', '参考来源不存在', 404)
                return item
            return list(sources.values())
        if resource == 'reference_doc':
            rows = [x for x in alive(self.db.list(db, 'drama_knowledge_item'))
                    if x.data.get('kind') == 'reference'
                    and (x.data.get('source_refs')
                         or x.data.get('type') in ('故事情节', '笑话', '写作技巧'))]
            if project_id:
                bound = {x.data.get('knowledge_id')
                         for x in self.db.list(db, 'drama_binding', project_id)
                         if x.status != 'deleted'}
                rows = [x for x in rows if x.id in bound
                        or project_id in (x.data.get('bound_projects') or [])]
            if action == 'detail':
                row = self.drama._row(db, payload.get('id') or payload.get('knowledge_id'),
                                      'drama_knowledge_item')
                if project_id and not any(x.id == row.id for x in rows):
                    raise DramaError('NOT_BOUND', '该总结文档未绑定到当前项目', 403)
                return dump(row)
            return [{'id': x.id, 'title': x.data.get('title'), 'type': x.data.get('type'),
                     'source_refs': x.data.get('source_refs') or [],
                     'status': x.status} for x in rows]
        if resource == 'queue_job':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            from .queue import _public
            return _public(self.drama._row(db, payload.get('id') or payload.get('job_id'),
                                           'drama_job'))
        if resource == 'edit_clip':
            from .timeline import build as build_timeline
            clip_episode = payload.get('episode_id')
            if not clip_episode:
                raise DramaError('INVALID_ARGUMENT', '读取剪辑映射需要 episode_id')
            view = build_timeline(self.service, db, clip_episode)
            if payload.get('segment_id'):
                clip = next((x for x in view['clips']
                             if x['segment_id'] == payload['segment_id']), None)
                if clip is None:
                    raise DramaError('NOT_FOUND', '分镜段不在当前集', 404)
                return clip
            return {'episode': view['episode'], 'adopted': view['adopted'],
                    'missing': view['missing'], 'clips': view['clips']}
        if action not in ('list', 'detail'):
            raise DramaError('INVALID_ARGUMENT', '不支持的查询动作：' + str(action))

        if resource == 'project':
            if action == 'detail':
                return self.drama.project_detail(db, payload.get('id') or project_id)
            rows = self.db.list(db, 'drama_project')
            return [self.project_summary(db, x) for x in rows]
        if resource == 'episode':
            if action == 'detail':
                row = self._episode(db, payload.get('id') or payload.get('episode_id'))
                return {**dump(row), 'segments': [self.segment_summary(db, x)
                                                   for x in alive(self.db.list(db, 'drama_segment', row.id))],
                        'documents': [self.document_summary(x)
                                      for x in self.db.list(db, 'drama_document', row.id)]}
            rows = self.db.list(db, 'drama_episode', project_id)
            return [self.episode_summary(db, x) for x in rows]
        if resource == 'document':
            if action == 'detail':
                row = self._document(db, payload.get('id') or payload.get('document_id'))
                return dump(row)
            if payload.get('episode_id'):
                rows = self.db.list(db, 'drama_document', payload['episode_id'])
            else:
                rows = [x for x in self.db.list(db, 'drama_document')
                        if x.data.get('project_id') == project_id]
            return [self.document_summary(x) for x in rows]
        if resource == 'document_revision':
            row = self._document(db, payload.get('document_id'))
            version = payload.get('v')
            if version is None:
                raise DramaError('INVALID_ARGUMENT', '读取历史版本需要 v')
            target = next((x for x in (row.data.get('versions') or []) if x.get('v') == version), None)
            if target is None:
                raise DramaError('NOT_FOUND', '历史版本不存在', 404)
            return {'document_id': row.id, **target}
        if resource == 'segment':
            if action == 'detail':
                row = self._segment(db, payload.get('id') or payload.get('segment_id'))
                if row.status == 'deleted':
                    raise DramaError('NOT_FOUND', '分镜段已删除', 404)
                return {**dump(row), 'prompts': [self.prompt_summary(x)
                                                  for x in alive(self.db.list(db, 'drama_prompt', row.id))]}
            rows = alive(self.db.list(db, 'drama_segment', payload.get('episode_id')))
            return [self.segment_summary(db, x) for x in rows]
        if resource == 'prompt':
            if action == 'detail':
                row = self.drama._row(db, payload.get('id') or payload.get('prompt_id'),
                                      'drama_prompt')
                if row.status == 'deleted':
                    raise DramaError('NOT_FOUND', '提示词已删除', 404)
                return dump(row)
            rows = alive(self.db.list(db, 'drama_prompt', payload.get('segment_id')))
            return [self.prompt_summary(x) for x in rows]
        if resource == 'prompt_revision':
            row = self.drama._row(db, payload.get('prompt_id'), 'drama_prompt')
            version = payload.get('v')
            if version is None:
                raise DramaError('INVALID_ARGUMENT', '读取历史版本需要 v')
            target = next((x for x in (row.data.get('versions') or [])
                           if x.get('v') == version), None)
            if target is None:
                raise DramaError('NOT_FOUND', '历史版本不存在', 404)
            return {'prompt_id': row.id, **target}
        if resource == 'asset_request':
            if action == 'detail':
                return dump(self.drama._row(db, payload.get('id') or payload.get('request_id'),
                                            'drama_asset_request'))
            return self.drama.list_asset_requests(
                db, segment_id=payload.get('segment_id'), project_id=project_id)
        if resource == 'role':
            if action == 'detail':
                return dump(self.drama._row(db, payload.get('id') or payload.get('role_id'), 'drama_role'))
            return [{'id': x.id, 'name': x.data.get('name'), 'kind': x.data.get('kind'),
                     'desc': x.data.get('desc'), 'status': x.status}
                    for x in self.db.list(db, 'drama_role', project_id)]
        if resource == 'asset':
            if action == 'detail':
                return dump(self.drama._row(db, payload.get('id') or payload.get('asset_id'), 'drama_asset'))
            filters = payload.get('filters') or {}
            rows = [x for x in self.db.list(db, 'drama_asset', project_id)
                    if x.status != 'deleted' and x.data.get('type') != '视频'
                    and x.data.get('cat1')]
            for key in ('type', 'cat1', 'owner'):
                if filters.get(key):
                    rows = [x for x in rows if x.data.get(key) == filters[key]]
            return [{'id': x.id, 'type': x.data.get('type'), 'name': x.data.get('name'),
                     'owner': x.data.get('owner'), 'cat1': x.data.get('cat1'),
                     'desc': x.data.get('desc'), 'status': x.status}
                    for x in rows]
        if resource == 'workflow_profile':
            if action == 'detail':
                return dump(self.drama._row(db, payload.get('id') or payload.get('profile_id'),
                                            'drama_workflow_profile'))
            return [{'id': x.id, 'name': x.data.get('name'), 'model': x.data.get('model'),
                     'stages': x.data.get('stages'), 'status': x.status}
                    for x in self.db.list(db, 'drama_workflow_profile')
                    if x.status != 'deleted']
        if resource == 'knowledge_item':
            rows = alive(self.db.list(db, 'drama_knowledge_item'))
            if payload.get('filters', {}).get('kind'):
                rows = [x for x in rows if x.data.get('kind') == payload['filters']['kind']]
            if action == 'detail':
                row = self.drama._row(db, payload.get('id') or payload.get('knowledge_id'),
                                      'drama_knowledge_item')
                if row.status == 'deleted':
                    raise DramaError('NOT_FOUND', '知识条目已删除', 404)
                data = read_knowledge(row, payload)
                data['scope_ids'] = data.get('scope') or []
                data['scope'] = self._scope_names(db, data.get('scope'))
                if row.data.get('kind') == 'rule' and row.data.get('type') != 'skill':
                    data['rule_token'] = issue_rule_token(row)
                return data
            return [{'id': x.id, 'kind': x.data.get('kind'), 'title': x.data.get('title'),
                     'scope': self._scope_names(db, x.data.get('scope')),
                     'scope_ids': x.data.get('scope') or [], 'tasks': x.data.get('tasks'),
                     'timing': x.data.get('timing'), 'read': x.data.get('read') or 'full',
                     'revision': x.data.get('revision', 1), 'status': x.status}
                    for x in rows]
        if resource == 'knowledge_revision':
            row = self.drama._row(db, payload.get('knowledge_id') or payload.get('id'),
                                  'drama_knowledge_item')
            version = payload.get('v')
            if version is None:
                return self.drama.knowledge_revisions(db, row.id)
            target = next((item for item in (row.data.get('versions') or [])
                           if item.get('v') == version), None)
            if target is None:
                raise DramaError('NOT_FOUND', '历史版本不存在', 404)
            return {'knowledge_id': row.id, **target}
        raise DramaError('UNSUPPORTED_RESOURCE', '当前版本未实现该资源：' + str(resource))

    def grep(self, db, payload):
        """按行搜索正文，返回命中的行号和原文，供先定位再行级编辑。"""
        from ..text_search import TextMatcher, with_context
        try:
            matcher = TextMatcher(payload.get('keywords') or payload.get('q') or [],
                                  payload.get('mode') or 'all',
                                  bool(payload.get('regex')),
                                  bool(payload.get('case_sensitive')))
        except ValueError as exc:
            raise DramaError('INVALID_ARGUMENT', str(exc)) from None
        filters = payload.get('filters') or {}
        def value(name):
            return payload[name] if name in payload else filters.get(name)
        resources = payload.get('resources') or payload.get('resource') or [
            'project', 'episode', 'document', 'segment', 'prompt', 'role', 'asset', 'knowledge_item']
        if isinstance(resources, str):
            resources = [resources]
        if not isinstance(resources, list):
            raise DramaError('INVALID_ARGUMENT', 'resources 必须是字符串数组')
        project_id = value('project_id') or ''
        episode_id = value('episode_id') or ''
        segment_id = value('segment_id') or ''
        prompt_id = value('prompt_id') or ''
        status = value('status')
        type_filter = value('type')
        kind_filter = value('kind')
        archived = value('archived')
        owner = value('owner')
        cat1 = value('cat1')
        cat2 = value('cat2')
        title_contains = (value('title_contains') or '').lower()
        task_filter = value('tasks') or []
        if isinstance(task_filter, str):
            task_filter = [task_filter]
        task_filter = normalize_tasks(task_filter)
        context_lines = int(payload.get('context_lines') or 0)
        try:
            limit = max(1, min(500, int(payload.get('limit') or 100)))
            offset = max(0, int(payload.get('offset') or 0))
        except (TypeError, ValueError):
            raise DramaError('INVALID_ARGUMENT', 'limit/offset 必须是整数') from None

        episodes = {row.id: row for row in self.db.list(db, 'drama_episode')}
        segments = {row.id: row for row in self.db.list(db, 'drama_segment')}
        hits, seen = [], set()
        scanned = {}

        def title_ok(title):
            return not title_contains or title_contains in str(title or '').lower()

        def add(resource, row_id, title, field, text, extra=None, key_extra=''):
            if not title_ok(title):
                return
            for item in with_context(text, matcher.lines(text), context_lines):
                key = (resource, row_id, field, item['line_no'], key_extra)
                if key in seen:
                    continue
                seen.add(key)
                hits.append({'resource': resource, 'id': row_id, 'title': title,
                             'field': field, **(extra or {}), **item})

        def add_field(resource, row_id, title, field, text, extra=None):
            if not title_ok(title):
                return
            for item in matcher.field(field, text):
                key = (resource, row_id, field, 0, '')
                if key in seen:
                    continue
                seen.add(key)
                hits.append({'resource': resource, 'id': row_id, 'title': title,
                             'field': field, **(extra or {}), **item})

        if 'project' in resources:
            for row in self.db.list(db, 'drama_project'):
                if project_id and row.id != project_id:
                    continue
                if status and row.status != status:
                    continue
                scanned['project'] = scanned.get('project', 0) + 1
                add_field('project', row.id, row.data.get('name'), 'name', row.data.get('name', ''),
                          {'project_id': row.id, 'status': row.status})
                add('project', row.id, row.data.get('name'), 'desc', row.data.get('desc', ''),
                    {'project_id': row.id, 'status': row.status})

        if 'episode' in resources:
            for row in self.db.list(db, 'drama_episode'):
                if project_id and row.parent != project_id:
                    continue
                if episode_id and row.id != episode_id:
                    continue
                if status and row.status != status:
                    continue
                scanned['episode'] = scanned.get('episode', 0) + 1
                extra = {'project_id': row.parent, 'episode_id': row.id, 'status': row.status}
                add_field('episode', row.id, row.data.get('title'), 'title', row.data.get('title', ''), extra)
                add('episode', row.id, row.data.get('title'), 'intro', row.data.get('intro', ''), extra)

        if 'document' in resources:
            for row in self.db.list(db, 'drama_document'):
                data = row.data
                if project_id and data.get('project_id') != project_id:
                    continue
                if episode_id and data.get('episode_id') != episode_id:
                    continue
                if type_filter and data.get('type') != type_filter:
                    continue
                if status and row.status != status:
                    continue
                if archived is not None and bool(data.get('archived')) != bool(archived):
                    continue
                scanned['document'] = scanned.get('document', 0) + 1
                extra = {'project_id': data.get('project_id'), 'episode_id': data.get('episode_id'),
                         'type': data.get('type'), 'status': row.status,
                         'archived': bool(data.get('archived'))}
                add_field('document', row.id, data.get('title'), 'title', data.get('title', ''), extra)
                add('document', row.id, data.get('title'), 'draft', data.get('draft', ''), extra)

        if 'document_revision' in resources:
            for row in self.db.list(db, 'drama_document'):
                data = row.data
                if project_id and data.get('project_id') != project_id:
                    continue
                if episode_id and data.get('episode_id') != episode_id:
                    continue
                if type_filter and data.get('type') != type_filter:
                    continue
                for version in data.get('versions') or []:
                    scanned['document_revision'] = scanned.get('document_revision', 0) + 1
                    add('document_revision', row.id, data.get('title'), 'body',
                        version.get('body', ''), {'document_id': row.id, 'v': version.get('v'),
                                                  'type': data.get('type')},
                        key_extra=str(version.get('v')))

        if 'segment' in resources:
            for row in self.db.list(db, 'drama_segment'):
                if row.status == 'deleted' and status != 'deleted':
                    continue
                if segment_id and row.id != segment_id:
                    continue
                episode = episodes.get(row.parent)
                if episode is None:
                    continue
                if project_id and episode.parent != project_id:
                    continue
                if episode_id and row.parent != episode_id:
                    continue
                if status and row.status != status:
                    continue
                scanned['segment'] = scanned.get('segment', 0) + 1
                extra = {'project_id': episode.parent, 'episode_id': row.parent,
                         'segment_id': row.id, 'segment_no': row.data.get('no'),
                         'status': row.status}
                title = '第%s段' % row.data.get('no')
                for field in ('intro', 'dialogue', 'action', 'shot'):
                    add('segment', row.id, title, field, row.data.get(field, ''), extra)

        if 'prompt' in resources:
            for row in self.db.list(db, 'drama_prompt'):
                if row.status == 'deleted' and status != 'deleted':
                    continue
                segment = segments.get(row.parent)
                if segment is None:
                    continue
                episode = episodes.get(segment.parent)
                if episode is None:
                    continue
                if prompt_id and row.id != prompt_id:
                    continue
                if segment_id and row.parent != segment_id:
                    continue
                if project_id and episode.parent != project_id:
                    continue
                if episode_id and episode.id != episode_id:
                    continue
                if status and row.status != status:
                    continue
                scanned['prompt'] = scanned.get('prompt', 0) + 1
                title = '第%s段提示词%s' % (segment.data.get('no'), row.data.get('pid'))
                extra = {'project_id': episode.parent, 'episode_id': episode.id,
                         'segment_id': segment.id, 'segment_no': segment.data.get('no'),
                         'prompt_id': row.id, 'pid': row.data.get('pid'),
                         'revision': row.data.get('revision', 0), 'status': row.status}
                add_field('prompt', row.id, title, 'intro', row.data.get('intro', ''), extra)
                add('prompt', row.id, title, 'prompt', row.data.get('prompt', ''), extra)

        if 'role' in resources:
            for row in self.db.list(db, 'drama_role'):
                if project_id and row.parent != project_id:
                    continue
                if type_filter and row.data.get('kind') != type_filter:
                    continue
                if status and row.status != status:
                    continue
                scanned['role'] = scanned.get('role', 0) + 1
                extra = {'project_id': row.parent, 'kind': row.data.get('kind'), 'status': row.status}
                add_field('role', row.id, row.data.get('name'), 'name', row.data.get('name', ''), extra)
                add('role', row.id, row.data.get('name'), 'desc', row.data.get('desc', ''), extra)
                add('role', row.id, row.data.get('name'), 'tags',
                    '\n'.join(row.data.get('tags') or []), extra)

        if 'asset' in resources:
            for row in self.db.list(db, 'drama_asset'):
                data = row.data
                if project_id and row.parent != project_id:
                    continue
                if type_filter and data.get('type') != type_filter:
                    continue
                if owner and data.get('owner') != owner:
                    continue
                if cat1 and data.get('cat1') != cat1:
                    continue
                if cat2 and data.get('cat2') != cat2:
                    continue
                if status and row.status != status:
                    continue
                scanned['asset'] = scanned.get('asset', 0) + 1
                extra = {'project_id': row.parent, 'asset_id': row.id, 'type': data.get('type'),
                         'owner': data.get('owner'), 'cat1': data.get('cat1'),
                         'cat2': data.get('cat2'), 'status': row.status}
                for field in ('name', 'desc', 'use'):
                    add('asset', row.id, data.get('name'), field, data.get(field, ''), extra)

        if 'knowledge_item' in resources:
            for row in self.db.list(db, 'drama_knowledge_item'):
                if row.status == 'deleted' and status != 'deleted':
                    continue
                data = row.data
                if kind_filter and data.get('kind') != kind_filter:
                    continue
                if type_filter and data.get('type') != type_filter:
                    continue
                if status and row.status != status:
                    continue
                scope = data.get('scope') or []
                if project_id and scope and project_id not in scope:
                    continue
                if task_filter and not set(task_filter) & set(normalize_tasks(data.get('tasks'))):
                    continue
                scanned['knowledge_item'] = scanned.get('knowledge_item', 0) + 1
                extra = {'kind': data.get('kind'), 'type': data.get('type'),
                         'scope': scope, 'tasks': data.get('tasks'),
                         'status': row.status, 'revision': data.get('revision', 0)}
                add_field('knowledge_item', row.id, data.get('title'), 'title',
                          data.get('title', ''), extra)
                add('knowledge_item', row.id, data.get('title'), 'body', data.get('body', ''), extra)

        if 'reference_episode' in resources:
            for row in self.db.list(db, 'drama_knowledge_item'):
                if row.status == 'deleted' and status != 'deleted':
                    continue
                data = row.data
                if data.get('kind') != 'reference':
                    continue
                if type_filter and data.get('type') != type_filter:
                    continue
                if status and row.status != status:
                    continue
                scanned['reference_episode'] = scanned.get('reference_episode', 0) + 1
                source = data.get('source') or {}
                extra = {'kind': 'reference', 'type': data.get('type'),
                         'source': source, 'status': row.status}
                add('reference_episode', row.id, data.get('title'), 'body', data.get('body', ''), extra)
                for index, line in enumerate(data.get('segments') or [], 1):
                    matched = matcher.matches(line.get('text', ''))
                    if not matched:
                        continue
                    key = ('reference_episode', row.id, 'segment', index, '')
                    if key in seen:
                        continue
                    seen.add(key)
                    hits.append({'resource': 'reference_episode', 'id': row.id,
                                 'title': data.get('title'), 'field': 'segment',
                                 'line_no': index, 'line': line.get('text', ''),
                                 'matches': matched, 'start': line.get('start'),
                                 'end': line.get('end'), **extra})

        total = len(hits)
        return {'action': 'grep', 'keywords': matcher.keywords, 'mode': matcher.mode,
                'resources': resources, 'total': total, 'offset': offset, 'limit': limit,
                'has_more': offset + limit < total, 'scanned': scanned,
                'hits': hits[offset:offset + limit]}

    def search(self, db, payload):
        query = str(payload.get('q') or payload.get('filters', {}).get('q') or '').strip()
        if not query:
            raise DramaError('INVALID_ARGUMENT', '搜索需要 q')
        project_id = payload.get('project_id')
        hits = []
        for row in self.db.list(db, 'drama_document'):
            if project_id and row.data.get('project_id') != project_id:
                continue
            text = row.data.get('title', '') + '\n' + row.data.get('draft', '')
            if query in text:
                hits.append({'resource': 'document', 'id': row.id,
                             'title': row.data.get('title'), 'snippet': self._snippet(text, query)})
        for row in self.db.list(db, 'drama_segment'):
            if row.status == 'deleted':
                continue
            episode = db.get(Entity, row.parent)
            if project_id and (episode is None or episode.parent != project_id):
                continue
            if query in (row.data.get('intro') or ''):
                hits.append({'resource': 'segment', 'id': row.id,
                             'title': '第%s段' % row.data.get('no'),
                             'snippet': self._snippet(row.data.get('intro', ''), query)})
        for row in self.db.list(db, 'drama_prompt'):
            if row.status == 'deleted':
                continue
            text = (row.data.get('intro') or '') + '\n' + (row.data.get('prompt') or '')
            if query in text:
                hits.append({'resource': 'prompt', 'id': row.id,
                             'title': '提示词 ' + str(row.data.get('pid')),
                             'snippet': self._snippet(text, query)})
        for row in self.db.list(db, 'drama_asset_request'):
            if project_id and row.data.get('project_id') != project_id:
                continue
            text = (row.data.get('need') or '') + '\n' + (row.data.get('desc') or '')
            if query in text:
                hits.append({'resource': 'asset_request', 'id': row.id,
                             'title': row.data.get('slot'), 'snippet': self._snippet(text, query)})
        return hits[:50]

    @staticmethod
    def _snippet(text, query, size=80):
        index = text.find(query)
        start = max(0, index - 30)
        return text[start:start + size]

    # ---------------------------------------------------------------- 任务必读规则
    def _scope_names(self, db, scope):
        """知识条目的适用范围在 MCP 输出里显示项目名称，避免把编号暴露给调用方。"""
        values = list(scope or [])
        if not values:
            return ['通用']
        projects = {row.id: row.data.get('name') or row.id
                    for row in self.db.list(db, 'drama_project')}
        return ['通用' if item == '通用' else projects.get(item, item) for item in values]

    def _knowledge_public(self, db, data):
        result = dict(data)
        result['scope_ids'] = result.get('scope') or []
        result['scope'] = self._scope_names(db, result.get('scope'))
        return result

    def _task_for(self, db, action, value):
        """按写入动作解析任务和项目；不归入三类创作任务的动作返回空。"""
        if action in ('create_document', 'edit_document', 'save_document',
                      'archive_document', 'restore_document_revision'):
            if action == 'create_document':
                dtype = value.get('type') or 'script'
                project_id = value.get('project_id')
            else:
                row = self._document(db, value.get('document_id'))
                dtype = row.data.get('type')
                project_id = row.data.get('project_id')
            task = {'script': '写剧本', 'storyboard': '转分镜'}.get(dtype)
            return (task, project_id) if task else (None, None)
        if action == 'upload_document':
            if value.get('document_id'):
                row = self._document(db, value.get('document_id'))
                task = {'script': '写剧本', 'storyboard': '转分镜'}.get(row.data.get('type'))
                return (task, row.data.get('project_id')) if task else (None, None)
            if value.get('prompt_id'):
                prompt = self.drama._row(db, value.get('prompt_id'), 'drama_prompt')
                episode = self._episode(db, self._segment(db, prompt.parent).parent)
                return '写提示词', episode.parent
            return None, None
        if action in ('create_segment', 'update_segment', 'delete_segment',
                      'set_segment_refs', 'set_segment_review_state'):
            if action == 'create_segment':
                episode = self._episode(db, value.get('episode_id'))
            else:
                segment = self.drama._row(db, value.get('segment_id'), 'drama_segment')
                episode = self._episode(db, segment.parent)
            return '转分镜', episode.parent
        if action in ('create_prompt', 'edit_prompt', 'set_prompt_slots',
                      'save_prompt_version', 'restore_prompt_revision', 'delete_prompt'):
            if action == 'create_prompt':
                segment = self._segment(db, value.get('segment_id'))
            else:
                prompt = self.drama._row(db, value.get('prompt_id'), 'drama_prompt')
                segment = self._segment(db, prompt.parent)
            episode = self._episode(db, segment.parent)
            return '写提示词', episode.parent
        return None, None

    @staticmethod
    def _rule_applies(row, project_id, bound):
        scope = row.data.get('scope') or []
        if not scope or '通用' in scope or project_id in scope:
            return True
        if row.id in bound:
            return True
        return project_id in (row.data.get('bound_projects') or [])

    def _rules_for(self, db, project_id, task, timing):
        bound = {item.data.get('knowledge_id')
                 for item in self.db.list(db, 'drama_binding', project_id)
                 if item.status != 'deleted'}
        rows = []
        for row in alive(self.db.list(db, 'drama_knowledge_item')):
            if row.data.get('kind') != 'rule' or row.data.get('type') == 'skill':
                continue
            if row.data.get('timing') != timing:
                continue
            if task not in normalize_tasks(row.data.get('tasks')):
                continue
            if not self._rule_applies(row, project_id, bound):
                continue
            rows.append(row)
        return rows

    def _require_task_rules(self, db, payload, task, project_id):
        """写剧本、转分镜或写提示词前，必须提交该任务全部创作前必读规则的凭证。"""
        if not task or not project_id:
            return
        required = self._rules_for(db, project_id, task, '创作前必读')
        if not required:
            return
        by_id = {row.id: row for row in required}
        seen = set()
        expired = False
        for token in _rule_token_list(payload):
            value = _RULE_TOKENS.get(token)
            if value is None:
                continue
            if value['expires'] <= now():
                expired = True
                continue
            row = by_id.get(value['rule_id'])
            if row is None:
                continue
            if value['revision'] != row.data.get('revision', 1):
                continue
            seen.add(row.id)
        missing = [row for row in required if row.id not in seen]
        if missing:
            titles = '、'.join(row.data.get('title') or row.id for row in missing)
            if expired and not seen:
                raise DramaError('RULES_TOKEN_EXPIRED', '规则凭证已过期，请重新读取：' + titles)
            raise DramaError('RULES_NOT_READ', task + '前必须先读取规则：' + titles)

    def _delivery_check(self, db, data, task, project_id):
        """保存版本后按内容密钥决定是否再次发送交付前检查文档。"""
        rules = self._rules_for(db, project_id, task, '交付前检查')
        if not rules:
            return None
        document_id = data.get('id')
        draft = data.get('draft') or ''
        key = hashlib.sha256((document_id + '\n' + draft).encode('utf-8')).hexdigest()
        titles = [row.data.get('title') or row.id for row in rules]
        state_id = 'delivery-' + document_id
        state = db.get(Entity, state_id)
        current = dict(state.data) if state is not None else {}
        started = float(current.get('window_start') or 0)
        if not started or now() - started > DELIVERY_WINDOW:
            current = {'window_start': now(), 'count': 0, 'key': ''}
        count = int(current.get('count') or 0)
        if current.get('key') == key and count:
            return {'required': True, 'full': False, 'key': key, 'count': count,
                    'rule_titles': titles,
                    'message': '已保存。请按之前提供的《' + '、'.join(titles) + '》继续检查。'}
        if count >= DELIVERY_LIMIT:
            return {'required': True, 'suppressed': True, 'key': key, 'count': count,
                    'rule_titles': titles,
                    'message': '已保存。交付前检查提醒已达到 ' + str(DELIVERY_LIMIT)
                               + ' 次上限，本次不再重复提醒。'}
        current.update({'key': key, 'count': count + 1, 'updated': now(),
                        'rule_ids': [row.id for row in rules]})
        if state is None:
            self.db.add(db, 'drama_delivery_check', current, 'active',
                        parent=document_id, id=state_id)
        else:
            Database.change(state, current)
        return {'required': True, 'full': True, 'key': key, 'count': count + 1,
                'rule_titles': titles,
                'rules': [{'id': row.id, 'title': row.data.get('title') or row.id,
                           'body': row.data.get('body') or ''} for row in rules],
                'message': '已保存。按用户要求，请按以下交付前检查文档逐项检查。'}

    @staticmethod
    def _compact_document(data, delivery=None, changed=None):
        """写操作只回成功摘要，不回整篇正文，避免重复占用上下文。"""
        draft = data.get('draft') or ''
        result = {'id': data.get('id'), 'type': data.get('type'), 'title': data.get('title'),
                  'project_id': data.get('project_id'), 'episode_id': data.get('episode_id'),
                  'revision': data.get('revision', 1),
                  'version_no': data.get('version_no', 0), 'version': data.get('version'),
                  'status': data.get('status'), 'chars': len(draft),
                  'lines': len(draft.split('\n')) if draft else 0,
                  'content_sha256': hashlib.sha256(draft.encode('utf-8')).hexdigest()}
        if changed is not None:
            result['changed_lines'] = changed
        if delivery is not None:
            result['delivery_check'] = delivery
        return result

    @staticmethod
    def _upload_summary(resource, data, text, meta, delivery=None):
        """整篇上传只回摘要和本次生成的历史版本号，不回传正文或历史正文。"""
        title = data.get('title') or data.get('pid')
        result = {'id': data.get('id'), 'resource': resource, 'title': title,
                  'revision': data.get('revision'),
                  'previous_revision': (data.get('revision') or 1) - 1,
                  'version': data.get('version'),
                  'version_no': data.get('version_no', 0),
                  'chars': len(text), 'lines': len(text.split('\n')),
                  'content_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
                  'encoding': meta['encoding'], 'bytes': meta['bytes'],
                  'file_name': meta['name']}
        if delivery is not None:
            result['delivery_check'] = delivery
        return result

    def _upload_preview(self, resource, row, text, meta, force=False):
        """dry_run：只校验版本、分镜稿同步和文件格式，不写库。"""
        data = row.data
        if resource == 'document' and data.get('type') == 'storyboard' and not force:
            stored = data.get('segment_snapshot')
            current = self.drama._segment_snapshot(self.db, data.get('episode_id'))
            if stored is not None and not self.drama._same_snapshot(stored, current):
                raise DramaError('STORYBOARD_SYNC_CONFLICT',
                                 '分镜稿与结构化分镜段不一致，请先核对段号和时长', 409)
        versions = data.get('versions') or []
        number = max([item.get('v', 0) for item in versions] or [0]) + 1
        return {'id': row.id, 'resource': resource,
                'title': data.get('title') or data.get('pid'),
                'revision': data.get('revision', 1) + 1,
                'previous_revision': data.get('revision', 1),
                'version': row.version,
                'version_no': number,
                'chars': len(text), 'lines': len(text.split('\n')),
                'content_sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(),
                'encoding': meta['encoding'], 'bytes': meta['bytes'],
                'file_name': meta['name'], 'dry_run': True}

    def _upload(self, db, payload, value, task, project_id):
        """读取本机 .md 整篇替换文档、提示词或知识条目，旧内容进历史版本。"""
        targets = [key for key in ('document_id', 'prompt_id', 'knowledge_id')
                   if value.get(key)]
        if len(targets) != 1:
            raise DramaError('INVALID_ARGUMENT',
                             'upload_document 需要且只能指定 document_id、prompt_id 或 knowledge_id 之一')
        meta = read_markdown_file(value.get('file_path'))
        text = meta['text']
        version = value.get('version', value.get('expected_version'))
        revision = value.get('revision', value.get('expected_revision'))
        if version is None:
            raise DramaError('INVALID_ARGUMENT',
                             'upload_document 需要 expected_version，避免覆盖他人修改')
        if revision is None:
            raise DramaError('INVALID_ARGUMENT',
                             'upload_document 需要 expected_revision，避免覆盖他人修改')
        normalized = {**value, 'version': version, 'revision': revision}
        dry = bool(payload.get('dry_run'))
        target = targets[0]

        if target == 'document_id':
            row = self._document(db, value.get('document_id'))
            self.drama._check_version(row, normalized)
            self.drama._check_revision(row, normalized)
            if dry:
                return self._upload_preview('document', row, text, meta,
                                            bool(value.get('force')))
            data = self.drama.upload_document(db, row.id, normalized, text)
            delivery = (self._delivery_check(db, data, task, project_id)
                        if task and project_id else None)
            return self._upload_summary('document', data, text, meta, delivery)

        if target == 'prompt_id':
            row = self.drama._row(db, value.get('prompt_id'), 'drama_prompt')
            if row.status == 'deleted':
                raise DramaError('NOT_FOUND', '提示词已删除', 404)
            self.drama._check_version(row, normalized)
            self.drama._check_revision(row, normalized)
            if dry:
                return self._upload_preview('prompt', row, text, meta)
            data = self.drama.upload_prompt(db, row.id, normalized, text)
            return self._upload_summary('prompt', data, text, meta)

        row = self.drama._row(db, value.get('knowledge_id'), 'drama_knowledge_item')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '知识条目已删除', 404)
        self.drama._check_version(row, normalized)
        self.drama._check_revision(row, normalized)
        if row.data.get('kind') == 'rule':
            resource = 'knowledge_item'
        elif 'segments' in row.data:
            resource = 'reference_episode'
        else:
            resource = 'reference_summary'
        if dry:
            return self._upload_preview(resource, row, text, meta)
        data = self.drama.upload_knowledge(db, row.id, normalized, text)
        return self._upload_summary(resource, data, text, meta)

    # ---------------------------------------------------------------- write
    def write(self, db, payload):
        action = payload.get('action')
        if action in RULE_ACTIONS:
            require_rules_token(payload)
        value = _merged(payload)
        task, project_id = self._task_for(db, action, value)
        self._require_task_rules(db, payload, task, project_id)

        if action == 'create_project':
            return self.drama.create_project(db, value)
        if action == 'update_project':
            return self.drama.update_project(db, value.get('project_id'), {**payload, **value})
        if action == 'create_episode':
            return self.drama.create_episode(db, value.get('project_id'), value)
        if action == 'update_episode':
            return self.drama.update_episode(db, value.get('episode_id'), {**payload, **value})
        if action == 'create_document':
            return self._compact_document(self.drama.create_document(db, value))
        if action == 'edit_document':
            data = self.drama.update_document(db, value.get('document_id'), {**payload, **value})
            return self._compact_document(data, changed=data.get('changed_lines') or [])
        if action == 'save_document':
            data = self.drama.save_document(db, value.get('document_id'), {**payload, **value})
            delivery = self._delivery_check(db, data, task, project_id) if task and project_id else None
            return self._compact_document(data, delivery=delivery)
        if action == 'upload_document':
            return self._upload(db, payload, value, task, project_id)
        if action == 'archive_document':
            return self.drama.archive_document(db, value.get('document_id'), {**payload, **value})
        if action == 'restore_document_revision':
            return self.drama.restore_document(db, value.get('document_id'), {**payload, **value})
        if action == 'create_segment':
            return self.drama.create_segment(db, value.get('episode_id'), value)
        if action == 'update_segment':
            return self.drama.update_segment(db, value.get('segment_id'), {**payload, **value})
        if action == 'delete_segment':
            return self.drama.delete_segment(db, value.get('segment_id'), {**payload, **value})
        if action == 'set_segment_refs':
            return self.drama.set_segment_refs(db, value.get('segment_id'), {**payload, **value})
        if action == 'set_segment_review_state':
            return self.drama.update_segment(db, value.get('segment_id'),
                                              {**value, 'version': payload.get('expected_version')})
        if action == 'create_prompt':
            return self.drama.create_prompt(db, value.get('segment_id'), value)
        if action == 'edit_prompt':
            return self.drama.update_prompt(db, value.get('prompt_id'), {**payload, **value})
        if action == 'set_prompt_slots':
            return self.drama.set_prompt_slots(db, value.get('prompt_id'), {**payload, **value})
        if action == 'save_prompt_version':
            return self.drama.save_prompt_version(db, value.get('prompt_id'), {**payload, **value})
        if action == 'restore_prompt_revision':
            return self.drama.restore_prompt(db, value.get('prompt_id'), {**payload, **value})
        if action == 'delete_prompt':
            return self.drama.delete_prompt(db, value.get('prompt_id'), {**payload, **value})
        if action == 'select_prompt':
            return self.drama.select_prompt(db, value.get('segment_id'), value)
        if action == 'create_role':
            return self.drama.create_role(db, value.get('project_id'), value)
        if action == 'create_asset':
            return self.drama.create_asset(db, value.get('project_id'), value)
        if action == 'create_knowledge_item':
            return self._knowledge_public(db, self.drama.create_knowledge(db, value))
        if action == 'edit_knowledge_item':
            return self._knowledge_public(db, self.drama.update_knowledge(
                db, value.get('knowledge_id'), {**payload, **value}))
        if action == 'restore_knowledge_revision':
            return self._knowledge_public(db, self.drama.restore_knowledge(
                db, value.get('knowledge_id'), {**payload, **value}))
        if action == 'delete_knowledge_item':
            return self.drama.delete_knowledge(db, value.get('knowledge_id'),
                                               {**payload, **value})
        if action == 'edit_role':
            return self.drama.update_role(db, value.get('role_id'), {**payload, **value})
        if action == 'edit_asset':
            return self.drama.update_asset(db, value.get('asset_id'), {**payload, **value})
        if action == 'create_workflow_profile':
            return self.drama.create_workflow_profile(db, value)
        if action == 'update_workflow_profile':
            return self.drama.update_workflow_profile(db, value.get('profile_id'),
                                                      {**payload, **value})
        if action == 'delete_workflow_profile':
            return self.drama.delete_workflow_profile(db, value.get('profile_id'))
        if action == 'unbind_knowledge_item':
            return self.drama.unbind_knowledge(db, value.get('project_id'),
                                               value.get('knowledge_id'))
        if action == 'set_run_mode':
            return self.drama.set_mode(db, value)
        if action == 'create_reference_summary':
            kind = value.get('type') or '内容'
            if kind not in ('内容', '故事情节', '笑话', '写作技巧'):
                raise DramaError('INVALID_ARGUMENT', '总结类型只能是内容、故事情节、笑话或写作技巧')
            created = self.drama.create_knowledge(db, {
                'kind': 'reference', 'title': value.get('title') or '未命名总结',
                'body': value.get('body') or '', 'scope': [], 'tasks': ['reference'],
                'read': 'full', 'priority': 2,
                'project_id': value.get('project_id'),
            })
            row = self.drama._row(db, created['id'], 'drama_knowledge_item')
            from .reference import normalize_source_refs
            self.db.change(row, {**row.data, 'type': kind,
                                 'source_refs': normalize_source_refs(
                                     db, value.get('source_refs') or [])})
            return dump(row)
        if action in ('edit_reference_summary', 'edit_reference_episode'):
            from .reference import update_summary
            return update_summary(db, value.get('knowledge_id'), {**payload, **value},
                                  self.service)
        if action == 'bind_knowledge_item':
            return self.drama.bind_knowledge(db, value.get('project_id'), value)
        if action == 'create_asset_request':
            return self.drama.create_asset_request(db, value.get('segment_id'), value)
        if action == 'update_asset_request':
            return self.drama.update_asset_request(db, value.get('request_id'), {**payload, **value})
        if action == 'cancel_asset_request':
            return self.drama.cancel_asset_request(db, value.get('request_id'), {**payload, **value})
        if action == 'bind_asset_to_request':
            return self.drama.bind_asset(db, value.get('request_id'), value)
        if action == 'apply_asset_request':
            return self.drama.apply_asset_request(db, value.get('request_id'), {**payload, **value})
        if action == 'replace_asset_request':
            return self.drama.replace_asset_request(db, value.get('request_id'), value)
        if action in ('submit_generation', 'submit_refine', 'submit_workflow',
                      'compile_workflow', 'validate_workflow', 'export_episode',
                      'replace_timeline_clip'):
            raise DramaError('NOT_IMPLEMENTED', '该动作尚未实现：' + action)
        raise DramaError('INVALID_ARGUMENT', '不支持的写入动作：' + str(action))

    def managed(self, payload):
        """需要独立事务或外部服务的动作，不放在查询事务里执行。"""
        action, value = payload.get('action'), _merged(payload)
        if action in ('submit_generation', 'generate_prompt'):
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            return self.queue.enqueue(value.get('segment_id'), value)
        if action == 'batch_generation':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            return self.queue.batch(value.get('episode_id'), value)
        if action == 'second_pass':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            return self.queue.second_pass(value.get('episode_id'), value)
        if action == 'cancel_generation':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            return self.queue.cancel(value.get('job_id'))
        if action == 'pause_generation':
            if self.queue is None:
                raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
            return self.queue.pause(bool(value.get('paused', True)), value.get('reason'))
        if action == 'export_episode':
            from .export import export_episode
            return export_episode(self.service, value.get('episode_id'))
        if action == 'fetch_reference':
            if self.reference is None:
                raise DramaError('NOT_IMPLEMENTED', '参考库未启用')
            return self.reference.submit(value)
        if action in ('compile_workflow', 'validate_workflow'):
            return self.validate_workflow(value)
        raise DramaError('INVALID_ARGUMENT', '不支持的写入动作：' + str(action))

    def validate_workflow(self, value):
        from .workflow import (chunk_count, compile_template, load_workflow,
                               reference_inputs, validate)
        if self.queue is None:
            raise DramaError('NOT_IMPLEMENTED', '生成队列未启用')
        with self.db.transaction() as db:
            segment = self.drama._row(db, value.get('segment_id'), 'drama_segment')
            prompt_id = value.get('prompt_id') or segment.data.get('selected_prompt_id')
            prompt = self.drama._row(db, prompt_id, 'drama_prompt')
            episode = self.drama._row(db, segment.parent, 'drama_episode')
            project = self.drama._row(db, episode.parent, 'drama_project')
            source = (project.data.get('settings') or {}).get('import_source', '')
            workflow, digest = load_workflow(segment, self.service.store, source)
            template = compile_template(workflow, self.queue.remote)
            assets = {asset.id: asset for asset in self.db.list(db, 'drama_asset')}
            refs = reference_inputs(prompt, assets)
            validate(template, prompt.data.get('prompt', ''), segment.data.get('duration'), refs)
        return {'valid': True, 'workflow_checksum': digest, 'nodes': len(template['graph']),
                'input_node': template['input_node'], 'output_node': template['output_node'],
                'duration': segment.data.get('duration'), 'refs': refs,
                'n_tiles': chunk_count(segment.data.get('duration'))}


MANAGED_ACTIONS = {'submit_generation', 'generate_prompt', 'batch_generation',
                   'second_pass', 'cancel_generation', 'pause_generation', 'export_episode',
                   'fetch_reference', 'compile_workflow', 'validate_workflow'}


def create_router(service, queue=None, reference=None):
    api = APIRouter(prefix='/api/drama-mcp')
    mcp = DramaMcp(service, queue, reference)

    def failed(fn, payload):
        try:
            return {'ok': True, 'data': fn(payload)}
        except DramaError as exc:
            return error_response(exc.code, exc.message)
        except ValueError as exc:
            return error_response('INVALID_ARGUMENT', str(exc))
        except Exception:
            return error_response('INTERNAL_ERROR', '内部错误，未返回堆栈或路径', True)

    @api.post('/skill')
    def skill(payload: dict | None = None):
        payload = payload or {}
        try:
            with service.db.transaction() as db:
                if payload.get('skill_id'):
                    return {'ok': True, 'data': skill_detail(service.db, db, payload['skill_id'])}
                return {'ok': True, 'data': skill_catalog(service.db, db)}
        except DramaError as exc:
            return error_response(exc.code, exc.message)

    @api.post('/query')
    def query(payload: dict):
        return _query(payload)

    def _query(payload):
        try:
            with service.db.transaction() as db:
                return {'ok': True, 'data': mcp.query(db, payload)}
        except DramaError as exc:
            return error_response(exc.code, exc.message)
        except ValueError as exc:
            return error_response('INVALID_ARGUMENT', str(exc))
        except Exception:
            return error_response('INTERNAL_ERROR', '内部错误，未返回堆栈或路径', True)

    @api.post('/write')
    def write(payload: dict):
        if payload.get('action') in MANAGED_ACTIONS:
            return failed(lambda value: mcp.managed(value), payload)
        try:
            with service.db.transaction() as db:
                return {'ok': True, 'data': mcp.write(db, payload)}
        except DramaError as exc:
            return error_response(exc.code, exc.message)
        except ValueError as exc:
            return error_response('INVALID_ARGUMENT', str(exc))
        except Exception:
            return error_response('INTERNAL_ERROR', '内部错误，未返回堆栈或路径', True)

    return api
