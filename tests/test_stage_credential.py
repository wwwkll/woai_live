"""创作开工与阶段凭证：开工返回、凭证校验、参考文档序号与空声明提示。"""
import pathlib
import tempfile

from test_core import client  # noqa: F401  pytest 复用隔离客户端


def call(client, method, path, payload=None, params=None):
    return client.request(method, '/api/drama' + path, json=payload, params=params)


def ok(client, method, path, payload=None, params=None):
    response = call(client, method, path, payload, params)
    assert response.status_code == 200, (path, response.text)
    data = response.json()
    assert data['ok'], data
    return data['data']


def mcp(client, method, payload):
    response = client.post('/api/drama-mcp/' + method, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def mcp_upload(client, text, **payload):
    path = pathlib.Path(tempfile.mkdtemp()) / 'body.md'
    path.write_text(text, encoding='utf-8')
    return mcp(client, 'write', {'action': 'upload_document',
                                 'file_path': str(path), **payload})


def _project(client, name='开工项目'):
    return ok(client, 'POST', '/projects', {'name': name})


def _episode(client, project_id, no=1):
    return ok(client, 'POST', '/projects/%s/episodes' % project_id,
              {'title': '第%02d集' % no, 'no': no})


def _rule(client, title, tasks):
    return ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'type': '其他规则', 'title': title, 'body': title + '正文',
        'tasks': tasks, 'timing': '创作前必读', 'scope_mode': 'general',
        'categories': []})


def _document(client, project_id, episode_id, dtype, title, draft=''):
    return ok(client, 'POST', '/documents', {
        'project_id': project_id, 'episode_id': episode_id,
        'type': dtype, 'title': title, 'draft': draft})


def _prepare(client, project_id, episode_id, stage):
    data = mcp(client, 'query', {
        'action': 'prepare', 'project_id': project_id,
        'episode_id': episode_id, 'stage': stage})
    assert data['ok'], data
    return data['data']


