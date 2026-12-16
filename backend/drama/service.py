"""短剧领域服务：项目、集、文档、分镜、提示词、素材需求和知识库。

数据落在现有 entities 表，按 drama_* kind 区分；不修改直播业务数据。
本模块只做业务编排和版本控制，不直接操作 ComfyUI 或外部剪辑。
"""
from datetime import datetime, timedelta, timezone
from functools import wraps
import hashlib
import json
import re

from sqlalchemy import select

from ..database import Entity, dump, uid
from . import rules
from .image_workflow import image_workflow_retired, standard_image_workflow, standard_image_workflow_rows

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


def knowledge_enabled(data):
    """知识条目运行时可用状态：规则看 enabled，技能看 skill_status。"""
    data = data or {}
    if data.get('kind') == 'rule' and data.get('type') == 'skill':
        return str(data.get('skill_status') or 'enabled') == 'enabled'
    return rule_enabled(data)


IMAGE_ASSET_TYPES = ('人物参考', '场景', '道具', '姿态')
ASSET_PROFILE_KIND = 'drama_asset_profile'
ASSET_TYPES = ('人物参考', '场景', '道具', '声音')
ASSET_CATEGORIES = {
    '人物参考': ('角色定妆',),
    '道具': ('角色道具', '剧情道具', '场景道具'),
    '声音': ('角色声音', '配音', '其他声音'),
}
REQUEST_STATES = ('pending', 'uploaded', 'applied', 'resolved', 'merged', 'ignored', 'deleted')
REQUEST_DONE = ('applied', 'resolved', 'merged', 'ignored', 'deleted')
PROJECT_FORMATS = ('横屏', '竖屏')
PROJECT_FORMAT_RESOLUTIONS = {'横屏': (1920, 1080), '竖屏': (1080, 1920)}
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
# 项目知识中心（P0）：可配置分类字段、资源、直接关系、集末完整状态快照。
# 页面沿用文档中心和素材库老入口；跨库读写本期明确拒绝；删除按逻辑删除。
KB_KIND = 'drama_kb'
KB_CATEGORY_KIND = 'drama_kb_category'
KB_FIELD_KIND = 'drama_kb_field'
KB_RESOURCE_KIND = 'drama_kb_resource'
KB_STATE_KIND = 'drama_kb_state'
KB_RELATION_KIND = 'drama_kb_relation'
# 字段类型：文本/数字/布尔/单选/多选/标签列表/图片/音频/视频/模型/通用附件/资源引用。
KB_FIELD_TYPES = ('text', 'number', 'boolean', 'single', 'multi', 'tags',
                  'image', 'audio', 'video', 'model', 'file', 'ref')
KB_FIELD_TYPE_LABELS = {'text': '文本', 'number': '数字', 'boolean': '布尔',
                        'single': '单选', 'multi': '多选', 'tags': '标签列表',
                        'image': '图片', 'audio': '音频', 'video': '视频',
                        'model': '模型', 'file': '通用附件', 'ref': '资源引用'}
KB_MEDIA_FIELD_TYPES = ('image', 'audio', 'video', 'model', 'file')
KB_MEDIA_MIME_PREFIX = {'image': 'image/', 'audio': 'audio/', 'video': 'video/'}
KB_CODE_PATTERN = re.compile(r'^[A-Za-z0-9_-]{1,64}$')


def _kb_code(value, field, required=False):
    """知识中心稳定编号：字母、数字、短横线和下划线，最多 64 字，创建后不可改。"""
    text = _text(value, field, required=required)
    if text and not KB_CODE_PATTERN.match(text):
        raise DramaError('INVALID_ARGUMENT', '编号只能是字母、数字、短横线和下划线，最多 64 字',
                         field=field)
    return text


def _kb_same_kb(db, project_id, row, kind_label):
    """断言记录属于当前项目的知识库；跨库读写本期明确拒绝。返回原记录供链式使用。"""
    kb = db.get(Entity, row.parent) if row else None
    if row is None or kb is None or kb.kind != KB_KIND or kb.parent != project_id \
            or kb.status == 'deleted' or row.status == 'deleted':
        raise DramaError('NOT_FOUND', kind_label + '不存在或已移除', 404)
    return row


def validate_kb_category(db, row, project_id):
    if row is None or row.kind != KB_CATEGORY_KIND:
        raise DramaError('NOT_FOUND', '分类不存在或已移除', 404)
    return _kb_same_kb(db, project_id, row, '分类')


def validate_kb_field(db, row, project_id):
    if row is None or row.kind != KB_FIELD_KIND or row.status == 'deleted':
        raise DramaError('NOT_FOUND', '字段不存在或已移除', 404)
    category = db.get(Entity, row.parent)
    validate_kb_category(db, category, project_id)
    return row


def validate_kb_resource(db, row, project_id):
    if row is None or row.kind != KB_RESOURCE_KIND:
        raise DramaError('NOT_FOUND', '资源不存在或已移除', 404)
    _kb_same_kb(db, project_id, row, '资源')
    validate_kb_category(db, db.get(Entity, row.data.get('category_id')), project_id)
    return row


def readable_kb_resource(db, row, project_id):
    """已删资源仍可读：历史状态和已采用记录可追查，新写和搜索照旧拒绝。"""
    if row is None or row.kind != KB_RESOURCE_KIND:
        raise DramaError('NOT_FOUND', '资源不存在或已移除', 404)
    kb = db.get(Entity, row.parent)
    if kb is None or kb.kind != KB_KIND or kb.parent != project_id \
            or kb.status == 'deleted':
        raise DramaError('NOT_FOUND', '资源不存在或已移除', 404)
    return row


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
# + review_stages=阶段 + line='rule'/'suggestion'。
# 后端判断、MCP 查询、迁移和测试都必须按 tasks/review_stages 识别，不能按 type 识别；
# 若以后要改成真正的类型，必须同时迁移数据、MCP 字段、审核组包和页面，不能只改展示。
WORK_STAGES = ('写剧本', '导演设计', '物理世界整理', '转分镜', '生图', '写提示词')
# 最后检查可挂的环节：六个工作环节都能有最后检查。写剧本、导演设计、转分镜、写提示词
# 由四阶段审核引擎执行；物理世界整理和生图的最后检查由工作流对应审核步骤执行，
# 只进规则库配置和派工资料，不进四阶段矩阵/回归（引擎阶段见 stage_review.STAGES）。
REVIEW_STAGES = WORK_STAGES


