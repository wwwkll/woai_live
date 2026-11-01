"""短剧 MCP：技能、查询、写入、规则凭证和素材需求。"""
from test_core import client  # noqa: F401  pytest 复用隔离客户端


def call(client, tool, payload):
    response = client.post('/api/drama-mcp/' + tool, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def ok(client, tool, payload):
    data = call(client, tool, payload)
    assert not data.get('isError'), data
    return data['data']


def ensure_skill(client):
    """技能改为规则库条目；隔离库里没有种子数据时先建一条。"""
    catalog = ok(client, 'skill', {})
    if catalog['skills']:
        return catalog['skills'][0]['skill_id']
    response = client.post('/api/drama/knowledge', json={
        'kind': 'rule', 'type': 'skill', 'skill_id': 'test-skill',
        'title': '测试技能', 'body': '# 短剧创作规则\n\n测试技能正文',
        'scope': [], 'tasks': [], 'timing': '', 'priority': 1})
    assert response.status_code == 200, response.text
    return response.json()['data']['skill_id']


def rules_token(client):
    detail = ok(client, 'skill', {'skill_id': ensure_skill(client)})
    assert detail['rules_token'].startswith('rt_')
    return detail['rules_token']


def test_skill_catalog_and_detail(client):
    skill_id = ensure_skill(client)
    catalog = ok(client, 'skill', {})
    assert any(item['skill_id'] == skill_id for item in catalog['skills'])
    detail = ok(client, 'skill', {'skill_id': skill_id})
    assert detail['main_file'] == 'SKILL.md'
    assert '短剧创作规则' in detail['content']
    assert detail['rules_token']


def test_mcp_creates_and_edits_skill_rule(client):
    token = rules_token(client)
    created = ok(client, 'write', {
        'action': 'create_knowledge_item', 'rules_token': token,
        'kind': 'rule', 'type': 'skill', 'skill_id': 'mcp-skill',
        'title': 'MCP技能', 'body': '# MCP技能\n\n第一版', 'scope': [], 'tasks': []})
    assert created['type'] == 'skill' and created['skill_id'] == 'mcp-skill'
    assert '第一版' in ok(client, 'skill', {'skill_id': 'mcp-skill'})['content']

    edited = ok(client, 'write', {
        'action': 'edit_knowledge_item', 'rules_token': token,
        'knowledge_id': created['id'], 'version': created['version'],
        'revision': created['revision'], 'body': '# MCP技能\n\n第二版'})
    assert edited['revision'] == created['revision'] + 1
    assert '第二版' in ok(client, 'skill', {'skill_id': 'mcp-skill'})['content']

    duplicate = call(client, 'write', {
        'action': 'create_knowledge_item', 'rules_token': token,
        'kind': 'rule', 'type': 'skill', 'skill_id': 'mcp-skill',
        'title': '重复编号', 'body': '正文', 'scope': [], 'tasks': []})
    assert duplicate['isError'] and duplicate['error']['code'] == 'DUPLICATE'


def create_rule(client, project_id, title, tasks, timing='创作前必读'):
    response = client.post('/api/drama/knowledge', json={
        'kind': 'rule', 'type': '其他规则', 'title': title,
        'body': '# ' + title + '\n检查要求', 'scope': [project_id], 'tasks': tasks,
        'timing': timing, 'read': 'full', 'priority': 1})
    assert response.status_code == 200, response.text
    return response.json()['data']


def read_rule_token(client, rule_id):
    detail = ok(client, 'query', {'action': 'detail', 'resource': 'knowledge_item',
                                  'knowledge_id': rule_id})
    return detail['rule_token']


def test_task_rules_and_delivery_check(client):
    skill_token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '规则门禁剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    script_rule = create_rule(client, project['id'], '剧本创作规范', ['写剧本'])

    refused = call(client, 'write', {
        'action': 'create_document', 'rules_token': skill_token,
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '第01集', 'draft': '第一行\n第二行'})
    assert refused['error']['code'] == 'RULES_NOT_READ'
    assert '剧本创作规范' in refused['error']['message']

    rule_token = read_rule_token(client, script_rule['id'])
    document = ok(client, 'write', {
        'action': 'create_document', 'rules_token': skill_token, 'rule_tokens': [rule_token],
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '第01集', 'draft': '第一行\n第二行'})
    assert document['content_sha256'] and 'draft' not in document

    updated = client.put('/api/drama/knowledge/' + script_rule['id'], json={
        'version': script_rule['version'], 'revision': script_rule['revision'],
        'body': '# 剧本创作规范\n改过的要求'}).json()['data']
    stale = call(client, 'write', {
        'action': 'edit_document', 'rules_token': skill_token, 'rule_tokens': [rule_token],
        'document_id': document['id'], 'version': document['version'],
        'operation': 'replace_line', 'line_no': 1, 'expected_line': '第一行',
        'content': '改过的第一行'})
    assert stale['error']['code'] == 'RULES_NOT_READ'
    fresh = read_rule_token(client, script_rule['id'])
    assert updated['revision'] > script_rule['revision']

    delivery_rule = create_rule(client, project['id'], '剧本交付检查', ['写剧本'], '交付前检查')
    saved = ok(client, 'write', {
        'action': 'save_document', 'rules_token': skill_token, 'rule_tokens': [fresh],
        'document_id': document['id'], 'version': document['version']})
    assert saved['delivery_check']['full'] is True
    assert saved['delivery_check']['rules'][0]['id'] == delivery_rule['id']
    again = ok(client, 'write', {
        'action': 'save_document', 'rules_token': skill_token, 'rule_tokens': [fresh],
        'document_id': document['id'], 'version': saved['version']})
    assert again['delivery_check']['full'] is False
    assert '之前提供' in again['delivery_check']['message']

    version = again['version']
    for index in range(3):
        edited = ok(client, 'write', {
            'action': 'edit_document', 'rules_token': skill_token, 'rule_tokens': [fresh],
            'document_id': document['id'], 'version': version,
            'content': '第%d版正文' % (index + 3)})
        version = edited['version']
        current = ok(client, 'write', {
            'action': 'save_document', 'rules_token': skill_token, 'rule_tokens': [fresh],
            'document_id': document['id'], 'version': version})
        version = current['version']
        if index < 2:
            assert current['delivery_check']['full'] is True
        else:
            assert current['delivery_check'].get('suppressed') is True

    prompt_rule = create_rule(client, project['id'], '提示词规范', ['写提示词'])
    segment = ok(client, 'write', {'action': 'create_segment',
                                   'episode_id': episode['id'], 'no': 1})
    refused_prompt = call(client, 'write', {
        'action': 'create_prompt', 'rules_token': skill_token,
        'segment_id': segment['id'], 'pid': 'A', 'prompt': '提示词'})
    assert refused_prompt['error']['code'] == 'RULES_NOT_READ'
    prompt = ok(client, 'write', {
        'action': 'create_prompt', 'rules_token': skill_token,
        'rule_tokens': [read_rule_token(client, prompt_rule['id'])],
        'segment_id': segment['id'], 'pid': 'A', 'prompt': '提示词'})
    assert prompt['pid'] == 'A'


def test_query_and_write_project_document(client):
    project = ok(client, 'write', {'action': 'create_project', 'name': 'MCP短剧', 'format': '横屏'})
    episode = ok(client, 'write', {'action': 'create_episode', 'project_id': project['id'],
                                   'no': 1, 'title': '第01集'})
    no_token = call(client, 'write', {'action': 'create_document', 'project_id': project['id'],
                                      'episode_id': episode['id'], 'type': 'script',
                                      'title': '第01集 · 剧本', 'draft': '第一行\n第二行'})
    assert no_token['isError']
    assert no_token['error']['code'] == 'RULES_NOT_READ'

    token = rules_token(client)
    document = ok(client, 'write', {'action': 'create_document', 'rules_token': token,
                                    'project_id': project['id'], 'episode_id': episode['id'],
                                    'type': 'script', 'title': '第01集 · 剧本',
                                    'draft': '第一行\n第二行'})
    edited = ok(client, 'write', {'action': 'edit_document', 'rules_token': token,
                                  'document_id': document['id'], 'revision': 1,
                                  'operation': 'replace_line', 'line_no': 1,
                                  'expected_line': '第一行', 'content': '改过的第一行'})
    assert edited['changed_lines'] == [1]
    assert edited['content_sha256'] and 'draft' not in edited

    saved = ok(client, 'write', {'action': 'save_document', 'rules_token': token,
                                 'document_id': document['id'], 'version': edited['version']})
    assert saved['version_no'] == 1

    detail = ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                  'document_id': document['id']})
    assert detail['draft'] == '改过的第一行\n第二行'
    revision = ok(client, 'query', {'action': 'detail', 'resource': 'document_revision',
                                    'document_id': document['id'], 'v': 1})
    assert revision['body'] == '改过的第一行\n第二行'

    scopes = ok(client, 'query', {'action': 'scopes'})
    assert scopes['projects'][0]['name'] == 'MCP短剧'


