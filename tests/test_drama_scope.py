"""文档归属（集内 / 项目全局）：服务层、REST、MCP 与审核组包。"""
import pytest

from backend.drama.review_flow import ReviewFlow
from test_core import client  # noqa: F401
from test_drama_v12 import _review_model, _rule, ok


def failed(client, method, path, payload=None, params=None):
    response = client.request(method, '/api/drama' + path, json=payload, params=params)
    assert response.status_code >= 400, response.text
    return response.json()


def two_episodes(client):
    project, first = _review_model(client)
    second = ok(client, 'POST', '/projects/%s/episodes' % project['id'],
                {'title': '第02集', 'no': 2})
    return project, first, second


def test_create_document_scope_and_listing(client):
    project, first, second = two_episodes(client)
    episode_doc = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'setting', 'title': '本集人设'})
    assert (episode_doc['scope'], episode_doc['scope_label']) == ('episode', '集内')
    assert episode_doc['parent'] == first['id']

    project_doc = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'project',
        'type': 'world', 'title': '项目世界观'})
    assert (project_doc['scope'], project_doc['scope_label']) == ('project', '项目全局')
    assert project_doc['episode_id'] == ''
    assert project_doc['parent'] == project['id']

    # 旧前端只传 episode_id：按集内处理
    legacy = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': second['id'],
        'type': 'research', 'title': '第二集调研'})
    assert legacy['scope'] == 'episode' and legacy['episode_id'] == second['id']

    all_docs = ok(client, 'GET', '/projects/%s/documents' % project['id'])
    assert {row['id'] for row in all_docs} == {episode_doc['id'], project_doc['id'], legacy['id']}
    assert {row['scope'] for row in all_docs} == {'episode', 'project'}

    only_project = ok(client, 'GET', '/projects/%s/documents' % project['id'],
                      params={'scope': 'project'})
    assert [row['id'] for row in only_project] == [project_doc['id']]
    only_episode = ok(client, 'GET', '/projects/%s/documents' % project['id'],
                      params={'scope': 'episode'})
    assert {row['id'] for row in only_episode} == {episode_doc['id'], legacy['id']}

    first_docs = ok(client, 'GET', '/episodes/%s/documents' % first['id'])
    assert [row['id'] for row in first_docs] == [episode_doc['id']]
    # 项目详情保持只返回项目全局文档
    detail = ok(client, 'GET', '/projects/%s' % project['id'])
    assert [row['id'] for row in detail['documents']] == [project_doc['id']]

    fetched = ok(client, 'GET', '/documents/%s' % episode_doc['id'])
    assert fetched['scope'] == 'episode' and fetched['scope_label'] == '集内'
    failed(client, 'GET', '/projects/%s/documents' % project['id'],
           params={'scope': 'bad'})


def test_update_document_scope_syncs_parent_and_rejects_conflicts(client):
    project, first, second = two_episodes(client)
    doc = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'project',
        'type': 'setting', 'title': '共享人设'})

    moved = ok(client, 'PUT', '/documents/%s' % doc['id'], {
        'version': doc['version'], 'revision': doc['revision'],
        'scope': 'episode', 'episode_id': second['id']})
    assert moved['scope'] == 'episode' and moved['episode_id'] == second['id']
    assert moved['parent'] == second['id']
    assert [row['id'] for row in ok(client, 'GET', '/episodes/%s/documents' % second['id'])] \
        == [doc['id']]

    back = ok(client, 'PUT', '/documents/%s' % doc['id'], {
        'version': moved['version'], 'revision': moved['revision'], 'scope': 'project'})
    assert back['scope'] == 'project' and back['episode_id'] == ''
    assert back['parent'] == project['id']

    failed(client, 'PUT', '/documents/%s' % doc['id'], {
        'version': back['version'], 'revision': back['revision'],
        'scope': 'project', 'episode_id': first['id']})
    failed(client, 'PUT', '/documents/%s' % doc['id'], {
        'version': back['version'], 'revision': back['revision'], 'scope': 'episode'})
    failed(client, 'PUT', '/documents/%s' % doc['id'], {
        'version': back['version'], 'revision': back['revision'], 'scope': 'bad'})

    # 只改 episode_id 不改 scope：按当前归属（项目全局）拒绝
    failed(client, 'PUT', '/documents/%s' % doc['id'], {
        'version': back['version'], 'revision': back['revision'],
        'episode_id': first['id']})


