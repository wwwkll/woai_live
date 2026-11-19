"""审核流程策略：加载并校验 config/review-flow.json，解析阶段/线/轮次/步骤与节点资料。

流程配置是审核口径的唯一定义处：矩阵与回归的次数、顺序、每轮阈值、放行口径，
以及每个审核节点（阶段×线×矩阵/回归）装入哪些资料，都从这里读；审核服务不再
写死次数、顺序和阈值。没有配置文件时使用内置默认值（与 v1.6 改造前的现行行为
一致），并在启动日志说明；文件存在但校验失败时抛出 ValueError，启动直接失败，
不静默回退。配置只在启动时读取一次，不做运行时热加载；进行中的审核使用提交
时冻结的配置版本与哈希。

默认流程（跨提交）：写剧本/导演设计/转分镜两条线均为“矩阵1；回归→矩阵2；回归”，
矩阵 2 次、回归最多 2 次；写提示词规则线为“矩阵1；回归”，写提示词建议线产品层
禁用，配置中出现即报错。规则线按 P0/P1/P2 阈值判定（第 1 轮严格、第 2 轮放宽），
建议线只按 P0 未确认阻断；放行默认只阻断 P0，未关闭的 P1/P2 写入放行清单。
"""
import hashlib
import json

from ..config import project_path

STAGES = ('写剧本', '导演设计', '转分镜', '写提示词')
LINES = ('rule', 'suggestion')
STEP_TYPES = ('matrix', 'regression')
PROMPT_STAGE = '写提示词'
JUDGES = ('thresholds', 'p0_pending')
SEVERITIES = ('P0', 'P1', 'P2')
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

STRICT_LIMITS = {'P0': 0, 'P1': 0, 'P2': 3}
RELAXED_LIMITS = {'P0': 0, 'P1': 1, 'P2': 4}


def default_rounds(stage, line):
    """默认跨提交步骤表：三阶段两线为矩阵1；回归→矩阵2；回归，写提示词规则线为矩阵1；回归。"""
    if stage == PROMPT_STAGE:
        if line == 'suggestion':
            return None  # 产品层禁用，不出现在默认配置
        return [[{'type': 'matrix', 'round': 1}],
                [{'type': 'regression', 'when': 'open_items'}]]
    return [
        [{'type': 'matrix', 'round': 1}],
        [{'type': 'regression', 'when': 'open_items', 'on_fail': 'block'},
         {'type': 'matrix', 'round': 2}],
        [{'type': 'regression', 'when': 'open_items'}],
    ]


def default_thresholds(stage, line):
    """规则线阈值：矩阵第 1 轮严格、第 2 轮放宽；建议线不按阈值判定。"""
    if line == 'suggestion':
        return {}
    if stage == PROMPT_STAGE:
        return {'1': dict(STRICT_LIMITS)}
    return {'1': dict(STRICT_LIMITS), '2': dict(RELAXED_LIMITS)}


def default_release():
    return {'blocking': ['P0'], 'record': ['P1', 'P2']}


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


