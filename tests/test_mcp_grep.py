"""直播与短剧 MCP grep 的完整回归：关键词、筛选交集、资源、分页、历史和错误。"""
from test_core import client  # noqa: F401  pytest 复用隔离客户端

from backend.database import Entity


def ok(response):
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload.get('ok'), payload
    return payload['data']


def drama_project(client, name='搜索剧'):
    project = ok(client.post('/api/drama/projects', json={'name': name}))
    episode = ok(client.post('/api/drama/projects/%s/episodes' % project['id'],
                             json={'no': 1, 'title': '第01集'}))
    segment = ok(client.post('/api/drama/episodes/%s/segments' % episode['id'],
                             json={'no': 1, 'duration': 5, 'intro': '普通分镜介绍'}))
    prompt = ok(client.post('/api/drama/segments/%s/prompts' % segment['id'],
                            json={'pid': 'A', 'intro': '普通提示词介绍',
                                  'prompt': '镜头一 围裙\n镜头二 胸牌\n镜头三 其他'}))
    return project, episode, segment, prompt


def drama_grep(client, payload):
    return ok(client.post('/api/drama-mcp/query', json={'action': 'grep', **payload}))


def live_grep(client, payload):
    result = client.post('/api/mcp/query', json={'action': 'grep', **payload}).json()
    if result.get('isError'):
        return result
    assert result.get('action') == 'grep', result
    return result


def live_dataset(client):
    service = client.service
    with service.lock, service.db.transaction() as db:
        avatar = service.db.add(db, 'avatar', {
            'name': '人物关键词', 'persona': '第一行 人物关键词\n第二行 人设补充'}, 'ready')
        scene = service.db.add(db, 'scene', {
            'avatar_id': avatar.id, 'name': '场景关键词',
            'appearance': '外观关键词', 'background': '背景关键词'}, 'ready')
        batch = service.db.add(db, 'planning_batch', {
            'avatar_id': avatar.id, 'scene_id': scene.id,
            'brief': {'title': '批次关键词', 'requirements': '要求关键词',
                      'pose_ids': ['pose-1'], 'amplitude': '轻微'},
        }, 'open', avatar.id)
        card = service.db.add(db, 'planning_card', {
            'script': {'name': '策略关键词', 'purpose': 'idle', 'category': '普通说话',
                       'emotion': '平静', 'reason': '理由关键词',
                       'prompt': '第一行\n第二行 提示词关键词 附加词',
                       'process': '', 'constraints': '', 'group_description': ''},
            'prompts': [{'id': 'prompt-1', 'name': '提示词1',
                         'content': '第一行\n第二行 提示词关键词 附加词',
                         'revision': 1}],
            'script_revision': 1,
        }, 'ready', batch.id)
        asset = service.db.add(db, 'asset', {
            'avatar_id': avatar.id, 'scene_id': scene.id, 'type': 'video',
            'name': '素材关键词', 'description': '素材说明关键词',
            'category': '普通说话', 'emotions': ['平静'],
        }, 'ready')
        pose = service.db.add(db, 'pose', {
            'avatar_id': avatar.id, 'scene_id': scene.id,
            'name': '姿态关键词', 'description': '姿态说明关键词',
        }, 'ready')
        revision = service.db.add(db, 'planning_revision', {
            'script': {'name': '历史策略'},
            'prompts': [{'id': 'prompt-1', 'name': '历史提示词',
                         'content': '历史版本关键词', 'revision': 1}],
        }, 'saved', card.id)
    return {'avatar': avatar, 'scene': scene, 'batch': batch, 'card': card,
            'asset': asset, 'pose': pose, 'revision': revision}


