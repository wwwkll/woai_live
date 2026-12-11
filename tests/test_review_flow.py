# -*- coding: utf-8 -*-
"""审核流程节点资料配置（review_flow）的验收测试。

覆盖：默认解析出 7 条可用线与 14 个可用节点、写提示词建议线禁用；
配置非法时启动失败；节点资料开关过滤；节点局部配置与默认值合并；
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
        for kind in ('matrix', 'regression'):
            node = flow.node(stage, line, kind)
            assert node['candidate'] is True
            assert node['issues'] == ('none' if line == 'suggestion'
                                      else 'all' if kind == 'regression' else 'all_split')
            assert node['merge_requests'] == (line == 'rule' and kind == 'regression')


def test_default_node_matrix_regression_defaults():
    matrix = default_node('写剧本', 'rule', 'matrix')
    regression = default_node('写剧本', 'rule', 'regression')
    assert matrix['rules'] == 'segment' and regression['rules'] == 'full'
    assert matrix['previous_round_issues'] is True
    assert regression['previous_round_issues'] is False
    suggestion = default_node('写剧本', 'suggestion', 'matrix')
    assert suggestion['issues'] == 'none' and suggestion['suggestions'] == 'all'


def test_invalid_config_reports_stage_line_and_field():
    with pytest.raises(ValueError, match='未知阶段'):
        ReviewFlow({'nodes': {'配音': {}}}, 'x')
    with pytest.raises(ValueError, match='写提示词'):
        ReviewFlow({'nodes': {'写提示词': {'suggestion': {}}}}, 'x')
    with pytest.raises(ValueError, match='未知顶层字段'):
        ReviewFlow({'typo': 1}, 'x')
    with pytest.raises(ValueError, match='未知顶层字段'):
        ReviewFlow({'stages': {}}, 'x')
    with pytest.raises(ValueError, match='version'):
        ReviewFlow({'version': '4'}, 'x')
    with pytest.raises(ValueError, match='nodes 必须是对象'):
        ReviewFlow({'nodes': 'x'}, 'x')
    with pytest.raises(ValueError, match='nodes.写剧本 必须是对象'):
        ReviewFlow({'nodes': {'写剧本': []}}, 'x')
    with pytest.raises(ValueError, match='未知审核线'):
        ReviewFlow({'nodes': {'写剧本': {'other': {}}}}, 'x')
    with pytest.raises(ValueError, match='必须是对象'):
        ReviewFlow({'nodes': {'写剧本': {'rule': 'x'}}}, 'x')
    with pytest.raises(ValueError, match='必须是对象'):
        ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': 'x'}}}}, 'x')
    with pytest.raises(ValueError, match='upstream'):
        ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': {
            'upstream': ['script']}}}}}, 'x')
    with pytest.raises(ValueError, match='candidate'):
        ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': {
            'candidate': False}}}}}, 'x')
    with pytest.raises(ValueError, match='未知字段'):
        ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': {
            'whatever': True}}}}}, 'x')


def test_partial_node_config_merges_nested_defaults():
    flow = ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': {
        'project_docs': {'enabled': False}}}}}}, 'x')
    node = flow.node('写剧本', 'rule', 'matrix')
    assert node['project_docs']['enabled'] is False
    assert node['project_docs']['required_reading'] is True
    assert node['project_docs']['scopes'] == ['project']
    skills = flow.node('写剧本', 'rule', 'regression')
    assert skills['skills']['mode'] == 'referenced'
    assert skills['skills']['trim'] == 'flexible_first'


def test_unimplemented_skill_options_rejected():
    with pytest.raises(ValueError, match='未实现'):
        ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': {
            'skills': {'mode': 'all_stage'}}}}}}, 'x')
    with pytest.raises(ValueError, match='未实现'):
        ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': {
            'skills': {'revision': 'referenced_first'}}}}}}, 'x')
    with pytest.raises(ValueError, match='skills.mode'):
        ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': {
            'skills': {'mode': 'whatever'}}}}}}, 'x')
    with pytest.raises(ValueError, match='project_docs.scopes'):
        ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': {
            'project_docs': {'scopes': ['other']}}}}}}, 'x')


def test_empty_nodes_uses_all_defaults():
    flow = ReviewFlow({}, 'x')
    assert flow.node('导演设计', 'rule', 'regression')['rules'] == 'full'
    assert flow.node('写剧本', 'rule', 'matrix')['upstream'] == ['source', 'handover']
    assert flow.node('转分镜', 'rule', 'matrix')['upstream'] == ['director_design', 'handover']


def test_policy_hash_changes_with_nodes():
    base = ReviewFlow({}, 'a')
    same = ReviewFlow({}, 'b')
    assert base.policy_hash == same.policy_hash
    changed = ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': {
        'project_docs': {'enabled': False}}}}}}, 'c')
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
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'script', 'title': '第01集剧本', 'draft': '第一场。'})
    ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'director_design', 'title': '导演设计', 'draft': '观众先看到门。'})
    storyboard = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'storyboard', 'title': '分镜稿', 'draft': '第一段。'})
    payload = {'project_id': project['id'], 'episode_id': first['id'],
               'stage': '转分镜', 'document_id': storyboard['id']}
    preview = ok(client, 'POST', '/stage-reviews/prepare', payload)
    # 业务需求第6节：单轮，不再返回多轮矩阵回归包。
    assert preview['provider'] == 'deepseek_harness' and preview['rounds'] == 1
    assert preview['review_request_id']
    # 上游默认口径与节点覆盖在组包层保留：用共用组包入口验证。
    with client.service.db.transaction() as db:
        built = client.app.state.stage_reviews.build(db, payload)['package']
    titles = {item.get('title') for item in built['upstream']
              if item['kind'] == 'document'}
    assert titles == {'导演设计'}

    stage = client.app.state.stage_reviews
    stage.flow = ReviewFlow({'nodes': {'转分镜': {'rule': {
        'matrix': {'upstream': ['script', 'director_design', 'handover']},
        'regression': {'upstream': ['script', 'director_design', 'handover']}}}}}, 'x')
    preview = ok(client, 'POST', '/stage-reviews/prepare', payload)
    assert preview['provider'] == 'deepseek_harness' and preview['rounds'] == 1
    with client.service.db.transaction() as db:
        built = client.app.state.stage_reviews.build(db, payload)['package']
    titles = {item.get('title') for item in built['upstream']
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
        'type': 'script', 'title': '第1集剧本', 'draft': '第一场。',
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
    # 业务需求第6节：单轮交接，不再透出资料包。
    assert preview['provider'] == 'deepseek_harness' and preview['rounds'] == 1
    assert preview['review_request_id']
    # 声明的文档进组包 reads 区：在组包层验证。
    with client.service.db.transaction() as db:
        package = client.app.state.stage_reviews.build(db, {
            'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写剧本', 'document_id': doc['id']})['package']
    declared = [item for item in package['reads'] if item.get('declared')]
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
    # Agent 没有读过任何项目文档，也没有声明参考文档：组包 reads 区应为空。
    preview = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': doc['id']})
    # 业务需求第6节：单轮交接，不再透出资料包。
    assert preview['provider'] == 'deepseek_harness' and preview['rounds'] == 1
    with client.service.db.transaction() as db:
        package = client.app.state.stage_reviews.build(db, {
            'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写剧本', 'document_id': doc['id']})['package']
    assert package['reads'] == [], package['reads']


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
        'type': 'script', 'title': '第01集剧本', 'draft': '第一场。',
        'used_skills': [{'skill_id': 'sk-parent'}]})
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'],
                   'scope': ['通用'], 'body': '规则正文。'})
    preview = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': doc['id']})
    # 业务需求第6节：单轮交接，不再透出资料包。
    assert preview['provider'] == 'deepseek_harness' and preview['rounds'] == 1
    # 父子技能展开在组包层保留：在组包层验证。
    with client.service.db.transaction() as db:
        package = client.app.state.stage_reviews.build(db, {
            'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写剧本', 'document_id': doc['id']})['package']
    skill_ids = [item.get('skill_id') for item in package['required']
                 if item.get('kind') == 'skill']
    assert 'sk-parent' in skill_ids and 'sk-child' in skill_ids


def test_load_review_flow_uses_file_when_present():
    flow = load_review_flow({})
    assert flow.version == 4
    assert flow.policy_hash
    assert not flow.line_enabled('写提示词', 'suggestion')
    upstream = flow.node('转分镜', 'rule', 'matrix')['upstream']
    assert upstream == ['director_design', 'handover']