def test_prompt_slots_versions_and_delete_actions(client):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '槽位剧'})
    episode = ok(client, 'write', {'action': 'create_episode', 'project_id': project['id'], 'no': 1})
    segment = ok(client, 'write', {'action': 'create_segment', 'episode_id': episode['id'],
                                   'no': 1, 'duration': 5, 'intro': '第一段'})
    prompt = ok(client, 'write', {'action': 'create_prompt', 'rules_token': token,
                                  'segment_id': segment['id'], 'pid': 'A',
                                  'intro': '介绍', 'prompt': '第一行'})
    role = ok(client, 'write', {'action': 'create_role', 'project_id': project['id'],
                                'name': '陆不懂', 'desc': '测试角色'})
    one = ok(client, 'write', {'action': 'create_asset', 'project_id': project['id'],
                               'type': '人物参考', 'name': '定妆一', 'owner': role['name'],
                               'cat1': '角色定妆', 'desc': '正面'})
    two = ok(client, 'write', {'action': 'create_asset', 'project_id': project['id'],
                               'type': '人物参考', 'name': '定妆二', 'owner': role['name'],
                               'cat1': '角色定妆', 'desc': '侧面'})
    voice = ok(client, 'write', {'action': 'create_asset', 'project_id': project['id'],
                                 'type': '声音', 'name': '音色', 'cat1': '其他声音', 'desc': '角色音'})

    first = ok(client, 'write', {'action': 'set_prompt_slots', 'rules_token': token,
                                 'prompt_id': prompt['id'], 'version': prompt['version'],
                                 'revision': prompt['revision'],
                                 'slots': {'Picture 1': one['id'], 'ref_audio_1': voice['id']}})
    assert first['slots'] == {'ref_image_1': one['id'], 'ref_audio_1': voice['id']}

    second = ok(client, 'write', {'action': 'set_prompt_slots', 'rules_token': token,
                                  'prompt_id': prompt['id'], 'version': first['version'],
                                  'revision': first['revision'],
                                  'slots': {'ref_image_1': two['id']}})
    assert two['id'] in second['refs'] and one['id'] not in second['refs']
    assert second['versions'][1]['slots']['ref_image_1'] == one['id']

    saved = ok(client, 'write', {'action': 'save_prompt_version', 'rules_token': token,
                                 'prompt_id': prompt['id'], 'version': second['version']})
    revision = ok(client, 'query', {'action': 'detail', 'resource': 'prompt_revision',
                                    'prompt_id': prompt['id'], 'v': 2})
    assert revision['slots']['ref_image_1'] == one['id']
    restored = ok(client, 'write', {'action': 'restore_prompt_revision', 'rules_token': token,
                                    'prompt_id': prompt['id'], 'version': saved['version'], 'v': 2})
    assert restored['slots']['ref_image_1'] == one['id']

    ok(client, 'write', {'action': 'select_prompt', 'segment_id': segment['id'], 'pid': 'A'})
    refused = call(client, 'write', {'action': 'delete_prompt', 'rules_token': token,
                                     'prompt_id': prompt['id']})
    assert refused['isError'] and refused['error']['code'] == 'REFERENCED'
    assert ok(client, 'write', {'action': 'delete_prompt', 'rules_token': token,
                                'prompt_id': prompt['id'], 'force': True})['status'] == 'deleted'
    assert ok(client, 'query', {'action': 'list', 'resource': 'prompt',
                                'segment_id': segment['id']}) == []

    extra = ok(client, 'write', {'action': 'create_prompt', 'rules_token': token,
                                 'segment_id': segment['id'], 'pid': 'B', 'prompt': '第二行'})
    assert extra['pid'] == 'B'
    removed = ok(client, 'write', {'action': 'delete_segment', 'segment_id': segment['id'],
                                   'force': True})
    assert removed['prompts'] == 1

    knowledge = ok(client, 'write', {'action': 'create_knowledge_item', 'rules_token': token,
                                     'kind': 'rule', 'title': '规则一', 'body': '正文'})
    edited = ok(client, 'write', {'action': 'edit_knowledge_item', 'save': True,
                                  'knowledge_id': knowledge['id'], 'version': knowledge['version'],
                                  'revision': knowledge['revision'], 'body': '正文二'})
    assert edited['versions'][0]['body'] == '正文二'
    assert ok(client, 'write', {'action': 'delete_knowledge_item',
                                'knowledge_id': knowledge['id']})['status'] == 'deleted'

    assert ok(client, 'write', {'action': 'set_run_mode', 'mode': 'IDLE',
                                'reason': '测试'})['mode'] == 'IDLE'


