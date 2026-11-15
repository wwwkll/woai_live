"""规则按题材分类适用：TC-CAT-01—12。"""
import pathlib
import tempfile

from test_core import client  # noqa: F401  pytest 复用隔离客户端

from backend.database import Entity


def call(client, method, path, payload=None, params=None):
    return client.request(method, '/api/drama' + path, json=payload, params=params)


def ok(client, method, path, payload=None, params=None):
    response = call(client, method, path, payload, params)
    assert response.status_code == 200, (path, response.text)
    data = response.json()
    assert data['ok'], data
    return data['data']


def failed(client, method, path, payload=None):
    response = call(client, method, path, payload)
    assert response.status_code >= 400, response.text
    return response.json()


def project(client, name, style=''):
    return ok(client, 'POST', '/projects', {'name': name, 'style': style})


def rule(client, title, mode='general', categories=None, tasks=None, body=None,
         timing='创作前必读'):
    return ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'type': '其他规则', 'title': title,
        'body': body or (title + '正文'), 'tasks': tasks or ['写剧本'],
        'timing': timing, 'scope_mode': mode,
        'categories': categories or []})


def skill(client, title, skill_id, mode='general', categories=None):
    return ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'type': 'skill', 'title': title, 'skill_id': skill_id,
        'body': '# ' + title, 'tasks': [], 'timing': '创作前必读',
        'scope_mode': mode, 'categories': categories or [],
        'files': [{'name': 'README.md', 'content': '子文件内容'}]})


def visible(client, project_id):
    return ok(client, 'GET', '/knowledge', params={'project_id': project_id})


