# -*- coding: utf-8 -*-
"""审核流程配置（review_flow）与节点资料过滤的验收测试。

覆盖：默认配置解析出 7 条可用线与 14 个可用节点、写提示词建议线禁用；
自定义矩阵/回归次数与顺序；配置非法时启动失败；节点资料开关过滤；
参考文档清单（声明制）的写入校验与审核装入；父子技能展开。
"""
import pytest

from backend.drama.review_flow import (DEFAULT_FLOW, ReviewFlow, default_node,
                                       load_review_flow)
from test_core import client  # noqa: F401
from test_drama_v12 import _review_model, _rule, ok


def test_default_flow_parses_14_usable_nodes():
    flow = DEFAULT_FLOW
    lines = list(flow.enabled_lines())
    assert len(lines) == 7
    assert not flow.line_enabled('写提示词', 'suggestion')
    for stage, line in lines:
        steps = flow.steps(stage, line)
        assert steps, (stage, line)
        kinds = {(step['type'], step['matrix_round']) for step in steps}
        matrix_total = sum(1 for step in steps if step['type'] == 'matrix')
        assert matrix_total == 1
        for kind in ('matrix', 'regression'):
            node = flow.node(stage, line, kind)
            assert node['candidate'] is True
            assert node['issues'] == ('none' if line == 'suggestion'
                                      else 'all' if kind == 'regression' else 'all_split')
            assert node['merge_requests'] == (line == 'rule' and kind == 'regression')


def test_default_flow_step_order_matches_confirmed_sequence():
    """默认跨提交顺序：所有可用阶段/线都是一次矩阵、一次回归。"""
    steps = DEFAULT_FLOW.steps('写剧本', 'rule')
    assert [step['type'] for step in steps] == ['matrix', 'regression']
    assert [step['matrix_round'] for step in steps] == [1, 0]
    prompt_steps = DEFAULT_FLOW.steps('写提示词', 'rule')
    assert [step['type'] for step in prompt_steps] == ['matrix', 'regression']


def test_custom_flow_matrix_and_regression_counts():
    flow = ReviewFlow({
        'version': 2,
        'stages': {'写剧本': {'rule': {'rounds': [
            [{'type': 'matrix', 'round': 1}],
            [{'type': 'matrix', 'round': 2}],
            [{'type': 'matrix', 'round': 3}],
            [{'type': 'regression', 'when': 'open_items'}],
        ]}}},
    }, '测试自定义')
    assert flow.matrix_limit('写剧本') == 3
    assert flow.regression_limit('写剧本', 'rule') == 1
    assert [step['type'] for step in flow.steps('写剧本', 'rule')] == [
        'matrix', 'matrix', 'matrix', 'regression']
    assert flow.version == 2 and flow.policy_hash


def test_custom_flow_regression_first_order():
    flow = ReviewFlow({
        'stages': {'写剧本': {'rule': {'rounds': [
            [{'type': 'regression', 'when': 'open_items'}],
            [{'type': 'matrix', 'round': 1}],
        ]}}},
    }, '测试先回归')
    assert [step['type'] for step in flow.steps('写剧本', 'rule')] == [
        'regression', 'matrix']


def test_invalid_config_reports_stage_line_and_field():
    with pytest.raises(ValueError, match='未知阶段'):
        ReviewFlow({'stages': {'配音': {}}}, 'x')
    with pytest.raises(ValueError, match='写提示词'):
        ReviewFlow({'stages': {'写提示词': {'suggestion': {}}}}, 'x')
    with pytest.raises(ValueError, match='type'):
        ReviewFlow({'stages': {'写剧本': {'rule': {'rounds': [
            [{'type': 'cleanup'}]]}}}}, 'x')
    with pytest.raises(ValueError, match='必须是非负整数'):
        ReviewFlow({'stages': {'写剧本': {'rule': {
            'rounds': [[{'type': 'matrix', 'round': 1}]],
            'thresholds': {'1': {'P0': -1}}}}}}, 'x')
    with pytest.raises(ValueError, match='upstream'):
        ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': {
            'upstream': ['script']}}}}}, 'x')
    with pytest.raises(ValueError, match='candidate'):
        ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': {
            'candidate': False}}}}}, 'x')
    with pytest.raises(ValueError, match='未知字段'):
        ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': {
            'whatever': True}}}}}, 'x')
    with pytest.raises(ValueError, match=' rounds'):
        ReviewFlow({'stages': {'写剧本': {'rule': {'rounds': []}}}}, 'x')


