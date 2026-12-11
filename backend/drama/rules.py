"""规则按项目“风格与题材”分类匹配，并处理旧项目范围迁移。

分类键只做首尾空白清理后的整段比较；空值不是分类，也不是通用。规则显式区分
通用、指定分类和迁移待确认。同一判断供页面、REST、MCP、技能、必读凭证和审核
组包使用，避免只改选项而匹配仍走旧项目名单。
"""
from datetime import datetime, timedelta, timezone
import hashlib
import logging
import re

from ..database import Entity

TZ = timezone(timedelta(hours=8))
H3_SKILL_ID = 'short-drama-h3-prompt'
STAGE_NAMES = ('写剧本', '导演设计', '转分镜', '写提示词')
SKILL_STAGE_NAMES = {'script': '写剧本', 'director': '导演设计', 'world': '物理世界整理',
                     'storyboard': '转分镜', 'image_plan': '生图', 'image_prepare': '生图',
                     'image_review': '生图', 'video_prompt': '写提示词'}
MODE_GENERAL = 'general'
MODE_CATEGORIES = 'categories'
MODE_PENDING = 'pending_migration'
MODES = (MODE_GENERAL, MODE_CATEGORIES, MODE_PENDING)


def now_iso():
    return datetime.now(TZ).isoformat(timespec='seconds')


def category_key(value):
    """分类键：仅去首尾空白，保留内部空格、标点和大小写。"""
    return str(value or '').strip()


def project_category(project):
    return category_key((project.data or {}).get('style'))


def alive(rows):
    return [row for row in rows if row.status != 'deleted']


def skill_rows(database, db):
    return [row for row in alive(database.list(db, 'drama_knowledge_item'))
            if row.data.get('kind') == 'rule' and row.data.get('type') == 'skill']


def skill_status(row):
    return str(row.data.get('skill_status') or 'enabled')


def skill_stage_scope(row):
    return [stage for stage in row.data.get('stage_scope') or [] if stage]


def skill_stage_matches(row, stage):
    scope = skill_stage_scope(row)
    return not stage or not scope or SKILL_STAGE_NAMES.get(stage, stage) in scope


def visible_skill_rows(database, db, *, project=None, stage=None, category=None, statuses=('enabled',)):
    """Select the same Skill candidates for MCP discovery and Harness task materials."""
    projects = project_maps(database, db)
    for row in skill_rows(database, db):
        if skill_status(row) not in statuses or not skill_stage_matches(row, stage):
            continue
        if project is not None and not applies(row, project, *projects):
            continue
        if category is not None:
            scope = resolve_scope(row, *projects)
            if scope['mode'] != MODE_GENERAL and category_key(category) not in scope['categories']:
                continue
        yield row


def project_maps(database, db):
    rows = alive(database.list(db, 'drama_project'))
    by_id = {row.id: row for row in rows}
    by_name = {str(row.data.get('name') or ''): row for row in rows}
    return by_id, by_name


def category_catalog(database, db):
    """按当前有效项目的风格与题材去重；同名项目共用同一分类。"""
    groups = {}
    for row in alive(database.list(db, 'drama_project')):
        value = project_category(row)
        if not value:
            continue
        item = groups.setdefault(value, {'value': value, 'projects': []})
        item['projects'].append({'id': row.id, 'name': row.data.get('name') or row.id})
    result = []
    for item in groups.values():
        item['count'] = len(item['projects'])
        result.append(item)
    result.sort(key=lambda item: (-item['count'], item['value']))
    return result


def normalize_categories(values):
    result = []
    for item in values or []:
        key = category_key(item)
        if key and key not in result:
            result.append(key)
    return result


def scope_from_legacy(legacy, by_id, by_name):
    """把旧项目范围转换为分类；任何异常项使整条规则待确认，不转通用。"""
    values = [str(item) for item in (legacy or []) if str(item or '').strip()]
    if not values or '通用' in values:
        return {'mode': MODE_GENERAL, 'categories': [], 'legacy_scope': values,
                'issues': []}
    categories, issues = [], []
    for item in values:
        project = by_id.get(item) or by_name.get(item)
        if project is None:
            issues.append({'value': item, 'reason': '原关联项目不存在、已删除或无法识别'})
            continue
        key = project_category(project)
        if not key:
            issues.append({'value': item,
                           'project_id': project.id,
                           'project_name': project.data.get('name'),
                           'reason': '原关联项目未填写风格与题材'})
            continue
        if key not in categories:
            categories.append(key)
    return {
        'mode': MODE_PENDING if issues else MODE_CATEGORIES,
        'categories': categories,
        'legacy_scope': values,
        'issues': issues,
    }


