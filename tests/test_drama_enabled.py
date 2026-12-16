"""文档与规则启停用：阶段文档拒绝停用、停用后退出 MCP 上下文与审核资料包。"""
import pytest

from test_core import client  # noqa: F401
from test_drama_v12 import _review_model, _rule, ok


def failed(client, method, path, payload=None, params=None):
    response = client.request(method, '/api/drama' + path, json=payload, params=params)
    assert response.status_code >= 400, response.text
    return response.json()


def mcp(client):
    from backend.drama.mcp_api import DramaMcp
    return DramaMcp(client.app.state.service, client.app.state.drama_queue)


def test_stage_document_cannot_be_disabled(client):
    project, first = _review_model(client)
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'script', 'title': '第01集剧本'})
    body = failed(client, 'PUT', '/documents/%s' % script['id'], {
        'version': script['version'], 'revision': script['revision'], 'enabled': False})
    assert '阶段文档' in str(body.get('detail') or body)
    assert ok(client, 'GET', '/documents/%s' % script['id'])['enabled'] is True


def test_disable_setting_document_exits_mcp_and_review(client):
    project, first = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '剧本线检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '规则线正文。'})
    doc = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'project', 'type': 'setting',
        'title': '项目必读设定', 'required_reading': True})
    disabled = ok(client, 'PUT', '/documents/%s' % doc['id'], {
        'version': doc['version'], 'revision': doc['revision'], 'enabled': False})
    assert disabled['enabled'] is False
    assert disabled['enabled_label'] == '已停用'
    # 仍可编辑（改标题），网页列表仍可见
    edited = ok(client, 'PUT', '/documents/%s' % doc['id'], {
        'version': disabled['version'], 'revision': disabled['revision'],
        'title': '停用中的设定'})
    assert edited['title'] == '停用中的设定' and edited['enabled'] is False
    # 网页列表不过滤，带状态标签
    rows = ok(client, 'GET', '/projects/%s/documents' % project['id'])
    assert [(row['title'], row['enabled']) for row in rows] == [('停用中的设定', False)]

    service = client.app.state.service
    with service.db.transaction() as db:
        listed = mcp(client).query(db, {'action': 'list', 'resource': 'document',
                                        'project_id': project['id']})
    assert listed == []
    with service.db.transaction() as db:
        detail = mcp(client).query(db, {'action': 'detail', 'resource': 'document',
                                        'document_id': doc['id']})
    assert detail['enabled'] is False and detail['enabled_label'] == '已停用'
    with service.db.transaction() as db:
        status = mcp(client).query(db, {'resource': 'workflow_status',
                                        'project_id': project['id']})
    assert status['project_documents'] == []

    # 审核必读不再装入（组包层口径保留：停用文档退出资料包）
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'script', 'title': '第01集剧本', 'draft': '第一场。'})
    preview = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': first['id'],
        'stage': '写剧本', 'document_id': script['id']})
    # 业务需求第6节：停用也不恢复多轮，仍走单轮交接。
    assert preview['rounds'] == 1
    # 技术方案第6节：交接编号与 Harness 提供方。
    assert preview['provider'] == 'deepseek_harness'
    assert preview['review_request_id']
    # 业务需求第4节：独立审核一轮，返修原作者自检（交接理由带自检口径）。
    assert '独立审核一轮' in preview['reason'] and '自检' in preview['reason']
    with client.service.db.transaction() as db:
        built = client.app.state.stage_reviews.build(db, {
            'project_id': project['id'], 'episode_id': first['id'],
            'stage': '写剧本', 'document_id': script['id']})
    required_docs = [item for item in built['package']['required']
                     if item['kind'] == 'document' and item.get('role') == 'required']
    assert required_docs == []

    # 重新启用后恢复
    reenabled = ok(client, 'PUT', '/documents/%s' % doc['id'], {
        'version': edited['version'], 'revision': edited['revision'], 'enabled': True})
    assert reenabled['enabled'] is True and reenabled['enabled_label'] == '启用'
    preview = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': first['id'],
        'stage': '写剧本', 'document_id': script['id']})
    # 业务需求第6节：启用恢复后仍是单轮交接，不回退多轮矩阵。
    assert preview['rounds'] == 1
    assert preview['provider'] == 'deepseek_harness'
    with client.service.db.transaction() as db:
        built = client.app.state.stage_reviews.build(db, {
            'project_id': project['id'], 'episode_id': first['id'],
            'stage': '写剧本', 'document_id': script['id']})
    required_docs = [item for item in built['package']['required']
                     if item['kind'] == 'document' and item.get('role') == 'required']
    assert [item['id'] for item in required_docs] == [doc['id']]