def test_reference_queue_and_clip_resources(client):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '查询资源剧'})
    episode = ok(client, 'write', {'action': 'create_episode', 'project_id': project['id'], 'no': 1})
    segment = ok(client, 'write', {'action': 'create_segment', 'episode_id': episode['id'],
                                   'no': 1, 'duration': 5, 'intro': '第一段'})
    prompt = ok(client, 'write', {'action': 'create_prompt', 'rules_token': token,
                                  'segment_id': segment['id'], 'pid': 'A', 'prompt': '第一行'})
    ok(client, 'write', {'action': 'select_prompt', 'segment_id': segment['id'], 'pid': 'A'})

    clip = ok(client, 'query', {'action': 'detail', 'resource': 'edit_clip',
                                'episode_id': episode['id'], 'segment_id': segment['id']})
    assert clip['prompt_id'] == prompt['id'] and clip['available'] is False

    with client.service.db.transaction() as db:
        client.service.db.add(db, 'drama_knowledge_item', {
            'kind': 'reference', 'title': '原始字幕｜来源', 'body': '字幕正文',
            'type': '内容', 'source': {'platform': 'bilibili', 'bvid': 'BV1',
                                       'title': '来源视频', 'mid': 'm1'},
            'segments': [], 'source_refs': []}, 'active')
        job = client.service.db.add(db, 'drama_job', {
            'project_id': project['id'], 'episode_id': episode['id'],
            'segment_id': segment['id'], 'prompt_id': prompt['id'], 'segment_no': 1,
            'pid': 'A', 'stage': 'full', 'duration': 5, 'prompt_text': '第一行',
            'results': []}, 'queued', parent=project['id'])

    sources = ok(client, 'query', {'action': 'list', 'resource': 'reference_source'})
    assert sources[0]['bvid'] == 'BV1' and sources[0]['documents'] == 1
    assert ok(client, 'query', {'action': 'detail', 'resource': 'reference_source',
                                'id': 'BV1'})['title'] == '来源视频'

    summary = ok(client, 'write', {'action': 'create_reference_summary',
                                   'title': '总结文档', 'type': '故事情节', 'body': '总结'})
    docs = ok(client, 'query', {'action': 'list', 'resource': 'reference_doc'})
    assert any(item['id'] == summary['id'] for item in docs)
    assert ok(client, 'query', {'action': 'detail', 'resource': 'reference_doc',
                                'knowledge_id': summary['id']})['title'] == '总结文档'

    detail = ok(client, 'query', {'action': 'detail', 'resource': 'queue_job',
                                  'job_id': job.id})
    assert detail['id'] == job.id and detail['status'] == 'queued'


