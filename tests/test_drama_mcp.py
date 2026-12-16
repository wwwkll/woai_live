"""短剧 MCP：技能、查询、写入、规则凭证和素材需求。"""
import json
import pathlib
import tempfile
import time

from test_core import client, eventually  # noqa: F401  pytest 复用隔离客户端


def call(client, tool, payload):
    if tool == 'admin':
        payload = {**payload, 'password': '123456'}
    if tool == 'write' and payload.get('action') == 'upload_document':
        payload = _auto_credential(client, dict(payload))
    response = client.post('/api/drama-mcp/' + tool, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def ok(client, tool, payload):
    data = call(client, tool, payload)
    assert not data.get('isError'), data
    return data['data']


def text_path(text, suffix='.md'):
    """把正文写到本机临时文本文件，供整篇上传使用。"""
    path = pathlib.Path(tempfile.mkdtemp()) / ('body' + suffix)
    path.write_text(text, encoding='utf-8')
    return str(path)


def _auto_credential(client, payload):
    """按上传目标自动补开工凭证：四阶段文档和提示词需要，知识条目不需要。"""
    if payload.get('credential'):
        return payload
    document_id = payload.get('document_id')
    if document_id:
        doc = ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                   'document_id': document_id})
        stage = {'script': '写剧本', 'director_design': '导演设计',
                 'storyboard': '转分镜'}.get(doc.get('type'))
        if stage:
            prepared = _prepare_for(client, doc['project_id'], doc.get('episode_id') or '',
                                    stage)
            payload['credential'] = prepared['credential']
            payload.setdefault('used_documents', [])
        return payload
    prompt_id = payload.get('prompt_id')
    if prompt_id:
        prompt = ok(client, 'query', {'action': 'detail', 'resource': 'prompt',
                                      'prompt_id': prompt_id})
        segment_id = prompt.get('segment_id')
        if segment_id:
            segment = ok(client, 'query', {'action': 'detail', 'resource': 'segment',
                                           'segment_id': segment_id})
            episode = ok(client, 'query', {'action': 'detail', 'resource': 'episode',
                                           'episode_id': segment['parent']})
            payload['credential'] = _prepare_for(
                client, episode['parent'], episode['id'], '写提示词')['credential']
    return payload


def _prepare_for(client, project_id, episode_id, stage):
    """开工并读完必读规则，返回开工结果；上传需要先读完必读规则。"""
    prepared = ok(client, 'query', {'action': 'prepare', 'project_id': project_id,
                                    'episode_id': episode_id, 'stage': stage})
    for rule in prepared['rules']:
        ok(client, 'query', {'action': 'detail', 'resource': 'knowledge_item',
                             'knowledge_id': rule['id'], 'project_id': project_id})
    return prepared


def upload_text(client, text, suffix='.md', **payload):
    """四阶段正文只能整篇上传：写临时文件后调用 upload_document。"""
    return ok(client, 'write', {'action': 'upload_document',
                                'file_path': text_path(text, suffix),
                                **_auto_credential(client, payload)})


def upload_call(client, text, suffix='.md', **payload):
    return call(client, 'write', {'action': 'upload_document',
                                  'file_path': text_path(text, suffix),
                                  **_auto_credential(client, payload)})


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
    """旧凭证字段仍可传但不再校验，返回占位值即可。"""
    return 'legacy'


def stage_credential(client, project_id, episode_id, stage):
    """开工取得阶段凭证；上传四阶段正文和提交审核时使用。"""
    data = ok(client, 'query', {'action': 'prepare', 'project_id': project_id,
                                'episode_id': episode_id, 'stage': stage})
    return data['credential']


def test_skill_catalog_and_detail(client):
    skill_id = ensure_skill(client)
    catalog = ok(client, 'skill', {})
    assert any(item['skill_id'] == skill_id for item in catalog['skills'])
    detail = ok(client, 'skill', {'skill_id': skill_id})
    assert detail['main_file'] == 'SKILL.md'
    assert '短剧创作规则' in detail['content']
    assert 'rules_token' not in detail