def mcp(client, method, payload):
    response = client.post('/api/drama-mcp/' + method, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def mcp_upload(client, text, **payload):
    """四阶段正文只能整篇上传：先写本机临时文件再调用 upload_document。"""
    path = pathlib.Path(tempfile.mkdtemp()) / 'body.md'
    path.write_text(text, encoding='utf-8')
    return mcp(client, 'write', {'action': 'upload_document',
                                 'file_path': str(path), **payload})


def old_rule(client, title, scope, body='旧正文'):
    with client.service.db.transaction() as db:
        row = client.service.db.add(db, 'drama_knowledge_item', {
            'kind': 'rule', 'type': '其他规则', 'title': title, 'body': body,
            'scope': scope, 'tasks': ['写剧本'], 'timing': '创作前必读',
            'read': 'full', 'priority': 1, 'revision': 1, 'versions': [],
        }, 'active')
        return row.id


def review_model(client):
    service = client.post('/api/llm/services', json={
        'name': '审核服务', 'provider': 'deepseek',
        'endpoint': 'https://api.deepseek.com', 'api_key': 'test-key'}).json()['data']
    model = client.post('/api/llm/services/%s/models' % service['id'], json={
        'provider_model_id': 'category-review', 'name': '分类审核',
        'context_tokens': 200000, 'max_output_tokens': 8000}).json()['data']
    with client.service.db.transaction() as db:
        row = db.get(Entity, model['id'])
        client.service.db.change(row, {**row.data, 'verified': True}, 'active')
    response = client.put('/api/llm/bindings/review', json={
        'service_id': service['id'], 'model_id': model['id'],
        'params': {'timeout_seconds': 60, 'max_output_tokens': 8000,
                   'context_tokens': 200000}})
    assert response.status_code == 200, response.text


class Reviewer:
    def review(self, package):
        return {'issues': [], 'reasons': []}


def test_tc_cat_01_same_category_shared(client):
    jia = project(client, '甲剧', '喜剧')
    yi = project(client, '乙剧', '喜剧')
    bing = project(client, '丙剧', '文艺')
    comedy = rule(client, '喜剧规则', 'categories', ['喜剧'])
    catalog = ok(client, 'GET', '/categories')
    values = {item['value']: item for item in catalog}
    assert values['喜剧']['count'] == 2 and len(values['喜剧']['projects']) == 2
    assert '喜剧' in values
    assert [row['id'] for row in visible(client, jia['id'])] == [comedy['id']]
    assert [row['id'] for row in visible(client, yi['id'])] == [comedy['id']]
    assert visible(client, bing['id']) == []
    ding = project(client, '丁剧', '喜剧')
    assert [row['id'] for row in visible(client, ding['id'])] == [comedy['id']]
    assert jia['id'] != yi['id']


def test_tc_cat_02_trim_and_exact_match(client):
    project(client, '甲', ' 喜剧 ')
    project(client, '乙', '喜剧')
    project(client, '丙', '奇幻喜剧')
    project(client, '丁', '文艺/悬疑')
    catalog = ok(client, 'GET', '/categories')
    values = {item['value']: item['count'] for item in catalog}
    assert values['喜剧'] == 2
    assert values['奇幻喜剧'] == 1 and values['文艺/悬疑'] == 1
    comedy = rule(client, '喜剧规则', 'categories', ['喜剧'])
    assert ok(client, 'GET', '/knowledge', params={'category': '喜剧'})[0]['id'] == comedy['id']
    assert ok(client, 'GET', '/knowledge', params={'category': '奇幻喜剧'}) == []
    mystery = rule(client, '悬疑规则', 'categories', ['文艺/悬疑'])
    assert [row['id'] for row in ok(client, 'GET', '/knowledge',
                                    params={'category': '文艺/悬疑'})] == [mystery['id']]


def test_tc_cat_03_empty_category_and_exclusive_scope(client):
    empty = project(client, '空分类剧', '   ')
    project(client, '喜剧剧', '喜剧')
    general = rule(client, '通用规则')
    comedy = rule(client, '喜剧规则', 'categories', ['喜剧'])
    rows = visible(client, empty['id'])
    assert [row['id'] for row in rows] == [general['id']]
    assert comedy['id'] not in [row['id'] for row in rows]
    both = failed(client, 'POST', '/knowledge', {
        'kind': 'rule', 'title': '冲突规则', 'body': '正文',
        'scope_mode': 'general', 'categories': ['喜剧']})
    assert both['error']['code'] == 'INVALID_ARGUMENT'
    blank = failed(client, 'POST', '/knowledge', {
        'kind': 'rule', 'title': '空分类规则', 'body': '正文',
        'scope_mode': 'categories', 'categories': []})
    assert blank['error']['code'] == 'INVALID_ARGUMENT'


def test_tc_cat_04_multi_category_and_identity_dedup(client):
    comedy = project(client, '喜剧项目', '喜剧')
    art = project(client, '文艺项目', '文艺')
    mystery = project(client, '悬疑项目', '悬疑')
    first = rule(client, '同文规则', 'categories', ['喜剧', '文艺'], body='相同正文')
    second = rule(client, '同文规则', 'categories', ['喜剧'], body='相同正文')
    rows = visible(client, comedy['id'])
    assert {row['id'] for row in rows} == {first['id'], second['id']}
    assert {row['id'] for row in visible(client, art['id'])} == {first['id']}
    assert visible(client, mystery['id']) == []


def test_tc_cat_05_migration_dedup_and_idempotent(client):
    jia = project(client, '甲', '喜剧')
    yi = project(client, '乙', '喜剧')
    bing = project(client, '丙', '文艺')
    first = old_rule(client, '旧规则一', [jia['id'], yi['id']])
    second = old_rule(client, '旧规则二', [jia['id'], bing['id']])
    before = client.get('/api/drama/knowledge').json()['data']
    preview = ok(client, 'GET', '/knowledge/scope-migration/preview')
    assert preview['count'] == 2
    items = {item['id']: item for item in preview['items']}
    assert items[first]['categories'] == ['喜剧']
    assert items[second]['categories'] == ['喜剧', '文艺']
    applied = ok(client, 'POST', '/knowledge/scope-migration/apply', {})
    assert applied['migrated_count'] == 2 and applied['pending_count'] == 0
    again = ok(client, 'POST', '/knowledge/scope-migration/apply', {})
    assert again['migrated_count'] == 0 and again['skipped_count'] == 2
    after = {row['id']: row for row in client.get('/api/drama/knowledge').json()['data']}
    assert after[first]['body'] == before[0]['body']
    assert after[first]['versions'] == before[0]['versions']
    ding = project(client, '丁', '喜剧')
    assert {row['id'] for row in visible(client, ding['id'])} == {first, second}


def test_tc_cat_06_abnormal_scope_pending_not_general(client):
    no_style = project(client, '未填分类', '')
    comedy = project(client, '喜剧项目', '喜剧')
    rule_id = old_rule(client, '混合旧规则', ['missing-project', no_style['id'], comedy['id']])
    preview = ok(client, 'GET', '/knowledge/scope-migration/preview')
    item = next(item for item in preview['items'] if item['id'] == rule_id)
    assert item['pending'] is True and len(item['issues']) == 2
    ok(client, 'POST', '/knowledge/scope-migration/apply', {})
    rows = {row['id']: row for row in client.get('/api/drama/knowledge').json()['data']}
    assert rows[rule_id]['migration_pending'] is True
    assert [row['id'] for row in visible(client, comedy['id'])] == [rule_id]
    ding = project(client, '同分类新项目', '喜剧')
    assert visible(client, ding['id']) == []
    fixed = ok(client, 'PUT', '/knowledge/' + rule_id, {
        'version': rows[rule_id]['version'], 'revision': rows[rule_id]['revision'],
        'scope_mode': 'categories', 'categories': ['喜剧']})
    assert fixed['migration_pending'] is False
    assert fixed['scope_mode'] == 'categories'
    assert [row['id'] for row in visible(client, ding['id'])] == [rule_id]


def test_tc_cat_07_project_change_and_unused_category(client):
    jia = project(client, '甲', '喜剧')
    yi = project(client, '乙', '喜剧')
    rule_id = rule(client, '喜剧规则', 'categories', ['喜剧'])['id']
    ok(client, 'PUT', '/projects/' + jia['id'], {'style': '文艺'})
    assert visible(client, jia['id']) == []
    assert [row['id'] for row in visible(client, yi['id'])] == [rule_id]
    rows = {row['id']: row for row in client.get('/api/drama/knowledge').json()['data']}
    assert rows[rule_id]['categories'] == ['喜剧']
    with client.service.db.transaction() as db:
        target = db.get(Entity, yi['id'])
        client.service.db.change(target, {**target.data}, 'deleted')
    catalog = ok(client, 'GET', '/categories')
    assert '喜剧' not in {item['value'] for item in catalog}
    rows = {row['id']: row for row in client.get('/api/drama/knowledge').json()['data']}
    assert rows[rule_id]['categories'] == ['喜剧']


def test_tc_cat_08_all_read_entries_share_scope(client):
    comedy = project(client, '喜剧项目', '喜剧')
    art = project(client, '文艺项目', '文艺')
    general_rule = rule(client, '通用规则')
    private = rule(client, '喜剧专属规则', 'categories', ['喜剧'])
    private_skill = skill(client, '喜剧技能', 'cat-a', 'categories', ['喜剧'])
    ok(client, 'POST', '/projects/%s/bindings' % art['id'],
       {'knowledge_id': private['id']})
    rest = visible(client, art['id'])
    assert general_rule['id'] in [row['id'] for row in rest]
    assert private['id'] not in [row['id'] for row in rest]
    listed = mcp(client, 'query', {'action': 'list', 'resource': 'knowledge_item',
                                   'project_id': art['id']})
    assert listed['ok'] and private['id'] not in [row['id'] for row in listed['data']]
    detail = mcp(client, 'query', {'action': 'detail', 'resource': 'knowledge_item',
                                   'project_id': art['id'], 'knowledge_id': private['id']})
    assert detail.get('isError') is True and detail['error']['code'] == 'RULE_NOT_APPLICABLE'
    no_project = mcp(client, 'query', {'action': 'detail', 'resource': 'knowledge_item',
                                       'knowledge_id': private['id']})
    assert no_project.get('isError') is True and no_project['error']['code'] == 'PROJECT_REQUIRED'
    catalog = mcp(client, 'skill', {'project_id': art['id']})
    assert private_skill['id'] not in [item['skill_id'] for item in catalog['data']['skills']]
    found = mcp(client, 'skill', {'project_id': comedy['id']})
    assert 'cat-a' in [item['skill_id'] for item in found['data']['skills']]
    denied = mcp(client, 'skill', {'skill_id': 'cat-a', 'project_id': art['id']})
    assert denied.get('isError') is True and denied['error']['code'] == 'RULE_NOT_APPLICABLE'
    history = mcp(client, 'query', {'action': 'detail', 'resource': 'knowledge_revision',
                                    'knowledge_id': private['id'], 'v': 1,
                                    'project_id': art['id']})
    assert history.get('isError') is True and history['error']['code'] == 'RULE_NOT_APPLICABLE'


def _skill_token(client, project_id):
    catalog = mcp(client, 'skill', {'project_id': project_id})
    skill_id = catalog['data']['skills'][0]['skill_id']
    detail = mcp(client, 'skill', {'skill_id': skill_id, 'project_id': project_id})
    assert detail['ok'], detail
    return detail['data']['rules_token']


def _rule_token(client, project_id, rule_id):
    detail = mcp(client, 'query', {'action': 'detail', 'resource': 'knowledge_item',
                                   'knowledge_id': rule_id, 'project_id': project_id})
    assert detail['ok'], detail
    return detail['data']['rule_token']


def test_tc_cat_09_credentials_follow_current_category(client):
    project_row = project(client, '凭证项目', '喜剧')
    episode = ok(client, 'POST', '/projects/%s/episodes' % project_row['id'],
                 {'title': '第01集', 'no': 1})
    skill(client, '通用技能', 'general-skill')
    comedy_rule = rule(client, '喜剧必读', 'categories', ['喜剧'])
    token = _skill_token(client, project_row['id'])
    comedy_token = _rule_token(client, project_row['id'], comedy_rule['id'])
    created = mcp(client, 'write', {
        'action': 'create_document', 'rules_token': token,
        'rule_tokens': [comedy_token],
        'project_id': project_row['id'], 'episode_id': episode['id'],
        'type': 'script', 'title': '第01集剧本'})
    assert created['ok'], created
    document_id = created['data']['id']
    written = mcp_upload(client, '第一场。', rules_token=token,
                         rule_tokens=[comedy_token], document_id=document_id,
                         expected_version=created['data']['version'],
                         expected_revision=created['data']['revision'])
    assert written['ok'], written
    version = written['data']['version']

    ok(client, 'PUT', '/projects/' + project_row['id'], {'style': '文艺'})
    art_rule = rule(client, '文艺必读', 'categories', ['文艺'])
    blocked = mcp(client, 'write', {
        'action': 'save_document', 'rules_token': token,
        'rule_tokens': [comedy_token], 'document_id': document_id,
        'version': version, 'revision': written['data']['revision']})
    assert blocked.get('isError') is True and blocked['error']['code'] == 'RULES_NOT_READ'
    art_token = _rule_token(client, project_row['id'], art_rule['id'])
    saved = mcp(client, 'write', {
        'action': 'save_document', 'rules_token': token,
        'rule_tokens': [art_token], 'document_id': document_id,
        'version': version, 'revision': written['data']['revision']})
    assert saved['ok'], saved
    review_model(client)
    package = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project_row['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': document_id})
    titles = [item['title'] for item in package['required'] if item['kind'] == 'rule']
    assert '文艺必读' in titles and '喜剧必读' not in titles