def test_legacy_document_defaults_to_project_scope(client):
    project, first = _review_model(client)
    with client.service.db.transaction() as db:
        row = client.service.db.add(db, 'drama_document', {
            'project_id': project['id'], 'episode_id': first['id'],
            'type': 'setting', 'title': '旧集内文档', 'draft': '正文',
            'revision': 1, 'version_no': 0, 'versions': [], 'archived': False,
        }, 'draft', parent=first['id'])
        legacy_id = row.id
    fetched = ok(client, 'GET', '/documents/%s' % legacy_id)
    assert (fetched['scope'], fetched['scope_label']) == ('project', '项目全局')
    # 旧文档不会出现在集内视图，可在文档中心改一次归属
    assert ok(client, 'GET', '/episodes/%s/documents' % first['id']) == []
    fixed = ok(client, 'PUT', '/documents/%s' % legacy_id, {
        'version': fetched['version'], 'revision': fetched['revision'],
        'scope': 'episode', 'episode_id': first['id']})
    assert fixed['scope'] == 'episode' and fixed['parent'] == first['id']


def test_director_analysis_requires_episode_scope(client):
    project, first = _review_model(client)
    doc = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'director_analysis', 'title': '导演分析稿'})
    assert doc['type'] == 'director_analysis'
    failed(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'project',
        'type': 'director_analysis', 'title': '错误归属'})
    failed(client, 'PUT', '/documents/%s' % doc['id'], {
        'version': doc['version'], 'revision': doc['revision'], 'scope': 'project'})


def test_mcp_set_document_scope_without_rules_token(client):
    project, first, second = two_episodes(client)
    service = client.app.state.service
    from backend.drama.mcp_api import DramaMcp
    mcp = DramaMcp(service, client.app.state.drama_queue)
    created = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'type': 'script', 'title': '第01集剧本'})
    assert created['scope'] == 'project'

    with service.db.transaction() as db:
        doc = mcp.write(db, {'action': 'set_document_scope',
                             'document_id': created['id'],
                             'scope': 'episode', 'episode_id': first['id'],
                             'expected_version': created['version'],
                             'expected_revision': created['revision']})
    assert doc['scope'] == 'episode' and doc['episode_id'] == first['id']

    with service.db.transaction() as db:
        with pytest.raises(Exception) as exc:
            mcp.write(db, {'action': 'set_document_scope', 'document_id': doc['id'],
                           'scope': 'episode', 'episode_id': second['id'],
                           'expected_version': doc['version'] + 99,
                           'expected_revision': doc['revision']})
        assert 'VERSION_CONFLICT' in str(exc.value) or '版本' in str(exc.value)

    with service.db.transaction() as db:
        moved = mcp.write(db, {'action': 'set_document_scope', 'document_id': doc['id'],
                               'scope': 'episode', 'episode_id': second['id'],
                               'expected_version': doc['version'],
                               'expected_revision': doc['revision']})
    assert moved['scope'] == 'episode' and moved['episode_id'] == second['id']
    assert moved['revision'] == doc['revision'] + 1

    with service.db.transaction() as db:
        listed = mcp.query(db, {'action': 'list', 'resource': 'document',
                                'project_id': project['id'], 'scope': 'episode'})
    assert [row['id'] for row in listed] == [doc['id']]
    assert listed[0]['scope_label'] == '集内'

    with service.db.transaction() as db:
        detail = mcp.query(db, {'action': 'detail', 'resource': 'document',
                                'document_id': doc['id']})
    assert detail['scope'] == 'episode'