def test_mcp_creates_and_edits_skill_rule(client):
    token = rules_token(client)
    created = ok(client, 'admin', {
        'action': 'create_knowledge_item', 'rules_token': token,
        'kind': 'rule', 'type': 'skill', 'skill_id': 'mcp-skill',
        'title': 'MCP技能', 'body': '# MCP技能\n\n第一版', 'scope': [], 'tasks': [],
        'files': [{'name': 'references/a.md', 'content': '附件第一版'}]})
    assert created['type'] == 'skill' and created['skill_id'] == 'mcp-skill'
    detail = ok(client, 'skill', {'skill_id': 'mcp-skill'})
    assert '第一版' in detail['content'] and '附件第一版' in detail['content']

    edited = ok(client, 'admin', {
        'action': 'edit_knowledge_item', 'rules_token': token,
        'knowledge_id': created['id'], 'version': created['version'],
        'revision': created['revision'], 'body': '# MCP技能\n\n第二版',
        'files': [{'name': 'references/a.md', 'content': '附件第二版'}]})
    assert edited['revision'] == created['revision'] + 1
    detail = ok(client, 'skill', {'skill_id': 'mcp-skill'})
    assert '第二版' in detail['content'] and '附件第二版' in detail['content']

    duplicate = call(client, 'admin', {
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
    project = ok(client, 'write', {'action': 'create_project', 'name': '规则门禁剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    create_rule(client, project['id'], '剧本创作规范', ['写剧本'])
    prepared = ok(client, 'query', {'action': 'prepare', 'project_id': project['id'],
                                    'episode_id': episode['id'], 'stage': '写剧本'})
    assert any(item['title'] == '剧本创作规范' and item['body']
               for item in prepared['rules'])
    assert prepared['credential']

    shell = ok(client, 'write', {
        'action': 'create_document', 'project_id': project['id'],
        'episode_id': episode['id'], 'type': 'script', 'title': '第01集'})
    document = upload_text(client, '第一行\n第二行', document_id=shell['id'],
                           expected_version=shell['version'],
                           expected_revision=shell['revision'])
    assert document['content_sha256'] and 'draft' not in document

    delivery_rule = create_rule(client, project['id'], '剧本交付检查', ['写剧本'], '交付前检查')
    saved = ok(client, 'write', {
        'action': 'save_document', 'document_id': document['id'],
        'version': document['version']})
    assert saved['delivery_check']['full'] is True
    assert saved['delivery_check']['rules'][0]['id'] == delivery_rule['id']
    again = ok(client, 'write', {
        'action': 'save_document', 'document_id': document['id'],
        'version': saved['version']})
    assert again['delivery_check']['full'] is False
    assert '之前提供' in again['delivery_check']['message']

    version, revision = again['version'], again['revision']
    for index in range(3):
        replaced = upload_text(client, '第%d版正文' % (index + 3),
                               document_id=document['id'],
                               expected_version=version, expected_revision=revision)
        version, revision = replaced['version'], replaced['revision']
        if index < 2:
            assert replaced['delivery_check']['full'] is True
        else:
            assert replaced['delivery_check'].get('suppressed') is True

    create_rule(client, project['id'], '提示词规范', ['写提示词'])
    segment = ok(client, 'write', {'action': 'create_segment',
                                   'episode_id': episode['id'], 'no': 1})
    prompt = ok(client, 'write', {'action': 'create_prompt',
                                  'segment_id': segment['id'], 'pid': 'A'})
    assert prompt['pid'] == 'A'
    written = upload_text(client, '提示词', prompt_id=prompt['id'],
                          expected_version=prompt['version'],
                          expected_revision=prompt['revision'])
    assert written['resource'] == 'prompt'


def test_prepare_physical_world_and_image_open_from_episode_documents(client):
    project = ok(client, 'write', {'action': 'create_project', 'name': '生图开工测试'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    scope = {'project_id': project['id'], 'episode_id': episode['id']}
    prepare = {'action': 'prepare', **scope, 'stage': '物理世界整理'}
    assert call(client, 'query', prepare)['isError']
    director = ok(client, 'write', {'action': 'create_document', **scope,
                                    'scope': 'episode', 'type': 'director_design', 'title': '导演稿'})
    director_id = director['id']
    upload_text(client, '# 定稿', document_id=director_id,
                expected_version=director['version'], expected_revision=director['revision'])
    prepared = ok(client, 'query', prepare)
    assert prepared['workflow'][1]['params']['document_id'] == director_id

    prepare_storyboard = {'action': 'prepare', **scope, 'stage': '转分镜'}
    assert call(client, 'query', prepare_storyboard)['isError']
    world = ok(client, 'write', {'action': 'create_document', **scope,
                                 'scope': 'episode', 'type': 'world', 'title': '物理世界记录'})
    upload_text(client, '# 整理结果', document_id=world['id'],
                expected_version=world['version'], expected_revision=world['revision'])
    report = {'action': 'save_physical_world_check', **scope,
              'director_id': director_id, 'world_id': world['id']}
    check = {'result': 'passed', 'evidence': '已对照采用稿逐项核实'}
    incomplete = ok(client, 'write', {**report, 'checks': {'9.15': check}})
    assert not incomplete['released'] and '9.16' in incomplete['missing']
    assert call(client, 'query', prepare_storyboard)['isError']
    checks = {f'9.{number}': check for number in range(1, 17)}
    checks['9.8.1'] = check
    assert ok(client, 'write', {**report, 'checks': checks})['released']
    handoff = ok(client, 'query', prepare_storyboard)['production_handoff']
    assert handoff['director']['id'] == director_id and handoff['physical_world']['id'] == world['id']
    storyboard = ok(client, 'write', {'action': 'create_document', **scope,
                                      'scope': 'episode', 'type': 'storyboard', 'title': '分镜稿'})
    invalid = upload_text(client, '# 定稿\n\n## 2.1 制作交接\n', document_id=storyboard['id'],
                          expected_version=storyboard['version'], expected_revision=storyboard['revision'])
    assert call(client, 'query', {'action': 'prepare', **scope, 'stage': '生图'})[
        'error']['code'] == 'PRODUCTION_HANDOFF_MISSING'
    upload_text(client, '# 定稿\n\n## 2.1 制作交接\n'
                        '| 类别 | 事项或实际编号 | 状态 | 影响场/镜/组及受限步骤 | 下一步及验收证据 |\n'
                        '| --- | --- | --- | --- | --- |\n', document_id=storyboard['id'],
                expected_version=invalid['version'], expected_revision=invalid['revision'])
    image = ok(client, 'query', {'action': 'prepare', **scope, 'stage': '生图'})
    assert image['production_handoff']['production_handoff']['empty']
    assert image['hard_rules']['rules'][0]['value'] == 10
    resolution = next(rule for rule in image['hard_rules']['rules'] if rule['key'] == 'resolution')
    assert resolution['value'] == 'workflow_default'
    assert 'width' not in resolution and 'height' not in resolution

    scene = ok(client, 'write', {'action': 'create_scene', **scope, 'title': '教室'})
    ok(client, 'write', {'action': 'create_segment', **scope, 'scene_id': scene['id']})
    scenes = ok(client, 'query', {'action': 'list', 'resource': 'scene', **scope})
    segments = ok(client, 'query', {'action': 'list', 'resource': 'segment', **scope})
    assert [item['id'] for item in scenes] == [scene['id']]
    assert segments[0]['scene_id'] == scene['id']


def test_build_and_delete_actions_do_not_require_credentials(client):
    """建分镜段、建提示词和删除不受阶段凭证门控。"""
    project = ok(client, 'write', {'action': 'create_project', 'name': '删除免读规则剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    segment = ok(client, 'write', {
        'action': 'create_segment', 'episode_id': episode['id'], 'no': 1})
    prompt = ok(client, 'write', {
        'action': 'create_prompt', 'segment_id': segment['id'], 'pid': 'A'})

    removed_prompt = ok(client, 'write', {'action': 'delete_prompt', 'prompt_id': prompt['id']})
    assert removed_prompt['status'] == 'deleted'
    removed_segment = ok(client, 'write', {'action': 'delete_segment',
                                           'segment_id': segment['id']})
    assert removed_segment['status'] == 'deleted'


def test_batch_delete_segments_prompts_and_videos(client):
    """批量删除是唯一支持批量的写入动作；单条失败不影响其他项。"""
    from backend.database import Entity

    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '批量删除剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    segments = ok(client, 'write', {
        'action': 'create_segments', 'episode_id': episode['id'],
        'segments': [{'duration': 3, 'intro': 'S%d' % index} for index in range(3)]})['items']
    prompts = [ok(client, 'write', {
        'action': 'create_prompt', 'rules_token': token,
        'segment_id': segment['id'], 'pid': 'A'}) for segment in segments]

    selected = ok(client, 'write', {'action': 'select_prompt',
                                    'segment_id': segments[0]['id'], 'pid': 'A'})['prompt']
    with client.service.db.transaction() as db:
        row = db.get(Entity, prompts[1]['id'])
        client.service.db.change(row, {
            **row.data,
            'videos': [{'stage': 'pass2', 'asset_id': 'video-asset',
                        'media_key': 'k', 'checksum': 'c', 'size': 1}],
            'video_asset_id': 'video-asset', 'video_status': 'completed'})

    videos = ok(client, 'write', {'action': 'delete_prompt_videos',
                                  'prompt_ids': [prompts[1]['id'], prompts[2]['id']]})
    assert videos['deleted'] == [prompts[1]['id']]
    assert videos['skipped'][0]['id'] == prompts[2]['id']
    assert videos['failed'] == []

    refused = ok(client, 'write', {'action': 'delete_prompts',
                                   'prompt_ids': [selected['id'], prompts[1]['id']]})
    assert refused['deleted'] == [prompts[1]['id']]
    assert refused['failed'][0]['id'] == selected['id']
    assert refused['failed'][0]['code'] == 'REFERENCED'

    forced = ok(client, 'write', {'action': 'delete_prompts',
                                  'prompt_ids': [selected['id']], 'force': True})
    assert forced['deleted'] == [selected['id']]

    removed = ok(client, 'write', {'action': 'delete_segments',
                                   'segment_ids': [item['id'] for item in segments],
                                   'force': True})
    assert removed['count'] == 3 and removed['failed'] == []
    listed = ok(client, 'query', {'action': 'list', 'resource': 'segment',
                                  'episode_id': episode['id']})
    assert listed == []

    missing = call(client, 'write', {'action': 'delete_segments'})
    assert missing['isError'] and missing['error']['code'] == 'INVALID_ARGUMENT'


def test_query_and_write_project_document(client):
    project = ok(client, 'write', {'action': 'create_project', 'name': 'MCP短剧', 'format': '横屏'})
    episode = ok(client, 'write', {'action': 'create_episode', 'project_id': project['id'],
                                   'no': 1, 'title': '第01集'})
    no_token = call(client, 'write', {'action': 'create_document', 'project_id': project['id'],
                                      'episode_id': episode['id'], 'type': 'script',
                                      'title': '第01集 · 剧本', 'draft': '第一行\n第二行'})
    assert no_token['isError']
    assert no_token['error']['code'] == 'UPLOAD_REQUIRED'

    token = rules_token(client)
    credential = stage_credential(client, project['id'], episode['id'], '写剧本')
    shell = ok(client, 'write', {'action': 'create_document', 'rules_token': token,
                                 'project_id': project['id'], 'episode_id': episode['id'],
                                 'type': 'script', 'title': '第01集 · 剧本'})
    document = upload_text(client, '第一行\n第二行', document_id=shell['id'],
                           expected_version=shell['version'],
                           expected_revision=shell['revision'], rules_token=token,
                           credential=credential, used_documents=[])
    refused = call(client, 'write', {'action': 'edit_document', 'rules_token': token,
                                     'document_id': document['id'],
                                     'revision': document['revision'],
                                     'operation': 'replace_line', 'line_no': 1,
                                     'expected_line': '第一行', 'content': '改过的第一行'})
    assert refused['error']['code'] == 'ACTION_DISABLED'
    assert '四阶段正文只接受整篇上传覆盖' in refused['error']['message']
    edited = upload_text(client, '改过的第一行\n第二行', document_id=document['id'],
                         expected_version=document['version'],
                         expected_revision=document['revision'], rules_token=token,
                         credential=credential, used_documents=[])
    assert edited['content_sha256'] and 'draft' not in edited

    saved = ok(client, 'write', {'action': 'save_document', 'rules_token': token,
                                 'document_id': document['id'], 'version': edited['version']})
    assert saved['version_no'] == edited['version_no'] + 1

    detail = ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                  'document_id': document['id']})
    assert detail['draft'] == '改过的第一行\n第二行'
    revision = ok(client, 'query', {'action': 'detail', 'resource': 'document_revision',
                                    'document_id': document['id'],
                                    'v': edited['version_no']})
    assert revision['body'] == '第一行\n第二行'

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
                                  'intro': '介绍'})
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
    refused_restore = call(client, 'write', {
        'action': 'restore_prompt_revision', 'rules_token': token,
        'prompt_id': prompt['id'], 'version': saved['version'], 'v': 2})
    assert refused_restore['error']['code'] == 'ACTION_DISABLED'
    assert '四阶段正文只接受整篇上传覆盖' in refused_restore['error']['message']

    ok(client, 'write', {'action': 'select_prompt', 'segment_id': segment['id'], 'pid': 'A'})
    refused = call(client, 'write', {'action': 'delete_prompt', 'rules_token': token,
                                     'prompt_id': prompt['id']})
    assert refused['isError'] and refused['error']['code'] == 'REFERENCED'
    assert ok(client, 'write', {'action': 'delete_prompt', 'rules_token': token,
                                'prompt_id': prompt['id'], 'force': True})['status'] == 'deleted'
    assert ok(client, 'query', {'action': 'list', 'resource': 'prompt',
                                'segment_id': segment['id']}) == []

    extra = ok(client, 'write', {'action': 'create_prompt', 'rules_token': token,
                                 'segment_id': segment['id'], 'pid': 'B'})
    assert extra['pid'] == 'B'
    removed = ok(client, 'write', {'action': 'delete_segment', 'segment_id': segment['id'],
                                   'force': True})
    assert removed['prompts'] == 1

    knowledge = ok(client, 'admin', {'action': 'create_knowledge_item', 'rules_token': token,
                                     'kind': 'rule', 'title': '规则一', 'body': '正文'})
    edited = ok(client, 'admin', {'action': 'edit_knowledge_item', 'save': True,
                                  'knowledge_id': knowledge['id'], 'version': knowledge['version'],
                                  'revision': knowledge['revision'], 'body': '正文二'})
    assert edited['versions'][0]['body'] == '正文二'
    assert ok(client, 'admin', {'action': 'delete_knowledge_item',
                                'knowledge_id': knowledge['id']})['status'] == 'deleted'

    assert ok(client, 'write', {'action': 'set_run_mode', 'mode': 'IDLE',
                                'reason': '测试'})['mode'] == 'IDLE'


def test_select_prompt_accepts_prompt_id_and_pid(client):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '选提示词剧'})
    episode = ok(client, 'write', {'action': 'create_episode', 'project_id': project['id'], 'no': 1})
    segment = ok(client, 'write', {'action': 'create_segment', 'episode_id': episode['id'],
                                   'no': 1, 'duration': 5, 'intro': '第一段'})
    first = ok(client, 'write', {'action': 'create_prompt', 'rules_token': token,
                                 'segment_id': segment['id'], 'pid': 'A'})
    second = ok(client, 'write', {'action': 'create_prompt', 'rules_token': token,
                                  'segment_id': segment['id'], 'pid': 'B'})

    selected = ok(client, 'write', {'action': 'select_prompt', 'segment_id': segment['id'],
                                    'prompt_id': second['id']})
    assert selected['prompt']['id'] == second['id']
    assert selected['segment']['selected_prompt_id'] == second['id']

    selected = ok(client, 'write', {'action': 'select_prompt', 'segment_id': segment['id'],
                                    'pid': 'A'})
    assert selected['prompt']['id'] == first['id']

    missing = call(client, 'write', {'action': 'select_prompt', 'segment_id': segment['id']})
    assert missing['isError'] and missing['error']['code'] == 'INVALID_ARGUMENT'
    mismatch = call(client, 'write', {'action': 'select_prompt', 'segment_id': segment['id'],
                                      'prompt_id': first['id'], 'pid': 'B'})
    assert mismatch['isError'] and mismatch['error']['code'] == 'INVALID_ARGUMENT'
    foreign = call(client, 'write', {'action': 'select_prompt', 'segment_id': segment['id'],
                                     'prompt_id': 'not-exist'})
    assert foreign['isError'] and foreign['error']['code'] == 'NOT_FOUND'


