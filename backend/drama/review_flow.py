"""审核流程策略：加载并校验 config/review-flow.json，解析节点资料配置。

节点资料是审核口径的定义处：每个审核节点（阶段×线×矩阵/回归）装入哪些
资料（上游、规则裁剪、Skill、项目文档等），都从这里读；审核服务不再写死
装配口径。老的多轮矩阵/回归、阈值与放行口径已下掉，本文件只保留节点资料
配置。没有配置文件时使用内置默认值，并在启动日志说明；文件存在但校验
失败时抛出 ValueError，启动直接失败，不静默回退。配置只在启动时读取一次，
不做运行时热加载；进行中的审核使用提交时冻结的配置版本与哈希。

新链路仍经 stage_review.build 用 flow.node 取上游、项目文档与 Skill 裁剪，
节点配置必须保持可用。
"""
import hashlib
import json

from ..config import project_path

STAGES = ('写剧本', '导演设计', '转分镜', '写提示词')
LINES = ('rule', 'suggestion')
PROMPT_STAGE = '写提示词'
FLOW_FILE = 'config/review-flow.json'

# 每个阶段允许的上游事实；节点配置不允许装当前阶段不可用的上游。
ALLOWED_UPSTREAM = {
    '写剧本': ('source', 'handover'),
    '导演设计': ('script', 'handover'),
    '转分镜': ('script', 'director_design', 'handover'),
    '写提示词': ('storyboard', 'handover'),
}
DEFAULT_UPSTREAM = {
    '写剧本': ['source', 'handover'],
    '导演设计': ['script', 'handover'],
    '转分镜': ['director_design', 'handover'],
    '写提示词': ['storyboard', 'handover'],
}
SKILL_SOURCES = ('stage', 'used', 'read', 'segment', 'converted_to_rule')
SKILL_TRIMS = ('reference', 'flexible_first', 'none')
RULE_MODES = ('segment', 'full', 'none')
ISSUE_MODES = ('none', 'all', 'all_split')
SUGGESTION_MODES = ('none', 'all')
DOC_SCOPES = ('project', 'episode')


def default_node(stage, line, kind):
    """单个审核节点的资料槽位默认值，与改造前现行装配行为一致。"""
    rule_line = line == 'rule'
    node = {
        'candidate': True,
        'upstream': list(DEFAULT_UPSTREAM[stage]),
        'rules': 'segment' if kind == 'matrix' else 'full',
        'skills': {'mode': 'referenced',
                   'sources': list(SKILL_SOURCES),
                   'include_children': True,
                   'revision': 'current',
                   'trim': 'flexible_first'},
        'project_docs': {'enabled': True, 'required_reading': True,
                         'scopes': ['project'], 'types': [],
                         'applies_to_stage': True},
        'creation_reads': True,
        'attachments': True,
        'asset_requests': True,
        'issues': 'all_split' if kind == 'matrix' else 'all',
        'suggestions': 'none',
        'previous_round_issues': kind == 'matrix',
        'rule_changes': True,
        'merge_requests': False,
    }
    if not rule_line:
        node['issues'] = 'none'
        node['suggestions'] = 'all'
        node['previous_round_issues'] = False
        node['merge_requests'] = False
    if rule_line and kind == 'regression':
        node['merge_requests'] = True
    return node


def default_nodes():
    nodes = {}
    for stage in STAGES:
        for line in LINES:
            if stage == PROMPT_STAGE and line == 'suggestion':
                continue
            nodes[stage] = nodes.get(stage) or {}
            nodes[stage][line] = {kind: default_node(stage, line, kind)
                                  for kind in ('matrix', 'regression')}
    return nodes


def _fail(message):
    raise ValueError('审核流程配置错误：%s' % message)