def test_required_project_docs_skip_episode_scope(client):
    project, first = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '规则线检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '规则线正文。'})
    project_doc = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'project', 'type': 'setting',
        'title': '项目必读设定', 'required_reading': True})
    ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'setting', 'title': '本集必读设定', 'required_reading': True})
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'script', 'title': '第01集剧本', 'draft': '第一场。'})
    preview = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': first['id'],
        'stage': '写剧本', 'document_id': script['id']})
    # 业务需求第6节：每份稿件只审一轮，不做回归复审 → 单轮断言。
    assert preview['rounds'] == 1
    # 技术方案第6节：存量稿件提交审核返回 Harness 交接编号。
    assert preview['provider'] == 'deepseek_harness'
    assert preview['review_request_id']
    assert preview['target_id'] == script['id']
    assert preview['status'] in ('ready', 'awaiting_harness', 'waiting', 'released')
    # 业务需求第4节：每个审核对象只一轮独立审核，返修后原作者自检放行。
    assert '独立审核一轮' in preview['reason'] and '自检' in preview['reason']
    # 技术方案第6节：同稿重交沿用同一交接（幂等）。
    again = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': first['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert again['review_request_id'] == preview['review_request_id']
    # 业务需求第4节：提交走交接。
    submitted = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': first['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert submitted['status'] == 'awaiting_harness'
    assert submitted['review_request_id'] == preview['review_request_id']
    # 文档归属口径（集内/项目全局过滤）在新链路的组包层保留：prepare 不再透出
    # required，这里用 start_adopted_review 共用的组包入口验证，避免丢需求。
    with client.service.db.transaction() as db:
        built = client.app.state.stage_reviews.build(db, {
            'project_id': project['id'], 'episode_id': first['id'],
            'stage': '写剧本', 'document_id': script['id']})
    required_docs = [item for item in built['package']['required']
                     if item['kind'] == 'document' and item.get('role') == 'required']
    assert [item['id'] for item in required_docs] == [project_doc['id']]
    assert all(item.get('scope') == 'project' for item in required_docs)


def test_create_document_returns_all_validation_errors(client):
    project, first = _review_model(client)
    response = client.post('/api/drama/documents', json={
        'project_id': project['id'], 'type': 'bad_type', 'scope': 'project',
        'episode_id': first['id'], 'enabled': 'yes'})
    assert response.status_code == 400, response.text
    error = response.json()['error']
    fields = {item.get('field') for item in error.get('errors') or []}
    assert {'type', 'episode_id', 'enabled'} <= fields
    assert len(error['errors']) >= 3


def test_legacy_episode_document_counts_as_project_required(client):
    project, first = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '规则线检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'],
                   'scope': ['通用'], 'body': '规则线正文。'})
    with client.service.db.transaction() as db:
        legacy = client.service.db.add(db, 'drama_document', {
            'project_id': project['id'], 'episode_id': first['id'],
            'type': 'setting', 'title': '旧必读设定', 'draft': '旧正文。',
            'revision': 1, 'version_no': 0, 'versions': [], 'archived': False,
            'required_reading': True, 'applies_to': ['写剧本'],
        }, 'draft', parent=first['id'])
        legacy_id = legacy.id
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'script', 'title': '第01集剧本', 'draft': '第一场。'})
    preview = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': first['id'],
        'stage': '写剧本', 'document_id': script['id']})
    # 业务需求第6节：单轮，不再返回多轮矩阵回归包。
    assert preview['rounds'] == 1
    # 技术方案第6节：存量稿件提交审核返回 Harness 交接编号。
    assert preview['provider'] == 'deepseek_harness'
    assert preview['review_request_id']
    # 旧文档默认口径（无 scope 按项目全局）在新链路组包层保留：用共用组包入口验证。
    with client.service.db.transaction() as db:
        built = client.app.state.stage_reviews.build(db, {
            'project_id': project['id'], 'episode_id': first['id'],
            'stage': '写剧本', 'document_id': script['id']})
    required_ids = [item['id'] for item in built['package']['required']
                    if item['kind'] == 'document' and item.get('role') == 'required']
    # 旧文档没有 scope，按项目全局；即使 parent 还挂在集下，也应进入项目必读。
    assert legacy_id in required_ids


def test_legacy_episode_script_not_stage_candidate(client):
    project, first = _review_model(client)
    with client.service.db.transaction() as db:
        legacy = client.service.db.add(db, 'drama_document', {
            'project_id': project['id'], 'episode_id': first['id'],
            'type': 'script', 'title': '旧剧本', 'draft': '第一场。',
            'revision': 1, 'version_no': 0, 'versions': [], 'archived': False,
        }, 'draft', parent=first['id'])
        legacy_id = legacy.id
    response = client.post('/api/drama/stage-reviews/prepare', json={
        'project_id': project['id'], 'episode_id': first['id'],
        'stage': '写剧本', 'document_id': legacy_id})
    assert response.status_code == 400, response.text
    assert '项目级文档' in response.text