def test_reference_queue_and_clip_resources(client):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '查询资源剧'})
    episode = ok(client, 'write', {'action': 'create_episode', 'project_id': project['id'], 'no': 1})
    segment = ok(client, 'write', {'action': 'create_segment', 'episode_id': episode['id'],
                                   'no': 1, 'duration': 5, 'intro': '第一段'})
    prompt = ok(client, 'write', {'action': 'create_prompt', 'rules_token': token,
                                  'segment_id': segment['id'], 'pid': 'A'})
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
    from backend.drama.mcp_api import STAGE_CREDENTIAL_TTL
    from backend.drama.mcp_stdio import ADMIN_SCHEMA, QUERY_SCHEMA, WRITE_SCHEMA
    assert STAGE_CREDENTIAL_TTL == 12 * 3600
    resources = QUERY_SCHEMA['properties']['resource']['enum']
    assert 'workflow' not in resources and 'workflow_revision' not in resources
    assert 'prompt_revision' in resources
    assert {'reference_source', 'reference_doc', 'queue_job', 'edit_clip'} <= set(resources)
    actions = WRITE_SCHEMA['properties']['action']['enum']
    assert {'set_prompt_slots', 'save_prompt_version',
            'delete_prompt', 'delete_segment',
            'set_run_mode', 'upload_document',
            'create_workflow_profile', 'update_workflow_profile',
            'delete_workflow_profile'} <= set(actions)
    # 规则库维护动作只走管理员工具，运行时写入工具不再声明。
    assert {'create_knowledge_item', 'edit_knowledge_item', 'delete_knowledge_item',
            'restore_knowledge_revision', 'bind_knowledge_item',
            'unbind_knowledge_item'} & set(actions) == set()
    admin_actions = ADMIN_SCHEMA['properties']['action']['enum']
    assert {'list', 'detail', 'create', 'edit', 'delete', 'restore',
            'bind', 'unbind'} <= set(admin_actions)
    assert ADMIN_SCHEMA['required'] == ['action', 'password']
    assert {'edit_document', 'sync_storyboard', 'restore_document_revision',
            'edit_prompt', 'restore_prompt_revision'} & set(actions) == set()
    assert 'file_path' in WRITE_SCHEMA['properties']
    assert 'batch_generation' not in actions and 'second_pass' not in actions


def test_director_submission_contract_accepts_task_code_and_body_only(client):
    """派工交稿/预检参数只要求任务短编号与正文；说明写明授权范围、审核隔离和回执字段。"""
    from backend.drama.mcp_stdio import TOOLS, WRITE_SCHEMA

    assert WRITE_SCHEMA['required'] == ['action']
    props = WRITE_SCHEMA['properties']
    assert '只需任务短编号与正文' in props['task_id']['description']
    assert '可不填' in props['run_id']['description']
    assert '不需要等于原作者' in props['agent']['description']
    write_tool = next(tool for tool in TOOLS if tool['name'] == 'write_drama')
    description = write_tool['description']
    assert '交稿权限按本轮授权范围判定' in description
    assert 'submitted_by' in description and 'original_author' in description
    assert 'takeover' in description
    assert '独立审核员不能提交创作或返修稿' in description


def test_asset_profile_states_and_declared_review_material(client):
    from backend.drama.stage_review import build_call_messages
    from test_drama_api_full import base, ok as api_ok, png_bytes, upload

    project, episode, scene, _, _ = base(client)
    scope = {'project_id': project['id'], 'episode_id': episode['id']}
    following = api_ok(client, 'POST', f"/projects/{project['id']}/episodes",
                       {'no': 2, 'title': '第二集'})
    profile = ok(client, 'write', {'action': 'save_asset_profile', 'project_id': project['id'],
                                  'type': '场地', 'name': '仓库', 'description': '入口在南面',
                                  'scene_ids': [scene['id']]})
    concept = ok(client, 'write', {'action': 'save_asset_profile', 'project_id': project['id'],
                                  'type': '概念资产', 'name': '园区', 'description': '两栋楼共用入口'})
    ok(client, 'write', {'action': 'save_asset_relation', 'project_id': project['id'],
                         'from_id': profile['id'], 'to_id': concept['id'], 'label': '属于',
                         'description': '是园区的仓库'})
    image = api_ok(client, 'POST', f"/projects/{project['id']}/assets",
                   {'type': '场景', 'name': '仓库底图', 'cat1': '场景图', 'desc': '完好的门'})
    assert upload(client, f"/assets/{image['id']}/file", png_bytes()).status_code == 200
    initial = ok(client, 'write', {'action': 'save_asset_state', 'project_id': project['id'],
                                   'profile_id': profile['id'], 'description': '门完好',
                                   'images': [{'asset_id': image['id'], 'purpose': '入口参照'}]})
    model = ok(client, 'write', {'action': 'register_white_model', 'scene_id': scene['id'],
                                 'model_id': 'warehouse', 'model_version': 'v1', 'scene_state': '门撞坏',
                                 'model': {'objects': []}, 'approved_scope': ['入口'], 'evidence': '已检查入口'})
    changed = ok(client, 'write', {'action': 'save_asset_state', **scope,
                                   'profile_id': profile['id'], 'description': '门撞坏',
                                   'white_models': [{'scene_id': scene['id'], 'model_id': model['id']}]})
    archive_image = api_ok(client, 'POST', f"/projects/{project['id']}/assets", {
        'type': '场景', 'name': '车撞门后入口', 'cat1': '场景图', 'desc': '损坏状态图',
        'profile_id': profile['id'], 'state_id': changed['id'], 'asset_purpose': '片尾入口',
    })
    assert upload(client, f"/assets/{archive_image['id']}/file", png_bytes()).status_code == 200
    invalid = call(client, 'write', {'action': 'save_asset_state', **scope, 'profile_id': concept['id'],
                                     'description': '园区', 'images': initial['images']})
    assert invalid['error']['code'] == 'INVALID_ARGUMENT'

    query = {'resource': 'asset_profile', **scope}
    assert ok(client, 'query', {**query, 'action': 'list', 'scene_id': scene['id']})[0]['id'] == profile['id']
    assert _prepare_for(client, project['id'], episode['id'], '写剧本')['reference_options'] == []
    detail = ok(client, 'query', {**query, 'action': 'detail', 'profile_id': profile['id']})
    assert detail['adopted_state']['id'] == initial['id']
    assert detail['relations'][0]['other_name'] == '园区'
    assert ok(client, 'query', {**query, 'action': 'detail', 'profile_id': profile['id'],
                                'episode_id': following['id']})['adopted_state']['id'] == changed['id']
    prepared = _prepare_for(client, project['id'], episode['id'], '写剧本')
    option = next(item for item in prepared['reference_options'] if item['id'] == profile['id'])
    assert option['kind'] == 'asset' and changed['id'] in option['asset_reads'][episode['id']]
    script = ok(client, 'write', {'action': 'create_document', **scope,
                                  'type': 'script', 'title': '本集剧本'})
    upload_text(client, '片尾，车撞坏仓库的门。', document_id=script['id'],
                expected_version=script['version'], expected_revision=script['revision'],
                credential=prepared['credential'],
                used_documents=[{'id': option['index'], 'state_ids': [changed['id']], 'note': '片尾状态'}])
    reviews = client.app.state.stage_reviews
    with client.service.db.transaction() as db:
        package = reviews.build(db, {**scope, 'stage': '写剧本', 'document_id': script['id']})['package']
    filtered = reviews._filter_package(package, {'creation_reads': False})
    declared = next(item for item in filtered['reads'] if item.get('resource_id') == profile['id'])
    assert declared['note'] == '片尾状态'
    assert [state['id'] for state in declared['states']] == [changed['id']]
    assert declared['states'][0]['images'][0]['asset_id'] == archive_image['id']
    assert declared['states'][0]['white_models'][0]['model_id'] == model['id']
    assert '门撞坏' in build_call_messages(filtered, {})[1]


def test_write_schema_accepts_single_segment_fields(client):
    """单条新建分镜段、提示词的顶层字段不能被工具 schema 挡回。"""
    from backend.drama.mcp_stdio import WRITE_SCHEMA

    assert WRITE_SCHEMA.get('additionalProperties') is not False
    fields = {'no', 'duration', 'intro', 'storyboard', 'dialogue', 'prompt', 'draft', 'files'}
    assert fields <= set(WRITE_SCHEMA['properties'])


def test_asset_request_can_be_project_level(client):
    project = ok(client, 'write', {'action': 'create_project', 'name': '项目级需求剧'})
    role = ok(client, 'write', {'action': 'create_role', 'project_id': project['id'],
                                'name': '男主', 'desc': '海边青年'})
    request = ok(client, 'write', {
        'action': 'create_asset_request', 'project_id': project['id'],
        'slot': 'Picture 1', 'type': '人物参考',
        'cat1': '角色定妆', 'owner': role['name'],
        'gen_prompt': '海边白衬衫男主半身正面，自然光', 'image_no': 'pic-m1',
        'need': '缺少男主海边定妆图', 'desc': '半身正面，白衬衫，自然光'})
    assert request['project_id'] == project['id'] and request['segment_ids'] == []
    assert request['parent'] == project['id']
    assert request['asset']['status'] == 'pending'
    assert request['gen_prompt'].startswith('海边白衬衫')
    assert request['image_no'] == 'pic-m1'
    listed = ok(client, 'query', {'action': 'list', 'resource': 'asset_request',
                                  'project_id': project['id']})
    assert [item['id'] for item in listed] == [request['id']]
    assert listed[0]['asset']['id'] == request['asset']['id']

    missing = call(client, 'write', {
        'action': 'create_asset_request', 'project_id': project['id'],
        'slot': 'Picture 1', 'type': '人物参考',
        'cat1': '角色定妆', 'owner': role['name'],
        'need': '缺图', 'desc': '缺图'})
    assert missing['error']['code'] == 'INVALID_ARGUMENT'
    assert '生成提示词' in missing['error']['message']


def test_asset_request_query_and_delete(client):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '需求查询剧'})
    role = ok(client, 'write', {'action': 'create_role', 'project_id': project['id'],
                                'name': '女主', 'desc': '测试'})
    request = ok(client, 'write', {
        'action': 'create_asset_request', 'rules_token': token,
        'project_id': project['id'], 'slot': 'Picture 1', 'type': '人物参考',
        'cat1': '角色定妆', 'owner': role['name'], 'gen_prompt': '测试定妆图',
        'need': '缺定妆图', 'desc': '正面半身', 'image_no': 'pic-f'})
    pending = ok(client, 'query', {'action': 'list', 'resource': 'asset_request',
                                   'project_id': project['id'], 'status': 'pending'})
    assert [item['id'] for item in pending] == [request['id']]
    detail = ok(client, 'query', {'action': 'detail', 'resource': 'asset_request',
                                  'request_id': request['id']})
    assert detail['asset']['id'] == request['asset']['id']
    removed = ok(client, 'write', {'action': 'delete_asset_request',
                                   'rules_token': token, 'request_id': request['id']})
    assert removed['status'] == 'deleted'
    assert ok(client, 'query', {'action': 'list', 'resource': 'asset_request',
                                'project_id': project['id']}) == []
    gone = call(client, 'query', {'action': 'detail', 'resource': 'asset_request',
                                  'request_id': request['id']})
    assert gone['error']['code'] == 'NOT_FOUND'