def test_partial_node_config_merges_nested_defaults():
    flow = ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': {
        'project_docs': {'enabled': False}}}}}}, 'x')
    node = flow.node('写剧本', 'rule', 'matrix')
    assert node['project_docs']['enabled'] is False
    assert node['project_docs']['required_reading'] is True
    assert node['project_docs']['scopes'] == ['project']
    manifest = flow.manifest('写剧本', 'rule')
    assert manifest['steps'][0]['project_docs']['required_reading'] is True


def test_unknown_fields_and_threshold_gaps_rejected():
    with pytest.raises(ValueError, match='未知顶层字段'):
        ReviewFlow({'typo': 1}, 'x')
    with pytest.raises(ValueError, match='未知字段'):
        ReviewFlow({'stages': {'写剧本': {'rule': {'typo': 1}}}}, 'x')
    with pytest.raises(ValueError, match='未知字段'):
        ReviewFlow({'stages': {'写剧本': {'rule': {'rounds': [
            [{'type': 'matrix', 'typo': 1}]]}}}}, 'x')
    with pytest.raises(ValueError, match='没有可用阈值'):
        ReviewFlow({'stages': {'写剧本': {'rule': {
            'rounds': [[{'type': 'matrix', 'round': 1}]],
            'thresholds': {'2': {'P0': 0, 'P1': 0, 'P2': 3}}}}}}, 'x')
    with pytest.raises(ValueError, match='未实现'):
        ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': {
            'skills': {'mode': 'all_stage'}}}}}}, 'x')


def test_skipped_regression_consumes_flow_step():
    from types import SimpleNamespace
    from backend.drama.stage_review import StageReviewService
    # 用自定义两轮配置验证：默认已改为一次矩阵、一次回归，但自定义配置仍要能正确推进。
    steps = ReviewFlow({'stages': {'写剧本': {'rule': {'rounds': [
        [{'type': 'matrix', 'round': 1}],
        [{'type': 'regression', 'when': 'open_items', 'on_fail': 'block'},
         {'type': 'matrix', 'round': 2}],
        [{'type': 'regression', 'when': 'open_items'}]]}}}}, 'x').steps('写剧本', 'rule')
    rows = [SimpleNamespace(data={'counted': True, 'matrix_ran': True}),
            SimpleNamespace(data={'counted': True, 'matrix_ran': True,
                                  'flow_steps': [{'type': 'regression',
                                                  'status': 'skipped'}]})]
    matrix_count, regression_count = StageReviewService._flow_counts(rows)
    assert (matrix_count, regression_count) == (2, 1)
    # 两次矩阵都已消费、回归已跳过，下一次应进入末轮回归，而不是回到第二次矩阵前。
    assert StageReviewService._flow_position(steps, matrix_count, regression_count) == 3


def test_missing_stage_uses_defaults_with_warning():
    flow = ReviewFlow({'stages': {}}, 'x')
    assert flow.matrix_limit('导演设计') == 1
    assert flow.node('导演设计', 'rule', 'regression')['rules'] == 'full'


def test_policy_hash_changes_with_thresholds():
    base = ReviewFlow({}, 'a')
    changed = ReviewFlow({'stages': {'写剧本': {'rule': {'thresholds': {
        '1': {'P0': 0, 'P1': 1, 'P2': 3}}}}}}, 'b')
    assert base.policy_hash != changed.policy_hash