def test_node_config_includes_optional_and_episode_docs(client):
    project, first = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '规则线检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'],
                   'scope': ['通用'], 'body': '规则线正文。'})
    optional = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'project', 'type': 'setting',
        'title': '非必读项目文档', 'draft': '非必读正文。'})
    episode_doc = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'setting', 'title': '集内资料', 'draft': '集内正文。'})
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'script', 'title': '第01集剧本', 'draft': '第一场。'})
    stage = client.app.state.stage_reviews
    stage.flow = ReviewFlow({'nodes': {'写剧本': {'rule': {'matrix': {
        'project_docs': {'enabled': True, 'required_reading': False,
                         'scopes': ['project', 'episode']}}}}}}, 'x')
    preview = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': first['id'],
        'stage': '写剧本', 'document_id': script['id']})
    # 业务需求第6节：节点资料放宽也不恢复多轮，仍走单轮交接。
    assert preview['rounds'] == 1
    # 技术方案第6节：交接编号与单轮状态。
    assert preview['provider'] == 'deepseek_harness'
    assert preview['review_request_id']
    assert preview['status'] in ('ready', 'awaiting_harness', 'waiting', 'released')
    # 节点配置（可选+集内文档可进资料区）在组包层保留：用共用组包入口验证。
    with client.service.db.transaction() as db:
        built = client.app.state.stage_reviews.build(db, {
            'project_id': project['id'], 'episode_id': first['id'],
            'stage': '写剧本', 'document_id': script['id']})
    required_ids = {item['id'] for item in built['package']['required']
                    if item['kind'] == 'document' and item.get('role') == 'required'}
    assert {optional['id'], episode_doc['id']} <= required_ids
    assert required_ids == {optional['id'], episode_doc['id']}


def test_required_docs_reach_harness_review_task(client):
    project, first = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '规则线检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'],
                   'scope': ['通用'], 'body': '规则线正文。'})
    doc = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'project', 'type': 'setting',
        'title': '必读设定', 'draft': '必读正文。', 'required_reading': True,
        'applies_to': ['写剧本']})
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': first['id'],
        'type': 'script', 'title': '第01集剧本', 'draft': '第一场。'})
    # 业务需求第2节：首次派给责任人时交付适用规则和必读资料；审核员按任务指定版本查看实际证据。
    from backend.drama.pipeline import load_pipeline
    definition = load_pipeline().export()
    step = next(item for item in definition['steps']
                if item['id'] == definition['production']['script']['review'])
    with client.service.db.transaction() as db:
        existing = {row.data.get('title') for row in client.service.db.list(db, 'drama_knowledge_item')}
        for title in dict.fromkeys(step['rules']):
            if title not in existing:
                existing.add(title)
                client.service.db.add(db, 'drama_knowledge_item',
                                      {'kind': 'rule', 'title': title,
                                       'body': '## 1 全局说明\n\n### 1.6 基础正确性\n查事实。'})
    preview = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': first['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert preview['status'] == 'ready'
    submitted = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': first['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert submitted['status'] == 'awaiting_harness'
    assert submitted['review_request_id'] == preview['review_request_id']
    def mcp(path, payload):
        response = client.post('/api/drama-mcp' + path, json=payload)
        assert response.status_code == 200, (path, response.text)
        return response.json()

    run = mcp('/director-run/start', {
        'stage': 'adopted_review', 'review_request_id': submitted['review_request_id'],
        'author_session_id': 'author-1', 'conversation': 'cov-required'})['data']
    assert run['status'] == 'running', run
    view = mcp('/director-run/%s/snapshot' % run['run_id'],
               {'conversation': 'cov-required'})['data']
    assert view['active'], view
    packet = mcp('/director-run/%s/claim' % run['run_id'], {
        'conversation': 'cov-required', 'task_id': view['active'][0]['task_id']})['data']
    material_id = 'document:required:%s' % doc['id']
    assert material_id in [item['id'] for item in packet['materials']], packet['materials']
    got = mcp('/director-run/%s/material' % run['run_id'], {
        'conversation': 'cov-required', 'task_id': packet['task_id'],
        'agent': packet['agent'], 'material_id': material_id})['data']
    assert got['content'] == '必读正文。', got
