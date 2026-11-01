"""短剧后端：项目、文档版本、分镜提示词、素材需求和知识库。"""
from test_core import client  # noqa: F401  pytest 复用隔离客户端


def call(client, method, path, payload=None):
    response = client.request(method, '/api/drama' + path, json=payload)
    return response


def ok(client, method, path, payload=None):
    response = call(client, method, path, payload)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['ok'], data
    return data['data']


def project(client):
    return ok(client, 'POST', '/projects', {'name': '测试短剧', 'format': '横屏'})


def test_document_draft_save_and_restore(client):
    p = project(client)
    episode = ok(client, 'POST', '/projects/%s/episodes' % p['id'],
                 {'title': '第01集', 'no': 1})
    document = ok(client, 'POST', '/documents', {
        'project_id': p['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '第01集 · 剧本', 'draft': '第一行\n第二行'})

    edited = ok(client, 'PUT', '/documents/%s' % document['id'], {
        'revision': 1, 'operation': 'replace_line', 'line_no': 1,
        'expected_line': '第一行', 'content': '改过的第一行'})
    assert edited['draft'] == '改过的第一行\n第二行'
    assert edited['changed_lines'] == [1]

    saved = ok(client, 'POST', '/documents/%s/save' % document['id'],
               {'version': edited['version']})
    assert saved['version_no'] == 1
    assert saved['versions'][-1]['body'] == '改过的第一行\n第二行'

    revisions = ok(client, 'GET', '/documents/%s/revisions' % document['id'])
    assert len(revisions['revisions']) == 1

    restored = ok(client, 'POST', '/documents/%s/restore' % document['id'],
                  {'version': saved['version'], 'v': 1})
    assert restored['draft'] == '改过的第一行\n第二行'
    assert restored['restored_from'] == 1


def test_document_revision_conflict(client):
    p = project(client)
    document = ok(client, 'POST', '/documents', {
        'project_id': p['id'], 'type': 'storyboard', 'title': '分镜稿', 'draft': '第一行'})
    edited = ok(client, 'PUT', '/documents/%s' % document['id'], {
        'revision': 1, 'operation': 'append_lines', 'lines': ['第二行']})
    stale = call(client, 'PUT', '/documents/%s' % document['id'], {
        'revision': 1, 'operation': 'append_lines', 'lines': ['第三行']})
    assert stale.status_code == 409
    assert stale.json()['error']['code'] == 'VERSION_CONFLICT'
    current = ok(client, 'GET', '/documents/%s/revisions' % document['id'])
    assert current['revisions'] == []
    assert edited['draft'] == '第一行\n第二行'


def test_prompt_line_edit_and_select(client):
    p = project(client)
    episode = ok(client, 'POST', '/projects/%s/episodes' % p['id'], {'no': 1})
    segment = ok(client, 'POST', '/episodes/%s/segments' % episode['id'],
                 {'no': 1, 'duration': 5, 'intro': '四人同框'})
    prompt_a = ok(client, 'POST', '/segments/%s/prompts' % segment['id'], {
        'pid': 'A', 'intro': '四人同框', 'prompt': '第一行\n第二行'})
    prompt_b = ok(client, 'POST', '/segments/%s/prompts' % segment['id'], {
        'pid': 'B', 'intro': '单人进门', 'prompt': '另一条'})

    edited = ok(client, 'PUT', '/prompts/%s' % prompt_a['id'], {
        'revision': 1, 'operation': 'replace_text', 'line_no': 1,
        'expected_line': '第一行', 'old_text': '第一', 'new_text': '新的第一'})
    assert edited['prompt'] == '新的第一行\n第二行'

    selected = ok(client, 'POST', '/segments/%s/select-prompt' % segment['id'], {'pid': 'B'})
    assert selected['prompt']['id'] == prompt_b['id']
    assert selected['prompt']['selected'] is True
    prompts = ok(client, 'GET', '/segments/%s/prompts' % segment['id'])
    assert [x['selected'] for x in prompts] == [False, True]


def test_asset_request_shared_by_segments(client):
    p = project(client)
    episode = ok(client, 'POST', '/projects/%s/episodes' % p['id'], {'no': 1})
    first = ok(client, 'POST', '/episodes/%s/segments' % episode['id'],
               {'no': 1, 'duration': 5, 'intro': '第一段'})
    second = ok(client, 'POST', '/episodes/%s/segments' % episode['id'],
                {'no': 3, 'duration': 5, 'intro': '第三段'})
    prompt_a = ok(client, 'POST', '/segments/%s/prompts' % first['id'],
                  {'pid': 'A', 'intro': '第一段 A', 'prompt': '第一段提示词'})
    prompt_c = ok(client, 'POST', '/segments/%s/prompts' % second['id'],
                  {'pid': 'C', 'intro': '第三段 C', 'prompt': '第三段提示词'})
    ok(client, 'POST', '/projects/%s/roles' % p['id'],
       {'name': '米小满', 'kind': 'lead', 'desc': '仓鼠精'})
    asset = ok(client, 'POST', '/projects/%s/assets' % p['id'], {
        'type': '人物参考', 'name': '米小满定妆', 'owner': '米小满',
        'cat1': '角色定妆', 'desc': '正面半身，仓鼠耳，算盘围裙'})

    request = ok(client, 'POST', '/segments/%s/asset-requests' % first['id'], {
        'segment_ids': [first['id'], second['id']], 'prompt_ids': ['A', 'C'],
        'slot': 'Picture 5', 'type': '人物参考',
        'need': '缺一张米小满定妆图', 'desc': '正面半身，仓鼠耳，算盘围裙',
        'priority': 'must'})
    assert request['status'] == 'pending'
    assert set(request['segment_ids']) == {first['id'], second['id']}

    bound = ok(client, 'POST', '/asset-requests/%s/bind' % request['id'],
               {'asset_id': asset['id']})
    assert bound['status'] == 'uploaded'

    applied = ok(client, 'POST', '/asset-requests/%s/apply' % request['id'])
    assert applied['request']['status'] == 'applied'
    assert len(applied['applied']) == 2

    prompts_first = ok(client, 'GET', '/segments/%s/prompts' % first['id'])
    prompts_second = ok(client, 'GET', '/segments/%s/prompts' % second['id'])
    assert asset['id'] in prompts_first[0]['refs']
    assert asset['id'] in prompts_second[0]['refs']
    assert prompts_first[0]['slots']['ref_image_5'] == asset['id']

    audio = ok(client, 'POST', '/projects/%s/assets' % p['id'], {
        'type': '声音', 'name': '终端音色', 'cat1': '其他声音', 'desc': '机械提示音'})
    wrong = call(client, 'POST', '/asset-requests/%s/bind' % request['id'],
                 {'asset_id': audio['id']})
    assert wrong.status_code == 400
    assert wrong.json()['error']['code'] == 'SLOT_TYPE_MISMATCH'


def test_roles_assets_and_knowledge_binding(client):
    p = project(client)
    role = ok(client, 'POST', '/projects/%s/roles' % p['id'], {
        'name': '米小满', 'kind': 'supporting', 'desc': '仓鼠精财务'})
    assert role['name'] == '米小满'
    asset = ok(client, 'POST', '/projects/%s/assets' % p['id'], {
        'type': '场景', 'name': '办公室 · 南朝北', 'cat1': '办公室',
        'desc': '主方向空景'})
    rule = ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'title': '编剧要求', 'body': '第一行', 'scope': ['通用']})
    binding = ok(client, 'POST', '/projects/%s/bindings' % p['id'],
                 {'knowledge_id': rule['id']})
    assert binding['knowledge_id'] == rule['id']
    repeat = ok(client, 'POST', '/projects/%s/bindings' % p['id'],
                {'knowledge_id': rule['id']})
    assert repeat['id'] == binding['id']
    assert ok(client, 'GET', '/projects/%s/assets' % p['id'])[0]['name'] == asset['name']


def test_knowledge_role_asset_update_and_asset_file(client):
    p = project(client)
    knowledge = ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'title': '规则', 'body': '第一行\n第二行'})
    edited = ok(client, 'PUT', '/knowledge/%s' % knowledge['id'], {
        'version': knowledge['version'], 'revision': knowledge['revision'],
        'operation': 'replace_line', 'line_no': 1,
        'expected_line': '第一行', 'content': '改过的第一行', 'save': True})
    assert edited['body'] == '改过的第一行\n第二行'
    assert edited['versions'][-1]['body'] == '改过的第一行\n第二行'

    role = ok(client, 'POST', '/projects/%s/roles' % p['id'],
              {'name': '陆不懂', 'desc': '原始人设'})
    role_edited = ok(client, 'PUT', '/roles/%s' % role['id'],
                     {'version': role['version'], 'desc': '新的人设'})
    assert role_edited['desc'] == '新的人设'

    asset = ok(client, 'POST', '/projects/%s/assets' % p['id'], {
        'type': '人物参考', 'name': '参考图', 'owner': '陆不懂',
        'cat1': '角色定妆', 'desc': '原始说明'})
    asset_edited = ok(client, 'PUT', '/assets/%s' % asset['id'],
                      {'version': asset['version'], 'desc': '新的说明'})
    assert asset_edited['desc'] == '新的说明'

    from io import BytesIO
    with client.service.lock, client.service.db.transaction() as db:
        stored = client.service.store.put(BytesIO(b'demo-file'), 1024)
        row = client.service.db.add(db, 'drama_asset', {
            'type': '视频', 'name': '测试视频', 'desc': '文件读取',
            'media_key': stored['key'], 'mime': 'video/mp4'}, 'active', parent=p['id'])
    response = client.get('/api/drama/assets/%s/file' % row.id)
    assert response.status_code == 200
    assert response.content == b'demo-file'