def resolve_scope(row, by_id, by_name):
    """返回规则当前适用范围；旧数据没有新字段时按旧项目范围即时换算。"""
    data = row.data or {}
    mode = data.get('scope_mode')
    if mode in MODES:
        categories = normalize_categories(data.get('categories'))
        if mode == MODE_GENERAL:
            categories = []
        return {
            'mode': mode,
            'categories': categories,
            'legacy_scope': [str(item) for item in (data.get('legacy_scope')
                                                    or data.get('scope') or [])],
            'issues': list(data.get('migration_issues') or []),
        }
    return scope_from_legacy(data.get('scope'), by_id, by_name)


def applies(row, project, by_id=None, by_name=None):
    if project is None:
        return False
    scope = resolve_scope(row, by_id or {}, by_name or {})
    if scope['mode'] == MODE_GENERAL:
        return True
    if scope['mode'] == MODE_CATEGORIES:
        return project_category(project) in scope['categories']
    # 待迁移确认：临时保留原项目读取范围，不扩大为通用，也不使用新绑定绕过。
    legacy = set(scope.get('legacy_scope') or [])
    return project.id in legacy or str(project.data.get('name') or '') in legacy


def is_general(row, by_id=None, by_name=None):
    return resolve_scope(row, by_id or {}, by_name or {})['mode'] == MODE_GENERAL


def is_pending(row, by_id=None, by_name=None):
    return resolve_scope(row, by_id or {}, by_name or {})['mode'] == MODE_PENDING


def scope_public(row, by_id=None, by_name=None):
    scope = resolve_scope(row, by_id or {}, by_name or {})
    mode = scope['mode']
    label = '通用' if mode == MODE_GENERAL else (
        '待迁移确认' if mode == MODE_PENDING else '、'.join(scope['categories']))
    return {
        'scope_mode': mode,
        'categories': scope['categories'],
        'scope_label': label,
        'migration_pending': mode == MODE_PENDING,
        'migration_issues': scope['issues'],
        'legacy_scope': scope['legacy_scope'],
    }


def scope_from_payload(payload, by_id, by_name):
    """解析页面/MCP 写入的分类范围；旧 scope 参数转换成分类并返回升级提示。"""
    from .service import DramaError
    mode = payload.get('scope_mode')
    categories = payload.get('categories')
    if mode is None and categories is not None:
        mode = MODE_CATEGORIES if normalize_categories(categories) else MODE_GENERAL
    if mode is None and 'scope' in payload:
        converted = scope_from_legacy(payload.get('scope'), by_id, by_name)
        return {
            'scope_mode': converted['mode'],
            'categories': converted['categories'],
            'legacy_scope': converted['legacy_scope'],
            'migration_issues': converted['issues'],
            'scope_upgrade_notice': '旧的项目范围已按项目风格与题材转换；'
                                    '请改用适用题材分类，避免按旧项目名单写入',
        }
    if mode is None:
        return None
    if mode == MODE_PENDING:
        raise DramaError('INVALID_ARGUMENT', '待迁移确认只能由系统标记，不能手动写入',
                         field='scope_mode')
    if mode == MODE_GENERAL:
        if normalize_categories(categories):
            raise DramaError('INVALID_ARGUMENT', '通用与指定题材分类不能同时选择',
                             field='categories')
        return {'scope_mode': MODE_GENERAL, 'categories': [],
                'legacy_scope': [], 'migration_issues': []}
    if mode != MODE_CATEGORIES:
        raise DramaError('INVALID_ARGUMENT', 'scope_mode 只能是 general 或 categories',
                         field='scope_mode')
    values = normalize_categories(categories)
    if not values:
        raise DramaError('INVALID_ARGUMENT', '指定题材分类时至少选择一个分类',
                         field='categories')
    return {'scope_mode': MODE_CATEGORIES, 'categories': values,
            'legacy_scope': [], 'migration_issues': []}


def apply_scope(data, scope):
    if scope is None:
        return data
    result = {**data, **scope}
    if scope.get('scope_mode') in (MODE_GENERAL, MODE_CATEGORIES):
        result['migration_issues'] = []
        result['scope_confirmed_at'] = now_iso()
    return result


GLOBAL_SEGMENT = '全局说明'
SEGMENT_PATTERN = re.compile('【([^】]{1,12})段(开始|结束)】')
LETTER_SEGMENT_PATTERN = re.compile('[A-Z]')