def test_tool_schema_matches_dispatch(client):
    from backend.drama.mcp_stdio import QUERY_SCHEMA, WRITE_SCHEMA
    resources = QUERY_SCHEMA['properties']['resource']['enum']
    assert 'workflow' not in resources and 'workflow_revision' not in resources
    assert 'prompt_revision' in resources
    assert {'reference_source', 'reference_doc', 'queue_job', 'edit_clip'} <= set(resources)
    actions = WRITE_SCHEMA['properties']['action']['enum']
    assert {'set_prompt_slots', 'save_prompt_version', 'restore_prompt_revision',
            'delete_prompt', 'delete_segment', 'delete_knowledge_item',
            'set_run_mode', 'unbind_knowledge_item', 'upload_document',
            'create_workflow_profile', 'update_workflow_profile',
            'delete_workflow_profile'} <= set(actions)
    assert 'file_path' in WRITE_SCHEMA['properties']
    assert 'batch_generation' not in actions and 'second_pass' not in actions


def test_prompt_segment_and_asset_request(client):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '素材需求剧'})
    episode = ok(client, 'write', {'action': 'create_episode', 'project_id': project['id'], 'no': 1})
    segment = ok(client, 'write', {'action': 'create_segment', 'episode_id': episode['id'],
                                   'no': 1, 'duration': 5, 'intro': '第一段'})
    prompt = ok(client, 'write', {'action': 'create_prompt', 'rules_token': token,
                                  'segment_id': segment['id'], 'pid': 'A',
                                  'intro': '四人同框', 'prompt': '第一行\n第二行'})
    assert prompt['pid'] == 'A'

    role = ok(client, 'write', {'action': 'create_role', 'project_id': project['id'],
                                'name': '米小满', 'desc': '测试角色'})
    asset = ok(client, 'write', {'action': 'create_asset', 'project_id': project['id'],
                                 'type': '人物参考', 'name': '米小满定妆',
                                 'owner': role['name'],
                                 'cat1': '角色定妆', 'desc': '正面半身'})
    request = ok(client, 'write', {'action': 'create_asset_request', 'segment_id': segment['id'],
                                   'segment_ids': [segment['id']], 'prompt_ids': ['A'],
                                   'slot': 'Picture 5', 'type': '人物参考',
                                   'need': '缺定妆图', 'desc': '正面半身'})
    bound = ok(client, 'write', {'action': 'bind_asset_to_request',
                                 'request_id': request['id'], 'asset_id': asset['id']})
    assert bound['status'] == 'uploaded'
    applied = ok(client, 'write', {'action': 'apply_asset_request', 'request_id': request['id']})
    assert applied['request']['status'] == 'applied'
    assert applied['applied'][0]['pid'] == 'A'

    requests = ok(client, 'query', {'action': 'list', 'resource': 'asset_request',
                                    'project_id': project['id']})
    assert requests[0]['status'] == 'applied'

    search = ok(client, 'query', {'action': 'search', 'project_id': project['id'], 'q': '定妆'})
    assert any(item['resource'] == 'asset_request' for item in search)