def test_p0_role_refs_prompt_slots_and_request_update(client):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': 'P0能力剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    segment = ok(client, 'write', {'action': 'create_segment',
                                   'episode_id': episode['id'], 'no': 1})
    role = ok(client, 'write', {'action': 'create_role', 'project_id': project['id'],
                                'name': '男主', 'desc': '测试'})
    asset = ok(client, 'write', {'action': 'create_asset', 'project_id': project['id'],
                                 'type': '人物参考', 'name': '定妆', 'owner': role['name'],
                                 'cat1': '角色定妆', 'desc': '正面'})
    edited_role = ok(client, 'write', {
        'action': 'edit_role', 'role_id': role['id'], 'version': role['version'],
        'ref_images': [asset['id']], 'appearance': '白衬衫'})
    assert edited_role['ref_images'] == [asset['id']]
    role_detail = ok(client, 'query', {'action': 'detail', 'resource': 'role',
                                       'role_id': role['id']})
    assert role_detail['ref_assets'][0]['id'] == asset['id']

    prompt = ok(client, 'write', {'action': 'create_prompt', 'rules_token': token,
                                  'segment_id': segment['id'], 'pid': 'A'})
    refused_prompt = call(client, 'write', {
        'action': 'edit_prompt', 'rules_token': token, 'prompt_id': prompt['id'],
        'version': prompt['version'], 'revision': prompt['revision'],
        'refs': [asset['id']], 'slots': {'Picture 1': asset['id']}})
    assert refused_prompt['error']['code'] == 'ACTION_DISABLED'
    assert '四阶段正文只接受整篇上传覆盖' in refused_prompt['error']['message']
    edited_prompt = ok(client, 'write', {
        'action': 'set_prompt_slots', 'rules_token': token, 'prompt_id': prompt['id'],
        'version': prompt['version'], 'revision': prompt['revision'],
        'slots': {'Picture 1': asset['id']}})
    assert edited_prompt['slots']['ref_image_1'] == asset['id']
    assert asset['id'] in edited_prompt['refs']

    request = ok(client, 'write', {
        'action': 'create_asset_request', 'project_id': project['id'],
        'slot': 'Picture 1', 'type': '人物参考', 'cat1': '角色定妆',
        'owner': role['name'], 'name': '旧名称', 'need': '缺图', 'desc': '旧说明',
        'gen_prompt': '旧提示词', 'image_no': 'pic-old'})
    changed = ok(client, 'write', {
        'action': 'update_asset_request', 'request_id': request['id'],
        'version': request['version'], 'gen_prompt': '新提示词', 'desc': '新说明',
        'priority': 'suggested', 'slot': 'Picture 2'})
    assert changed['gen_prompt'] == '新提示词' and changed['desc'] == '新说明'
    assert changed['priority'] == 'suggested' and changed['slot'] == 'Picture 2'
    changed = ok(client, 'write', {
        'action': 'update_asset_request', 'request_id': request['id'],
        'version': changed['version'], 'image_no': 'pic-old2',
        'depends_on': [{'image_no': 'pic-old', 'relation': '母版重绘'}]})
    assert changed['image_no'] == 'pic-old2'
    assert changed['depends_on'][0]['image_no'] == 'pic-old'
    listed = ok(client, 'query', {'action': 'list', 'resource': 'asset_request',
                                  'project_id': project['id']})
    assert listed[0]['asset']['gen_prompt'] == '新提示词'

    bad = call(client, 'write', {
        'action': 'create_asset_request', 'project_id': project['id'],
        'slot': 'Picture 9', 'type': '人物参考', 'cat1': '角色定妆',
        'owner': role['name'], 'need': '缺图', 'desc': '缺图', 'gen_prompt': '测试',
        'image_no': 'pic-x'})
    assert bad['error']['code'] == 'INVALID_ARGUMENT'
    assert 'unknown slot' in bad['error']['message'] and 'Picture 1–4' in bad['error']['message']


def test_p1_batch_document_body_audio_slot_and_replace(client, tmp_path):
    from io import BytesIO

    from PIL import Image

    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': 'P1批处理剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    batch = ok(client, 'write', {
        'action': 'create_segments', 'episode_id': episode['id'],
        'segments': [{'no': 1, 'duration': 5, 'intro': '第一段'},
                     {'no': 2, 'duration': 6, 'intro': '第二段'}]})
    assert batch['count'] == 2 and [item['no'] for item in batch['items']] == [1, 2]
    prompts = ok(client, 'write', {
        'action': 'create_prompts', 'rules_token': token,
        'segment_id': batch['items'][0]['id'],
        'prompts': [{'pid': 'A'}, {'pid': 'B'}]})
    assert prompts['count'] == 2 and [item['pid'] for item in prompts['items']] == ['A', 'B']

    document = ok(client, 'write', {
        'action': 'create_document', 'rules_token': token,
        'project_id': project['id'], 'type': 'character', 'title': '男主',
        'body': '# 男主\n\n海边青年'})
    assert document['chars'] > 0
    assert ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                'document_id': document['id']})['draft'] == '# 男主\n\n海边青年'

    narrator = ok(client, 'write', {'action': 'create_role', 'project_id': project['id'],
                                    'name': '旁白', 'desc': '声音测试'})
    audio = ok(client, 'write', {
        'action': 'create_asset_request', 'project_id': project['id'],
        'slot': 'Audio 9', 'type': '声音', 'cat1': '配音', 'owner': narrator['name'],
        'need': '缺旁白', 'desc': '夏夜旁白', 'image_no': 'snd-c'})
    assert audio['slot'] == 'Audio 9'
    summary = ok(client, 'query', {
        'action': 'list', 'resource': 'asset_request', 'project_id': project['id'],
        'summary': True, 'slot': 'Audio 9', 'status': 'pending'})
    assert summary['total'] == 1 and summary['by_slot']['Audio 9'] == 1

    role = ok(client, 'write', {'action': 'create_role', 'project_id': project['id'],
                                'name': '男主', 'desc': '测试'})
    request = ok(client, 'write', {
        'action': 'create_asset_request', 'project_id': project['id'],
        'slot': 'Picture 1', 'type': '人物参考', 'cat1': '角色定妆', 'owner': '男主',
        'need': '缺定妆', 'desc': '正面', 'gen_prompt': '正面定妆', 'image_no': 'pic-up'})
    ok(client, 'write', {'action': 'edit_role', 'role_id': role['id'],
                         'version': role['version'], 'ref_images': []})
    buffer = BytesIO()
    Image.new('RGB', (8, 8), (255, 255, 255)).save(buffer, 'PNG')
    uploaded = client.post('/api/drama/asset-requests/%s/upload' % request['id'],
                           files={'file': ('a.png', buffer.getvalue(), 'image/png')})
    assert uploaded.status_code == 200, uploaded.text
    asset_id = uploaded.json()['data']['asset_id']
    path = tmp_path / '替换.png'
    buffer = BytesIO()
    Image.new('RGB', (8, 8), (0, 0, 0)).save(buffer, 'PNG')
    path.write_bytes(buffer.getvalue())
    replaced = ok(client, 'write', {'action': 'replace_asset_file',
                                    'asset_id': asset_id, 'file_path': str(path)})
    assert replaced['media_key'] and replaced['mime'] == 'image/png'


def test_prompt_segment_and_asset_request(client):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '素材需求剧'})
    episode = ok(client, 'write', {'action': 'create_episode', 'project_id': project['id'], 'no': 1})
    segment = ok(client, 'write', {'action': 'create_segment', 'episode_id': episode['id'],
                                   'no': 1, 'duration': 5, 'intro': '第一段'})
    prompt = ok(client, 'write', {'action': 'create_prompt', 'rules_token': token,
                                  'segment_id': segment['id'], 'pid': 'A',
                                  'intro': '四人同框'})
    assert prompt['pid'] == 'A'

    role = ok(client, 'write', {'action': 'create_role', 'project_id': project['id'],
                                'name': '米小满', 'desc': '测试角色'})
    asset = ok(client, 'write', {'action': 'create_asset', 'project_id': project['id'],
                                 'type': '人物参考', 'name': '米小满定妆',
                                 'owner': role['name'],
                                 'cat1': '角色定妆', 'desc': '正面半身'})
    request = ok(client, 'write', {'action': 'create_asset_request', 'segment_id': segment['id'],
                                   'segment_ids': [segment['id']], 'prompt_ids': ['A'],
                                   'slot': 'Picture 4', 'type': '人物参考',
                                   'cat1': '角色定妆', 'owner': role['name'],
                                   'gen_prompt': '米小满正面半身定妆图',
                                   'need': '缺定妆图', 'desc': '正面半身', 'image_no': 'pic-m'})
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


def test_link_pending_asset_request_to_prompt(client):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '链接需求剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    segment = ok(client, 'write', {'action': 'create_segment', 'episode_id': episode['id'],
                                   'no': 1, 'duration': 5, 'intro': '第一段'})
    prompt = ok(client, 'write', {'action': 'create_prompt', 'rules_token': token,
                                  'segment_id': segment['id'], 'pid': 'A',
                                  'intro': '开场'})
    role = ok(client, 'write', {'action': 'create_role', 'project_id': project['id'],
                                'name': '米小满', 'desc': '测试角色'})
    request = ok(client, 'write', {'action': 'create_asset_request',
                                   'project_id': project['id'],
                                   'type': '人物参考', 'cat1': '角色定妆',
                                   'owner': role['name'], 'need': '缺定妆图',
                                   'desc': '正面半身', 'gen_prompt': '正面半身定妆图',
                                   'image_no': 'pic-lg'})
    assert request['slot'] == ''
    linked = ok(client, 'write', {'action': 'link_asset_request', 'rules_token': token,
                                  'request_id': request['id'], 'prompt_id': prompt['id'],
                                  'slot': 'Picture 2'})
    assert linked['request']['slot'] == 'Picture 2'
    assert linked['prompt']['slots']['ref_image_2'] == request['asset']['id']
    assert linked['prompt']['warnings'][0]['code'] == 'ASSET_WITHOUT_FILE'
    refreshed = ok(client, 'query', {'action': 'detail', 'resource': 'prompt',
                                     'prompt_id': prompt['id']})
    assert refreshed['slots']['ref_image_2'] == request['asset']['id']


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

    full = ok(client, 'admin', {'action': 'create_knowledge_item', 'rules_token': token,
                                'kind': 'rule', 'title': '全文规则', 'body': '第一行\n第二行'})
    summary = ok(client, 'admin', {'action': 'create_knowledge_item', 'rules_token': token,
                                   'kind': 'rule', 'title': '摘要规则', 'read': 'summary',
                                   'body': '长' * 400})
    chapters = ok(client, 'admin', {'action': 'create_knowledge_item', 'rules_token': token,
                                    'kind': 'rule', 'title': '章节规则', 'read': 'chapters',
                                    'body': '# 第一章\n内容甲\n# 第二章\n内容乙'})
    full_detail = ok(client, 'query', {'action': 'detail', 'resource': 'knowledge_item',
                                       'knowledge_id': full['id']})
    assert full_detail['body'] == '第一行\n第二行'
    assert 'versions' not in full_detail and full_detail['version_count'] == 0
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

    first = ok(client, 'admin', {'action': 'edit_knowledge_item', 'rules_token': token,
                                 'knowledge_id': full['id'], 'version': full['version'],
                                 'revision': full['revision'], 'body': '改一', 'save': True})
    second = ok(client, 'admin', {'action': 'edit_knowledge_item', 'rules_token': token,
                                  'knowledge_id': full['id'], 'version': first['version'],
                                  'revision': first['revision'], 'body': '改二', 'save': True})
    current = ok(client, 'query', {'action': 'detail', 'resource': 'knowledge_item',
                                   'knowledge_id': full['id']})
    assert 'versions' not in current and current['version_count'] == 2
    history = ok(client, 'query', {'action': 'list', 'resource': 'knowledge_revision',
                                   'knowledge_id': full['id']})
    assert [item['v'] for item in history['revisions']] == [1, 2]
    detail = ok(client, 'query', {'action': 'detail', 'resource': 'knowledge_revision',
                                  'knowledge_id': full['id'], 'v': 1})
    assert detail['body'] == '改一'
    restored = ok(client, 'admin', {'action': 'restore_knowledge_revision',
                                    'rules_token': token, 'knowledge_id': full['id'],
                                    'version': second['version'], 'v': 1})
    assert restored['body'] == '改一' and restored['restored_from'] == 1