def test_node_filter_disables_areas(client):
    stage = client.app.state.stage_reviews
    package = {
        'stage': '写剧本',
        'upstream': [{'kind': 'source', 'content': '原文'}, {'kind': 'handover'}],
        'required': [
            {'kind': 'rule', 'content': '规则'},
            {'kind': 'skill', 'sources': ['used'], 'files': []},
            {'kind': 'skill', 'sources': ['child'], 'files': []},
            {'kind': 'document', 'doc_type': 'setting', 'scope': 'project',
             'required_reading': True, 'content': '必读'},
        ],
        'source_decisions': [{'decision': '改编'}],
        'reads': [{'resource_type': 'knowledge_item', 'content': '读过的规则'}],
        'attachments': [{'kind': 'material'}],
        'asset_requests': [{'kind': 'asset_request'}],
    }
    node = default_node('写剧本', 'rule', 'matrix')
    node['creation_reads'] = False
    node['attachments'] = False
    node['asset_requests'] = False
    filtered = stage._filter_package(package, node)
    assert [item['kind'] for item in filtered['required']] == [
        'rule', 'skill', 'skill', 'document']
    assert filtered['source_decisions'] == package['source_decisions']
    assert 'reads' not in filtered and 'attachments' not in filtered
    assert 'asset_requests' not in filtered

    node['upstream'] = ['handover']
    filtered = stage._filter_package(package, node)
    assert [item['kind'] for item in filtered['upstream']] == ['handover']
    assert 'source_decisions' not in filtered and filtered['missing_note'] is None

    node['skills'] = {'mode': 'none', 'sources': [], 'include_children': False,
                      'revision': 'current', 'trim': 'none'}
    filtered = stage._filter_package(package, node)
    assert all(item['kind'] != 'skill' for item in filtered['required'])

    node['skills'] = {'mode': 'referenced',
                      'sources': ['used', 'stage', 'read', 'segment',
                                  'converted_to_rule'],
                      'include_children': False, 'revision': 'current',
                      'trim': 'flexible_first'}
    filtered = stage._filter_package(package, node)
    # 关闭父子展开：纯子技能被移除。
    assert [item.get('sources') for item in filtered['required']
            if item['kind'] == 'skill'] == [['used']]


def test_node_filter_reaches_the_reviewer_messages(client):
    """节点资料配置要落到真正发给审核员的用户消息，而不只影响资料清单。"""
    from backend.drama.stage_review import build_call_messages, call_plan

    project, first = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '规则线检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'],
                   'scope': ['通用'], 'body': '规则线正文。'})
    ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'project', 'type': 'setting',
        'title': '非必读项目文档', 'draft': '非必读正文。'})
    ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'setting', 'title': '集内资料', 'draft': '集内正文。'})
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'script', 'title': '第01集剧本', 'draft': '第一场。'})
    stage = client.app.state.stage_reviews
    stage.flow = ReviewFlow({'nodes': {'写剧本': {'rule': {
        'matrix': {'project_docs': {'enabled': True, 'required_reading': False,
                                    'scopes': ['project', 'episode']}},
        'regression': {'project_docs': {'enabled': True, 'required_reading': True,
                                        'scopes': ['project']}}}}}}, 'x')
    payload = {'project_id': project['id'], 'episode_id': first['id'],
               'stage': '写剧本', 'document_id': script['id']}
    with client.service.db.transaction() as db:
        package = stage.build(db, payload)['package']

    def messages(node):
        filtered = stage._filter_package(package, node)
        rules = [item for item in filtered['required'] if item['kind'] == 'rule']
        skills = [item for item in filtered['required'] if item['kind'] == 'skill']
        return build_call_messages(filtered, call_plan(rules, skills, 'rule')[0],
                                   line='rule')

    _, matrix_user = messages(stage.flow.node('写剧本', 'rule', 'matrix'))
    assert '第一场。' in matrix_user
    assert '非必读正文。' in matrix_user
    assert '集内正文。' in matrix_user
    _, regression_user = messages(stage.flow.node('写剧本', 'rule', 'regression'))
    assert '第一场。' in regression_user
    assert '非必读正文。' not in regression_user
    assert '集内正文。' not in regression_user


def test_shipped_review_flow_storyboard_upstream_is_director_only():
    """仓库随附配置：转分镜四条节点都只装导演设计，不再装剧本。"""
    flow = load_review_flow({})
    for line in ('rule', 'suggestion'):
        for kind in ('matrix', 'regression'):
            upstream = flow.node('转分镜', line, kind)['upstream']
            assert 'script' not in upstream, (line, kind, upstream)
            assert 'director_design' in upstream, (line, kind, upstream)