def test_knowledge_read_modes_and_asset_catalog_filter(client):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '读取方式剧'})
    ok(client, 'write', {'action': 'create_role', 'project_id': project['id'],
                         'name': '米小满', 'desc': '仓鼠精'})
    good = ok(client, 'write', {'action': 'create_asset', 'project_id': project['id'],
                                'type': '人物参考', 'name': '定妆', 'owner': '米小满',
                                'cat1': '角色定妆', 'desc': '正面'})
    with client.service.lock, client.service.db.transaction() as db:
        client.service.db.add(db, 'drama_asset', {
            'type': '人物参考', 'name': '未分类', 'owner': '米小满', 'cat1': '', 'desc': 'x'},
            'active', parent=project['id'])
        client.service.db.add(db, 'drama_asset', {
            'type': '视频', 'name': '生成镜头', 'cat1': '视频', 'desc': 'x'},
            'active', parent=project['id'])
    assets = ok(client, 'query', {'action': 'list', 'resource': 'asset',
                                  'project_id': project['id']})
    assert [item['id'] for item in assets] == [good['id']]
    filtered = ok(client, 'query', {'action': 'list', 'resource': 'asset',
                                    'project_id': project['id'],
                                    'filters': {'type': '声音'}})
    assert filtered == []

    full = ok(client, 'write', {'action': 'create_knowledge_item', 'rules_token': token,
                                'kind': 'rule', 'title': '全文规则', 'body': '第一行\n第二行'})
    summary = ok(client, 'write', {'action': 'create_knowledge_item', 'rules_token': token,
                                   'kind': 'rule', 'title': '摘要规则', 'read': 'summary',
                                   'body': '长' * 400})
    chapters = ok(client, 'write', {'action': 'create_knowledge_item', 'rules_token': token,
                                    'kind': 'rule', 'title': '章节规则', 'read': 'chapters',
                                    'body': '# 第一章\n内容甲\n# 第二章\n内容乙'})
    assert ok(client, 'query', {'action': 'detail', 'resource': 'knowledge_item',
                                'knowledge_id': full['id']})['body'] == '第一行\n第二行'
    short = ok(client, 'query', {'action': 'detail', 'resource': 'knowledge_item',
                                 'knowledge_id': summary['id']})
    assert short['body_truncated'] is True and short['body_length'] == 400
    assert len(short['body']) == 301
    catalog = ok(client, 'query', {'action': 'detail', 'resource': 'knowledge_item',
                                   'knowledge_id': chapters['id']})
    assert catalog['body'] == '' and len(catalog['chapters']) == 2
    section = ok(client, 'query', {'action': 'detail', 'resource': 'knowledge_item',
                                   'knowledge_id': chapters['id'], 'chapter': 2})
    assert '内容乙' in section['body'] and section['chapter']['index'] == 2

    first = ok(client, 'write', {'action': 'edit_knowledge_item', 'rules_token': token,
                                 'knowledge_id': full['id'], 'version': full['version'],
                                 'revision': full['revision'], 'body': '改一', 'save': True})
    second = ok(client, 'write', {'action': 'edit_knowledge_item', 'rules_token': token,
                                  'knowledge_id': full['id'], 'version': first['version'],
                                  'revision': first['revision'], 'body': '改二', 'save': True})
    history = ok(client, 'query', {'action': 'list', 'resource': 'knowledge_revision',
                                   'knowledge_id': full['id']})
    assert [item['v'] for item in history['revisions']] == [1, 2]
    detail = ok(client, 'query', {'action': 'detail', 'resource': 'knowledge_revision',
                                  'knowledge_id': full['id'], 'v': 1})
    assert detail['body'] == '改一'
    restored = ok(client, 'write', {'action': 'restore_knowledge_revision',
                                    'rules_token': token, 'knowledge_id': full['id'],
                                    'version': second['version'], 'v': 1})
    assert restored['body'] == '改一' and restored['restored_from'] == 1