def test_upload_markdown_document_versions_and_limits(client, tmp_path):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '上传剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    shell = ok(client, 'write', {'action': 'create_document', 'rules_token': token,
                                 'project_id': project['id'], 'episode_id': episode['id'],
                                 'type': 'script', 'title': '第01集 · 剧本'})
    old = upload_text(client, '旧正文第一行\n旧正文第二行', document_id=shell['id'],
                      expected_version=shell['version'],
                      expected_revision=shell['revision'], rules_token=token)
    path = tmp_path / '剧本.md'
    path.write_bytes('新正文第一行\r\n新正文第二行\r\n'.encode('utf-8'))

    uploaded = ok(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': shell['id'], 'file_path': str(path),
        'expected_version': old['version'], 'expected_revision': old['revision']})
    assert uploaded['resource'] == 'document'
    assert uploaded['revision'] == old['revision'] + 1
    assert uploaded['version_no'] == old['version_no'] + 1 and uploaded['encoding'] == 'utf-8'
    assert uploaded['chars'] == len('新正文第一行\n新正文第二行\n')

    detail = ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                  'document_id': shell['id']})
    assert detail['draft'] == '新正文第一行\n新正文第二行\n'
    history = ok(client, 'query', {'action': 'detail', 'resource': 'document_revision',
                                   'document_id': shell['id'], 'v': uploaded['version_no']})
    assert history['body'] == '旧正文第一行\n旧正文第二行'

    preview = ok(client, 'write', {
        'action': 'upload_document', 'rules_token': token, 'dry_run': True,
        'document_id': shell['id'],
        'expected_version': uploaded['version'], 'expected_revision': uploaded['revision'],
        'file_path': str(path)})
    assert preview['dry_run'] is True and preview['version_no'] == uploaded['version_no'] + 1
    assert ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                'document_id': shell['id']})['draft'] == detail['draft']

    stale = call(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': shell['id'], 'file_path': str(path),
        'expected_version': old['version'], 'expected_revision': old['revision']})
    assert stale['error']['code'] == 'VERSION_CONFLICT'

    text_file = tmp_path / '说明.txt'
    text_file.write_text('不是 markdown', encoding='utf-8')
    text_uploaded = ok(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': shell['id'], 'file_path': str(text_file),
        'expected_version': uploaded['version'],
        'expected_revision': uploaded['revision']})
    assert text_uploaded['file_name'] == '说明.txt'
    assert ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                'document_id': shell['id']})['draft'] == '不是 markdown'

    pdf = tmp_path / '说明.pdf'
    pdf.write_text('不是文本', encoding='utf-8')
    rejected = call(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': shell['id'], 'file_path': str(pdf),
        'expected_version': text_uploaded['version'],
        'expected_revision': text_uploaded['revision']})
    assert rejected['error']['code'] == 'INVALID_ARGUMENT'
    assert '只支持 .md 或 .txt 文件' in rejected['error']['message']

    big = tmp_path / '超长.md'
    big.write_text('长' * 200001, encoding='utf-8')
    assert call(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': shell['id'], 'file_path': str(big),
        'expected_version': text_uploaded['version'],
        'expected_revision': text_uploaded['revision']})['error']['code'] == 'PAYLOAD_TOO_LARGE'

    gbk = tmp_path / '转码.md'
    gbk.write_bytes('转码正文\n第二行'.encode('gb18030'))
    converted = ok(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': shell['id'], 'file_path': str(gbk),
        'expected_version': text_uploaded['version'],
        'expected_revision': text_uploaded['revision']})
    assert converted['encoding'] == 'gb18030'
    assert converted['version_no'] == text_uploaded['version_no'] + 1
    assert ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                'document_id': shell['id']})['draft'] == '转码正文\n第二行'

    medium = tmp_path / '中等.md'
    medium.write_text('长' * 60000, encoding='utf-8')
    accepted = ok(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': shell['id'], 'file_path': str(medium),
        'expected_version': converted['version'],
        'expected_revision': converted['revision']})
    assert accepted['chars'] == 60000

    missing = call(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': shell['id'], 'file_path': str(path)})
    assert missing['error']['code'] == 'INVALID_ARGUMENT'


def test_upload_markdown_prompt_knowledge_and_reference(client, tmp_path):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '上传资料剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    segment = ok(client, 'write', {'action': 'create_segment',
                                   'episode_id': episode['id'], 'no': 1})
    prompt = ok(client, 'write', {'action': 'create_prompt', 'rules_token': token,
                                  'segment_id': segment['id'], 'pid': 'A'})
    old_prompt = upload_text(client, '旧提示词', prompt_id=prompt['id'],
                             expected_version=prompt['version'],
                             expected_revision=prompt['revision'], rules_token=token)
    prompt_file = tmp_path / '提示词.md'
    prompt_file.write_text('新提示词第一行\n新提示词第二行', encoding='utf-8')
    uploaded = ok(client, 'write', {
        'action': 'upload_document', 'rules_token': token, 'prompt_id': prompt['id'],
        'file_path': str(prompt_file),
        'expected_version': old_prompt['version'],
        'expected_revision': old_prompt['revision']})
    assert uploaded['resource'] == 'prompt'
    assert uploaded['version_no'] == old_prompt['version_no'] + 1
    revision = ok(client, 'query', {'action': 'detail', 'resource': 'prompt_revision',
                                    'prompt_id': prompt['id'],
                                    'v': uploaded['version_no']})
    assert revision['prompt'] == '旧提示词'
    assert ok(client, 'query', {'action': 'detail', 'resource': 'prompt',
                                'prompt_id': prompt['id']})['prompt'] == '新提示词第一行\n新提示词第二行'

    rule = ok(client, 'admin', {'action': 'create_knowledge_item', 'rules_token': token,
                                'kind': 'rule', 'title': '上传规则', 'body': '旧规则正文'})
    rule_file = tmp_path / '规则.md'
    rule_file.write_text('新规则正文', encoding='utf-8')
    uploaded = call(client, 'write', {
        'action': 'upload_document', 'rules_token': token, 'knowledge_id': rule['id'],
        'file_path': str(rule_file),
        'expected_version': rule['version'], 'expected_revision': rule['revision']})
    assert uploaded['error']['code'] == 'ADMIN_REQUIRED'
    ok(client, 'admin', {'action': 'edit', 'knowledge_id': rule['id'], 'body': '新规则正文'})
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


def test_document_write_accepts_id_and_line_operations(client):
    """四阶段文档的局部编辑已停用；用 id 定位仍先返回停用，正文只能整篇上传。"""
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '文档行编辑剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    document = ok(client, 'write', {
        'action': 'create_document', 'rules_token': token,
        'project_id': project['id'], 'episode_id': episode['id'],
        'type': 'storyboard', 'title': '第01集 · 分镜稿'})
    appended = call(client, 'write', {
        'action': 'edit_document', 'rules_token': token, 'id': document['id'],
        'revision': document['revision'], 'operation': 'append_lines',
        'lines': ['§11 结尾']})
    assert appended['error']['code'] == 'ACTION_DISABLED'
    assert '四阶段正文只接受整篇上传覆盖' in appended['error']['message']
    inserted = call(client, 'write', {
        'action': 'edit_document', 'rules_token': token, 'id': document['id'],
        'revision': document['revision'], 'operation': 'insert_lines',
        'anchor_line': 1, 'position': 'after', 'expected_anchor': '第一行',
        'lines': ['插入行']})
    assert inserted['error']['code'] == 'ACTION_DISABLED'
    rejected_sync = call(client, 'write', {
        'action': 'sync_storyboard', 'rules_token': token, 'id': document['id'],
        'version': document['version'], 'revision': document['revision'],
        'content': '第一行\n第二行'})
    assert rejected_sync['error']['code'] == 'ACTION_DISABLED'

    scope = {'project_id': project['id'], 'episode_id': episode['id']}
    director = ok(client, 'write', {'action': 'create_document', **scope, 'type': 'director_design',
                                    'title': '导演稿'})
    upload_text(client, '# 导演稿', document_id=director['id'], expected_version=director['version'],
                expected_revision=director['revision'])
    world = ok(client, 'write', {'action': 'create_document', **scope, 'type': 'world', 'title': '整理结果'})
    upload_text(client, '# 整理结果', document_id=world['id'], expected_version=world['version'],
                expected_revision=world['revision'])
    checks = {f'9.{index}': {'result': 'passed', 'evidence': '已核对'} for index in range(1, 17)}
    checks['9.8.1'] = {'result': 'not_applicable', 'evidence': '本集无换装'}
    ok(client, 'write', {'action': 'save_physical_world_check', **scope,
                         'director_id': director['id'], 'world_id': world['id'], 'checks': checks})
    replaced = upload_text(client, '第一行\n第二行', document_id=document['id'],
                           expected_version=document['version'],
                           expected_revision=document['revision'], rules_token=token)
    detail = ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                  'document_id': document['id']})
    assert detail['draft'] == '第一行\n第二行'

    saved = ok(client, 'write', {'action': 'save_document', 'rules_token': token,
                                 'id': document['id'], 'version': replaced['version']})
    assert saved['version_no'] == replaced['version_no'] + 1

    missing = call(client, 'write', {
        'action': 'edit_document', 'rules_token': token, 'revision': 1,
        'operation': 'append_lines', 'lines': ['无编号']})
    assert missing['error']['code'] == 'INVALID_ARGUMENT'
    assert missing['error']['field'] == 'document_id'
    assert missing['error']['reason'] == '不能为空'