def test_declaring_disabled_document_is_rejected(client):
    project, first = _review_model(client)
    ref = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'world', 'title': '世界观补充'})
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'script', 'title': '第01集剧本'})
    ok(client, 'PUT', '/documents/%s' % ref['id'], {
        'version': ref['version'], 'revision': ref['revision'], 'enabled': False})
    body = failed(client, 'PUT', '/documents/%s' % script['id'], {
        'version': script['version'], 'revision': script['revision'],
        'used_documents': [ref['id']]})
    assert '停用' in str(body.get('detail') or body)

    # 已声明后停用：组包时同样拒绝（不触发审核模型）
    ok(client, 'PUT', '/documents/%s' % ref['id'], {
        'version': ok(client, 'GET', '/documents/%s' % ref['id'])['version'],
        'revision': ok(client, 'GET', '/documents/%s' % ref['id'])['revision'],
        'enabled': True})
    ok(client, 'PUT', '/documents/%s' % script['id'], {
        'version': script['version'], 'revision': script['revision'],
        'used_documents': [ref['id']]})
    service = client.app.state.service
    stage = client.app.state.stage_reviews
    from backend.database import Entity
    with service.db.transaction() as db:
        project_row = db.get(Entity, project['id'])
        episode_row = db.get(Entity, first['id'])
        candidate_row = db.get(Entity, script['id'])
        ok(client, 'PUT', '/documents/%s' % ref['id'], {
            'version': ok(client, 'GET', '/documents/%s' % ref['id'])['version'],
            'revision': ok(client, 'GET', '/documents/%s' % ref['id'])['revision'],
            'enabled': False})
        with pytest.raises(Exception) as exc:
            stage._declared_reference_docs(db, candidate_row, project_row, episode_row)
        assert '停用' in str(exc.value)


def test_disable_rule_exits_credentials_and_review(client):
    project, first = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '剧本必读规则', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读', 'tasks': ['写剧本'],
                   'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '规则线正文。'})
    rows = ok(client, 'GET', '/knowledge?project_id=%s' % project['id'])
    rule = next(row for row in rows if row['title'] == '剧本必读规则')
    assert rule['enabled'] is True and rule['enabled_label'] == '启用'

    service = client.app.state.service
    with service.db.transaction() as db:
        creds = mcp(client).query(db, {'action': 'prepare', 'project_id': project['id'],
                                       'episode_id': first['id'], 'stage': '写剧本'})
    assert [item['title'] for item in creds['rules']] == ['剧本必读规则']

    disabled = ok(client, 'PUT', '/knowledge/%s' % rule['id'], {
        'version': rule['version'], 'revision': rule['revision'], 'enabled': False})
    assert disabled['enabled'] is False and disabled['enabled_label'] == '已停用'

    # 运行时不返回停用条目；维护页显式索取时才可见，MCP 详情直接拒绝
    rows = ok(client, 'GET', '/knowledge?project_id=%s' % project['id'])
    assert [row for row in rows if row['id'] == rule['id']] == []
    rows = ok(client, 'GET',
              '/knowledge?project_id=%s&include_disabled=1' % project['id'])
    assert [row['enabled'] for row in rows if row['id'] == rule['id']] == [False]
    with service.db.transaction() as db:
        assert mcp(client).query(db, {'action': 'list', 'resource': 'knowledge_item',
                                      'project_id': project['id']}) == []
        with pytest.raises(Exception) as caught:
            mcp(client).query(db, {'action': 'detail', 'resource': 'knowledge_item',
                                   'knowledge_id': rule['id']})
    assert getattr(caught.value, 'code', '') == 'RULE_DISABLED'
    with service.db.transaction() as db:
        creds = mcp(client).query(db, {'action': 'prepare', 'project_id': project['id'],
                                       'episode_id': first['id'], 'stage': '写剧本'})
    assert creds['rules'] == []

    # 审核组包不再装入
    stage = client.app.state.stage_reviews
    from backend.database import Entity
    with service.db.transaction() as db:
        project_row = db.get(Entity, project['id'])
        rules, skills = stage._rules(db, project_row, '写剧本', 'rule')
    assert rules == []

    # 重新启用恢复
    ok(client, 'PUT', '/knowledge/%s' % rule['id'], {
        'version': disabled['version'], 'revision': disabled['revision'],
        'enabled': True})
    with service.db.transaction() as db:
        project_row = db.get(Entity, project['id'])
        rules, skills = stage._rules(db, project_row, '写剧本', 'rule')
    assert [row.id for row in rules] == [rule['id']]


