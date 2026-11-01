"""短剧领域服务：项目、集、文档、分镜、提示词、素材需求和知识库。

数据落在现有 entities 表，按 drama_* kind 区分；不修改直播业务数据。
本模块只做业务编排和版本控制，不直接操作 ComfyUI 或外部剪辑。
"""
from datetime import datetime, timedelta, timezone
import re

from ..database import Entity, dump, uid

TZ = timezone(timedelta(hours=8))
DOC_TYPES = ('script', 'storyboard', 'setting', 'world', 'character_visual',
             'plot_plan', 'operations', 'decision', 'research')
IMAGE_ASSET_TYPES = ('人物参考', '场景', '道具', '姿态')
ASSET_TYPES = ('人物参考', '场景', '道具', '声音')
ASSET_CATEGORIES = {
    '人物参考': ('角色定妆',),
    '道具': ('角色道具', '剧情道具', '场景道具'),
    '声音': ('角色声音', '其他声音'),
}
REQUEST_STATES = ('pending', 'uploaded', 'applied', 'ignored')
PROJECT_FORMATS = ('横屏', '竖屏')
RUN_MODES = ('IDLE', 'LIVE', 'DRAMA', 'MAINTENANCE')
KNOWLEDGE_TIMINGS = ('创作前必读', '执行前必读', '按需参考', '交付前检查')
RULE_TYPES = ('skill', '其他规则')
SKILL_ID_PATTERN = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
TASK_ALIASES = {
    'script': '写剧本', 'storyboard': '转分镜', 'prompt': '写提示词',
    'prompts': '写提示词', 'workflow': '写提示词',
    'edit': '剪辑', 'editing': '剪辑',
    'subtitle': '字幕拆解', 'subtitle_split': '字幕拆解',
    'subtitle_breakdown': '字幕拆解',
}
TIMING_ALIASES = {
    'before_write': '创作前必读', 'before_execute': '执行前必读',
    'on_demand': '按需参考', 'before_delivery': '交付前检查',
}
ROLE_FIELDS = ('name', 'kind', 'linked_avatar_id', 'voice', 'voice_id', 'desc',
               'tags', 'ref_images', 'appearance', 'costume')
ASSET_FIELDS = ('type', 'name', 'owner', 'cat1', 'desc', 'use',
                'media_id', 'media_key', 'input_name')
SLOT_PATTERN = re.compile(r'^ref_(image|audio)_(\d+)$')
SLOT_ALIAS_PATTERN = re.compile(r'^(Picture|Audio)\s+(\d+)$')


def alive(rows):
    """过滤软删除记录；分镜段、提示词等删除只改状态。"""
    return [row for row in rows if row.status != 'deleted']


def normalize_slot(slot):
    """把面向人的 Picture 1 / Audio 1 统一成生成用的 ref_image_1 / ref_audio_1。"""
    text = str(slot or '').strip()
    alias = SLOT_ALIAS_PATTERN.fullmatch(text)
    if alias:
        return ('ref_image_' if alias.group(1) == 'Picture' else 'ref_audio_') + alias.group(2)
    return text


def slot_asset_type_ok(slot, asset_type):
    """图片槽位只能放图片类素材，声音槽位只能放声音素材。"""
    if slot.startswith('ref_image_'):
        return asset_type in IMAGE_ASSET_TYPES
    if slot.startswith('ref_audio_'):
        return asset_type == '声音'
    return False


def normalize_tasks(values):
    """把导入数据的英文任务名统一成页面和编排使用的中文任务名。"""
    result = []
    for item in values or []:
        task = TASK_ALIASES.get(str(item), str(item))
        if task and task not in result:
            result.append(task)
    return result


def normalize_timing(value):
    return TIMING_ALIASES.get(str(value or ''), str(value or ''))


def normalize_scope(service, db, values):
    """适用范围统一存项目 ID；'通用' 原样保留，旧数据里的项目名会转成 ID。"""
    projects = {row.id: row for row in service.db.list(db, 'drama_project')}
    by_name = {row.data.get('name'): row.id for row in projects.values()}
    result = []
    for item in values or []:
        text = str(item)
        key = text if text == '通用' else (text if text in projects else by_name.get(text, text))
        if key not in result:
            result.append(key)
    return result