def _segment_issue_reason(starts, ends):
    reasons = []
    if len(starts) > 1 or len(ends) > 1:
        reasons.append('标记重复')
    if not starts:
        reasons.append('缺少开始标记')
    if not ends:
        reasons.append('缺少结束标记')
    if starts and ends and not reasons and ends[0] <= starts[0]:
        reasons.append('结束标记必须在开始标记之后')
    return '；'.join(reasons) or '标记异常'


def parse_segments(body):
    """按正文标记解析分段，不按行号做主键。

    只认成对的 `【X段开始】`/`【X段结束】`；`【全局说明开始】`/`【全局说明结束】`
    单独返回，供所有调用作参考。缺结束、重复、嵌套、顺序错误都算异常，页面和
    MCP 据此要求重新校准，不静默忽略。
    """
    found = {}
    for number, line in enumerate((body or '').split('\n'), 1):
        for match in SEGMENT_PATTERN.finditer(line):
            label = match.group(1).strip()
            item = found.setdefault(label, {'starts': [], 'ends': []})
            item['starts' if match.group(2) == '开始' else 'ends'].append(number)
    issues, segments, global_reference = [], [], None
    for label, item in found.items():
        starts, ends = item['starts'], item['ends']
        if label == GLOBAL_SEGMENT:
            if len(starts) == 1 and len(ends) == 1 and ends[0] > starts[0]:
                global_reference = {
                    'label': label, 'title': '全局说明',
                    'start_line': starts[0], 'end_line': ends[0],
                    'start_marker': '【%s开始】' % GLOBAL_SEGMENT,
                    'end_marker': '【%s结束】' % GLOBAL_SEGMENT,
                }
            else:
                issues.append({'label': label,
                               'reason': _segment_issue_reason(starts, ends)})
            continue
        if not LETTER_SEGMENT_PATTERN.fullmatch(label):
            issues.append({'label': label, 'reason': '分段名只能是单个大写字母'})
            continue
        if len(starts) != 1 or len(ends) != 1 or ends[0] <= starts[0]:
            issues.append({'label': label,
                           'reason': _segment_issue_reason(starts, ends)})
            continue
        segments.append({
            'label': label, 'title': label + '段',
            'start_line': starts[0], 'end_line': ends[0],
            'start_marker': '【%s段开始】' % label,
            'end_marker': '【%s段结束】' % label,
        })
    segments.sort(key=lambda item: item['start_line'])
    for index, item in enumerate(segments, 1):
        item['index'] = index
    for position, item in enumerate(segments):
        for later in segments[position + 1:]:
            if later['start_line'] < item['end_line']:
                issues.append({'label': item['label'],
                               'reason': '段内嵌套了 %s 段' % later['label']})
                break
    status = 'invalid' if issues else ('ok' if segments else 'none')
    return {'status': status, 'enabled': status == 'ok' and bool(segments),
            'segments': segments, 'global_reference': global_reference,
            'issues': issues}


def segment_public(body):
    """把分段解析结果附给规则，供页面卡片和矩阵派发使用。"""
    parsed = parse_segments(body)
    markers = [line for line in (body or '').split('\n') if SEGMENT_PATTERN.search(line)]
    digest = (hashlib.sha256('\n'.join(markers).encode('utf-8')).hexdigest()
              if markers else '')
    return {
        'matrix_segments': parsed['segments'],
        'matrix_enabled': parsed['enabled'],
        'segment_status': parsed['status'],
        'segment_issues': parsed['issues'],
        'global_reference': parsed['global_reference'],
        'segment_hash': digest,
        'segments_stale': parsed['status'] == 'invalid',
        'requires_recalibration': parsed['status'] == 'invalid',
    }


def migration_preview(database, db):
    by_id, by_name = project_maps(database, db)
    items = []
    for row in alive(database.list(db, 'drama_knowledge_item')):
        if row.data.get('kind') != 'rule' or row.data.get('scope_mode') in MODES:
            continue
        scope = scope_from_legacy(row.data.get('scope'), by_id, by_name)
        items.append({
            'id': row.id, 'title': row.data.get('title'),
            'type': row.data.get('type'),
            'legacy_scope': scope['legacy_scope'],
            'scope_mode': scope['mode'],
            'categories': scope['categories'],
            'issues': scope['issues'],
            'pending': scope['mode'] == MODE_PENDING,
        })
    return {'items': items, 'count': len(items),
            'pending': sum(1 for item in items if item['pending']),
            'note': '预览不写库；执行迁移可重复运行，不覆盖已保存的新分类。'}