def test_drama_grep_keyword_modes_lines_and_context(client):
    project, episode, segment, prompt = drama_project(client)
    document = ok(client.post('/api/drama/documents', json={
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '命名标记剧本',
        'draft': '第一行 围裙\n第二行 围裙 胸牌\n第三行 胸牌\n第四行 其他'}))

    all_hits = drama_grep(client, {
        'keywords': ['围裙', '胸牌'], 'mode': 'all', 'resources': ['document'],
        'project_id': project['id']})
    assert all_hits['total'] == 1
    assert all_hits['hits'][0]['line_no'] == 2
    assert all_hits['hits'][0]['line'] == '第二行 围裙 胸牌'
    assert set(all_hits['hits'][0]['matches']) == {'围裙', '胸牌'}

    any_hits = drama_grep(client, {
        'keywords': ['围裙', '胸牌'], 'mode': 'any', 'resources': ['document'],
        'project_id': project['id']})
    assert any_hits['total'] == 3
    assert [item['line_no'] for item in any_hits['hits']] == [1, 2, 3]

    with_context = drama_grep(client, {
        'keywords': ['胸牌'], 'resources': ['document'], 'project_id': project['id'],
        'context_lines': 1})
    second = next(item for item in with_context['hits'] if item['line_no'] == 2)
    assert second['before'] == ['第一行 围裙']
    assert second['after'] == ['第三行 胸牌']

    title_hit = drama_grep(client, {
        'keywords': ['命名标记'], 'resources': ['document'], 'project_id': project['id']})
    assert title_hit['total'] == 1
    assert title_hit['hits'][0]['field'] == 'title'
    assert title_hit['hits'][0]['line_no'] == 0
    assert title_hit['hits'][0]['id'] == document['id']

    prompt_hits = drama_grep(client, {
        'keywords': ['胸牌'], 'resources': ['prompt'], 'project_id': project['id']})
    assert prompt_hits['total'] == 1
    assert prompt_hits['hits'][0]['field'] == 'prompt'
    assert prompt_hits['hits'][0]['line_no'] == 2
    assert prompt_hits['hits'][0]['prompt_id'] == prompt['id']
    assert prompt_hits['hits'][0]['segment_id'] == segment['id']


def test_drama_grep_filters_intersect_and_resource_scope(client):
    project_a, episode_a, segment_a, prompt_a = drama_project(client, '筛选甲')
    project_b, episode_b, segment_b, prompt_b = drama_project(client, '筛选乙')
    doc_a = ok(client.post('/api/drama/documents', json={
        'project_id': project_a['id'], 'episode_id': episode_a['id'], 'type': 'script',
        'title': '甲剧本', 'draft': '甲项目 交集关键词'}))
    ok(client.post('/api/drama/documents', json={
        'project_id': project_b['id'], 'episode_id': episode_b['id'], 'type': 'script',
        'title': '乙剧本', 'draft': '乙项目 交集关键词'}))
    archived = ok(client.post('/api/drama/documents', json={
        'project_id': project_a['id'], 'episode_id': episode_a['id'], 'type': 'storyboard',
        'title': '甲分镜', 'draft': '甲分镜 交集关键词'}))
    with client.service.lock, client.service.db.transaction() as db:
        client.service.db.change(db.get(Entity, doc_a['id']),
                                 {**db.get(Entity, doc_a['id']).data, 'archived': False},
                                 status='final')
        client.service.db.change(db.get(Entity, archived['id']),
                                 {**db.get(Entity, archived['id']).data, 'archived': True},
                                 status='archived')

    filtered = drama_grep(client, {
        'keywords': ['交集关键词'], 'resources': ['document'],
        'project_id': project_a['id'], 'episode_id': episode_a['id'],
        'type': 'script', 'status': 'final', 'archived': False})
    assert filtered['total'] == 1
    assert filtered['hits'][0]['id'] == doc_a['id']

    no_match = drama_grep(client, {
        'keywords': ['交集关键词'], 'resources': ['document'],
        'project_id': project_a['id'], 'type': 'world'})
    assert no_match['total'] == 0

    only_prompt = drama_grep(client, {
        'keywords': ['胸牌'], 'resources': ['prompt'], 'project_id': project_a['id'],
        'segment_id': segment_a['id']})
    assert only_prompt['total'] == 1
    assert only_prompt['hits'][0]['id'] == prompt_a['id']

    ok(client.post('/api/drama/projects/%s/roles' % project_a['id'], json={
        'name': '陆不懂', 'desc': '测试角色'}))
    asset = ok(client.post('/api/drama/projects/%s/assets' % project_a['id'], json={
        'type': '人物参考', 'name': '甲人物图', 'owner': '陆不懂',
        'cat1': '角色定妆', 'desc': '素材交集关键词'}))
    asset_hit = drama_grep(client, {
        'keywords': ['素材交集关键词'], 'resources': ['asset'],
        'project_id': project_a['id'], 'owner': '陆不懂',
        'cat1': '角色定妆'})
    assert asset_hit['total'] == 1
    assert asset_hit['hits'][0]['id'] == asset['id']

    rule = ok(client.post('/api/drama/knowledge', json={
        'kind': 'rule', 'title': '分镜规则', 'body': '规则正文 交集关键词',
        'scope': [project_a['id']], 'tasks': ['storyboard']}))
    rule_hit = drama_grep(client, {
        'keywords': ['交集关键词'], 'resources': ['knowledge_item'],
        'project_id': project_a['id'], 'kind': 'rule', 'tasks': ['storyboard']})
    assert rule_hit['total'] == 1
    assert rule_hit['hits'][0]['id'] == rule['id']
    wrong_task = drama_grep(client, {
        'keywords': ['交集关键词'], 'resources': ['knowledge_item'],
        'project_id': project_a['id'], 'tasks': ['script']})
    assert wrong_task['total'] == 0