def _merge_node(base, value):
    """节点配置与默认值合并；skills、project_docs 按字段合并，避免局部配置丢默认项。"""
    merged = {**base, **(value or {})}
    for key in ('skills', 'project_docs'):
        patch = (value or {}).get(key)
        if patch is None or not isinstance(patch, dict):
            continue
        merged[key] = {**base[key], **patch}
    return merged


def _validate_node(where, node, stage):
    allowed_upstream = ALLOWED_UPSTREAM[stage]
    for key, value in node.items():
        if key == 'candidate':
            if value is not True:
                _fail('%s candidate 首版必须为 true（候选全文是审核对象）' % where)
        elif key == 'upstream':
            if not isinstance(value, list):
                _fail('%s upstream 必须是数组' % where)
            for item in value:
                if item not in allowed_upstream:
                    _fail('%s upstream 值 %s 不属于阶段 %s 允许的集合 %s'
                          % (where, item, stage, list(allowed_upstream)))
        elif key == 'rules':
            if value not in RULE_MODES:
                _fail('%s rules 只能是 segment、full 或 none' % where)
        elif key == 'skills':
            if not isinstance(value, dict):
                _fail('%s skills 必须是对象' % where)
            mode = value.get('mode', 'referenced')
            if mode == 'all_stage':
                _fail('%s skills.mode=all_stage 当前版本未实现；只支持 none 或 referenced' % where)
            if mode not in ('none', 'referenced', 'all_stage'):
                _fail('%s skills.mode 只能是 none、referenced 或 all_stage' % where)
            sources = value.get('sources', list(SKILL_SOURCES))
            if not isinstance(sources, list) or any(
                    item not in SKILL_SOURCES for item in sources):
                _fail('%s skills.sources 只能包含 %s' % (where, list(SKILL_SOURCES)))
            if not isinstance(value.get('include_children', True), bool):
                _fail('%s skills.include_children 必须是布尔值' % where)
            if value.get('revision', 'current') == 'referenced_first':
                _fail('%s skills.revision=referenced_first 当前版本未实现；只支持 current' % where)
            if value.get('revision', 'current') not in ('current', 'referenced_first'):
                _fail('%s skills.revision 只能是 current 或 referenced_first' % where)
            if value.get('trim', 'flexible_first') not in SKILL_TRIMS:
                _fail('%s skills.trim 只能是 reference、flexible_first 或 none' % where)
        elif key == 'project_docs':
            if not isinstance(value, dict):
                _fail('%s project_docs 必须是对象' % where)
            scopes = value.get('scopes', ['project'])
            if not isinstance(scopes, list) or any(item not in DOC_SCOPES for item in scopes):
                _fail('%s project_docs.scopes 只能包含 project 或 episode' % where)
            for flag in ('enabled', 'required_reading', 'applies_to_stage'):
                if not isinstance(value.get(flag, True), bool):
                    _fail('%s project_docs.%s 必须是布尔值' % (where, flag))
            if not isinstance(value.get('types', []), list):
                _fail('%s project_docs.types 必须是数组' % where)
        elif key in ('creation_reads', 'attachments', 'asset_requests',
                     'previous_round_issues', 'rule_changes', 'merge_requests'):
            if not isinstance(value, bool):
                _fail('%s %s 必须是布尔值' % (where, key))
        elif key == 'issues':
            if value not in ISSUE_MODES:
                _fail('%s issues 只能是 none、all 或 all_split' % where)
        elif key == 'suggestions':
            if value not in SUGGESTION_MODES:
                _fail('%s suggestions 只能是 none 或 all' % where)
        else:
            _fail('%s 存在未知字段 %s' % (where, key))