def test_package_puts_stable_materials_before_candidate(client):
    """缓存顺序：固定资料在前，候选在后；候选变化不连带冲掉上游和必读资料。"""
    project, first = _review_model(client)
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': first['id'],
        'type': 'script', 'title': '第01集剧本', 'draft': '第一场。'})
    stage = client.app.state.stage_reviews
    with client.service.db.transaction() as db:
        package = stage.build(db, {
            'project_id': project['id'], 'episode_id': first['id'],
            'stage': '写剧本', 'document_id': script['id']})['package']
    keys = list(package.keys())
    assert keys.index('upstream') < keys.index('candidate')
    assert keys.index('required') < keys.index('candidate')
    assert keys.index('project') < keys.index('candidate')
    assert keys.index('candidate') < keys.index('stale_sources')


def test_storyboard_upstream_defaults_to_director_and_follows_config(client):
    """转分镜默认只装导演设计；节点显式配置后才重新装入剧本。"""
    project, first = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '分镜检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '交付前检查',
                   'tasks': ['最后检查'], 'review_stages': ['转分镜'],
                   'scope': ['通用'], 'body': '核对分镜。'})
    ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': first['id'],
        'type': 'script', 'title': '第01集剧本', 'draft': '第一场。'})
    ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': first['id'],
        'type': 'director_design', 'title': '导演设计', 'draft': '观众先看到门。'})
    storyboard = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': first['id'],
        'type': 'storyboard', 'title': '分镜稿', 'draft': '第一段。'})
    payload = {'project_id': project['id'], 'episode_id': first['id'],
               'stage': '转分镜', 'document_id': storyboard['id']}
    preview = ok(client, 'POST', '/stage-reviews/prepare', payload)
    titles = {item.get('title') for item in preview['upstream']
              if item['kind'] == 'document'}
    assert titles == {'导演设计'}

    stage = client.app.state.stage_reviews
    stage.flow = ReviewFlow({'nodes': {'转分镜': {'rule': {
        'matrix': {'upstream': ['script', 'director_design', 'handover']},
        'regression': {'upstream': ['script', 'director_design', 'handover']}}}}}, 'x')
    preview = ok(client, 'POST', '/stage-reviews/prepare', payload)
    titles = {item.get('title') for item in preview['upstream']
              if item['kind'] == 'document'}
    assert titles == {'第01集剧本', '导演设计'}


def test_node_filter_project_docs_by_scope_and_type(client):
    stage = client.app.state.stage_reviews
    package = {
        'stage': '写剧本',
        'upstream': [],
        'required': [
            {'kind': 'document', 'doc_type': 'setting', 'scope': 'project',
             'required_reading': True, 'content': '项目全局必读'},
            {'kind': 'document', 'doc_type': 'research', 'scope': 'project',
             'required_reading': True, 'content': '类型不匹配'},
            {'kind': 'document', 'doc_type': 'script', 'scope': 'episode',
             'required_reading': False, 'content': '集内文档'},
        ],
    }
    node = default_node('写剧本', 'rule', 'matrix')
    node['project_docs']['types'] = ['setting']
    filtered = stage._filter_package(package, node)
    assert [item['doc_type'] for item in filtered['required']
            if item['kind'] == 'document'] == ['setting']

    node['project_docs'] = {'enabled': True, 'required_reading': False,
                            'scopes': ['episode'], 'types': [],
                            'applies_to_stage': True}
    filtered = stage._filter_package(package, node)
    assert [item['scope'] for item in filtered['required']
            if item['kind'] == 'document'] == ['episode']

    node['project_docs'] = {'enabled': False, 'required_reading': True,
                            'scopes': ['project'], 'types': [],
                            'applies_to_stage': True}
    filtered = stage._filter_package(package, node)
    assert all(item['kind'] != 'document' for item in filtered['required'])