def _validate_steps(where, rounds):
    if not isinstance(rounds, list) or not rounds:
        _fail('%s 的 rounds 必须是非空数组' % where)
    matrix_total = 0
    for round_index, round_steps in enumerate(rounds):
        if not isinstance(round_steps, list) or not round_steps:
            _fail('%s 第 %d 轮步骤必须是非空数组' % (where, round_index + 1))
        for step_index, step in enumerate(round_steps):
            if not isinstance(step, dict):
                _fail('%s 第 %d 轮第 %d 步必须是对象' % (where, round_index + 1, step_index + 1))
            step_type = step.get('type')
            unknown_step = [key for key in step
                            if key not in ('type', 'when', 'on_fail', 'round')]
            if unknown_step:
                _fail('%s 第 %d 轮第 %d 步含未知字段 %s；只允许 type、when、on_fail、round'
                      % (where, round_index + 1, step_index + 1, unknown_step))
            if step_type not in STEP_TYPES:
                _fail('%s 第 %d 轮第 %d 步 type 只能是 matrix 或 regression'
                      % (where, round_index + 1, step_index + 1))
            if step_type == 'matrix':
                matrix_total += 1
                round_no = step.get('round')
                if round_no is not None and (not isinstance(round_no, int)
                                             or isinstance(round_no, bool) or round_no < 1):
                    _fail('%s 第 %d 轮矩阵步骤 round 必须是正整数'
                          % (where, round_index + 1))
            else:
                when = step.get('when', 'open_items')
                if when not in ('always', 'open_items'):
                    _fail('%s 回归步骤 when 只能是 always 或 open_items' % where)
                on_fail = step.get('on_fail', 'block')
                if on_fail not in ('continue', 'block'):
                    _fail('%s 回归步骤 on_fail 只能是 continue 或 block' % where)
    if matrix_total == 0:
        # 只配置回归：允许，但明确提示该线只能验收历史事项，不能发现新问题。
        import logging
        logging.getLogger('drama.review_flow').warning(
            '%s 只配置了回归、没有矩阵：该线只能验收历史事项，不能发现新问题', where)
    return matrix_total


def _validate_thresholds(where, judge, thresholds):
    if judge == 'p0_pending':
        if thresholds:
            _fail('%s judge=p0_pending（建议线）不应配置 thresholds' % where)
        return
    for key, limits in (thresholds or {}).items():
        if not str(key).isdigit() or int(key) < 1:
            _fail('%s thresholds 键必须是矩阵轮次正整数字符串：%s' % (where, key))
        if not isinstance(limits, dict):
            _fail('%s thresholds[%s] 必须是对象' % (where, key))
        for sev in SEVERITIES:
            value = limits.get(sev)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                _fail('%s thresholds[%s].%s 必须是非负整数' % (where, key, sev))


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


class LineFlow:
    """一个“阶段×线”的流程：跨提交步骤表、判定方式、阈值与放行口径。"""

    def __init__(self, stage, line, config):
        self.stage = stage
        self.line = line
        self.judge = config.get('judge', 'p0_pending' if line == 'suggestion'
                                else 'thresholds')
        if self.judge not in JUDGES:
            _fail('%s·%s 的 judge 只能是 thresholds 或 p0_pending' % (stage, line))
        raw_rounds = config.get('rounds', 'missing')
        if raw_rounds == 'missing' or raw_rounds is None:
            self.rounds = default_rounds(stage, line)
        else:
            self.rounds = raw_rounds
        if self.rounds is None:
            _fail('写提示词不建议配置 suggestion 线：建议库不接受写提示词阶段的建议')
        self.matrix_total = _validate_steps('%s·%s' % (stage, line), self.rounds)
        self.thresholds = config.get('thresholds',
                                     default_thresholds(stage, line)) or {}
        _validate_thresholds('%s·%s' % (stage, line), self.judge, self.thresholds)
        release = config.get('release') or default_release()
        if (not isinstance(release, dict)
                or not isinstance(release.get('blocking'), list)
                or any(item not in SEVERITIES for item in release['blocking'])):
            _fail('%s·%s 的 release.blocking 只能包含 P0、P1、P2' % (stage, line))
        unknown_release = [key for key in release if key not in ('blocking', 'record')]
        if unknown_release:
            _fail('%s·%s 的 release 含未知字段 %s；只允许 blocking、record'
                  % (stage, line, unknown_release))
        invalid_record = [item for item in release.get('record') or []
                          if item not in SEVERITIES]
        if invalid_record:
            _fail('%s·%s 的 release.record 含未知等级 %s；只允许 P0、P1、P2'
                  % (stage, line, invalid_record))
        self.release = {'blocking': list(release['blocking']),
                        'record': list(release.get('record') or [])}
        self.steps = []
        matrix_seen = 0
        for round_index, round_steps in enumerate(self.rounds):
            for step_index, step in enumerate(round_steps):
                flat = {'type': step['type'], 'round': round_index,
                        'index': step_index,
                        'when': step.get('when', 'open_items'),
                        'on_fail': step.get('on_fail', 'block')}
                if step['type'] == 'matrix':
                    matrix_seen += 1
                    flat['matrix_round'] = step.get('round') or matrix_seen
                else:
                    flat['matrix_round'] = 0
                self.steps.append(flat)
        self.regression_total = sum(1 for step in self.steps
                                    if step['type'] == 'regression')
        if self.judge == 'thresholds' and self.thresholds:
            import logging
            keys = sorted(int(key) for key in self.thresholds if str(key).isdigit())
            matrix_rounds = sorted({step['matrix_round'] for step in self.steps
                                    if step['type'] == 'matrix'})
            missing = [value for value in matrix_rounds
                       if not any(key <= value for key in keys)]
            if missing:
                _fail('%s·%s 的矩阵轮次 %s 没有可用阈值：thresholds 至少要覆盖第一轮矩阵'
                      % (self.stage, self.line, missing))
            uncovered = [value for value in matrix_rounds if value not in keys]
            if uncovered:
                logging.getLogger('drama.review_flow').warning(
                    '%s·%s 的矩阵轮次 %s 未单独配置阈值，沿用前一轮',
                    self.stage, self.line, uncovered)

    def thresholds_for(self, matrix_round):
        """按矩阵轮次取阈值；没有对应配置时沿用最后一个已配置阈值。"""
        if self.judge != 'thresholds':
            return None
        value = self.thresholds.get(str(int(matrix_round or 1)))
        if value is not None:
            return value
        keys = [int(key) for key in self.thresholds if str(key).isdigit()]
        if not keys:
            return None
        usable = [key for key in keys if key <= int(matrix_round or 1)]
        if not usable:
            return None
        return self.thresholds[str(max(usable))]