def test_skill_rejects_enabled_toggle(client):
    project, first = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '测试技能', 'type': 'skill', 'skill_id': 'test-skill',
                   'line': 'both', 'stage_scope': ['写剧本'], 'body': '技能正文。',
                   'keywords': [], 'files': []})
    rows = ok(client, 'GET', '/knowledge?project_id=%s' % project['id'])
    skill = next(row for row in rows if row.get('skill_id') == 'test-skill')
    body = failed(client, 'PUT', '/knowledge/%s' % skill['id'], {
        'version': skill['version'], 'revision': skill['revision'], 'enabled': False})
    assert 'skill_status' in str(body.get('detail') or body)


def test_mcp_toggle_needs_no_rule_credentials_and_rejects_stage_document(client):
    project, first = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '剧本必读规则', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读', 'tasks': ['写剧本'],
                   'review_stages': ['写剧本'], 'scope': ['通用'], 'body': '规则正文。'})
    doc = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'project', 'type': 'setting',
        'title': '项目设定'})
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'script', 'title': '第01集剧本', 'draft': '第一场。'})
    service = client.app.state.service
    client_mcp = mcp(client)

    # 仅启停用不要求创作前必读凭证，返回摘要带启用状态
    with service.db.transaction() as db:
        result = client_mcp.write(db, {'action': 'edit_document', 'document_id': doc['id'],
                                       'version': doc['version'],
                                       'revision': doc['revision'], 'enabled': False})
    assert (result['enabled'], result['enabled_label']) == (False, '已停用')

    # 阶段文档停用：给“阶段文档不可停用”的精确提示，而不是规则未读
    from backend.drama.service import DramaError
    with service.db.transaction() as db:
        with pytest.raises(DramaError) as exc:
            client_mcp.write(db, {'action': 'edit_document', 'document_id': script['id'],
                                  'version': script['version'],
                                  'revision': script['revision'], 'enabled': False})
    assert '阶段文档' in exc.value.message


def test_legacy_document_defaults_to_enabled(client):
    project, first = _review_model(client)
    with client.service.db.transaction() as db:
        row = client.service.db.add(db, 'drama_document', {
            'project_id': project['id'], 'episode_id': first['id'],
            'type': 'setting', 'title': '旧文档', 'draft': '正文',
            'revision': 1, 'version_no': 0, 'versions': [], 'archived': False,
        }, 'draft', parent=first['id'])
    fetched = ok(client, 'GET', '/documents/%s' % row.id)
    assert fetched['enabled'] is True and fetched['enabled_label'] == '启用'