def primary_review_stages(values):
    """检查阶段只保留工作环节内的值；未提供时返回 None，交由调用处保持原数据。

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
        errors = [item for item in result.get('errors') or [] if isinstance(item, dict)]
        if errors:
            # 一次返回多条问题时，顶层仍用首条原因；同时单列首个可处理错误、总数和可修正字段，
            # 避免状态说明或后续提示盖住真正需要改的地方。正文与旧错误仍保留在各自字段里。
            first = next((item for item in errors if item.get('fixable') is not False),
                         errors[0])
            result.setdefault('first_error', first)
            result.setdefault('error_count', len(errors))
            if 'fixable' not in result:
                fields = []
                for item in errors:
                    if item.get('fixable') is False:
                        continue
                    field = item.get('field')
                    if field and field not in fields:
                        fields.append(field)
                result['fixable'] = fields
        return result


def now_iso():
    return datetime.now(TZ).isoformat(timespec='seconds')


def effective_record(source, *, asset_id='', media_key='', version=None, job_id='', **extra):
    """默认生效记录：上传、生成、复用或发布成功时由系统自动写入，不再要求人工确认。"""
    record = {'status': 'effective', 'source': source, 'at': now_iso(),
              'asset_id': asset_id or '', 'media_key': media_key or '',
              'version': version, 'job_id': job_id or ''}
    record.update(extra)
    return record


def rejection_record(reason, operator='', *, asset_id='', media_key='', version=None,
                     scope='image', keyframe_id=''):
    """用户明确打回时登记的原因、操作人和时间；原图与生效记录保留可查。"""
    return {'reason': reason, 'operator': operator or '用户', 'at': now_iso(),
            'asset_id': asset_id or '', 'media_key': media_key or '',
            'version': version, 'scope': scope, 'keyframe_id': keyframe_id or ''}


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


def skill_summary(row):
    return {'skill_id': row.data.get('skill_id') or row.id,
            'name': row.data.get('title') or row.id,
            'description': skill_description(row.data.get('body')),
            'stage_scope': rules.skill_stage_scope(row)}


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
        if rules.skill_status(row) != 'enabled':
            raise DramaError('INVALID_SKILL_REFERENCE',
                             '参考的 Skill 未启用：%s' % skill_id,
                             field='used_skills', extra={'skill_id': skill_id})
        if not rules.skill_stage_matches(row, stage):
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
        if row is not None and row.kind == ASSET_PROFILE_KIND:
            validate_asset_profile(row, project_id)
            result.append(doc_id)
            continue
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


def validate_asset_profile(row, project_id):
    if row is None or row.kind != ASSET_PROFILE_KIND or row.status != 'active':
        raise DramaError('INVALID_REFERENCE_DOCUMENT', '资产档案不存在或已停用', 404)
    if row.parent != project_id:
        raise DramaError('SCOPE_MISMATCH', '资产档案不属于当前项目', 409)
    return row


def asset_profile_states(db, row):
    """初始状态在所有集可用，集末状态保留在发布该状态的有效集下。"""
    states = []
    for state in (row.data.get('states') or {}).values():
        episode_id = state.get('episode_id')
        episode = db.get(Entity, episode_id) if episode_id else None
        if episode_id and (not episode or episode.kind != 'drama_episode'
                           or episode.parent != row.parent or episode.status == 'deleted'):
            continue
        states.append({**state, 'episode_no': episode.data.get('no') if episode else None})
    return sorted(states, key=lambda item: item['episode_no'] or 0)


def declared_asset_states(db, values, ids, episode_id=None):
    """保存声明中选择的状态编号，沿用同一份参考资料清单。"""
    allowed = set(ids)
    selected = {}
    for item in values or []:
        if not isinstance(item, dict) or 'state_ids' not in item:
            continue
        profile_id = item.get('id')
        row = db.get(Entity, profile_id) if isinstance(profile_id, str) and profile_id in allowed else None
        state_ids = item['state_ids']
        if (row is None or row.kind != ASSET_PROFILE_KIND or not isinstance(state_ids, list)
                or not state_ids or any(not isinstance(key, str) for key in state_ids)):
            raise DramaError('INVALID_ARGUMENT', '采用状态须填写该资产档案的状态编号列表',
                             field='used_documents')
        available = {state['id'] for state in asset_profile_states(db, row)}
        if set(state_ids) - available:
            raise DramaError('INVALID_ARGUMENT', '采用状态不属于本档案或所属集已删除',
                             field='used_documents')
        selected[profile_id] = list(dict.fromkeys([*selected.get(profile_id, []), *state_ids]))
    episode = db.get(Entity, episode_id) if episode_id else None
    for profile_id in ids:
        if profile_id in selected:
            continue
        row = db.get(Entity, profile_id)
        if row is None or row.kind != ASSET_PROFILE_KIND:
            continue
        effective = [state for state in asset_profile_states(db, row) if state['episode_no'] is None
                     or (episode and state['episode_no'] < episode.data['no'])]
        selected[profile_id] = [effective[-1]['id']] if effective else []
    return selected


def _stage_scope(value):
    result = []
    for item in value or []:
        key = str(item or '').strip()
        if key in WORK_STAGES and key not in result:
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


SEGMENT_MAX_SECONDS = 10


def _duration(value, default=None, maximum=SEGMENT_MAX_SECONDS):
    """按该段工作流的时长上限校验整数秒。"""
    requirement = f'每一段最长 {maximum} 秒，按整数秒'
    if value is None:
        if default is not None:
            return default
        raise DramaError('INVALID_ARGUMENT', 'duration 不能为空', field='duration',
                         reason=requirement, allowed_values=list(range(1, maximum + 1)))
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        raise DramaError('INVALID_ARGUMENT', f'duration 必须是 1～{maximum} 的整数秒：{requirement}',
                         field='duration', reason=requirement + '，超过请拆段',
                         allowed_values=list(range(1, maximum + 1)))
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


def kb_operation(fn):
    """操作记录与业务数据在同一事务保存。只在使用重试编号时保留完整回执。"""
    @wraps(fn)
    def record(self, db, project_id, *args, **kwargs):
        payload = args[0] if args else kwargs.get('payload', {})
        nonce = _text(payload.get('operation_id'), 'operation_id')
        action = fn.__name__
        log_id = None
        if nonce:
            key = json.dumps([project_id, action, nonce], ensure_ascii=False).encode()
            log_id = hashlib.sha256(key).hexdigest()[:32]
            request_hash = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
            log = db.get(Entity, log_id, with_for_update=True)
            if log:
                if log.kind != 'drama_kb_log' or log.data.get('hash') != request_hash:
                    raise DramaError('CONFLICT', '同一操作编号对应不同请求', 409)
                return log.data['receipt']
        result = fn(self, db, project_id, *args, **kwargs)
        if not result.get('preview'):
            entry = {'action': action, 'actor': db.info.get('kb_actor', '网页'),
                     'object_id': result.get('id') or result.get('resource_id') or project_id,
                     'version': result.get('version'), 'time': now_iso(),
                     'impact': result.get('impact') or result.get('affected_states') or result.get('created'),
                     'result': 'success'}
            if nonce:
                entry.update(hash=request_hash, receipt=result)
            self.db.add(db, 'drama_kb_log', entry, 'active', parent=project_id, id=log_id or uid())
        return result
    return record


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
            'image_route': _text(payload.get('image_route'), 'image_route'),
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
        if 'image_route' in payload:
            data['image_route'] = _text(payload['image_route'], 'image_route')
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

    @staticmethod
    def _adopted_source_value(db, value, project_id):
        """校验 MCP 声明的采用出处：原文编号、修订与行段必须真实可用。"""
        if not isinstance(value, dict):
            raise DramaError('INVALID_ARGUMENT', '采用出处须写明原文编号、修订与起止行',
                             field='adopted_source')
        try:
            document_id = _text(value.get('document_id'), 'document_id', required=True)
            revision = _int(value.get('revision'), 'revision', minimum=1)
            start = _int(value.get('start'), 'start', minimum=1)
            end = _int(value.get('end'), 'end', minimum=1)
        except DramaError as exc:
            raise DramaError(exc.code, exc.message, field='adopted_source',
                             reason=exc.reason, allowed_values=exc.allowed_values,
                             status=exc.status)
        if end < start:
            raise DramaError('INVALID_ARGUMENT', '采用出处结束行不能小于起始行',
                             field='adopted_source')
        row = db.get(Entity, document_id)
        if row is None or row.kind != 'drama_source_document' or row.status == 'deleted':
            raise DramaError('NOT_FOUND', '采用出处指向的原文不存在',
                             field='adopted_source', status=404)
        if row.data.get('project_id') != project_id or row.parent != project_id:
            raise DramaError('SCOPE_MISMATCH', '采用出处须是本项目的原文',
                             field='adopted_source')
        if row.data.get('revision', 1) != revision:
            raise DramaError('CONFLICT', '原文已有新修订，请按最新修订声明出处',
                             field='adopted_source', status=409)
        total = row.data.get('line_count') or 0
        if total and end > total:
            raise DramaError('INVALID_ARGUMENT', '采用出处超出原文实际行数',
                             field='adopted_source')
        return {'document_id': document_id, 'revision': revision,
                'start': start, 'end': end}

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
        adopted_source = None
        if 'adopted_source' in payload and payload.get('adopted_source') is not None:
            try:
                adopted_source = self._adopted_source_value(
                    db, payload.get('adopted_source'), project_id)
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
            'used_asset_states': declared_asset_states(db, payload.get('used_documents'),
                                                      documents_value, episode_id),
            **({'adopted_source': adopted_source} if adopted_source is not None else {}),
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
            data['used_asset_states'] = declared_asset_states(
                db, payload.get('used_documents'), new_documents, data.get('episode_id'))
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
        if 'adopted_source' in payload and payload.get('adopted_source') is not None:
            data['adopted_source'] = self._adopted_source_value(
                db, payload.get('adopted_source'), data.get('project_id') or '')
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
            data['used_asset_states'] = declared_asset_states(
                db, payload.get('used_documents'), data['used_documents'], data.get('episode_id'))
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
        if 'adopted_source' in payload and payload.get('adopted_source') is not None:
            data['adopted_source'] = self._adopted_source_value(
                db, payload.get('adopted_source'), data.get('project_id') or '')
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
        return [{**dump(row), 'max_seconds': self.segment_max_seconds(db, row.data.get('workflow_profile_id'))}
                for row in self.segment_rows(db, episode_id, sort=sort)]

    def segment_max_seconds(self, db, profile_id=None, *, required=False):
        if profile_id:
            profile = db.get(Entity, profile_id)
            if profile and profile.kind == 'drama_workflow_profile' and profile.status != 'deleted':
                return profile.data.get('max_segment_seconds', SEGMENT_MAX_SECONDS)
            if required:
                raise DramaError('NOT_FOUND', '视频工作流不存在或已删除', 404)
        return SEGMENT_MAX_SECONDS

    @staticmethod
    def _shot_coverage(values, duration):
        if not isinstance(values, list) or not values:
            raise DramaError('INVALID_ARGUMENT', '请填写生成段覆盖的原镜号及起止秒数', field='shot_coverage')
        coverage = []
        for item in values:
            if not isinstance(item, dict):
                raise DramaError('INVALID_ARGUMENT', '每项覆盖需要原镜号及起止秒数')
            shot = _text(item.get('shot'), 'shot', required=True)
            start, end = item.get('start'), item.get('end')
            if any(type(value) is not int for value in (start, end)) or not 0 <= start < end:
                raise DramaError('INVALID_ARGUMENT', '镜内覆盖起止须为非负整数秒，结束大于开始')
            declared = item.get('source_duration')
            if declared is not None and (type(declared) is not int or declared < end):
                raise DramaError('INVALID_ARGUMENT', '本段覆盖不能超过原镜头时长')
            coverage.append({'shot': shot, 'start': start, 'end': end,
                             **({'source_duration': declared} if declared is not None else {})})
        if sum(item['end'] - item['start'] for item in coverage) != duration:
            raise DramaError('INVALID_ARGUMENT', '镜内覆盖合计必须等于生成段时长')
        return coverage

    @staticmethod
    def validate_shot_sequence(segments, *, complete=False):
        """同一原镜按播放顺序覆盖，段与段之间不可重叠或跳过。"""
        ends, lengths = {}, {}
        for data in segments:
            for item in data.get('shot_coverage') or []:
                key = (data.get('scene_id'), item['shot'])
                expected = ends.get(key, 0)
                if item['start'] != expected:
                    raise DramaError(
                        'SHOT_COVERAGE_CONFLICT',
                        f"{item['shot']} 的覆盖应从 {expected} 秒接续，实际从 {item['start']} 秒开始",
                        field='shot_coverage', extra={'shot': item['shot'], 'expected_start': expected})
                ends[key] = item['end']
                declared = item.get('source_duration')
                if declared is not None and lengths.setdefault(key, declared) != declared:
                    raise DramaError('SHOT_COVERAGE_CONFLICT', '同一个原镜号登记了不同的成片时长')
                if key in lengths and item['end'] > lengths[key]:
                    raise DramaError('SHOT_COVERAGE_CONFLICT', '生成段覆盖超过原镜头时长')
        if complete:
            for key, length in lengths.items():
                if ends[key] != length:
                    raise DramaError('SHOT_COVERAGE_CONFLICT', f'{key[1]} 的原镜头尚未全部覆盖')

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
        dialogue = _text(payload.get('dialogue'), 'dialogue')
        # 未指定档案时绑定唯一的启用档案；MCP/页面新建分镜段也能明确登记工作流来源。
        profile_id = payload.get('workflow_profile_id') or ''
        if not profile_id:
            profiles = [x for x in self.db.list(db, 'drama_workflow_profile') if x.status != 'deleted']
            if len(profiles) == 1:
                profile_id = profiles[0].id
        duration = _duration(payload.get('duration'), 5,
                             self.segment_max_seconds(db, profile_id, required=True))
        coverage = (self._shot_coverage(payload['shot_coverage'], duration)
                    if 'shot_coverage' in payload else [])
        if coverage and not scene_id:
            raise DramaError('INVALID_ARGUMENT', '登记生成段时请填写所属场次', field='scene_id')
        if coverage:
            self.validate_shot_sequence([*(row.data for row in ordered[:index]),
                                         {'scene_id': scene_id, 'shot_coverage': coverage},
                                         *(row.data for row in ordered[index:])])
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
            'shot_coverage': coverage,
            'shot_routes': self._shot_image_routes(payload.get('shot_routes', []), coverage),
            'continuity': _text(payload.get('continuity'), 'continuity'),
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
            created.append(self.create_segment(db, episode_id, {
                'workflow_profile_id': payload.get('workflow_profile_id'), **item}))
        return {'items': created, 'count': len(created)}

    def _apply_segment_orders(self, db, rows, ordered_ids):
        """按 ordered_ids 重写 order；返回实际变化的段。"""
        self.validate_shot_sequence(rows[segment_id].data for segment_id in ordered_ids)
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
        if 'duration' in payload or 'workflow_profile_id' in payload:
            data['duration'] = _duration(
                data['duration'], maximum=self.segment_max_seconds(
                    db, data.get('workflow_profile_id'), required='workflow_profile_id' in payload))
        if 'shot_coverage' in payload or data.get('shot_coverage'):
            data['shot_coverage'] = self._shot_coverage(
                payload.get('shot_coverage', data.get('shot_coverage')), data['duration'])
            if not data.get('scene_id'):
                raise DramaError('INVALID_ARGUMENT', '登记生成段时请填写所属场次', field='scene_id')
        if 'continuity' in payload:
            data['continuity'] = _text(payload['continuity'], 'continuity')
        if 'shot_routes' in payload:
            data['shot_routes'] = self._shot_image_routes(payload['shot_routes'], data.get('shot_coverage') or [])
        elif 'shot_coverage' in payload and data.get('shot_routes'):
            shots = {item['shot'] for item in data['shot_coverage']}
            data['shot_routes'] = [item for item in data['shot_routes'] if item['shot'] in shots]
        if data.get('shot_coverage') or row.data.get('shot_coverage'):
            self.validate_shot_sequence([data if item.id == row.id else item.data
                                         for item in self.segment_rows(db, row.parent)])
        self.db.change(row, data, status=payload.get('status'))
        return dump(row)

    @staticmethod
    def _shot_image_routes(routes, coverage):
        shots = {item['shot'] for item in coverage}
        if not isinstance(routes, list):
            raise DramaError('INVALID_ARGUMENT', '每镜路线需按镜号填写列表', field='shot_routes')
        result, seen = [], set()
        for route in routes:
            if not isinstance(route, dict):
                raise DramaError('INVALID_ARGUMENT', '每镜路线须填写镜号、类别和依据')
            shot = _text(route.get('shot'), 'shot', required=True)
            category = _text(route.get('category'), 'category', required=True)
            if shot not in shots or shot in seen or category not in ('A', 'B', 'C', 'D', 'E', 'F', 'G', 'G2', 'H'):
                raise DramaError('INVALID_ARGUMENT', '每条路线须使用本段唯一镜号和已定义的类别')
            seen.add(shot)
            consistency = _text(route.get('consistency'), 'consistency') or '未给出'
            if consistency not in ('严格', '中等', '无', '未给出'):
                raise DramaError('INVALID_ARGUMENT', '一致性要求须填严格、中等、无或未给出')
            result.append({
                'shot': shot, 'category': category, 'consistency': consistency,
                'skill': _text(route.get('skill'), 'skill', required=True),
                'reason': _text(route.get('reason'), 'reason', required=True),
                'world_tier': _text(route.get('world_tier'), 'world_tier'),
                'frame_count': _int(route.get('frame_count', 1), 'frame_count', minimum=1),
                'missing': _text(route.get('missing'), 'missing'),
            })
        return result

    PHYSICAL_CHECKS = tuple(f'9.{number}' for number in range(1, 17)) + ('9.8.1',)

    def _production_document(self, db, episode_id, doc_id, doc_type):
        row = self._row(db, doc_id, 'drama_document')
        if (row.status == 'deleted' or row.data.get('archived')
                or not doc_enabled(row.data) or row.data.get('episode_id') != episode_id
                or row.data.get('type') != doc_type
                or not (row.data.get('draft') or '').strip()):
            raise DramaError('INVALID_ARGUMENT', '请选择本集有效的采用文档')
        return row

    def require_physical_world_release(self, db, episode_id):
        episode = self._row(db, episode_id, 'drama_episode')
        physical = episode.data.get('physical_world_check') or {}
        if not physical.get('released'):
            raise DramaError('PHYSICAL_WORLD_NOT_READY', '物理世界整理未全部通过', 409,
                             extra={'missing': physical.get('missing', list(self.PHYSICAL_CHECKS)),
                                    'failed': physical.get('failed', [])})
        director = self._production_document(db, episode.id, physical['director_id'], 'director_design')
        world = self._production_document(db, episode.id, physical['world_id'], 'world')
        if any((doc.data.get('revision') or 1) != physical[f'{key}_revision']
               for key, doc in (('director', director), ('world', world))):
            raise DramaError('PHYSICAL_WORLD_NOT_READY', '采用导演稿或整理结果已修改，请复查后重新放行', 409)
        return director, world

    @staticmethod
    def production_handoff(storyboard):
        body = storyboard.data.get('draft') or ''
        lines = body.splitlines()
        heading = re.compile(r'^#{1,6}\s+(?:[\d.]+\s+)?制作交接\s*$')
        expected = ['类别', '事项或实际编号', '状态', '影响场/镜/组及受限步骤', '下一步及验收证据']
        structured = re.fullmatch(r'\s*(?:#[^\n]*\n\s*)?```json\s*\n([\s\S]+)\n```\s*', body)
        if structured:
            try:
                document = json.loads(structured[1])
            except ValueError:
                document = None
            rows = document.get('二_制作交接') if isinstance(document, dict) else None
            keys = [*expected[:3], '影响场镜组及受限步骤', expected[-1]]
            if isinstance(rows, list) and all(isinstance(row, dict) and set(row) == set(keys)
                                               and all(isinstance(value, str) for value in row.values()) for row in rows):
                values = [[row[key] for key in keys] for row in rows]
                table = ['| ' + ' | '.join(value.replace('|', '｜').replace('\n', ' ') for value in row) + ' |'
                         for row in [expected, ['---'] * len(expected), *values]]
                return {'document_id': storyboard.id, 'revision': storyboard.data.get('revision') or 1,
                        'section': '制作交接', 'available': True, 'empty': not rows, 'body': '\n'.join(table),
                        'rows': values}
        cells = lambda line: [part.strip() for part in line.strip().strip('|').split('|')]
        for index, line in enumerate(lines):
            if not heading.match(line):
                continue
            section = []
            for row in lines[index + 1:]:
                if re.match(r'^#{1,6}\s+', row):
                    break
                if row.strip():
                    section.append(row.strip())
            if (len(section) >= 2 and cells(section[0]) == expected
                    and len(cells(section[1])) == len(expected)
                    and all(re.fullmatch(r':?-{3,}:?', part) for part in cells(section[1]))
                    and all(row.startswith('|') and len(cells(row)) == len(expected) for row in section[2:])):
                return {'document_id': storyboard.id, 'revision': storyboard.data.get('revision') or 1,
                        'section': '制作交接', 'available': True, 'empty': len(section) == 2,
                        'body': '\n'.join(section)}
        raise DramaError('PRODUCTION_HANDOFF_MISSING', '采用分镜缺少同版的完整制作交接表', 409)

    def image_handoff_requirements(self, db, data, segment, storyboard_id):
        """读取正式画面在同版制作交接中明确绑定的素材或生图需求。"""
        shot = data.get('shot')
        if not segment or (not shot and data.get('frame') is None):
            return None, {}
        episode_id = segment.parent
        if storyboard_id:
            storyboard = self._production_document(db, episode_id, storyboard_id, 'storyboard')
        else:
            candidates = [row for row in self.db.list(db, 'drama_document', episode_id)
                          if row.data.get('episode_id') == episode_id
                          and row.data.get('type') == 'storyboard'
                          and row.status != 'deleted' and not row.data.get('archived')
                          and doc_enabled(row.data) and (row.data.get('draft') or '').strip()]
            if not candidates:
                return None, {}
            if len(candidates) > 1:
                raise DramaError('INVALID_ARGUMENT', '本集有多份分镜，请指定本镜采用的分镜文档编号', 409,
                                 field='document_id', allowed_values=[row.id for row in candidates])
            storyboard = candidates[0]
        handoff = self.production_handoff(storyboard)
        shots = [shot] if shot else [item['shot'] for item in segment.data.get('shot_coverage') or []]
        shot_numbers = {int(code[1:]) for code in shots if re.fullmatch(r'S\d+', code, re.I)}
        scene_id = data.get('scene_id') or segment.data.get('scene_id')
        required = {}
        rows = handoff.get('rows')
        if rows is None:
            rows = [[cell.strip() for cell in line.strip('|').split('|')] for line in handoff['body'].splitlines()[2:]]
        for category, material, _, scope, _ in rows:
            if category not in ('素材', '生图', '人物', '场景', '道具', '白模'):
                continue
            ranges = re.findall(r'(?<![a-z0-9])S(\d+)(?:\s*[-–—~～至到]\s*S(\d+))?(?![a-z0-9])', scope, re.I)
            matches_shot = any(int(start) <= number <= int(end or start)
                               for start, end in ranges for number in shot_numbers)
            scope_ids = set(re.findall(r'(?<![a-z0-9])[0-9a-f]{32}(?![a-z0-9])', scope.lower()))
            if not matches_shot and (ranges or scene_id not in scope_ids):
                continue
            for entity_id in re.findall(r'(?<![a-z0-9])[0-9a-f]{32}(?![a-z0-9])', material.lower()):
                entity = db.get(Entity, entity_id)
                if entity is None:
                    continue
                if entity.kind == 'drama_asset' and entity.data.get('type') in IMAGE_ASSET_TYPES:
                    asset_id = entity.id
                    available = entity.parent == data['project_id'] and entity.status == 'active'
                elif (entity.kind == 'drama_asset_request'
                      and entity.data.get('type') in IMAGE_ASSET_TYPES):
                    asset_id = entity.data.get('resolved_asset_id') or entity.data.get('asset_id')
                    available = (entity.data.get('project_id') == data['project_id']
                                 and entity.status not in ('deleted', 'ignored'))
                else:
                    continue
                asset = db.get(Entity, asset_id) if asset_id and available else None
                required[entity.id] = {
                    'asset_id': asset.id if asset else '',
                    'media_key': asset.data.get('media_key') if asset and asset.status == 'active' else '',
                    'name': entity.data.get('name') or material,
                    'white_model': category == '白模' or '白模截图' in material,
                }
        return storyboard.id, required

    def check_image_handoff(self, db, data, segment, references, sources, *, route_override=None):
        """正式生图入队和交图沿用同一个素材及白模检查。"""
        if ((data.get('shot') or data.get('frame') is not None)
                and (segment is None or len(data.get('segment_ids') or []) != 1)):
            raise DramaError('INVALID_ARGUMENT', '正式画面需求须归属一个生成段', field='segment_ids')
        adopted, handoff = self.image_handoff_requirements(db, data, segment, data.get('document_id'))
        available = {(item['asset_id'], item.get('media_key')): item for item in [*sources, *references]}
        missing = [{'id': entity_id, 'name': item['name']} for entity_id, item in handoff.items()
                   if not item['media_key'] or (item['asset_id'], item['media_key']) not in available]
        if missing:
            raise DramaError('IMAGE_HANDOFF_REFERENCES_MISSING',
                             '制作交接所需参考图尚未接入：' + '、'.join(item['name'] for item in missing),
                             409, extra={'missing': missing})
        white_inputs = list(references)
        for item in handoff.values():
            if not item['white_model']:
                continue
            ref = available[item['asset_id'], item['media_key']]
            if ref in white_inputs:
                white_inputs.remove(ref)
            white_inputs.append({**ref, 'purpose': '白模截图'})
        shot_routes = (segment.data.get('shot_routes') or []) if segment else []
        shot = data.get('shot')
        covered = ({shot} if shot else
                   {item['shot'] for item in (segment.data.get('shot_coverage') or [])}
                   if segment and data.get('frame') is not None else set())
        white_required = (route_override == 'A' if route_override else
                          any(route['shot'] in covered and route['category'] == 'A' for route in shot_routes))
        white_model = self.require_white_model_capture(db, data, white_inputs,
                                                      required=white_required, sources=sources)
        if adopted and any(item['storyboard_id'] != adopted for item in white_model):
            raise DramaError('WHITE_MODEL_CHECK_REQUIRED', '白模截图核对记录与本镜采用分镜不一致', 409)
        return adopted, white_model

    def save_physical_world_check(self, db, episode_id, payload):
        episode = self._row(db, episode_id, 'drama_episode')
        director = self._production_document(db, episode_id, payload.get('director_id'), 'director_design')
        world = self._production_document(db, episode_id, payload.get('world_id'), 'world')
        adoption = episode.data.get('physical_world_started')
        if isinstance(adoption, dict) and adoption != {'id': director.id,
                                                       'revision': director.data.get('revision') or 1}:
            raise DramaError('CONFLICT', '采用导演稿或修订已变化，请重新开工后登记检查', 409)
        checks = payload.get('checks')
        if not isinstance(checks, dict) or set(checks) - set(self.PHYSICAL_CHECKS):
            raise DramaError('INVALID_ARGUMENT', '按物理世界整理第 9 节登记逐项检查')
        for key, value in checks.items():
            if (not isinstance(value, dict)
                    or value.get('result') not in ('passed', 'failed', 'not_applicable')
                    or not isinstance(value.get('evidence'), str) or not value['evidence'].strip()
                    or (key in ('9.15', '9.16') and value['result'] == 'not_applicable')):
                raise DramaError('INVALID_ARGUMENT', f'请填写检查 {key} 的结论和依据')
        missing = [key for key in self.PHYSICAL_CHECKS if key not in checks]
        failed = [key for key, item in checks.items() if item['result'] == 'failed']
        result = {'director_id': director.id, 'director_revision': director.data.get('revision') or 1,
                  'world_id': world.id, 'world_revision': world.data.get('revision') or 1,
                  'checks': checks, 'missing': missing, 'failed': failed,
                  'released': not missing and not failed}
        self.db.change(episode, {**episode.data, 'physical_world_check': result})
        return result

    def register_white_model(self, db, scene_id, payload):
        scene = self._row(db, scene_id, 'drama_scene')
        if scene.status == 'deleted':
            raise DramaError('NOT_FOUND', '场次已删除', 404)
        model_id = _text(payload.get('model_id'), 'model_id', required=True)
        version = _text(payload.get('model_version'), 'model_version', required=True)
        state = _text(payload.get('scene_state'), 'scene_state', required=True)
        source_id = _text(payload.get('source_id'), 'source_id')
        registry = dict(scene.data.get('white_models') or {})
        source = registry.get(source_id)
        if source_id and (source is None or source['scene_state'] != state):
            raise DramaError('INVALID_ARGUMENT', '派生摆位须指向本场同一剧情状态的已登记版本')
        model = payload.get('model')
        if not isinstance(model, dict) or not any(key in model for key in ('objects', 'cameras')):
            raise DramaError('INVALID_ARGUMENT', '请提交白模或摆位的 JSON 数据')
        evidence = _text(payload.get('evidence'), 'evidence', required=not source_id)
        scope = payload.get('approved_scope')
        if not source_id and (not isinstance(scope, list) or not scope
                              or not all(isinstance(item, str) and item.strip() for item in scope)):
            raise DramaError('INVALID_ARGUMENT', '主白模需登记实际检查通过的适用范围和依据')
        project = self._project_of(db, scene)
        placements = payload.get('placements') or []
        if not isinstance(placements, list) or any(not isinstance(item, dict) for item in placements):
            raise DramaError('INVALID_ARGUMENT', '摆入素材须附素材编号、状态和用途')
        links = [{**self._keyframe_asset(db, item.get('asset_id'), project.id),
                  'state': _text(item.get('state'), 'state', required=True),
                  'purpose': _text(item.get('purpose'), 'purpose', required=True)}
                 for item in placements]
        record = {'model_id': model_id, 'model_version': version, 'scene_state': state,
                  'source_id': source_id, 'evidence': evidence, 'model': model,
                  'approved_scope': source['approved_scope'] if source else scope,
                  'placements': links}
        for saved in registry.values():
            if (saved['model_id'], saved['model_version']) == (model_id, version):
                if any(saved.get(key) != value for key, value in record.items()):
                    raise DramaError('CONFLICT', '该白模版本已经登记，变更须另存新版本', 409)
                return saved
        record['id'] = uid()
        record['registration'] = len(registry) + 1
        registry[record['id']] = record
        self.db.change(scene, {**scene.data, 'white_models': registry})
        return record

    def white_model_library(self, db, scene_id, project_id=None):
        scene = self._row(db, scene_id, 'drama_scene')
        if scene.status == 'deleted' or (project_id and self._project_of(db, scene).id != project_id):
            raise DramaError('NOT_FOUND', '未找到该场白模资料', 404)
        return {'models': list((scene.data.get('white_models') or {}).values()),
                'captures': list((scene.data.get('white_model_captures') or {}).values())}

    def register_white_model_capture(self, db, scene_id, payload):
        scene = self._row(db, scene_id, 'drama_scene')
        segment = self._row(db, payload.get('segment_id'), 'drama_segment')
        if segment.status == 'deleted' or segment.data.get('scene_id') != scene.id:
            raise DramaError('INVALID_ARGUMENT', '白模截图不属于本场生成段')
        registry = scene.data.get('white_models') or {}
        model = registry.get(payload.get('white_model_id'))
        if not model or not model['source_id']:
            raise DramaError('INVALID_ARGUMENT', '正式镜头截图须采用已登记的派生摆位')
        scope = _text(payload.get('approved_use'), 'approved_use', required=True)
        if scope not in model['approved_scope']:
            raise DramaError('INVALID_ARGUMENT', '镜头用途超出主白模已通过的范围')
        storyboard = self._production_document(db, scene.parent, payload.get('storyboard_id'), 'storyboard')
        self.production_handoff(storyboard)
        shot = _text(payload.get('shot'), 'shot', required=True)
        if shot not in {item['shot'] for item in segment.data.get('shot_coverage') or []}:
            raise DramaError('INVALID_ARGUMENT', '截图镜号不在该生成段覆盖中')
        frame = payload.get('frame')
        if type(frame) is not int or frame < 1:
            raise DramaError('INVALID_ARGUMENT', '截图须登记帧序')
        camera = _text(payload.get('camera'), 'camera', required=True)
        panorama = payload.get('panorama') is True
        description = _text(payload.get('description'), 'description', required=not panorama)
        checks = payload.get('checks')
        if not isinstance(checks, dict) or any(
                not isinstance(checks.get(key), str) or not checks[key].strip()
                for key in ('people', 'background', 'props')):
            raise DramaError('INVALID_ARGUMENT', '须分别提供人物、背景、道具核对通过的依据')
        dimensions = payload.get('dimensions')
        if (not isinstance(dimensions, list) or len(dimensions) != 2
                or any(type(value) is not int or value < 1 for value in dimensions)):
            raise DramaError('INVALID_ARGUMENT', '截图须登记实际宽高')
        image = self._keyframe_asset(db, payload.get('asset_id'), self._project_of(db, scene).id)
        media = self.asset_media_info(self._row(db, image['asset_id'], 'drama_asset'))
        if dimensions != [media['width'], media['height']]:
            raise DramaError('INVALID_ARGUMENT', '登记宽高与截图文件的实际尺寸不符')
        capture = {'id': uid(), 'white_model_id': model['id'], 'approved_use': scope,
                   'storyboard_id': storyboard.id, 'storyboard_revision': storyboard.data.get('revision') or 1,
                   'segment_id': segment.id, 'shot': shot, 'frame': frame,
                   'camera': camera, 'description': description, 'panorama': panorama,
                   'dimensions': dimensions, 'checks': checks, 'image': image}
        records = scene.data.get('white_model_captures') or {}
        self.db.change(scene, {**scene.data, 'white_model_captures': {**records, capture['id']: capture}})
        from .pipeline_images import flag_capture_routes
        flag_capture_routes(self, db, self._project_of(db, scene).id, capture)
        return capture

    def require_white_model_capture(self, db, data, references, *, required=False, sources=()):
        record_id = data.get('white_model_capture_id')
        scene_id = data.get('scene_id')
        if not scene_id and data.get('segment_ids'):
            segment = db.get(Entity, data['segment_ids'][0])
            scene_id = segment.data.get('scene_id') if segment else None
        scene = db.get(Entity, scene_id) if scene_id else None
        captures = (scene.data.get('white_model_captures') or {}
                    if scene and scene.kind == 'drama_scene' and scene.status != 'deleted' else {})
        white_assets = {capture['image']['asset_id'] for capture in captures.values()}
        white_refs = [item for item in references
                      if item.get('white_model_capture_id') or item['asset_id'] in white_assets
                      or any(label in (item.get('purpose') or '').lower()
                             for label in ('白模', 'blockout', 'white_model'))]
        if required and not white_refs:
            white_refs = [item for item in sources
                          if (capture := captures.get(item.get('white_model_capture_id')))
                          and (capture['shot'], capture['frame']) == (data['shot'], data.get('frame') or 1)
                          and capture['segment_id'] in (data.get('segment_ids') or [])]
            if not white_refs:
                raise DramaError('WHITE_MODEL_CHECK_REQUIRED', '本镜采用白模出成片，缺少已核对的机位截图', 409)
        if not record_id and not white_refs:
            return []
        if not white_refs:
            raise DramaError('WHITE_MODEL_CHECK_REQUIRED', '核对过的白模截图必须实际接入生图', 409)
        records = []
        for ref in white_refs:
            capture = captures.get(ref.get('white_model_capture_id') or record_id)
            if (not capture or capture['segment_id'] not in (data.get('segment_ids') or [])
                    or (data.get('shot') and (capture['shot'], capture['frame'])
                        != (data['shot'], data.get('frame') or 1))):
                raise DramaError('WHITE_MODEL_CHECK_REQUIRED', '正式白模生图须使用本镜本帧已核对的截图', 409)
            storyboard = self._production_document(db, scene.parent, capture['storyboard_id'], 'storyboard')
            if capture['storyboard_revision'] != (storyboard.data.get('revision') or 1):
                raise DramaError('WHITE_MODEL_CHECK_REQUIRED', '采用分镜已改版，请重新核对机位截图', 409)
            image = capture['image']
            if (ref['asset_id'], ref.get('media_key')) != (image['asset_id'], image['media_key']):
                raise DramaError('WHITE_MODEL_CHECK_REQUIRED', '实际引用的白模截图与核对记录不一致', 409)
            registry = scene.data.get('white_models') or {}
            chain = []
            model = registry.get(capture['white_model_id'])
            while model:
                latest = max((item for item in registry.values()
                              if item['model_id'] == model['model_id']
                              and item['scene_state'] == model['scene_state']),
                             key=lambda item: item.get('registration', 0))
                if latest['id'] != model['id']:
                    raise DramaError('WHITE_MODEL_CHECK_REQUIRED', '白模或摆位已改版，请重新拍照核对', 409)
                chain.append({key: model[key] for key in ('id', 'model_id', 'model_version', 'source_id')})
                model = registry.get(model['source_id'])
            records.append({**capture, 'source_chain': chain})
        return records

    def _keyframe_asset(self, db, asset_id, project_id):
        asset = self._row(db, asset_id, 'drama_asset')
        data = asset.data
        if (asset.parent != project_id or asset.status != 'active'
                or not (data.get('mime') or '').startswith('image/') or not data.get('media_key')):
            raise DramaError('INVALID_ARGUMENT', '请选择本项目中可读取的正式图片素材')
        return {'asset_id': asset.id, 'asset_version': asset.version,
                'media_key': data['media_key'], 'mime': data['mime']}

    @staticmethod
    def _grid(value, coverage):
        if not isinstance(value, dict) or (value.get('rows'), value.get('columns')) not in ((2, 2), (2, 3)):
            raise DramaError('INVALID_ARGUMENT', '段级参考图须填写 2×2 或 2×3 格位映射', field='grid')
        rows, columns = value['rows'], value['columns']
        cells = value.get('cells')
        if not isinstance(cells, list) or len(cells) != rows * columns:
            raise DramaError('INVALID_ARGUMENT', '段级参考图每个格位均须指定一个镜号')
        shots = {item['shot'] for item in coverage}
        seen, used = set(), set()
        normalized = []
        for item in cells:
            if not isinstance(item, dict):
                raise DramaError('INVALID_ARGUMENT', '每格须填写行、列、镜号和用途')
            row, col, shot = item.get('row'), item.get('column'), item.get('shot')
            if (type(row) is not int or type(col) is not int or not 1 <= row <= rows
                    or not 1 <= col <= columns or (row, col) in seen or not isinstance(shot, str)
                    or not shot.strip() or (shots and shot not in shots)):
                raise DramaError('INVALID_ARGUMENT', '格位重复、越界或镜号不属于该生成段')
            seen.add((row, col))
            used.add(shot)
            normalized.append({'row': row, 'column': col, 'shot': shot,
                               'purpose': _text(item.get('purpose'), 'purpose', required=True)})
        if shots and used != shots:
            raise DramaError('INVALID_ARGUMENT', '格位映射应覆盖生成段内的全部镜号')
        return {'rows': rows, 'columns': columns,
                'cells': sorted(normalized, key=lambda item: (item['row'], item['column']))}

    def publish_keyframe(self, db, segment_id, payload, *, reuse_source=None):
        segment = self._row(db, segment_id, 'drama_segment')
        project = self._project_of(db, segment)
        if segment.status == 'deleted' or project is None:
            raise DramaError('NOT_FOUND', '生成段不存在', 404)
        shot = _text(payload.get('shot'), 'shot')
        frame = payload.get('frame', 1)
        coverage = segment.data.get('shot_coverage') or []
        if type(frame) is not int or frame < 1 or (not shot and frame != 1):
            raise DramaError('INVALID_ARGUMENT', '帧序须为正整数；分镜参考图每段一张')
        if shot and coverage and shot not in {item['shot'] for item in coverage}:
            raise DramaError('INVALID_ARGUMENT', '镜号不属于本生成段')
        grid = self._grid(payload.get('grid'), coverage) if not shot else None
        image = self._keyframe_asset(db, payload.get('asset_id'), project.id)
        references = payload.get('references', [])
        if not isinstance(references, list) or any(not isinstance(ref, dict) for ref in references):
            raise DramaError('INVALID_ARGUMENT', '参考图须为列表，每张附素材编号与用途')
        selected_asset = self._row(db, image['asset_id'], 'drama_asset')
        job_id = selected_asset.data.get('generation_job_id')
        job = db.get(Entity, job_id) if job_id else None
        document_id = _text(payload.get('document_id'), 'document_id')
        capture_id = _text(payload.get('white_model_capture_id'), 'white_model_capture_id')
        if reuse_source:
            # 默认生效口径：成品有可读图片且未被用户明确打回即可复用，不再要求先人工确认。
            if ((reuse_source.get('status') or '') in ('changes_requested', 'in_progress')
                    or reuse_source['image']['media_key'] != image['media_key']):
                raise DramaError('CONFLICT', '复用成品已被打回返修或采用版本已变化', 409)
            inputs = list(reuse_source['references'])
            source_inputs = list(reuse_source.get('source_references') or [])
            registered = {}
        elif (job is not None and job.kind == 'drama_job'
                and any(item.get('media_key') == image['media_key']
                        for item in job.data.get('results') or [])
                and 'references' in job.data):
            registered = {item['image']['asset_id']: item['id'] for item in job.data.get('white_model') or []}
            inputs = list(job.data['references'])
            source_inputs = list(job.data.get('source_references') or [])
            generated_from = job.data.get('storyboard_id')
            if generated_from and document_id and generated_from != document_id:
                raise DramaError('CONFLICT', '成品生成时采用的分镜与交图指定的分镜不同', 409)
            if generated_from and job.data.get('storyboard_revision') is not None:
                adopted = self._production_document(db, segment.parent, generated_from, 'storyboard')
                if (adopted.data.get('revision') or 1) != job.data['storyboard_revision']:
                    raise DramaError('CONFLICT', '成品生成所用的分镜已改版，请按当前采用稿核对成品', 409)
            document_id = generated_from or document_id
        else:
            inputs = [{**self._keyframe_asset(db, ref.get('asset_id'), project.id),
                       'purpose': _text(ref.get('purpose'), 'purpose', required=True),
                       **({'white_model_capture_id': _text(ref['white_model_capture_id'], 'white_model_capture_id')}
                          if ref.get('white_model_capture_id') else {})}
                      for ref in references]
            source_inputs = []
            registered = {}
        frames = list(segment.data.get('keyframes') or [])
        current = next((item for item in frames if item['shot'] == shot
                        and item['frame'] == frame and item['current']), None)
        if current and current['image']['media_key'] == image['media_key']:
            if current['references'] != inputs or current.get('grid') != grid:
                raise DramaError('CONFLICT', '同一成品的实际参考图记录已登记', 409)
            return current
        checked_inputs = [{**item, 'white_model_capture_id':
                           item.get('white_model_capture_id') or registered.get(item['asset_id'], '')}
                          for item in inputs]
        scope = {'project_id': project.id, 'segment_ids': [segment.id], 'shot': shot, 'frame': frame,
                 'document_id': document_id, 'white_model_capture_id': capture_id}
        if reuse_source:
            adopted_id, required = self.image_handoff_requirements(db, scope, segment, document_id)
            bound = {(ref['asset_id'], ref.get('media_key')) for ref in [*checked_inputs, *source_inputs]}
            missing = [item['name'] for item in required.values() if (item['asset_id'], item['media_key']) not in bound]
            if missing:
                raise DramaError('IMAGE_HANDOFF_REFERENCES_MISSING', '历史成品与本镜制作交接不匹配：' + '、'.join(missing), 409)
        else:
            adopted_id, _ = self.check_image_handoff(db, scope, segment, checked_inputs, source_inputs)
        if current:
            if payload.get('expected_keyframe_id') != current['id']:
                raise DramaError('CONFLICT', '当前关键帧已经变化，请刷新后再提交', 409)
            previous = {**current, 'current': False}
            if current['status'] in ('changes_requested', 'in_progress'):
                previous['status'] = 'revised'
            frames[frames.index(current)] = previous
        entry = {'id': uid(), 'segment_id': segment.id, 'shot': shot, 'frame': frame,
                 'current': True, 'status': 'pending', 'image': image, 'references': inputs, 'grid': grid,
                 'source_references': source_inputs,
                 'notes': [], 'replaces': current['id'] if current else '',
                 'effective': effective_record('published', asset_id=image['asset_id'],
                                               media_key=image['media_key'],
                                               version=image['asset_version']),
                 'effective_at': now_iso(), 'effective_source': 'published',
                 'created': now_iso()}
        if adopted_id:
            adopted = self._production_document(db, segment.parent, adopted_id, 'storyboard')
            entry['adopted_storyboard'] = {'document_id': adopted.id, 'revision': adopted.data.get('revision') or 1}
        if reuse_source:
            entry['reused_from'] = {key: reuse_source[key] for key in ('id', 'segment_id', 'shot', 'frame', 'image')}
        self.db.change(segment, {**segment.data, 'keyframes': [*frames, entry]})
        self._mark_published_requests(db, segment, shot, frame, image)
        return entry

    def review_keyframe(self, db, segment_id, payload, *, user_review=False):
        segment = self._row(db, segment_id, 'drama_segment')
        frames = list(segment.data.get('keyframes') or [])
        entry = next((item for item in frames if item['id'] == payload.get('keyframe_id')), None)
        if entry is None or not entry['current']:
            raise DramaError('CONFLICT', '当前关键帧已经变化，请刷新后再处理', 409)
        status = payload.get('status')
        operator = ''
        for key in ('operator', 'user', 'agent', 'conversation'):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                operator = value.strip()
                break
        operator = operator or '用户'
        reference_id = _text(payload.get('reference_id'), 'reference_id')
        # 可选意见关联：把本次备注/打回写回已有意见；不传时保持旧行为。
        opinion_ref = payload.get('opinion_id') or payload.get('opinion_code')
        request_id = _text(payload.get('request_id'), 'request_id')
        image_no = _text(payload.get('image_no'), 'image_no')
        opinion_row = None
        opinion_meta = {}
        project_id = ''
        if opinion_ref:
            from . import repair_opinions as opinions
            episode = db.get(Entity, segment.parent)
            project_id = episode.parent if episode is not None else ''
            if not reference_id:
                opinion_row = opinions.resolve_review_opinion(
                    self, db, opinion_ref, project_id=project_id, keyframe_id=entry['id'])
                opinion_meta = opinions.opinion_meta(opinion_row)
        if reference_id:
            reference = next((item for item in entry['references'] if item['asset_id'] == reference_id), None)
            if reference is None:
                raise DramaError('NOT_FOUND', '该关键帧没有引用这张参考图片', 404)
            asset = self._row(db, reference_id, 'drama_asset')
            if opinion_ref and opinion_row is None:
                from . import repair_opinions as opinions
                opinion_row = opinions.resolve_review_opinion(
                    self, db, opinion_ref, project_id=project_id, keyframe_id=entry['id'],
                    reference_id=reference_id, reference_media_key=reference['media_key'])
                opinion_meta = opinions.opinion_meta(opinion_row)
            reviews = dict(asset.data.get('image_feedback') or {})
            key = reference['media_key']
            previous = reviews.get(key) or {'notes': [], 'status': ''}
            rejections = [item for item in previous.get('rejections') or []
                          if isinstance(item, dict)]
            note = None
            rejection = None
            if user_review and status == 'changes_requested':
                if opinion_row is not None:
                    from . import repair_opinions as opinions
                    active = opinions.active_review_link(
                        opinion_row, keyframe_id=entry['id'], reference_id=reference_id,
                        media_key=key)
                    if active is not None and previous.get('status') in (
                            'changes_requested', 'in_progress'):
                        return {**previous, 'asset_id': asset.id, 'media_key': key,
                                'reused': True, **opinion_meta}
                note_text = _text(payload.get('note'), 'note', required=True)
                note = {'id': uid(), 'text': note_text, 'created': now_iso(),
                        'operator': operator}
                rejection = rejection_record(
                    note_text, operator, asset_id=asset.id, media_key=key,
                    version=asset.version, scope='reference')
                if opinion_row is not None:
                    note.update({'opinion_id': opinion_row.id,
                                 'opinion_code': opinion_meta.get('opinion_code') or ''})
                    rejection.update({
                        'opinion_id': opinion_row.id,
                        'opinion_code': opinion_meta.get('opinion_code') or '',
                        'note_id': note['id'],
                        'request_id': request_id, 'image_no': image_no,
                        'reference_asset_id': asset.id,
                        'reference_scope': payload.get('reference_scope')
                        or (opinion_row.data.get('target') or {}).get('reference_scope') or '',
                    })
                notes = [*previous['notes'], note]
                rejections.append(rejection)
            elif not user_review and status == 'in_progress' and previous['status'] in (
                    'changes_requested', 'in_progress'):
                notes = previous['notes']
            else:
                raise DramaError('INVALID_ARGUMENT', '当前参考图片无法执行该操作')
            entry_data = {**previous, 'status': status, 'notes': notes,
                          'rejections': rejections[-20:],
                          'rework_status': '待返修' if status == 'changes_requested' else ''}
            if opinion_row is not None:
                entry_data['opinion_id'] = opinion_row.id
            reviews[key] = entry_data
            self.db.change(asset, {**asset.data, 'image_feedback': reviews})
            result = {**entry_data, 'asset_id': asset.id, 'media_key': key}
            if opinion_row is not None and user_review and status == 'changes_requested':
                from . import repair_opinions as opinions
                review = {
                    'type': 'reference', 'status': status,
                    'keyframe_id': entry['id'], 'segment_id': segment.id,
                    'reference_asset_id': asset.id,
                    'reference_media_key': key,
                    'reference_version': rejection.get('version') if rejection else asset.version,
                    'reference_scope': payload.get('reference_scope')
                    or (opinion_row.data.get('target') or {}).get('reference_scope') or '',
                    'request_id': request_id, 'image_no': image_no,
                    'note_id': note['id'], 'note': note, 'rejection': rejection,
                    'operator': operator, 'at': rejection['at'],
                    'opinion_id': opinion_row.id,
                    'opinion_code': opinion_meta.get('opinion_code') or '',
                }
                opinions.link_review(self, db, opinion_row, review)
                result['linked_review'] = review
            return result
        if user_review and status == 'changes_requested':
            if opinion_row is not None:
                from . import repair_opinions as opinions
                active = opinions.active_review_link(opinion_row, keyframe_id=entry['id'])
                if active is not None and entry['status'] in ('changes_requested', 'in_progress'):
                    return {**entry, 'reused': True, **opinion_meta}
            note_text = _text(payload.get('note'), 'note', required=True)
            note = {'id': uid(), 'text': note_text, 'created': now_iso(),
                    'operator': operator}
            rejection = rejection_record(
                note_text, operator, asset_id=entry['image'].get('asset_id'),
                media_key=entry['image'].get('media_key'),
                version=entry['image'].get('asset_version'),
                scope='image', keyframe_id=entry['id'])
            if opinion_row is not None:
                note.update({'opinion_id': opinion_row.id,
                             'opinion_code': opinion_meta.get('opinion_code') or ''})
                rejection.update({'opinion_id': opinion_row.id,
                                  'opinion_code': opinion_meta.get('opinion_code') or '',
                                  'note_id': note['id'],
                                  'request_id': request_id, 'image_no': image_no})
            changes = {'notes': [*entry['notes'], note],
                       'rejections': [*(entry.get('rejections') or []), rejection],
                       'rejected_at': rejection['at'], 'rejected_by': operator}
        elif user_review and status == 'confirmed':
            changes = {}
        elif not user_review and status == 'in_progress' and entry['status'] in (
                'changes_requested', 'in_progress'):
            changes = {}
        else:
            raise DramaError('INVALID_ARGUMENT', '当前图片无法执行该操作')
        if status == 'confirmed' and entry['status'] == 'confirmed':
            if opinion_row is not None:
                from . import repair_opinions as opinions
                latest = opinions._latest_review(opinion_row)
                if (latest is not None and latest.get('type') == 'keyframe'
                        and latest.get('keyframe_id') == entry['id']
                        and latest.get('status') == 'confirmed'):
                    return {**entry, 'reused': True, **opinion_meta}
                review = {'type': 'keyframe', 'status': status, 'keyframe_id': entry['id'],
                          'segment_id': segment.id, 'request_id': request_id,
                          'image_no': image_no, 'note': None, 'rejection': None,
                          'operator': operator, 'at': now_iso(),
                          'opinion_id': opinion_row.id,
                          'opinion_code': opinion_meta.get('opinion_code') or ''}
                opinions.link_review(self, db, opinion_row, review)
                return {**entry, 'linked_review': review}
            return entry
        result = {**entry, **changes, 'status': status}
        frames[frames.index(entry)] = result
        self.db.change(segment, {**segment.data, 'keyframes': frames})
        if user_review and status == 'changes_requested':
            self._record_rejection(db, segment, entry['shot'], entry['frame'],
                                   changes['rejections'][-1])
            if opinion_row is not None:
                from . import repair_opinions as opinions
                review = {'type': 'keyframe', 'status': status, 'keyframe_id': entry['id'],
                          'segment_id': segment.id, 'request_id': request_id,
                          'image_no': image_no, 'note_id': note['id'], 'note': note,
                          'rejection': rejection, 'operator': operator,
                          'at': rejection['at'], 'opinion_id': opinion_row.id,
                          'opinion_code': opinion_meta.get('opinion_code') or ''}
                opinions.link_review(self, db, opinion_row, review)
                result['linked_review'] = review
        if user_review and status == 'confirmed':
            if opinion_row is not None:
                from . import repair_opinions as opinions
                review = {'type': 'keyframe', 'status': status, 'keyframe_id': entry['id'],
                          'segment_id': segment.id, 'request_id': request_id,
                          'image_no': image_no, 'note': None, 'rejection': None,
                          'operator': operator, 'at': now_iso(),
                          'opinion_id': opinion_row.id,
                          'opinion_code': opinion_meta.get('opinion_code') or ''}
                opinions.link_review(self, db, opinion_row, review)
                result['linked_review'] = review
            self._replace_video_keyframe(db, segment, result, frames)
        return result

    def _replace_video_keyframe(self, db, segment, current, frames):
        older = {frame['image']['asset_id'] for frame in frames if not frame['current']
                 and (frame['shot'], frame['frame']) == (current['shot'], current['frame'])}
        if not older:
            return
        new_image = current['image']['asset_id']
        for prompt in alive(self.db.list(db, 'drama_prompt', segment.id)):
            slots = {slot: new_image for slot, asset in (prompt.data.get('slots') or {}).items()
                     if slot.startswith('ref_image_') and asset in older}
            if slots:
                before = {**prompt.data}
                data = {**before}
                self._apply_prompt_slots(db, data, slots, self._project_of(db, segment))
                self._append_prompt_version(before, data)
                data.update(keyframe_updated=True, revision=(before.get('revision') or 0) + 1)
                self.db.change(prompt, data)

    def list_keyframes(self, db, episode_id, project_id=None, pending_only=False):
        episode = self._row(db, episode_id, 'drama_episode')
        if project_id and episode.parent != project_id:
            raise DramaError('SCOPE_MISMATCH', '该集不属于指定项目')
        segments = self.segment_rows(db, episode.id)
        replacements = {}
        for segment in segments:
            frames = segment.data.get('keyframes') or []
            current = {(frame['shot'], frame['frame']): frame['image'] for frame in frames if frame['current']}
            for frame in frames:
                if not frame['current']:
                    image = frame['image']
                    replacements[(image['asset_id'], image['media_key'])] = current.get((frame['shot'], frame['frame']))
        assets = {row.id: row.data for row in alive(self.db.list(db, 'drama_asset', episode.parent))}
        generated = {(item['asset_id'], item['media_key'])
                     for job in self.db.list(db, 'drama_job', episode.parent)
                     if job.data.get('episode_id') == episode.id and job.data.get('kind') == 'image'
                     for item in job.data.get('results') or []
                     if item.get('asset_id') and item.get('media_key')}
        used = {(item['asset_id'], item['media_key'])
                for segment in segments for job in self.db.list(db, 'drama_job', segment.id)
                if job.status != 'deleted' for item in (job.data.get('keyframe_images') or {}).values()
                if item and item.get('asset_id') and item.get('media_key')}
        result = []
        for segment in segments:
            for frame in segment.data.get('keyframes') or []:
                refs = [*frame['references'], *(frame.get('source_references') or [])]
                stale = list(dict.fromkeys(ref['asset_id'] for ref in refs
                                           if (ref['asset_id'], ref['media_key']) in replacements
                                           or assets.get(ref['asset_id'], {}).get('media_key') != ref['media_key']))
                reference_images = [
                    {**ref, 'name': assets.get(ref['asset_id'], {}).get('name') or ref.get('purpose'),
                     'newly_generated': (ref['asset_id'], ref['media_key']) in generated,
                     'used_in_video': (ref['asset_id'], ref['media_key']) in used,
                     'replacement_asset_id': (replacements.get((ref['asset_id'], ref['media_key'])) or {}).get('asset_id'),
                     'feedback': (assets.get(ref['asset_id'], {}).get('image_feedback') or {}).get(
                         ref['media_key']) or {}}
                    for ref in frame['references']]
                feedback_pending = any(ref['feedback'].get('status') in ('changes_requested', 'in_progress')
                                       and ref['asset_id'] not in stale for ref in reference_images)
                if pending_only and (not frame['current'] or (not feedback_pending and frame['status'] not in
                                     ('changes_requested', 'in_progress'))):
                    continue
                result.append({**frame, 'scene_id': segment.data.get('scene_id'),
                               'segment_no': segment.data.get('no'), 'changed_references': stale,
                               'reference_images': reference_images})
        return result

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
        data = {**row.data, 'prompt': text, 'keyframe_updated': False}
        if 'used_documents' in payload:
            project = self._project_of(db, row)
            segment = self._row(db, row.parent, 'drama_segment')
            declared = payload['used_documents']
            data['used_documents'] = validate_used_documents(db, declared, project.id, segment.parent)
            data['used_document_notes'] = clean_reference_notes(declared, data['used_documents'])
            data['used_asset_states'] = declared_asset_states(db, declared, data['used_documents'], segment.parent)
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

    @staticmethod
    def check_unreviewed_image_references(data):
        """普通入口的多张参考图必须在提示词中逐图声明已核对的用途。"""
        refs = data.get('references') or []
        if not refs or data.get('gen_mode') == 'text_to_image':
            return
        prompt = str(data.get('gen_prompt') or '')
        declared = re.findall(r'(?m)^[ \t]*图[ \t]*([0-9]+)[ \t]*[:：][ \t]*([^\r\n]+)', prompt)
        expected = [(str(pos), str(ref.get('purpose') or '').strip()) for pos, ref in enumerate(refs, 1)]
        numbers_in_prompt = re.findall(r'(?i)(?:图|<image|<picture)[ \t]*([0-9]+)', prompt)
        valid_numbers = {pos for pos, _ in expected}
        if (any(number not in valid_numbers for number in numbers_in_prompt)
                or len(refs) > 1 and [(n, purpose.strip()) for n, purpose in declared] != expected):
            preview = '；'.join(f'图{n}：{purpose}' for n, purpose in expected)
            raise DramaError('IMAGE_REFERENCE_BINDING_MISMATCH',
                             f'请核对生成提示词中的图号、素材和用途，并按实际参考顺序逐行声明：{preview}',
                             409, field='gen_prompt', extra={'reference_slots': [
                                 {'number': int(n), 'purpose': purpose,
                                  'asset_id': ref.get('asset_id'), 'request_id': ref.get('request_id')}
                                 for (n, purpose), ref in zip(expected, refs)]})

    def create_asset_request(self, db, segment_id, payload, *, verified_image_delivery=False):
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
                if one.get('scene_id') is None:
                    one['scene_id'] = payload.get('scene_id')
                merged.append(one)
            return {'requests': [self._create_asset_request_one(db, one.get('segment_id'),
                                                               one, batch_nos,
                                                               verified_image_delivery=verified_image_delivery)
                                 for one in merged]}
        return self._create_asset_request_one(db, segment_id, payload,
                                              verified_image_delivery=verified_image_delivery)

    @staticmethod
    def _image_references(values, main_image, mode):
        if not isinstance(values, list) or (values and (main_image or mode == 'text_to_image')):
            raise DramaError('INVALID_ARGUMENT', '参考图列表用于图生图或参考生图，不能同时填写旧主参考')
        result = []
        for item in values:
            if not isinstance(item, dict):
                raise DramaError('INVALID_ARGUMENT', '每项参考图须填写素材编号或生图需求编号及用途')
            asset_id, request_id = item.get('asset_id'), item.get('request_id')
            if bool(asset_id) == bool(request_id):
                raise DramaError('INVALID_ARGUMENT', '每项参考图须且只须填一个编号')
            field, value = ('asset_id', asset_id) if asset_id else ('request_id', request_id)
            if 'repaint_base' in item and type(item['repaint_base']) is not bool:
                raise DramaError('INVALID_ARGUMENT', '是否作为重绘底图须填写 true 或 false',
                                 field='references.repaint_base')
            result.append({field: _text(value, field, required=True),
                           'purpose': _text(item.get('purpose'), 'purpose', required=True),
                           'white_model_capture_id': _text(item.get('white_model_capture_id'),
                                                           'white_model_capture_id'),
                           **({'repaint_base': item['repaint_base']} if 'repaint_base' in item else {})})
        return result

    def _create_asset_request_one(self, db, segment_id, payload, batch_nos=None, *, verified_image_delivery=False):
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
        scene_id = _text(payload.get('scene_id'), 'scene_id')
        if scene_id:
            scene = self._row(db, scene_id, 'drama_scene')
            scene_project = self._project_of(db, scene)
            if (scene.status == 'deleted' or scene_project is None
                    or scene_project.id != project.id
                    or (episode_id and scene.parent != episode_id)):
                raise DramaError('SCOPE_MISMATCH', '场不属于素材需求所在项目或集')
            episode_id = scene.parent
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
        destination = {key: _text(payload.get(key), key)
                       for key in ('profile_id', 'state_id', 'asset_purpose') if key in payload}
        self.asset_state_destination(db, project.id, destination)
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
        references = self._image_references(payload.get('references', []), main_image, gen_mode)
        if not verified_image_delivery:
            self.check_unreviewed_image_references({'gen_prompt': gen_prompt, 'references': references})
        asset = self.db.add(db, 'drama_asset', asset_data, 'pending', parent=project.id)
        row = self.db.add(db, 'drama_asset_request', {
            'project_id': project.id,
            'episode_id': episode_id,
            'scene_id': scene_id,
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
            'references': references,
            'image_workflow_id': _text(payload.get('image_workflow_id'), 'image_workflow_id'),
            'document_id': _text(payload.get('document_id'), 'document_id'),
            'white_model_capture_id': _text(payload.get('white_model_capture_id'), 'white_model_capture_id'),
            'shot': _text(payload.get('shot'), 'shot'),
            'frame': payload.get('frame', 1 if payload.get('shot') else None),
            'image_width': payload.get('image_width'), 'image_height': payload.get('image_height'),
            'asset_id': asset.id,
            **destination,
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

    def update_asset_request(self, db, request_id, payload, *, verified_image_delivery=False):
        row = self._asset_request(db, request_id)
        self._check_version(row, payload)
        data = {**row.data}
        asset_fields = ('type', 'name', 'cat1', 'owner', 'desc', 'gen_prompt',
                        'gen_mode', 'negative_prompt', 'source_prompt')
        structural = asset_fields + ('slot', 'image_no', 'depends_on', 'main_image',
                                     'references', 'image_workflow_id', 'document_id', 'white_model_capture_id',
                                     'shot', 'frame', 'image_width', 'image_height',
                                     'profile_id', 'state_id', 'asset_purpose')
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
        if {'profile_id', 'state_id', 'asset_purpose'} & payload.keys():
            for key in ('profile_id', 'state_id', 'asset_purpose'):
                if key in payload:
                    data[key] = _text(payload[key], key)
            self.asset_state_destination(db, data['project_id'], data)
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
        if data.get('references') or 'references' in payload:
            data['references'] = self._image_references(data.get('references', []),
                                                        data.get('main_image'), data.get('gen_mode'))
        refs_changed = ((data.get('references') or []) != (row.data.get('references') or [])
                        or (data.get('main_image') or '') != (row.data.get('main_image') or ''))
        if not verified_image_delivery and (refs_changed or 'gen_prompt' in payload):
            if refs_changed and 'gen_prompt' not in payload:
                raise DramaError('IMAGE_REFERENCE_BINDING_MISMATCH',
                                 '参考图已变更，请同时提交已重新核对图号和用途的生成提示词',
                                 409, field='gen_prompt')
            self.check_unreviewed_image_references(data)
            # 普通入口改动已登记内容不得引用旧稿的正式比较结果。
            data.pop('image_delivery', None)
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
        reference_changed = data.get('pipeline_preflight') and any(
            data.get(key) != row.data.get(key) for key in ('references', 'main_image', 'depends_on'))
        self.db.change(row, data, status=payload.get('status'))
        if reference_changed:
            from .pipeline_images import mark_route_pending
            mark_route_pending(self, db, row, {'原因': '生图需求更换参考图'})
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

    def _effective_fields(self, db, row, source, asset_id, *, job_id=''):
        """返回带默认生效记录的需求数据；原图、原状态和生效历史都保留。"""
        asset = db.get(Entity, asset_id) if asset_id else None
        asset_data = asset.data if asset is not None else {}
        record = effective_record(
            source, asset_id=asset_id or '',
            media_key=asset_data.get('media_key') or '',
            version=(asset.version if asset is not None else None),
            job_id=job_id or '')
        history = [item for item in row.data.get('effective_history') or []
                   if isinstance(item, dict)]
        history.append(record)
        return {**row.data, 'effective': record, 'effective_at': record['at'],
                'effective_source': source, 'effective_history': history[-20:]}

    @staticmethod
    def _request_matches_image_record(row, record):
        """需求当前图片是否就是打回记录指向的那张图（生效图/实际图/候选图任一精确匹配）。"""
        data = row.data or {}
        record_asset = record.get('asset_id') or ''
        record_key = record.get('media_key') or ''
        image_sources = [data.get('effective'), data.get('actual'), data.get('reuse_source')]
        asset_ids = {data.get('resolved_asset_id') or '', data.get('candidate_asset_id') or ''}
        media_keys = {data.get('candidate_media_key') or ''}
        for source in image_sources:
            if isinstance(source, dict):
                asset_ids.add(source.get('asset_id') or '')
                media_keys.add(source.get('media_key') or '')
        if record_key and record_key in media_keys:
            return True
        return bool(record_asset and record_asset in asset_ids)

    def _record_rejection(self, db, segment, shot, frame, record):
        """用户打回某张图时，把原因、操作人和时间登记到对应图片需求；原图保留。

        同镜有多张图片需求时，只登记到本次打回明确对应的那一张：优先随行的需求编号，
        其次图位，再按打回图片与需求当前图片的精确匹配；仍无法唯一确定时不挂到首张或全部。
        """
        candidates = []
        for row in self.db.list(db, 'drama_asset_request'):
            if row.status in ('deleted', 'ignored'):
                continue
            data = row.data
            if (data.get('episode_id') != segment.parent
                    and segment.id not in (data.get('segment_ids') or [])):
                continue
            if (data.get('shot') or '') != (shot or ''):
                continue
            if (data.get('frame') if data.get('frame') is not None else 1) != (frame or 1):
                continue
            candidates.append(row)
        if not candidates:
            return
        wanted_request = record.get('request_id') or ''
        wanted_image_no = record.get('image_no') or ''
        selected = candidates
        if wanted_request:
            selected = [row for row in candidates if row.id == wanted_request]
        elif wanted_image_no:
            selected = [row for row in candidates
                        if (row.data.get('image_no') or '') == wanted_image_no]
        elif len(candidates) > 1:
            exact = [row for row in candidates
                     if self._request_matches_image_record(row, record)]
            selected = exact if len(exact) == 1 else []
        for row in selected:
            data = row.data
            rejections = [item for item in data.get('rejection') or []
                          if isinstance(item, dict)]
            rejections.append(record)
            self.db.change(row, {**data, 'rejection': rejections[-20:],
                                 'rework_status': '待返修',
                                 'rejected_at': record['at'],
                                 'rejected_by': record['operator']})

    def _mark_published_requests(self, db, segment, shot, frame, image):
        """关键帧发布成功即视为对应图片需求生效：只补生效记录，不改原状态与历史。"""
        for row in self.db.list(db, 'drama_asset_request'):
            if row.status in ('deleted', 'ignored'):
                continue
            data = row.data
            if (data.get('episode_id') != segment.parent
                    and segment.id not in (data.get('segment_ids') or [])):
                continue
            if (data.get('shot') or '') != (shot or ''):
                continue
            if (data.get('frame') if data.get('frame') is not None else 1) != frame:
                continue
            fields = self._effective_fields(db, row, 'published', image['asset_id'])
            self.db.change(row, fields)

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
        data = self._effective_fields(db, row, 'uploaded', asset_id)
        data['asset_id'] = asset_id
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

    def _finish_asset_request(self, db, row, asset_id, *, source='uploaded'):
        applied = self._apply_request_slots(db, row, asset_id)
        if row.data.get('profile_id'):
            self.attach_profile_asset(db, row.data, self._row(db, asset_id, 'drama_asset'))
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
        data = self._effective_fields(db, row, source, asset_id,
                                      job_id=row.data.get('generation_job_id') or '')
        data.update({'asset_id': asset_id, 'applied_prompts': applied,
                     'resolved_at': now_iso()})
        self.db.change(row, data, status='applied' if applied else 'resolved')
        return {'request': dump(row), 'applied': applied, 'asset_id': asset_id,
                'effective': data['effective']}

    def apply_asset_request(self, db, request_id, payload):
        row = self._asset_request(db, request_id)
        self._check_version(row, payload)
        if row.status not in ('uploaded', 'applied'):
            raise DramaError('REQUEST_STATE_INVALID', '素材还没有上传，不能应用')
        asset_id = row.data.get('asset_id')
        if not asset_id:
            raise DramaError('REQUEST_STATE_INVALID', '需求没有绑定素材')
        # 应用动作保留兼容；上传或绑定成功时已经写过默认生效记录，这里只补一次。
        return self._finish_asset_request(
            db, row, asset_id,
            source='reused' if row.data.get('pipeline_reused') else 'uploaded')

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
        return self._finish_asset_request(db, row, asset.id, source='uploaded')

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
        return self._finish_asset_request(db, row, chosen, source='reused')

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

    def save_asset_profile(self, db, project_id, payload):
        self._require_project(db, project_id)
        profile_id = _text(payload.get('profile_id'), 'profile_id')
        row = self._row(db, profile_id, ASSET_PROFILE_KIND) if profile_id else None
        if row and (row.parent != project_id or row.status == 'deleted'):
            raise DramaError('SCOPE_MISMATCH', '资产档案不属于当前项目或已删除')
        if row:
            self._check_version(row, payload)
        data = dict(row.data) if row else {'states': {}, 'abstract': False}
        for field in ('name', 'type', 'description'):
            if field in payload or not row:
                data[field] = _text(payload.get(field), field, required=True)
        for field in ('aliases', 'scene_ids'):
            if field not in payload:
                continue
            values = payload[field]
            if not isinstance(values, list) or any(not isinstance(item, str) or not item.strip()
                                                   for item in values):
                raise DramaError('INVALID_ARGUMENT', '请填写有效的别名或场次列表', field=field)
            data[field] = list(dict.fromkeys(item.strip() for item in values))
        for scene_id in data.get('scene_ids') or []:
            scene = self._row(db, scene_id, 'drama_scene')
            project = self._project_of(db, scene)
            if scene.status == 'deleted' or project is None or project.id != project_id:
                raise DramaError('SCOPE_MISMATCH', '场次不属于当前项目或已删除')
        abstract = payload.get('abstract', data['abstract'] or data['type'] == '概念资产')
        if type(abstract) is not bool or (data['type'] == '概念资产' and not abstract):
            raise DramaError('INVALID_ARGUMENT', 'abstract 须为布尔值', field='abstract')
        if abstract and any(state.get('images') or state.get('white_models') or state.get('audio')
                            for state in data['states'].values()):
            raise DramaError('INVALID_ARGUMENT', '概念资产只能保留文字状态和关联')
        data['abstract'] = abstract
        enabled = payload.get('enabled', not row or row.status == 'active')
        if type(enabled) is not bool:
            raise DramaError('INVALID_ARGUMENT', 'enabled 须为布尔值', field='enabled')
        status = 'active' if enabled else 'disabled'
        if row:
            self.db.change(row, data, status=status)
        else:
            row = self.db.add(db, ASSET_PROFILE_KIND, data, status, parent=project_id)
        return dump(row)

    def save_asset_state(self, db, project_id, payload):
        profile_id = _text(payload.get('profile_id'), 'profile_id', required=True)
        row = validate_asset_profile(db.scalar(select(Entity).where(Entity.id == profile_id).with_for_update()), project_id)
        self._check_version(row, payload)
        episode_id = _text(payload.get('episode_id'), 'episode_id')
        if episode_id:
            episode = self._row(db, episode_id, 'drama_episode')
            if episode.parent != project_id or episode.status == 'deleted':
                raise DramaError('SCOPE_MISMATCH', '状态所属集不属于当前项目或已删除')
        states = dict(row.data.get('states') or {})
        state = dict(states.get(episode_id) or {'id': uid(), 'episode_id': episode_id})
        prior_images = {(ref['asset_id'], ref['media_key']) for ref in state.get('images', [])}
        prior_models = state.get('white_models', [])
        if 'description' in payload or 'description' not in state:
            state['description'] = _text(payload.get('description'), 'description', required=True)
        for field, prefix in (('images', 'image/'), ('audio', 'audio/')):
            if field not in payload:
                continue
            refs = payload[field]
            if not isinstance(refs, list) or any(not isinstance(item, dict) for item in refs):
                raise DramaError('INVALID_ARGUMENT', '状态附件须逐项填写素材编号与用途', field=field)
            current = []
            for ref in refs:
                asset = self._row(db, _text(ref.get('asset_id'), 'asset_id', required=True), 'drama_asset')
                if (asset.parent != project_id or asset.status != 'active' or not asset.data.get('media_key')
                        or not str(asset.data.get('mime') or '').startswith(prefix)):
                    raise DramaError('INVALID_ARGUMENT', '状态附件须使用本项目中可用的对应类型素材', field=field)
                entry = {'asset_id': asset.id, 'media_key': asset.data['media_key'],
                         'purpose': _text(ref.get('purpose'), 'purpose', required=True)}
                if field == 'audio':
                    entry.update({key: _text(ref[key], key) for key in ('tone', 'occasion') if key in ref})
                current.append(entry)
            state[field] = current
        if 'white_models' in payload:
            refs = payload['white_models']
            if not isinstance(refs, list) or any(not isinstance(item, dict) for item in refs):
                raise DramaError('INVALID_ARGUMENT', '白模关联须填写场次与白模版本编号')
            models = []
            for ref in refs:
                library = self.white_model_library(db, ref.get('scene_id'), project_id)
                model = next((item for item in library['models'] if item['id'] == ref.get('model_id')), None)
                if model is None:
                    raise DramaError('NOT_FOUND', '白模版本未登记', 404)
                models.append({'scene_id': ref['scene_id'], 'model_id': model['id'],
                               'model_version': model['model_version']})
            state['white_models'] = models
        if row.data.get('abstract') and any(state.get(key) for key in ('images', 'audio', 'white_models')):
            raise DramaError('INVALID_ARGUMENT', '概念资产不能绑定图片、原声或白模')
        states[episode_id] = state
        self.db.change(row, {**row.data, 'states': states})
        if 'images' in payload:
            from .pipeline_images import flag_image_routes
            for ref in state['images']:
                if (ref['asset_id'], ref['media_key']) not in prior_images:
                    flag_image_routes(self, db, project_id, db.get(Entity, ref['asset_id']),
                                      destination={'profile_id': row.id, 'state_id': state['id']})
        if 'white_models' in payload and state['white_models'] != prior_models:
            from .pipeline_images import flag_camera_routes
            flag_camera_routes(self, db, project_id, {'profile_id': row.id, 'state_id': state['id']}, '场地白模已更新')
        return {**state, 'profile_id': row.id, 'profile_version': row.version}

    @staticmethod
    def asset_state_destination(db, project_id, data, *, lock=False):
        profile_id, state_id = data.get('profile_id'), data.get('state_id')
        if not profile_id and not state_id and not data.get('asset_purpose'):
            return None, None
        if not profile_id or not state_id or not data.get('asset_purpose'):
            raise DramaError('INVALID_ARGUMENT', '存入资产档案须填写状态编号与素材用途', field='state_id')
        row = (db.scalar(select(Entity).where(Entity.id == profile_id).with_for_update().execution_options(populate_existing=True))
               if lock else db.get(Entity, profile_id))
        profile = validate_asset_profile(row, project_id)
        state = next((item for item in asset_profile_states(db, profile) if item['id'] == state_id), None)
        if profile.data.get('abstract') or state is None:
            raise DramaError('INVALID_ARGUMENT', '素材须挂到实体档案内的有效状态', field='state_id')
        return profile, state

    def attach_profile_asset(self, db, data, asset, *, exclude=None):
        profile, state = self.asset_state_destination(db, data['project_id'], data, lock=True)
        if profile is None:
            return
        mime = str(asset.data.get('mime') or '')
        field = 'images' if mime.startswith('image/') else 'audio' if mime.startswith('audio/') else ''
        if asset.parent != profile.parent or not field or not asset.data.get('media_key'):
            raise DramaError('INVALID_ARGUMENT', '档案附件须使用同项目的图片或音频文件')
        states = dict(profile.data['states'])
        episode_id = state['episode_id']
        stored = states[episode_id]
        attachment = {'asset_id': asset.id, 'media_key': asset.data['media_key'], 'purpose': data['asset_purpose']}
        previous = next((item for item in stored.get(field, []) if item['asset_id'] == asset.id
                         and item['purpose'] == attachment['purpose']), {})
        for key in ('tone', 'occasion'):
            if key in previous:
                attachment[key] = previous[key]
        refs = [item for item in stored.get(field) or []
                if (item['asset_id'], item['purpose']) != (asset.id, attachment['purpose'])]
        states[episode_id] = {**stored, field: [*refs, attachment]}
        self.db.change(profile, {**profile.data, 'states': states})
        if field == 'images' and attachment not in (stored.get(field) or []):
            from .pipeline_images import flag_image_routes
            flag_image_routes(self, db, profile.parent, asset, destination=data, exclude=exclude)

    def save_asset_relation(self, db, project_id, payload):
        start = validate_asset_profile(db.get(Entity, _text(payload.get('from_id'), 'from_id',
                                                            required=True)), project_id)
        end = validate_asset_profile(db.get(Entity, _text(payload.get('to_id'), 'to_id',
                                                          required=True)), project_id)
        if start.id == end.id:
            raise DramaError('INVALID_ARGUMENT', '关联须连接两个不同的资产档案')
        label = _text(payload.get('label'), 'label', required=True)
        description = _text(payload.get('description'), 'description', required=True)
        kind = 'drama_asset_relation'
        relation = next((item for item in self.db.list(db, kind, project_id)
                         if (item.data['from_id'], item.data['to_id'], item.data['label'])
                         == (start.id, end.id, label)), None)
        data = {'from_id': start.id, 'to_id': end.id, 'label': label, 'description': description}
        if relation:
            self.db.change(relation, data, status='active')
        else:
            relation = self.db.add(db, kind, data, 'active', parent=project_id)
        return dump(relation)

    def asset_profile_detail(self, db, row, episode=None):
        states = asset_profile_states(db, row)
        relations = []
        for relation in alive(self.db.list(db, 'drama_asset_relation', row.parent)):
            link = relation.data
            if row.id not in (link['from_id'], link['to_id']):
                continue
            target_id = link['to_id'] if link['from_id'] == row.id else link['from_id']
            other = db.get(Entity, target_id)
            if other and other.kind == ASSET_PROFILE_KIND and other.parent == row.parent and other.status == 'active':
                relations.append({**dump(relation), 'other_name': other.data['name']})
        prior = [item for item in states if item['episode_no'] is None
                 or (episode is not None and item['episode_no'] < episode.data['no'])]
        visible = [item for item in states if episode is None or item['episode_no'] is None
                   or item['episode_no'] <= episode.data['no']]
        return {**dump(row), 'states': visible, 'relations': relations,
                'adopted_state': prior[-1] if prior else None}

    # -------------------------------------------------------- 项目知识中心
    def register_knowledge_skill(self, db, body):
        # 只在首次安装时登记，含停用及删除记录在内的同名稿件均由管理员维护。
        for row in self.db.list(db, 'drama_knowledge_item'):
            if row.data.get('skill_id') == 'project-knowledge' or row.data.get('title') == '知识中心使用':
                return
        self.create_knowledge(db, {'kind': 'rule', 'type': 'skill', 'skill_id': 'project-knowledge',
                                   'title': '知识中心使用', 'body': body, 'skill_status': 'enabled',
                                   'stage_scope': [], 'keywords': ['知识中心', '资源', '素材', '状态']})

    def kb_ensure(self, db, project_id):
        """取本项目知识库；没有时自动建一个，不增加额外操作。"""
        self._require_project(db, project_id)
        for row in self.db.list(db, KB_KIND, project_id):
            if row.status != 'deleted':
                return row
        db.get(Entity, project_id, with_for_update=True)
        existing = db.scalar(select(Entity).where(Entity.kind == KB_KIND, Entity.parent == project_id,
                                                  Entity.status != 'deleted').with_for_update())
        return existing or self.db.add(db, KB_KIND, {'name': '项目知识库'}, 'active', parent=project_id)

    def _kb_fields(self, db, category_id):
        rows = [row for row in self.db.list(db, KB_FIELD_KIND, category_id)
                if row.status != 'deleted']
        return sorted(rows, key=lambda row: (row.data.get('order') or 0, row.created, row.id))

    def _kb_episodes(self, db, project_id):
        rows = [row for row in self.db.list(db, 'drama_episode', project_id)
                if row.status != 'deleted']
        return sorted(rows, key=lambda row: (row.data.get('no') or 0, row.created, row.id))

    def kb_catalog(self, db, project_id):
        """项目资源首屏只读索引。文档、角色仍由原入口供给，按真实编号合并。"""
        self._require_project(db, project_id)
        kb = next((row for row in self.db.list(db, KB_KIND, project_id) if row.status != 'deleted'), None)
        result = self.kb_directory(db, project_id) if kb else {
            'kb': {'name': '项目知识库'}, 'categories': [], 'related_project_ids': []}
        categories = {c['id']: c for c in result['categories']}
        rows = self.db.list(db, KB_RESOURCE_KIND, kb.id) if kb else []
        imported = {r.data['legacy_profile_id'] for r in rows if r.data.get('legacy_profile_id')}
        counts = {}
        for link in self.db.list(db, KB_RELATION_KIND, kb.id) if kb else []:
            if link.status != 'deleted':
                for endpoint in ('from_id', 'to_id'):
                    key = link.data[endpoint]
                    counts[key] = counts.get(key, 0) + 1
        assets = {row.id: row for row in self.db.list(db, 'drama_asset', project_id)
                  if row.status == 'active'}
        catalog = []
        for row in rows:
            data = row.data
            category = categories.get(data['category_id'])
            if not category or row.status == 'deleted':
                continue
            fields = {field['code'] for field in category['fields']}
            materials = sum(1 for code, entry in data.get('values', {}).items()
                            if code in fields and isinstance(entry.get('value'), dict)
                            and entry['value'].get('asset_id'))
            media = []
            for field in category['fields']:
                if field['type'] not in KB_MEDIA_FIELD_TYPES:
                    continue
                entry = (data.get('values') or {}).get(field['code']) or {}
                value = entry.get('value')
                if entry.get('state') != 'filled' or not isinstance(value, dict):
                    continue
                asset = assets.get(value.get('asset_id'))
                if not asset or not asset.data.get('media_key'):
                    continue
                mime = asset.data.get('mime') or ''
                kind = ('image' if mime.startswith('image/') else
                        'audio' if mime.startswith('audio/') else
                        'video' if mime.startswith('video/') else
                        field['type'] if field['type'] in ('model', 'file') else 'file')
                media.append({'asset_id': asset.id,
                              'name': asset.data.get('name') or field['name'],
                              'mime': mime, 'type': kind, 'field': field['code'],
                              'field_name': field['name'],
                              'purpose': value.get('purpose') or ''})
            summary = data.get('summary') or ''
            if not summary:
                for field in category['fields']:
                    value = data.get('values', {}).get(field['code'], {}).get('value')
                    if field['type'] == 'text' and isinstance(value, str) and value:
                        summary = value
                        break
            catalog.append({'id': row.id, 'category_name': category['name'], 'category_id': category['id'],
                            'name': data['name'], 'summary': summary[:160],
                            'aliases': data.get('aliases', []), 'doc_id': data.get('doc_id'),
                            'project_role_id': data.get('project_role_id'),
                            'relation_count': counts.get(row.id, 0) + bool(data.get('pair_id')),
                            'materials': materials, 'media': media})
        for profile in self.db.list(db, ASSET_PROFILE_KIND, project_id):
            if profile.status != 'active' or profile.id in imported:
                continue
            catalog.append({'id': 'profile:' + profile.id, 'profile_id': profile.id,
                            'category_name': profile.data.get('type') or '资产档案',
                            'name': profile.data.get('name'), 'aliases': profile.data.get('aliases') or [],
                            'summary': profile.data.get('description') or ''})
        return {**result, 'catalog': catalog}

    def kb_profile(self, db, project_id, profile_id):
        """未导入档案按需读原状态与既有一层关系，浏览不会发起迁移。"""
        self._require_project(db, project_id)
        profile = validate_asset_profile(db.get(Entity, profile_id), project_id)
        detail = self.asset_profile_detail(db, profile)
        for link in detail['relations']:
            outgoing = link['from_id'] == profile.id
            link.update(direction='out' if outgoing else 'in',
                        other_id='profile:' + link['to_id' if outgoing else 'from_id'])
        return {**detail, 'id': 'profile:' + profile.id, 'profile_id': profile.id,
                'category': {'name': detail['type']}, 'fields': [], 'nodes': [], 'missing': []}

    def kb_directory(self, db, project_id):
        """知识库目录：知识库、分类、字段定义和各分类资源数量。"""
        kb = self.kb_ensure(db, project_id)
        categories = []
        counts = {}
        for row in self.db.list(db, KB_RESOURCE_KIND, kb.id):
            if row.status != 'deleted':
                key = row.data.get('category_id')
                counts[key] = counts.get(key, 0) + 1
        for category in sorted(
                [row for row in self.db.list(db, KB_CATEGORY_KIND, kb.id)
                 if row.status != 'deleted'],
                key=lambda row: (row.data.get('order') or 0, row.created, row.id)):
            fields = self._kb_fields(db, category.id)
            count = counts.get(category.id, 0)
            categories.append({**dump(category), 'type_label': '资源分类',
                               'fields': [dump(field) for field in fields],
                               'resource_count': count})
        related = []
        if kb.data.get('work'):
            for other in self.db.list(db, KB_KIND):
                if (other.parent != project_id and other.status != 'deleted'
                        and other.data.get('work') == kb.data['work']):
                    parent = db.get(Entity, other.parent)
                    if parent and parent.status != 'deleted':
                        related.append(other.parent)
        return {'kb': dump(kb), 'categories': categories, 'related_project_ids': related}

    @kb_operation
    def kb_configure(self, db, project_id, payload):
        kb = self.kb_ensure(db, project_id)
        self._check_version(kb, payload)
        data = dict(kb.data)
        for key in ('name', 'work', 'language'):
            if key in payload:
                data[key] = _text(payload[key], key, required=key == 'name')
        if data.get('language') not in (None, '', '中文', '英文'):
            raise DramaError('INVALID_ARGUMENT', '请选择中文或英文')
        if any(data.get(k) != kb.data.get(k) for k in ('work', 'language')) and any(
                r.data.get('pair_id') for r in self.db.list(db, KB_RESOURCE_KIND, kb.id)):
            raise DramaError('CONFLICT', '请先解除已有的中英文对应', 409)
        self.db.change(kb, data)
        if payload.get('examples') is True:
            codes = {r.data['code'] for r in self.db.list(db, KB_CATEGORY_KIND, kb.id)}
            for code, name in (('person', '人物'), ('place', '场地'), ('prop', '道具'), ('org', '组织'), ('doc', '项目文档')):
                if code in codes:
                    continue
                cat = self.save_kb_category(db, project_id, {'code': code, 'name': name, 'doc_link': code == 'doc'})
                self.save_kb_field(db, project_id, {'category_id': cat['id'], 'type': 'text', 'code': 'intro', 'name': '介绍'})
        return self.kb_directory(db, project_id)

    @kb_operation
    def kb_pair(self, db, project_id, payload):
        """两边分别保存对方的入口。先按固定顺序锁定，避免并发建立一对多。"""
        other_project = _text(payload.get('other_project_id'), 'other_project_id', required=True)
        keys = [_text(payload.get(x), x, required=True) for x in ('resource_id', 'other_id')]
        if project_id == other_project or keys[0] == keys[1]:
            raise DramaError('INVALID_ARGUMENT', '请选择另一语言项目')
        for pid in sorted([project_id, other_project]):
            self._require_project(db, pid)
        rows = {k: db.get(Entity, k, with_for_update=True) for k in sorted(keys)}
        left = validate_kb_resource(db, rows[keys[0]], project_id)
        right = validate_kb_resource(db, rows[keys[1]], other_project)
        self._check_version(left, payload)
        a, b = (db.get(Entity, r.parent) for r in (left, right))
        if not a.data.get('work') or a.data['work'] != b.data.get('work') or {
                a.data.get('language'), b.data.get('language')} != {'中文', '英文'}:
            raise DramaError('SCOPE_MISMATCH', '请先为两个项目设置同一作品和不同语言')
        for row, target in ((left, right), (right, left)):
            if row.data.get('pair_id') not in (None, '', target.id):
                raise DramaError('CONFLICT', '已有其他对应资源，请先解除对应', 409)
            self.db.change(row, {**row.data, 'pair_id': None if payload.get('unlink') is True else target.id})
        return self.kb_resource_detail(db, project_id, left.id)

    def _kb_production_refs(self, db, project_id, resource, affected):
        ids = {resource.id, resource.data.get('legacy_profile_id'), resource.data.get('doc_id')}
        ids.discard(None)
        states = {x['state_id'] for x in affected}
        for state in self.db.list(db, KB_STATE_KIND, resource.id):
            if state.id in states and state.data.get('legacy_state'):
                states.add(state.data['legacy_state']['id'])
        refs = []
        for kind in ('drama_document', 'drama_prompt'):
            for row in self.db.list(db, kind):
                if row.status == 'deleted':
                    continue
                used = row.data.get('used_asset_states') or {}
                documents = set(row.data.get('used_documents') or [])
                if not any((key in used and (not affected or states.intersection(used[key])))
                           or (key in documents and key not in used) for key in ids):
                    continue
                project = self._project_of(db, row)
                if project and project.id == project_id:
                    refs.append({'id': row.id, 'title': row.data.get('title') or row.id,
                                 'revision': row.data.get('revision')})
        return refs

    def _kb_referrers(self, db, kb_id, ids):
        refs = []
        for r in self.db.list(db, KB_RESOURCE_KIND, kb_id):
            if r.status == 'deleted' or r.id in ids:
                continue
            for value in self._kb_visible(self._kb_fields(db, r.data['category_id']), r.data['values']).values():
                link = value.get('value')
                if isinstance(link, dict) and link.get('resource_id') in ids:
                    refs.append({'id': r.id, 'name': r.data['name']})
                    break
        return refs

    @kb_operation
    def save_kb_category(self, db, project_id, payload):
        """新建或修改分类：编号稳定、创建后不可改；改名不影响原值和引用。"""
        kb = self.kb_ensure(db, project_id)
        category_id = _text(payload.get('category_id'), 'category_id')
        row = self._row(db, category_id, KB_CATEGORY_KIND) if category_id else None
        if row:
            validate_kb_category(db, row, project_id)
            self._check_version(row, payload)
        data = dict(row.data) if row else {'order': 0, 'media': True, 'doc_link': False}
        code = _kb_code(payload.get('code'), 'code', required=not row)
        if code:
            if row and code != row.data.get('code'):
                raise DramaError('INVALID_ARGUMENT', '分类编号创建后不可改', field='code')
            clash = next((item for item in self.db.list(db, KB_CATEGORY_KIND, kb.id)
                          if item.status != 'deleted' and item.data.get('code') == code
                          and (row is None or item.id != row.id)), None)
            if clash:
                raise DramaError('INVALID_ARGUMENT', '分类编号已存在', field='code')
            data['code'] = code
        if 'name' in payload or not row:
            data['name'] = _text(payload.get('name'), 'name', required=True)
        if 'order' in payload:
            order = payload.get('order') or 0
            if not isinstance(order, int) or isinstance(order, bool):
                raise DramaError('INVALID_ARGUMENT', '排序须为整数', field='order')
            data['order'] = order
        if 'media' in payload:
            media = payload.get('media')
            if type(media) is not bool:
                raise DramaError('INVALID_ARGUMENT', '素材字段开关须为布尔值', field='media')
            if not media and row and any(field.data.get('type') in KB_MEDIA_FIELD_TYPES
                                            for field in self._kb_fields(db, row.id)):
                raise DramaError('INVALID_ARGUMENT', '分类下已有素材类字段，先调整字段再关闭',
                                 field='media')
            data['media'] = media
        if 'doc_link' in payload:
            doc_link = payload.get('doc_link')
            if type(doc_link) is not bool:
                raise DramaError('INVALID_ARGUMENT', '文档关联开关须为布尔值', field='doc_link')
            data['doc_link'] = doc_link
        if row:
            self.db.change(row, data)
        else:
            data.setdefault('code', 'cat-%s' % uid()[:8])
            row = self.db.add(db, KB_CATEGORY_KIND, data, 'active', parent=kb.id)
        return dump(row)

    def kb_delete_preview(self, db, project_id, payload):
        """删除前预览影响范围：关联的资源、状态、关系计数。"""
        kind = _text(payload.get('kind'), 'kind', required=True)
        target_id = _text(payload.get('id'), 'id', required=True)
        kb = self.kb_ensure(db, project_id)
        if kind == 'category':
            row = validate_kb_category(db, db.get(Entity, target_id), project_id)
            resources = [item for item in self.db.list(db, KB_RESOURCE_KIND, kb.id)
                         if item.status != 'deleted' and item.data.get('category_id') == row.id]
            resource_ids = {item.id for item in resources}
            states = [item for item in (self.db.list(db, KB_STATE_KIND, rid) for rid in resource_ids)
                      for item in item if item.status != 'deleted'] if resource_ids else []
            relations = [item for item in self.db.list(db, KB_RELATION_KIND, kb.id)
                         if item.status != 'deleted'
                         and (item.data.get('from_id') in resource_ids
                              or item.data.get('to_id') in resource_ids)]
            return {'kind': kind, 'id': row.id, 'resources': len(resources),
                    'references': self._kb_referrers(db, kb.id, resource_ids),
                    'production_refs': [v for r in resources for v in self._kb_production_refs(db, project_id, r, [])],
                    'states': len(states), 'relations': len(relations) + sum(bool(r.data.get('pair_id')) for r in resources)}
        if kind == 'field':
            row = validate_kb_field(db, db.get(Entity, target_id), project_id)
            code = row.data.get('code')
            resources = [item for item in self.db.list(db, KB_RESOURCE_KIND, kb.id)
                         if item.status != 'deleted'
                         and item.data['category_id'] == row.parent
                         and (item.data.get('values') or {}).get(code, {}).get('state') in ('filled', 'unspecified')]
            states = []
            for res in self.db.list(db, KB_RESOURCE_KIND, kb.id):
                if res.status == 'deleted' or res.data.get('category_id') != row.parent:
                    continue
                for state in self.db.list(db, KB_STATE_KIND, res.id):
                    if state.status != 'deleted' and (state.data.get('values') or {}).get(
                            code, {}).get('state') in ('filled', 'unspecified'):
                        states.append(state)
            return {'kind': kind, 'id': row.id, 'resources': len(resources),
                    'states': len(states), 'relations': 0}
        if kind == 'resource':
            row = validate_kb_resource(db, db.get(Entity, target_id), project_id)
            states = [item for item in self.db.list(db, KB_STATE_KIND, row.id)
                      if item.status != 'deleted']
            relations = [item for item in self.db.list(db, KB_RELATION_KIND, kb.id)
                         if item.status != 'deleted'
                         and (item.data.get('from_id') == row.id or item.data.get('to_id') == row.id)]
            return {'kind': kind, 'id': row.id, 'resources': 1,
                    'references': self._kb_referrers(db, kb.id, {row.id}),
                    'production_refs': self._kb_production_refs(db, project_id, row, []),
                    'states': len(states), 'relations': len(relations) + bool(row.data.get('pair_id'))}
        if kind == 'relation':
            row = self._row(db, target_id, KB_RELATION_KIND)
            _kb_same_kb(db, project_id, row, '关系')
            return {'kind': kind, 'id': row.id, 'resources': 0, 'states': 0, 'relations': 1}
        raise DramaError('INVALID_ARGUMENT', '预览只支持分类、字段、资源和关系', field='kind')

    @kb_operation
    def delete_kb_object(self, db, project_id, payload):
        """逻辑删除：隐藏后新写和搜索不再出现，历史快照和已采用记录保留。"""
        kind = _text(payload.get('kind'), 'kind', required=True)
        target_id = _text(payload.get('id'), 'id', required=True)
        self.kb_ensure(db, project_id)
        if kind == 'category':
            row = validate_kb_category(db, db.get(Entity, target_id), project_id)
        elif kind == 'field':
            row = validate_kb_field(db, db.get(Entity, target_id), project_id)
        elif kind == 'resource':
            row = validate_kb_resource(db, db.get(Entity, target_id), project_id)
        elif kind == 'relation':
            row = self._row(db, target_id, KB_RELATION_KIND)
            _kb_same_kb(db, project_id, row, '关系')
        else:
            raise DramaError('INVALID_ARGUMENT', '删除只支持分类、字段、资源和关系', field='kind')
        self._check_version(row, payload)
        impact = self.kb_delete_preview(db, project_id, payload)
        if kind in ('category', 'resource'):
            targets = [row] if kind == 'resource' else [
                r for r in self.db.list(db, KB_RESOURCE_KIND, row.parent)
                if r.status != 'deleted' and r.data.get('category_id') == row.id]
            ids = {r.id for r in targets}
            if impact.get('production_refs'):
                raise DramaError('CONFLICT', '请先替换或解除制作引用：' + '、'.join(
                    x['title'] for x in impact['production_refs']), 409)
            refs = impact.get('references') or []
            if refs:
                raise DramaError('CONFLICT', '请先解除资源引用：' + '、'.join(x['name'] for x in refs), 409)
            for relation in self.db.list(db, KB_RELATION_KIND, row.parent):
                if relation.status != 'deleted' and ids.intersection((relation.data['from_id'], relation.data['to_id'])):
                    self.db.change(relation, relation.data, status='deleted')
            for target in targets:
                if target.data.get('pair_id'):
                    other = db.get(Entity, target.data['pair_id'])
                    if other and other.data.get('pair_id') == target.id:
                        self.db.change(other, {**other.data, 'pair_id': None})
                if target != row:
                    self.db.change(target, {**target.data, 'pair_id': None}, status='deleted')
        self.db.change(row, {k: v for k, v in row.data.items() if k != 'pair_id'}, status='deleted')
        return {'id': row.id, 'kind': kind, 'status': 'deleted', 'impact': impact}

    @kb_operation
    def save_kb_field(self, db, project_id, payload):
        """新建或修改字段：编号稳定；改类型先看已填值，不兼容时拒绝并给出数量。"""
        self.kb_ensure(db, project_id)
        field_id = _text(payload.get('field_id'), 'field_id')
        if field_id:
            row = self._row(db, field_id, KB_FIELD_KIND)
            category = db.get(Entity, row.parent)
        else:
            row = None
            category_id = _text(payload.get('category_id'), 'category_id', required=True)
            category = db.get(Entity, category_id)
        validate_kb_category(db, category, project_id)
        if row:
            if row.parent != category.id:
                raise DramaError('SCOPE_MISMATCH', '字段不属于指定分类')
            validate_kb_field(db, row, project_id)
            self._check_version(row, payload)
        data = dict(row.data) if row else {'order': 0, 'required': False,
                                           'allow_unspecified': True, 'options': []}
        code = _kb_code(payload.get('code'), 'code', required=not row)
        if code:
            if row and code != row.data.get('code'):
                raise DramaError('INVALID_ARGUMENT', '字段编号创建后不可改', field='code')
            clash = next((item for item in self.db.list(db, KB_FIELD_KIND, category.id)
                          if item.data.get('code') == code
                          and (row is None or item.id != row.id)), None)
            if clash:
                raise DramaError('INVALID_ARGUMENT', '字段编号已存在', field='code')
            data['code'] = code
        field_type = _text(payload.get('type'), 'type')
        if field_type:
            if field_type not in KB_FIELD_TYPES:
                raise DramaError('INVALID_ARGUMENT', '字段类型不在支持范围', field='type',
                                 allowed_values=list(KB_FIELD_TYPES))
            if field_type in KB_MEDIA_FIELD_TYPES and not category.data.get('media', True):
                raise DramaError('INVALID_ARGUMENT', '该分类不配置素材字段', field='type')
            data['type'] = field_type
        elif not row:
            raise DramaError('INVALID_ARGUMENT', '新建字段须指定类型', field='type')
        if 'name' in payload or not row:
            data['name'] = _text(payload.get('name'), 'name', required=True)
        if 'order' in payload:
            order = payload.get('order') or 0
            if not isinstance(order, int) or isinstance(order, bool):
                raise DramaError('INVALID_ARGUMENT', '排序须为整数', field='order')
            data['order'] = order
        for flag in ('required', 'allow_unspecified'):
            if flag in payload:
                value = payload.get(flag)
                if type(value) is not bool:
                    raise DramaError('INVALID_ARGUMENT', '开关须为布尔值', field=flag)
                data[flag] = value
        if 'options' in payload or data.get('type') in ('single', 'multi'):
            options = payload.get('options', data.get('options') or [])
            if data.get('type') in ('single', 'multi'):
                if not isinstance(options, list) or not options:
                    raise DramaError('INVALID_ARGUMENT', '单选多选须给出选项', field='options')
                seen = set()
                cleaned = []
                for item in options:
                    if not isinstance(item, dict):
                        raise DramaError('INVALID_ARGUMENT', '选项须含编号和名称',
                                         field='options')
                    option_code = _kb_code(item.get('code'), 'options.code', required=True)
                    label = _text(item.get('label'), 'options.label', required=True)
                    if option_code in seen:
                        raise DramaError('INVALID_ARGUMENT', '选项编号重复', field='options')
                    seen.add(option_code)
                    cleaned.append({'code': option_code, 'label': label})
                data['options'] = cleaned
            else:
                data['options'] = []
        if row:
            if payload.get('preview_only') or any(data.get(k) != row.data.get(k) for k in ('type', 'options', 'allow_unspecified')):
                preview = self._kb_convert(db, category, row, data, payload)
                if preview:
                    return preview
            self.db.change(row, data)
        else:
            data.setdefault('code', 'f-%s' % uid()[:8])
            row = self.db.add(db, KB_FIELD_KIND, data, 'active', parent=category.id)
        return dump(row)

    def _kb_convert(self, db, category, field, data, payload):
        """仅支持可往返的类型转换，预览指纹覆盖定义和受影响的资源及状态版本。"""
        source, target = field.data['type'], data['type']
        code = data['code']
        options = {o['code'] for o in data['options']}
        def convert(entry):
            if entry.get('state') != 'filled':
                return entry
            value = entry['value']
            if source == target:
                pass
            elif source == 'number' and target == 'text':
                value = str(value)
            elif source == 'text' and target == 'number':
                num = json.loads(value)
                if type(num) not in (float, int) or str(num) != value:
                    raise ValueError
                value = num
            elif source == 'single' and target == 'multi':
                value = [value]
            elif source == 'multi' and target == 'single' and len(value) == 1:
                value = value[0]
            elif ((source, target) in (('single','text'), ('text','single'), ('tags','multi'), ('multi','tags'))
                  or source in KB_MEDIA_FIELD_TYPES and target == 'file'):
                pass
            else:
                raise ValueError
            if target in ('single', 'multi') and not set(value if isinstance(value, list) else [value]) <= options:
                raise ValueError
            return {**entry, 'value': value}
        updates, conflicts = [], []
        for resource in self.db.list(db, KB_RESOURCE_KIND, category.parent):
            if resource.data.get('category_id') != category.id:
                continue
            for row in [resource, *self.db.list(db, KB_STATE_KIND, resource.id)]:
                new = dict(row.data)
                try:
                    for slot in ('values', 'explicit'):
                        entry = (row.data.get(slot) or {}).get(code)
                        if entry:
                            new[slot] = {**row.data[slot], code: convert(entry)}
                except ValueError:
                    conflicts.append(resource.data['name'])
                    continue
                if new != row.data:
                    updates.append((row, new))
        if conflicts:
            raise DramaError('INVALID_ARGUMENT', '有 %d 条资料或历史状态无法无损转换，请核对字段类型及选项：%s' %
                             (len(conflicts), '、'.join(sorted(set(conflicts)))), field='type')
        signature = hashlib.sha256(json.dumps([field.version, data, sorted((r.id, r.version) for r, _ in updates)],
                                              sort_keys=True).encode()).hexdigest()
        if payload.get('preview_only'):
            return {'preview': True, 'id': field.id, 'resources': sum(r.kind == KB_RESOURCE_KIND for r, _ in updates),
                    'states': sum(r.kind == KB_STATE_KIND for r, _ in updates), 'conversion': signature}
        if updates and payload.get('conversion') != signature:
            raise DramaError('CONFIRM_REQUIRED', '请先预览字段转换影响并确认', 409)
        for row, new in updates:
            self.db.change(row, new)
        return None

    def _kb_check_value(self, db, project_id, kb_id, field_def, raw):
        """校验单个字段值，返回规范后的 {state, value}。"""
        field_type = field_def.data.get('type')
        if raw is None or raw == '' or raw == [] or raw == {}:
            return {'state': 'empty'}
        if isinstance(raw, dict) and raw.get('unspecified') is True and len(raw) == 1:
            if not field_def.data.get('allow_unspecified', True):
                raise DramaError('INVALID_ARGUMENT', '该字段不接受暂无', field=field_def.data.get('code'))
            return {'state': 'unspecified'}
        code = field_def.data.get('code')
        if field_type == 'text':
            if not isinstance(raw, str):
                raise DramaError('INVALID_ARGUMENT', '文本字段须填写文字', field=code)
            return {'state': 'filled', 'value': raw} if raw.strip() else {'state': 'empty'}
        if field_type == 'number':
            if not isinstance(raw, (int, float)) or isinstance(raw, bool):
                raise DramaError('INVALID_ARGUMENT', '数字字段须填写数字', field=code)
            return {'state': 'filled', 'value': raw}
        if field_type == 'boolean':
            if type(raw) is not bool:
                raise DramaError('INVALID_ARGUMENT', '布尔字段须填写是或否', field=code)
            return {'state': 'filled', 'value': raw}
        if field_type == 'single':
            options = {item['code'] for item in field_def.data.get('options') or []}
            if not isinstance(raw, str) or raw not in options:
                raise DramaError('INVALID_ARGUMENT', '单选值不在选项内', field=code)
            return {'state': 'filled', 'value': raw}
        if field_type == 'multi':
            if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
                raise DramaError('INVALID_ARGUMENT', '多选须填写选项编号列表', field=code)
            options = {item['code'] for item in field_def.data.get('options') or []}
            if any(item not in options for item in raw):
                raise DramaError('INVALID_ARGUMENT', '多选值不在选项内', field=code)
            return {'state': 'filled', 'value': list(dict.fromkeys(raw))}
        if field_type == 'tags':
            if not isinstance(raw, list) or not all(isinstance(item, str) and item.strip()
                                                    for item in raw):
                raise DramaError('INVALID_ARGUMENT', '标签列表须填写文字列表', field=code)
            return {'state': 'filled', 'value': [item.strip() for item in raw]}
        if field_type in KB_MEDIA_FIELD_TYPES:
            if not isinstance(raw, dict):
                raise DramaError('INVALID_ARGUMENT', '素材引用须填写素材编号与用途', field=code)
            asset = self._row(db, _text(raw.get('asset_id'), 'asset_id', required=True),
                              'drama_asset')
            if asset.parent != project_id or asset.status != 'active' \
                    or not asset.data.get('media_key'):
                raise DramaError('INVALID_ARGUMENT', '素材不可用或不属于当前项目', field=code)
            prefix = KB_MEDIA_MIME_PREFIX.get(field_type)
            if prefix and not str(asset.data.get('mime') or '').startswith(prefix):
                raise DramaError('INVALID_ARGUMENT', '素材类型与字段类型不符', field=code)
            return {'state': 'filled', 'value': {
                'asset_id': asset.id, 'media_key': asset.data['media_key'],
                'purpose': _text(raw.get('purpose'), 'purpose', required=True)}}
        if field_type == 'ref':
            if not isinstance(raw, dict):
                raise DramaError('INVALID_ARGUMENT', '资源引用须填写资源编号', field=code)
            target = self._row(db, _text(raw.get('resource_id'), 'resource_id',
                                        required=True), KB_RESOURCE_KIND)
            target_kb = db.get(Entity, target.parent)
            if target.status == 'deleted' or target_kb is None or target_kb.id != kb_id:
                raise DramaError('CROSS_LIBRARY_DISABLED', '本期只支持本知识库内的引用',
                                 field=code)
            validate_kb_resource(db, target, project_id)
            return {'state': 'filled', 'value': {'resource_id': target.id}}
        raise DramaError('INVALID_ARGUMENT', '字段类型不在支持范围', field=code)

    def _kb_missing_required(self, fields, values):
        """返回缺失的必填字段编号；明确暂无且配置允许的不算缺失。"""
        missing = []
        for field_def in fields:
            if not field_def.data.get('required'):
                continue
            entry = (values or {}).get(field_def.data.get('code'), {})
            if entry.get('state') != 'filled' and not (
                    entry.get('state') == 'unspecified' and field_def.data.get('allow_unspecified', True)):
                missing.append(field_def.data.get('code'))
        return missing

    @kb_operation
    def save_kb_resource(self, db, project_id, payload):
        """新建或修改资源：校验分类、字段值、文档关联和素材引用。"""
        kb = self.kb_ensure(db, project_id)
        resource_id = _text(payload.get('resource_id'), 'resource_id')
        if resource_id:
            row = self._row(db, resource_id, KB_RESOURCE_KIND)
            validate_kb_resource(db, row, project_id)
            self._check_version(row, payload)
            category = db.get(Entity, row.data.get('category_id'))
        else:
            row = None
            category_id = _text(payload.get('category_id'), 'category_id', required=True)
            category = db.get(Entity, category_id)
        category = validate_kb_category(db, category, project_id)
        fields = self._kb_fields(db, category.id)
        data = dict(row.data) if row else {'category_id': category.id, 'aliases': []}
        if 'name' in payload or not row:
            data['name'] = _text(payload.get('name'), 'name', required=True)
        if 'aliases' in payload:
            aliases = payload.get('aliases') or []
            if not isinstance(aliases, list) or any(not isinstance(item, str) for item in aliases):
                raise DramaError('INVALID_ARGUMENT', '别名须为文字列表', field='aliases')
            data['aliases'] = [item.strip() for item in aliases if item.strip()]
        if 'summary' in payload:
            data['summary'] = _text(payload.get('summary'), 'summary')
        if category.data.get('doc_link'):
            doc_id = _text(payload.get('doc_id'), 'doc_id', required=not row)
            if doc_id:
                document = db.get(Entity, doc_id)
                if document is None or document.kind != 'drama_document' \
                        or document.status == 'deleted':
                    raise DramaError('INVALID_ARGUMENT', '关联文档不存在或已移除', field='doc_id')
                if self._project_of(db, document) is None \
                        or self._project_of(db, document).id != project_id:
                    raise DramaError('SCOPE_MISMATCH', '关联文档不属于当前项目', field='doc_id')
                data['doc_id'] = document.id
                data['doc_revision'] = document.data.get('revision', 0)
        elif not row:
            data.pop('doc_id', None)
        raw_values = payload.get('values', {})
        if not isinstance(raw_values, dict):
            raise DramaError('INVALID_ARGUMENT', '字段值须按编号逐项填写', field='values')
        if not row or 'name' in payload or 'doc_id' in payload:
            duplicate = next((other for other in self.db.list(db, KB_RESOURCE_KIND, kb.id)
                              if other != row and other.status != 'deleted'
                              and ((data.get('doc_id') and data['doc_id'] == other.data.get('doc_id'))
                                   or (not data.get('doc_id') and other.data['category_id'] == category.id
                                       and other.data['name'].strip().casefold() == data['name'].strip().casefold()))), None)
            if duplicate and not payload.get('allow_duplicate'):
                raise DramaError('CONFLICT', '已有同名资源或同一文档，请核对后使用原编号：' + duplicate.id, 409)
        if 'origin' in payload:
            origin = payload['origin']
            mode = origin.get('mode') if isinstance(origin, dict) else None
            if mode not in ('未处理', '采用', '改编', '独立新增'):
                raise DramaError('INVALID_ARGUMENT', '请选择来源处理方式')
            data['origin'] = {'mode': mode}
            if mode in ('采用', '改编'):
                source_pid = _text(origin.get('source_project_id'), 'source_project_id') or project_id
                if source_pid != project_id:
                    source_project = self._require_project(db, source_pid)
                    other = next((item for item in self.db.list(db, KB_KIND, source_pid)
                                  if item.status != 'deleted'), None)
                    if (not other or source_project.status == 'deleted' or not kb.data.get('work')
                            or kb.data.get('work') != other.data.get('work')):
                        raise DramaError('SCOPE_MISMATCH', '跨项目原文依据须来自同一作品', 403)
                    data['origin']['source_project_id'] = source_pid
                data['origin'].update(self._adopted_source_value(db, origin, source_pid))
            if mode == '改编':
                data['origin']['content'] = _text(origin.get('content'), 'content', required=True)
        values = self._kb_visible(fields, row.data.get('values') if row else {})
        self._kb_check_codes(fields, raw_values)
        for field_def in fields:
            code = field_def.data.get('code')
            if code in raw_values:
                values[code] = self._kb_check_value(db, project_id, kb.id, field_def,
                                                    raw_values[code])
        missing = self._kb_missing_required(fields, values)
        data['values'] = values
        data['missing'] = missing
        if row:
            if raw_values:
                latest = self._kb_ordered_states(db, row.id)[0][-1]
                self.kb_rewrite_apply(db, project_id, {**payload, 'episode_id': latest.data.get('episode_id')})
                data['values'] = row.data['values']
            self.db.change(row, data)
        else:
            row = self.db.add(db, KB_RESOURCE_KIND, data, 'active', parent=kb.id)
            self.db.add(db, KB_STATE_KIND,
                        {'episode_id': None, 'episode_no': None, 'values': values,
                         'explicit': {code: entry for code, entry in values.items()
                                      if entry.get('state') != 'empty'},
                         'changes': sorted(values)}, 'active', parent=row.id)
        return {**dump(row), 'values': self._kb_visible(fields, row.data.get('values')), 'missing': missing}

    @staticmethod
    def _kb_check_codes(fields, values):
        if not isinstance(values, dict):
            raise DramaError('INVALID_ARGUMENT', '字段值须按编号逐项填写', field='values')
        unknown = set(values) - {f.data['code'] for f in fields}
        if unknown:
            raise DramaError('INVALID_ARGUMENT', '字段不存在或已移除：' + '、'.join(sorted(unknown)), field='values')

    @staticmethod
    def _kb_visible(fields, values):
        return {f.data['code']: (values or {}).get(f.data['code'], {'state': 'empty'}) for f in fields}

    @staticmethod
    def _kb_enrich(db, values):
        result = dict(values)
        for code, entry in values.items():
            value = entry.get('value')
            if not isinstance(value, dict):
                continue
            target = db.get(Entity, value.get('asset_id') or value.get('resource_id'))
            if target:
                info = {**value, 'name': target.data.get('name')}
                if value.get('asset_id'):
                    info['access'] = {'resource': 'asset', 'action': 'detail', 'id': target.id}
                result[code] = {**entry, 'value': info}
        return result

    def kb_read(self, db, project_id, params):
        if params.get('action') == 'batch_read' or 'items' in params:
            items = params.get('items')
            if not isinstance(items, list) or not items or any(
                    not isinstance(x, dict) or 'items' in x or 'action' in x for x in items):
                raise DramaError('INVALID_ARGUMENT', '批量读取需要逐条提供资源编号与读取方式')
            return {'items': [self.kb_read(db, project_id, item) for item in items]}
        rid = _text(params.get('resource_id') or params.get('id'), 'resource_id', required=True)
        mode = params.get('mode') or 'detail'
        if mode == 'overview':
            found = self.kb_search(db, project_id, {'resource_id': rid, 'episode_id': params.get('episode_id'),
                                                   'point': params.get('point')})
            if not found['items']:
                raise DramaError('NOT_FOUND', '未找到资源', 404)
            return found['items'][0]
        if mode not in ('detail', 'fields', 'state'):
            raise DramaError('INVALID_ARGUMENT', '不支持的读取方式')
        detail = self.kb_resource_detail(db, project_id, rid)
        if params.get('episode_id') or mode == 'state':
            state = self.kb_state_at(db, project_id, rid, params.get('episode_id'), params.get('point') or 'end')
            if mode == 'state' and 'fields' not in params:
                return state
            detail.update(state)
        if 'fields' in params or mode == 'fields':
            codes = params.get('fields')
            if not isinstance(codes, list) or not codes or not all(isinstance(x, str) for x in codes):
                raise DramaError('INVALID_ARGUMENT', '指定字段需要非空编号列表')
            fields = [f for f in detail['fields'] if f['id'] in codes or f['code'] in codes]
            if set(codes) - {key for f in fields for key in (f['id'], f['code'])}:
                raise DramaError('INVALID_ARGUMENT', '指定字段不存在或已移除')
            values = {f['code']: detail['values'].get(f['code'], {'state': 'empty'}) for f in fields}
            return {'id': rid, 'name': detail['name'], 'fields': fields, 'values': values,
                    'missing': [c for c in detail['missing'] if c in values],
                    'state_id': detail.get('state_id'), 'changes': [c for c in detail.get('changes', []) if c in values]}
        return detail

    def kb_resource_detail(self, db, project_id, resource_id):
        """资源详情：字段定义、填写情况、缺失必填、直接关系和状态数。已删仍可读并标出状态。"""
        self.kb_ensure(db, project_id)
        row = readable_kb_resource(db, db.get(Entity, resource_id), project_id)
        category = db.get(Entity, row.data.get('category_id'))
        fields = self._kb_fields(db, category.id) if category else []
        active = row.status != 'deleted' and category and category.status != 'deleted'
        relations = self.kb_relations(db, project_id, row.id) if active else []
        values = self._kb_visible(fields, row.data.get('values'))
        states = [item for item in self.db.list(db, KB_STATE_KIND, row.id)
                  if item.status != 'deleted']
        return {**dump(row), 'category': dump(category) if category else None,
                'fields': [dump(field) for field in fields],
                'missing': self._kb_missing_required(fields, row.data.get('values')),
                'relations': relations, 'state_count': len(states), 'values': self._kb_enrich(db, values),
                'state_id': self._kb_ordered_states(db, row.id)[0][-1].id if states else None,
                'nodes': [{'id': n.id, 'episode_id': n.data.get('episode_id'),
                           'episode_no': self._kb_state_no(db, n), 'changes': [c for c in n.data.get('changes', []) if c in values]}
                          for n in self._kb_ordered_states(db, row.id)[0]]}

    def _kb_endpoint(self, db, project_id, kb, key):
        """首次登记关系才关联文档或角色，两个端点与关系同一事务。"""
        if not key.startswith(('document:', 'role:')):
            return db.get(Entity, key)
        source, object_id = key.split(':', 1)
        document = source == 'document'
        obj = self._row(db, object_id, 'drama_document' if document else 'drama_role')
        owner = self._project_of(db, obj) if document else db.get(Entity, obj.parent)
        if obj.status == 'deleted' or not owner or owner.id != project_id:
            raise DramaError('SCOPE_MISMATCH', '文档或角色不属于本项目或已移除', 403)
        db.get(Entity, project_id, with_for_update=True)
        prop = 'doc_id' if document else 'project_role_id'
        for row in self.db.list(db, KB_RESOURCE_KIND, kb.id):
            if row.status != 'deleted' and row.data.get(prop) == object_id:
                return validate_kb_resource(db, row, project_id)
        code, name = ('doc', '项目文档') if document else ('person', '人物')
        existing = next((cat for cat in self.db.list(db, KB_CATEGORY_KIND, kb.id)
                         if cat.status != 'deleted' and cat.data.get('code') == code), None)
        if existing and bool(existing.data.get('doc_link')) != document:
            raise DramaError('CONFLICT', '请先在分类管理核对文档关联设置', 409)
        category_id = existing.id if existing else self.save_kb_category(db, project_id, {
            'code': code, 'name': name, 'doc_link': document})['id']
        item = self.save_kb_resource(db, project_id, {'category_id': category_id,
                    'name': obj.data.get('title' if document else 'name') or object_id,
                    'allow_duplicate': True, **({'doc_id': object_id} if document else {})})
        result = db.get(Entity, item['id'])
        if not document:
            self.db.change(result, {**result.data, prop: object_id})
        return result

    @kb_operation
    def save_kb_relation(self, db, project_id, payload):
        """登记直接关系：名称、方向和说明；跨库本期明确拒绝。"""
        kb = self.kb_ensure(db, project_id)
        start_raw = self._kb_endpoint(db, project_id, kb, _text(payload.get('from_id'), 'from_id', required=True))
        end_raw = self._kb_endpoint(db, project_id, kb, _text(payload.get('to_id'), 'to_id', required=True))
        for raw in (start_raw, end_raw):
            if raw is None or raw.kind != KB_RESOURCE_KIND or raw.status == 'deleted':
                raise DramaError('NOT_FOUND', '资源不存在或已移除', 404)
        if start_raw.parent != end_raw.parent:
            raise DramaError('CROSS_LIBRARY_DISABLED', '本期只支持本知识库内的直接关系')
        start = validate_kb_resource(db, start_raw, project_id)
        end = validate_kb_resource(db, end_raw, project_id)
        if start.id == end.id:
            raise DramaError('INVALID_ARGUMENT', '关联须连接两个不同的资源')
        label = _text(payload.get('label'), 'label', required=True)
        description = _text(payload.get('description'), 'description', required=True)
        data = {'from_id': start.id, 'to_id': end.id, 'label': label,
                'description': description}
        for extra in ('from_version', 'to_version', 'section'):
            if payload.get(extra) is not None:
                data[extra] = _text(payload.get(extra), extra)
        relation = next((item for item in self.db.list(db, KB_RELATION_KIND, kb.id)
                         if item.status != 'deleted'
                         and (item.data['from_id'], item.data['to_id'], item.data['label'])
                         == (start.id, end.id, label)), None)
        if payload.get('relation_id'):
            if relation and relation.id != payload['relation_id']:
                raise DramaError('CONFLICT', '同名关系已存在', 409)
            relation = _kb_same_kb(db, project_id, self._row(db, payload['relation_id'], KB_RELATION_KIND), '关系')
        if relation:
            self._check_version(relation, payload)
            self.db.change(relation, data)
        else:
            relation = self.db.add(db, KB_RELATION_KIND, data, 'active', parent=kb.id)
        return dump(relation)

    def kb_relations(self, db, project_id, resource_id):
        """查一层直接关系：从任一端查到对方，只返回跳转入口。"""
        kb = self.kb_ensure(db, project_id)
        current = validate_kb_resource(db, db.get(Entity, resource_id), project_id)
        return self._kb_links(db, current, self.db.list(db, KB_RELATION_KIND, kb.id))

    @staticmethod
    def _kb_links(db, current, links):
        resource_id = current.id
        result = []
        if current.data.get('pair_id'):
            other = db.get(Entity, current.data['pair_id'])
            if other and other.status != 'deleted' and other.data.get('pair_id') == current.id:
                result.append({'id': 'pair-' + other.id, 'other_id': other.id, 'other_name': other.data['name'],
                               'label': '中英文对应', 'direction': 'both',
                               'other_project_id': db.get(Entity, other.parent).parent})
        for relation in links:
            if relation.status == 'deleted':
                continue
            link = relation.data
            if resource_id not in (link.get('from_id'), link.get('to_id')):
                continue
            other_id = link['to_id'] if link['from_id'] == resource_id else link['from_id']
            other = db.get(Entity, other_id)
            if other is None or other.kind != KB_RESOURCE_KIND or other.status == 'deleted' or other.parent != current.parent:
                continue
            result.append({**dump(relation), 'other_id': other.id,
                           'other_name': other.data.get('name'),
                           'direction': 'out' if link['from_id'] == resource_id else 'in'})
        return result

    def _kb_ordered_states(self, db, resource_id):
        """按时间排序的状态：初始在前，随后按集号、创建时间。"""
        states = [item for item in self.db.list(db, KB_STATE_KIND, resource_id)
                  if item.status != 'deleted']
        episodes = {}

        def order_of(state):
            episode_id = state.data.get('episode_id')
            if not episode_id:
                return (-1, 0, state.created, state.id)
            episode = db.get(Entity, episode_id)
            if episode is None:
                return (10**9, 0, state.created, state.id)
            episodes[state.id] = episode
            return (0, episode.data.get('no') or 0, state.created, state.id)

        ordered = sorted(states, key=order_of)
        return ordered, episodes

    @staticmethod
    def _kb_state_no(db, state):
        episode_id = state.data.get('episode_id')
        if not episode_id:
            return None
        episode = db.get(Entity, episode_id)
        return None if episode is None else episode.data.get('no')

    def _kb_point(self, db, project_id, episode_id):
        if not episode_id:
            return -1
        episode = self._row(db, episode_id, 'drama_episode')
        if episode.parent != project_id or episode.status == 'deleted':
            raise DramaError('SCOPE_MISMATCH', '状态所属集不属于当前项目或已删除')
        return episode.data['no']

    @kb_operation
    def publish_kb_state(self, db, project_id, payload):
        _text(payload.get('episode_id'), 'episode_id', required=True)
        return self._kb_rebuild(db, project_id, payload, 'publish')['snapshot']

    def kb_state_at(self, db, project_id, resource_id, episode_id, point='end'):
        resource = readable_kb_resource(db, db.get(Entity, resource_id), project_id)
        if point not in ('start', 'end'):
            raise DramaError('INVALID_ARGUMENT', '请选择集初或集末')
        if episode_id != 'initial':
            _text(episode_id, 'episode_id', required=True)
        number = self._kb_point(db, project_id, None if episode_id == 'initial' else episode_id)
        states, episodes = self._kb_ordered_states(db, resource.id)
        state = next((s for s in reversed(states) if not s.data.get('episode_id') or
                      (s.id in episodes and episodes[s.id].status != 'deleted'
                       and episodes[s.id].data['no'] < number + (point == 'end'))), None)
        if not state:
            raise DramaError('NOT_FOUND', '缺少初始状态', 404)
        fields = self._kb_fields(db, resource.data['category_id'])
        values = self._kb_visible(fields, state.data['values'])
        return {'resource_id': resource.id, 'episode_id': episode_id, 'point': point,
                'values': self._kb_enrich(db, values), 'state_id': state.id,
                'effective_episode_id': state.data.get('episode_id'), 'status': resource.status,
                'legacy_state': state.data.get('legacy_state'),
                'changes': [code for code in state.data['changes'] if code in values],
                'missing': self._kb_missing_required(fields, values)}

    def kb_rewrite_preview(self, db, project_id, payload):
        return self._kb_rebuild(db, project_id, payload, 'preview')

    @kb_operation
    def kb_rewrite_apply(self, db, project_id, payload):
        return self._kb_rebuild(db, project_id, payload, 'apply')

    def _kb_rebuild(self, db, project_id, payload, mode):
        """按显式提交重放。只算一次完整快照，预览和写入走同一套计算。"""
        rid = _text(payload.get('resource_id'), 'resource_id', required=True)
        resource = validate_kb_resource(db, db.get(Entity, rid, with_for_update=True), project_id)
        self._check_version(resource, payload)
        eid = _text(payload.get('episode_id'), 'episode_id') or None
        number = self._kb_point(db, project_id, eid)
        fields = self._kb_fields(db, resource.data['category_id'])
        raw = payload.get('values', {})
        self._kb_check_codes(fields, raw)
        patch = {f.data['code']: self._kb_check_value(db, project_id, resource.parent, f, raw[f.data['code']])
                 for f in fields if f.data['code'] in raw}
        ordered, episodes = self._kb_ordered_states(db, rid)
        prior, target, later = None, None, []
        for state in ordered:
            if state.data.get('episode_id') and (state.id not in episodes or episodes[state.id].status == 'deleted'):
                continue
            if state.data.get('episode_id') == eid:
                target = state
            elif state.id in episodes and episodes[state.id].data['no'] >= number:
                later.append(state)
            else:
                prior = state
        if mode == 'publish' and (target or later):
            raise DramaError('REWRITE_REQUIRED', '插入或更改历史状态前请预览影响，再确认改写', 409)
        running = dict(prior.data['values']) if prior else {}
        previous_id = prior.id if prior else None
        affected, changed, snapshot = [], set(), None
        for i, state in enumerate([target, *later]):
            data = dict(state.data) if state else {'episode_id': eid, 'episode_no': number}
            explicit = dict(data.get('explicit') or {})
            if i == 0:
                explicit.update(patch)
            before = self._kb_visible(fields, running)
            running.update(explicit)
            values = self._kb_visible(fields, running)
            old = self._kb_visible(fields, data.get('values'))
            diff = sorted(c for c in values if values[c] != old[c])
            changed.update(diff)
            data.update(values={**running, **values}, explicit=explicit, previous_id=previous_id,
                        changes=sorted(c for c in values if values[c] != before[c]))
            if mode != 'preview':
                if state:
                    self.db.change(state, data)
                else:
                    state = self.db.add(db, KB_STATE_KIND, data, 'active', parent=rid)
                if i == 0:
                    snapshot = {**dump(state), 'values': values, 'missing': self._kb_missing_required(fields, values)}
            previous_id = state.id if state else None
            affected.append({'state_id': previous_id, 'episode_id': data.get('episode_id'),
                             'episode_no': data.get('episode_no'), 'fields': diff})
        if mode != 'preview':
            self.db.change(resource, {**resource.data, 'values': values,
                                      'missing': self._kb_missing_required(fields, values)})
        return {'resource_id': rid, 'episode_id': eid, 'version': resource.version,
                'affected_states': affected, 'fields': sorted(changed), 'snapshot': snapshot,
                'production_refs': self._kb_production_refs(db, project_id, resource, affected) if mode == 'preview' else []}

    def kb_search(self, db, project_id, params):
        """搜索：编号精确定位，或关键词匹配名称、别名、简述、文字字段、标签、直接关联对象名、素材名及用途。"""
        kb = self.kb_ensure(db, project_id)
        params = params or {}
        keyword = _text(params.get('keyword') or params.get('q'), 'keyword').casefold()
        exact = _text(params.get('resource_id') or params.get('id'), 'resource_id')
        categories = {c.id: c for c in self.db.list(db, KB_CATEGORY_KIND, kb.id) if c.status != 'deleted'}
        category_id = _text(params.get('category_id'), 'category_id')
        episode_id = _text(params.get('episode_id'), 'episode_id')
        point = _text(params.get('point'), 'point') or 'end'
        episode_from = params.get('episode_from')
        episode_to = params.get('episode_to')
        page = _int(params.get('page'), 'page', default=1, minimum=1)
        per_page = min(_int(params.get('per_page'), 'per_page', default=20, minimum=1), 100)
        for bound in (episode_from, episode_to):
            if bound is not None:
                _int(bound, 'episode', minimum=1)
        if episode_to and episode_from and episode_from > episode_to:
            raise DramaError('INVALID_ARGUMENT', '起始集不能晚于结束集')
        if category_id:
            validate_kb_category(db, db.get(Entity, category_id), project_id)
        if episode_id:
            episode = self._row(db, episode_id, 'drama_episode')
            if episode.parent != project_id or episode.status == 'deleted':
                raise DramaError('SCOPE_MISMATCH', '集不属于当前项目或已删除')
        if point not in ('start', 'end'):
            raise DramaError('INVALID_ARGUMENT', '时间点请选择开场或集末')
        if exact:
            candidate = db.get(Entity, exact)
            rows = [candidate] if candidate and candidate.kind == KB_RESOURCE_KIND and candidate.parent == kb.id else []
        else:
            rows = self.db.list(db, KB_RESOURCE_KIND, kb.id)
        resource_rows = {r.id: r for r in rows if r.status != 'deleted' and r.data['category_id'] in categories
                         and (not category_id or r.data.get('category_id') == category_id)}
        resources = sorted(resource_rows.values(), key=lambda r: (r.data.get('name') or '', r.created, r.id))
        assets = {r.id: r for r in self.db.list(db, 'drama_asset', project_id)} if keyword else {}
        # 同一请求内按分类、关系端点和资源归组，避免每条命中重新加载整库关系。
        definitions = {cid: self._kb_fields(db, cid) for cid in {r.data['category_id'] for r in resources}}
        links, states = {}, {}
        for edge in self.db.list(db, KB_RELATION_KIND, kb.id):
            if edge.status != 'deleted':
                for endpoint in (edge.data['from_id'], edge.data['to_id']):
                    links.setdefault(endpoint, []).append(edge)
        numbers = {e.id: e.data['no'] for e in self._kb_episodes(db, project_id)}
        if resource_rows:
            for node in db.scalars(select(Entity).where(Entity.kind == KB_STATE_KIND,
                                    Entity.parent.in_(list(resource_rows)), Entity.status != 'deleted')):
                eid = node.data.get('episode_id')
                if not eid or eid in numbers:
                    states.setdefault(node.parent, []).append(node)
        items = []
        for resource in resources:
            fields = definitions[resource.data['category_id']]
            ordered = sorted(states.get(resource.id, []), key=lambda n: numbers.get(n.data.get('episode_id'), -1))
            values = self._kb_visible(fields, resource.data.get('values'))
            sets = [values]
            if episode_id or episode_from or episode_to:
                lower = upper = numbers[episode_id] - (point == 'start') if episode_id else None
                if not episode_id:
                    lower, upper = episode_from or 0, episode_to
                sets = []
                for node in ordered:
                    no = numbers.get(node.data.get('episode_id'), -1)
                    if upper is not None and no > upper:
                        break
                    if no <= lower:
                        sets.clear()
                    sets.append(self._kb_visible(fields, node.data['values']))
                if not sets:
                    continue
            relations = self._kb_links(db, resource, links.get(resource.id, []))
            matches = [(v, self._kb_match(db, kb.id, resource, v, assets, keyword, relations)) for v in sets]
            hits = list(dict.fromkeys(hit for _, kinds in matches for hit in kinds))
            if keyword and not hits:
                continue
            if exact:
                hits.append('编号命中')
            values = next((v for v, kinds in reversed(matches) if kinds), sets[-1])
            materials = sum(1 for entry in values.values()
                            if entry.get('state') == 'filled'
                            and isinstance(entry.get('value'), dict)
                            and entry['value'].get('asset_id'))
            nodes = [{'episode_id': item.data.get('episode_id'),
                      'episode_no': numbers.get(item.data.get('episode_id'))} for item in ordered]
            items.append({'id': resource.id, 'name': resource.data.get('name'),
                          'category_id': resource.data.get('category_id'),
                          'summary': resource.data.get('summary', ''),
                          'missing': self._kb_missing_required(fields, values),
                          'category_name': categories[resource.data['category_id']].data['name'],
                          'fields': [{'id': f.id, 'code': f.data['code'], 'name': f.data['name'],
                                      'state': values[f.data['code']]['state']} for f in fields],
                          'materials': materials, 'nodes': nodes, 'relations': relations,
                          'hits': hits or (['全部'] if not keyword else [])})
        total = len(items)
        page = max(page if isinstance(page, int) and not isinstance(page, bool) else 1, 1)
        start = (page - 1) * per_page
        return {'total': total, 'page': page, 'per_page': per_page,
                'items': items[start:start + per_page]}

    def _kb_match(self, db, kb_id, resource, values, assets, keyword, relations):
        if not keyword:
            return []
        hits = []
        data = resource.data
        if keyword == resource.id.casefold():
            hits.append('编号命中')
        if any(keyword in v.casefold() for v in [data['name'], *data.get('aliases', [])]):
            hits.append('名称命中')
        texts = [data.get('summary') or '', (data.get('origin') or {}).get('content') or '']
        if data.get('doc_id'):
            doc = db.get(Entity, data['doc_id'])
            if doc and doc.status != 'deleted':
                texts.append(doc.data.get('title') or '')
        for entry in values.values():
            value = entry.get('value')
            if isinstance(value, str):
                texts.append(value)
            elif isinstance(value, list):
                texts.extend(item for item in value if isinstance(item, str))
            elif isinstance(value, dict) and value.get('asset_id'):
                asset = assets.get(value['asset_id'])
                if asset and keyword in ((asset.data.get('name') or '') + ' ' + value.get('purpose', '')).casefold():
                    hits.append('素材命中')
        if any(keyword in text.casefold() for text in texts):
            hits.append('文本命中')
        if any(keyword in x['other_name'].casefold() for x in relations):
            hits.append('关系命中')
        return hits

    @kb_operation
    def kb_batch(self, db, project_id, payload):
        """批量一笔提交：有一个不行整批退回；批内可用临时编号引用同批新记录。"""
        self.kb_ensure(db, project_id)
        operations = payload.get('operations')
        if not isinstance(operations, list) or not operations:
            raise DramaError('INVALID_ARGUMENT', '批量须给出操作列表', field='operations')
        mapping = {}

        def resolve(value):
            if isinstance(value, str) and value.startswith('tmp:'):
                if value not in mapping:
                    raise DramaError('INVALID_ARGUMENT', '临时编号在本批中不存在：' + value)
                return mapping[value]
            if isinstance(value, dict):
                return {key: resolve(item) for key, item in value.items()}
            if isinstance(value, list):
                return [resolve(item) for item in value]
            return value

        def resolve_payload(item):
            return {key: (resolve(value) if key.endswith('_id') or key in (
                'values', 'options', 'aliases') else value)
                    for key, value in item.items() if key not in ('op', 'temp_id')}

        results = []
        handlers = {'save_category': self.save_kb_category, 'save_field': self.save_kb_field,
                    'save_resource': self.save_kb_resource, 'save_relation': self.save_kb_relation,
                    'publish_state': self.publish_kb_state, 'delete': self.delete_kb_object}
        for index, item in enumerate(operations):
            if not isinstance(item, dict):
                raise DramaError('INVALID_ARGUMENT', '第 %d 项操作须为对象' % (index + 1))
            handler = handlers.get(item.get('op'))
            if handler is None:
                raise DramaError('INVALID_ARGUMENT', '不支持的批量操作：%s' % item.get('op'))
            result = handler(db, project_id, resolve_payload(item))
            temp_id = item.get('temp_id')
            if temp_id:
                if not isinstance(temp_id, str) or not temp_id.startswith('tmp:'):
                    raise DramaError('INVALID_ARGUMENT', '临时编号须以 tmp: 开头')
                if temp_id in mapping:
                    raise DramaError('INVALID_ARGUMENT', '批内临时编号重复')
                mapping[temp_id] = result.get('id')
            results.append(result)
        return {'results': results, 'ids': mapping}

    def kb_migrate_preview(self, db, project_id):
        """迁移盘点：只读。清点存量资产档案、状态、关系、项目文档和素材，给出映射建议，不写库。"""
        self._require_project(db, project_id)
        kb = next((row for row in self.db.list(db, KB_KIND, project_id)
                   if row.status != 'deleted'), None)
        existing_codes = set()
        if kb is not None:
            for category in self.db.list(db, KB_CATEGORY_KIND, kb.id):
                if category.status != 'deleted' and category.data.get('code'):
                    existing_codes.add(category.data['code'])
        profiles = []
        for row in self.db.list(db, ASSET_PROFILE_KIND, project_id):
            if row.status == 'deleted':
                continue
            states = asset_profile_states(db, row)
            relations = sum(1 for item in self.db.list(db, 'drama_asset_relation', project_id)
                            if item.status != 'deleted'
                            and row.id in (item.data.get('from_id'), item.data.get('to_id')))
            media = sum(len(state.get('images') or []) + len(state.get('audio') or [])
                        for state in states)
            suggested = {'场地': 'place', '人物': 'person', '道具': 'prop',
                         '动物': 'animal', '概念资产': 'concept'}.get(
                             row.data.get('type'), 'profile')
            profiles.append({'profile_id': row.id, 'name': row.data.get('name'),
                             'type': row.data.get('type'), 'abstract': row.data.get('abstract'),
                             'states': len(states), 'relations': relations, 'media': media,
                             'suggested_code': suggested,
                             'code_taken': suggested in existing_codes})
        documents = [row for row in self.list_documents(db, project_id)
                     if row['status'] != 'deleted']
        assets = [row for row in self.db.list(db, 'drama_asset', project_id)
                  if row.status not in ('deleted', 'pending', 'merged')]
        return {'project_id': project_id, 'has_kb': kb is not None,
                'profiles': profiles,
                'totals': {'profiles': len(profiles), 'documents': len(documents),
                           'assets': len(assets)}}

    @kb_operation
    def kb_migrate(self, db, project_id):
        """仅导入未映射档案与项目文档，不改动已有资料。旧状态编号和实际附件版本留作追查。"""
        self._require_project(db, project_id)
        db.get(Entity, project_id, with_for_update=True)
        kb = self.kb_ensure(db, project_id)
        rows = self.db.list(db, KB_RESOURCE_KIND, kb.id)
        mapping = {r.data['legacy_profile_id']: r.id for r in rows if r.data.get('legacy_profile_id')}
        documents = {r.data.get('doc_id') for r in rows}
        added = []
        cats = {c.data['code']: c for c in self.db.list(db, KB_CATEGORY_KIND, kb.id)}
        def category(code, name, doc=False):
            if code not in cats:
                cat = self.save_kb_category(db, project_id, {'code': code, 'name': name, 'doc_link': doc})
                cats[code] = db.get(Entity, cat['id'])
            cat = cats[code]
            if cat.status == 'deleted' or bool(cat.data.get('doc_link')) != doc:
                raise DramaError('CONFLICT', '分类编号已被占用或已移除：' + code, 409)
            return cat
        for item in self.kb_migrate_preview(db, project_id)['profiles']:
            pid = item['profile_id']
            if pid in mapping:
                continue
            profile = db.get(Entity, pid)
            cat = category(item['suggested_code'], item['type'])
            states = asset_profile_states(db, profile)
            specs = [('legacy_description', '状态说明', 'text')]
            for key, title, kind in (('images', '图片', 'image'), ('audio', '原声', 'audio')):
                for index in range(max((len(n.get(key) or []) for n in states), default=0)):
                    specs.append(('legacy_%s_%s' % (key, index), title + str(index + 1), kind))
            fields = {f.data['code']: f for f in self._kb_fields(db, cat.id)}
            for code, label, kind in specs:
                if code not in fields:
                    self.save_kb_field(db, project_id, {'category_id': cat.id, 'code': code, 'name': label, 'type': kind})
                elif fields[code].data['type'] != kind:
                    raise DramaError('CONFLICT', '导入字段类型不一致：' + label, 409)
            res = self.save_kb_resource(db, project_id, {'category_id': cat.id, 'name': item['name'],
                                        'aliases': profile.data.get('aliases', []), 'allow_duplicate': True})
            row = db.get(Entity, res['id'])
            self.db.change(row, {**row.data, 'legacy_profile_id': pid, 'scene_ids': profile.data.get('scene_ids', [])})
            mapping[pid] = row.id
            added.append(row.id)
            for old in states:
                values = {code: None for code, _, _ in specs}
                values['legacy_description'] = old.get('description')
                for key in ('images', 'audio'):
                    for i, link in enumerate(old.get(key) or []):
                        values['legacy_%s_%s' % (key, i)] = link
                result = self.kb_rewrite_apply(db, project_id, {'resource_id': row.id,
                              'episode_id': old.get('episode_id'), 'values': values})
                state = db.get(Entity, result['snapshot']['id'])
                data = dict(state.data)
                for code, link in values.items():
                    if isinstance(link, dict):
                        for slot in ('explicit', 'values'):
                            data[slot][code]['value'] = dict(link)
                self.db.change(state, {**data, 'legacy_state': old})
                self.db.change(row, {**row.data, 'values': data['values']})
        known = {r.data.get('legacy_relation_id') for r in self.db.list(db, KB_RELATION_KIND, kb.id)}
        for rel in self.db.list(db, 'drama_asset_relation', project_id):
            a, b = (mapping.get(rel.data.get(k)) for k in ('from_id', 'to_id'))
            if not a or not b or rel.status == 'deleted' or rel.id in known:
                continue
            if any(db.get(Entity, k).status == 'deleted' for k in (a, b)):
                continue
            result = self.save_kb_relation(db, project_id, {'from_id': a, 'to_id': b,
                              'label': rel.data['label'], 'description': rel.data['description']})
            link = db.get(Entity, result['id'])
            self.db.change(link, {**link.data, 'legacy_relation_id': rel.id})
        for doc in self.list_documents(db, project_id):
            if doc['status'] == 'deleted' or doc['id'] in documents:
                continue
            cat = category('doc', '项目文档', True)
            res = self.save_kb_resource(db, project_id, {'category_id': cat.id, 'doc_id': doc['id'],
                                                        'name': doc.get('title') or doc['id']})
            added.append(res['id'])
        return {'ids': mapping, 'created': added}

    def _kb_asset_references(self, db, project_id):
        result = {}
        for kb in self.db.list(db, KB_KIND, project_id):
            for res in self.db.list(db, KB_RESOURCE_KIND, kb.id):
                for node in self.db.list(db, KB_STATE_KIND, res.id):
                    for code, entry in node.data['values'].items():
                        value = entry.get('value')
                        if isinstance(value, dict) and value.get('asset_id'):
                            result.setdefault(value['asset_id'], []).append({
                                'resource_id': res.id, 'name': res.data['name'], 'state_id': node.id,
                                'episode_id': node.data.get('episode_id'), 'purpose': value.get('purpose'), 'code': code})
        return result

    def list_assets(self, db, project_id):
        self._require_project(db, project_id)
        references = self._asset_references(db, project_id)
        kb_refs = self._kb_asset_references(db, project_id)
        result = []
        for row in self.db.list(db, 'drama_asset', project_id):
            # 生成镜头属于分镜结果；待响应需求和已合并的占位素材只在需求里展示。
            if row.status in ('deleted', 'pending', 'merged') or row.data.get('type') == '视频':
                continue
            item = dump(row)
            item.pop('cat2', None)
            item['references'] = references.get(row.id, [])
            item['knowledge_references'] = kb_refs.get(row.id, [])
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
        destination = {key: _text(payload.get(key), key)
                       for key in ('profile_id', 'state_id', 'asset_purpose') if key in payload}
        self.asset_state_destination(db, project_id, destination)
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
            **destination,
        }
        self._validate_asset(db, project_id, data)
        if image_no:
            self._check_image_no_unique(self._image_pool(db, project_id), image_no, [])
        self._check_main_image(db, project_id, main_image, [], own_no=image_no)
        row = self.db.add(db, 'drama_asset', data,
                          status=payload.get('status') or 'active', parent=project_id)
        if data.get('profile_id') and data.get('media_key'):
            self.attach_profile_asset(db, {**data, 'project_id': project_id}, row)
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
        previous = row.data.get('media_key') or ''
        data = {**row.data, 'media_key': obj['key'], 'checksum': obj['checksum'],
                'media_id': '', 'input_name': name, 'mime': mime}
        self.db.change(row, data)
        if data.get('profile_id'):
            self.attach_profile_asset(db, {**data, 'project_id': row.parent}, row)
        if mime.startswith('image/') and previous:
            from .pipeline_images import flag_image_routes
            flag_image_routes(self, db, row.parent, row, previous)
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
        profiles = [profile.data['name'] for profile in self.db.list(db, ASSET_PROFILE_KIND, row.parent)
                    if profile.status != 'deleted'
                    and any(ref.get('asset_id') == asset_id for state in asset_profile_states(db, profile)
                            for field in ('images', 'audio') for ref in state.get(field) or [])]
        kb_refs = self._kb_asset_references(db, row.parent).get(asset_id)
        if prompts or roles or profiles or kb_refs:
            parts = []
            if kb_refs:
                parts.append('知识中心：' + '、'.join(sorted({x['name'] for x in kb_refs})))
            if prompts:
                parts.append('已绑定的%d条提示词' % len(prompts))
            if roles:
                parts.append('角色：' + '、'.join(name for name in roles if name))
            if profiles:
                parts.append('资产档案：' + '、'.join(profiles))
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

    def list_knowledge(self, db, kind=None, project_id=None, category=None,
                       include_disabled=False):
        rows = alive(self.db.list(db, 'drama_knowledge_item'))
        by_id, by_name = rules.project_maps(self.db, db)
        if kind:
            rows = [x for x in rows if x.data.get('kind') == kind]
        if not include_disabled:
            # 运行时与对外列表默认只给启用条目；维护页显式索取时再带停用。
            rows = [x for x in rows if knowledge_enabled(x.data)]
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
                       ('scope', 'scope_mode', 'categories', 'tasks', 'review_stages',
                        'timing', 'read', 'priority', 'type', 'skill_id', 'files', 'line',
                        'skill_status', 'keywords', 'stage_scope', 'parent_skill_id',
                        'segments', 'enabled'))):
            raise DramaError('INVALID_ARGUMENT', '没有要修改的内容')
        data['revision'] = data.get('revision', 1) + 1
        if (payload.get('save') or data.get('type') == 'skill'
                or data.get('body') != row.data.get('body')):
            saved = data if payload.get('save') or data.get('type') == 'skill' else row.data
            versions, number = knowledge_version(saved, 'save')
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
            'max_segment_seconds': self._profile_segment_limit(payload.get('max_segment_seconds', 10)),
            'chunk_rule': payload.get('chunk_rule') or
                          {'1-5': 1, '6': 2, '7': 2, '8-10': 3},
            'notes': _text(payload.get('notes'), 'notes'),
            'revision': 1,
        }, status=payload.get('status') or 'active')
        return dump(row)

    @staticmethod
    def _profile_segment_limit(value):
        if type(value) is not int or not 1 <= value <= 60:
            raise DramaError('INVALID_ARGUMENT', '生成段上限须为 1～60 的整数秒',
                             field='max_segment_seconds')
        return value

    def update_workflow_profile(self, db, profile_id, payload):
        row = self._profile(db, profile_id)
        self._check_version(row, payload)
        data = {**row.data}
        for key in ('name', 'model', 'stages', 'shared_params', 'chunk_rule', 'notes'):
            if key in payload:
                data[key] = payload[key]
        if 'max_segment_seconds' in payload:
            data['max_segment_seconds'] = self._profile_segment_limit(payload['max_segment_seconds'])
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
        built_ins = [{**row.data, 'kind': row.kind, 'status': row.status,
                      'version': row.version, 'revision': row.version}
                     for row in standard_image_workflow_rows()]
        return built_ins + [{**dump(row), 'retired': image_workflow_retired(row.data)}
                            for row in self.db.list(db, 'drama_image_workflow') if row.status != 'deleted']

    def _image_workflow(self, db, workflow_id):
        if standard_image_workflow(workflow_id) is not None:
            raise DramaError('IMAGE_WORKFLOW_READ_ONLY', '内置生图工作流不能在管理页修改或删除', 409)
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