def test_upload_markdown_document_versions_and_limits(client, tmp_path):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '上传剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    document = ok(client, 'write', {'action': 'create_document', 'rules_token': token,
                                    'project_id': project['id'], 'episode_id': episode['id'],
                                    'type': 'script', 'title': '第01集 · 剧本',
                                    'draft': '旧正文第一行\n旧正文第二行'})
    path = tmp_path / '剧本.md'
    path.write_bytes('新正文第一行\r\n新正文第二行\r\n'.encode('utf-8'))

    uploaded = ok(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': document['id'], 'file_path': str(path),
        'expected_version': document['version'], 'expected_revision': document['revision']})
    assert uploaded['resource'] == 'document'
    assert uploaded['revision'] == document['revision'] + 1
    assert uploaded['version_no'] == 1 and uploaded['encoding'] == 'utf-8'
    assert uploaded['chars'] == len('新正文第一行\n新正文第二行\n')

    detail = ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                  'document_id': document['id']})
    assert detail['draft'] == '新正文第一行\n新正文第二行\n'
    history = ok(client, 'query', {'action': 'detail', 'resource': 'document_revision',
                                   'document_id': document['id'], 'v': 1})
    assert history['body'] == '旧正文第一行\n旧正文第二行'

    preview = ok(client, 'write', {
        'action': 'upload_document', 'rules_token': token, 'dry_run': True,
        'document_id': document['id'],
        'expected_version': uploaded['version'], 'expected_revision': uploaded['revision'],
        'file_path': str(path)})
    assert preview['dry_run'] is True and preview['version_no'] == 2
    assert ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                'document_id': document['id']})['draft'] == detail['draft']

    stale = call(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': document['id'], 'file_path': str(path),
        'expected_version': document['version'], 'expected_revision': document['revision']})
    assert stale['error']['code'] == 'VERSION_CONFLICT'

    text_file = tmp_path / '说明.txt'
    text_file.write_text('不是 markdown', encoding='utf-8')
    assert call(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': document['id'], 'file_path': str(text_file),
        'expected_version': uploaded['version'],
        'expected_revision': uploaded['revision']})['error']['code'] == 'INVALID_ARGUMENT'

    big = tmp_path / '超长.md'
    big.write_text('长' * 50001, encoding='utf-8')
    assert call(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': document['id'], 'file_path': str(big),
        'expected_version': uploaded['version'],
        'expected_revision': uploaded['revision']})['error']['code'] == 'PAYLOAD_TOO_LARGE'

    gbk = tmp_path / '转码.md'
    gbk.write_bytes('转码正文\n第二行'.encode('gb18030'))
    converted = ok(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': document['id'], 'file_path': str(gbk),
        'expected_version': uploaded['version'],
        'expected_revision': uploaded['revision']})
    assert converted['encoding'] == 'gb18030' and converted['version_no'] == 2
    assert ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                'document_id': document['id']})['draft'] == '转码正文\n第二行'

    missing = call(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': document['id'], 'file_path': str(path)})
    assert missing['error']['code'] == 'INVALID_ARGUMENT'


def test_upload_markdown_prompt_knowledge_and_reference(client, tmp_path):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '上传资料剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    segment = ok(client, 'write', {'action': 'create_segment',
                                   'episode_id': episode['id'], 'no': 1})
    prompt = ok(client, 'write', {'action': 'create_prompt', 'rules_token': token,
                                  'segment_id': segment['id'], 'pid': 'A', 'prompt': '旧提示词'})
    prompt_file = tmp_path / '提示词.md'
    prompt_file.write_text('新提示词第一行\n新提示词第二行', encoding='utf-8')
    uploaded = ok(client, 'write', {
        'action': 'upload_document', 'rules_token': token, 'prompt_id': prompt['id'],
        'file_path': str(prompt_file),
        'expected_version': prompt['version'], 'expected_revision': prompt['revision']})
    assert uploaded['resource'] == 'prompt' and uploaded['version_no'] == 1
    revision = ok(client, 'query', {'action': 'detail', 'resource': 'prompt_revision',
                                    'prompt_id': prompt['id'], 'v': 1})
    assert revision['prompt'] == '旧提示词'
    assert ok(client, 'query', {'action': 'detail', 'resource': 'prompt',
                                'prompt_id': prompt['id']})['prompt'] == '新提示词第一行\n新提示词第二行'

    rule = ok(client, 'write', {'action': 'create_knowledge_item', 'rules_token': token,
                                'kind': 'rule', 'title': '上传规则', 'body': '旧规则正文'})
    rule_file = tmp_path / '规则.md'
    rule_file.write_text('新规则正文', encoding='utf-8')
    uploaded = ok(client, 'write', {
        'action': 'upload_document', 'rules_token': token, 'knowledge_id': rule['id'],
        'file_path': str(rule_file),
        'expected_version': rule['version'], 'expected_revision': rule['revision']})
    assert uploaded['resource'] == 'knowledge_item' and uploaded['version_no'] == 1
    assert ok(client, 'query', {'action': 'detail', 'resource': 'knowledge_revision',
                                'knowledge_id': rule['id'], 'v': 1})['body'] == '旧规则正文'
    assert ok(client, 'query', {'action': 'detail', 'resource': 'knowledge_item',
                                'knowledge_id': rule['id']})['body'] == '新规则正文'

    summary = ok(client, 'write', {'action': 'create_reference_summary',
                                   'title': '上传总结', 'type': '故事情节', 'body': '旧总结'})
    summary_file = tmp_path / '总结.md'
    summary_file.write_text('新总结第一行\n新总结第二行', encoding='utf-8')
    uploaded = ok(client, 'write', {
        'action': 'upload_document', 'rules_token': token, 'knowledge_id': summary['id'],
        'file_path': str(summary_file),
        'expected_version': summary['version'], 'expected_revision': summary['revision']})
    assert uploaded['resource'] == 'reference_summary' and uploaded['version_no'] == 1
    assert ok(client, 'query', {'action': 'detail', 'resource': 'knowledge_revision',
                                'knowledge_id': summary['id'], 'v': 1})['body'] == '旧总结'

    with client.service.db.transaction() as db:
        subtitle = client.service.db.add(db, 'drama_knowledge_item', {
            'kind': 'reference', 'title': '原始字幕｜来源', 'body': '旧字幕一\n旧字幕二',
            'type': '内容', 'segments': [
                {'start': 0.0, 'end': 1.0, 'text': '旧字幕一'},
                {'start': 1.0, 'end': 2.0, 'text': '旧字幕二'}],
            'source_refs': [], 'is_summary': False, 'revision': 1, 'versions': []}, 'active')
    subtitle_file = tmp_path / '字幕.md'
    subtitle_file.write_text('新字幕一\n新字幕二\n新字幕三', encoding='utf-8')
    uploaded = ok(client, 'write', {
        'action': 'upload_document', 'rules_token': token, 'knowledge_id': subtitle.id,
        'file_path': str(subtitle_file),
        'expected_version': subtitle.version, 'expected_revision': 1})
    assert uploaded['resource'] == 'reference_episode'
    detail = ok(client, 'query', {'action': 'detail', 'resource': 'reference_episode',
                                  'id': subtitle.id})
    assert [item['text'] for item in detail['segments']] == ['新字幕一', '新字幕二', '新字幕三']
    history = ok(client, 'query', {'action': 'detail', 'resource': 'knowledge_revision',
                                   'knowledge_id': subtitle.id, 'v': 1})
    assert history['body'] == '旧字幕一\n旧字幕二'
    assert [item['text'] for item in history['segments']] == ['旧字幕一', '旧字幕二']