def test_declared_reference_docs_flow_into_review(client):
    """参考文档清单（声明制）：声明的文档全文进入资料包；同项目跨集可以引用，跨项目拒绝。"""
    _review_model(client)
    project = ok(client, 'POST', '/projects', {'name': '声明参考剧'})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'], {'no': 1})
    episode2 = ok(client, 'POST', '/projects/%s/episodes' % project['id'], {'no': 2})
    setting = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'type': 'setting', 'title': '项目设定',
        'draft': '世界观设定正文。'})
    other = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode2['id'],
        'type': 'research', 'title': '第二集资料', 'draft': '第二集内容。'})
    # 跨集引用：同项目允许，后面几集可以借鉴前几集已写好的稿。
    cross = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'type': 'script', 'title': '第1集剧本', 'draft': '第一场。',
        'used_documents': [setting['id'], other['id']]})
    assert cross['used_documents'] == [setting['id'], other['id']]
    # 跨项目引用：拒绝。
    other_project = ok(client, 'POST', '/projects', {'name': '别处项目'})
    foreign = ok(client, 'POST', '/documents', {
        'project_id': other_project['id'], 'type': 'setting', 'title': '别的设定',
        'draft': '别处。'})
    resp = client.post('/api/drama/documents', json={
        'project_id': project['id'], 'episode_id': episode['id'],
        'type': 'script', 'title': '第1集剧本二', 'draft': '第一场。',
        'used_documents': [foreign['id']]})
    assert resp.status_code == 409, resp.text
    # 合法声明：同项目、同集与项目全局都允许。
    doc = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'type': 'script', 'title': '第1集剧本', 'draft': '第一场。',
        'used_documents': [setting['id']]})
    assert doc['used_documents'] == [setting['id']]
    # 修改清单：不存在的文档拒绝。
    resp = client.put('/api/drama/documents/%s' % doc['id'], json={
        'used_documents': ['missing-doc']})
    assert resp.status_code == 404, resp.text
    ok(client, 'PUT', '/documents/%s' % doc['id'],
       {'used_documents': [setting['id']]})
    # 组包：声明的文档出现在 reads 区；自动读取的项目文档不再装入。
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'],
                   'scope': ['通用'], 'body': '规则正文。'})
    preview = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': doc['id']})
    assert preview['triggered'] is True, preview
    declared = [item for item in preview['reads'] if item.get('declared')]
    assert [item['resource_id'] for item in declared] == [setting['id']]
    assert any('世界观设定正文' in item['content'] for item in declared)


def test_declared_reference_docs_blocked_without_declaration(client):
    """未声明参考文档时，自动读取的项目文档不再自动带入资料包。"""
    _review_model(client)
    project = ok(client, 'POST', '/projects', {'name': '未声明剧'})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'], {'no': 1})
    ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'type': 'setting', 'title': '项目设定',
        'draft': '世界观设定正文。'})
    doc = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'type': 'script', 'title': '第1集剧本', 'draft': '第一场。'})
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'],
                   'scope': ['通用'], 'body': '规则正文。'})
    # Agent 没有读过任何项目文档，也没有声明参考文档：reads 区应为空。
    preview = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': doc['id']})
    assert preview['triggered'] is True, preview
    assert preview['reads'] == [], preview['reads']


def test_children_expanded_for_parent_skill(client):
    """父子技能：审核组包展开子技能；子技能取当前版本。"""
    _review_model(client)
    project = ok(client, 'POST', '/projects', {'name': '父子技能剧'})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'], {'no': 1})
    ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'type': 'skill', 'skill_id': 'sk-parent',
        'title': '父技能', 'line': 'both', 'stage_scope': ['写剧本'],
        'skill_status': 'enabled', 'body': '父技能正文。'})
    ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'type': 'skill', 'skill_id': 'sk-child',
        'parent_skill_id': 'sk-parent', 'title': '子技能', 'line': 'both',
        'stage_scope': ['写剧本'], 'skill_status': 'enabled',
        'body': '子技能正文。'})
    doc = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'type': 'script', 'title': '第1集剧本', 'draft': '第一场。',
        'used_skills': [{'skill_id': 'sk-parent'}]})
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'],
                   'scope': ['通用'], 'body': '规则正文。'})
    preview = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': doc['id']})
    assert preview['triggered'] is True, preview
    skill_ids = [item.get('skill_id') for item in preview['required']
                 if item.get('kind') == 'skill']
    assert 'sk-parent' in skill_ids and 'sk-child' in skill_ids


