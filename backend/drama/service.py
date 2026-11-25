"""短剧领域服务：项目、集、文档、分镜、提示词、素材需求和知识库。

数据落在现有 entities 表，按 drama_* kind 区分；不修改直播业务数据。
本模块只做业务编排和版本控制，不直接操作 ComfyUI 或外部剪辑。
"""
from datetime import datetime, timedelta, timezone
import re

from ..database import Entity, dump, uid
from . import rules

TZ = timezone(timedelta(hours=8))
DOC_TYPES = ('script', 'director_design', 'storyboard', 'handover', 'setting', 'character',
             'world', 'character_visual', 'plot_plan', 'operations', 'decision', 'research',
             'director_analysis')
DOC_TYPE_ALIASES = {'director': 'director_design'}
# 文档归属：scope=episode 集内 / project 项目全局；旧文档没有 scope 时按项目全局。
DOC_SCOPES = ('episode', 'project')
SCOPE_LABELS = {'episode': '集内', 'project': '项目全局'}
# 阶段候选文档是审核对象与上游事实，不允许停用。
STAGE_DOC_TYPES = ('script', 'director_design', 'storyboard')


def doc_enabled(data):
    """文档启用状态归一化：只有显式 False 停用；旧数据缺字段一律视为启用。"""
    return (data or {}).get('enabled') is not False


def enabled_view(data):
    """对外返回补启用状态与中文标签。"""
    enabled = doc_enabled(data)
    return {'enabled': enabled, 'enabled_label': '启用' if enabled else '已停用'}


def rule_enabled(data):
    """规则条目启用状态归一化；技能条目继续用 skill_status，不用本字段。"""
    return (data or {}).get('enabled') is not False


IMAGE_ASSET_TYPES = ('人物参考', '场景', '道具', '姿态')
ASSET_TYPES = ('人物参考', '场景', '道具', '声音')
ASSET_CATEGORIES = {
    '人物参考': ('角色定妆',),
    '道具': ('角色道具', '剧情道具', '场景道具'),
    '声音': ('角色声音', '配音', '其他声音'),
}
REQUEST_STATES = ('pending', 'uploaded', 'applied', 'resolved', 'merged', 'ignored', 'deleted')
REQUEST_DONE = ('applied', 'resolved', 'merged', 'ignored', 'deleted')
PROJECT_FORMATS = ('横屏', '竖屏')
# 项目级画面风格：写实或 3D 建模（3D 动画渲染质感），人物、场景、道具共用同一档。
PROJECT_IMAGE_STYLES = ('realistic', 'render3d')
PROJECT_IMAGE_STYLE_LABELS = {'realistic': '写实', 'render3d': '3D 建模'}
RUN_MODES = ('IDLE', 'LIVE', 'DRAMA', 'MAINTENANCE')
GEN_MODES = ('text_to_image', 'image_to_image', 'reference_to_image')
GEN_MODE_LABELS = {'text_to_image': '文生图', 'image_to_image': '图生图',
                   'reference_to_image': '参考生图'}