def test_drama_grep_history_reference_pagination_regex_and_errors(client):
    project, episode, segment, prompt = drama_project(client)
    document = ok(client.post('/api/drama/documents', json={
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '历史文档', 'draft': '版本一 历史关键词'}))
    saved = ok(client.post('/api/drama/documents/%s/save' % document['id'],
                           json={'version': document['version']}))
    updated = ok(client.put('/api/drama/documents/%s' % document['id'], json={
        'version': saved['version'], 'revision': saved['revision'],
        'content': '版本二 历史关键词'}))
    ok(client.post('/api/drama/documents/%s/save' % document['id'],
                  json={'version': updated['version']}))

    revisions = drama_grep(client, {
        'keywords': ['历史关键词'], 'resources': ['document_revision'],
        'project_id': project['id']})
    assert revisions['total'] == 2
    assert {item['v'] for item in revisions['hits']} == {1, 2}

    with client.service.lock, client.service.db.transaction() as db:
        reference = client.service.db.add(db, 'drama_knowledge_item', {
            'kind': 'reference', 'title': '参考字幕', 'body': '参考正文',
            'type': '内容', 'source': {'bvid': 'BV1n7EvzYEyn'},
            'segments': [{'start': 1.0, 'end': 2.0, 'text': '字幕参考关键词'},
                         {'start': 3.0, 'end': 4.0, 'text': '其他字幕'}],
            'scope': [], 'tasks': ['reference'],
        }, 'active')
    reference_hit = drama_grep(client, {
        'keywords': ['字幕参考关键词'], 'resources': ['reference_episode']})
    assert reference_hit['total'] == 1
    assert reference_hit['hits'][0]['field'] == 'segment'
    assert reference_hit['hits'][0]['start'] == 1.0
    assert reference_hit['hits'][0]['source']['bvid'] == 'BV1n7EvzYEyn'

    paging_doc = ok(client.post('/api/drama/documents', json={
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '分页文档',
        'draft': '\n'.join('第%d行 分页关键词' % index for index in range(1, 6))}))
    page = drama_grep(client, {
        'keywords': ['分页关键词'], 'resources': ['document'],
        'project_id': project['id'], 'type': 'script', 'limit': 2, 'offset': 0})
    assert page['total'] == 5
    assert len(page['hits']) == 2
    assert page['has_more'] is True
    tail = drama_grep(client, {
        'keywords': ['分页关键词'], 'resources': ['document'],
        'project_id': project['id'], 'type': 'script', 'limit': 2, 'offset': 4})
    assert len(tail['hits']) == 1
    assert tail['has_more'] is False

    regex = drama_grep(client, {
        'keywords': ['围裙.*胸牌'], 'regex': True, 'resources': ['prompt'],
        'project_id': project['id']})
    assert regex['total'] == 0  # 关键词在不同行，行内正则不跨行

    line_regex = drama_grep(client, {
        'keywords': ['镜头[一二]'], 'regex': True, 'resources': ['prompt'],
        'project_id': project['id']})
    assert line_regex['total'] == 2

    no_keyword = client.post('/api/drama-mcp/query', json={
        'action': 'grep', 'keywords': [], 'resources': ['document']}).json()
    assert no_keyword['isError'] is True
    assert no_keyword['error']['code'] == 'INVALID_ARGUMENT'
    bad_regex = client.post('/api/drama-mcp/query', json={
        'action': 'grep', 'keywords': ['['], 'regex': True,
        'resources': ['document']}).json()
    assert bad_regex['isError'] is True
    assert bad_regex['error']['code'] == 'INVALID_ARGUMENT'
    bad_mode = client.post('/api/drama-mcp/query', json={
        'action': 'grep', 'keywords': ['关键词'], 'mode': 'some',
        'resources': ['document']}).json()
    assert bad_mode['isError'] is True