def test_custom_flow_run_calls_executes_new_sequence(client):
    """自定义流程：三次矩阵一回归；提交按新序列执行。"""
    stage = client.app.state.stage_reviews
    original = stage.flow
    stage.flow = ReviewFlow({
        'stages': {'写剧本': {'rule': {'rounds': [
            [{'type': 'matrix', 'round': 1}],
            [{'type': 'matrix', 'round': 2}],
            [{'type': 'matrix', 'round': 3}],
            [{'type': 'regression', 'when': 'open_items'}],
        ]}}},
    }, '测试')
    original_open = stage._open_issues
    original_call = stage._call_once
    try:
        stage._open_issues = lambda package: []
        # 矩阵替身：返回一条 P2 问题（阈值内），验证步骤推进与计数。
        stage._call_once = lambda resolved, params, system, user, timeout, **kwargs: {
            'content': '{"issues": [{"severity": "P2", "type": "其他问题", '
                       '"segment": "场一", "location": "x", "problem": "占位问题", '
                       '"fix": "无"}]}',
            'usage': {'total_tokens': 1}, 'finish_reason': 'stop'}
        result = stage._run_calls({'stage': '写剧本'}, [], [], {}, {}, line='rule')
        # 第 1 次提交只跑矩阵1：矩阵通过但未放行，未进入后续矩阵。
        assert result['matrix_ran'] is True and result['released'] is False
        assert result['matrix_round_no'] == 1
        assert result['round_passed'] is True
        assert [step['type'] for step in result['flow_steps']] == ['matrix']
        # 矩阵额度已用尽（3 次矩阵 + 回归已消耗）→ 最终放行。
        result = stage._run_calls({'stage': '写剧本'}, [], [], {}, {}, line='rule',
                                  matrix_count=3, regression_count=1)
        assert result['rounds_exhausted'] is True and result['released'] is True
    finally:
        stage.flow = original
        stage._open_issues = original_open
        stage._call_once = original_call


def test_regression_fail_blocks_same_round_matrix(client):
    """自定义两轮配置下，回归不通过会跳过同轮矩阵；默认已是单轮，不再走这条路径。"""
    stage = client.app.state.stage_reviews
    original_flow = stage.flow
    original_open = stage._open_issues
    original_regression = stage._run_regression
    try:
        stage.flow = ReviewFlow({'stages': {'写剧本': {'rule': {'rounds': [
            [{'type': 'matrix', 'round': 1}],
            [{'type': 'regression', 'when': 'open_items', 'on_fail': 'block'},
             {'type': 'matrix', 'round': 2}],
            [{'type': 'regression', 'when': 'open_items'}]]}}}}, 'x')
        stage._open_issues = lambda package: [
            {'code': 'ISS-000001', 'severity': 'P1', 'problem': '未修',
             'location': '场一'}]
        stage._run_regression = lambda *args, **kwargs: {'status': 'done',
                                                        'rulings': []}
        result = stage._run_calls({'stage': '写剧本'}, [], [], {}, {},
                                  line='rule', matrix_count=1)
        assert result['regression_only'] is True
        assert result['matrix_ran'] is False and result['released'] is False
        assert [step['type'] for step in result['flow_steps']] == ['regression']
    finally:
        stage.flow = original_flow
        stage._open_issues = original_open
        stage._run_regression = original_regression


def test_load_review_flow_uses_file_when_present():
    flow = load_review_flow({})
    assert flow.version == 4
    assert flow.matrix_limit('写剧本') == 1
    assert flow.matrix_limit('导演设计') == 2
    assert [step['type'] for step in flow.steps('导演设计', 'rule')] == [
        'matrix', 'matrix', 'regression']
    assert [step['type'] for step in flow.steps('写提示词', 'rule')] == ['matrix']
    assert not flow.line_enabled('写提示词', 'suggestion')