class DramaError(Exception):
    """带错误码的短剧业务错误。"""

    def __init__(self, code, message, status=400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def now_iso():
    return datetime.now(TZ).isoformat(timespec='seconds')


def knowledge_version(data, reason='save'):
    """把知识条目当前内容追加为历史版本；引用总结和原始字幕也复用这一结构。"""
    versions = list(data.get('versions') or [])
    number = max([item.get('v', 0) for item in versions] or [0]) + 1
    item = {'v': number, 'time': now_iso(), 'reason': reason,
            'title': data.get('title', ''), 'body': data.get('body', ''),
            'scope': list(data.get('scope') or []), 'tasks': list(data.get('tasks') or []),
            'timing': data.get('timing', ''), 'read': data.get('read', 'full'),
            'priority': data.get('priority', 2),
            'revision': data.get('revision', 1)}
    for key in ('type', 'source_refs', 'segments'):
        if key in data:
            item[key] = data.get(key)
    return versions + [item], number


def _text(value, field, required=False):
    if value is None:
        if required:
            raise DramaError('INVALID_ARGUMENT', field + '不能为空')
        return ''
    if not isinstance(value, str):
        raise DramaError('INVALID_ARGUMENT', field + '必须是字符串')
    return value


def _int(value, field, default=None, minimum=None, maximum=None):
    if value is None:
        if default is not None:
            return default
        raise DramaError('INVALID_ARGUMENT', field + '不能为空')
    if not isinstance(value, int) or isinstance(value, bool):
        raise DramaError('INVALID_ARGUMENT', field + '必须是整数')
    if minimum is not None and value < minimum:
        raise DramaError('INVALID_ARGUMENT', field + '不能小于' + str(minimum))
    if maximum is not None and value > maximum:
        raise DramaError('INVALID_ARGUMENT', field + '不能大于' + str(maximum))
    return value


def _lines(value):
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise DramaError('INVALID_ARGUMENT', 'lines 必须是字符串数组')
    if not 1 <= len(value) <= 20:
        raise DramaError('INVALID_ARGUMENT', 'lines 每次只能插入 1～20 行')
    return value


def _line_no(value, total):
    number = _int(value, 'line_no', minimum=1)
    if number > total:
        raise DramaError('LINE_MISMATCH', '行号超出当前文本范围')
    return number


def apply_line_edit(text, operation, payload):
    """对文本做行级编辑；返回新文本和变化行号。

    行号从 1 开始。所有带期望原文的操作先校验再修改，避免猜着改。
    """
    lines = text.split('\n')
    changed = []

    if operation == 'replace_line':
        no = _line_no(payload.get('line_no'), len(lines))
        expected = _text(payload.get('expected_line'), 'expected_line', required=True)
        if lines[no - 1] != expected:
            raise DramaError('LINE_MISMATCH', '第 %d 行与期望内容不一致' % no)
        replacement = _text(payload.get('content'), 'content', required=True).split('\n')
        lines[no - 1:no] = replacement
        changed = list(range(no, no + len(replacement)))

    elif operation == 'replace_text':
        no = _line_no(payload.get('line_no'), len(lines))
        expected = _text(payload.get('expected_line'), 'expected_line', required=True)
        if lines[no - 1] != expected:
            raise DramaError('LINE_MISMATCH', '第 %d 行与期望内容不一致' % no)
        old = _text(payload.get('old_text'), 'old_text', required=True)
        new = _text(payload.get('new_text'), 'new_text')
        count = lines[no - 1].count(old)
        if not count:
            raise DramaError('TEXT_NOT_FOUND', '目标行里没有要替换的文字')
        occurrence = payload.get('occurrence')
        if count > 1 and occurrence is None:
            raise DramaError('AMBIGUOUS_MATCH', '目标行里有多处匹配，请指定第几处')
        occurrence = 1 if occurrence is None else _int(occurrence, 'occurrence', minimum=1, maximum=count)
        parts = lines[no - 1].split(old)
        lines[no - 1] = old.join(parts[:occurrence]) + new + old.join(parts[occurrence:])
        changed = [no]

    elif operation == 'insert_lines':
        anchor = _line_no(payload.get('anchor_line'), len(lines))
        position = payload.get('position')
        if position not in ('before', 'after'):
            raise DramaError('INVALID_ARGUMENT', 'position 只能是 before 或 after')
        expected = _text(payload.get('expected_anchor'), 'expected_anchor', required=True)
        if lines[anchor - 1] != expected:
            raise DramaError('LINE_MISMATCH', '锚点行与期望内容不一致')
        incoming = _lines(payload.get('lines'))
        index = anchor - 1 if position == 'before' else anchor
        lines[index:index] = incoming
        changed = list(range(index + 1, index + 1 + len(incoming)))

    elif operation == 'delete_lines':
        no = _line_no(payload.get('line_no'), len(lines))
        count = _int(payload.get('line_count'), 'line_count', minimum=1, maximum=20)
        if no + count - 1 > len(lines):
            raise DramaError('LINE_MISMATCH', '删除范围超出当前文本')
        expected = payload.get('expected_lines')
        if not isinstance(expected, list) or len(expected) != count:
            raise DramaError('INVALID_ARGUMENT', 'expected_lines 必须与删除行数一致')
        if lines[no - 1:no - 1 + count] != expected:
            raise DramaError('LINE_MISMATCH', '删除范围与期望内容不一致')
        del lines[no - 1:no - 1 + count]
        changed = [no]

    elif operation == 'append_lines':
        incoming = _lines(payload.get('lines'))
        start = len(lines) + 1
        lines.extend(incoming)
        changed = list(range(start, start + len(incoming)))

    elif operation == 'replace_all':
        if payload.get('confirm_full_replace') is not True:
            raise DramaError('CONFIRM_REQUIRED', '整篇替换必须显式确认')
        content = _text(payload.get('content'), 'content', required=True)
        lines = content.split('\n')
        changed = list(range(1, len(lines) + 1))

    else:
        raise DramaError('INVALID_ARGUMENT', '不支持的行级操作：' + str(operation))

    return '\n'.join(lines), changed


class DramaService:
    """短剧领域服务；持有现有控制服务的数据库。"""

    def __init__(self, service):
        self.service = service
        self.db = service.db

    # ---------------------------------------------------------------- 基础
    def _row(self, db, row_id, kind):
        row = db.get(Entity, row_id) if row_id else None
        if row is None or row.kind != kind:
            raise DramaError('NOT_FOUND', '对象不存在或已移除', 404)
        return row

    @staticmethod
    def _check_version(row, payload):
        if payload.get('version') is None:
            return
        if payload.get('version') != row.version:
            raise DramaError('VERSION_CONFLICT', '对象版本已变化，请重新读取', 409)

    @staticmethod
    def _check_revision(row, payload):
        if payload.get('revision') is None:
            return
        if payload.get('revision') != row.data.get('revision', 0):
            raise DramaError('VERSION_CONFLICT', '文本修订号已变化，请重新读取', 409)

    @staticmethod
    def _project_of(db, row):
        while row is not None and row.kind != 'drama_project':
            row = db.get(Entity, row.parent) if row.parent else None
        return row

    def _require_project(self, db, project_id):
        return self._row(db, project_id, 'drama_project')

    # ---------------------------------------------------------------- 项目
    def list_projects(self, db):
        result = []
        for row in self.db.list(db, 'drama_project'):
            item = dump(row)
            episodes = self.db.list(db, 'drama_episode', row.id)
            item['episode_count'] = len(episodes)
            item['segment_count'] = sum(
                len(alive(self.db.list(db, 'drama_segment', episode.id))) for episode in episodes)
            result.append(item)
        return result

    def create_project(self, db, payload):
        name = _text(payload.get('name'), 'name', required=True)
        if not 1 <= len(name) <= 60:
            raise DramaError('INVALID_ARGUMENT', '项目名称必须是 1～60 字')
        intro = _text(payload.get('intro', payload.get('desc')), 'intro')
        if len(intro) > 2000:
            raise DramaError('INVALID_ARGUMENT', '项目简介最多 2000 字')
        fmt = _text(payload.get('format'), 'format') or '横屏'
        if fmt not in PROJECT_FORMATS:
            raise DramaError('INVALID_ARGUMENT', '画幅只能是横屏或竖屏')
        row = self.db.add(db, 'drama_project', {
            'name': name,
            'desc': intro,
            'intro': intro,
            'format': fmt,
            'target_duration': _text(payload.get('target_duration'), 'target_duration'),
            'style': _text(payload.get('style'), 'style'),
            'default_roles': payload.get('default_roles') or [],
            'rule_set': payload.get('rule_set') or [],
            'settings': payload.get('settings') or {},
        }, status=payload.get('status') or 'planning')
        for item in alive(self.db.list(db, 'drama_knowledge_item')):
            if item.data.get('kind') == 'rule' and item.data.get('type') != 'skill' and (
                    not item.data.get('scope') or '通用' in (item.data.get('scope') or [])):
                self.db.add(db, 'drama_binding', {'knowledge_id': item.id}, 'active', parent=row.id)
        return dump(row)

    def update_project(self, db, project_id, payload):
        row = self._require_project(db, project_id)
        self._check_version(row, payload)
        data = {**row.data}
        if 'name' in payload:
            name = _text(payload.get('name'), 'name', required=True)
            if not 1 <= len(name) <= 60:
                raise DramaError('INVALID_ARGUMENT', '项目名称必须是 1～60 字')
            data['name'] = name
        if 'intro' in payload or 'desc' in payload:
            intro = _text(payload.get('intro', payload.get('desc')), 'intro')
            if len(intro) > 2000:
                raise DramaError('INVALID_ARGUMENT', '项目简介最多 2000 字')
            data['intro'] = intro
            data['desc'] = intro
        if 'format' in payload:
            fmt = _text(payload.get('format'), 'format')
            if fmt not in PROJECT_FORMATS:
                raise DramaError('INVALID_ARGUMENT', '画幅只能是横屏或竖屏')
            data['format'] = fmt
        for key in ('target_duration', 'style', 'default_roles', 'rule_set', 'settings'):
            if key in payload:
                data[key] = payload[key]
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    def project_detail(self, db, project_id):
        row = self._require_project(db, project_id)
        episodes = [dump(x) for x in self.db.list(db, 'drama_episode', project_id)]
        documents = [dump(x) for x in self.db.list(db, 'drama_document', project_id)]
        return {**dump(row), 'episodes': episodes, 'documents': documents}

    # ---------------------------------------------------------------- 集
    def list_episodes(self, db, project_id):
        self._require_project(db, project_id)
        return [dump(row) for row in self.db.list(db, 'drama_episode', project_id)]

    def create_episode(self, db, project_id, payload):
        self._require_project(db, project_id)
        existing = self.db.list(db, 'drama_episode', project_id)
        no = payload.get('no')
        if no is None:
            no = max([x.data.get('no', 0) for x in existing] or [0]) + 1
        else:
            no = _int(no, 'no', minimum=1)
        row = self.db.add(db, 'drama_episode', {
            'no': no,
            'title': _text(payload.get('title'), 'title') or ('第%02d集' % no),
            'duration': _text(payload.get('duration'), 'duration'),
            'intro': _text(payload.get('intro'), 'intro'),
        }, status=payload.get('status') or 'draft', parent=project_id)
        return dump(row)

    def update_episode(self, db, episode_id, payload):
        row = self._row(db, episode_id, 'drama_episode')
        self._check_version(row, payload)
        data = {**row.data}
        for key in ('title', 'duration', 'intro', 'no'):
            if key in payload:
                data[key] = payload[key]
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    # ---------------------------------------------------------------- 场
    def list_scenes(self, db, episode_id):
        self._row(db, episode_id, 'drama_episode')
        return [dump(row) for row in self.db.list(db, 'drama_scene', episode_id)]

    def create_scene(self, db, episode_id, payload):
        self._row(db, episode_id, 'drama_episode')
        existing = self.db.list(db, 'drama_scene', episode_id)
        no = payload.get('no')
        if no is None:
            no = max([x.data.get('no', 0) for x in existing] or [0]) + 1
        else:
            no = _int(no, 'no', minimum=1)
        row = self.db.add(db, 'drama_scene', {
            'no': no,
            'title': _text(payload.get('title'), 'title') or ('第%d场' % no),
            'location': _text(payload.get('location'), 'location'),
            'time': _text(payload.get('time'), 'time'),
            'intro': _text(payload.get('intro'), 'intro'),
        }, status=payload.get('status') or 'active', parent=episode_id)
        return dump(row)

    def update_scene(self, db, scene_id, payload):
        row = self._row(db, scene_id, 'drama_scene')
        self._check_version(row, payload)
        data = {**row.data}
        for key in ('no', 'title', 'location', 'time', 'intro'):
            if key in payload:
                data[key] = payload[key]
        if 'no' in data:
            data['no'] = _int(data['no'], 'no', minimum=1)
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    # ---------------------------------------------------------------- 文档
    def list_documents(self, db, project_id=None, episode_id=None):
        if episode_id:
            self._row(db, episode_id, 'drama_episode')
            return [dump(x) for x in self.db.list(db, 'drama_document', episode_id)]
        self._require_project(db, project_id)
        rows = [x for x in self.db.list(db, 'drama_document') if x.data.get('project_id') == project_id]
        return [dump(x) for x in rows]

    def create_document(self, db, payload):
        project_id = _text(payload.get('project_id'), 'project_id', required=True)
        self._require_project(db, project_id)
        episode_id = payload.get('episode_id')
        if episode_id:
            episode = self._row(db, episode_id, 'drama_episode')
            if episode.parent != project_id:
                raise DramaError('SCOPE_MISMATCH', '集不属于指定项目')
        dtype = payload.get('type') or 'script'
        if dtype not in DOC_TYPES:
            raise DramaError('INVALID_ARGUMENT', '未知文档类型：' + str(dtype))
        title = _text(payload.get('title'), 'title') or '未命名文档'
        draft = _text(payload.get('draft'), 'draft')
        row = self.db.add(db, 'drama_document', {
            'project_id': project_id,
            'episode_id': episode_id or '',
            'type': dtype,
            'title': title,
            'draft': draft,
            'revision': 1,
            'version_no': 0,
            'versions': [],
            'archived': False,
        }, status='draft', parent=episode_id or project_id)
        return dump(row)

    def _document(self, db, document_id):
        return self._row(db, document_id, 'drama_document')

    def document_detail(self, db, document_id):
        row = self._document(db, document_id)
        result = dump(row)
        if row.data.get('type') == 'storyboard':
            result['segment_snapshot'] = self._segment_snapshot(db, row.data.get('episode_id'))
        return result

    def _segment_snapshot(self, db, episode_id):
        if not episode_id:
            return []
        return [{'no': x.data.get('no'), 'duration': x.data.get('duration')}
                for x in alive(self.db.list(db, 'drama_segment', episode_id))]

    @staticmethod
    def _same_snapshot(left, right):
        left = left or []
        right = right or []
        if len(left) != len(right):
            return False
        return all(int(a.get('no') or 0) == int(b.get('no') or 0)
                   and int(a.get('duration') or 0) == int(b.get('duration') or 0)
                   for a, b in zip(left, right))

    def update_document(self, db, document_id, payload):
        row = self._document(db, document_id)
        self._check_version(row, payload)
        self._check_revision(row, payload)
        data = {**row.data}
        if 'title' in payload:
            data['title'] = _text(payload.get('title'), 'title', required=True)
        if payload.get('operation'):
            text, changed = apply_line_edit(data.get('draft', ''), payload['operation'], payload)
            data['draft'] = text
            data['last_changed_lines'] = changed
        elif 'content' in payload:
            data['draft'] = _text(payload.get('content'), 'content')
            data['last_changed_lines'] = []
        else:
            raise DramaError('INVALID_ARGUMENT', '没有要修改的内容')
        data['revision'] = data.get('revision', 0) + 1
        self.db.change(row, data)
        return {**dump(row), 'changed_lines': data.get('last_changed_lines', [])}

    def save_document(self, db, document_id, payload):
        row = self._document(db, document_id)
        self._check_version(row, payload)
        data = {**row.data}
        snapshot = payload.get('segment_snapshot')
        if data.get('type') == 'storyboard' and snapshot is not None and not payload.get('force'):
            current = self._segment_snapshot(db, data.get('episode_id'))
            if not self._same_snapshot(snapshot, current):
                raise DramaError('STORYBOARD_SYNC_CONFLICT',
                                 '分镜稿与结构化分镜段不一致，请先核对段号和时长', 409)
        versions = list(data.get('versions') or [])
        number = max([v.get('v', 0) for v in versions] or [0]) + 1
        versions.append({'v': number, 'time': now_iso(), 'body': data.get('draft', ''),
                         'segment_snapshot': snapshot})
        data['versions'] = versions
        data['version_no'] = number
        data['revision'] = data.get('revision', 0) + 1
        if snapshot is not None:
            data['segment_snapshot'] = snapshot
        self.db.change(row, data)
        return dump(row)

    def upload_document(self, db, document_id, payload, text):
        """整篇替换当前草稿，并把替换前的内容存成历史版本。

        上传即显式整篇替换，不再要求 confirm_full_replace；分镜稿仍沿用
        与结构化分镜段的一致性检查，不一致时拒绝保存。
        """
        row = self._document(db, document_id)
        self._check_version(row, payload)
        self._check_revision(row, payload)
        data = {**row.data}
        snapshot = (self._segment_snapshot(db, data.get('episode_id'))
                    if data.get('type') == 'storyboard' else None)
        if data.get('type') == 'storyboard' and not payload.get('force'):
            stored = data.get('segment_snapshot')
            if stored is not None and not self._same_snapshot(stored, snapshot):
                raise DramaError('STORYBOARD_SYNC_CONFLICT',
                                 '分镜稿与结构化分镜段不一致，请先核对段号和时长', 409)
        versions = list(data.get('versions') or [])
        number = max([item.get('v', 0) for item in versions] or [0]) + 1
        versions.append({'v': number, 'time': now_iso(), 'body': data.get('draft', ''),
                         'segment_snapshot': data.get('segment_snapshot')})
        data['versions'] = versions
        data['version_no'] = number
        data['draft'] = text
        data['revision'] = data.get('revision', 0) + 1
        if snapshot is not None:
            data['segment_snapshot'] = snapshot
        self.db.change(row, data)
        return dump(row)

    def document_revisions(self, db, document_id):
        row = self._document(db, document_id)
        return {'document_id': row.id, 'revisions': row.data.get('versions') or []}

    def restore_document(self, db, document_id, payload):
        row = self._document(db, document_id)
        self._check_version(row, payload)
        version = payload.get('v')
        versions = row.data.get('versions') or []
        target = next((x for x in versions if x.get('v') == version), None)
        if target is None:
            raise DramaError('NOT_FOUND', '历史版本不存在', 404)
        data = {**row.data, 'draft': target.get('body', ''),
                'revision': row.data.get('revision', 0) + 1,
                'restored_from': version}
        self.db.change(row, data)
        return dump(row)

    def archive_document(self, db, document_id, payload):
        row = self._document(db, document_id)
        self._check_version(row, payload)
        data = {**row.data, 'archived': bool(payload.get('archived', True))}
        self.db.change(row, data, status='archived' if data['archived'] else 'draft')
        return dump(row)

    # ---------------------------------------------------------------- 分镜
    def list_segments(self, db, episode_id):
        self._row(db, episode_id, 'drama_episode')
        return [dump(row) for row in alive(self.db.list(db, 'drama_segment', episode_id))]

    def create_segment(self, db, episode_id, payload):
        self._row(db, episode_id, 'drama_episode')
        scene_id = self._check_scene(db, payload.get('scene_id'), episode_id)
        existing = self.db.list(db, 'drama_segment', episode_id)
        no = payload.get('no')
        if no is None:
            no = max([x.data.get('no', 0) for x in existing] or [0]) + 1
        else:
            no = _int(no, 'no', minimum=1)
        duration = _int(payload.get('duration'), 'duration', default=5, minimum=1, maximum=10)
        row = self.db.add(db, 'drama_segment', {
            'no': no,
            'scene_id': scene_id,
            'duration': duration,
            'intro': _text(payload.get('intro'), 'intro'),
            'storyboard': _text(payload.get('storyboard'), 'storyboard'),
            'dialogue': _text(payload.get('dialogue'), 'dialogue'),
            'refs': payload.get('refs') or [],
            'workflow_profile_id': payload.get('workflow_profile_id') or '',
            'selected_prompt_id': payload.get('selected_prompt_id') or '',
        }, status=payload.get('status') or 'draft', parent=episode_id)
        return dump(row)

    def _check_scene(self, db, scene_id, episode_id):
        if not scene_id:
            return ''
        scene = self._row(db, scene_id, 'drama_scene')
        if scene.parent != episode_id:
            raise DramaError('SCOPE_MISMATCH', '场不属于指定集')
        return scene_id

    def update_segment(self, db, segment_id, payload):
        row = self._row(db, segment_id, 'drama_segment')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '分镜段已删除', 404)
        self._check_version(row, payload)
        data = {**row.data}
        if 'scene_id' in payload:
            data['scene_id'] = self._check_scene(db, payload.get('scene_id'), row.parent)
        for key in ('duration', 'intro', 'refs', 'selected_prompt_id', 'no',
                    'storyboard', 'dialogue', 'workflow_profile_id', 'video_status'):
            if key in payload:
                data[key] = payload[key]
        if 'duration' in data:
            data['duration'] = _int(data['duration'], 'duration', minimum=1, maximum=10)
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    def set_segment_refs(self, db, segment_id, payload):
        row = self._row(db, segment_id, 'drama_segment')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '分镜段已删除', 404)
        self._check_version(row, payload)
        refs = payload.get('refs')
        if not isinstance(refs, list):
            raise DramaError('INVALID_ARGUMENT', 'refs 必须是数组')
        data = {**row.data, 'refs': refs}
        self.db.change(row, data)
        return dump(row)

    def delete_segment(self, db, segment_id, payload):
        row = self._row(db, segment_id, 'drama_segment')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '分镜段已删除', 404)
        self._check_version(row, payload)
        prompts = alive(self.db.list(db, 'drama_prompt', segment_id))
        requests = [x for x in self.db.list(db, 'drama_asset_request')
                    if x.status != 'deleted' and segment_id in (x.data.get('segment_ids') or [])]
        videos = sum(len(x.data.get('videos') or []) for x in prompts)
        if not bool(payload.get('force')) and (prompts or videos):
            raise DramaError('REFERENCED',
                             '分镜段还有%d条提示词、%d条生成视频，如确认删除请带 force'
                             % (len(prompts), videos), 409)
        for prompt in prompts:
            self.db.change(prompt, {**prompt.data}, 'deleted')
        for request in requests:
            ids = [x for x in (request.data.get('segment_ids') or []) if x != segment_id]
            if ids:
                self.db.change(request, {**request.data, 'segment_ids': ids})
            else:
                self.db.change(request, {**request.data, 'segment_ids': []}, 'deleted')
        timeline = db.get(Entity, 'timeline-' + row.parent)
        removed = 0
        if timeline is not None and timeline.kind == 'drama_timeline':
            clips = dict((timeline.data or {}).get('clips') or {})
            if segment_id in clips:
                clips.pop(segment_id)
                removed = 1
                self.db.change(timeline, {**timeline.data, 'clips': clips})
        self.db.change(row, {**row.data}, 'deleted')
        return {'id': row.id, 'status': 'deleted', 'episode_id': row.parent,
                'prompts': len(prompts), 'asset_requests': len(requests),
                'timeline_clips': removed}

    def list_prompts(self, db, segment_id):
        segment = self._row(db, segment_id, 'drama_segment')
        if segment.status == 'deleted':
            return []
        return [dump(row) for row in alive(self.db.list(db, 'drama_prompt', segment_id))]

    def create_prompt(self, db, segment_id, payload):
        segment = self._row(db, segment_id, 'drama_segment')
        if segment.status == 'deleted':
            raise DramaError('NOT_FOUND', '分镜段已删除', 404)
        existing = alive(self.db.list(db, 'drama_prompt', segment_id))
        pid = payload.get('pid')
        if not pid:
            pid = chr(ord('A') + len(existing))
        if any(x.data.get('pid') == pid for x in existing):
            raise DramaError('INVALID_ARGUMENT', '提示词编号已存在：' + str(pid))
        row = self.db.add(db, 'drama_prompt', {
            'pid': pid,
            'intro': _text(payload.get('intro'), 'intro'),
            'prompt': _text(payload.get('prompt'), 'prompt'),
            'refs': payload.get('refs') or [],
            'slots': payload.get('slots') or {},
            'revision': 1,
        }, status=payload.get('status') or 'draft', parent=segment_id)
        return dump(row)

    def prompt_detail(self, db, prompt_id):
        return dump(self._row(db, prompt_id, 'drama_prompt'))

    def update_prompt(self, db, prompt_id, payload):
        row = self._row(db, prompt_id, 'drama_prompt')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '提示词已删除', 404)
        self._check_version(row, payload)
        self._check_revision(row, payload)
        before = {**row.data}
        data = {**row.data}
        changed = False
        if 'intro' in payload:
            data['intro'] = _text(payload.get('intro'), 'intro')
            changed = True
        if payload.get('operation'):
            text, lines = apply_line_edit(data.get('prompt', ''), payload['operation'], payload)
            data['prompt'] = text
            data['last_changed_lines'] = lines
            changed = True
        elif 'prompt' in payload:
            data['prompt'] = _text(payload.get('prompt'), 'prompt')
            data['last_changed_lines'] = []
            changed = True
        if 'refs' in payload:
            data['refs'] = payload['refs']
            changed = True
        if 'slots' in payload:
            changed = self._apply_prompt_slots(
                db, data, payload.get('slots'), self._project_of(db, row)) or changed
        if not changed:
            raise DramaError('INVALID_ARGUMENT', '没有要修改的内容')
        # 正文、介绍、引用或槽位任一变化都先把旧状态写入历史版本。
        if any(data.get(key) != before.get(key)
               for key in ('prompt', 'intro', 'refs', 'slots')):
            self._append_prompt_version(before, data)
        data['revision'] = data.get('revision', 0) + 1
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    def upload_prompt(self, db, prompt_id, payload, text):
        """整篇替换提示词正文，旧正文、引用和槽位先写入历史版本。"""
        row = self._row(db, prompt_id, 'drama_prompt')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '提示词已删除', 404)
        self._check_version(row, payload)
        self._check_revision(row, payload)
        before = {**row.data}
        data = {**row.data, 'prompt': text}
        self._append_prompt_version(before, data)
        data['revision'] = data.get('revision', 0) + 1
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    # ---------------------------------------------------------------- 提示词槽位与版本
    def _apply_prompt_slots(self, db, data, raw, project):
        """只写 ref_image_N / ref_audio_N；旧槽位素材留在历史版本，不在当前引用残留。"""
        if not isinstance(raw, dict):
            raise DramaError('INVALID_ARGUMENT', 'slots 必须是对象')
        before = dict(data.get('slots') or {})
        slots = dict(before)
        for name, asset_id in raw.items():
            slot = normalize_slot(name)
            if not SLOT_PATTERN.fullmatch(slot):
                raise DramaError('INVALID_ARGUMENT', '槽位名只能是 ref_image_N 或 ref_audio_N')
            if asset_id in (None, ''):
                slots.pop(slot, None)
                continue
            asset = self._row(db, asset_id, 'drama_asset')
            if asset.status == 'deleted':
                raise DramaError('NOT_FOUND', '素材已删除', 404)
            if project is None or asset.parent != project.id:
                raise DramaError('SCOPE_MISMATCH', '素材不属于当前项目')
            if not slot_asset_type_ok(slot, asset.data.get('type')):
                raise DramaError('SLOT_TYPE_MISMATCH', '槽位类型与素材类型不匹配')
            slots[slot] = asset_id
        used = set(slots.values())
        dropped = {asset_id for asset_id in before.values() if asset_id not in used}
        refs = [asset_id for asset_id in (data.get('refs') or []) if asset_id not in dropped]
        for asset_id in slots.values():
            if asset_id not in refs:
                refs.append(asset_id)
        data['slots'] = slots
        data['refs'] = refs
        return slots != before

    @staticmethod
    def _prompt_version(data):
        versions = list(data.get('versions') or [])
        number = max([v.get('v', 0) for v in versions] or [0]) + 1
        item = {'v': number, 'time': now_iso(), 'pid': data.get('pid'),
                'intro': data.get('intro', ''), 'prompt': data.get('prompt', ''),
                'refs': list(data.get('refs') or []),
                'slots': dict(data.get('slots') or {}),
                'revision': data.get('revision', 0)}
        return versions + [item], number

    def _append_prompt_version(self, source, target):
        versions, number = self._prompt_version(source)
        target['versions'] = versions
        target['version_no'] = number

    def set_prompt_slots(self, db, prompt_id, payload):
        row = self._row(db, prompt_id, 'drama_prompt')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '提示词已删除', 404)
        self._check_version(row, payload)
        self._check_revision(row, payload)
        before = {**row.data}
        data = {**row.data}
        if not self._apply_prompt_slots(
                db, data, payload.get('slots'), self._project_of(db, row)):
            return dump(row)
        self._append_prompt_version(before, data)
        data['revision'] = data.get('revision', 0) + 1
        self.db.change(row, data)
        return dump(row)

    def save_prompt_version(self, db, prompt_id, payload):
        row = self._row(db, prompt_id, 'drama_prompt')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '提示词已删除', 404)
        self._check_version(row, payload)
        data = {**row.data}
        versions, number = self._prompt_version(data)
        data['versions'] = versions
        data['version_no'] = number
        data['revision'] = data.get('revision', 0) + 1
        self.db.change(row, data)
        return dump(row)

    def prompt_revisions(self, db, prompt_id):
        row = self._row(db, prompt_id, 'drama_prompt')
        return {'prompt_id': row.id, 'revisions': row.data.get('versions') or []}

    def restore_prompt(self, db, prompt_id, payload):
        row = self._row(db, prompt_id, 'drama_prompt')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '提示词已删除', 404)
        self._check_version(row, payload)
        version = payload.get('v')
        target = next((x for x in (row.data.get('versions') or [])
                       if x.get('v') == version), None)
        if target is None:
            raise DramaError('NOT_FOUND', '历史版本不存在', 404)
        data = {**row.data}
        for key in ('prompt', 'intro', 'refs', 'slots'):
            if key in target:
                data[key] = target[key]
        data['revision'] = data.get('revision', 0) + 1
        data['restored_from'] = version
        self.db.change(row, data)
        return dump(row)

    def delete_prompt(self, db, prompt_id, payload):
        row = self._row(db, prompt_id, 'drama_prompt')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '提示词已删除', 404)
        self._check_version(row, payload)
        force = bool(payload.get('force'))
        segment = self._row(db, row.parent, 'drama_segment')
        selected = segment.data.get('selected_prompt_id') == row.id
        videos = row.data.get('videos') or []
        if not force and (videos or selected):
            reason = '提示词已有生成视频' if videos else '提示词是当前选中项'
            raise DramaError('REFERENCED', reason + '，如确认删除请带 force', 409)
        next_selected = segment.data.get('selected_prompt_id') or ''
        if selected:
            others = [x for x in alive(self.db.list(db, 'drama_prompt', segment.id))
                      if x.id != row.id]
            next_selected = others[0].id if others else ''
            self.db.change(segment, {**segment.data, 'selected_prompt_id': next_selected})
        self.db.change(row, {**row.data}, 'deleted')
        return {'id': row.id, 'status': 'deleted', 'segment_id': segment.id,
                'selected_prompt_id': next_selected}

    def select_prompt(self, db, segment_id, payload):
        segment = self._row(db, segment_id, 'drama_segment')
        if segment.status == 'deleted':
            raise DramaError('NOT_FOUND', '分镜段已删除', 404)
        pid = _text(payload.get('pid'), 'pid', required=True)
        prompts = alive(self.db.list(db, 'drama_prompt', segment_id))
        target = next((x for x in prompts if x.data.get('pid') == pid), None)
        if target is None:
            raise DramaError('NOT_FOUND', '提示词不存在', 404)
        for item in prompts:
            self.db.change(item, {**item.data, 'selected': item.id == target.id})
        self.db.change(segment, {**segment.data, 'selected_prompt_id': target.id}, status='selected')
        return {'segment': dump(segment), 'prompt': dump(target)}

    # ---------------------------------------------------------------- 素材需求
    def list_asset_requests(self, db, segment_id=None, project_id=None):
        rows = self.db.list(db, 'drama_asset_request')
        if segment_id:
            rows = [x for x in rows if segment_id in (x.data.get('segment_ids') or [])]
        elif project_id:
            rows = [x for x in rows if x.data.get('project_id') == project_id]
        return [dump(x) for x in rows]

    def create_asset_request(self, db, segment_id, payload):
        segment = self._row(db, segment_id, 'drama_segment')
        project = self._project_of(db, segment)
        segment_ids = payload.get('segment_ids') or [segment_id]
        if segment_id not in segment_ids:
            segment_ids = [segment_id, *segment_ids]
        for sid in segment_ids:
            target = self._row(db, sid, 'drama_segment')
            if target.status == 'deleted':
                raise DramaError('NOT_FOUND', '分镜段已删除', 404)
        slot = _text(payload.get('slot'), 'slot', required=True)
        rtype = _text(payload.get('type'), 'type', required=True)
        row = self.db.add(db, 'drama_asset_request', {
            'project_id': project.id if project else '',
            'episode_id': segment.parent,
            'segment_ids': segment_ids,
            'prompt_ids': payload.get('prompt_ids') or [],
            'slot': slot,
            'type': rtype,
            'need': _text(payload.get('need'), 'need', required=True),
            'desc': _text(payload.get('desc'), 'desc', required=True),
            'priority': payload.get('priority') or 'must',
            'asset_id': '',
        }, status=payload.get('status') or 'pending', parent=segment_id)
        return dump(row)

    def _asset_request(self, db, request_id):
        return self._row(db, request_id, 'drama_asset_request')

    def update_asset_request(self, db, request_id, payload):
        row = self._asset_request(db, request_id)
        self._check_version(row, payload)
        data = {**row.data}
        for key in ('slot', 'type', 'need', 'desc', 'priority', 'prompt_ids', 'segment_ids'):
            if key in payload:
                data[key] = payload[key]
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    def cancel_asset_request(self, db, request_id, payload):
        row = self._asset_request(db, request_id)
        self._check_version(row, payload)
        self.db.change(row, {**row.data, 'asset_id': ''}, status='ignored')
        return dump(row)

    def bind_asset(self, db, request_id, payload):
        row = self._asset_request(db, request_id)
        self._check_version(row, payload)
        asset_id = _text(payload.get('asset_id'), 'asset_id', required=True)
        asset = self._row(db, asset_id, 'drama_asset')
        if asset.status == 'deleted':
            raise DramaError('NOT_FOUND', '素材已删除', 404)
        slot = row.data.get('slot', '')
        slot_key = normalize_slot(slot)
        if slot_key.startswith('ref_image_') and asset.data.get('type') not in IMAGE_ASSET_TYPES:
            raise DramaError('SLOT_TYPE_MISMATCH', '图片槽位不能绑定声音素材')
        if slot_key.startswith('ref_audio_') and asset.data.get('type') != '声音':
            raise DramaError('SLOT_TYPE_MISMATCH', '声音槽位不能绑定图片素材')
        data = {**row.data, 'asset_id': asset_id}
        self.db.change(row, data, status='uploaded')
        return dump(row)

    def apply_asset_request(self, db, request_id, payload):
        row = self._asset_request(db, request_id)
        self._check_version(row, payload)
        if row.status not in ('uploaded', 'applied'):
            raise DramaError('REQUEST_STATE_INVALID', '素材还没有上传，不能应用')
        asset_id = row.data.get('asset_id')
        if not asset_id:
            raise DramaError('REQUEST_STATE_INVALID', '需求没有绑定素材')
        slot = row.data.get('slot')
        slot_key = normalize_slot(slot)
        applied = []
        for segment_id in row.data.get('segment_ids') or []:
            prompts = alive(self.db.list(db, 'drama_prompt', segment_id))
            for prompt in prompts:
                if row.data.get('prompt_ids') and prompt.data.get('pid') not in row.data['prompt_ids']:
                    continue
                refs = list(prompt.data.get('refs') or [])
                if asset_id not in refs:
                    refs.append(asset_id)
                slots = {**(prompt.data.get('slots') or {}), slot_key: asset_id}
                has_video = bool(prompt.data.get('videos') or prompt.data.get('video_asset_id'))
                extra = {}
                if has_video:
                    # 已生成过的段只提示重跑，不自动替换已有视频。
                    extra = {'rerun_suggested': True, 'rerun_reason': '素材已更新',
                             'rerun_suggested_at': now_iso()}
                self.db.change(prompt, {**prompt.data, 'refs': refs, 'slots': slots,
                                        'revision': prompt.data.get('revision', 0) + 1,
                                        **extra})
                applied.append({'segment_id': segment_id, 'prompt_id': prompt.id,
                                'pid': prompt.data.get('pid'),
                                'rerun_suggested': has_video})
        data = {**row.data, 'applied_prompts': applied}
        self.db.change(row, data, status='applied')
        return {'request': dump(row), 'applied': applied}

    def replace_asset_request(self, db, request_id, payload):
        self.bind_asset(db, request_id, payload)
        return self.apply_asset_request(db, request_id, payload)

    # ---------------------------------------------------------------- 角色与素材
    def list_roles(self, db, project_id):
        self._require_project(db, project_id)
        assets = {x.id: x for x in self.db.list(db, 'drama_asset', project_id)}
        result = []
        for row in self.db.list(db, 'drama_role', project_id):
            item = dump(row)
            refs = []
            for asset_id in row.data.get('ref_images') or []:
                asset = assets.get(asset_id)
                if asset:
                    refs.append({'id': asset.id, 'name': asset.data.get('name'),
                                 'type': asset.data.get('type'),
                                 'has_file': bool(asset.data.get('media_key') or asset.data.get('media_id')),
                                 'file': '/api/drama/assets/%s/file' % asset.id})
            item['ref_assets'] = refs
            voice_id = row.data.get('voice_id') or ''
            voice = assets.get(voice_id) if voice_id else None
            item['voice_asset'] = ({'id': voice.id, 'name': voice.data.get('name'),
                                    'file': '/api/drama/assets/%s/file' % voice.id}
                                   if voice else None)
            result.append(item)
        return result

    def create_role(self, db, project_id, payload):
        self._require_project(db, project_id)
        name = _text(payload.get('name'), 'name', required=True)
        self._check_asset_refs(db, payload.get('ref_images'), project_id)
        self._check_asset_refs(db, [payload.get('voice_id')] if payload.get('voice_id') else [], project_id)
        row = self.db.add(db, 'drama_role', {
            'name': name,
            'kind': payload.get('kind') or 'supporting',
            'linked_avatar_id': payload.get('linked_avatar_id') or '',
            'voice': payload.get('voice') or '',
            'voice_id': payload.get('voice_id') or '',
            'desc': _text(payload.get('desc'), 'desc'),
            'appearance': _text(payload.get('appearance'), 'appearance'),
            'costume': _text(payload.get('costume'), 'costume'),
            'tags': payload.get('tags') or [],
            'ref_images': payload.get('ref_images') or [],
        }, status=payload.get('status') or 'active', parent=project_id)
        return dump(row)

    def _check_asset_refs(self, db, asset_ids, project_id):
        for asset_id in asset_ids or []:
            asset = self._row(db, asset_id, 'drama_asset')
            if asset.parent != project_id:
                raise DramaError('SCOPE_MISMATCH', '素材不属于指定项目')

    def update_role(self, db, role_id, payload):
        row = self._row(db, role_id, 'drama_role')
        self._check_version(row, payload)
        data = {**row.data}
        for key in ROLE_FIELDS:
            if key in payload:
                data[key] = payload[key]
        if 'name' in payload:
            data['name'] = _text(payload.get('name'), 'name', required=True)
        if 'ref_images' in payload:
            self._check_asset_refs(db, payload.get('ref_images'), row.parent)
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    def promote_role(self, db, role_id, payload=None):
        """把短剧角色显式提升为直播数字人，并在数字人档案里记录来源角色。"""
        role = self._row(db, role_id, 'drama_role')
        if role.status == 'deleted':
            raise DramaError('NOT_FOUND', '角色已删除', 404)
        existing_id = role.data.get('linked_avatar_id') or ''
        if existing_id:
            avatar = db.get(Entity, existing_id)
            if avatar is not None and avatar.kind == 'avatar':
                raise DramaError('ALREADY_PROMOTED', '角色已关联数字人', 409)
        if self.service.active(db):
            raise DramaError('LIVE_ACTIVE', '直播运行中不能新建数字人', 409)
        name = role.data.get('name') or ''
        if not name:
            raise DramaError('INVALID_ARGUMENT', '角色还没有名称')
        if any(row.data.get('name') == name for row in self.db.list(db, 'avatar')):
            raise DramaError('DUPLICATE', '数字人名称已存在', 409)
        from ..schemas import Avatar
        tts = db.get(Entity, 'tts')
        try:
            data = Avatar(name=name, persona=role.data.get('desc') or '',
                          voice=role.data.get('voice') or '',
                          voice_service_version=tts.version if tts else 1).model_dump()
        except Exception:
            raise DramaError('INVALID_ARGUMENT', '角色名称、人设或音色不符合数字人限制') from None
        data.update({'source_role_id': role.id, 'source_project_id': role.parent,
                     'source_role_name': name})
        avatar = self.service.db.add(db, 'avatar', data, id='avatar-' + uid()[:12])
        self.service.db.add(db, 'pose', {'name': '自然正面', 'reference': None,
                                         'avatar_id': avatar.id}, id='P' + uid()[:12])
        self.db.change(role, {**role.data, 'linked_avatar_id': avatar.id})
        self.service.db.event(db, 'avatar.created', {
            'avatar_id': avatar.id, 'name': name,
            'source_role_id': role.id, 'source_project_id': role.parent})
        return {'created': True, 'avatar': dump(avatar), 'role': dump(role)}

    def _asset_references(self, db, project_id):
        references = {}
        for episode in self.db.list(db, 'drama_episode', project_id):
            segments = {x.id: x for x in alive(self.db.list(db, 'drama_segment', episode.id))}
            for segment_id, segment in segments.items():
                for prompt in alive(self.db.list(db, 'drama_prompt', segment_id)):
                    for asset_id in prompt.data.get('refs') or []:
                        references.setdefault(asset_id, []).append({
                            'episode_id': episode.id, 'episode_no': episode.data.get('no'),
                            'segment_id': segment_id, 'segment_no': segment.data.get('no'),
                            'prompt_id': prompt.id, 'pid': prompt.data.get('pid')})
        return references

    def list_assets(self, db, project_id):
        self._require_project(db, project_id)
        references = self._asset_references(db, project_id)
        result = []
        for row in self.db.list(db, 'drama_asset', project_id):
            # 生成镜头属于分镜结果，不进入素材库；残留的旧字段也不再展示。
            if row.status == 'deleted' or row.data.get('type') == '视频':
                continue
            item = dump(row)
            item.pop('cat2', None)
            item['references'] = references.get(row.id, [])
            item['has_file'] = bool(row.data.get('media_key') or row.data.get('media_id'))
            result.append(item)
        return result

    def _role_names(self, db, project_id):
        return {row.data.get('name') for row in self.db.list(db, 'drama_role', project_id)
                if row.status != 'deleted' and row.data.get('name')}

    def _validate_asset(self, db, project_id, data):
        """按素材类型校验所属和一级分类，避免模型读到错配素材。"""
        kind = data.get('type') or ''
        cat1 = data.get('cat1') or ''
        owner = data.get('owner') or ''
        if kind not in ASSET_TYPES:
            raise DramaError('INVALID_ARGUMENT', '素材类型只能是人物参考、场景、道具或声音')
        if not cat1:
            raise DramaError('INVALID_ARGUMENT', '素材必须填写一级分类')
        allowed = ASSET_CATEGORIES.get(kind, ())
        if allowed and cat1 not in allowed:
            raise DramaError('INVALID_ARGUMENT', kind + '的分类只能是' + '、'.join(allowed))
        roles = self._role_names(db, project_id)
        if kind == '场景':
            if owner:
                raise DramaError('INVALID_ARGUMENT', '场景参考不设置所属')
            return
        if kind in ('人物参考', '道具') and not owner:
            raise DramaError('INVALID_ARGUMENT', kind + '必须选择所属角色')
        if kind == '声音' and cat1 == '角色声音' and not owner:
            raise DramaError('INVALID_ARGUMENT', '角色声音必须选择所属角色')
        if kind in ('人物参考', '道具') or (kind == '声音' and cat1 == '角色声音'):
            if owner not in roles:
                raise DramaError('INVALID_ARGUMENT', '所属角色不在本项目或已删除')

    def create_asset(self, db, project_id, payload):
        self._require_project(db, project_id)
        data = {
            'type': _text(payload.get('type'), 'type', required=True),
            'name': _text(payload.get('name'), 'name', required=True),
            'owner': payload.get('owner') or '',
            'cat1': payload.get('cat1') or '',
            'desc': _text(payload.get('desc'), 'desc', required=True),
            'use': payload.get('use') or '',
            'media_id': payload.get('media_id') or '',
            'media_key': payload.get('media_key') or '',
            'input_name': payload.get('input_name') or '',
        }
        self._validate_asset(db, project_id, data)
        row = self.db.add(db, 'drama_asset', data,
                          status=payload.get('status') or 'active', parent=project_id)
        return dump(row)

    def update_asset(self, db, asset_id, payload):
        row = self._row(db, asset_id, 'drama_asset')
        self._check_version(row, payload)
        data = {**row.data}
        for key in ASSET_FIELDS:
            if key in payload:
                data[key] = payload[key]
        data.pop('cat2', None)
        if any(key in payload for key in ('type', 'owner', 'cat1')):
            self._validate_asset(db, row.parent, data)
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    def delete_asset(self, db, asset_id, payload=None):
        """软删除素材；仍被分镜提示词或角色引用时先拒绝，避免留下悬空引用。"""
        row = self._row(db, asset_id, 'drama_asset')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '素材已删除', 404)
        self._check_version(row, payload or {})
        prompts = self._asset_references(db, row.parent).get(asset_id) or []
        roles = [x.data.get('name') for x in self.db.list(db, 'drama_role', row.parent)
                 if x.status != 'deleted'
                 and (asset_id in (x.data.get('ref_images') or []) or x.data.get('voice_id') == asset_id)]
        if prompts or roles:
            parts = []
            if prompts:
                parts.append('已绑定的%d条提示词' % len(prompts))
            if roles:
                parts.append('角色：' + '、'.join(name for name in roles if name))
            raise DramaError('REFERENCED', '素材仍被' + '，'.join(parts) + '引用，请先解除引用再删除', 409)
        self.db.change(row, {**row.data}, 'deleted')
        return {'id': row.id, 'status': 'deleted'}

    # ---------------------------------------------------------------- 场景大类
    def list_scene_categories(self, db, project_id):
        self._require_project(db, project_id)
        return [dump(x) for x in self.db.list(db, 'drama_scene_category', project_id)
                if x.status != 'deleted']

    def create_scene_category(self, db, project_id, payload):
        self._require_project(db, project_id)
        name = _text(payload.get('name'), 'name', required=True)
        existing = [x for x in self.db.list(db, 'drama_scene_category', project_id)
                    if x.status != 'deleted' and x.data.get('name') == name]
        if existing:
            raise DramaError('DUPLICATE', '场景大类已存在')
        row = self.db.add(db, 'drama_scene_category', {'name': name},
                          'active', parent=project_id)
        return dump(row)

    def update_scene_category(self, db, category_id, payload):
        row = self._row(db, category_id, 'drama_scene_category')
        self._check_version(row, payload)
        data = {**row.data}
        if 'name' in payload:
            data['name'] = _text(payload.get('name'), 'name', required=True)
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    def delete_scene_category(self, db, category_id):
        row = self._row(db, category_id, 'drama_scene_category')
        self.db.change(row, {**row.data}, 'deleted')
        return {'id': row.id, 'status': 'deleted'}

    # ---------------------------------------------------------------- 知识库
    def _sync_rule_bindings(self, db, knowledge_id, scope):
        """规则的适用剧目就是可读取范围；通用绑定全部现有项目。"""
        projects = [row.id for row in self.db.list(db, 'drama_project')
                    if row.status != 'deleted']
        project_ids = set(projects)
        target = project_ids if not scope or '通用' in scope else {
            item for item in scope if item in project_ids}
        bindings = {row.parent: row for row in self.db.list(db, 'drama_binding')
                    if row.data.get('knowledge_id') == knowledge_id}
        for project_id in target:
            row = bindings.get(project_id)
            if row is None:
                self.db.add(db, 'drama_binding', {'knowledge_id': knowledge_id},
                            'active', parent=project_id)
            elif row.status == 'deleted':
                self.db.change(row, {**row.data}, 'active')
        for project_id, row in bindings.items():
            if project_id not in target and row.status != 'deleted':
                self.db.change(row, {**row.data}, 'deleted')

    def _bound_ids(self, db, project_id):
        return {x.data.get('knowledge_id') for x in self.db.list(db, 'drama_binding', project_id)
                if x.status != 'deleted'}

    def list_knowledge(self, db, kind=None, project_id=None):
        rows = alive(self.db.list(db, 'drama_knowledge_item'))
        if kind:
            rows = [x for x in rows if x.data.get('kind') == kind]
        if project_id:
            self._require_project(db, project_id)
            bound = self._bound_ids(db, project_id)
            rows = [x for x in rows if x.id in bound]
        return [{**dump(x), 'type': x.data.get('type')
                 or ('其他规则' if x.data.get('kind') == 'rule' else ''),
                 'tasks': normalize_tasks(x.data.get('tasks')),
                 'timing': normalize_timing(x.data.get('timing'))} for x in rows]

    def create_knowledge(self, db, payload):
        kind = payload.get('kind') or 'rule'
        if kind not in ('rule', 'reference'):
            raise DramaError('INVALID_ARGUMENT', 'kind 只能是 rule 或 reference')
        timing = normalize_timing(payload.get('timing'))
        if timing and timing not in KNOWLEDGE_TIMINGS:
            raise DramaError('INVALID_ARGUMENT', '读取时机不在允许范围')
        data = {
            'kind': kind,
            'title': _text(payload.get('title'), 'title', required=True),
            'body': _text(payload.get('body'), 'body'),
            'scope': normalize_scope(self.service, db, payload.get('scope')),
            'tasks': normalize_tasks(payload.get('tasks')),
            'timing': normalize_timing(payload.get('timing')),
            'read': payload.get('read') or 'full',
            'priority': payload.get('priority') or 2,
            'revision': 1,
            'versions': [],
        }
        knowledge_id = uid()
        if kind == 'rule':
            rule_type = str(payload.get('type') or '其他规则')
            if rule_type not in RULE_TYPES:
                raise DramaError('INVALID_ARGUMENT', '规则类型只能是 skill 或其他规则')
            data['type'] = rule_type
            if rule_type == 'skill':
                skill_id = str(payload.get('skill_id') or knowledge_id).strip()
                self._check_skill_id(db, skill_id)
                data['skill_id'] = skill_id
                files = payload.get('files')
                if files is not None:
                    if not isinstance(files, list):
                        raise DramaError('INVALID_ARGUMENT', 'files 必须是数组')
                    data['files'] = [{**item} for item in files]
        row = self.db.add(db, 'drama_knowledge_item', data,
                          status=payload.get('status') or 'active', id=knowledge_id)
        if kind == 'rule' and data.get('type') != 'skill':
            self._sync_rule_bindings(db, row.id, data.get('scope') or [])
        elif kind != 'rule' and payload.get('project_id'):
            self.bind_knowledge(db, payload['project_id'], {'knowledge_id': row.id})
        return dump(row)

    def _check_skill_id(self, db, skill_id, current_id=None):
        """技能编号用于 MCP skill 工具定位，必须唯一且不含路径字符。"""
        if not SKILL_ID_PATTERN.fullmatch(skill_id or ''):
            raise DramaError('INVALID_ARGUMENT', '技能编号只能包含字母、数字、短横线或下划线')
        for row in alive(self.db.list(db, 'drama_knowledge_item')):
            if (row.id != current_id and row.data.get('type') == 'skill'
                    and row.data.get('skill_id') == skill_id):
                raise DramaError('DUPLICATE', '技能编号已存在')

    def update_knowledge(self, db, knowledge_id, payload):
        row = self._row(db, knowledge_id, 'drama_knowledge_item')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '知识条目已删除', 404)
        self._check_version(row, payload)
        self._check_revision(row, payload)
        data = {**row.data}
        if 'title' in payload:
            data['title'] = _text(payload.get('title'), 'title', required=True)
        if payload.get('operation'):
            text, changed = apply_line_edit(data.get('body', ''), payload['operation'], payload)
            data['body'] = text
            data['last_changed_lines'] = changed
        elif 'body' in payload:
            data['body'] = _text(payload.get('body'), 'body')
            data['last_changed_lines'] = []
        if 'scope' in payload:
            data['scope'] = normalize_scope(self.service, db, payload['scope'])
        if 'tasks' in payload:
            data['tasks'] = normalize_tasks(payload['tasks'])
        if 'timing' in payload:
            data['timing'] = normalize_timing(payload['timing'])
        for key in ('read', 'priority'):
            if key in payload:
                data[key] = payload[key]
        if 'type' in payload and row.data.get('kind') == 'rule':
            rule_type = str(payload.get('type') or '').strip()
            if rule_type not in RULE_TYPES:
                raise DramaError('INVALID_ARGUMENT', '规则类型只能是 skill 或其他规则')
            data['type'] = rule_type
            if rule_type == 'skill':
                skill_id = str(data.get('skill_id') or row.id).strip()
                self._check_skill_id(db, skill_id, row.id)
                data['skill_id'] = skill_id
            else:
                data.pop('skill_id', None)
        if 'skill_id' in payload and data.get('type') == 'skill':
            skill_id = str(payload.get('skill_id') or '').strip() or str(data.get('skill_id') or row.id)
            self._check_skill_id(db, skill_id, row.id)
            data['skill_id'] = skill_id
        if data.get('timing') and data['timing'] not in KNOWLEDGE_TIMINGS:
            raise DramaError('INVALID_ARGUMENT', '读取时机不在允许范围')
        if not (payload.get('operation') or 'body' in payload or 'title' in payload
                or any(key in payload for key in
                       ('scope', 'tasks', 'timing', 'read', 'priority', 'type', 'skill_id'))):
            raise DramaError('INVALID_ARGUMENT', '没有要修改的内容')
        data['revision'] = data.get('revision', 1) + 1
        if payload.get('save'):
            versions, number = knowledge_version(data, 'save')
            data['versions'] = versions
            data['version_no'] = number
        self.db.change(row, data, status=payload.get('status'))
        if data.get('kind') == 'rule' and data.get('type') != 'skill':
            self._sync_rule_bindings(db, row.id, data.get('scope') or [])
        return dump(row)

    def upload_knowledge(self, db, knowledge_id, payload, text):
        """整篇替换规则、参考资料或参考库正文，替换前的内容存成历史版本。"""
        row = self._row(db, knowledge_id, 'drama_knowledge_item')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '知识条目已删除', 404)
        self._check_version(row, payload)
        self._check_revision(row, payload)
        data = {**row.data}
        versions, number = knowledge_version(data, 'upload')
        data['versions'] = versions
        data['version_no'] = number
        data['body'] = text
        data['revision'] = data.get('revision', 1) + 1
        if data.get('segments') is not None:
            from .reference import sync_segments
            data['segments'] = sync_segments(data.get('segments'), text)
        self.db.change(row, data, status=payload.get('status'))
        if data.get('kind') == 'rule' and data.get('type') != 'skill':
            self._sync_rule_bindings(db, row.id, data.get('scope') or [])
        return dump(row)

    def restore_knowledge(self, db, knowledge_id, payload):
        """整条恢复到指定历史版本，标题、正文、范围、任务、时机、读取方式和优先级一起回退。"""
        row = self._row(db, knowledge_id, 'drama_knowledge_item')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '知识条目已删除', 404)
        self._check_version(row, payload)
        version = payload.get('v')
        target = next((item for item in (row.data.get('versions') or [])
                       if item.get('v') == version), None)
        if target is None:
            raise DramaError('NOT_FOUND', '历史版本不存在', 404)
        data = {**row.data}
        for key in ('title', 'body', 'type', 'source_refs', 'scope', 'tasks',
                    'timing', 'read', 'priority'):
            if key in target:
                data[key] = target[key]
        if data.get('segments') is not None:
            from .reference import sync_segments
            data['segments'] = sync_segments(data.get('segments'), data.get('body') or '')
        data['revision'] = data.get('revision', 1) + 1
        data['restored_from'] = version
        self.db.change(row, data)
        if data.get('kind') == 'rule' and data.get('type') != 'skill':
            self._sync_rule_bindings(db, row.id, data.get('scope') or [])
        return dump(row)

    def knowledge_revisions(self, db, knowledge_id):
        row = self._row(db, knowledge_id, 'drama_knowledge_item')
        return {'knowledge_id': row.id,
                'revisions': [{key: item.get(key) for key in
                               ('v', 'time', 'title', 'revision')}
                              for item in (row.data.get('versions') or [])]}

    def delete_knowledge(self, db, knowledge_id, payload):
        row = self._row(db, knowledge_id, 'drama_knowledge_item')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '知识条目已删除', 404)
        self._check_version(row, payload)
        if row.data.get('kind') == 'rule':
            for binding in self.db.list(db, 'drama_binding'):
                if binding.data.get('knowledge_id') == knowledge_id and binding.status != 'deleted':
                    self.db.change(binding, {**binding.data}, 'deleted')
        else:
            projects = self.knowledge_bindings(db, knowledge_id)
            if projects:
                names = '、'.join(x.get('name') or x['id'] for x in projects)
                raise DramaError('REFERENCED', '知识条目已绑定项目：' + names + '，请先解绑', 409)
        self.db.change(row, {**row.data}, 'deleted')
        return {'id': row.id, 'status': 'deleted'}

    def knowledge_bindings(self, db, knowledge_id):
        self._row(db, knowledge_id, 'drama_knowledge_item')
        rows = [x for x in self.db.list(db, 'drama_binding')
                if x.data.get('knowledge_id') == knowledge_id and x.status != 'deleted']
        projects = []
        for binding in rows:
            project = db.get(Entity, binding.parent)
            if project is not None:
                projects.append({'id': project.id, 'name': project.data.get('name'),
                                 'binding_id': binding.id})
        return projects

    def bind_knowledge(self, db, project_id, payload):
        self._require_project(db, project_id)
        knowledge_id = _text(payload.get('knowledge_id'), 'knowledge_id', required=True)
        knowledge = self._row(db, knowledge_id, 'drama_knowledge_item')
        if knowledge.status == 'deleted':
            raise DramaError('NOT_FOUND', '知识条目已删除', 404)
        created = []
        for target in [project_id, *(payload.get('project_ids') or [])]:
            self._require_project(db, target)
            existing = [x for x in self.db.list(db, 'drama_binding', target)
                        if x.data.get('knowledge_id') == knowledge_id]
            active = next((x for x in existing if x.status != 'deleted'), None)
            if active:
                created.append(dump(active))
                continue
            deleted = next((x for x in existing if x.status == 'deleted'), None)
            if deleted:
                self.db.change(deleted, {**deleted.data}, 'active')
                created.append(dump(deleted))
                continue
            row = self.db.add(db, 'drama_binding', {'knowledge_id': knowledge_id},
                              status='active', parent=target)
            created.append(dump(row))
        return created[0] if len(created) == 1 else {'bindings': created}

    def unbind_knowledge(self, db, project_id, knowledge_id):
        self._require_project(db, project_id)
        rows = [x for x in self.db.list(db, 'drama_binding', project_id)
                if x.data.get('knowledge_id') == knowledge_id]
        if not rows:
            raise DramaError('NOT_FOUND', '该知识条目没有绑定到此项目', 404)
        for row in rows:
            self.db.change(row, {**row.data}, 'deleted')
        return {'project_id': project_id, 'knowledge_id': knowledge_id, 'status': 'deleted'}

    # ---------------------------------------------------------------- 工作流档案
    def list_workflow_profiles(self, db):
        return [dump(x) for x in self.db.list(db, 'drama_workflow_profile')
                if x.status != 'deleted']

    def _profile(self, db, profile_id):
        return self._row(db, profile_id, 'drama_workflow_profile')

    def create_workflow_profile(self, db, payload):
        stages = payload.get('stages')
        if not isinstance(stages, list) or not stages:
            raise DramaError('INVALID_ARGUMENT', '工作流档案至少需要一个阶段')
        row = self.db.add(db, 'drama_workflow_profile', {
            'name': _text(payload.get('name'), 'name', required=True),
            'model': _text(payload.get('model'), 'model'),
            'stages': stages,
            'shared_params': payload.get('shared_params') or {},
            'chunk_rule': payload.get('chunk_rule') or
                          {'1-5': 1, '6': 2, '7': 2, '8-10': 3},
            'notes': _text(payload.get('notes'), 'notes'),
            'revision': 1,
        }, status=payload.get('status') or 'active')
        return dump(row)

    def update_workflow_profile(self, db, profile_id, payload):
        row = self._profile(db, profile_id)
        self._check_version(row, payload)
        data = {**row.data}
        for key in ('name', 'model', 'stages', 'shared_params', 'chunk_rule', 'notes'):
            if key in payload:
                data[key] = payload[key]
        if 'stages' in payload and not payload['stages']:
            raise DramaError('INVALID_ARGUMENT', '工作流档案至少需要一个阶段')
        data['revision'] = data.get('revision', 1) + 1
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    def delete_workflow_profile(self, db, profile_id):
        row = self._profile(db, profile_id)
        self.db.change(row, {**row.data}, 'deleted')
        return {'id': row.id, 'status': 'deleted'}

    # ---------------------------------------------------------------- 运行模式
    def get_mode(self, db):
        row = db.get(Entity, 'drama_mode')
        if row is None:
            return {'mode': 'IDLE', 'reason': '', 'updated_at': ''}
        return {'mode': row.status if row.status in RUN_MODES else 'IDLE',
                'reason': row.data.get('reason', ''),
                'updated_at': row.data.get('updated_at', '')}

    def set_mode(self, db, payload):
        mode = payload.get('mode')
        if mode not in RUN_MODES:
            raise DramaError('INVALID_ARGUMENT', '运行模式只能是 IDLE、LIVE、DRAMA 或 MAINTENANCE')
        if mode == 'DRAMA' and self.service.active(db):
            raise DramaError('LIVE_ACTIVE', '直播运行中，不能进入短剧生产模式', 409)
        data = {'reason': _text(payload.get('reason'), 'reason'), 'updated_at': now_iso()}
        row = db.get(Entity, 'drama_mode')
        if row is None:
            row = self.db.add(db, 'drama_mode', data, mode, id='drama_mode')
        else:
            self.db.change(row, {**row.data, **data}, mode)
        return {'mode': mode, **data}