def migrate(database, db):
    """幂等迁移旧项目范围；不重建正文、不删除历史、不覆盖新分类配置。"""
    by_id, by_name = project_maps(database, db)
    migrated, pending, skipped = [], [], 0
    for row in alive(database.list(db, 'drama_knowledge_item')):
        if row.data.get('kind') != 'rule':
            continue
        if row.data.get('scope_mode') in MODES:
            skipped += 1
            continue
        scope = scope_from_legacy(row.data.get('scope'), by_id, by_name)
        data = {**row.data,
                'scope_mode': scope['mode'],
                'categories': scope['categories'],
                'legacy_scope': scope['legacy_scope'],
                'migration_issues': scope['issues'],
                'migrated_at': now_iso()}
        database.change(row, data, row.status)
        item = {'id': row.id, 'title': row.data.get('title'),
                'legacy_scope': scope['legacy_scope'],
                'scope_mode': scope['mode'], 'categories': scope['categories'],
                'issues': scope['issues']}
        (pending if scope['mode'] == MODE_PENDING else migrated).append(item)
    return {'migrated': migrated, 'pending': pending, 'skipped': skipped,
            'migrated_count': len(migrated), 'pending_count': len(pending),
            'skipped_count': skipped}


def migrate_skill_documents(database, db):
    """把 H3 提示词技能改为写提示词必读规则，正文和附属文件原样保留。

    只处理 skill_id 为 short-drama-h3-prompt 的主技能及其直接子技能；
    已转换的记录跳过，重复启动不会重复追加文件或改修订号。
    """
    from .service import knowledge_version
    converted = []
    for row in alive(database.list(db, 'drama_knowledge_item')):
        if row.data.get('kind') != 'rule' or row.data.get('type') != 'skill':
            continue
        skill_id = str(row.data.get('skill_id') or row.id)
        parent_id = str(row.data.get('parent_skill_id') or '')
        if skill_id != H3_SKILL_ID and parent_id != H3_SKILL_ID:
            continue
        body = str(row.data.get('body') or '')
        files = [dict(item) for item in (row.data.get('files') or [])
                 if isinstance(item, dict)]
        additions = []
        for item in files:
            name = str(item.get('name') or '').strip()
            content = str(item.get('content') or '')
            if content:
                additions.append('\n\n## 附：%s\n\n%s' % (name or '子文件', content))
        merged = body.rstrip() + ''.join(additions)
        stages = [value for value in (row.data.get('stage_scope') or [])
                  if value in STAGE_NAMES] or ['写提示词']
        # 只有启用的技能转成必读；草稿或停用保持按需参考，避免迁移把停用内容重新启用。
        timing = ('创作前必读' if str(row.data.get('skill_status') or 'enabled') == 'enabled'
                  else '按需参考')
        versions, number = knowledge_version(
            dict(row.data), 'convert_skill_to_rule')
        data = {**row.data, 'body': merged, 'type': '其他规则', 'line': 'rule',
                'timing': timing, 'tasks': stages, 'review_stages': stages,
                'revision': int(row.data.get('revision') or 1) + 1,
                'versions': versions, 'version_no': number,
                'converted_from_skill': {
                    'skill_id': skill_id, 'title': row.data.get('title'),
                    'revision': row.data.get('revision') or 1,
                    'body': body, 'files': files,
                    'stage_scope': list(row.data.get('stage_scope') or []),
                    'keywords': list(row.data.get('keywords') or []),
                    'skill_status': row.data.get('skill_status') or 'enabled',
                    'parent_skill_id': row.data.get('parent_skill_id') or '',
                    'skill_group_id': row.data.get('skill_group_id') or '',
                    'group_iteration': row.data.get('group_iteration') or 1},
                'converted_at': now_iso()}
        for key in ('files', 'skill_status', 'keywords', 'stage_scope',
                    'parent_skill_id', 'skill_group_id', 'group_iteration'):
            data.pop(key, None)
        # 保留 skill_id 供历史采用清单继续解析；类型已不是 skill，不再进入技能目录。
        data['skill_id'] = skill_id
        database.change(row, data, row.status)
        converted.append({'id': row.id, 'skill_id': skill_id,
                          'title': row.data.get('title'), 'stages': stages})
    if converted:
        logging.getLogger('drama.rules').info(
            'converted skill documents to required rules: %s',
            ', '.join(item['skill_id'] for item in converted))
    return {'converted': converted, 'converted_count': len(converted)}