def test_mcp_segment_order_actions(client):
    project = ok(client, 'write', {'action': 'create_project', 'name': '分镜排序剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    batch = ok(client, 'write', {
        'action': 'create_segments', 'episode_id': episode['id'],
        'segments': [{'no': 1, 'intro': 'S01'}, {'no': 2, 'intro': 'S02'},
                     {'no': 3, 'intro': 'S03'}]})
    ids = [item['id'] for item in batch['items']]

    reordered = ok(client, 'write', {
        'action': 'reorder_segments', 'episode_id': episode['id'],
        'ordered_ids': ids[::-1], 'expected_version': episode['version']})
    assert [item['new_order'] for item in reordered['order_changed']] == [1, 3]
    listed = ok(client, 'query', {'action': 'list', 'resource': 'segment',
                                  'episode_id': episode['id']})
    assert [item['id'] for item in listed] == ids[::-1]
    assert [item['order'] for item in listed] == [1, 2, 3]
    by_no = ok(client, 'query', {'action': 'list', 'resource': 'segment',
                                 'episode_id': episode['id'], 'sort': 'no'})
    assert [item['no'] for item in by_no] == [1, 2, 3]

    moved = ok(client, 'write', {'action': 'move_segment', 'segment_id': ids[0],
                                 'to_index': 1})
    assert moved['order_changed']
    listed = ok(client, 'query', {'action': 'list', 'resource': 'segment',
                                  'episode_id': episode['id']})
    assert [item['id'] for item in listed] == [ids[0], ids[2], ids[1]]
    inserted = ok(client, 'write', {
        'action': 'create_segment', 'episode_id': episode['id'],
        'intro': 'S04', 'position': {'after': ids[2]}})
    assert inserted['order'] == 3 and inserted['no'] == 3

    missing = call(client, 'write', {
        'action': 'reorder_segments', 'episode_id': episode['id'],
        'ordered_ids': ids[:-1]})
    assert missing['error']['code'] == 'VALIDATION_FAILED'
    assert set(missing['error']['missing']) == {ids[-1], inserted['id']}

    bad = call(client, 'write', {'action': 'move_segment', 'segment_id': ids[0],
                                 'to_index': 99})
    assert bad['error']['code'] == 'INVALID_ARGUMENT'
    assert bad['error']['field'] == 'to_index'


def test_batch_minimal_examples_and_delete_cascade(client):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '批量示例剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    role = ok(client, 'write', {'action': 'create_role', 'project_id': project['id'],
                                'name': '示例角色', 'desc': '测试'})
    asset = ok(client, 'write', {'action': 'create_asset', 'project_id': project['id'],
                                 'type': '人物参考', 'name': '定妆', 'owner': role['name'],
                                 'cat1': '角色定妆', 'desc': '正面'})
    batch = ok(client, 'write', {
        'action': 'create_segments', 'episode_id': episode['id'],
        'segments': [{'no': 1, 'duration': 5, 'intro': 'S01 空镜',
                      'storyboard': '树冠叶隙，光斑落向地面', 'dialogue': '',
                      'refs': [asset['id']]}]})
    segment = batch['items'][0]
    assert segment['order'] == 1 and segment['duration'] == 5

    prompts = ok(client, 'write', {
        'action': 'create_prompts', 'rules_token': token, 'segment_id': segment['id'],
        'prompts': [{'pid': 'A', 'intro': '四秒空镜',
                     'refs': [asset['id']], 'slots': {'Picture 1': asset['id']}}]})
    prompt = prompts['items'][0]
    assert prompt['slots']['ref_image_1'] == asset['id']
    assert asset['id'] in prompt['refs']

    refused = call(client, 'write', {'action': 'delete_segment', 'segment_id': segment['id']})
    assert refused['error']['code'] == 'REFERENCED'
    removed = ok(client, 'write', {'action': 'delete_segment', 'segment_id': segment['id'],
                                   'force': True})
    assert removed['prompts'] == 1
    assert ok(client, 'query', {'action': 'list', 'resource': 'prompt',
                                'segment_id': segment['id']}) == []


def test_project_scoped_segment_and_prompt_queries(client):
    token = rules_token(client)
    first = ok(client, 'write', {'action': 'create_project', 'name': '项目甲'})
    first_episode = ok(client, 'write', {'action': 'create_episode',
                                         'project_id': first['id'], 'no': 1})
    first_segment = ok(client, 'write', {
        'action': 'create_segment', 'episode_id': first_episode['id'], 'no': 1,
        'intro': '甲的分镜'})
    first_prompt = ok(client, 'write', {
        'action': 'create_prompt', 'rules_token': token, 'segment_id': first_segment['id'],
        'pid': 'A'})

    second = ok(client, 'write', {'action': 'create_project', 'name': '项目乙'})
    second_episode = ok(client, 'write', {'action': 'create_episode',
                                          'project_id': second['id'], 'no': 1})
    second_segment = ok(client, 'write', {
        'action': 'create_segment', 'episode_id': second_episode['id'], 'no': 1,
        'intro': '乙的分镜'})
    ok(client, 'write', {'action': 'create_prompt', 'rules_token': token,
                         'segment_id': second_segment['id'], 'pid': 'A'})

    segments = ok(client, 'query', {'action': 'list', 'resource': 'segment',
                                    'project_id': first['id']})
    assert [item['id'] for item in segments] == [first_segment['id']]
    assert segments[0]['project_id'] == first['id']
    assert segments[0]['episode_id'] == first_episode['id']
    assert segments[0]['order'] == 1

    prompts = ok(client, 'query', {'action': 'list', 'resource': 'prompt',
                                   'project_id': first['id']})
    assert [item['id'] for item in prompts] == [first_prompt['id']]
    assert prompts[0]['project_id'] == first['id']
    assert prompts[0]['segment_id'] == first_segment['id']
    by_episode = ok(client, 'query', {'action': 'list', 'resource': 'prompt',
                                      'episode_id': second_episode['id']})
    assert len(by_episode) == 1
    assert by_episode[0]['segment_id'] == second_segment['id']
    assert by_episode[0]['project_id'] == second['id']

    empty = ok(client, 'write', {'action': 'create_project', 'name': '空项目'})
    assert ok(client, 'query', {'action': 'list', 'resource': 'segment',
                                'project_id': empty['id']}) == []
    assert ok(client, 'query', {'action': 'list', 'resource': 'prompt',
                                'project_id': empty['id']}) == []

    missing_scope = call(client, 'query', {'action': 'list', 'resource': 'segment'})
    assert missing_scope['isError']
    assert missing_scope['error']['field'] == 'episode_id'
    missing_context = call(client, 'query', {'action': 'context'})
    assert missing_context['error']['field'] == 'project_id'


def test_p2_duration_dialogue_and_asset_warning(client):
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': 'P2校验剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})

    bad_duration = call(client, 'write', {
        'action': 'create_segment', 'episode_id': episode['id'], 'no': 1, 'duration': 11})
    assert bad_duration['error']['code'] == 'INVALID_ARGUMENT'
    assert bad_duration['error']['field'] == 'duration'
    assert bad_duration['error']['allowed_values'] == list(range(1, 11))
    assert '最长 10 秒' in bad_duration['error']['reason']

    float_duration = call(client, 'write', {
        'action': 'create_segment', 'episode_id': episode['id'], 'no': 1, 'duration': 2.5})
    assert float_duration['error']['field'] == 'duration'

    script = ok(client, 'write', {
        'action': 'create_document', 'rules_token': token,
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '第01集'})
    upload_text(client, '旁白：海风吹过\n米小满：今天真热', document_id=script['id'],
                expected_version=script['version'],
                expected_revision=script['revision'], rules_token=token)
    segment = ok(client, 'write', {
        'action': 'create_segment', 'episode_id': episode['id'], 'no': 1,
        'duration': 5, 'dialogue': '旁白：海风吹过'})
    assert segment['duration'] == 5

    mismatch = ok(client, 'write', {
        'action': 'update_segment', 'segment_id': segment['id'],
        'version': segment['version'], 'dialogue': '米小满：今天好冷'})
    assert mismatch['dialogue'] == '米小满：今天好冷'
    updated = ok(client, 'write', {
        'action': 'update_segment', 'segment_id': segment['id'],
        'version': mismatch['version'], 'dialogue': '米小满：今天真热'})
    assert updated['dialogue'] == '米小满：今天真热'

    ok(client, 'write', {'action': 'create_role', 'project_id': project['id'],
                         'name': '米小满', 'desc': '测试'})
    request = ok(client, 'write', {
        'action': 'create_asset_request', 'project_id': project['id'],
        'slot': 'Picture 1', 'type': '人物参考', 'cat1': '角色定妆',
        'owner': '米小满', 'need': '缺定妆', 'desc': '正面', 'gen_prompt': '正面定妆',
        'image_no': 'pic-w'})
    prompt = ok(client, 'write', {
        'action': 'create_prompt', 'rules_token': token, 'segment_id': segment['id'],
        'pid': 'A', 'refs': [request['asset']['id']]})
    assert prompt['warnings'] == [{
        'code': 'ASSET_WITHOUT_FILE', 'asset_id': request['asset']['id'],
        'field': 'refs', 'reason': '素材还没有文件', 'allowed_values': []}]

    bad_slot = call(client, 'write', {
        'action': 'create_prompt', 'rules_token': token, 'segment_id': segment['id'],
        'pid': 'B', 'slots': {'Picture 5': request['asset']['id']}})
    assert bad_slot['error']['code'] == 'INVALID_ARGUMENT'
    assert bad_slot['error']['field'] == 'slot'
    assert bad_slot['error']['allowed_values'][0] == 'Picture 1'