def test_drama_grep_source_documents_lines_episodes_and_empty_reasons(client):
    project, episode, _, _ = drama_project(client, '原文检索')
    first = ok(client.post('/api/drama/projects/%s/source-documents' % project['id'], json={
        'title': '第1集原文', 'episode_start': 1, 'episode_end': 1,
        'body': '第一行 山上的女孩\n第二行 其他内容'}))
    second = ok(client.post('/api/drama/projects/%s/source-documents' % project['id'], json={
        'title': '第2到3集原文', 'episode_start': 2, 'episode_end': 3,
        'body': '第一行 别的句子\n第二行 山上的女孩'}))
    unmarked = ok(client.post('/api/drama/projects/%s/source-documents' % project['id'], json={
        'title': '未登记集范围', 'body': '第一行 山上的女孩'}))

    all_hits = drama_grep(client, {
        'keywords': ['山上的女孩'], 'resources': ['source_document'],
        'project_id': project['id']})
    assert all_hits['total'] == 3
    assert {item['id'] for item in all_hits['hits']} == {first['id'], second['id'],
                                                        unmarked['id']}
    assert all_hits['source_search']['empty_reason'] == ''

    by_file = drama_grep(client, {
        'keywords': ['山上的女孩'], 'resources': ['source_document'],
        'project_id': project['id'], 'source_ids': [second['id']]})
    assert by_file['total'] == 1
    assert by_file['hits'][0]['id'] == second['id']
    assert by_file['hits'][0]['line_no'] == 2
    assert by_file['hits'][0]['episode_start'] == 2

    by_line = drama_grep(client, {
        'keywords': ['山上的女孩'], 'resources': ['source_document'],
        'project_id': project['id'], 'line_start': 1, 'line_end': 1})
    assert by_line['total'] == 2
    assert {item['id'] for item in by_line['hits']} == {first['id'], unmarked['id']}

    by_episode = drama_grep(client, {
        'keywords': ['山上的女孩'], 'resources': ['source_document'],
        'project_id': project['id'], 'episode': 2})
    assert by_episode['total'] == 1
    assert by_episode['hits'][0]['id'] == second['id']
    assert by_episode['source_search']['skipped_no_range'] == 1

    missing = drama_grep(client, {
        'keywords': ['山上的女孩'], 'resources': ['source_document'],
        'project_id': project['id'], 'source_ids': ['source-not-exist']})
    assert missing['total'] == 0
    assert missing['source_search']['not_found'] == ['source-not-exist']
    assert missing['source_search']['empty_reason'] == 'source_not_found'

    no_match = drama_grep(client, {
        'keywords': ['不存在的词'], 'resources': ['source_document'],
        'project_id': project['id']})
    assert no_match['total'] == 0
    assert no_match['source_search']['empty_reason'] == 'no_match'

    empty_project = ok(client.post('/api/drama/projects', json={'name': '空原文项目'}))
    no_source = drama_grep(client, {
        'keywords': ['任意'], 'resources': ['source_document'],
        'project_id': empty_project['id']})
    assert no_source['total'] == 0
    assert no_source['source_search']['empty_reason'] == 'project_has_no_source'

    bad_range = client.post('/api/drama-mcp/query', json={
        'action': 'grep', 'keywords': ['山上的女孩'], 'resources': ['source_document'],
        'project_id': project['id'], 'line_start': 3}).json()
    assert bad_range['isError'] is True
    bad_bounds = client.post('/api/drama/projects/%s/source-documents' % project['id'],
                             json={'title': '错误范围', 'episode_start': 5})
    assert bad_bounds.status_code == 400, bad_bounds.text
    assert '起始集与结束集' in bad_bounds.text