def test_prepare_returns_credential_and_document_index(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    _rule(client, '导演必读', ['导演设计'])
    script = _document(client, project['id'], episode['id'], 'script', '第01集剧本')
    profile = _document(client, project['id'], '', 'character', '人物小传')
    data = _prepare(client, project['id'], episode['id'], '导演设计')
    assert data['credential']
    assert data['stage'] == '导演设计'
    assert any(item['title'] == '导演必读' for item in data['rules'])
    assert [item['id'] for item in data['documents']] == [script['id'], profile['id']]
    assert data['documents'][0]['index'] == 1
    assert data['documents'][0]['version'] == script['version']
    assert data['documents'][0]['revision'] == script['revision']
    assert data['documents'][1]['scope'] == 'project'
    assert 'skills' in data and 'other_episodes' in data and 'structure' in data
    assert isinstance(data['skills'], list)
    assert all('content' not in item and 'roots' not in item for item in data['skills'])
    steps = {item['step']: item for item in data['workflow']}
    assert sorted(steps) == [1, 2, 3, 4, 5]
    assert steps[1]['tool'] == 'skill' and steps[1]['action'] == 'detail'
    assert steps[2]['tool'] == 'query_drama' and steps[2]['action'] == 'detail'
    assert steps[3]['action'] == 'create_document'
    assert steps[4]['action'] == 'upload_document'
    assert steps[4]['params']['credential'] == data['credential']
    assert steps[5]['action'] == 'submit_stage_review'


def test_prepare_marks_stage_target_document(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    script = _document(client, project['id'], episode['id'], 'script', '第01集剧本')
    target = _document(client, project['id'], episode['id'], 'director_design', '第01集导演设计')
    data = _prepare(client, project['id'], episode['id'], '导演设计')
    marks = {item['id']: item['target'] for item in data['documents']}
    assert marks[target['id']] is True
    assert marks[script['id']] is False
    upload = [item for item in data['workflow'] if item['step'] == 4][0]
    assert upload['params']['document_id'] == target['id']
    assert upload['params']['expected_version'] == target['version']
    assert upload['params']['expected_revision'] == target['revision']
    # 序号按可参考清单（本项目读过的技能与文档）编号，不按开工文档清单条数。
    assert '可参考清单序号' in upload['note']
    assert '1—0' not in upload['note']


def test_prepare_upload_note_uses_reference_list_size(client):
    project = _project(client, '参考清单项目')
    episode = _episode(client, project['id'])
    _rule(client, '导演必读', ['导演设计'])
    _document(client, project['id'], episode['id'], 'script', '第01集剧本')
    document = _document(client, project['id'], '', 'character', '人物小传')
    mcp(client, 'query', {'action': 'detail', 'resource': 'document',
                          'document_id': document['id'], 'project_id': project['id']})
    data = _prepare(client, project['id'], episode['id'], '导演设计')
    assert [item['id'] for item in data['reference_options']] == [document['id']]
    upload = [item for item in data['workflow'] if item['step'] == 4][0]
    assert '1—1' in upload['note']


def test_prepare_prompt_stage_workflow_uses_prompts(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    data = _prepare(client, project['id'], episode['id'], '写提示词')
    actions = {item['step']: item['action'] for item in data['workflow']}
    assert actions[2] == 'list' and actions[3] == 'create_prompts'
    assert actions[4] == 'upload_document' and actions[5] == 'submit_stage_review'


def test_prepare_reuses_one_credential_per_stage(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    _document(client, project['id'], episode['id'], 'script', '第01集剧本')
    first = _prepare(client, project['id'], episode['id'], '导演设计')
    again = _prepare(client, project['id'], episode['id'], '导演设计')
    assert again['credential'] == first['credential']
    assert again['expires_at'] == first['expires_at']
    other = _prepare(client, project['id'], episode['id'], '写剧本')
    assert other['credential'] != first['credential']


def test_other_episodes_only_list_identity(client):
    project = _project(client)
    first = _episode(client, project['id'], 1)
    second = _episode(client, project['id'], 2)
    _document(client, project['id'], first['id'], 'script', '第01集剧本')
    data = _prepare(client, project['id'], second['id'], '写剧本')
    assert data['other_episodes'] == [{
        'episode_no': 1, 'type': 'script',
        'document_id': data['other_episodes'][0]['document_id'],
        'title': '第01集剧本'}]
    assert 'intro' not in data['other_episodes'][0]


def test_upload_without_credential_is_rejected(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    document = _document(client, project['id'], episode['id'], 'script', '剧本')
    written = mcp_upload(client, '第一场。', document_id=document['id'],
                         expected_version=document['version'],
                         expected_revision=document['revision'],
                         rules_token='legacy')
    assert written.get('isError') is True
    assert written['error']['code'] == 'STAGE_CREDENTIAL_REQUIRED'


def test_upload_with_credential_and_empty_declaration(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    document = _document(client, project['id'], episode['id'], 'script', '剧本')
    prepared = _prepare(client, project['id'], episode['id'], '写剧本')
    written = mcp_upload(client, '第一场。', document_id=document['id'],
                         credential=prepared['credential'],
                         expected_version=document['version'],
                         expected_revision=document['revision'],
                         used_documents=[])
    assert written['ok'], written
    assert written['data']['revision'] == 2


def test_upload_requires_declaration_when_documents_exist(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    _document(client, project['id'], episode['id'], 'script', '剧本')
    document = _document(client, project['id'], episode['id'], 'director_design', '导演')
    prepared = _prepare(client, project['id'], episode['id'], '导演设计')
    written = mcp_upload(client, '第一场。', document_id=document['id'],
                         credential=prepared['credential'],
                         expected_version=document['version'],
                         expected_revision=document['revision'])
    assert written.get('isError') is True
    assert written['error']['code'] == 'REFERENCE_DECLARATION_REQUIRED'
    assert written['error']['items'][0]['index'] == 1


def test_reference_index_resolves_to_document_id(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    script = _document(client, project['id'], episode['id'], 'script', '剧本')
    document = _document(client, project['id'], episode['id'], 'director_design', '导演')
    prepared = _prepare(client, project['id'], episode['id'], '导演设计')
    written = mcp_upload(client, '第一场。', document_id=document['id'],
                         credential=prepared['credential'],
                         expected_version=document['version'],
                         expected_revision=document['revision'],
                         used_documents=[1])
    assert written['ok'], written
    detail = mcp(client, 'query', {
        'action': 'detail', 'resource': 'document',
        'document_id': document['id']})['data']
    assert detail['used_documents'] == [script['id']]


def test_reference_index_out_of_range_lists_options(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    _document(client, project['id'], episode['id'], 'script', '剧本')
    document = _document(client, project['id'], episode['id'], 'director_design', '导演')
    prepared = _prepare(client, project['id'], episode['id'], '导演设计')
    written = mcp_upload(client, '第一场。', document_id=document['id'],
                         credential=prepared['credential'],
                         expected_version=document['version'],
                         expected_revision=document['revision'],
                         used_documents=[9])
    assert written.get('isError') is True
    assert written['error']['code'] == 'INVALID_REFERENCE_DOCUMENT'
    assert written['error']['allowed'][0]['index'] == 1


def test_credential_mismatch_on_other_stage(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    _document(client, project['id'], episode['id'], 'script', '剧本')
    document = _document(client, project['id'], episode['id'], 'director_design', '导演')
    prepared = _prepare(client, project['id'], episode['id'], '写剧本')
    written = mcp_upload(client, '第一场。', document_id=document['id'],
                         credential=prepared['credential'],
                         expected_version=document['version'],
                         expected_revision=document['revision'],
                         used_documents=[])
    assert written.get('isError') is True
    assert written['error']['code'] == 'STAGE_CREDENTIAL_MISMATCH'
    assert written['error']['field'] == 'stage'


def test_reading_skill_and_document_issues_no_token(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    document = _document(client, project['id'], episode['id'], 'script', '剧本')
    catalog = mcp(client, 'skill', {'action': 'list', 'project_id': project['id']})
    assert 'rules_token' not in (catalog.get('data') or {})
    detail = mcp(client, 'query', {
        'action': 'detail', 'resource': 'document',
        'document_id': document['id']})['data']
    assert 'rule_token' not in detail


# ---------------------------------------------------------------- 新增与修改两种开工


def _prepare_purpose(client, project_id, stage, purpose, episode_id=''):
    payload = {'action': 'prepare', 'project_id': project_id, 'stage': stage,
               'purpose': purpose}
    if episode_id:
        payload['episode_id'] = episode_id
    response = mcp(client, 'query', payload)
    assert response['ok'], response
    return response['data']


def _read_rules(client, prepared, project_id):
    for rule in prepared['rules']:
        mcp(client, 'query', {'action': 'detail', 'resource': 'knowledge_item',
                              'knowledge_id': rule['id'], 'project_id': project_id})


def test_create_purpose_covers_many_episodes_and_reviews(client):
    """新增用途：一次开工可建多集、逐集上传剧本并逐集提审。"""
    project = _project(client, '长篇项目')
    prepared = _prepare_purpose(client, project['id'], '写剧本', 'create')
    assert prepared['purpose'] == 'create'
    assert prepared['episode'] == {}
    _read_rules(client, prepared, project['id'])
    credential = prepared['credential']
    for no in (1, 2):
        episode = _episode(client, project['id'], no)
        shell = _document(client, project['id'], episode['id'], 'script', '第%02d集剧本' % no)
        written = mcp_upload(client, '第一场。', document_id=shell['id'],
                             credential=credential,
                             expected_version=shell['version'],
                             expected_revision=shell['revision'],
                             used_documents=[])
        assert written['ok'], written
        reviewed = mcp(client, 'write', {'action': 'submit_stage_review',
                                         'document_id': shell['id'], 'stage': '写剧本',
                                         'credential': credential})
        assert reviewed.get('isError') is not True, reviewed
    writable = _prepare_purpose(client, project['id'], '写剧本', 'create')['writable_episodes']
    assert [item['episode_no'] for item in writable] == [1, 2]


def test_create_purpose_rejects_episode_already_in_director(client):
    """新增用途不能改已经有导演设计稿的集。"""
    project = _project(client, '长篇项目2')
    episode = _episode(client, project['id'])
    _document(client, project['id'], episode['id'], 'director_design', '第01集导演')
    prepared = _prepare_purpose(client, project['id'], '写剧本', 'create')
    assert prepared['writable_episodes'] == []
    _read_rules(client, prepared, project['id'])
    shell = _document(client, project['id'], episode['id'], 'script', '第01集剧本')
    written = mcp_upload(client, '第一场。', document_id=shell['id'],
                         credential=prepared['credential'],
                         expected_version=shell['version'],
                         expected_revision=shell['revision'],
                         used_documents=[])
    assert written.get('isError') is True
    assert written['error']['code'] == 'STAGE_CREDENTIAL_MISMATCH'


def test_edit_purpose_stays_locked_to_one_episode(client):
    """修改用途仍只改开工指定的那一集。"""
    project = _project(client, '逐集修改')
    first = _episode(client, project['id'], 1)
    second = _episode(client, project['id'], 2)
    prepared = _prepare_purpose(client, project['id'], '写剧本', 'edit', first['id'])
    _read_rules(client, prepared, project['id'])
    shell = _document(client, project['id'], second['id'], 'script', '第02集剧本')
    written = mcp_upload(client, '第一场。', document_id=shell['id'],
                         credential=prepared['credential'],
                         expected_version=shell['version'],
                         expected_revision=shell['revision'],
                         used_documents=[])
    assert written.get('isError') is True
    assert written['error']['code'] == 'STAGE_CREDENTIAL_MISMATCH'
    assert written['error']['field'] == 'episode_id'


def test_create_purpose_only_for_script_stage(client):
    project = _project(client, '用途阶段限制')
    response = mcp(client, 'query', {'action': 'prepare', 'project_id': project['id'],
                                     'stage': '导演设计', 'purpose': 'create'})
    assert response.get('isError') is True
    assert response['error']['code'] == 'INVALID_ARGUMENT'


def test_upload_requires_required_rules_read_in_full(client):
    """必读规则没读完不许上传；读完后可上传。"""
    project = _project(client, '必读门槛')
    episode = _episode(client, project['id'])
    _rule(client, '门禁规则', ['写剧本'])
    prepared = _prepare(client, project['id'], episode['id'], '写剧本')
    assert prepared['required_reading']['rules_full_read'] is True
    shell = _document(client, project['id'], episode['id'], 'script', '第01集剧本')
    blocked = mcp_upload(client, '第一场。', document_id=shell['id'],
                         credential=prepared['credential'],
                         expected_version=shell['version'],
                         expected_revision=shell['revision'],
                         used_documents=[])
    assert blocked.get('isError') is True
    assert blocked['error']['code'] == 'READING_REQUIRED'
    _read_rules(client, prepared, project['id'])
    written = mcp_upload(client, '第一场。', document_id=shell['id'],
                         credential=prepared['credential'],
                         expected_version=shell['version'],
                         expected_revision=shell['revision'],
                         used_documents=[])
    assert written['ok'], written


def test_upload_requires_required_project_document_read(client):
    """项目必读文档一行都没读，不许上传；读过一部分即可。"""
    project = _project(client, '必读文档门槛')
    episode = _episode(client, project['id'])
    required = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'project', 'type': 'character',
        'title': '人物设定', 'draft': '主角：林舟\n配角：苏晚\n背景：海边小镇'})
    ok(client, 'PUT', '/documents/%s' % required['id'], {
        'required_reading': True, 'expected_version': required['version'],
        'expected_revision': required['revision']})
    prepared = _prepare(client, project['id'], episode['id'], '写剧本')
    shell = _document(client, project['id'], episode['id'], 'script', '第01集剧本')
    blocked = mcp_upload(client, '第一场。', document_id=shell['id'],
                         credential=prepared['credential'],
                         expected_version=shell['version'],
                         expected_revision=shell['revision'],
                         used_documents=[])
    assert blocked.get('isError') is True
    assert blocked['error']['code'] == 'READING_REQUIRED'
    assert any(item['kind'] == 'document' for item in blocked['error']['tasks'])
    mcp(client, 'query', {'action': 'detail', 'resource': 'document',
                          'document_id': required['id'], 'project_id': project['id']})
    written = mcp_upload(client, '第一场。', document_id=shell['id'],
                         credential=prepared['credential'],
                         expected_version=shell['version'],
                         expected_revision=shell['revision'],
                         used_documents=[required['id']])
    assert written['ok'], written


def test_reference_declaration_carries_usage_note(client):
    """声明参考资料时可以带一句借鉴说明，保存后读得到，提交审核时随资料交给审核员。"""
    project = _project(client, '借鉴说明')
    episode = _episode(client, project['id'])
    setting = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'type': 'setting', 'title': '项目设定',
        'draft': '世界观设定正文。'})
    prepared = _prepare(client, project['id'], episode['id'], '写剧本')
    mcp(client, 'query', {'action': 'detail', 'resource': 'document',
                          'document_id': setting['id'], 'project_id': project['id']})
    again = _prepare(client, project['id'], episode['id'], '写剧本')
    index = again['reference_options'][0]['index']
    shell = _document(client, project['id'], episode['id'], 'script', '第01集剧本')
    written = mcp_upload(client, '第一场。', document_id=shell['id'],
                         credential=again['credential'],
                         expected_version=shell['version'],
                         expected_revision=shell['revision'],
                         used_documents=[{'id': index, 'note': '借用世界观设定里的年代与地点'}])
    assert written['ok'], written
    detail = mcp(client, 'query', {'action': 'detail', 'resource': 'document',
                                   'document_id': shell['id']})['data']
    assert detail['used_documents'] == [setting['id']]
    assert detail['used_document_notes'] == {setting['id']: '借用世界观设定里的年代与地点'}


def test_reference_options_exclude_rules_and_skills_are_declarable(client):
    """可参考清单只列技能和文档；规则不进清单，技能可以直接声明。"""
    project = _project(client, '技能与规则')
    episode = _episode(client, project['id'])
    rule = _rule(client, '写剧本必读', ['写剧本'])
    response = client.post('/api/drama/knowledge', json={
        'kind': 'rule', 'type': 'skill', 'skill_id': 'ref-skill', 'title': '参考技能',
        'body': '技能正文', 'tasks': ['写剧本'], 'timing': '按需参考',
        'scope_mode': 'general', 'categories': []})
    assert response.status_code == 200, response.text
    skill = response.json()['data']
    prepared = _prepare(client, project['id'], episode['id'], '写剧本')
    mcp(client, 'query', {'action': 'detail', 'resource': 'knowledge_item',
                          'knowledge_id': skill['id'], 'project_id': project['id']})
    mcp(client, 'query', {'action': 'detail', 'resource': 'knowledge_item',
                          'knowledge_id': rule['id'], 'project_id': project['id']})
    again = _prepare(client, project['id'], episode['id'], '写剧本')
    options = again['reference_options']
    assert [item['id'] for item in options] == [skill['id']]
    assert options[0]['kind'] == 'skill'
    shell = _document(client, project['id'], episode['id'], 'script', '第01集剧本')
    written = mcp_upload(client, '第一场。', document_id=shell['id'],
                         credential=again['credential'],
                         expected_version=shell['version'],
                         expected_revision=shell['revision'],
                         used_documents=[{'id': options[0]['index'], 'note': '借用方法'}])
    assert written.get('ok') is True, written
    detail = mcp(client, 'query', {'action': 'detail', 'resource': 'document',
                                   'document_id': shell['id']})['data']
    assert detail['used_documents'] == [skill['id']]
    assert detail['used_document_notes'] == {skill['id']: '借用方法'}


def test_reference_options_only_list_what_was_read(client):
    """可参考清单只列真正读过的技能与文档，按清单序号声明即可保存。"""
    project = _project(client, '参考清单')
    episode = _episode(client, project['id'])
    other = _episode(client, project['id'], 2)
    read_doc = _document(client, project['id'], other['id'], 'script', '第02集剧本',
                         '第一场。')
    unread = _document(client, project['id'], '', 'character', '人物小传', '没有读过')
    prepared = _prepare(client, project['id'], episode['id'], '写剧本')
    assert prepared['reference_options'] == []
    mcp(client, 'query', {'action': 'detail', 'resource': 'document',
                          'document_id': read_doc['id'], 'project_id': project['id']})
    again = _prepare(client, project['id'], episode['id'], '写剧本')
    options = again['reference_options']
    assert [item['id'] for item in options] == [read_doc['id']]
    assert unread['id'] not in [item['id'] for item in options]
    assert options[0]['lines_total'] > 0 and options[0]['full_read'] is True
    shell = _document(client, project['id'], episode['id'], 'script', '第01集剧本')
    written = mcp_upload(client, '第一场。', document_id=shell['id'],
                         credential=again['credential'],
                         expected_version=shell['version'],
                         expected_revision=shell['revision'],
                         used_documents=[options[0]['index']])
    assert written['ok'], written
    detail = mcp(client, 'query', {'action': 'detail', 'resource': 'document',
                                   'document_id': shell['id']})['data']
    assert detail['used_documents'] == [read_doc['id']]