class ReviewFlow:
    """解析后的审核流程配置；只保留节点资料，policy_hash 用于冻结与回溯。"""

    def __init__(self, config, source):
        self.source = source
        unknown_top = [key for key in config if key not in ('version', 'nodes')]
        if unknown_top:
            _fail('未知顶层字段 %s；只允许 version、nodes' % unknown_top)
        self.version = config.get('version', 1)
        if not isinstance(self.version, int) or isinstance(self.version, bool):
            _fail('version 必须是整数')
        nodes_cfg = config.get('nodes') or {}
        if not isinstance(nodes_cfg, dict):
            _fail('nodes 必须是对象')
        for stage, lines in nodes_cfg.items():
            if stage not in STAGES:
                _fail('nodes 含未知阶段 %s；只允许 %s' % (stage, list(STAGES)))
            if not isinstance(lines, dict):
                _fail('nodes.%s 必须是对象' % stage)
            for line in lines:
                if line not in LINES:
                    _fail('nodes.%s 含未知审核线 %s；只允许 rule、suggestion' % (stage, line))
                if stage == PROMPT_STAGE and line == 'suggestion':
                    _fail('写提示词不设建议线：nodes.写提示词.suggestion 不允许配置')
        self.nodes = {}
        defaults = default_nodes()
        for stage, line in self.enabled_lines():
            base = defaults[stage][line]
            provided = ((nodes_cfg.get(stage) or {}).get(line) or {})
            if not isinstance(provided, dict):
                _fail('nodes.%s.%s 必须是对象' % (stage, line))
            self.nodes[stage] = self.nodes.get(stage) or {}
            self.nodes[stage][line] = {}
            for kind in ('matrix', 'regression'):
                value = provided.get(kind)
                if value is not None and not isinstance(value, dict):
                    _fail('nodes.%s.%s.%s 必须是对象' % (stage, line, kind))
                merged = _merge_node(base[kind], value)
                _validate_node('nodes.%s.%s.%s' % (stage, line, kind), merged, stage)
                self.nodes[stage][line][kind] = merged
        self.policy_hash = hashlib.sha256(json.dumps(
            self.canonical(), ensure_ascii=False, sort_keys=True,
            default=str).encode('utf-8')).hexdigest()

    # ------------------------------------------------------------ 查询
    def enabled_lines(self):
        for stage in STAGES:
            for line in LINES:
                if stage == PROMPT_STAGE and line == 'suggestion':
                    continue
                yield stage, line

    def line_enabled(self, stage, line):
        if stage == PROMPT_STAGE and line == 'suggestion':
            return False
        return stage in STAGES and line in LINES

    def node(self, stage, line, kind):
        try:
            return self.nodes[stage][line][kind]
        except KeyError:
            # 未知阶段/线（测试替身或异常输入）按默认节点处理，不让组包崩溃。
            return default_node(stage if stage in STAGES else '写剧本',
                                line if line in LINES else 'rule', kind)

    def canonical(self):
        return {'version': self.version, 'nodes': self.nodes}


def load_review_flow(config):
    """启动时读取审核流程配置；文件缺失用内置默认值，非法配置直接失败。"""
    import logging
    path = project_path(FLOW_FILE)
    if not path.exists():
        flow = ReviewFlow({}, '内置默认（未找到 %s）' % FLOW_FILE)
        logging.getLogger('drama.review_flow').warning(
            '未找到 %s，使用内置默认审核节点资料（与现行行为一致）', FLOW_FILE)
        return flow
    try:
        raw = json.loads(path.read_text('utf-8'))
    except ValueError as exc:
        raise ValueError('审核流程配置 %s 不是合法 JSON：%s' % (FLOW_FILE, exc)) from exc
    if not isinstance(raw, dict):
        raise ValueError('审核流程配置 %s 顶层必须是对象' % FLOW_FILE)
    flow = ReviewFlow(raw, str(path))
    logging.getLogger('drama.review_flow').info(
        '已加载审核流程配置 %s（version=%s，hash=%s）',
        FLOW_FILE, flow.version, flow.policy_hash[:12])
    return flow


# 供旧测试与兼容摘要使用的默认流程实例；运行时主流程应使用注入的实例。
DEFAULT_FLOW = ReviewFlow({}, '内置默认')