def test_image_no_required_and_validation(client):
    """图片类提需求必须带编号；编号与依赖按项目口径校验。"""
    project = ok(client, 'write', {'action': 'create_project', 'name': '编号校验剧'})
    episode = ok(client, 'write', {'action': 'create_episode', 'project_id': project['id'], 'no': 1})
    segment = ok(client, 'write', {'action': 'create_segment', 'episode_id': episode['id'],
                                   'no': 1, 'duration': 5, 'intro': '第一段'})
    segment2 = ok(client, 'write', {'action': 'create_segment', 'episode_id': episode['id'],
                                    'no': 2, 'duration': 5, 'intro': '第二段'})
    role = ok(client, 'write', {'action': 'create_role', 'project_id': project['id'],
                                'name': '米小满', 'desc': '测试'})

    missing = call(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment['id'],
        'type': '人物参考', 'cat1': '角色定妆', 'owner': role['name'],
        'need': '缺图', 'desc': '缺图', 'gen_prompt': '无图'})
    assert missing['error']['field'] == 'image_no'

    master = ok(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment['id'],
        'type': '场景', 'cat1': '场景', 'need': '房间母版', 'desc': '北面机位',
        'gen_prompt': '房间北面机位空景', 'image_no': 'room-n'})
    assert master['image_no'] == 'room-n'

    duplicated = call(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment['id'],
        'type': '场景', 'cat1': '场景', 'need': '重复编号', 'desc': '重复',
        'gen_prompt': '重复', 'image_no': 'room-n'})
    assert duplicated['error']['code'] == 'DUPLICATE_IMAGE_NO'

    # 同段编号重复被拒绝；其他段复用同编号合法，同段依赖优先命中本段。
    ok(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment2['id'],
        'type': '场景', 'cat1': '场景', 'need': '另一段同编号', 'desc': 'x',
        'gen_prompt': '另一段', 'image_no': 'room-n'})
    variant = ok(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment2['id'],
        'type': '场景', 'cat1': '场景', 'need': '变体图', 'desc': '雨天',
        'gen_prompt': '雨天变体', 'image_no': 'room-rain',
        'depends_on': [{'image_no': 'room-n', 'relation': '同机位变体'}]})
    assert variant['depends_on'][0]['image_no'] == 'room-n'

    # 依赖指向不存在的编号直接拒绝。
    ghost = call(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment2['id'],
        'type': '场景', 'cat1': '场景', 'need': '悬空依赖', 'desc': 'x',
        'gen_prompt': '悬空', 'image_no': 'room-sun',
        'depends_on': [{'image_no': 'none-x', 'relation': ''}]})
    assert ghost['error']['code'] == 'DEPENDENCY_NOT_FOUND'

    # 第三段没有自己的 room-n，项目里已有两段同编号，从第三段依赖会歧义拒绝。
    segment3 = ok(client, 'write', {'action': 'create_segment', 'episode_id': episode['id'],
                                    'no': 3, 'duration': 5, 'intro': '第三段'})
    ambiguous = call(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment3['id'],
        'type': '场景', 'cat1': '场景', 'need': '跨段依赖', 'desc': 'x',
        'gen_prompt': '跨段', 'image_no': 'room-t',
        'depends_on': [{'image_no': 'room-n', 'relation': ''}]})
    assert ambiguous['error']['code'] == 'AMBIGUOUS_IMAGE_NO'

    # 自依赖拒绝；编号超过 20 字符拒绝。
    self_dep = call(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment3['id'],
        'type': '场景', 'cat1': '场景', 'need': '自依赖', 'desc': 'x',
        'gen_prompt': '自依赖', 'image_no': 'room-self',
        'depends_on': ['room-self']})
    assert self_dep['error']['code'] == 'INVALID_ARGUMENT'
    too_long = call(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment3['id'],
        'type': '场景', 'cat1': '场景', 'need': '超长编号', 'desc': 'x',
        'gen_prompt': '超长', 'image_no': 'x' * 21})
    assert too_long['error']['field'] == 'image_no'

    # 参考图收敛单张主参考：不能引用自己；不再接受参考列表；主参考指向声音编号拒绝。
    self_ref = call(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment3['id'],
        'type': '场景', 'cat1': '场景', 'need': '自引用', 'desc': 'x',
        'gen_prompt': '自引用', 'image_no': 'room-self2',
        'ref_images': ['room-self2']})
    assert self_ref['error']['code'] == 'INVALID_ARGUMENT'
    ok(client, 'write', {'action': 'create_asset_request', 'segment_id': segment3['id'],
                         'type': '声音', 'cat1': '配音', 'owner': role['name'],
                         'need': '冒烟音色', 'desc': 'x',
                         'gen_prompt': '冒烟音', 'image_no': 'voice-smk'})
    sound_main = call(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment3['id'],
        'type': '场景', 'cat1': '场景', 'need': '参考声音', 'desc': 'x',
        'gen_prompt': 'x', 'image_no': 'room-ref1',
        'main_image': 'voice-smk'})
    assert sound_main['error']['code'] == 'INVALID_ARGUMENT'
    sound_dep = call(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment3['id'],
        'type': '场景', 'cat1': '场景', 'need': '依赖声音', 'desc': 'x',
        'gen_prompt': 'x', 'image_no': 'room-ref2',
        'depends_on': [{'image_no': 'voice-smk', 'relation': ''}]})
    assert sound_dep['error']['code'] == 'INVALID_ARGUMENT'
    sound_req = call(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment3['id'],
        'type': '声音', 'cat1': '配音', 'owner': role['name'],
        'need': '声音带依赖', 'desc': 'x',
        'gen_prompt': 'x', 'image_no': 'voice-smk2',
        'main_image': 'room-n'})
    assert sound_req['error']['message'] == '声音素材不设依赖与参考，只登记素材编号'

    ok(client, 'write', {
        'action': 'delete_asset_request', 'request_id': master['id']})


def test_batch_asset_requests_allow_forward_dependencies(client):
    """同一批提交：编号可前向依赖；同段同编号整批拒绝。"""
    project = ok(client, 'write', {'action': 'create_project', 'name': '同批依赖剧'})
    episode = ok(client, 'write', {'action': 'create_episode', 'project_id': project['id'], 'no': 1})
    segment = ok(client, 'write', {'action': 'create_segment', 'episode_id': episode['id'],
                                   'no': 1, 'duration': 5, 'intro': '第一段'})

    batch = ok(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment['id'],
        'type': '场景', 'cat1': '场景', 'need': '批量',
        'requests': [
            {'type': '场景', 'cat1': '场景', 'need': '母版', 'desc': '北面',
             'gen_prompt': '房间北面', 'image_no': 'bat-1'},
            {'type': '场景', 'cat1': '场景', 'need': '南面', 'desc': '相依北面',
             'gen_prompt': '房间南面', 'image_no': 'bat-2',
             'depends_on': [{'image_no': 'bat-1', 'relation': '反向机位'}]},
            {'type': '场景', 'cat1': '场景', 'need': '雨天', 'desc': '雨天',
             'gen_prompt': '雨天', 'image_no': 'bat-3',
             'depends_on': [{'image_no': 'bat-2', 'relation': '同机位变体'}]},
        ]})
    items = batch['requests']
    assert [item['image_no'] for item in items] == ['bat-1', 'bat-2', 'bat-3']
    assert items[2]['depends_on'][0]['image_no'] == 'bat-2'

    refed = ok(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment['id'],
        'type': '场景', 'cat1': '场景', 'need': '带参考图', 'desc': 'x',
        'gen_prompt': '用 [bat-1] 作模板? 不：模板用 depends_on；参考只列主图',
        'image_no': 'bat-4',
        'main_image': 'bat-1'})
    assert refed['main_image'] == 'bat-1'
    asset_detail = ok(client, 'query', {'action': 'detail', 'resource': 'asset',
                                        'asset_id': refed['asset']['id']})
    assert asset_detail['main_image'] == 'bat-1'
    listed_assets = ok(client, 'query', {'action': 'list', 'resource': 'asset',
                                         'project_id': project['id']})
    assert next(a for a in listed_assets if a['id'] == refed['asset']['id'])['main_image'] \
        == 'bat-1'

    listed = ok(client, 'query', {'action': 'list', 'resource': 'asset_request',
                                  'project_id': project['id'], 'status': 'pending'})
    assert len(listed) == 4

    duplicate = call(client, 'write', {
        'action': 'create_asset_request', 'segment_id': segment['id'],
        'requests': [
            {'type': '场景', 'cat1': '场景', 'need': 'a', 'desc': 'a',
             'gen_prompt': 'a', 'image_no': 'dup'},
            {'type': '场景', 'cat1': '场景', 'need': 'b', 'desc': 'b',
             'gen_prompt': 'b', 'image_no': 'dup'},
        ]})
    assert duplicate['error']['code'] == 'DUPLICATE_IMAGE_NO'


def test_asset_detail_carries_image_no(client):
    """素材详情和列表都带编号与依赖；需求响应入库时编号保留自己的。"""
    project = ok(client, 'write', {'action': 'create_project', 'name': '素材编号剧'})
    role = ok(client, 'write', {'action': 'create_role', 'project_id': project['id'],
                                'name': '米小满', 'desc': '测试'})
    created = ok(client, 'write', {
        'action': 'create_asset', 'project_id': project['id'],
        'type': '人物参考', 'name': '页面定妆', 'owner': role['name'],
        'cat1': '角色定妆', 'desc': '正面'})
    assert created['image_no'] == 'pic-1'
    edited = ok(client, 'write', {
        'action': 'edit_asset', 'asset_id': created['id'], 'version': created['version'],
        'image_no': 'page-1', 'depends_on': [{'image_no': 'page-0', 'relation': '母版重绘'}]})
    assert edited['image_no'] == 'page-1'
    detail = ok(client, 'query', {'action': 'detail', 'resource': 'asset',
                                  'asset_id': created['id']})
    assert detail['depends_on'][0]['image_no'] == 'page-0'
    listed = ok(client, 'query', {'action': 'list', 'resource': 'asset',
                                  'project_id': project['id']})
    assert listed[0]['image_no'] == 'page-1'


def test_upload_reports_all_independent_argument_errors(client, tmp_path):
    """上传参数一次报全：可独立确定的问题一起列出，且不产生任何写入。"""
    token = rules_token(client)
    project = ok(client, 'write', {'action': 'create_project', 'name': '参数汇总剧'})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    shell = ok(client, 'write', {'action': 'create_document', 'rules_token': token,
                                 'project_id': project['id'], 'episode_id': episode['id'],
                                 'type': 'script', 'title': '第01集 · 剧本'})
    document = upload_text(client, '原正文', document_id=shell['id'],
                           expected_version=shell['version'],
                           expected_revision=shell['revision'], rules_token=token)
    text_file = tmp_path / '说明.pdf'
    text_file.write_text('不是文本', encoding='utf-8')

    failed = call(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': document['id'], 'file_path': str(text_file)})
    assert failed['error']['code'] == 'INVALID_ARGUMENT'
    issues = failed['error']['errors']
    assert [item['field'] for item in issues] == [
        'file_path', 'expected_version', 'expected_revision']
    assert all(item['reason'] for item in issues)
    detail = ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                  'document_id': document['id']})
    assert detail['draft'] == '原正文' and detail['revision'] == document['revision']

    knowledge = ok(client, 'admin', {
        'action': 'create_knowledge_item', 'rules_token': token,
        'kind': 'rule', 'type': 'skill', 'skill_id': 'upload-target-dup',
        'title': '上传重复目标', 'body': '规则正文', 'scope': [], 'tasks': []})
    good_file = tmp_path / '正文.md'
    good_file.write_text('新正文', encoding='utf-8')
    duplicated = call(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': document['id'], 'knowledge_id': knowledge['id'],
        'file_path': str(good_file), 'expected_version': document['version'],
        'expected_revision': document['revision']})
    assert duplicated['error']['code'] == 'INVALID_ARGUMENT'
    assert [item['field'] for item in duplicated['error']['errors']] == ['document_id']
    assert duplicated['error']['field'] == 'document_id'

    fixed = ok(client, 'write', {
        'action': 'upload_document', 'rules_token': token,
        'document_id': document['id'], 'file_path': str(good_file),
        'expected_version': document['version'],
        'expected_revision': document['revision']})
    assert fixed['resource'] == 'document' and fixed['chars'] == len('新正文')