class ReviewFlow:
    """解析后的审核流程配置；policy_hash 用于冻结与回溯。"""

    def __init__(self, config, source):
        self.source = source
        unknown_top = [key for key in config if key not in ('version', 'stages', 'nodes')]
        if unknown_top:
            _fail('未知顶层字段 %s；只允许 version、stages、nodes' % unknown_top)
        self.version = config.get('version', 1)
        if not isinstance(self.version, int) or isinstance(self.version, bool):
            _fail('version 必须是整数')
        stages_cfg = config.get('stages') or {}
        if not isinstance(stages_cfg, dict):
            _fail('stages 必须是对象')
        unknown = [key for key in stages_cfg if key not in STAGES]
        if unknown:
            _fail('stages 含未知阶段 %s；只允许 %s' % (unknown, list(STAGES)))
        self.stages = {}
        for stage in STAGES:
            line_cfg = stages_cfg.get(stage)
            if line_cfg is None:
                if stage == PROMPT_STAGE:
                    self.stages[stage] = {'rule': LineFlow(stage, 'rule', {})}
                else:
                    self.stages[stage] = {line: LineFlow(stage, line, {})
                                          for line in LINES}
                continue
            if not isinstance(line_cfg, dict):
                _fail('stages.%s 必须是对象' % stage)
            self.stages[stage] = {}
            for line in LINES:
                value = line_cfg.get(line)
                if value is None:
                    if stage == PROMPT_STAGE and line == 'suggestion':
                        continue
                    # 缺少的线用内置默认值补齐并记录，不静默失败。
                    import logging
                    logging.getLogger('drama.review_flow').warning(
                        'stages.%s 缺少 %s 线配置，使用内置默认流程', stage, line)
                    value = {}
                if stage == PROMPT_STAGE and line == 'suggestion':
                    _fail('写提示词不设建议线：stages.写提示词.suggestion 不允许配置')
                if not isinstance(value, dict):
                    _fail('stages.%s.%s 必须是对象' % (stage, line))
                unknown_line = [key for key in value
                                if key not in ('judge', 'rounds', 'thresholds', 'release')]
                if unknown_line:
                    _fail('stages.%s.%s 含未知字段 %s；只允许 judge、rounds、thresholds、release'
                          % (stage, line, unknown_line))
                self.stages[stage][line] = LineFlow(stage, line, value)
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
                if line not in self.stages.get(stage, {}):
                    _fail('nodes.%s.%s 对应的审核线未启用或不存在' % (stage, line))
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
                if line in self.stages.get(stage, {}):
                    yield stage, line

    def line_enabled(self, stage, line):
        return line in self.stages.get(stage, {})

    def line(self, stage, line):
        return self.stages.get(stage, {}).get(line)

    def steps(self, stage, line):
        flow = self.line(stage, line)
        return flow.steps if flow else []

    def matrix_limit(self, stage):
        flow = self.line(stage, 'rule')
        return flow.matrix_total if flow else 0

    def regression_limit(self, stage, line='rule'):
        flow = self.line(stage, line)
        return flow.regression_total if flow else 0

    def thresholds_for(self, stage, line, matrix_round):
        flow = self.line(stage, line)
        return flow.thresholds_for(matrix_round) if flow else None

    def release_blocking(self, stage, line):
        flow = self.line(stage, line)
        return set(flow.release['blocking']) if flow else {'P0'}

    def node(self, stage, line, kind):
        try:
            return self.nodes[stage][line][kind]
        except KeyError:
            # 未知阶段/线（测试替身或异常输入）按默认节点处理，不让组包崩溃。
            return default_node(stage if stage in STAGES else '写剧本',
                                line if line in LINES else 'rule', kind)

    def node_steps(self, stage, line):
        """该阶段该线每个步骤的节点配置，按扁平步骤顺序返回。"""
        flow = self.line(stage, line)
        if not flow:
            return []
        return [(step, self.node(stage, line, step['type'])) for step in flow.steps]

    def canonical(self):
        return {'version': self.version, 'stages': {
            stage: {line: {'judge': flow.judge, 'rounds': flow.rounds,
                           'thresholds': flow.thresholds,
                           'release': flow.release}
                    for line, flow in lines.items()}
            for stage, lines in self.stages.items()}}

    def manifest(self, stage, line):
        """该阶段该线的节点资料说明，写入审核记录便于回溯。"""
        flow = self.line(stage, line)
        if not flow:
            return None
        result = {'judge': flow.judge, 'rounds': len(flow.rounds),
                  'matrix_total': flow.matrix_total,
                  'regression_total': flow.regression_total,
                  'release': flow.release, 'steps': []}
        for step in flow.steps:
            node = self.node(stage, line, step['type'])
            skills = node['skills']
            docs = node['project_docs']
            result['steps'].append({
                'type': step['type'], 'round': step['round'],
                'matrix_round': step['matrix_round'],
                'rules': node['rules'],
                'skills_mode': skills['mode'],
                'skill_sources': skills['sources'],
                'include_children': skills['include_children'],
                'upstream': node['upstream'],
                'project_docs': {'enabled': docs['enabled'],
                                 'required_reading': docs['required_reading'],
                                 'scopes': docs['scopes'],
                                 'types': docs['types']},
                'creation_reads': node['creation_reads'],
                'attachments': node['attachments'],
                'asset_requests': node['asset_requests'],
                'issues': node['issues'], 'suggestions': node['suggestions'],
                'previous_round_issues': node['previous_round_issues'],
                'rule_changes': node['rule_changes'],
                'merge_requests': node['merge_requests'],
            })
        return result


def position_round_step(steps, position):
    """扁平步进位置换算成（轮次下标，轮内步骤下标）；越界返回 (len(rounds), 0)。"""
    if position >= len(steps):
        last = steps[-1] if steps else None
        return ((last['round'] + 1) if last else 0, 0)
    step = steps[position]
    return step['round'], step['index']


def load_review_flow(config):
    """启动时读取审核流程配置；文件缺失用内置默认值，非法配置直接失败。"""
    import logging
    path = project_path(FLOW_FILE)
    if not path.exists():
        flow = ReviewFlow({}, '内置默认（未找到 %s）' % FLOW_FILE)
        logging.getLogger('drama.review_flow').warning(
            '未找到 %s，使用内置默认审核流程（与现行行为一致）', FLOW_FILE)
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