def test_tc_cat_10_frozen_review_and_attempts(client):
    project_row = project(client, '冻结项目', '喜剧')
    episode = ok(client, 'POST', '/projects/%s/episodes' % project_row['id'],
                 {'title': '第01集', 'no': 1})
    skill(client, '通用技能', 'general-skill')
    comedy = rule(client, '喜剧必读', 'categories', ['喜剧'])
    script = ok(client, 'POST', '/documents', {
        'project_id': project_row['id'], 'episode_id': episode['id'],
        'type': 'script', 'title': '剧本', 'draft': '第一场。'})
    review_model(client)
    app = client.app
    app.state.stage_reviews.reviewer = Reviewer()
    first = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project_row['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert first['status'] == 'queued'
    ok(client, 'PUT', '/projects/' + project_row['id'], {'style': '文艺'})
    art = rule(client, '文艺必读', 'categories', ['文艺'])
    app.state.stage_reviews.run(first['id'])
    detail = ok(client, 'GET', '/stage-reviews/%s' % first['id'])
    assert detail['status'] == 'passed'
    package = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project_row['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    # 旧审核按提交时的喜剧包完成，新准备改用文艺分类。
    assert any(item['id'] == comedy['id'] for item in detail['package_preview']['required'])
    titles = [item['title'] for item in package['required'] if item['kind'] == 'rule']
    assert '文艺必读' in titles and '喜剧必读' not in titles
    edited = ok(client, 'PUT', '/documents/%s' % script['id'], {
        'revision': 1, 'content': '第一场改写。'})
    second = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project_row['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert second['attempt'] == 2
    assert art['id'] not in [item['id'] for item in detail['package_preview']['required']]
    assert edited['revision'] == 2


def test_tc_cat_11_legacy_write_and_restore_converted(client):
    project_row = project(client, '历史项目', '喜剧')
    legacy = ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'title': '旧参数规则', 'body': '正文',
        'scope': [project_row['id']]})
    assert legacy['scope_upgrade_notice']
    assert legacy['scope_mode'] == 'categories' and legacy['categories'] == ['喜剧']
    with client.service.db.transaction() as db:
        row = db.get(Entity, legacy['id'])
        data = {**row.data, 'scope_mode': 'categories', 'categories': ['文艺'],
                'revision': 2,
                'versions': [{'v': 1, 'time': '2026-11-04T10:00:00+08:00',
                              'reason': 'save', 'title': '旧参数规则', 'body': '旧正文',
                              'scope': [project_row['id']], 'tasks': [],
                              'timing': '创作前必读', 'read': 'full', 'priority': 2,
                              'revision': 1}]}
        client.service.db.change(row, data)
    restored = ok(client, 'POST', '/knowledge/%s/restore' % legacy['id'],
                  {'version': 2, 'v': 1})
    assert restored['scope_mode'] == 'categories'
    assert restored['categories'] == ['喜剧']
    assert restored['scope'] == [project_row['id']]
    assert restored['scope_label'] == '喜剧'


def test_tc_cat_12_event_refresh_and_private_docs(client):
    comedy = project(client, '喜剧项目', '喜剧')
    art = project(client, '文艺项目', '文艺')
    rule_id = rule(client, '喜剧规则', 'categories', ['喜剧'])['id']
    doc_a = ok(client, 'POST', '/documents', {
        'project_id': comedy['id'], 'type': 'world', 'title': '甲项目世界观',
        'draft': '只属于甲'})
    assert doc_a['id']
    ok(client, 'PUT', '/projects/' + comedy['id'], {'style': '文艺'})
    values = {item['value'] for item in ok(client, 'GET', '/categories')}
    assert '喜剧' not in values and '文艺' in values
    assert [row['id'] for row in visible(client, comedy['id'])] == []
    # 规则仍是喜剧分类，不因项目改名而改分类；文艺项目也不匹配。
    assert visible(client, art['id']) == []
    rows = {row['id']: row for row in client.get('/api/drama/knowledge').json()['data']}
    assert rows[rule_id]['categories'] == ['喜剧']
    project_docs = ok(client, 'GET', '/projects/%s/documents' % art['id'])
    assert doc_a['id'] not in [item['id'] for item in project_docs]
    reference_auth = ok(client, 'GET', '/knowledge', params={'project_id': art['id']})
    assert doc_a['id'] not in [item['id'] for item in reference_auth]