def test_mcp_calls_log_timing_without_content(client, tmp_path):
    """技能、查询和写入都留下可关联的开始与完成记录；不写正文和绝对路径。"""
    token = rules_token(client)
    ok(client, 'query', {'action': 'list', 'resource': 'project'})
    call(client, 'write', {'action': 'upload_document', 'rules_token': token})
    log = tmp_path / 'logs' / 'control.jsonl'

    def read_rows():
        if not log.exists():
            return []
        rows = []
        for line in log.read_text(encoding='utf-8').splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
        return rows

    def finished():
        return [item for item in read_rows()
                if item.get('event_type') == 'drama_mcp.call_finished'
                and item.get('tool') in ('query_drama', 'write_drama')]

    rows = eventually(finished)
    queried = next(item for item in rows
                   if item['tool'] == 'query_drama' and item['status'] == 'ok')
    failed = next(item for item in rows
                  if item['tool'] == 'write_drama' and item['status'] == 'error')
    assert queried['response_bytes'] > 0 and queried['duration_ms'] >= 0
    assert failed['error_code'] == 'INVALID_ARGUMENT'
    assert failed['action'] == 'upload_document'
    assert 'wait_ms' not in failed
    starts = [item for item in read_rows() if item.get('event_type') == 'drama_mcp.call_started']
    traces = {item['trace_id'] for item in starts}
    assert {queried['trace_id'], failed['trace_id']} <= traces
    text = json.dumps(read_rows(), ensure_ascii=False)
    assert '原正文' not in text and str(tmp_path) not in text


def test_mcp_review_wait_logged_only_when_wait_happens(tmp_path):
    """真实审核等待才写等待耗时和审核编号，保存与审核结果分别保留。"""
    from backend.diagnostics import Diagnostics
    from backend.drama import mcp_api

    diagnostics = Diagnostics(tmp_path / 'logs', {
        'queue_capacity': 100, 'rotate_mb': 1, 'file_total_limit_mb': 2,
        'spool_limit_mb': 1, 'file_retention_days': 1})

    def with_wait(payload):
        started = time.monotonic()
        time.sleep(0.02)
        mcp_api.note_review_wait(started, 'rv-1')
        return {'ok': True, 'data': {'status': 'passed', 'review_id': 'rv-1'}}

    def without_wait(payload):
        return {'ok': True, 'data': {'id': 'doc-1'}}

    try:
        mcp_api._call(diagnostics, 'write_drama', {'action': 'submit_prompt_review'}, with_wait)
        mcp_api._call(diagnostics, 'write_drama', {'action': 'save_document'}, without_wait)
    finally:
        diagnostics.close()
    rows = [json.loads(line) for line in
            (tmp_path / 'logs' / 'control.jsonl').read_text(encoding='utf-8').splitlines()]
    finished = [item for item in rows if item['event_type'] == 'drama_mcp.call_finished']
    waited = next(item for item in finished if item.get('review_id') == 'rv-1')
    plain = next(item for item in finished if not item.get('review_id'))
    assert waited['wait_ms'] >= 10 and waited['review_result'] == 'passed'
    assert plain['save_result'] == 'ok' and 'wait_ms' not in plain


def test_mcp_log_params_hash_and_scope(tmp_path):
    """同参数同指纹且凭证不影响指纹；完成记录带排队时间、关联标识和阶段。"""
    from backend.diagnostics import Diagnostics
    from backend.drama import mcp_api

    diagnostics = Diagnostics(tmp_path / 'logs', {
        'queue_capacity': 100, 'rotate_mb': 1, 'file_total_limit_mb': 2,
        'spool_limit_mb': 1, 'file_retention_days': 1})

    def echo(payload):
        return {'ok': True, 'data': {}}

    try:
        mcp_api._call(diagnostics, 'query_drama',
                      {'action': 'detail', 'resource': 'project', 'project_id': 'P1'},
                      echo, 7)
        mcp_api._call(diagnostics, 'query_drama',
                      {'action': 'detail', 'resource': 'project', 'project_id': 'P1'},
                      echo, None)
        mcp_api._call(diagnostics, 'query_drama',
                      {'action': 'detail', 'resource': 'project', 'project_id': 'P2'},
                      echo, None)
        mcp_api._call(diagnostics, 'query_drama',
                      {'action': 'detail', 'resource': 'project', 'project_id': 'P1',
                       'rules_token': 'rt_aaa'},
                      echo, None)
        mcp_api._call(diagnostics, 'write_drama',
                      {'action': 'create_prompts', 'segment_id': 'S1',
                       'rules_token': 'rt_aaa'}, echo, 0)
        mcp_api._call(diagnostics, 'suggestion',
                      {'action': 'query', 'stage': '写剧本', 'project_id': 'P1'}, echo, None)
    finally:
        diagnostics.close()
    rows = [json.loads(line) for line in
            (tmp_path / 'logs' / 'control.jsonl').read_text(encoding='utf-8').splitlines()]
    finished = [item for item in rows if item['event_type'] == 'drama_mcp.call_finished']
    started = [item for item in rows if item['event_type'] == 'drama_mcp.call_started']

    same_hash = finished[0]['params_hash']
    assert same_hash == finished[1]['params_hash']
    assert finished[3]['params_hash'] == same_hash  # 凭证不同不影响指纹
    assert finished[1]['params_hash'] != finished[2]['params_hash']  # P2 与 P1 参数不同
    assert finished[2]['params_hash'] != same_hash
    assert started[0]['params_hash'] == same_hash

    queued = finished[0]
    assert queued['queue_wait_ms'] == 7 and queued['project_id'] == 'P1'
    assert 'queue_wait_ms' not in finished[1]  # 无排队头不虚记

    prompts = finished[4]
    assert prompts['stage'] == '写提示词' and prompts['segment_id'] == 'S1'
    assert prompts['queue_wait_ms'] == 0  # 出队即执行也如实记录
    suggestion = finished[5]
    assert suggestion['stage'] == '写剧本' and suggestion['project_id'] == 'P1'
    assert json.dumps(rows, ensure_ascii=False).count('rt_aaa') == 0  # 凭证不入日志


def test_mcp_routes_log_queue_wait_from_header(client, tmp_path):
    """路由从内部请求头读取桥内排队时间并写入完成记录。"""
    response = client.post('/api/drama-mcp/query', json={'action': 'list', 'resource': 'project'},
                           headers={'x-mcp-queue-wait-ms': '123'})
    assert response.status_code == 200, response.text
    response = client.post('/api/drama-mcp/query', json={'action': 'list', 'resource': 'project'},
                           headers={'x-mcp-queue-wait-ms': 'bad'})
    assert response.status_code == 200, response.text

    def finished_rows():
        log = tmp_path / 'logs' / 'control.jsonl'
        if not log.exists():
            return []
        rows = []
        for line in log.read_text(encoding='utf-8').splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if item.get('event_type') == 'drama_mcp.call_finished' \
                    and item.get('tool') == 'query_drama':
                rows.append(item)
        return rows

    rows = eventually(lambda: [item for item in finished_rows() if 'queue_wait_ms' in item] or None)
    assert rows[0]['queue_wait_ms'] == 123
    others = [item for item in finished_rows() if 'queue_wait_ms' not in item]
    assert len(others) >= 1  # 非法头留空，不写入


# ---------------------------------------------------------------- 生图交接（MCP 入口）
def rest_ok(response):
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload.get('ok'), payload
    return payload['data']


def seed_image_handoff_episode(client, name='生图交接剧'):
    """建项目、集、场和带镜号覆盖的生成段；不建采用规划。"""
    project = ok(client, 'write', {'action': 'create_project', 'name': name})
    episode = ok(client, 'write', {'action': 'create_episode',
                                   'project_id': project['id'], 'no': 1})
    scene = rest_ok(client.post('/api/drama/episodes/%s/scenes' % episode['id'],
                                json={'title': '场01', 'location': '室内', 'time': '日'}))
    segment = rest_ok(client.post('/api/drama/episodes/%s/segments' % episode['id'], json={
        'no': 1, 'duration': 5, 'intro': '第一段', 'scene_id': scene['id'],
        'shot_coverage': [{'shot': 'S01', 'start': 0, 'end': 5}]}))
    return project, episode, segment


def test_image_precheck_without_requests_returns_template(client):
    """MCP 预检不带 requests 时返回空白模板与图位，不签发回执。"""
    project, episode, segment = seed_image_handoff_episode(client, '生图模板剧')
    data = ok(client, 'write', {'action': 'precheck_image_requests',
                                'project_id': project['id'],
                                'episode_id': episode['id']})
    assert data['valid'] is None and data['received'] is False
    assert data['receipt'] is None and data['checklist']
    template = data['template']
    assert template['adopted'] == {'storyboard': None, 'image_plan': None}
    assert {'图号绑定表', '路线记录', '生成前检查表'} <= set(template['request_template'])
    assert template['segments'][0]['segment_id'] == segment['id']
    assert template['segments'][0]['shots'] == [{'shot': 'S01', 'frame_count': 1}]


def test_image_precheck_without_plan_is_not_blocked_and_writes_nothing(client):
    """没有已放行素材规划表时预检不再因规划报错；缺三项表仍逐项提示，且不产生需求。"""
    project, episode, segment = seed_image_handoff_episode(client, '生图预检剧')
    data = ok(client, 'write', {'action': 'precheck_image_requests',
                                'project_id': project['id'],
                                'episode_id': episode['id'],
                                'requests': [{
                                    'segment_id': segment['id'], 'shot': 'S01',
                                    'frame': 1, 'image_no': 'handoff-1',
                                    'type': '场景', 'cat1': '场景', 'need': '画面',
                                    'desc': '画面', 'gen_prompt': '画面',
                                    'gen_mode': 'text_to_image'}]})
    assert data['valid'] is False and data['received'] is False
    assert data['receipt'] is None
    codes = {item['code'] for item in data['errors']}
    assert 'IMAGE_PLAN_REQUIRED' not in codes
    assert {'BINDING_TABLE_MISSING', 'ROUTE_MISSING', 'CHECKLIST_MISSING'} <= codes
    assert any('素材规划' in item for item in data.get('hints') or [])
    assert any('素材规划' in item for item in data.get('missing') or [])
    listed = ok(client, 'query', {'action': 'image_requests',
                                  'episode_id': episode['id']})
    assert listed['count'] == 0


def test_image_requests_verify_returns_read_back_and_summary(client):
    """image_requests 查询带 verify 时返回回读结果、规划汇总与独立计数。"""
    project, episode, segment = seed_image_handoff_episode(client, '生图回读剧')
    data = ok(client, 'query', {'action': 'image_requests',
                                'episode_id': episode['id'], 'verify': True})
    assert data['count'] == 0 and data['items'] == []
    assert data['verified'] == {'ok': True, 'checked': 0, 'mismatches': []}
    assert data['read_back']['count'] == 0
    assert set(data['counts']) == {'positions', 'planned', 'registered',
                                   'reuse_relations', 'reused', 'waiting', 'ready'}
    assert data['plan_items'] == [] and data['unmatched'] == []
    assert data['summary']['counts'] == data['counts']