# 素材需求只登记角色声线和配音；配乐、底声、音效和同步事件声走声音设计或视频提示词。
REQUEST_SOUND_CATEGORIES = ('角色声音', '配音')
KNOWLEDGE_TIMINGS = ('创作前必读', '执行前必读', '按需参考', '交付前检查')
# 重要坑位：知识条目的 type 只允许 skill 或其他规则。页面上的“最后检查”是分类展示，
# 不是这里的枚举值；不要为了页面改叫法而把“最后检查”加进 RULE_TYPES。
RULE_TYPES = ('skill', '其他规则')
# Skill 状态只在清单读取时使用；行状态仍由实体 status 表示（active/deleted）。
SKILL_STATUSES = ('draft', 'enabled', 'disabled')
KNOWLEDGE_LINES = ('rule', 'suggestion', 'both')
SKILL_SNAPSHOT_KIND = 'drama_skill_snapshot'
SKILL_ID_PATTERN = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
SKILL_MAIN_FILE = 'SKILL.md'
SKILL_FILE_SUFFIXES = ('.md', '.txt')
SKILL_FILE_LIMIT = 50
SKILL_FILE_MAX_CHARS = 50000
SKILL_FILE_MAX_BYTES = 200 * 1024
TASK_ALIASES = {
    'script': '写剧本', 'director': '导演设计', 'director_design': '导演设计',
    'storyboard': '转分镜', 'prompt': '写提示词',
    'prompts': '写提示词', 'workflow': '写提示词',
    'final_check': '最后检查', 'last_check': '最后检查', 'review': '最后检查',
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
ASSET_FIELDS = ('type', 'name', 'owner', 'cat1', 'desc', 'use', 'gen_prompt',
                'media_id', 'media_key', 'input_name', 'mime', 'checksum',
                'image_no', 'depends_on', 'main_image')
SOUND_DEP_KEYS = ('depends_on', 'main_image', 'ref_images')
IMAGE_NO_MAX_CHARS = 20
SLOT_PATTERN = re.compile(r'^ref_(image|audio)_(\d+)$')
SLOT_ALIAS_PATTERN = re.compile(r'^(picture|audio)\s+(\d+)$', re.IGNORECASE)
SLOT_LIMITS = {'image': 4, 'audio': 9}
ASSET_UPLOAD_LIMIT = 50 * 1024**2


def alive(rows):
    """过滤软删除记录；分镜段、提示词等删除只改状态。"""
    return [row for row in rows if row.status != 'deleted']


def segment_order_key(row):
    """分镜段排序：优先 order，旧数据回退到 no/创建时间。"""
    order = row.data.get('order')
    number = row.data.get('no')
    return (order if isinstance(order, int) and not isinstance(order, bool) else 10**9,
            number if isinstance(number, int) and not isinstance(number, bool) else 10**9,
            row.created, row.id)


def ordered_segment_rows(database, db, episode_id, renumber=False):
    """返回按 order 排列的分镜段；renumber=True 时把 order 和 no 同步成连续 1..n。"""
    rows = alive(database.list(db, 'drama_segment', episode_id))
    ordered = sorted(rows, key=segment_order_key)
    renumbered = []
    if renumber:
        for index, row in enumerate(ordered, 1):
            old = row.data.get('order')
            old = old if isinstance(old, int) and not isinstance(old, bool) else None
            old_no = row.data.get('no')
            old_no = old_no if isinstance(old_no, int) and not isinstance(old_no, bool) else None
            if old != index or old_no != index:
                database.change(row, {**row.data, 'order': index, 'no': index})
                renumbered.append({'id': row.id, 'old': old, 'new': index,
                                   'old_no': old_no, 'new_no': index})
    return ordered, renumbered


def normalize_slot(slot):
    """把面向人的 Picture 1 / Audio 1 统一成生成用的 ref_image_1 / ref_audio_1。"""
    text = str(slot or '').strip()
    alias = SLOT_ALIAS_PATTERN.fullmatch(text)
    if alias:
        return ('ref_image_' if alias.group(1).lower() == 'picture' else 'ref_audio_') + alias.group(2)
    return text


def validate_slot(slot, asset_type=None):
    """校验槽位名称和范围；返回 ref_image_N / ref_audio_N，错误信息直接可读。"""
    raw = str(slot or '').strip()
    key = normalize_slot(raw)
    match = SLOT_PATTERN.fullmatch(key)
    if match is None or not 1 <= int(match.group(2)) <= SLOT_LIMITS[match.group(1)]:
        allowed = (['Picture %d' % i for i in range(1, SLOT_LIMITS['image'] + 1)]
                   + ['Audio %d' % i for i in range(1, SLOT_LIMITS['audio'] + 1)])
        raise DramaError('INVALID_ARGUMENT',
                         'unknown slot "%s"，允许 Picture 1–%d / Audio 1–%d'
                         % (raw, SLOT_LIMITS['image'], SLOT_LIMITS['audio']),
                         field='slot', reason='未知槽位', allowed_values=allowed)
    if asset_type is not None and not slot_asset_type_ok(key, asset_type):
        raise DramaError('SLOT_TYPE_MISMATCH', '素材类型与目标槽位不匹配',
                         field='slot', reason='素材类型与槽位不匹配', allowed_values=[])
    return key


def slot_asset_type_ok(slot, asset_type):
    """图片槽位只能放图片类素材，声音槽位只能放声音素材。"""
    if slot.startswith('ref_image_'):
        return asset_type in IMAGE_ASSET_TYPES
    if slot.startswith('ref_audio_'):
        return asset_type == '声音'
    return False


# 重要坑位（2026-11-18）：规则库页面把“最后检查”显示为独立类型，只是为了少一层筛选；
# 存储上并没有 type='最后检查'，仍写作 type='其他规则' + tasks=['最后检查']
# + review_stages=['写剧本'/'导演设计'/'转分镜'/'写提示词'] + line='rule'/'suggestion'。
# 后端判断、MCP 查询、迁移和测试都必须按 tasks/review_stages 识别，不能按 type 识别；
# 若以后要改成真正的类型，必须同时迁移数据、MCP 字段、审核组包和页面，不能只改展示。
REVIEW_STAGES = ('写剧本', '导演设计', '转分镜', '写提示词')


def primary_review_stages(values):
    """检查阶段只保留四阶段内的值；未提供时返回 None，交由调用处保持原数据。

    注意：这是“最后检查”规则的阶段字段，不是知识条目的 type。页面把最后检查
    显示成类型后，保存时仍必须写回 tasks=['最后检查'] 和本字段。
    """
    if values is None:
        return None
    result = []
    for item in values or []:
        task = TASK_ALIASES.get(str(item), str(item))
        if task in REVIEW_STAGES and task not in result:
            result.append(task)
    return result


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
    """带错误码的短剧业务错误；可选字段、原因和允许值便于调用方修正。"""

    def __init__(self, code, message, status=400, field=None, reason=None, allowed_values=None,
                 extra=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
        self.field = field
        self.reason = reason
        self.allowed_values = allowed_values
        self.extra = extra or {}

    def details(self):
        values = {'field': self.field, 'reason': self.reason or self.message,
                  'allowed_values': self.allowed_values}
        result = {key: value for key, value in values.items() if value is not None}
        result.update(self.extra)
        result.setdefault('errors', [{
            'code': self.code, 'message': self.message, 'field': self.field,
            'reason': self.reason or self.message,
            'allowed_values': self.allowed_values}])
        return result


def now_iso():
    return datetime.now(TZ).isoformat(timespec='seconds')


def error_issue(code, message, field=None, reason=None, allowed_values=None, status=400):
    """一条可一次性返回的校验问题；多个问题放在 error.errors 数组里。"""
    return {'code': code, 'message': message, 'field': field,
            'reason': reason or message, 'allowed_values': allowed_values,
            'status': status}


def raise_issues(issues):
    """把本次能独立判断的问题一次抛出；单条时保持原有提示口径。"""
    issues = [item for item in issues if item]
    if not issues:
        return
    first = issues[0]
    if len(issues) == 1:
        message = first['message']
    else:
        message = ('参数校验未通过，共 %d 处：%s'
                   % (len(issues), '；'.join(item['reason'] for item in issues)))
    raise DramaError(first['code'], message, status=first.get('status') or 400,
                     field=first.get('field'),
                     reason=first.get('reason'), allowed_values=first.get('allowed_values'),
                     extra={'errors': issues})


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
    for key in ('type', 'source_refs', 'segments', 'scope_mode', 'categories',
                'legacy_scope', 'migration_issues', 'line', 'keywords', 'stage_scope',
                'skill_status', 'parent_skill_id', 'skill_group_id'):
        if key in data:
            item[key] = data.get(key)
    if 'files' in data:
        item['files'] = [dict(value) for value in (data.get('files') or [])]
    return versions + [item], number


def _skill_files(value):
    """校验技能附属文件：相对路径命名、不重复、纯文本且有大小上限。"""
    if not isinstance(value, list):
        raise DramaError('INVALID_ARGUMENT', '附属文件必须是数组', field='files')
    if len(value) > SKILL_FILE_LIMIT:
        raise DramaError('INVALID_ARGUMENT', '每个技能最多 %d 个附属文件' % SKILL_FILE_LIMIT,
                         field='files')
    result = []
    seen = set()
    for item in value:
        if not isinstance(item, dict):
            raise DramaError('INVALID_ARGUMENT', '附属文件必须包含名称和内容', field='files')
        name = str(item.get('name') or '').strip().replace('\\', '/')
        content = item.get('content')
        if not name:
            raise DramaError('INVALID_ARGUMENT', '附属文件名称不能为空', field='files')
        if name == SKILL_MAIN_FILE:
            raise DramaError('INVALID_ARGUMENT', '主文档放在正文，不能作为附属文件', field='files')
        if len(name) > 200 or ':' in name or '\x00' in name or '\n' in name or '\r' in name:
            raise DramaError('INVALID_ARGUMENT', '附属文件名称不合法：' + name, field='files')
        if name.startswith('/') or any(part in ('', '.', '..') for part in name.split('/')):
            raise DramaError('INVALID_ARGUMENT', '附属文件名称必须是相对路径：' + name,
                             field='files')
        if not name.lower().endswith(SKILL_FILE_SUFFIXES):
            raise DramaError('INVALID_ARGUMENT', '附属文件只支持 .md 或 .txt：' + name,
                             field='files')
        if name in seen:
            raise DramaError('DUPLICATE', '附属文件名称重复：' + name, field='files')
        if not isinstance(content, str) or not content.strip():
            raise DramaError('INVALID_ARGUMENT', '附属文件内容不能为空：' + name, field='files')
        if len(content) > SKILL_FILE_MAX_CHARS:
            raise DramaError('PAYLOAD_TOO_LARGE', '附属文件不能超过5万字：' + name, field='files')
        if len(content.encode('utf-8')) > SKILL_FILE_MAX_BYTES:
            raise DramaError('PAYLOAD_TOO_LARGE', '附属文件不能超过200KB：' + name, field='files')
        seen.add(name)
        result.append({'name': name, 'content': content})
    return result


def _rule_segments(value):
    result = []
    for item in value or []:
        if not isinstance(item, dict):
            continue
        label = str(item.get('label') or '').strip()[:12]
        ids = [str(skill_id).strip() for skill_id in item.get('skill_ids') or []
               if str(skill_id or '').strip()]
        if label:
            result.append({'label': label, 'skill_ids': ids})
    return result


def _keywords(value):
    result = []
    for item in value or []:
        key = str(item or '').strip()
        if key and key not in result:
            result.append(key[:60])
    return result


def skill_description(body):
    """从 Skill 正文解析简短描述：优先 front matter，其次第一个非标题段落。"""
    text = str(body or '')
    match = re.match(r'^---\s*\n(.*?)\n---\s*\n', text, re.S)
    if match:
        for line in match.group(1).splitlines():
            if line.strip().lower().startswith('description:'):
                value = line.split(':', 1)[1].strip().strip('"\'')
                if value:
                    return value[:200]
        text = text[match.end():]
    for line in text.splitlines():
        value = line.strip()
        if not value or value.startswith('#') or value.startswith('---'):
            continue
        value = re.sub(r'^[-*+]\s+', '', value)
        value = re.sub(r'[*_`>#]', '', value).strip()
        if value:
            return value[:200]
    return ''


def validate_skill_references(database, db, values, stage=''):
    """校验采用清单：Skill 必须存在、启用、适用当前阶段，修订号必须可追溯。"""
    if not isinstance(values, list):
        return []
    result = []
    for raw in values:
        if not isinstance(raw, dict):
            raise DramaError('INVALID_SKILL_REFERENCE',
                             '采用清单每项必须是对象', field='used_skills')
        skill_id = str(raw.get('skill_id') or '').strip()
        if not skill_id:
            raise DramaError('INVALID_SKILL_REFERENCE',
                             '采用清单缺少 skill_id', field='used_skills')
        row = next((item for item in alive(database.list(db, 'drama_knowledge_item'))
                    if item.data.get('type') == 'skill'
                    and ((item.data.get('skill_id') or item.id) == skill_id
                         or item.id == skill_id)), None)
        if row is None:
            raise DramaError('INVALID_SKILL_REFERENCE',
                             '参考的 Skill 不存在：%s' % skill_id,
                             field='used_skills', extra={'skill_id': skill_id})
        if str(row.data.get('skill_status') or 'enabled') != 'enabled':
            raise DramaError('INVALID_SKILL_REFERENCE',
                             '参考的 Skill 未启用：%s' % skill_id,
                             field='used_skills', extra={'skill_id': skill_id})
        scope = [item for item in row.data.get('stage_scope') or [] if item]
        if stage and scope and stage not in scope:
            raise DramaError('INVALID_SKILL_REFERENCE',
                             'Skill %s 不适用于阶段 %s' % (skill_id, stage),
                             field='used_skills', extra={'skill_id': skill_id,
                                                         'stage': stage})
        revision = int(raw.get('revision') or 0)
        current = int(row.data.get('revision') or 1)
        if revision and revision != current:
            versions = row.data.get('versions') or []
            if not any(int(item.get('revision') or 0) == revision for item in versions):
                raise DramaError('INVALID_SKILL_REFERENCE',
                                 'Skill %s 没有修订 %s' % (skill_id, revision),
                                 field='used_skills', extra={'skill_id': skill_id,
                                                             'revision': revision})
        result.append({'skill_id': skill_id,
                       'group_iteration': raw.get('group_iteration'),
                       'revision': revision or current,
                       'range': str(raw.get('range') or '').strip(),
                       'purpose': str(raw.get('purpose') or '').strip()})
    return result


def doc_scope(data):
    """文档归属归一化：显式 scope 优先；旧文档没有归属时一律按项目全局，不按所属集推导。"""
    value = str((data or {}).get('scope') or '').strip()
    return value if value in DOC_SCOPES else 'project'


def document_scope_view(data):
    """对外返回文档时补上归一化归属与中文标签。"""
    scope = doc_scope(data)
    return {'scope': scope, 'scope_label': SCOPE_LABELS[scope]}


def split_reference_items(values):
    """把参考资料声明拆成编号清单与借鉴说明。

    声明项可以是编号字符串，也可以是带说明的对象：{"id": 编号, "note": 借鉴了什么}。
    序号在 MCP 层已经还原成编号，这里只处理编号与说明。
    """
    ids, notes = [], {}
    for raw in values or []:
        if isinstance(raw, dict):
            doc_id = str(raw.get('id') or raw.get('document_id') or '').strip()
            note = str(raw.get('note') or raw.get('usage') or '').strip()
        else:
            doc_id, note = str(raw or '').strip(), ''
        if not doc_id:
            continue
        ids.append(doc_id)
        if note:
            notes[doc_id] = note
    return ids, notes


def validate_used_documents(db, values, project_id, episode_id, notes=None):
    """校验参考资料声明：普通文档必须存在、未删除、属于同一项目；技能条目也要存在且启用。

    同一项目内可以引用其他集的文档；跨项目仍拒绝。集内同集的限制已按
    长文一次写多集的需要放开。`notes` 可传入编号到借鉴说明的映射，校验后返回说明。
    返回的清单里文档与技能混排，审核组包按编号类型分别装入。
    """
    if values is None:
        return []
    if not isinstance(values, list):
        raise DramaError('INVALID_ARGUMENT', '参考资料清单必须是编号数组',
                         field='used_documents')
    ids, inline = split_reference_items(values)
    notes = {**inline, **(notes or {})}
    result, seen = [], set()
    for doc_id in ids:
        if not doc_id or doc_id in seen:
            continue
        seen.add(doc_id)
        row = db.get(Entity, doc_id)
        if row is not None and row.kind == 'drama_knowledge_item':
            # 技能是跨项目可用的方法资料，没有项目归属，只校验存在且启用。
            if (row.data or {}).get('type') != 'skill' or row.status == 'deleted':
                raise DramaError('INVALID_REFERENCE_DOCUMENT',
                                 '这不是可声明的参考资料：%s' % doc_id, 409,
                                 field='used_documents', extra={'document_id': doc_id})
            if not rule_enabled(row.data):
                raise DramaError('INVALID_REFERENCE_DOCUMENT',
                                 '参考技能已停用，请先启用后再引用：%s' % doc_id, 409,
                                 field='used_documents',
                                 extra={'document_id': doc_id,
                                        'title': (row.data or {}).get('title')})
            result.append(doc_id)
            continue
        if row is None or row.kind != 'drama_document' or row.status == 'deleted':
            raise DramaError('INVALID_REFERENCE_DOCUMENT',
                             '参考文档不存在或已删除：%s' % doc_id, 404,
                             field='used_documents', extra={'document_id': doc_id})
        if (row.data or {}).get('project_id') != project_id:
            raise DramaError('INVALID_REFERENCE_DOCUMENT',
                             '参考文档不属于本项目：%s' % doc_id, 409,
                             field='used_documents', extra={'document_id': doc_id})
        # 同一项目内可以引用其他集的文档：长原文一次写多集时，后面几集需要声明借鉴前几集的稿。
        # 跨项目引用仍不允许，由上面的项目校验拒绝。
        if not doc_enabled(row.data):
            raise DramaError('INVALID_REFERENCE_DOCUMENT',
                             '参考文档已停用，请先启用后再引用：%s' % doc_id, 409,
                             field='used_documents',
                             extra={'document_id': doc_id,
                                    'title': (row.data or {}).get('title')})
        result.append(doc_id)
    return result


def clean_reference_notes(values, document_ids):
    """只保留本次声明里确实出现的编号的借鉴说明，避免旧说明挂到已去掉的文档上。"""
    _, inline = split_reference_items(values)
    kept = {str(key): str(note)[:500].strip()
            for key, note in inline.items()
            if str(note or '').strip()}
    allowed = set(document_ids or [])
    return {key: value for key, value in kept.items() if key in allowed}


def _stage_scope(value):
    result = []
    for item in value or []:
        key = str(item or '').strip()
        if key in ('写剧本', '导演设计', '转分镜', '写提示词') and key not in result:
            result.append(key)
    return result


def _skill_status(value, default='enabled'):
    key = str(value or '').strip()
    if not key:
        return default
    if key not in SKILL_STATUSES:
        raise DramaError('INVALID_ARGUMENT', 'Skill 状态只能是 draft、enabled 或 disabled',
                         field='skill_status', allowed_values=list(SKILL_STATUSES))
    return key


def _line(value, default):
    key = str(value or '').strip()
    if not key:
        return default
    if key not in KNOWLEDGE_LINES:
        raise DramaError('INVALID_ARGUMENT', '审核线只能是 rule、suggestion 或 both',
                         field='line', allowed_values=list(KNOWLEDGE_LINES))
    return key


def _text(value, field, required=False):
    if value is None:
        if required:
            raise DramaError('INVALID_ARGUMENT', field + '不能为空', field=field,
                             reason='不能为空', allowed_values=[])
        return ''
    if not isinstance(value, str):
        raise DramaError('INVALID_ARGUMENT', field + '必须是字符串', field=field,
                         reason='必须是字符串', allowed_values=[])
    return value


def _image_no(value, field='image_no', required=True):
    """图片编号：格式任意，不超过 20 个字符。"""
    text = _text(value, field, required=required).strip()
    if not text:
        if required:
            raise DramaError('INVALID_ARGUMENT', field + '不能为空', field=field,
                             reason='素材需求必须自带编号', allowed_values=[])
        return ''
    if len(text) > IMAGE_NO_MAX_CHARS:
        raise DramaError('INVALID_ARGUMENT', field + '超过%d个字符' % IMAGE_NO_MAX_CHARS,
                         field=field, allowed_values=[])
    return text


def _gen_mode(value, field='gen_mode', required=False):
    """生图形式：只接受三种代码；允许为空，由写作 agent 后续补齐。"""
    text = _text(value, field, required=required).strip()
    if not text:
        if required:
            raise DramaError('INVALID_ARGUMENT', field + '不能为空', field=field,
                             reason='提交生图前必须填写生图形式',
                             allowed_values=list(GEN_MODES))
        return ''
    if text in GEN_MODE_LABELS.values():
        text = next(key for key, label in GEN_MODE_LABELS.items() if label == text)
    if text not in GEN_MODES:
        raise DramaError('INVALID_ARGUMENT', field + '不支持', field=field,
                         reason='只能是文生图、图生图或参考生图',
                         allowed_values=list(GEN_MODES))
    return text


def _depends_on(value, own_no, field='depends_on'):
    """依赖列表规范化为 [{image_no, relation}]；允许直接传编号字符串，去重但不校验存在性。"""
    if value is None or value == [] or value == {}:
        return []
    if isinstance(value, (str, dict)):
        value = [value]
    if not isinstance(value, list):
        raise DramaError('INVALID_ARGUMENT', field + '必须是数组', field=field,
                         reason='每项是编号或 {image_no, relation}',
                         allowed_values=[])
    result = []
    seen = set()
    touched = False
    for index, item in enumerate(value):
        if isinstance(item, str):
            no, relation = item, ''
        elif isinstance(item, dict):
            no = _image_no(item.get('image_no') or item.get('target') or '',
                           field + '.image_no')
            relation = _text(item.get('relation'), field + '.relation').strip()
        else:
            raise DramaError('INVALID_ARGUMENT', field + '每项必须是编号或对象',
                             field=field, allowed_values=[])
        if not no:
            continue
        touched = True
        if no == own_no:
            raise DramaError('INVALID_ARGUMENT', '依赖列表不能包含本图编号', field=field,
                             reason='不能自依赖', allowed_values=[])
        if no in seen:
            continue
        seen.add(no)
        result.append({'image_no': no, 'relation': relation})
    return result if touched else []


def _int(value, field, default=None, minimum=None, maximum=None):
    if value is None:
        if default is not None:
            return default
        raise DramaError('INVALID_ARGUMENT', field + '不能为空', field=field,
                         reason='不能为空', allowed_values=[])
    if not isinstance(value, int) or isinstance(value, bool):
        raise DramaError('INVALID_ARGUMENT', field + '必须是整数', field=field,
                         reason='必须是整数', allowed_values=[])
    if minimum is not None and value < minimum:
        raise DramaError('INVALID_ARGUMENT', field + '不能小于' + str(minimum),
                         field=field, reason='不能小于' + str(minimum),
                         allowed_values=[minimum, maximum] if maximum is not None else [])
    if maximum is not None and value > maximum:
        raise DramaError('INVALID_ARGUMENT', field + '不能大于' + str(maximum),
                         field=field, reason='不能大于' + str(maximum),
                         allowed_values=[minimum, maximum] if minimum is not None else [])
    return value


def priority_value(value, default=2):
    """规则/技能排序优先级：兼容数字、数字字符串和 P0/P1/P2 写法。"""
    if isinstance(value, bool) or value in (None, ''):
        return default
    if isinstance(value, int):
        return value
    text = str(value).strip().strip("'\"")
    match = re.search(r'\d+', text)
    return int(match.group()) if match else default


def _duration(value, default=None):
    """分镜段时长：1～10 的整数秒；上限与开工下发的硬规则一致。"""
    if value is None:
        if default is not None:
            return default
        raise DramaError('INVALID_ARGUMENT', 'duration 不能为空', field='duration',
                         reason='每一段最长 10 秒，按整数秒',
                         allowed_values=list(range(1, 11)))
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10:
        raise DramaError('INVALID_ARGUMENT', 'duration 必须是 1～10 的整数秒：每一段最长 10 秒',
                         field='duration', reason='每一段最长 10 秒，按整数秒，超过请拆段',
                         allowed_values=list(range(1, 11)))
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


def _line_arg(payload):
    """行号兼容 line_no 与旧写法 line（只接受整数，避免把正文行当成行号）。"""
    value = payload.get('line_no')
    legacy = payload.get('line')
    if value is None and isinstance(legacy, int) and not isinstance(legacy, bool):
        value = legacy
    return value


def apply_line_edit(text, operation, payload):
    """对文本做行级编辑；返回新文本和变化行号。

    行号从 1 开始。所有带期望原文的操作先校验再修改，避免猜着改。
    """
    lines = text.split('\n')
    changed = []

    if operation == 'replace_line':
        no = _line_no(_line_arg(payload), len(lines))
        expected = _text(payload.get('expected_line'), 'expected_line', required=True)
        if lines[no - 1] != expected:
            raise DramaError('LINE_MISMATCH', '第 %d 行与期望内容不一致' % no)
        content = payload.get('content')
        if content is None:
            content = payload.get('text')
        replacement = _text(content, 'content', required=True).split('\n')
        lines[no - 1:no] = replacement
        changed = list(range(no, no + len(replacement)))

    elif operation == 'replace_text':
        old = _text(payload.get('old_text'), 'old_text', required=True)
        new = _text(payload.get('new_text'), 'new_text')
        line_no = _line_arg(payload)
        if line_no is None:
            # 未给行号时在全文定位；多处匹配必须指定 occurrence，避免猜着改。
            hits = []
            for index, line in enumerate(lines):
                for nth in range(1, line.count(old) + 1):
                    hits.append((index, nth))
            if not hits:
                raise DramaError('TEXT_NOT_FOUND', '正文里没有要替换的文字')
            if len(hits) > 1 and payload.get('occurrence') is None:
                raise DramaError('AMBIGUOUS_MATCH',
                                 '正文里有多处匹配，请指定 line_no 或第几处 occurrence')
            occurrence = (1 if payload.get('occurrence') is None else
                          _int(payload.get('occurrence'), 'occurrence', minimum=1,
                               maximum=len(hits)))
            index, nth = hits[occurrence - 1]
            parts = lines[index].split(old)
            lines[index] = old.join(parts[:nth]) + new + old.join(parts[nth:])
            changed = [index + 1]
        else:
            no = _line_no(line_no, len(lines))
            expected = _text(payload.get('expected_line'), 'expected_line', required=True)
            if lines[no - 1] != expected:
                raise DramaError('LINE_MISMATCH', '第 %d 行与期望内容不一致' % no)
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
        # 由 main 注入语言模型服务；未注入时声音提示词生成返回明确错误。
        self.llm = None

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
            raise DramaError('VERSION_CONFLICT', '对象版本已变化，请重新读取', 409,
                             extra={'current_version': row.version,
                                    'submitted_version': payload.get('version')})

    @staticmethod
    def _check_revision(row, payload):
        if payload.get('revision') is None:
            return
        if payload.get('revision') != row.data.get('revision', 0):
            raise DramaError('VERSION_CONFLICT', '文本修订号已变化，请重新读取', 409,
                             extra={'current_revision': row.data.get('revision', 0),
                                    'submitted_revision': payload.get('revision')})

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
        image_style = _text(payload.get('image_style'), 'image_style') or 'realistic'
        if image_style not in PROJECT_IMAGE_STYLES:
            raise DramaError('INVALID_ARGUMENT', '画面风格只能是写实或 3D 建模',
                             field='image_style', allowed_values=list(PROJECT_IMAGE_STYLES))
        row = self.db.add(db, 'drama_project', {
            'name': name,
            'desc': intro,
            'intro': intro,
            'format': fmt,
            'image_style': image_style,
            'target_duration': _text(payload.get('target_duration'), 'target_duration'),
            'style': rules.category_key(payload.get('style')),
            'default_roles': payload.get('default_roles') or [],
            'rule_set': payload.get('rule_set') or [],
            'settings': payload.get('settings') or {},
        }, status=payload.get('status') or 'planning')
        by_id, by_name = rules.project_maps(self.db, db)
        for item in alive(self.db.list(db, 'drama_knowledge_item')):
            if item.data.get('kind') == 'rule' and item.data.get('type') != 'skill' and (
                    rules.is_general(item, by_id, by_name)):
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
        if 'image_style' in payload:
            image_style = _text(payload.get('image_style'), 'image_style') or 'realistic'
            if image_style not in PROJECT_IMAGE_STYLES:
                raise DramaError('INVALID_ARGUMENT', '画面风格只能是写实或 3D 建模',
                                 field='image_style', allowed_values=list(PROJECT_IMAGE_STYLES))
            data['image_style'] = image_style
        for key in ('target_duration', 'default_roles', 'rule_set', 'settings'):
            if key in payload:
                data[key] = payload[key]
        if 'style' in payload:
            data['style'] = rules.category_key(payload.get('style'))
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    def project_detail(self, db, project_id):
        row = self._require_project(db, project_id)
        episodes = [dump(x) for x in self.db.list(db, 'drama_episode', project_id)]
        documents = [{**dump(x), **document_scope_view(x.data), **enabled_view(x.data)}
                     for x in self.db.list(db, 'drama_document')
                     if x.data.get('project_id') == project_id
                     and doc_scope(x.data) == 'project']
        return {**dump(row), 'image_style': row.data.get('image_style') or 'realistic',
                'episodes': episodes, 'documents': documents}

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
    def list_documents(self, db, project_id=None, episode_id=None, scope=None):
        """文档查询：按集返回该集集内文档；按项目返回全部文档并可按归属过滤。"""
        if scope is not None and scope not in ('all',) + DOC_SCOPES:
            raise DramaError('INVALID_ARGUMENT', 'scope 只能是 all、episode 或 project',
                             field='scope', allowed_values=['all', *DOC_SCOPES])
        if episode_id:
            self._row(db, episode_id, 'drama_episode')
            rows = self.db.list(db, 'drama_document', episode_id)
            if scope == 'project':
                rows = []
            elif scope != 'all':
                rows = [x for x in rows if doc_scope(x.data) == 'episode']
            return [{**dump(x), **document_scope_view(x.data), **enabled_view(x.data)}
                    for x in rows]
        self._require_project(db, project_id)
        rows = [x for x in self.db.list(db, 'drama_document')
                if x.data.get('project_id') == project_id
                and (not scope or scope == 'all' or doc_scope(x.data) == scope)]
        return [{**dump(x), **document_scope_view(x.data), **enabled_view(x.data)}
                for x in rows]

    def create_document(self, db, payload):
        project_id = _text(payload.get('project_id'), 'project_id', required=True)
        self._require_project(db, project_id)
        issues = []
        dtype = str(payload.get('type') or 'script')
        dtype = DOC_TYPE_ALIASES.get(dtype, dtype)
        if dtype not in DOC_TYPES:
            issues.append(error_issue('INVALID_ARGUMENT', '未知文档类型：' + str(dtype),
                                      field='type', allowed_values=list(DOC_TYPES)))
        scope_issues, scope_change = self._scope_change(db, dtype, {}, payload, project_id)
        issues.extend(scope_issues)
        if (dtype == 'director_analysis' and not payload.get('scope')
                and not payload.get('episode_id')):
            issues.append(error_issue(
                'SCOPE_MISMATCH',
                '导演分析稿只能归属某一集，请提供 scope=episode 和 episode_id',
                field='scope', allowed_values=['episode']))
        scope, episode_id = scope_change or (
            'episode' if payload.get('episode_id') else 'project', payload.get('episode_id') or '')
        enabled = payload.get('enabled')
        if enabled is not None and not isinstance(enabled, bool):
            issues.append(error_issue('INVALID_ARGUMENT', 'enabled 必须是布尔值',
                                      field='enabled'))
        if dtype in STAGE_DOC_TYPES and enabled is False:
            issues.append(error_issue('INVALID_ARGUMENT',
                                      '阶段文档（改编剧本、导演设计、分镜稿）不可停用',
                                      field='enabled'))
        try:
            title = _text(payload.get('title'), 'title') or '未命名文档'
            draft = _text(payload.get('draft', payload.get('body')), 'draft')
        except DramaError as exc:
            issues.append(error_issue(exc.code, exc.message, field=exc.field,
                                      reason=exc.reason, allowed_values=exc.allowed_values))
            title, draft = payload.get('title') or '', payload.get('draft') or ''
        stage_map = {'script': '写剧本', 'director_design': '导演设计',
                     'storyboard': '转分镜'}
        used_skills = payload.get('used_skills')
        skills_value = []
        if isinstance(used_skills, list):
            try:
                skills_value = validate_skill_references(
                    self.db, db, used_skills, stage_map.get(dtype, ''))
            except DramaError as exc:
                issues.append(error_issue(exc.code, exc.message, field=exc.field,
                                          reason=exc.reason,
                                          allowed_values=exc.allowed_values,
                                          status=exc.status))
        documents_value = []
        try:
            documents_value = validate_used_documents(
                db, payload.get('used_documents'), project_id, episode_id or '')
        except DramaError as exc:
            issues.append(error_issue(exc.code, exc.message, field=exc.field,
                                      reason=exc.reason,
                                      allowed_values=exc.allowed_values,
                                      status=exc.status))
        raise_issues(issues)
        row = self.db.add(db, 'drama_document', {
            'project_id': project_id,
            'episode_id': episode_id or '',
            'scope': scope,
            'type': dtype,
            'title': title,
            'draft': draft,
            'revision': 1,
            'version_no': 0,
            'versions': [],
            'archived': False,
            'enabled': True if enabled is None else enabled,
            'required_reading': bool(payload.get('required_reading')),
            'applies_to': list(payload.get('applies_to') or []),
            'episode_from': payload.get('episode_from'),
            'episode_to': payload.get('episode_to'),
            'used_skills': skills_value,
            'used_documents': documents_value,
            'used_document_notes': clean_reference_notes(
                payload.get('used_documents'), documents_value),
        }, status='draft', parent=episode_id or project_id)
        return {**dump(row), **document_scope_view(row.data), **enabled_view(row.data)}

    def _document(self, db, document_id):
        return self._row(db, document_id, 'drama_document')

    def document_detail(self, db, document_id):
        row = self._document(db, document_id)
        result = {**dump(row), **document_scope_view(row.data), **enabled_view(row.data)}
        if row.data.get('type') == 'storyboard':
            result['segment_snapshot'] = self._segment_snapshot(db, row.data.get('episode_id'))
        return result

    def _segment_snapshot(self, db, episode_id):
        if not episode_id:
            return []
        ordered, _ = ordered_segment_rows(self.db, db, episode_id, renumber=True)
        return [{'no': x.data.get('no'), 'duration': x.data.get('duration')}
                for x in ordered]

    @staticmethod
    def _snapshot_mismatch(left, right):
        """返回第一处不一致的位置和值；长度不同时指出缺失或多余的段。"""
        left = left or []
        right = right or []
        for index, (a, b) in enumerate(zip(left, right)):
            if int(a.get('no') or 0) != int(b.get('no') or 0) \
                    or int(a.get('duration') or 0) != int(b.get('duration') or 0):
                return {'index': index, 'expected': a, 'actual': b}
        if len(left) != len(right):
            index = min(len(left), len(right))
            return {'index': index,
                    'expected': left[index] if index < len(left) else None,
                    'actual': right[index] if index < len(right) else None,
                    'expected_count': len(left), 'actual_count': len(right)}
        return None

    @classmethod
    def _same_snapshot(cls, left, right):
        return cls._snapshot_mismatch(left, right) is None

    def _scope_change(self, db, dtype, data, payload, project_id):
        """解析归属变更；返回 (问题列表, (scope, episode_id) 或 None)。

        payload 没有 scope/episode_id 时返回无问题、无变更。
        """
        issues = []
        has_scope = bool(str(payload.get('scope') or '').strip())
        explicit_episode = (str(payload.get('episode_id') or '').strip()
                            if 'episode_id' in payload else '')
        if not has_scope and not explicit_episode:
            return issues, None
        if has_scope:
            scope = str(payload.get('scope') or '').strip()
        elif data:
            scope = doc_scope(data)
        else:
            # 新建时旧前端只传 episode_id：按集内处理，与既有兼容口径一致。
            scope = 'episode' if explicit_episode else 'project'
        if scope not in DOC_SCOPES:
            issues.append(error_issue('INVALID_ARGUMENT', '文档归属只能是 episode 或 project',
                                      field='scope', allowed_values=list(DOC_SCOPES)))
            return issues, None
        if str(dtype or '') == 'director_analysis' and scope == 'project':
            issues.append(error_issue(
                'INVALID_ARGUMENT', '导演分析稿只能归属某一集，不能设为项目全局',
                field='scope', allowed_values=['episode']))
            return issues, None
        if scope == 'project':
            if explicit_episode:
                issues.append(error_issue(
                    'SCOPE_MISMATCH',
                    '项目全局文档不能指定集，请去掉 episode_id 或改为集内',
                    field='episode_id'))
            return issues, (scope, '')
        episode_id = explicit_episode or str((data or {}).get('episode_id') or '').strip()
        if not episode_id:
            issues.append(error_issue('SCOPE_MISMATCH', '集内文档必须指定所属集',
                                      field='episode_id'))
            return issues, None
        try:
            episode = self._row(db, episode_id, 'drama_episode')
        except DramaError as exc:
            issues.append(error_issue(exc.code, exc.message, field='episode_id',
                                      reason=exc.reason, allowed_values=exc.allowed_values,
                                      status=exc.status))
            return issues, None
        if episode.parent != project_id:
            issues.append(error_issue('SCOPE_MISMATCH', '集不属于指定项目',
                                      field='episode_id'))
        return issues, (scope, episode_id)

    def update_document(self, db, document_id, payload):
        row = self._document(db, document_id)
        self._check_version(row, payload)
        self._check_revision(row, payload)
        data = {**row.data}
        issues = []
        scope_issues, scope_change = self._scope_change(
            db, data.get('type'), data, payload, data.get('project_id') or '')
        issues.extend(scope_issues)
        new_title = None
        if 'title' in payload:
            try:
                new_title = _text(payload.get('title'), 'title', required=True)
            except DramaError as exc:
                issues.append(error_issue(exc.code, exc.message, field=exc.field,
                                          reason=exc.reason,
                                          allowed_values=exc.allowed_values))
        new_documents = None
        if 'used_documents' in payload:
            target_episode = (scope_change[1] if scope_change is not None
                              else data.get('episode_id') or '')
            try:
                new_documents = validate_used_documents(
                    db, payload.get('used_documents'), data.get('project_id') or '',
                    target_episode)
            except DramaError as exc:
                issues.append(error_issue(exc.code, exc.message, field=exc.field,
                                          reason=exc.reason,
                                          allowed_values=exc.allowed_values,
                                          status=exc.status))
        enabled = payload.get('enabled')
        if 'enabled' in payload:
            if not isinstance(enabled, bool):
                issues.append(error_issue('INVALID_ARGUMENT', 'enabled 必须是布尔值',
                                          field='enabled'))
            elif enabled is False and (data.get('type') or '') in STAGE_DOC_TYPES:
                issues.append(error_issue(
                    'INVALID_ARGUMENT', '阶段文档（改编剧本、导演设计、分镜稿）不可停用',
                    field='enabled'))
        raise_issues(issues)
        if scope_change is not None:
            scope, episode_id = scope_change
            data['scope'] = scope
            data['episode_id'] = episode_id
            row.parent = episode_id or (data.get('project_id') or '')
        if new_title is not None:
            data['title'] = new_title
        for key in ('required_reading', 'applies_to', 'episode_from', 'episode_to'):
            if key in payload:
                data[key] = payload[key]
        if new_documents is not None:
            data['used_documents'] = new_documents
            data['used_document_notes'] = clean_reference_notes(
                payload.get('used_documents'), new_documents)
        if 'enabled' in payload:
            data['enabled'] = enabled
        if payload.get('operation'):
            text, changed = apply_line_edit(data.get('draft', ''), payload['operation'], payload)
            data['draft'] = text
            data['last_changed_lines'] = changed
        elif 'content' in payload:
            data['draft'] = _text(payload.get('content'), 'content')
            data['last_changed_lines'] = []
        elif not any(key in payload for key in (
                'title', 'required_reading', 'applies_to', 'episode_from', 'episode_to',
                'used_documents', 'scope', 'episode_id', 'enabled')):
            raise DramaError('INVALID_ARGUMENT', '没有要修改的内容')
        data['revision'] = data.get('revision', 0) + 1
        self.db.change(row, data)
        return {**dump(row), 'changed_lines': data.get('last_changed_lines', []),
                **document_scope_view(data), **enabled_view(data)}

    def set_document_scope(self, db, document_id, payload):
        """专用动作：只改文档归属；要求版本/修订校验，不要求规则凭证。

        四阶段文档也能用本动作改归属，不被“正文只允许整篇上传”限制误挡；
        归属变更记入修订，使该文档已有的阶段审核摘要按现行规则失效。
        """
        row = self._document(db, document_id)
        version = payload.get('version')
        if version is None:
            version = payload.get('expected_version')
        revision = payload.get('revision')
        if revision is None:
            revision = payload.get('expected_revision')
        payload = {**payload, 'version': version, 'revision': revision}
        self._check_version(row, payload)
        self._check_revision(row, payload)
        data = {**row.data}
        issues, scope_change = self._scope_change(
            db, data.get('type'), data, payload, data.get('project_id') or '')
        raise_issues(issues)
        if scope_change is None:
            raise DramaError('INVALID_ARGUMENT',
                             '没有要修改的内容：需要 scope，集内文档还要 episode_id',
                             field='scope')
        scope, episode_id = scope_change
        data['scope'] = scope
        data['episode_id'] = episode_id
        data['revision'] = data.get('revision', 0) + 1
        row.parent = episode_id or (data.get('project_id') or '')
        self.db.change(row, data)
        return {**dump(row), **document_scope_view(data)}

    def save_document(self, db, document_id, payload):
        row = self._document(db, document_id)
        self._check_version(row, payload)
        data = {**row.data}
        snapshot = payload.get('segment_snapshot')
        if data.get('type') == 'storyboard' and snapshot is not None and not payload.get('force'):
            current = self._segment_snapshot(db, data.get('episode_id'))
            mismatch = self._snapshot_mismatch(snapshot, current)
            if mismatch is not None:
                raise DramaError('STORYBOARD_SYNC_CONFLICT',
                                 '分镜稿与结构化分镜段不一致，请先核对段号和时长', 409,
                                 extra={'mismatch': mismatch})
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
        if 'used_documents' in payload:
            data['used_documents'] = validate_used_documents(
                db, payload.get('used_documents'), data.get('project_id') or '',
                data.get('episode_id') or '')
            data['used_document_notes'] = clean_reference_notes(
                payload.get('used_documents'), data['used_documents'])
        snapshot = (self._segment_snapshot(db, data.get('episode_id'))
                    if data.get('type') == 'storyboard' else None)
        if data.get('type') == 'storyboard' and not payload.get('force'):
            stored = data.get('segment_snapshot')
            mismatch = self._snapshot_mismatch(stored, snapshot) if stored is not None else None
            if mismatch is not None:
                raise DramaError('STORYBOARD_SYNC_CONFLICT',
                                 '分镜稿与结构化分镜段不一致，请先核对段号和时长', 409,
                                 extra={'mismatch': mismatch})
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

    def sync_storyboard(self, db, document_id, payload):
        """把分镜稿正文与当前结构化分镜段对齐后保存。

        只用于分镜稿：整篇替换正文，并把文档快照更新为当前段号和时长。
        传入 segment_snapshot 时先与当前段核对，不一致直接拒绝，避免用同步
        掩盖真正的段号/时长冲突。
        """
        row = self._document(db, document_id)
        if row.data.get('type') != 'storyboard':
            raise DramaError('INVALID_ARGUMENT', '只有分镜稿可以同步分镜段',
                             field='document_id', reason='不是分镜稿', allowed_values=[])
        if payload.get('version') is None or payload.get('revision') is None:
            raise DramaError('INVALID_ARGUMENT', '同步分镜稿需要 version 和 revision，避免覆盖他人修改',
                             field='revision', reason='不能为空', allowed_values=[])
        self._check_version(row, payload)
        self._check_revision(row, payload)
        content = payload.get('content', payload.get('draft'))
        if content is None:
            raise DramaError('INVALID_ARGUMENT', '同步分镜稿需要 content',
                             field='content', reason='不能为空', allowed_values=[])
        text = _text(content, 'content')
        if not text.strip():
            raise DramaError('INVALID_ARGUMENT', '分镜稿正文不能为空',
                             field='content', reason='不能为空', allowed_values=[])
        current = self._segment_snapshot(db, row.data.get('episode_id'))
        supplied = payload.get('segment_snapshot')
        mismatch = self._snapshot_mismatch(supplied, current) if supplied is not None else None
        if mismatch is not None:
            raise DramaError('STORYBOARD_SYNC_CONFLICT',
                             '分镜稿与结构化分镜段不一致，请先核对段号和时长', 409,
                             extra={'mismatch': mismatch})
        data = {**row.data}
        previous = data.get('segment_snapshot')
        versions = list(data.get('versions') or [])
        number = max([item.get('v', 0) for item in versions] or [0]) + 1
        versions.append({'v': number, 'time': now_iso(), 'body': data.get('draft', ''),
                         'segment_snapshot': previous})
        data['versions'] = versions
        data['version_no'] = number
        data['draft'] = text
        data['revision'] = data.get('revision', 0) + 1
        data['segment_snapshot'] = current
        self.db.change(row, data)
        return {**dump(row), 'aligned_segments': len(current),
                'previous_segment_snapshot': previous or []}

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
    def segment_rows(self, db, episode_id, sort='order'):
        """按 order 返回分镜段实体；sort=no 按同步后的编号排序核对。"""
        self._row(db, episode_id, 'drama_episode')
        if sort not in ('order', 'no'):
            raise DramaError('INVALID_ARGUMENT', 'sort 只能是 order 或 no',
                             field='sort', reason='不支持的排序方式',
                             allowed_values=['order', 'no'])
        ordered, _ = ordered_segment_rows(self.db, db, episode_id, renumber=True)
        if sort == 'no':
            ordered.sort(key=lambda row: (
                row.data.get('no') if isinstance(row.data.get('no'), int)
                and not isinstance(row.data.get('no'), bool) else 10**9,
                row.data.get('order') or 0, row.id))
        return ordered

    def list_segments(self, db, episode_id, sort='order'):
        return [dump(row) for row in self.segment_rows(db, episode_id, sort)]

    def create_segment(self, db, episode_id, payload):
        self._row(db, episode_id, 'drama_episode')
        scene_id = self._check_scene(db, payload.get('scene_id'), episode_id)
        ordered, _ = ordered_segment_rows(self.db, db, episode_id, renumber=True)
        index = self._segment_position(db, episode_id, ordered, payload)
        # no 只作展示名，始终由顺序派生；插入后统一重编，避免 order 与 no 双轨。
        no = index + 1
        if payload.get('no') not in (None, ''):
            requested = _int(payload.get('no'), 'no', minimum=1)
            if requested != no:
                raise DramaError('INVALID_ARGUMENT',
                                 '分镜段编号由插入位置决定（本次为 %d）；如需其他位置请传 position' % no,
                                 field='no', reason='编号与顺序绑定', allowed_values=[no])
        duration = _duration(payload.get('duration'), 5)
        dialogue = _text(payload.get('dialogue'), 'dialogue')
        # 未指定档案时绑定唯一的启用档案；MCP/页面新建分镜段也能明确登记工作流来源。
        profile_id = payload.get('workflow_profile_id') or ''
        if not profile_id:
            profiles = [x for x in self.db.list(db, 'drama_workflow_profile') if x.status != 'deleted']
            if len(profiles) == 1:
                profile_id = profiles[0].id
        for row in ordered[index:]:
            self.db.change(row, {**row.data, 'order': row.data['order'] + 1})
        row = self.db.add(db, 'drama_segment', {
            'no': no,
            'order': index + 1,
            'scene_id': scene_id,
            'duration': duration,
            'intro': _text(payload.get('intro'), 'intro'),
            'storyboard': _text(payload.get('storyboard'), 'storyboard'),
            'dialogue': dialogue,
            'refs': payload.get('refs') or [],
            'workflow_profile_id': profile_id,
            'selected_prompt_id': payload.get('selected_prompt_id') or '',
        }, status=payload.get('status') or 'draft', parent=episode_id)
        # 新段插入后，后续段的 order/no 一起顺延，快照与正文使用同一套编号。
        ordered_segment_rows(self.db, db, episode_id, renumber=True)
        return dump(row)

    def _segment_position(self, db, episode_id, ordered, payload):
        """解析新建位置：after/before/index，缺省末尾。返回 0 基插入下标。"""
        position = payload.get('position')
        direct = {key: payload[key] for key in ('after', 'before', 'index') if key in payload}
        if position is not None and direct:
            raise DramaError('INVALID_ARGUMENT', 'position 与 after/before/index 只能二选一',
                             field='position', reason='位置参数重复',
                             allowed_values=['after', 'before', 'index'])
        if position is None:
            if not direct:
                return len(ordered)
            position = direct
        if not isinstance(position, dict):
            raise DramaError('INVALID_ARGUMENT', 'position 必须是对象',
                             field='position', reason='必须是对象',
                             allowed_values=['after', 'before', 'index'])
        keys = [key for key in ('after', 'before', 'index')
                if position.get(key) not in (None, '')]
        if len(keys) != 1:
            raise DramaError('INVALID_ARGUMENT', 'position 需要且只能指定 after、before 或 index',
                             field='position', reason='位置参数缺失或重复',
                             allowed_values=['after', 'before', 'index'])
        key = keys[0]
        value = position[key]
        if key == 'index':
            number = _int(value, 'position.index', minimum=1, maximum=len(ordered) + 1)
            return number - 1
        target = db.get(Entity, str(value))
        if target is None or target.kind != 'drama_segment' or target.status == 'deleted':
            raise DramaError('NOT_FOUND', '定位分镜段不存在或已删除', 404,
                             field='position', reason='定位分镜段不存在或已删除',
                             allowed_values=[])
        if target.parent != episode_id:
            raise DramaError('SCOPE_MISMATCH', '定位分镜段不属于本集',
                             field='position', reason='定位分镜段不属于本集',
                             allowed_values=[])
        ids = [row.id for row in ordered]
        if target.id not in ids:
            raise DramaError('SCOPE_MISMATCH', '定位分镜段不属于本集',
                             field='position', reason='定位分镜段不属于本集',
                             allowed_values=[])
        anchor = ids.index(target.id)
        return anchor + 1 if key == 'after' else anchor

    def create_segments(self, db, episode_id, payload):
        """批量新建分镜段；任一条失败整批回滚。"""
        items = payload.get('segments', payload.get('items'))
        if not isinstance(items, list) or not items:
            raise DramaError('INVALID_ARGUMENT', 'segments 必须是非空数组')
        created = []
        for item in items:
            if not isinstance(item, dict):
                raise DramaError('INVALID_ARGUMENT', 'segments 的每一项必须是对象')
            created.append(self.create_segment(db, episode_id, {**item, 'episode_id': episode_id}))
        return {'items': created, 'count': len(created)}

    def _apply_segment_orders(self, db, rows, ordered_ids):
        """按 ordered_ids 重写 order；返回实际变化的段。"""
        changed = []
        for index, segment_id in enumerate(ordered_ids, 1):
            row = rows[segment_id]
            old = row.data.get('order')
            old = old if isinstance(old, int) and not isinstance(old, bool) else None
            if old != index:
                self.db.change(row, {**row.data, 'order': index})
                changed.append({'id': segment_id, 'old_order': old, 'new_order': index})
        return changed

    def reorder_segments(self, db, episode_id, payload):
        """按完整 ordered_ids 重排；缺、重、跨集都拒绝，不静默猜测。"""
        episode = self._row(db, episode_id, 'drama_episode')
        self._check_version(episode, {'version': payload.get('expected_version')})
        ordered, _ = ordered_segment_rows(self.db, db, episode_id)
        ids = payload.get('ordered_ids')
        if not isinstance(ids, list) or any(not isinstance(item, str) or not item for item in ids):
            raise DramaError('INVALID_ARGUMENT', 'ordered_ids 必须是分镜段编号数组',
                             field='ordered_ids', reason='必须是字符串数组',
                             allowed_values=[])
        existing = [row.id for row in ordered]
        current = set(existing)
        provided = set(ids)
        missing = [item for item in existing if item not in provided]
        foreign = [item for item in ids if item not in current]
        duplicated = []
        for item in ids:
            if ids.count(item) > 1 and item not in duplicated:
                duplicated.append(item)
        if missing or foreign or duplicated:
            parts = []
            if missing:
                parts.append('缺少 %d 个分镜段' % len(missing))
            if duplicated:
                parts.append('重复 %d 个编号' % len(duplicated))
            if foreign:
                parts.append('不属于本集 %d 个编号' % len(foreign))
            reason = '，'.join(parts)
            raise DramaError('VALIDATION_FAILED', 'ordered_ids 与当前分镜段不一致：' + reason,
                             field='ordered_ids', reason=reason,
                             extra={'missing': missing, 'duplicated': duplicated,
                                    'foreign': foreign})
        rows = {row.id: row for row in ordered}
        changed = self._apply_segment_orders(db, rows, ids)
        _, renumbered = ordered_segment_rows(self.db, db, episode_id, renumber=True)
        no_changed = [item for item in renumbered if item['old_no'] != item['new_no']]
        if changed or no_changed:
            self.db.change(episode, {**episode.data})
        return {'order_changed': changed, 'no_changed': no_changed,
                'version': episode.version}

    def move_segment(self, db, segment_id, payload):
        """单段移动到 to_index（1 基），其余顺延。"""
        row = self._row(db, segment_id, 'drama_segment')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '分镜段已删除', 404)
        episode = self._row(db, row.parent, 'drama_episode')
        self._check_version(episode, {'version': payload.get('expected_version')})
        ordered, _ = ordered_segment_rows(self.db, db, row.parent)
        ids = [item.id for item in ordered]
        if row.id not in ids:
            raise DramaError('NOT_FOUND', '分镜段不在当前集', 404)
        to_index = _int(payload.get('to_index', payload.get('index')), 'to_index',
                        minimum=1, maximum=len(ids))
        ids.pop(ids.index(row.id))
        ids.insert(to_index - 1, row.id)
        changed = self._apply_segment_orders(db, {item.id: item for item in ordered}, ids)
        _, renumbered = ordered_segment_rows(self.db, db, row.parent, renumber=True)
        no_changed = [item for item in renumbered if item['old_no'] != item['new_no']]
        if changed or no_changed:
            self.db.change(episode, {**episode.data})
        return {'order_changed': changed, 'no_changed': no_changed,
                'version': episode.version}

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
        if 'no' in payload:
            raise DramaError('INVALID_ARGUMENT',
                             '分镜段编号随顺序自动生成，不能单独修改；请用 move_segment 或 reorder_segments',
                             field='no', reason='编号与顺序绑定', allowed_values=[])
        data = {**row.data}
        if 'scene_id' in payload:
            data['scene_id'] = self._check_scene(db, payload.get('scene_id'), row.parent)
        for key in ('duration', 'intro', 'refs', 'selected_prompt_id',
                    'storyboard', 'dialogue', 'workflow_profile_id', 'video_status'):
            if key in payload:
                data[key] = payload[key]
        if 'duration' in payload:
            data['duration'] = _duration(data['duration'])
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
        _, renumbered = ordered_segment_rows(self.db, db, row.parent, renumber=True)
        return {'id': row.id, 'status': 'deleted', 'episode_id': row.parent,
                'prompts': len(prompts), 'asset_requests': len(requests),
                'timeline_clips': removed, 'renumbered': renumbered}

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
        project = self._project_of(db, segment)
        refs = payload.get('refs') or []
        if not isinstance(refs, list):
            raise DramaError('INVALID_ARGUMENT', 'refs 必须是素材编号数组')
        self._check_asset_refs(db, refs, project.id if project else '')
        data = {
            'pid': pid,
            'intro': _text(payload.get('intro'), 'intro'),
            'prompt': _text(payload.get('prompt'), 'prompt'),
            'refs': refs,
            'slots': {},
            'revision': 1,
        }
        self._apply_prompt_slots(db, data, payload.get('slots') or {}, project)
        row = self.db.add(db, 'drama_prompt', data,
                          status=payload.get('status') or 'draft', parent=segment_id)
        return dump(row)

    def create_prompts(self, db, segment_id, payload):
        """批量新建提示词；任一条失败整批回滚。"""
        items = payload.get('prompts', payload.get('items'))
        if not isinstance(items, list) or not items:
            raise DramaError('INVALID_ARGUMENT', 'prompts 必须是非空数组')
        created = []
        for item in items:
            if not isinstance(item, dict):
                raise DramaError('INVALID_ARGUMENT', 'prompts 的每一项必须是对象')
            created.append(self.create_prompt(db, segment_id, {**item, 'segment_id': segment_id}))
        return {'items': created, 'count': len(created)}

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
            refs = payload.get('refs')
            if not isinstance(refs, list):
                raise DramaError('INVALID_ARGUMENT', 'refs 必须是素材编号数组')
            project = self._project_of(db, row)
            self._check_asset_refs(db, refs, project.id if project else '')
            data['refs'] = refs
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
            slot = validate_slot(name)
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

    def delete_prompt_videos(self, db, prompt_id, payload):
        """删除提示词已生成的视频：软删视频素材并解除采用，保留提示词本身。"""
        row = self._row(db, prompt_id, 'drama_prompt')
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '提示词已删除', 404)
        videos = row.data.get('videos') or []
        if not videos:
            raise DramaError('INVALID_ARGUMENT', '该提示词没有已生成的视频', 400)
        ids = {x.get('asset_id') for x in videos if x.get('asset_id')}
        for asset_id in ids:
            asset = db.get(Entity, asset_id)
            if asset is not None and asset.status != 'deleted':
                self.db.change(asset, {**asset.data}, 'deleted')
        self.db.change(row, {**row.data, 'videos': [], 'video_asset_id': '', 'video_status': '',
                             'latents': {}, 'rerun_suggested': False, 'rerun_reason': '',
                             'rerun_suggested_at': ''})
        segment = self._row(db, row.parent, 'drama_segment')
        data = {**segment.data}
        if data.get('selected_video_asset_id') in ids:
            data['selected_video_asset_id'] = ''
            data['video_status'] = ''
            self.db.change(segment, data)
        return dump(row)

    def select_prompt(self, db, segment_id, payload):
        segment = self._row(db, segment_id, 'drama_segment')
        if segment.status == 'deleted':
            raise DramaError('NOT_FOUND', '分镜段已删除', 404)
        prompt_id = _text(payload.get('prompt_id'), 'prompt_id')
        pid = _text(payload.get('pid'), 'pid')
        if not prompt_id and not pid:
            raise DramaError('INVALID_ARGUMENT', 'prompt_id 或 pid 必须提供一个')
        prompts = alive(self.db.list(db, 'drama_prompt', segment_id))
        if prompt_id:
            target = next((x for x in prompts if x.id == prompt_id), None)
            if target is None:
                raise DramaError('NOT_FOUND', '提示词不存在或不属于当前分镜段', 404)
            if pid and target.data.get('pid') != pid:
                raise DramaError('INVALID_ARGUMENT', 'prompt_id 与 pid 不一致')
        else:
            target = next((x for x in prompts if x.data.get('pid') == pid), None)
            if target is None:
                raise DramaError('NOT_FOUND', '提示词不存在', 404)
        for item in prompts:
            self.db.change(item, {**item.data, 'selected': item.id == target.id})
        self.db.change(segment, {**segment.data, 'selected_prompt_id': target.id}, status='selected')
        return {'segment': dump(segment), 'prompt': dump(target)}

    # ---------------------------------------------------------------- 素材需求
    def list_asset_requests(self, db, segment_id=None, project_id=None,
                            status=None, include_deleted=False,
                            slot=None, type=None, owner=None, gen_mode=None,
                            missing_gen_mode=False, missing_reference=False):
        statuses = status if isinstance(status, (list, tuple, set)) else ([status] if status else [])
        if 'deleted' in statuses:
            include_deleted = True
        rows = [x for x in self.db.list(db, 'drama_asset_request')
                if include_deleted or x.status != 'deleted']
        if segment_id:
            rows = [x for x in rows if segment_id in (x.data.get('segment_ids') or [])]
        elif project_id:
            rows = [x for x in rows if x.data.get('project_id') == project_id]
        if statuses:
            rows = [x for x in rows if x.status in statuses]
        if slot:
            rows = [x for x in rows if normalize_slot(x.data.get('slot')) == normalize_slot(slot)]
        if type:
            rows = [x for x in rows if x.data.get('type') == type]
        if owner:
            rows = [x for x in rows if x.data.get('owner') == owner]
        if gen_mode:
            rows = [x for x in rows if x.data.get('gen_mode') == gen_mode]
        if missing_gen_mode:
            rows = [x for x in rows if x.data.get('type') != '声音'
                    and not str(x.data.get('gen_mode') or '').strip()]
        if missing_reference:
            rows = [x for x in rows if x.data.get('gen_mode') in
                    ('image_to_image', 'reference_to_image')
                    and not str(x.data.get('main_image') or '').strip()]
        result = []
        for row in rows:
            item = dump(row)
            item['gen_mode_label'] = GEN_MODE_LABELS.get(item.get('gen_mode') or '', '')
            asset = db.get(Entity, row.data.get('asset_id')) if row.data.get('asset_id') else None
            if asset is not None:
                item['asset'] = dump(asset)
                item['has_file'] = bool(asset.data.get('media_key') or asset.data.get('media_id'))
            result.append(item)
        return result

    def _image_pool(self, db, project_id):
        """项目内有编号的需求与独立素材快照，用于查重和依赖解析；忽略已删除与已取消。

        需求自己的占位素材跟随需求条目计算，不重复入池，避免需求与自己的占位素材互相撞号。
        is_sound 标记声音条目：声音不参与依赖与参考的解析目标。
        """
        pool = []
        pair = set()
        rows = []
        for row in self.db.list(db, 'drama_asset_request'):
            if row.data.get('project_id') != project_id:
                continue
            rows.append(row)
            if row.data.get('asset_id'):
                pair.add(row.data['asset_id'])
        for row in rows:
            if row.status in ('deleted', 'ignored') or not row.data.get('image_no'):
                continue
            pool.append({'image_no': row.data['image_no'],
                         'seg_ids': list(row.data.get('segment_ids') or []),
                         'status': row.status, 'is_sound': row.data.get('type') == '声音',
                         'asset_id': row.data.get('asset_id') or '',
                         'ref': 'request:' + row.id})
        for asset in self.db.list(db, 'drama_asset', project_id):
            if asset.status in ('deleted', 'merged') or asset.id in pair \
                    or not asset.data.get('image_no'):
                continue
            pool.append({'image_no': asset.data['image_no'], 'seg_ids': [], 'status': asset.status,
                         'is_sound': asset.data.get('type') == '声音',
                         'asset_id': asset.id, 'ref': 'asset:' + asset.id})
        return pool

    def _check_image_no_unique(self, pool, image_no, seg_ids, batch=None, own_ref=None):
        """编号查重：同一分镜段内唯一；素材库已有编号也不允许撞号，避免跨段依赖时歧义。"""
        if not image_no:
            return
        for candidate in pool:
            if candidate['ref'] == own_ref or candidate['image_no'] != image_no:
                continue
            if candidate['seg_ids'] and seg_ids and \
                    not set(candidate['seg_ids']) & set(seg_ids or []):
                continue
            if candidate['seg_ids'] and not seg_ids:
                continue
            raise DramaError('DUPLICATE_IMAGE_NO',
                             '图片编号"%s"已存在：同一分镜段内编号或全项目素材编号不能重复'
                             % image_no, 409)
        for item_no, item_seg_ids in (batch or []):
            if item_no != image_no or not (seg_ids and item_seg_ids):
                continue
            if set(item_seg_ids) & set(seg_ids):
                raise DramaError('DUPLICATE_IMAGE_NO',
                                 '同一批提交里"%s"在同一分镜段重复' % image_no, 409)

    def _resolve_image_no(self, pool, no, seg_ids, batch_nos=None):
        """编号定位：同段优先；本段没有时全项目唯一命中；缺失或歧义都拒绝；同批前向引用豁免。

        声音条目不参与依赖与参考的目标，指向声音编号直接拒绝。
        """
        if batch_nos and no in batch_nos:
            return
        own_seg_ids = set(seg_ids or [])
        same_seg = [c for c in pool
                    if c['image_no'] == no and own_seg_ids
                    and set(c['seg_ids']) & own_seg_ids]
        if not same_seg:
            others = [c for c in pool if c['image_no'] == no]
            if not others:
                raise DramaError('DEPENDENCY_NOT_FOUND',
                                 '图片编号"%s"在本项目内不存在' % no, 409)
            if len(others) > 1:
                raise DramaError('AMBIGUOUS_IMAGE_NO',
                                 '图片编号"%s"在多个分镜段重复，无法唯一定位；'
                                 '请改用唯一编号或引用同段编号' % no, 409)
            if others[0].get('is_sound'):
                raise DramaError('INVALID_ARGUMENT', '依赖与参考的目标不能是声音素材',
                                 reason='声音不参与依赖链', allowed_values=[no])
            return
        if len(same_seg) > 1:
            raise DramaError('AMBIGUOUS_IMAGE_NO',
                             '图片编号"%s"在本段命中多条，请先修正编号' % no, 409)
        if same_seg[0].get('is_sound'):
            raise DramaError('INVALID_ARGUMENT', '依赖与参考的目标不能是声音素材',
                             reason='声音不参与依赖链', allowed_values=[no])

    def _check_depends(self, db, project_id, depends, seg_ids, batch_nos=None):
        """依赖解析：同段优先；本段没有时全项目唯一命中；缺失或歧义都拒绝；同批前向引用豁免。"""
        if not depends:
            return
        pool = self._image_pool(db, project_id)
        for dep in depends:
            self._resolve_image_no(pool, dep['image_no'], seg_ids, batch_nos)

    def _check_main_image(self, db, project_id, main_image, seg_ids, batch_nos=None, own_no=''):
        """主参考图只认一张；不许引用自己，按依赖规则解析，目标不能是声音。"""
        if not main_image:
            return
        if main_image == (own_no or ''):
            raise DramaError('INVALID_ARGUMENT', '参考图不能包含本图编号',
                             field='main_image', reason='不能引用自己', allowed_values=[])
        pool = self._image_pool(db, project_id)
        self._resolve_image_no(pool, main_image, seg_ids, batch_nos)

    @staticmethod
    def _reject_sound_deps(rtype, payload):
        """声音素材不设依赖与参考；写这三类字段即拒绝。"""
        if rtype == '声音' and any(payload.get(key) for key in SOUND_DEP_KEYS):
            raise DramaError('INVALID_ARGUMENT', '声音素材不设依赖与参考，只登记素材编号',
                             field='type', allowed_values=[])

    def _next_image_no(self, db, project_id):
        used = {c['image_no'] for c in self._image_pool(db, project_id)}
        index = 1
        while 'pic-%d' % index in used:
            index += 1
        return 'pic-%d' % index

    def create_asset_request(self, db, segment_id, payload):
        """创建素材需求，支持 requests 数组的一批提交（同批内依赖允许前向引用）。

        每条需求再先生成一条无文件的占位素材。图片类必须自带编号和生成提示词；声音编号可选。
        批量项未带 segment_id/project_id 时沿用顶层值。
        """
        items = payload.get('requests')
        if isinstance(items, list) and items:
            batch_nos = set()
            for item in items:
                item_no = _image_no(item.get('image_no'))
                if item_no:
                    batch_nos.add(item_no)
            merged = []
            for item in items:
                one = {**item}
                if one.get('segment_id') is None and one.get('segment_ids') is None:
                    one['segment_id'] = segment_id
                if one.get('project_id') is None:
                    one['project_id'] = payload.get('project_id')
                merged.append(one)
            return {'requests': [self._create_asset_request_one(db, one.get('segment_id'),
                                                               one, batch_nos)
                                 for one in merged]}
        return self._create_asset_request_one(db, segment_id, payload)

    def _create_asset_request_one(self, db, segment_id, payload, batch_nos=None):
        """创建单条素材需求，并先生成一条无文件的占位素材。

        需求记录完整素材字段：项目、类型、分类、所属、说明、生成提示词、图片编号和依赖链。
        图片类素材必须填写生成提示词和编号；声音可选。占位素材只在需求视图展示。
        """
        segment_ids = [str(item) for item in (payload.get('segment_ids') or []) if item]
        if segment_id:
            segment_id = str(segment_id)
            segment = self._row(db, segment_id, 'drama_segment')
            if segment.status == 'deleted':
                raise DramaError('NOT_FOUND', '分镜段已删除', 404)
            project = self._project_of(db, segment)
            if project is None:
                raise DramaError('SCOPE_MISMATCH', '分镜段没有所属项目')
            if payload.get('project_id') and payload.get('project_id') != project.id:
                raise DramaError('SCOPE_MISMATCH', '分镜段不属于指定项目')
            if segment_id not in segment_ids:
                segment_ids = [segment_id, *segment_ids]
            episode_id = segment.parent
            parent = segment_id
        else:
            project = self._require_project(
                db, _text(payload.get('project_id'), 'project_id', required=True))
            episode_id = ''
            parent = project.id
        for sid in segment_ids:
            target = self._row(db, sid, 'drama_segment')
            if target.status == 'deleted':
                raise DramaError('NOT_FOUND', '分镜段已删除', 404)
            target_project = self._project_of(db, target)
            if target_project is None or target_project.id != project.id:
                raise DramaError('SCOPE_MISMATCH', '分镜段不属于当前项目')
        if not episode_id and len(segment_ids) == 1:
            episode_id = self._row(db, segment_ids[0], 'drama_segment').parent
        slot = _text(payload.get('slot'), 'slot')
        rtype = _text(payload.get('type'), 'type', required=True)
        need = _text(payload.get('need'), 'need', required=True)
        desc = _text(payload.get('desc'), 'desc', required=True)
        name = _text(payload.get('name'), 'name') or need[:60]
        cat1 = _text(payload.get('cat1'), 'cat1', required=True)
        if rtype == '声音' and cat1 not in REQUEST_SOUND_CATEGORIES:
            raise DramaError(
                'INVALID_ARGUMENT',
                '声音素材需求只允许角色声线或配音；配乐、环境底声、后配音效、画内同步事件声请写入本集声音设计',
                field='cat1', reason='声音需求分类受限',
                allowed_values=list(REQUEST_SOUND_CATEGORIES))
        owner = _text(payload.get('owner'), 'owner')
        gen_prompt = _text(payload.get('gen_prompt', payload.get('prompt')), 'gen_prompt')
        if rtype != '声音' and not gen_prompt.strip():
            raise DramaError('INVALID_ARGUMENT',
                             '除“声音”外的素材需求（人物参考/场景/道具）必须填写生成提示词',
                             field='gen_prompt', reason='图片类素材必须填写生成提示词',
                             allowed_values=[])
        gen_mode = _gen_mode(payload.get('gen_mode'))
        negative_prompt = _text(payload.get('negative_prompt'), 'negative_prompt').strip()
        source_prompt = _text(payload.get('source_prompt'), 'source_prompt').strip()
        if rtype == '声音':
            gen_mode, negative_prompt, source_prompt = '', '', ''
        image_no = _image_no(payload.get('image_no'))
        self._reject_sound_deps(rtype, payload)
        if payload.get('ref_images'):
            raise DramaError('INVALID_ARGUMENT', '参考图只支持单张主参考，不再接受参考列表',
                             field='ref_images', allowed_values=[])
        depends_on = _depends_on(payload.get('depends_on'), image_no)
        main_image = _image_no(payload.get('main_image'), required=False)
        prompt_ids = [str(item) for item in (payload.get('prompt_ids') or []) if item]
        if prompt_ids:
            known = set()
            for sid in segment_ids:
                known.update(prompt_row.data.get('pid') for prompt_row in
                             alive(self.db.list(db, 'drama_prompt', sid)))
            missing = [pid for pid in prompt_ids if pid not in known]
            if missing:
                raise DramaError('INVALID_ARGUMENT',
                                 'prompt_ids 不属于指定分镜段：' + '、'.join(missing),
                                 field='prompt_ids', reason='提示词不属于指定分镜段',
                                 allowed_values=sorted(known))
        asset_data = {
            'type': rtype, 'name': name, 'owner': owner, 'cat1': cat1, 'desc': desc,
            'use': '', 'gen_prompt': gen_prompt, 'media_id': '', 'media_key': '',
            'input_name': '', 'mime': '', 'checksum': '',
            'image_no': image_no, 'depends_on': depends_on,
            'main_image': main_image,
            'gen_mode': gen_mode, 'negative_prompt': negative_prompt,
            'source_prompt': source_prompt,
        }
        self._validate_asset(db, project.id, asset_data)
        if slot.strip():
            validate_slot(slot, rtype)
        pool = self._image_pool(db, project.id)
        self._check_image_no_unique(pool, image_no, segment_ids)
        self._check_depends(db, project.id, depends_on, segment_ids, batch_nos)
        self._check_main_image(db, project.id, main_image, segment_ids,
                               batch_nos, own_no=image_no)
        asset = self.db.add(db, 'drama_asset', asset_data, 'pending', parent=project.id)
        row = self.db.add(db, 'drama_asset_request', {
            'project_id': project.id,
            'episode_id': episode_id,
            'segment_ids': segment_ids,
            'prompt_ids': prompt_ids,
            'slot': slot.strip(),
            'type': rtype,
            'name': name,
            'cat1': cat1,
            'owner': owner,
            'need': need,
            'desc': desc,
            'gen_prompt': gen_prompt,
            'gen_mode': gen_mode,
            'negative_prompt': negative_prompt,
            'source_prompt': source_prompt,
            'image_no': image_no,
            'depends_on': depends_on,
            'main_image': main_image,
            'priority': payload.get('priority') or 'must',
            'asset_id': asset.id,
        }, status=payload.get('status') or 'pending', parent=parent)
        # 写提示词阶段新建需求时，直接把占位素材挂到目标提示词槽位；
        # 早期阶段没有槽位或提示词时只登记需求，等链接时再写入。
        linked = []
        if prompt_ids and slot.strip():
            linked = self._apply_request_slots(db, row, asset.id)
            if linked:
                data = {**row.data, 'linked_prompts': linked}
                self.db.change(row, data)
        return {**dump(row), 'asset': dump(asset), 'linked_prompts': linked}

    def _asset_request(self, db, request_id):
        return self._row(db, request_id, 'drama_asset_request')

    def update_asset_request(self, db, request_id, payload):
        row = self._asset_request(db, request_id)
        self._check_version(row, payload)
        data = {**row.data}
        asset_fields = ('type', 'name', 'cat1', 'owner', 'desc', 'gen_prompt',
                        'gen_mode', 'negative_prompt', 'source_prompt')
        structural = asset_fields + ('slot', 'image_no', 'depends_on', 'main_image')
        self._reject_sound_deps(data.get('type') or '', payload)
        ref_sent = 'ref_images' in payload
        if ref_sent and (payload.get('ref_images') or []):
            raise DramaError('INVALID_ARGUMENT', '参考图只支持单张主参考，不再接受参考列表',
                             field='ref_images', allowed_values=[])
        if row.status != 'pending' and any(key in payload for key in structural):
            raise DramaError('REQUEST_STATE_INVALID', '需求已响应，不能再改素材字段和槽位')
        for key in structural + ('need', 'priority', 'prompt_ids', 'segment_ids'):
            if key in payload:
                data[key] = payload[key]
        if 'segment_ids' in payload:
            project = self._require_project(db, data.get('project_id'))
            for sid in data.get('segment_ids') or []:
                target = self._row(db, sid, 'drama_segment')
                target_project = self._project_of(db, target)
                if target_project is None or target_project.id != project.id:
                    raise DramaError('SCOPE_MISMATCH', '分镜段不属于当前项目')
        if 'image_no' in payload or 'depends_on' in payload:
            data['image_no'] = _image_no(payload.get('image_no', data.get('image_no')))
            data['depends_on'] = _depends_on(payload.get('depends_on', data.get('depends_on')),
                                             data['image_no'])
        if 'main_image' in payload or ref_sent:
            data['main_image'] = _image_no(payload.get('main_image', data.get('main_image')),
                                           required=False)
        if 'gen_mode' in payload:
            data['gen_mode'] = _gen_mode(payload.get('gen_mode'))
        if 'negative_prompt' in payload:
            data['negative_prompt'] = _text(payload.get('negative_prompt'),
                                            'negative_prompt').strip()
        if 'source_prompt' in payload:
            data['source_prompt'] = _text(payload.get('source_prompt'),
                                          'source_prompt').strip()
        if data.get('type') == '声音':
            if 'cat1' in payload and data.get('cat1') not in REQUEST_SOUND_CATEGORIES:
                raise DramaError(
                    'INVALID_ARGUMENT',
                    '声音素材需求只允许角色声线或配音；其他声音请写入本集声音设计',
                    field='cat1', reason='声音需求分类受限',
                    allowed_values=list(REQUEST_SOUND_CATEGORIES))
            data['gen_mode'] = ''
            data['negative_prompt'] = ''
            data['source_prompt'] = ''
        data.pop('ref_images', None)
        if any(key in payload for key in structural):
            if data.get('type') != '声音' and not str(data.get('gen_prompt') or '').strip():
                raise DramaError('INVALID_ARGUMENT', '图片类素材需求必须填写生成提示词',
                                 field='gen_prompt', reason='图片类素材必须填写生成提示词',
                                 allowed_values=[])
            if data.get('image_no'):
                pool = self._image_pool(db, data.get('project_id'))
                self._check_image_no_unique(pool, data['image_no'],
                                            list(data.get('segment_ids') or []),
                                            own_ref='request:' + row.id)
                self._check_depends(db, data.get('project_id'), data['depends_on'],
                                    list(data.get('segment_ids') or []))
            if data.get('main_image'):
                self._check_main_image(db, data.get('project_id'), data['main_image'],
                                       list(data.get('segment_ids') or []),
                                       own_no=str(data.get('image_no') or ''))
            asset_data = {
                'type': data.get('type'), 'name': data.get('name'), 'owner': data.get('owner'),
                'cat1': data.get('cat1'), 'desc': data.get('desc'),
                'use': '', 'gen_prompt': data.get('gen_prompt') or '',
                'gen_mode': data.get('gen_mode') or '',
                'negative_prompt': data.get('negative_prompt') or '',
                'source_prompt': data.get('source_prompt') or '',
                'image_no': data.get('image_no') or '',
                'depends_on': data.get('depends_on') or [],
                'main_image': data.get('main_image') or '',
                'media_id': '', 'media_key': '', 'input_name': '', 'mime': '', 'checksum': '',
            }
            self._validate_asset(db, data.get('project_id'), asset_data)
            if str(data.get('slot') or '').strip():
                validate_slot(data.get('slot'), data.get('type'))
            placeholder = db.get(Entity, data.get('asset_id')) if data.get('asset_id') else None
            if placeholder is not None and placeholder.status == 'pending':
                self.db.change(placeholder, {**placeholder.data, **asset_data}, 'pending')
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    def link_asset_request(self, db, request_id, payload):
        """把未响应的素材需求链接到一条提示词槽位。

        写入当前占位素材（或已上传但未应用的素材），并登记目标分镜段和提示词，
        等需求响应后由既有应用流程把最终素材写回同一槽位。
        """
        row = self._asset_request(db, request_id)
        if row.status in REQUEST_DONE:
            raise DramaError('REQUEST_STATE_INVALID',
                             '需求已经响应、取消或删除，不能再链接', 409)
        self._check_version(row, payload)
        prompt = self._row(db, _text(payload.get('prompt_id'), 'prompt_id', required=True),
                           'drama_prompt')
        if prompt.status == 'deleted':
            raise DramaError('NOT_FOUND', '提示词已删除', 404)
        segment = self._row(db, prompt.parent, 'drama_segment')
        project = self._project_of(db, segment)
        if project is None or project.id != row.data.get('project_id'):
            raise DramaError('SCOPE_MISMATCH', '提示词不属于素材需求所在项目')
        raw_slot = _text(payload.get('slot'), 'slot') or row.data.get('slot') or ''
        if not str(raw_slot).strip():
            raise DramaError('INVALID_ARGUMENT', '链接素材需求需要指定槽位',
                             field='slot', reason='不能为空', allowed_values=[])
        slot_key = validate_slot(raw_slot, row.data.get('type'))
        current_slot = normalize_slot(row.data.get('slot'))
        if current_slot and current_slot != slot_key:
            raise DramaError('SLOT_TYPE_MISMATCH',
                             '素材需求已指定其他槽位，不能改到当前槽位',
                             field='slot', reason='需求槽位不一致', allowed_values=[current_slot])
        data = {**row.data}
        if not current_slot:
            data['slot'] = str(raw_slot).strip()
        segment_ids = list(data.get('segment_ids') or [])
        if segment.id not in segment_ids:
            segment_ids.append(segment.id)
        if row.data.get('image_no'):
            pool = self._image_pool(db, row.data.get('project_id'))
            self._check_image_no_unique(pool, row.data['image_no'],
                                        segment_ids, own_ref='request:' + row.id)
        prompt_ids = list(data.get('prompt_ids') or [])
        if prompt_ids:
            if prompt.data.get('pid') not in prompt_ids:
                prompt_ids.append(prompt.data.get('pid'))
        elif not (row.data.get('segment_ids') or []):
            # 项目级需求首次链接到具体提示词时只针对这一条，不扩散到同段其他提示词。
            prompt_ids = [prompt.data.get('pid')]
        data['segment_ids'] = segment_ids
        data['prompt_ids'] = [item for item in prompt_ids if item]
        applied = self._link_prompt_slot(db, prompt, slot_key, data.get('asset_id'))
        linked = list(data.get('linked_prompts') or [])
        linked = [item for item in linked if item.get('prompt_id') != prompt.id] + [applied]
        data['linked_prompts'] = linked
        self.db.change(row, data)
        return {'request': dump(row), 'prompt': dump(prompt), 'applied': applied}

    def cancel_asset_request(self, db, request_id, payload):
        row = self._asset_request(db, request_id)
        self._check_version(row, payload)
        asset_id = row.data.get('asset_id')
        if asset_id:
            asset = db.get(Entity, asset_id)
            if asset is not None and asset.status == 'pending':
                self.db.change(asset, {**asset.data}, 'merged')
        self.db.change(row, {**row.data}, status='ignored')
        return dump(row)

    def delete_asset_request(self, db, request_id, payload=None):
        """硬删除需求记录；还没响应的占位素材一并删除，已响应素材保留。"""
        row = self._asset_request(db, request_id)
        self._check_version(row, payload or {})
        asset_id = row.data.get('asset_id')
        asset = db.get(Entity, asset_id) if asset_id else None
        self.db.delete(db, row)
        if asset is not None and asset.status == 'pending':
            self.db.delete(db, asset)
        return {'id': request_id, 'status': 'deleted'}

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
        placeholder = db.get(Entity, row.data.get('asset_id')) if row.data.get('asset_id') else None
        if placeholder is not None and placeholder.id != asset_id and placeholder.status == 'pending':
            self.db.change(placeholder, {**placeholder.data}, 'merged')
        data = {**row.data, 'asset_id': asset_id}
        self.db.change(row, data, status='uploaded')
        return dump(row)

    def _link_prompt_slot(self, db, prompt, slot_key, asset_id):
        """把素材写入单条提示词槽位；已有视频只标记建议重跑。"""
        if not slot_key:
            raise DramaError('INVALID_ARGUMENT', '素材需求还没有槽位，不能写入提示词',
                             field='slot', reason='不能为空', allowed_values=[])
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
        return {'segment_id': prompt.parent, 'prompt_id': prompt.id,
                'pid': prompt.data.get('pid'), 'rerun_suggested': has_video}

    def _apply_request_slots(self, db, row, asset_id):
        """把需求绑定的素材写入目标提示词槽位；返回实际写入的提示词。"""
        slot_key = normalize_slot(row.data.get('slot'))
        if not slot_key:
            # 早期阶段只登记需求、还没有槽位；响应后先成为普通素材。
            return []
        applied = []
        seen = set()
        for segment_id in row.data.get('segment_ids') or []:
            for prompt in alive(self.db.list(db, 'drama_prompt', segment_id)):
                if prompt.id in seen:
                    continue
                if row.data.get('prompt_ids') and prompt.data.get('pid') not in row.data['prompt_ids']:
                    continue
                seen.add(prompt.id)
                applied.append(self._link_prompt_slot(db, prompt, slot_key, asset_id))
        return applied

    def _finish_asset_request(self, db, row, asset_id):
        applied = self._apply_request_slots(db, row, asset_id)
        image_no = row.data.get('image_no') or ''
        if image_no:
            asset = db.get(Entity, asset_id)
            if asset is not None and not str(asset.data.get('image_no') or '').strip():
                # 占位素材默认带需求编号；合并到已有素材时保留该素材自己的编号。
                self.db.change(asset, {**asset.data, 'image_no': image_no,
                                       'depends_on': row.data.get('depends_on') or [],
                                       'main_image': row.data.get('main_image') or '',
                                       'gen_mode': row.data.get('gen_mode') or '',
                                       'negative_prompt': row.data.get('negative_prompt') or '',
                                       'source_prompt': row.data.get('source_prompt') or ''})
        data = {**row.data, 'asset_id': asset_id, 'applied_prompts': applied,
                'resolved_at': now_iso()}
        self.db.change(row, data, status='applied' if applied else 'resolved')
        return {'request': dump(row), 'applied': applied, 'asset_id': asset_id}

    def apply_asset_request(self, db, request_id, payload):
        row = self._asset_request(db, request_id)
        self._check_version(row, payload)
        if row.status not in ('uploaded', 'applied'):
            raise DramaError('REQUEST_STATE_INVALID', '素材还没有上传，不能应用')
        asset_id = row.data.get('asset_id')
        if not asset_id:
            raise DramaError('REQUEST_STATE_INVALID', '需求没有绑定素材')
        return self._finish_asset_request(db, row, asset_id)

    def respond_asset_request_file(self, db, request_id, obj, mime, name):
        """用上传文件响应需求：占位素材补文件后转为正式素材。"""
        row = self._asset_request(db, request_id)
        if row.status in REQUEST_DONE:
            raise DramaError('REQUEST_STATE_INVALID', '需求已经响应过了')
        asset = self._row(db, row.data.get('asset_id'), 'drama_asset')
        if asset.status in ('deleted', 'merged'):
            raise DramaError('REQUEST_STATE_INVALID', '需求占位素材已失效，请重新创建需求')
        slot_key = normalize_slot(row.data.get('slot'))
        if slot_key.startswith('ref_image_') and not mime.startswith('image/'):
            raise DramaError('SLOT_TYPE_MISMATCH', '图片槽位只能上传图片文件')
        if slot_key.startswith('ref_audio_') and not mime.startswith('audio/'):
            raise DramaError('SLOT_TYPE_MISMATCH', '声音槽位只能上传音频文件')
        if not slot_key:
            if row.data.get('type') == '声音' and not mime.startswith('audio/'):
                raise DramaError('SLOT_TYPE_MISMATCH', '声音需求只能上传音频文件')
            if row.data.get('type') != '声音' and not mime.startswith('image/'):
                raise DramaError('SLOT_TYPE_MISMATCH', '图片类需求只能上传图片文件')
        data = {**asset.data, 'media_key': obj['key'], 'checksum': obj['checksum'],
                'media_id': '', 'input_name': name, 'mime': mime}
        self.db.change(asset, data, 'active')
        return self._finish_asset_request(db, row, asset.id)

    def respond_asset_request_link(self, db, request_id, payload):
        """用已有素材响应需求：同项目合并，跨项目复制文件到占位素材。"""
        row = self._asset_request(db, request_id)
        if row.status in REQUEST_DONE:
            raise DramaError('REQUEST_STATE_INVALID', '需求已经响应过了')
        target = self._row(db, _text(payload.get('asset_id'), 'asset_id', required=True),
                           'drama_asset')
        if target.status != 'active' or target.data.get('type') == '视频':
            raise DramaError('INVALID_ARGUMENT', '只能选择已上传文件的有效素材')
        if not (target.data.get('media_key') or target.data.get('media_id')):
            raise DramaError('INVALID_ARGUMENT', '所选素材还没有文件')
        slot_key = normalize_slot(row.data.get('slot'))
        if slot_key:
            if not slot_asset_type_ok(slot_key, target.data.get('type')):
                raise DramaError('SLOT_TYPE_MISMATCH', '所选素材类型与需求槽位不匹配')
        elif target.data.get('type') != row.data.get('type'):
            raise DramaError('SLOT_TYPE_MISMATCH', '所选素材类型与需求类型不匹配')
        placeholder = self._row(db, row.data.get('asset_id'), 'drama_asset')
        if placeholder.status in ('deleted', 'merged'):
            raise DramaError('REQUEST_STATE_INVALID', '需求占位素材已失效，请重新创建需求')
        if target.parent == row.data.get('project_id'):
            # 同项目合并：保留已有素材原样，占位素材隐藏。
            self.db.change(placeholder, {**placeholder.data}, 'merged')
            chosen = target.id
        else:
            # 跨项目复制：只复制文件，名称、分类、所属和说明以需求为准。
            if not target.data.get('media_key'):
                raise DramaError('INVALID_ARGUMENT', '所选素材没有可复制的文件')
            with self.service.store.get(target.data.get('media_key')) as stream:
                obj = self.service.store.put(stream, ASSET_UPLOAD_LIMIT)
            data = {**placeholder.data, 'media_key': obj['key'], 'checksum': obj['checksum'],
                    'media_id': '', 'mime': target.data.get('mime') or '',
                    'input_name': target.data.get('input_name') or target.data.get('name') or ''}
            self.db.change(placeholder, data, 'active')
            chosen = placeholder.id
        return self._finish_asset_request(db, row, chosen)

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
        self._check_asset_refs(db, payload.get('ref_images') or [], project_id)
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
        if not isinstance(asset_ids, list):
            raise DramaError('INVALID_ARGUMENT', 'ref_images 必须是素材编号数组')
        for asset_id in asset_ids:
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
            self._check_asset_refs(db, payload.get('ref_images') or [], row.parent)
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
            # 生成镜头属于分镜结果；待响应需求和已合并的占位素材只在需求里展示。
            if row.status in ('deleted', 'pending', 'merged') or row.data.get('type') == '视频':
                continue
            item = dump(row)
            item.pop('cat2', None)
            item['references'] = references.get(row.id, [])
            item['has_file'] = bool(row.data.get('media_key') or row.data.get('media_id'))
            item['file_url'] = '/api/drama/assets/%s/file' % row.id
            item['preview_url'] = '/api/drama/assets/%s/preview' % row.id
            result.append(item)
        return result

    def asset_media_info(self, row):
        """返回素材文件的可读信息：大小、图片尺寸或音频时长/采样率/声道。"""
        data = row.data
        info = {'mime': data.get('mime') or '', 'bytes': None,
                'width': None, 'height': None,
                'duration': None, 'sample_rate': None, 'channels': None}
        key = data.get('media_key')
        if not key:
            return info
        try:
            info['bytes'] = self.service.store.stat(key)
            path = self.service.store.path(key)
        except Exception:
            return info
        mime = info['mime']
        if mime.startswith('image/'):
            try:
                from PIL import Image
                with Image.open(path) as image:
                    info['width'], info['height'] = image.size
            except Exception:
                pass
        elif mime.startswith('audio/'):
            if path.suffix.lower() == '.wav':
                try:
                    import wave
                    with wave.open(str(path), 'rb') as handle:
                        info['channels'] = handle.getnchannels()
                        info['sample_rate'] = handle.getframerate()
                        frames = handle.getnframes()
                        if handle.getframerate():
                            info['duration'] = round(frames / float(handle.getframerate()), 2)
                except Exception:
                    pass
            else:
                try:
                    import re
                    import subprocess
                    import imageio_ffmpeg
                    result = subprocess.run(
                        [imageio_ffmpeg.get_ffmpeg_exe(), '-hide_banner', '-i', str(path)],
                        capture_output=True, text=True, timeout=15)
                    text = result.stderr or ''
                    duration = re.search(r'Duration: (\d+):(\d+):(\d+(?:\.\d+)?)', text)
                    if duration:
                        info['duration'] = (int(duration.group(1)) * 3600
                                            + int(duration.group(2)) * 60
                                            + float(duration.group(3)))
                    audio = re.search(r'Audio: .*?, (\d+) Hz, (mono|stereo|[\d.]+ channels)', text)
                    if audio:
                        info['sample_rate'] = int(audio.group(1))
                        label = audio.group(2)
                        info['channels'] = (1 if label == 'mono' else
                                            2 if label == 'stereo' else int(float(label.split()[0])))
                except Exception:
                    pass
        return info

    def _role_names(self, db, project_id):
        return {row.data.get('name') for row in self.db.list(db, 'drama_role', project_id)
                if row.status != 'deleted' and row.data.get('name')}

    def _validate_asset(self, db, project_id, data):
        """按素材类型校验所属和一级分类，避免模型读到错配素材。"""
        kind = data.get('type') or ''
        cat1 = data.get('cat1') or ''
        owner = data.get('owner') or ''
        if kind not in ASSET_TYPES:
            raise DramaError('INVALID_ARGUMENT', '素材类型只能是人物参考、场景、道具或声音',
                             field='type', reason='未知素材类型',
                             allowed_values=list(ASSET_TYPES))
        if not cat1:
            raise DramaError('INVALID_ARGUMENT', '素材必须填写一级分类',
                             field='cat1', reason='不能为空',
                             allowed_values=list(ASSET_CATEGORIES.get(kind, ())))
        allowed = ASSET_CATEGORIES.get(kind, ())
        if allowed and cat1 not in allowed:
            raise DramaError('INVALID_ARGUMENT', kind + '的分类只能是' + '、'.join(allowed),
                             field='cat1', reason='不支持的分类',
                             allowed_values=list(allowed))
        roles = self._role_names(db, project_id)
        if kind == '场景':
            if owner:
                raise DramaError('INVALID_ARGUMENT', '场景参考不设置所属')
            return
        if kind in ('人物参考', '道具') and not owner:
            raise DramaError('INVALID_ARGUMENT', kind + '必须选择所属角色')
        if kind == '声音' and cat1 in ('角色声音', '配音') and not owner:
            raise DramaError('INVALID_ARGUMENT', '角色声音和配音必须选择所属角色')
        if kind in ('人物参考', '道具') or (kind == '声音' and cat1 in ('角色声音', '配音')):
            if owner not in roles:
                existing = '、'.join(sorted(roles)) or '（项目还没有角色）'
                raise DramaError('INVALID_ARGUMENT',
                                 '所属角色“%s”不在本项目或已删除；请先用 create_role 创建角色，'
                                 '或填写以下已有角色之一：%s' % (owner, existing))

    def create_asset(self, db, project_id, payload):
        self._require_project(db, project_id)
        atype = _text(payload.get('type'), 'type', required=True)
        # 素材编号必填，未给时自动生成项目内可用编号（声音类同样生成）。
        image_no = _image_no(payload.get('image_no'), required=False) \
            if payload.get('image_no') not in (None, '') else ''
        if atype in IMAGE_ASSET_TYPES or atype == '声音':
            if not image_no:
                image_no = self._next_image_no(db, project_id)
        self._reject_sound_deps(atype, payload)
        if payload.get('ref_images'):
            raise DramaError('INVALID_ARGUMENT', '参考图只支持单张主参考，不再接受参考列表',
                             field='ref_images', allowed_values=[])
        main_image = _image_no(payload.get('main_image'), required=False)
        data = {
            'type': _text(payload.get('type'), 'type', required=True),
            'name': _text(payload.get('name'), 'name', required=True),
            'owner': payload.get('owner') or '',
            'cat1': payload.get('cat1') or '',
            'desc': _text(payload.get('desc'), 'desc', required=True),
            'use': payload.get('use') or '',
            'gen_prompt': payload.get('gen_prompt') or '',
            'media_id': payload.get('media_id') or '',
            'media_key': payload.get('media_key') or '',
            'input_name': payload.get('input_name') or '',
            'mime': payload.get('mime') or '',
            'checksum': payload.get('checksum') or '',
            'image_no': image_no,
            'depends_on': _depends_on(payload.get('depends_on'), image_no),
            'main_image': main_image,
        }
        self._validate_asset(db, project_id, data)
        if image_no:
            self._check_image_no_unique(self._image_pool(db, project_id), image_no, [])
        self._check_main_image(db, project_id, main_image, [], own_no=image_no)
        row = self.db.add(db, 'drama_asset', data,
                          status=payload.get('status') or 'active', parent=project_id)
        return dump(row)

    def update_asset(self, db, asset_id, payload):
        row = self._row(db, asset_id, 'drama_asset')
        self._check_version(row, payload)
        data = {**row.data}
        self._reject_sound_deps(data.get('type') or '', payload)
        if payload.get('ref_images'):
            raise DramaError('INVALID_ARGUMENT', '参考图只支持单张主参考，不再接受参考列表',
                             field='ref_images', allowed_values=[])
        for key in ASSET_FIELDS:
            if key in payload:
                data[key] = payload[key]
        data.pop('cat2', None)
        if 'image_no' in payload or 'depends_on' in payload:
            data['image_no'] = _image_no(payload.get('image_no', data.get('image_no')),
                                         required=False)
            data['depends_on'] = _depends_on(payload.get('depends_on', data.get('depends_on')),
                                             data['image_no'])
        if 'main_image' in payload:
            data['main_image'] = _image_no(payload.get('main_image', data.get('main_image')),
                                           required=False)
        data.pop('ref_images', None)
        if any(key in payload for key in ('type', 'owner', 'cat1')):
            self._validate_asset(db, row.parent, data)
        if data.get('image_no'):
            self._check_image_no_unique(self._image_pool(db, row.parent), data['image_no'],
                                        [], own_ref='asset:' + row.id)
        if data.get('main_image'):
            self._check_main_image(db, row.parent, data['main_image'], [],
                                   own_no=str(data.get('image_no') or ''))
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    def replace_asset_file(self, db, asset_id, obj, mime, name):
        """替换素材文件，素材编号不变，原有提示词和角色引用继续有效。"""
        row = self._row(db, asset_id, 'drama_asset')
        if row.status != 'active':
            raise DramaError('NOT_FOUND', '素材已删除或不可用', 404)
        kind = row.data.get('type') or ''
        if kind == '声音' and not mime.startswith('audio/'):
            raise DramaError('INVALID_ARGUMENT', '声音素材只能上传音频文件')
        if kind in IMAGE_ASSET_TYPES and not mime.startswith('image/'):
            raise DramaError('INVALID_ARGUMENT', '该素材只能上传图片文件')
        if kind not in ('声音',) and kind not in IMAGE_ASSET_TYPES:
            raise DramaError('INVALID_ARGUMENT', '该素材类型不支持替换文件')
        data = {**row.data, 'media_key': obj['key'], 'checksum': obj['checksum'],
                'media_id': '', 'input_name': name, 'mime': mime}
        self.db.change(row, data)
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
    def _sync_rule_bindings(self, db, knowledge_id, scope, scope_mode=None):
        """绑定只保留为历史记录；分类规则不按项目绑定，也不用于范围绕过。"""
        projects = [row.id for row in self.db.list(db, 'drama_project')
                    if row.status != 'deleted']
        project_ids = set(projects)
        if scope_mode == rules.MODE_CATEGORIES:
            target = set()
        elif scope_mode == rules.MODE_PENDING:
            target = {item for item in scope if item in project_ids}
        else:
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

    def list_knowledge(self, db, kind=None, project_id=None, category=None):
        rows = alive(self.db.list(db, 'drama_knowledge_item'))
        by_id, by_name = rules.project_maps(self.db, db)
        if kind:
            rows = [x for x in rows if x.data.get('kind') == kind]
        if project_id:
            self._require_project(db, project_id)
            project = db.get(Entity, project_id)
            bound = self._bound_ids(db, project_id)
            rows = [x for x in rows
                    if (rules.applies(x, project, by_id, by_name)
                        if x.data.get('kind') == 'rule' else x.id in bound)]
        if category is not None:
            key = rules.category_key(category)
            rows = [x for x in rows if x.data.get('kind') != 'rule'
                    or rules.resolve_scope(x, by_id, by_name)['mode'] == rules.MODE_GENERAL
                    or key in rules.resolve_scope(x, by_id, by_name)['categories']]
        items = []
        for x in rows:
            item = {**dump(x), 'type': x.data.get('type')
                    or ('其他规则' if x.data.get('kind') == 'rule' else ''),
                    'tasks': normalize_tasks(x.data.get('tasks')),
                    'timing': normalize_timing(x.data.get('timing')),
                    **enabled_view(x.data)}
            if x.data.get('kind') == 'rule':
                item.update(rules.scope_public(x, by_id, by_name))
                item.update(rules.segment_public(x.data.get('body')))
                if x.data.get('type') == 'skill':
                    item['description'] = skill_description(x.data.get('body'))
            items.append(item)
        return items

    def _skill_row(self, db, skill_id):
        name = str(skill_id or '').strip()
        if not name:
            return None
        return next((row for row in alive(self.db.list(db, 'drama_knowledge_item'))
                     if row.data.get('type') == 'skill'
                     and ((row.data.get('skill_id') or row.id) == name or row.id == name)),
                    None)

    def validate_used_skills(self, db, values, stage=''):
        """采用清单校验；逻辑与阶段审核共用模块级实现。"""
        return validate_skill_references(self.db, db, values, stage)

    def _skill_parent(self, db, parent_skill_id, current_id=None):
        if not parent_skill_id:
            return None
        parent = self._skill_row(db, parent_skill_id)
        if parent is None:
            raise DramaError('NOT_FOUND', '父级 Skill 不存在：%s' % parent_skill_id,
                             field='parent_skill_id')
        if current_id and parent.id == current_id:
            raise DramaError('INVALID_ARGUMENT', 'Skill 不能以自身为父级',
                             field='parent_skill_id')
        if parent.data.get('parent_skill_id'):
            raise DramaError('INVALID_ARGUMENT', 'Skill 只支持主 Skill 加一层子 Skill',
                             field='parent_skill_id')
        return parent

    def _skill_children(self, db, skill_id):
        return [row for row in alive(self.db.list(db, 'drama_knowledge_item'))
                if row.data.get('type') == 'skill'
                and row.data.get('parent_skill_id') == skill_id]

    def _skill_group_rows(self, db, group_id):
        return [row for row in alive(self.db.list(db, 'drama_knowledge_item'))
                if row.data.get('type') == 'skill'
                and (row.data.get('skill_group_id') or row.data.get('skill_id') or row.id)
                == group_id]

    def _bump_skill_group(self, db, root_row):
        """根 Skill 组合迭代 +1，所有成员同步并写组合快照。"""
        group_id = (root_row.data.get('skill_group_id')
                    or root_row.data.get('skill_id') or root_row.id)
        iteration = int(root_row.data.get('group_iteration') or 1) + 1
        rows = self._skill_group_rows(db, group_id)
        if root_row not in rows:
            rows.append(root_row)
        for row in rows:
            self.db.change(row, {**row.data, 'skill_group_id': group_id,
                                 'group_iteration': iteration,
                                 'group_updated_at': now_iso()}, row.status)
        self.db.add(db, SKILL_SNAPSHOT_KIND, {
            'group_id': group_id, 'group_iteration': iteration,
            'items': [{'skill_id': row.data.get('skill_id') or row.id,
                       'revision': row.data.get('revision') or 1}
                      for row in rows],
            'created_at': now_iso(),
        }, parent=root_row.id, status='active')
        return iteration

    def _skill_snapshots(self, db, group_id):
        rows = [row for row in self.db.list(db, SKILL_SNAPSHOT_KIND)
                if row.status != 'deleted' and row.data.get('group_id') == group_id]
        rows.sort(key=lambda row: int(row.data.get('group_iteration') or 0))
        return [dump(row) for row in rows]

    def create_knowledge(self, db, payload):
        kind = payload.get('kind') or 'rule'
        if kind not in ('rule', 'reference'):
            raise DramaError('INVALID_ARGUMENT', 'kind 只能是 rule 或 reference')
        timing = normalize_timing(payload.get('timing'))
        if timing and timing not in KNOWLEDGE_TIMINGS:
            raise DramaError('INVALID_ARGUMENT', '读取时机不在允许范围')
        by_id, by_name = rules.project_maps(self.db, db)
        scope = (rules.scope_from_payload(payload, by_id, by_name)
                 if kind == 'rule' else None)
        data = {
            'kind': kind,
            'title': _text(payload.get('title'), 'title', required=True),
            'body': _text(payload.get('body'), 'body'),
            'scope': normalize_scope(self.service, db, payload.get('scope')),
            'tasks': normalize_tasks(payload.get('tasks')),
            'timing': normalize_timing(payload.get('timing')),
            'read': payload.get('read') or 'full',
            'priority': priority_value(payload.get('priority')),
            'revision': 1,
            'versions': [],
        }
        if kind == 'rule':
            if scope is None:
                scope = {'scope_mode': rules.MODE_GENERAL, 'categories': [],
                         'legacy_scope': [], 'migration_issues': []}
            data = rules.apply_scope(data, scope)
            data['scope'] = (['通用'] if scope.get('scope_mode') == rules.MODE_GENERAL
                             else list(scope.get('legacy_scope') or []))
        if primary_review_stages(payload.get('review_stages')) is not None:
            data['review_stages'] = primary_review_stages(payload.get('review_stages'))
        knowledge_id = uid()
        if kind == 'rule':
            rule_type = str(payload.get('type') or '其他规则')
            if rule_type not in RULE_TYPES:
                raise DramaError('INVALID_ARGUMENT', '规则类型只能是 skill 或其他规则')
            data['type'] = rule_type
            data['line'] = _line(payload.get('line'),
                                 'both' if rule_type == 'skill' else 'rule')
            if 'segments' in payload:
                data['segments'] = _rule_segments(payload.get('segments'))
            if rule_type == 'skill':
                skill_id = str(payload.get('skill_id') or knowledge_id).strip()
                self._check_skill_id(db, skill_id)
                data['skill_id'] = skill_id
                files = payload.get('files')
                data['files'] = _skill_files([] if files is None else files)
                parent = self._skill_parent(db, payload.get('parent_skill_id'))
                data['parent_skill_id'] = (parent.data.get('skill_id') or parent.id
                                           if parent is not None else '')
                data['skill_group_id'] = ((parent.data.get('skill_group_id')
                                           or parent.data.get('skill_id') or parent.id)
                                          if parent is not None else skill_id)
                data['group_iteration'] = (parent.data.get('group_iteration') or 1
                                           if parent is not None else 1)
                data['skill_status'] = _skill_status(payload.get('skill_status'))
                data['keywords'] = _keywords(payload.get('keywords'))
                data['stage_scope'] = _stage_scope(payload.get('stage_scope'))
                # Skill 固定按需参考、列表只给摘要；详情仍由 skill 工具读取全文。
                data['timing'] = '按需参考'
                data['read'] = 'summary'
            else:
                data.pop('files', None)
                if payload.get('enabled') is not None:
                    if not isinstance(payload.get('enabled'), bool):
                        raise DramaError('INVALID_ARGUMENT', 'enabled 必须是布尔值',
                                         field='enabled')
                    data['enabled'] = payload.get('enabled')
        row = self.db.add(db, 'drama_knowledge_item', data,
                          status=payload.get('status') or 'active', id=knowledge_id)
        if kind == 'rule' and data.get('type') == 'skill':
            parent = self._skill_parent(db, data.get('parent_skill_id'))
            if parent is not None:
                self._bump_skill_group(db, parent)
            else:
                self.db.add(db, SKILL_SNAPSHOT_KIND, {
                    'group_id': data.get('skill_group_id'), 'group_iteration': 1,
                    'items': [{'skill_id': data.get('skill_id'), 'revision': 1}],
                    'created_at': now_iso(),
                }, parent=row.id, status='active')
                self.db.change(row, {**row.data, 'group_iteration': 1,
                                     'group_updated_at': now_iso()}, row.status)
        if kind == 'rule' and data.get('type') != 'skill':
            self._sync_rule_bindings(db, row.id, data.get('scope') or [], data.get('scope_mode'))
        elif kind != 'rule' and payload.get('project_id'):
            self.bind_knowledge(db, payload['project_id'], {'knowledge_id': row.id})
        result = dump(row)
        if kind == 'rule':
            by_id, by_name = rules.project_maps(self.db, db)
            result.update(rules.scope_public(row, by_id, by_name))
            result.update(rules.segment_public(result.get('body')))
        return result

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
        if row.data.get('kind') == 'rule':
            by_id, by_name = rules.project_maps(self.db, db)
            scope = rules.scope_from_payload(payload, by_id, by_name)
            if scope is not None:
                data = rules.apply_scope(data, scope)
                data['scope'] = (['通用'] if scope.get('scope_mode') == rules.MODE_GENERAL
                                 else list(scope.get('legacy_scope') or []))
        elif 'scope' in payload:
            data['scope'] = normalize_scope(self.service, db, payload['scope'])
        if 'tasks' in payload:
            data['tasks'] = normalize_tasks(payload['tasks'])
        if 'timing' in payload:
            data['timing'] = normalize_timing(payload['timing'])
        if 'review_stages' in payload:
            data['review_stages'] = primary_review_stages(payload['review_stages'])
        for key in ('read', 'priority'):
            if key in payload:
                data[key] = (priority_value(payload[key]) if key == 'priority'
                             else payload[key])
        if 'type' in payload and row.data.get('kind') == 'rule':
            rule_type = str(payload.get('type') or '').strip()
            if rule_type not in RULE_TYPES:
                raise DramaError('INVALID_ARGUMENT', '规则类型只能是 skill 或其他规则')
            data['type'] = rule_type
            if rule_type == 'skill':
                skill_id = str(data.get('skill_id') or row.id).strip()
                self._check_skill_id(db, skill_id, row.id)
                data['skill_id'] = skill_id
                data.setdefault('files', [])
            else:
                data.pop('skill_id', None)
                data.pop('files', None)
                data['line'] = 'rule'
                for key in ('skill_status', 'keywords', 'stage_scope',
                            'parent_skill_id', 'skill_group_id', 'group_iteration'):
                    data.pop(key, None)
        if 'skill_id' in payload and data.get('type') == 'skill':
            skill_id = str(payload.get('skill_id') or '').strip() or str(data.get('skill_id') or row.id)
            self._check_skill_id(db, skill_id, row.id)
            data['skill_id'] = skill_id
        if row.data.get('kind') == 'rule':
            default_line = 'both' if data.get('type') == 'skill' else 'rule'
            if 'line' in payload:
                data['line'] = _line(payload.get('line'), default_line)
            if 'segments' in payload:
                data['segments'] = _rule_segments(payload.get('segments'))
            if data.get('type') == 'skill':
                if 'skill_status' in payload:
                    data['skill_status'] = _skill_status(payload.get('skill_status'),
                                                         data.get('skill_status') or 'enabled')
                if 'keywords' in payload:
                    data['keywords'] = _keywords(payload.get('keywords'))
                if 'stage_scope' in payload:
                    data['stage_scope'] = _stage_scope(payload.get('stage_scope'))
                if 'parent_skill_id' in payload:
                    new_parent = str(payload.get('parent_skill_id') or '').strip()
                    old_parent = str(row.data.get('parent_skill_id') or '').strip()
                    if new_parent != old_parent:
                        raise DramaError('INVALID_ARGUMENT',
                                         '父级只能在新建 Skill 时指定，避免形成三层结构',
                                         field='parent_skill_id')
                # Skill 不接受界面上的读取时机/方式修改，统一按需参考与摘要。
                data['timing'] = '按需参考'
                data['read'] = 'summary'
        if 'enabled' in payload:
            if not isinstance(payload.get('enabled'), bool):
                raise DramaError('INVALID_ARGUMENT', 'enabled 必须是布尔值',
                                 field='enabled')
            if row.data.get('kind') == 'rule' and row.data.get('type') == 'skill':
                raise DramaError('INVALID_ARGUMENT',
                                 '技能启停用请用 skill_status，不用 enabled',
                                 field='enabled')
            data['enabled'] = payload.get('enabled')
        if 'files' in payload:
            if data.get('type') != 'skill':
                raise DramaError('INVALID_ARGUMENT', '只有 skill 类型可以维护附属文件', field='files')
            files = payload.get('files')
            data['files'] = _skill_files([] if files is None else files)
        elif data.get('type') == 'skill' and 'files' not in data:
            data['files'] = []
        if data.get('timing') and data['timing'] not in KNOWLEDGE_TIMINGS:
            raise DramaError('INVALID_ARGUMENT', '读取时机不在允许范围')
        if not (payload.get('operation') or 'body' in payload or 'title' in payload
                or any(key in payload for key in
                       ('scope', 'scope_mode', 'categories', 'tasks', 'timing', 'read',
                        'priority', 'type', 'skill_id', 'files', 'line', 'skill_status',
                        'keywords', 'stage_scope', 'parent_skill_id', 'segments',
                        'enabled'))):
            raise DramaError('INVALID_ARGUMENT', '没有要修改的内容')
        data['revision'] = data.get('revision', 1) + 1
        if payload.get('save') or data.get('type') == 'skill':
            versions, number = knowledge_version(data, 'save')
            data['versions'] = versions
            data['version_no'] = number
        self.db.change(row, data, status=payload.get('status'))
        if data.get('kind') == 'rule' and data.get('type') == 'skill':
            parent = self._skill_parent(db, data.get('parent_skill_id'))
            self._bump_skill_group(db, parent or row)
        if data.get('kind') == 'rule' and data.get('type') != 'skill':
            self._sync_rule_bindings(db, row.id, data.get('scope') or [], data.get('scope_mode'))
        result = dump(row)
        if row.data.get('kind') == 'rule':
            by_id, by_name = rules.project_maps(self.db, db)
            result.update(rules.scope_public(row, by_id, by_name))
            result.update(rules.segment_public(result.get('body')))
        result.update(enabled_view(row.data))
        return result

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
            self._sync_rule_bindings(db, row.id, data.get('scope') or [], data.get('scope_mode'))
        result = dump(row)
        if data.get('kind') == 'rule':
            result.update(rules.segment_public(result.get('body')))
        return result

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
                    'timing', 'read', 'priority', 'files', 'scope_mode', 'categories',
                    'legacy_scope', 'migration_issues', 'line', 'keywords', 'stage_scope',
                    'skill_status', 'parent_skill_id', 'skill_group_id'):
            if key not in target:
                continue
            if key == 'files':
                data[key] = [dict(value) for value in (target[key] or [])]
            else:
                data[key] = target[key]
        if data.get('kind') == 'rule':
            by_id, by_name = rules.project_maps(self.db, db)
            if target.get('scope_mode') in rules.MODES:
                scope = {'scope_mode': target.get('scope_mode'),
                         'categories': rules.normalize_categories(target.get('categories')),
                         'legacy_scope': list(target.get('legacy_scope') or []),
                         'migration_issues': list(target.get('migration_issues') or [])}
            else:
                scope = rules.scope_from_legacy(target.get('scope'), by_id, by_name)
                scope['restore_upgrade_notice'] = '历史版本使用旧项目范围，已按当前风格与题材转换'
            data = rules.apply_scope(data, scope)
            data['scope'] = (['通用'] if scope.get('scope_mode') == rules.MODE_GENERAL
                             else list(scope.get('legacy_scope') or []))
        if data.get('type') != 'skill':
            data.pop('skill_id', None)
            data.pop('files', None)
        if data.get('segments') is not None:
            from .reference import sync_segments
            data['segments'] = sync_segments(data.get('segments'), data.get('body') or '')
        data['revision'] = data.get('revision', 1) + 1
        data['restored_from'] = version
        self.db.change(row, data)
        if data.get('kind') == 'rule' and data.get('type') != 'skill':
            self._sync_rule_bindings(db, row.id, data.get('scope') or [], data.get('scope_mode'))
        result = dump(row)
        if row.data.get('kind') == 'rule':
            by_id, by_name = rules.project_maps(self.db, db)
            result.update(rules.scope_public(row, by_id, by_name))
            result.update(rules.segment_public(result.get('body')))
        return result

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

    # ---------------------------------------------------------------- 生图工作流
    def list_image_workflows(self, db):
        return [dump(row) for row in self.db.list(db, 'drama_image_workflow')
                if row.status != 'deleted']

    def _image_workflow(self, db, workflow_id):
        row = db.get(Entity, workflow_id)
        if row is None or row.kind != 'drama_image_workflow' or row.status == 'deleted':
            raise DramaError('NOT_FOUND', '生图工作流不存在', 404)
        return row

    def create_image_workflow(self, db, payload):
        gen_mode = _gen_mode(payload.get('gen_mode'), required=True)
        workflow = payload.get('workflow') or {}
        if not isinstance(workflow, dict):
            raise DramaError('INVALID_ARGUMENT', 'workflow 必须是对象', field='workflow')
        overrides = payload.get('model_overrides') or {}
        if not isinstance(overrides, dict):
            raise DramaError('INVALID_ARGUMENT', 'model_overrides 必须是对象',
                             field='model_overrides')
        row = self.db.add(db, 'drama_image_workflow', {
            'name': _text(payload.get('name'), 'name', required=True),
            'gen_mode': gen_mode,
            'workflow': workflow,
            'model_overrides': overrides,
            'notes': _text(payload.get('notes'), 'notes'),
            'revision': 1,
        }, status=payload.get('status') or 'active')
        return dump(row)

    def update_image_workflow(self, db, workflow_id, payload):
        row = self._image_workflow(db, workflow_id)
        self._check_version(row, payload)
        data = {**row.data}
        if 'name' in payload:
            data['name'] = _text(payload.get('name'), 'name', required=True)
        if 'gen_mode' in payload:
            data['gen_mode'] = _gen_mode(payload.get('gen_mode'), required=True)
        if 'workflow' in payload:
            if not isinstance(payload.get('workflow'), dict):
                raise DramaError('INVALID_ARGUMENT', 'workflow 必须是对象', field='workflow')
            data['workflow'] = payload['workflow']
        if 'model_overrides' in payload:
            if not isinstance(payload.get('model_overrides'), dict):
                raise DramaError('INVALID_ARGUMENT', 'model_overrides 必须是对象',
                                 field='model_overrides')
            data['model_overrides'] = payload['model_overrides']
        if 'notes' in payload:
            data['notes'] = _text(payload.get('notes'), 'notes')
        data['revision'] = data.get('revision', 1) + 1
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    def delete_image_workflow(self, db, workflow_id):
        row = self._image_workflow(db, workflow_id)
        self.db.change(row, {**row.data}, 'deleted')
        return {'id': row.id, 'status': 'deleted'}

    # ---------------------------------------------------------------- 音频工作流
    def list_audio_workflows(self, db):
        return [dump(row) for row in self.db.list(db, 'drama_audio_workflow')
                if row.status != 'deleted']

    def _audio_workflow(self, db, workflow_id):
        row = db.get(Entity, workflow_id)
        if row is None or row.kind != 'drama_audio_workflow' or row.status == 'deleted':
            raise DramaError('NOT_FOUND', '音频工作流不存在', 404)
        return row

    def create_audio_workflow(self, db, payload):
        workflow = payload.get('workflow') or {}
        if not isinstance(workflow, dict):
            raise DramaError('INVALID_ARGUMENT', 'workflow 必须是对象', field='workflow')
        overrides = payload.get('model_overrides') or {}
        if not isinstance(overrides, dict):
            raise DramaError('INVALID_ARGUMENT', 'model_overrides 必须是对象',
                             field='model_overrides')
        row = self.db.add(db, 'drama_audio_workflow', {
            'name': _text(payload.get('name'), 'name', required=True),
            'workflow': workflow,
            'model_overrides': overrides,
            'notes': _text(payload.get('notes'), 'notes'),
            'revision': 1,
        }, status=payload.get('status') or 'active')
        return dump(row)

    def update_audio_workflow(self, db, workflow_id, payload):
        row = self._audio_workflow(db, workflow_id)
        self._check_version(row, payload)
        data = {**row.data}
        if 'name' in payload:
            data['name'] = _text(payload.get('name'), 'name', required=True)
        if 'workflow' in payload:
            if not isinstance(payload.get('workflow'), dict):
                raise DramaError('INVALID_ARGUMENT', 'workflow 必须是对象', field='workflow')
            data['workflow'] = payload['workflow']
        if 'model_overrides' in payload:
            if not isinstance(payload.get('model_overrides'), dict):
                raise DramaError('INVALID_ARGUMENT', 'model_overrides 必须是对象',
                                 field='model_overrides')
            data['model_overrides'] = payload['model_overrides']
        if 'notes' in payload:
            data['notes'] = _text(payload.get('notes'), 'notes')
        data['revision'] = data.get('revision', 1) + 1
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    def delete_audio_workflow(self, db, workflow_id):
        row = self._audio_workflow(db, workflow_id)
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