def test_live_grep_all_resources_filters_modes_and_errors(client):
    ids = live_dataset(client)
    avatar_id = ids['avatar'].id
    scene_id = ids['scene'].id
    batch_id = ids['batch'].id
    card_id = ids['card'].id

    resources = {
        'avatar': ('persona', '人物关键词', 1),
        'scene': ('appearance', '外观关键词', 1),
        'batch': ('requirements', '要求关键词', 1),
        'card': ('script.reason', '理由关键词', 1),
        'prompt': ('content', '提示词关键词', 2),
        'asset': ('description', '素材说明关键词', 1),
        'pose': ('description', '姿态说明关键词', 1),
        'revision': ('content', '历史版本关键词', 1),
    }
    for resource, (field, keyword, line_no) in resources.items():
        result = live_grep(client, {
            'keywords': [keyword], 'resources': [resource],
            'avatar_id': avatar_id, 'scene_id': scene_id})
        assert result['total'] >= 1, (resource, result)
        hits = [item for item in result['hits'] if item['field'] == field]
        assert hits, (resource, result)
        hit = hits[0]
        if line_no:
            assert hit['line_no'] == line_no, (resource, hit)

    scoped = live_grep(client, {
        'keywords': ['提示词关键词'], 'resources': ['prompt'],
        'avatar_id': avatar_id, 'scene_id': scene_id,
        'batch_id': batch_id, 'card_id': card_id, 'prompt_id': 'prompt-1'})
    assert scoped['total'] == 1
    assert scoped['hits'][0]['prompt_id'] == 'prompt-1'

    asset_type = live_grep(client, {
        'keywords': ['素材说明关键词'], 'resources': ['asset'], 'type': 'video'})
    assert asset_type['total'] == 1
    wrong_type = live_grep(client, {
        'keywords': ['素材说明关键词'], 'resources': ['asset'], 'type': 'audio'})
    assert wrong_type['total'] == 0

    same_line = live_grep(client, {
        'keywords': ['提示词关键词', '附加词'], 'mode': 'all', 'resources': ['prompt'],
        'avatar_id': avatar_id})
    assert same_line['total'] == 1
    missing = live_grep(client, {
        'keywords': ['提示词关键词', '不存在'], 'mode': 'all', 'resources': ['prompt'],
        'avatar_id': avatar_id})
    assert missing['total'] == 0
    any_mode = live_grep(client, {
        'keywords': ['提示词关键词', '不存在'], 'mode': 'any', 'resources': ['prompt'],
        'avatar_id': avatar_id})
    assert any_mode['total'] == 1

    with client.service.lock, client.service.db.transaction() as db:
        card = db.get(Entity, card_id)
        prompts = [{'id': 'prompt-1', 'name': '提示词1',
                    'content': '\n'.join('第%d行 分页关键词' % index for index in range(1, 6)),
                    'revision': 1}]
        client.service.db.change(card, {**card.data, 'prompts': prompts})
    page = live_grep(client, {
        'keywords': ['分页关键词'], 'resources': ['prompt'],
        'avatar_id': avatar_id, 'limit': 2, 'offset': 0})
    assert page['total'] == 5
    assert len(page['hits']) == 2
    assert page['has_more'] is True

    no_keyword = live_grep(client, {'keywords': [], 'resources': ['prompt']})
    assert no_keyword['isError'] is True
    assert no_keyword['error']['code'] == 'INVALID_ARGUMENT'
    bad_regex = live_grep(client, {
        'keywords': ['['], 'regex': True, 'resources': ['prompt']})
    assert bad_regex['isError'] is True
    assert bad_regex['error']['code'] == 'INVALID_ARGUMENT'
