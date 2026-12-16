"""短剧 REST 与 MCP 接口全量冒烟：逐个调用并校验返回。

本文件按业务区块逐个调用 `/api/drama` 和 `/api/drama-mcp` 下的所有路由；
最后一个用例遍历应用路由，确认没有遗漏未调用的接口。
"""
from io import BytesIO

from starlette.routing import Match

from backend.database import Entity
from test_core import client  # noqa: F401  pytest 复用隔离客户端

COVERED = set()

# 这些接口由专门的功能测试文件覆盖，本文件只做全量冒烟，不再重复构造数据。
# 值写覆盖该接口的测试文件，便于检查覆盖是否还在；新增接口仍必须先在本文件调用或登记到此处。
COVERED_ELSEWHERE = {
    ('GET', '/api/drama/episodes/{episode_id}/image-summary'): 'tests/test_drama_image_handoff.py',
    ('GET', '/api/drama/episodes/{episode_id}/image-requests'): 'tests/test_drama_image_assets.py',
    ('GET', '/api/drama/episodes/{episode_id}/image-dependencies'): 'tests/test_drama_image_assets.py',
    ('POST', '/api/drama/episodes/{episode_id}/image-requests/batch-submit'): 'tests/test_drama_image_assets.py',
    ('POST', '/api/drama/image-requests/{request_id}/replace'): 'tests/test_drama_image_assets.py',
    ('POST', '/api/drama/image-requests/{request_id}/restore'): 'tests/test_drama_image_assets.py',
    ('POST', '/api/drama/episodes/{episode_id}/image-positions'): 'tests/test_drama_image_assets.py',
    ('POST', '/api/drama/projects/{project_id}/model-assets'): 'tests/test_drama_image_assets.py',
    ('GET', '/api/drama/assets/{asset_id}/model-preview'): 'tests/test_drama_image_assets.py',
    ('GET', '/api/drama/assets/{asset_id}/model-files/{file_id}'): 'tests/test_drama_image_assets.py',
    ('GET', '/api/drama/projects/{project_id}/kb/profiles/{profile_id}'): 'tests/test_drama_kb.py',
    ('POST', '/api/drama/projects/{project_id}/kb/configure'): 'tests/test_drama_kb.py',
    ('POST', '/api/drama/projects/{project_id}/kb/pair'): 'tests/test_drama_kb.py',
    ('POST', '/api/drama/projects/{project_id}/kb/read'): 'tests/test_drama_kb.py',
    ('POST', '/api/drama/projects/{project_id}/kb/migrate'): 'tests/test_drama_kb.py',
    ('POST', '/api/drama-mcp/director-acceptance/{action}'): 'tests/test_drama_mcp_entries.py',
    ('POST', '/api/drama/repair-opinions'): 'tests/test_drama_repair_opinions.py',
    ('GET', '/api/drama/repair-opinions'): 'tests/test_drama_repair_opinions.py',
    ('GET', '/api/drama/repair-opinions/{opinion_ref}'): 'tests/test_drama_repair_opinions.py',
    ('POST', '/api/drama-mcp/repair-opinions/query'): 'tests/test_drama_repair_opinions.py',
}


def call(client, method, path, payload=None, params=None):
    full = '/api/drama' + path
    response = client.request(method, full, json=payload, params=params)
    match_route(client, full, method)
    return response


def match_route(client, full, method):
    for route in client.app.routes:
        if not hasattr(route, 'matches'):
            continue
        match, _ = route.matches({'type': 'http', 'method': method, 'path': full})
        if match == Match.FULL:
            COVERED.add((method, route.path))
            return


def ok(client, method, path, payload=None, params=None):
    response = call(client, method, path, payload, params)
    assert response.status_code == 200, (path, response.text)
    data = response.json()
    assert data['ok'], data
    return data['data']


def failed(client, method, path, payload=None, params=None):
    response = call(client, method, path, payload, params)
    assert response.status_code >= 400, response.text
    return response.json()['error']


def upload(client, path, data, filename='a.png', content_type='image/png'):
    full = '/api/drama' + path
    response = client.post(full, files={'file': (filename, data, content_type)})
    match_route(client, full, 'POST')
    return response


def png_bytes():
    from PIL import Image
    buffer = BytesIO()
    Image.new('RGB', (8, 8), (255, 255, 255)).save(buffer, 'PNG')
    return buffer.getvalue()


def mcp_call(client, tool, payload):
    if tool == 'admin':
        payload = {**payload, 'password': '123456'}
    response = client.post('/api/drama-mcp/' + tool, json=payload)
    match_route(client, '/api/drama-mcp/' + tool, 'POST')
    assert response.status_code == 200, response.text
    return response.json()


def mcp_ok(client, tool, payload):
    data = mcp_call(client, tool, payload)
    assert not data.get('isError'), data
    return data['data']


def ensure_skill(client):
    catalog = mcp_ok(client, 'skill', {})
    if catalog['skills']:
        return catalog['skills'][0]['skill_id']
    created = ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'type': 'skill', 'skill_id': 'test-skill',
        'title': '测试技能', 'body': '# 短剧创作规则\n\n测试技能正文',
        'scope': [], 'tasks': [], 'timing': '', 'priority': 1})
    return created['skill_id']


def base(client):
    project = ok(client, 'POST', '/projects', {
        'name': '接口冒烟剧', 'intro': '完整字段项目', 'format': '竖屏',
        'target_duration': '单集 2～3 分钟', 'style': '轻喜剧',
        'default_roles': [], 'rule_set': []})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'],
                 {'no': 1, 'title': '第01集', 'intro': '开场'})
    scene = ok(client, 'POST', '/episodes/%s/scenes' % episode['id'],
               {'title': '办公室', 'location': '办公室', 'time': '日'})
    segment = ok(client, 'POST', '/episodes/%s/segments' % episode['id'], {
        'no': 1, 'duration': 6, 'intro': '四人同框', 'scene_id': scene['id'],
        'storyboard': '中景', 'dialogue': '你来了。'})
    prompt = ok(client, 'POST', '/segments/%s/prompts' % segment['id'], {
        'pid': 'A', 'intro': '四人同框', 'prompt': '第一行\n第二行'})
    return project, episode, scene, segment, prompt


def test_project_episode_scene_and_segments(client):
    project, episode, scene, segment, prompt = base(client)
    assert ok(client, 'GET', '/projects')[0]['name'] == '接口冒烟剧'
    detail = ok(client, 'GET', '/projects/%s' % project['id'])
    assert detail['format'] == '竖屏' and detail['episodes'][0]['id'] == episode['id']
    edited = ok(client, 'PUT', '/projects/%s' % project['id'], {
        'version': project['version'], 'name': '接口冒烟剧改名', 'format': '横屏',
        'style': '正剧'})
    assert edited['name'] == '接口冒烟剧改名' and edited['format'] == '横屏'
    assert ok(client, 'GET', '/projects/%s/episodes' % project['id'])[0]['no'] == 1
    updated = ok(client, 'PUT', '/episodes/%s' % episode['id'], {
        'version': episode['version'], 'title': '第01集改名'})
    assert updated['title'] == '第01集改名'
    scenes = ok(client, 'GET', '/episodes/%s/scenes' % episode['id'])
    assert scenes[0]['id'] == scene['id']
    scene_edited = ok(client, 'PUT', '/scenes/%s' % scene['id'], {
        'version': scene['version'], 'location': '会议室'})
    assert scene_edited['location'] == '会议室'
    segments = ok(client, 'GET', '/episodes/%s/segments' % episode['id'])
    assert segments[0]['scene_id'] == scene['id']
    segment_edited = ok(client, 'PUT', '/segments/%s' % segment['id'], {
        'version': segment['version'], 'intro': '改过的介绍', 'duration': 7})
    assert segment_edited['duration'] == 7
    refs = ok(client, 'PUT', '/segments/%s/refs' % segment['id'], {
        'version': segment_edited['version'], 'refs': []})
    assert refs['refs'] == []
    reordered = ok(client, 'POST', '/episodes/%s/segments/reorder' % episode['id'],
                   {'ordered_ids': [segment['id']]})
    assert reordered['order_changed'] == []
    moved = ok(client, 'POST', '/segments/%s/move' % segment['id'], {'to_index': 1})
    assert moved['order_changed'] == []
    assert ok(client, 'GET', '/episodes/%s/segments' % episode['id'],
              params={'sort': 'no'})[0]['order'] == 1
    prompts = ok(client, 'GET', '/segments/%s/prompts' % segment['id'])
    assert prompts[0]['pid'] == 'A'
    assert ok(client, 'GET', '/prompts/%s' % prompt['id'])['pid'] == 'A'
    edited_prompt = ok(client, 'PUT', '/prompts/%s' % prompt['id'], {
        'version': prompt['version'], 'revision': prompt['revision'],
        'operation': 'append_lines', 'lines': ['第三行']})
    assert edited_prompt['prompt'].endswith('第三行')
    selected = ok(client, 'POST', '/segments/%s/select-prompt' % segment['id'], {'pid': 'A'})
    assert selected['prompt']['selected'] is True


def test_document_lifecycle_and_storyboard_sync(client):
    project, episode, _, segment, _ = base(client)
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '剧本', 'draft': '第一行'})
    storyboard = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'storyboard',
        'title': '分镜稿', 'draft': '第一段'})
    assert len(ok(client, 'GET', '/projects/%s/documents' % project['id'])) == 2
    assert len(ok(client, 'GET', '/episodes/%s/documents' % episode['id'])) == 2
    assert ok(client, 'GET', '/documents/%s' % script['id'])['draft'] == '第一行'
    edited = ok(client, 'PUT', '/documents/%s' % script['id'], {
        'version': script['version'], 'revision': script['revision'],
        'operation': 'append_lines', 'lines': ['第二行']})
    saved = ok(client, 'POST', '/documents/%s/save' % script['id'],
               {'version': edited['version']})
    assert saved['version_no'] == 1
    assert ok(client, 'GET', '/documents/%s/revisions' % script['id'])['revisions']
    restored = ok(client, 'POST', '/documents/%s/restore' % script['id'],
                  {'version': saved['version'], 'v': 1})
    assert restored['draft'] == '第一行\n第二行'
    archived = ok(client, 'POST', '/documents/%s/archive' % script['id'],
                  {'version': restored['version']})
    assert archived['archived'] is True

    snapshot = ok(client, 'GET', '/documents/%s' % storyboard['id'])['segment_snapshot']
    mismatch = call(client, 'POST', '/documents/%s/save' % storyboard['id'], {
        'version': storyboard['version'],
        'segment_snapshot': [{'no': 99, 'duration': 5}]})
    assert mismatch.status_code == 409
    assert mismatch.json()['error']['code'] == 'STORYBOARD_SYNC_CONFLICT'
    detail = mismatch.json()['error']['mismatch']
    assert detail['index'] == 0 and detail['expected']['no'] == 99
    assert detail['actual'] == snapshot[0]
    synced = ok(client, 'POST', '/documents/%s/save' % storyboard['id'],
                {'version': storyboard['version'], 'segment_snapshot': snapshot})
    assert synced['version_no'] == 1

    director = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'director',
        'title': '导演设计', 'draft': '观众先看到门。'})
    assert director['type'] == 'director_design'
    scoped = ok(client, 'POST', '/documents/%s/set-scope' % director['id'], {
        'scope': 'episode', 'episode_id': episode['id'],
        'expected_version': director['version'],
        'expected_revision': director['revision']})
    assert scoped['scope'] == 'episode' and scoped['parent'] == episode['id']
    unknown = call(client, 'POST', '/documents', {
        'project_id': project['id'], 'type': 'unknown', 'title': '未知'})
    assert unknown.status_code == 400
    assert 'director_design' in unknown.json()['error']['allowed_values']
    conflict = call(client, 'PUT', '/projects/%s' % project['id'], {
        'version': project['version'] + 99, 'name': '冲突改名'})
    assert conflict.status_code == 409
    error = conflict.json()['error']
    assert error['current_version'] == project['version']
    assert error['submitted_version'] == project['version'] + 99

    # 分镜段变化后旧快照不再一致：普通保存仍拒绝，同步动作负责对齐。
    ok(client, 'PUT', '/segments/%s' % segment['id'], {
        'version': segment['version'], 'duration': 7})
    stale = call(client, 'POST', '/documents/%s/save' % storyboard['id'], {
        'version': synced['version'], 'segment_snapshot': snapshot})
    assert stale.status_code == 409
    assert stale.json()['error']['code'] == 'STORYBOARD_SYNC_CONFLICT'
    mismatch = call(client, 'POST', '/documents/%s/sync-storyboard' % storyboard['id'], {
        'version': synced['version'], 'revision': synced['revision'],
        'content': '第一段改写', 'segment_snapshot': snapshot})
    assert mismatch.status_code == 409
    detail = mismatch.json()['error']['mismatch']
    assert detail['index'] == 0 and detail['expected'] == snapshot[0]
    assert detail['actual'] == {'no': 1, 'duration': 7}
    aligned = ok(client, 'POST', '/documents/%s/sync-storyboard' % storyboard['id'], {
        'version': synced['version'], 'revision': synced['revision'],
        'content': '第一段改写'})
    assert aligned['draft'] == '第一段改写' and aligned['aligned_segments'] == 1
    detail = ok(client, 'GET', '/documents/%s' % storyboard['id'])
    assert detail['segment_snapshot'] == [{'no': 1, 'duration': 7}]
    rejected = call(client, 'POST', '/documents/%s/sync-storyboard' % director['id'], {
        'version': scoped['version'], 'revision': scoped['revision'],
        'content': '不适用'})
    assert rejected.status_code == 400
    assert '分镜稿' in rejected.json()['error']['message']


def test_pending_asset_request_can_link_to_prompt(client):
    project, episode, _, segment, prompt = base(client)
    role = ok(client, 'POST', '/projects/%s/roles' % project['id'],
              {'name': '米小满', 'desc': '仓鼠精'})
    request = ok(client, 'POST', '/projects/%s/asset-requests' % project['id'], {
        'type': '人物参考', 'cat1': '角色定妆', 'owner': role['name'],
        'need': '缺定妆图', 'desc': '正面半身', 'gen_prompt': '仓鼠精正面半身定妆图',
        'image_no': 'pic-ham'})
    assert request['slot'] == '' and request['status'] == 'pending'
    missing_slot = call(client, 'POST', '/asset-requests/%s/link-prompt' % request['id'],
                         {'prompt_id': prompt['id']})
    assert missing_slot.status_code == 400

    linked = ok(client, 'POST', '/asset-requests/%s/link-prompt' % request['id'], {
        'prompt_id': prompt['id'], 'slot': 'Picture 1'})
    assert linked['request']['slot'] == 'Picture 1'
    assert segment['id'] in linked['request']['segment_ids']
    assert linked['request']['prompt_ids'] == ['A']
    assert linked['prompt']['slots']['ref_image_1'] == request['asset']['id']
    refreshed = ok(client, 'GET', '/prompts/%s' % prompt['id'])
    assert refreshed['slots']['ref_image_1'] == request['asset']['id']
    assert request['asset']['id'] in refreshed['refs']

    # 写提示词阶段新提需求时，占位素材直接挂到目标提示词。
    scene = ok(client, 'POST', '/segments/%s/asset-requests' % segment['id'], {
        'slot': 'Picture 2', 'type': '场景', 'cat1': '场景', 'need': '办公室参考',
        'desc': '白天办公室', 'gen_prompt': '白天办公室全景', 'prompt_ids': ['A'],
        'image_no': 'pic-off'})
    assert scene['linked_prompts'][0]['prompt_id'] == prompt['id']
    refreshed = ok(client, 'GET', '/prompts/%s' % prompt['id'])
    assert refreshed['slots']['ref_image_2'] == scene['asset']['id']

    # 需求响应后，已链接槽位换成正式素材。
    asset = ok(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '人物参考', 'name': '定妆图', 'owner': role['name'],
        'cat1': '角色定妆', 'desc': '正面半身'})
    ok(client, 'POST', '/asset-requests/%s/bind' % request['id'], {'asset_id': asset['id']})
    applied = ok(client, 'POST', '/asset-requests/%s/apply' % request['id'])
    assert applied['request']['status'] == 'applied'
    refreshed = ok(client, 'GET', '/prompts/%s' % prompt['id'])
    assert refreshed['slots']['ref_image_1'] == asset['id']

    rejected = call(client, 'POST', '/asset-requests/%s/link-prompt' % request['id'], {
        'prompt_id': prompt['id'], 'slot': 'Picture 1'})
    assert rejected.status_code == 409
    assert rejected.json()['error']['code'] == 'REQUEST_STATE_INVALID'


def test_asset_request_full_states(client):
    project, _, _, segment, prompt = base(client)
    role = ok(client, 'POST', '/projects/%s/roles' % project['id'],
              {'name': '米小满', 'desc': '仓鼠精'})
    asset = ok(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '人物参考', 'name': '定妆', 'owner': role['name'], 'cat1': '角色定妆',
        'desc': '正面半身'})
    request = ok(client, 'POST', '/segments/%s/asset-requests' % segment['id'], {
        'slot': 'Picture 1', 'type': '人物参考', 'need': '缺图', 'desc': '正面半身',
        'cat1': '角色定妆', 'owner': role['name'], 'gen_prompt': '定妆正面半身',
        'prompt_ids': ['A'], 'image_no': 'pic-s1'})
    project_request = ok(client, 'POST', '/projects/%s/asset-requests' % project['id'], {
        'slot': 'Picture 1', 'type': '人物参考', 'need': '项目级缺图', 'desc': '正面半身',
        'cat1': '角色定妆', 'owner': role['name'], 'gen_prompt': '项目级定妆图',
        'image_no': 'pic-pr'})
    assert project_request['segment_ids'] == [] and project_request['parent'] == project['id']
    assert ok(client, 'GET', '/segments/%s/asset-requests' % segment['id'])[0]['id'] == request['id']
    assert {item['id'] for item in ok(client, 'GET', '/projects/%s/asset-requests' % project['id'])} \
        == {request['id'], project_request['id']}
    updated = ok(client, 'PUT', '/asset-requests/%s' % request['id'], {
        'version': request['version'], 'priority': 'suggested'})
    assert updated['priority'] == 'suggested'
    bound = ok(client, 'POST', '/asset-requests/%s/bind' % request['id'],
               {'asset_id': asset['id']})
    assert bound['status'] == 'uploaded'
    applied = ok(client, 'POST', '/asset-requests/%s/apply' % request['id'])
    assert applied['applied'][0]['prompt_id'] == prompt['id']
    second = ok(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '人物参考', 'name': '替换图', 'owner': role['name'],
        'cat1': '角色定妆', 'desc': '替换'})
    replaced = ok(client, 'POST', '/asset-requests/%s/replace' % request['id'],
                  {'asset_id': second['id']})
    assert replaced['request']['status'] == 'applied'
    cancel_target = ok(client, 'POST', '/segments/%s/asset-requests' % segment['id'], {
        'slot': 'Picture 2', 'type': '人物参考', 'need': '取消', 'desc': '取消',
        'cat1': '角色定妆', 'owner': role['name'], 'gen_prompt': '取消测试图',
        'image_no': 'pic-cx'})
    cancelled = ok(client, 'POST', '/asset-requests/%s/cancel' % cancel_target['id'])
    assert cancelled['status'] == 'ignored'
    assets = ok(client, 'GET', '/projects/%s/assets' % project['id'])
    assert any(item['references'] for item in assets)


def test_asset_request_upload_and_link(client):
    project, _, _, segment, prompt = base(client)
    role = ok(client, 'POST', '/projects/%s/roles' % project['id'],
              {'name': '男主', 'desc': '海边青年'})
    request = ok(client, 'POST', '/segments/%s/asset-requests' % segment['id'], {
        'slot': 'Picture 1', 'type': '人物参考', 'need': '男主定妆', 'desc': '白衬衫正面',
        'cat1': '角色定妆', 'owner': role['name'], 'gen_prompt': '海边白衬衫男主正面',
        'prompt_ids': ['A'], 'image_no': 'pic-u1'})
    assert request['asset']['status'] == 'pending'
    response = upload(client, '/asset-requests/%s/upload' % request['id'], png_bytes())
    assert response.status_code == 200, response.text
    uploaded = response.json()['data']
    assert uploaded['request']['status'] == 'applied'
    assert uploaded['applied'][0]['prompt_id'] == prompt['id']
    detail = ok(client, 'GET', '/prompts/%s' % prompt['id'])
    assert detail['slots']['ref_image_1'] == uploaded['asset_id']
    assets = ok(client, 'GET', '/projects/%s/assets' % project['id'])
    assert any(item['id'] == uploaded['asset_id'] and item['has_file'] for item in assets)
    preview_path = '/api/drama/assets/%s/preview' % uploaded['asset_id']
    preview = client.get(preview_path)
    match_route(client, preview_path, 'GET')
    assert preview.status_code == 200, preview.text
    assert preview.headers['content-type'] == 'image/png'
    asset_detail = mcp_ok(client, 'query', {
        'action': 'detail', 'resource': 'asset', 'project_id': project['id'],
        'asset_id': uploaded['asset_id']})
    assert asset_detail['preview_url'].endswith('/preview')
    assert asset_detail['media']['width'] == 8 and asset_detail['media']['height'] == 8
    assert asset_detail['media']['bytes'] > 0

    same = ok(client, 'POST', '/projects/%s/asset-requests' % project['id'], {
        'slot': 'Picture 1', 'type': '人物参考', 'need': '同项目补图', 'desc': '复用已有',
        'cat1': '角色定妆', 'owner': role['name'], 'gen_prompt': '复用已有定妆',
        'image_no': 'pic-same'})
    linked = ok(client, 'POST', '/asset-requests/%s/link' % same['id'],
                {'asset_id': uploaded['asset_id']})
    assert linked['asset_id'] == uploaded['asset_id']
    assert linked['request']['status'] == 'resolved'
    remaining = ok(client, 'GET', '/projects/%s/assets' % project['id'])
    assert [item['id'] for item in remaining if item['id'] == uploaded['asset_id']] == [uploaded['asset_id']]

    other = ok(client, 'POST', '/projects', {'name': '复制目标剧'})
    other_role = ok(client, 'POST', '/projects/%s/roles' % other['id'],
                    {'name': '女主', 'desc': '海边少女'})
    copied = ok(client, 'POST', '/projects/%s/asset-requests' % other['id'], {
        'slot': 'Picture 1', 'type': '人物参考', 'need': '跨项目借图', 'desc': '从别的项目复制',
        'cat1': '角色定妆', 'owner': other_role['name'], 'gen_prompt': '海边少女正面',
        'image_no': 'pic-copy'})
    cross = ok(client, 'POST', '/asset-requests/%s/link' % copied['id'],
               {'asset_id': uploaded['asset_id']})
    copied_assets = ok(client, 'GET', '/projects/%s/assets' % other['id'])
    copied_asset = next(item for item in copied_assets if item['id'] == cross['asset_id'])
    assert copied_asset['name'] == '跨项目借图'
    assert copied_asset['desc'] == '从别的项目复制'
    assert copied_asset['has_file'] is True


def test_asset_file_can_be_replaced_without_changing_references(client):
    project, _, _, segment, prompt = base(client)
    role = ok(client, 'POST', '/projects/%s/roles' % project['id'],
              {'name': '海边男主', 'desc': '青年'})
    image = ok(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '人物参考', 'name': '定妆图', 'owner': role['name'],
        'cat1': '角色定妆', 'desc': '正面'})
    replaced = upload(client, '/assets/%s/file' % image['id'], png_bytes())
    assert replaced.status_code == 200, replaced.text
    data = replaced.json()['data']
    assert data['id'] == image['id'] and data['checksum']
    assert data['mime'] == 'image/png' and data['input_name'] == 'a.png'
    stored = client.get('/api/drama/assets/%s/file' % image['id'])
    assert stored.status_code == 200 and stored.content.startswith(b'\x89PNG')
    assets = ok(client, 'GET', '/projects/%s/assets' % project['id'])
    assert next(item for item in assets if item['id'] == image['id'])['has_file'] is True

    audio = ok(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '声音', 'name': '音色样本', 'cat1': '其他声音', 'desc': '样本'})
    wav = b'RIFF' + b'\x00\x00\x00\x00' + b'WAVE'
    audio_replaced = upload(client, '/assets/%s/file' % audio['id'], wav, 'a.wav', 'audio/wav')
    assert audio_replaced.status_code == 200, audio_replaced.text
    assert audio_replaced.json()['data']['mime'] == 'audio/wav'

    wrong = upload(client, '/assets/%s/file' % audio['id'], png_bytes())
    assert wrong.status_code == 400
    assert wrong.json()['error']['code'] == 'INVALID_ARGUMENT'


def test_asset_apply_marks_rerun_for_generated_prompt(client):
    project, _, _, segment, prompt = base(client)
    role = ok(client, 'POST', '/projects/%s/roles' % project['id'],
              {'name': '米小满', 'desc': '仓鼠精'})
    asset = ok(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '人物参考', 'name': '新定妆', 'owner': role['name'],
        'cat1': '角色定妆', 'desc': '正面'})
    request = ok(client, 'POST', '/segments/%s/asset-requests' % segment['id'], {
        'slot': 'Picture 1', 'type': '人物参考', 'need': '缺图', 'desc': '正面',
        'cat1': '角色定妆', 'owner': role['name'], 'gen_prompt': '定妆正面',
        'image_no': 'pic-rr'})
    ok(client, 'POST', '/asset-requests/%s/bind' % request['id'], {'asset_id': asset['id']})
    with client.service.lock, client.service.db.transaction() as db:
        row = db.get(Entity, prompt['id'])
        client.service.db.change(row, {**row.data, 'videos': [
            {'asset_id': 'old-video', 'stage': 'pass1'}]})
    applied = ok(client, 'POST', '/asset-requests/%s/apply' % request['id'])
    assert applied['applied'][0]['rerun_suggested'] is True
    listed = ok(client, 'GET', '/segments/%s/prompts' % segment['id'])
    assert listed[0]['rerun_suggested'] is True


def test_asset_type_owner_and_category_rules(client):
    project = base(client)[0]
    role = ok(client, 'POST', '/projects/%s/roles' % project['id'],
              {'name': '米小满', 'desc': '仓鼠精'})
    assert failed(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '人物参考', 'name': '缺角色', 'cat1': '角色定妆', 'desc': 'x'})[
        'code'] == 'INVALID_ARGUMENT'
    assert failed(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '人物参考', 'name': '错分类', 'owner': role['name'],
        'cat1': '场景道具', 'desc': 'x'})['code'] == 'INVALID_ARGUMENT'
    assert failed(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '场景', 'name': '带所属场景', 'owner': role['name'],
        'cat1': '办公室', 'desc': 'x'})['code'] == 'INVALID_ARGUMENT'
    assert failed(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '声音', 'name': '角色音', 'cat1': '角色声音', 'desc': 'x'})[
        'code'] == 'INVALID_ARGUMENT'
    sound = ok(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '声音', 'name': '环境音', 'owner': '自定义来源',
        'cat1': '其他声音', 'desc': 'x', 'cat2': '旧二级分类'})
    assert 'cat2' not in sound
    assert failed(client, 'PUT', '/assets/%s' % sound['id'], {
        'version': sound['version'], 'cat1': '角色声音'})['code'] == 'INVALID_ARGUMENT'


def test_asset_delete_blocks_references_and_hides_deleted(client):
    project, _, _, _, prompt = base(client)
    role = ok(client, 'POST', '/projects/%s/roles' % project['id'],
              {'name': '米小满', 'desc': '仓鼠精'})
    asset = ok(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '人物参考', 'name': '定妆图', 'owner': role['name'],
        'cat1': '角色定妆', 'desc': '定妆'})
    referenced_role = ok(client, 'PUT', '/roles/%s' % role['id'], {
        'version': role['version'], 'ref_images': [asset['id']]})
    assert failed(client, 'DELETE', '/assets/%s' % asset['id'],
                  {'version': asset['version']})['code'] == 'REFERENCED'
    ok(client, 'PUT', '/roles/%s' % role['id'], {
        'version': referenced_role['version'], 'ref_images': []})
    ok(client, 'PUT', '/prompts/%s' % prompt['id'], {
        'version': prompt['version'], 'revision': prompt['revision'], 'refs': [asset['id']]})
    assert failed(client, 'DELETE', '/assets/%s' % asset['id'],
                  {'version': asset['version']})['code'] == 'REFERENCED'
    ok(client, 'PUT', '/prompts/%s' % prompt['id'], {
        'version': prompt['version'] + 1, 'revision': prompt['revision'] + 1, 'refs': []})
    assert ok(client, 'DELETE', '/assets/%s' % asset['id'],
              {'version': asset['version']})['status'] == 'deleted'
    assert not any(item['id'] == asset['id']
                   for item in ok(client, 'GET', '/projects/%s/assets' % project['id']))
    assert failed(client, 'DELETE', '/assets/%s' % asset['id'])['code'] == 'NOT_FOUND'


def test_roles_assets_scene_categories_and_file(client):
    project = base(client)[0]
    category = ok(client, 'POST', '/projects/%s/scene-categories' % project['id'],
                  {'name': '办公室'})
    assert ok(client, 'GET', '/projects/%s/scene-categories' % project['id'])[0]['name'] == '办公室'
    renamed = ok(client, 'PUT', '/scene-categories/%s' % category['id'],
                 {'version': category['version'], 'name': '办公区'})
    assert renamed['name'] == '办公区'
    assert ok(client, 'DELETE', '/scene-categories/%s' % category['id'])['status'] == 'deleted'

    with client.service.lock, client.service.db.transaction() as db:
        stored = client.service.store.put(BytesIO(b'role-image'), 1024)
        image = client.service.db.add(db, 'drama_asset', {
            'type': '人物参考', 'name': '角色图', 'desc': '文件',
            'media_key': stored['key'], 'mime': 'image/png'}, 'active', parent=project['id'])
        voice = client.service.db.add(db, 'drama_asset', {
            'type': '声音', 'name': '角色音', 'desc': '音色'}, 'active', parent=project['id'])
    role = ok(client, 'POST', '/projects/%s/roles' % project['id'], {
        'name': '米小满', 'kind': 'lead', 'desc': '仓鼠精', 'appearance': '仓鼠耳',
        'costume': '算盘围裙', 'ref_images': [image.id], 'voice_id': voice.id})
    assert role['appearance'] == '仓鼠耳'
    roles = ok(client, 'GET', '/projects/%s/roles' % project['id'])
    assert roles[0]['ref_assets'][0]['id'] == image.id
    assert roles[0]['voice_asset']['id'] == voice.id
    updated = ok(client, 'PUT', '/roles/%s' % role['id'], {
        'version': role['version'], 'costume': '新围裙', 'voice': 'voice-x'})
    assert updated['costume'] == '新围裙'
    asset = ok(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '场景', 'name': '空景', 'cat1': '办公区', 'desc': '空景',
        'media_key': '', 'input_name': 'scene.png'})
    assert ok(client, 'PUT', '/assets/%s' % asset['id'], {
        'version': asset['version'], 'use': '第1段', 'cat2': ''})['use'] == '第1段'
    response = client.get('/api/drama/assets/%s/file' % image.id)
    match_route(client, '/api/drama/assets/%s/file' % image.id, 'GET')
    assert response.status_code == 200 and response.content == b'role-image'


def test_knowledge_bindings_and_profiles(client):
    project = base(client)[0]
    rule = ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'title': '编剧要求', 'body': '第一行',
        'tasks': ['写剧本', '转分镜'], 'timing': '创作前必读', 'scope': ['通用']})
    binding = ok(client, 'POST', '/projects/%s/bindings' % project['id'],
                 {'knowledge_id': rule['id']})
    assert binding['knowledge_id'] == rule['id']
    assert ok(client, 'GET', '/knowledge', params={'project_id': project['id']})[0]['id'] == rule['id']
    assert ok(client, 'GET', '/knowledge/%s/bindings' % rule['id'])[0]['id'] == project['id']
    edited = ok(client, 'PUT', '/knowledge/%s' % rule['id'], {
        'version': rule['version'], 'revision': rule['revision'],
        'timing': '执行前必读', 'priority': 1})
    assert edited['priority'] == 1
    assert ok(client, 'DELETE', '/projects/%s/bindings/%s' % (project['id'], rule['id']))['status'] == 'deleted'
    # v1.2：通用规则按分类口径始终适用，不再依赖项目显式绑定。
    assert ok(client, 'GET', '/knowledge', params={'project_id': project['id']})[0]['id'] == rule['id']

    profile = ok(client, 'POST', '/workflow-profiles', {
        'name': 'MiniMax 一采二采', 'model': 'minimax_h3',
        'stages': [{'stage': 'pass1', 'name': '一采'}, {'stage': 'pass2', 'name': '二采'}]})
    assert ok(client, 'GET', '/workflow-profiles')[0]['id'] == profile['id']
    updated = ok(client, 'PUT', '/workflow-profiles/%s' % profile['id'], {
        'version': profile['version'], 'notes': '备注'})
    assert updated['notes'] == '备注'
    assert ok(client, 'DELETE', '/workflow-profiles/%s' % profile['id'])['status'] == 'deleted'


def test_image_workflows_and_generation_routes(client):
    project, episode, _, segment, prompt = base(client)
    created = []
    for index, mode in enumerate(('text_to_image', 'image_to_image', 'reference_to_image')):
        created.append(ok(client, 'POST', '/image-workflows', {
            'name': '生图工作流%d' % index, 'gen_mode': mode,
            'workflow': {'source_path': 'image-%d.json' % index}}))
    assert len(ok(client, 'GET', '/image-workflows')) >= 3
    updated = ok(client, 'PUT', '/image-workflows/%s' % created[0]['id'], {
        'version': created[0]['version'], 'name': '生图工作流-改名'})
    assert updated['name'] == '生图工作流-改名'
    temporary = ok(client, 'POST', '/image-workflows', {
        'name': '待删除', 'gen_mode': 'text_to_image', 'workflow': {}})
    assert ok(client, 'DELETE', '/image-workflows/%s' % temporary['id'])['status'] == 'deleted'
    audio = ok(client, 'POST', '/audio-workflows', {
        'name': '音频工作流', 'workflow': {'source_path': 'audio.json'}})
    assert ok(client, 'GET', '/audio-workflows')[0]['name'] == '音频工作流'
    audio = ok(client, 'PUT', '/audio-workflows/%s' % audio['id'], {
        'version': audio['version'], 'name': '音频工作流-改名'})
    assert audio['name'] == '音频工作流-改名'
    temporary = ok(client, 'POST', '/audio-workflows', {'name': '待删除音频', 'workflow': {}})
    assert ok(client, 'DELETE', '/audio-workflows/%s' % temporary['id'])['status'] == 'deleted'

    first = ok(client, 'POST', '/segments/%s/asset-requests' % segment['id'], {
        'type': '场景', 'cat1': '办公区', 'need': '生图测试一', 'desc': '生图测试一',
        'gen_prompt': 'A plain test room, 16:9', 'image_no': 'gm-test-1',
        'gen_mode': 'text_to_image', 'source_prompt': '原始画面提示词'})
    second = ok(client, 'POST', '/segments/%s/asset-requests' % segment['id'], {
        'type': '场景', 'cat1': '办公区', 'need': '生图测试二', 'desc': '生图测试二',
        'gen_prompt': 'Another plain test room, 16:9', 'image_no': 'gm-test-2',
        'gen_mode': 'text_to_image', 'source_prompt': '原始画面提示词'})
    assert first['gen_mode'] == 'text_to_image'
    assert first['source_prompt'] == '原始画面提示词'
    with client.service.lock, client.service.db.transaction() as db:
        stored = client.service.store.put(BytesIO(b'ref-image'), 1024)
        reference = client.service.db.add(db, 'drama_asset', {
            'type': '场景', 'name': '主参考图', 'cat1': '山丘', 'desc': '参考',
            'image_no': 'gm-ref-1', 'media_key': stored['key'], 'mime': 'image/png'},
            'active', parent=project['id'])
    referenced = ok(client, 'POST', '/segments/%s/asset-requests' % segment['id'], {
        'type': '场景', 'cat1': '山丘', 'need': '参考生图测试', 'desc': '参考生图测试',
        'gen_prompt': 'A hill at dusk, 16:9', 'image_no': 'gm-ref-2',
        'gen_mode': 'reference_to_image', 'main_image': 'gm-ref-1',
        'negative_prompt': 'no text'})
    queue = client.app.state.drama_queue
    queue.config['enabled'] = True
    ref_job = ok(client, 'POST', '/asset-requests/%s/generate' % referenced['id'])
    assert ref_job['kind'] == 'image' and ref_job['gen_mode'] == 'reference_to_image'
    with client.service.db.transaction() as db:
        assert db.get(Entity, ref_job['id']).data['reference_asset_id'] == reference.id
    ok(client, 'POST', '/queue/%s/cancel' % ref_job['id'])
    job = ok(client, 'POST', '/asset-requests/%s/generate' % first['id'])
    assert job['kind'] == 'image' and job['gen_mode'] == 'text_to_image'
    batch = ok(client, 'POST', '/asset-requests/generate-batch', {
        'project_id': project['id'], 'request_ids': [second['id']]})
    assert batch['accepted'] == 1, batch
    for item in batch['submitted']:
        ok(client, 'POST', '/queue/%s/cancel' % item['id'])
    ok(client, 'POST', '/queue/%s/cancel' % job['id'])


def test_queue_type_grouping_and_reorder(client):
    project, episode, _, segment, prompt = base(client)
    queue = client.app.state.drama_queue
    queue.config['enabled'] = True
    ok(client, 'POST', '/image-workflows', {
        'name': '分组测试生图', 'gen_mode': 'text_to_image', 'workflow': {}})
    video = ok(client, 'POST', '/segments/%s/generate' % segment['id'],
               {'prompt_id': prompt['id']})
    images = []
    for index in (1, 2):
        request = ok(client, 'POST', '/segments/%s/asset-requests' % segment['id'], {
            'type': '场景', 'cat1': '办公区', 'need': '队列分组%d' % index,
            'desc': '队列分组%d' % index, 'gen_prompt': 'A test room %d' % index,
            'image_no': 'grp-img-%d' % index, 'gen_mode': 'text_to_image'})
        images.append(ok(client, 'POST', '/asset-requests/%s/generate' % request['id']))
    snapshot = ok(client, 'GET', '/queue')
    assert snapshot['type_order'] == ['image', 'pass1', 'pass2', 'sound']
    groups = {item['kind']: item for item in snapshot['groups']}
    assert groups['image']['count'] == 2 and groups['pass1']['count'] == 1
    assert snapshot['queued'][0]['kind'] == 'image'
    moved = ok(client, 'POST', '/queue/order', {
        'version': snapshot['version'], 'type_order': ['pass1', 'image', 'pass2']})
    assert moved['type_order'] == ['pass1', 'image', 'pass2', 'sound']
    assert moved['queued'][0]['id'] == video['id']
    order = [item['id'] for item in moved['queued']]
    order = [order[-1], *order[:-1]]
    regrouped = ok(client, 'POST', '/queue/order', {
        'version': moved['version'], 'order': order})
    assert regrouped['queued'][0]['id'] == video['id']
    for job in [video, *images]:
        ok(client, 'POST', '/queue/%s/cancel' % job['id'])


def test_run_mode_and_queue_interfaces(client):
    assert ok(client, 'GET', '/mode')['mode'] == 'IDLE'
    assert ok(client, 'PUT', '/mode', {'mode': 'MAINTENANCE', 'reason': '维护'})['mode'] == 'MAINTENANCE'
    assert ok(client, 'PUT', '/mode', {'mode': 'IDLE'})['mode'] == 'IDLE'
    error = failed(client, 'PUT', '/mode', {'mode': 'UNKNOWN'})
    assert error['code'] == 'INVALID_ARGUMENT'

    project, episode, _, segment, prompt = base(client)
    candidates = ok(client, 'GET', '/episodes/%s/generation-candidates' % episode['id'])
    assert candidates['prompts'][0]['prompt_id'] == prompt['id']
    assert candidates['prompts'][0]['has_video'] is False

    queue = client.app.state.drama_queue
    queue.config['enabled'] = True
    job = ok(client, 'POST', '/segments/%s/generate' % segment['id'], {'prompt_id': prompt['id']})
    assert job['status'] == 'queued' and job['stage'] == 'pass1'
    duplicate = failed(client, 'POST', '/segments/%s/generate' % segment['id'], {'prompt_id': prompt['id']})
    assert duplicate['code'] == 'DUPLICATE_JOB'
    snapshot = ok(client, 'GET', '/queue')
    assert snapshot['queued'][0]['id'] == job['id']
    assert ok(client, 'POST', '/queue/refresh')['queued'][0]['id'] == job['id']
    assert ok(client, 'POST', '/queue/order', {'order': [job['id']]})['queued'][0]['id'] == job['id']
    assert failed(client, 'POST', '/queue/order', {'order': []})['code'] == 'INVALID_ARGUMENT'
    assert ok(client, 'POST', '/queue/pause', {'paused': True})['paused'] is True
    assert ok(client, 'POST', '/queue/pause', {'paused': False})['paused'] is False
    assert ok(client, 'POST', '/queue/%s/cancel' % job['id'])['status'] == 'cancelled'
    retried = ok(client, 'POST', '/queue/%s/retry' % job['id'])
    assert retried['status'] == 'queued' and retried['attempt'] == 1
    assert ok(client, 'POST', '/queue/%s/cancel' % job['id'])['status'] == 'cancelled'

    batch = ok(client, 'POST', '/episodes/%s/generate-batch' % episode['id'],
               {'prompt_ids': [prompt['id']]})
    assert batch['submitted'][0]['prompt_id'] == prompt['id']
    ok(client, 'POST', '/queue/%s/cancel' % batch['submitted'][0]['id'])
    again = ok(client, 'POST', '/episodes/%s/generate-batch' % episode['id'],
               {'prompt_ids': [prompt['id']]})
    assert again['submitted']
    ok(client, 'POST', '/queue/%s/cancel' % again['submitted'][0]['id'])

    ok(client, 'POST', '/segments/%s/select-prompt' % segment['id'], {'pid': 'A'})
    with client.service.lock, client.service.db.transaction() as db:
        from backend.database import Entity
        row = db.get(Entity, prompt['id'])
        client.service.db.change(row, {**row.data, 'videos': [
            {'stage': 'pass1', 'asset_id': 'a1', 'media_key': 'k1'}],
            'latents': {'video': 'v.latent', 'audio': 'a.latent'}})
    existing = ok(client, 'POST', '/episodes/%s/generate-batch' % episode['id'],
                   {'prompt_ids': [prompt['id']]})
    assert existing['skipped'][0]['reason'] == '已有视频，不重抽'
    second = ok(client, 'POST', '/episodes/%s/second-pass-batch' % episode['id'])
    assert second['submitted'][0]['stage'] == 'pass2'
    repeat = ok(client, 'POST', '/episodes/%s/second-pass-batch' % episode['id'])
    assert repeat['submitted'] == [] and repeat['skipped'][0]['reason']


def test_delete_prompt_videos_and_prompt(client):
    _, _, _, segment, prompt = base(client)
    ok(client, 'POST', '/segments/%s/select-prompt' % segment['id'], {'pid': 'A'})
    with client.service.lock, client.service.db.transaction() as db:
        row = db.get(Entity, prompt['id'])
        client.service.db.change(row, {
            **row.data, 'videos': [{'stage': 'pass2', 'asset_id': 'video-asset',
                                    'media_key': 'k', 'checksum': 'c', 'size': 1}],
            'video_asset_id': 'video-asset', 'video_status': 'completed',
            'latents': {'video': 'v', 'audio': 'a'}})
        segment_row = db.get(Entity, segment['id'])
        client.service.db.change(segment_row, {
            **segment_row.data, 'selected_video_asset_id': 'video-asset',
            'video_status': 'completed'})
    cleared = ok(client, 'DELETE', '/prompts/%s/videos' % prompt['id'])
    assert cleared['videos'] == [] and cleared['video_status'] == ''
    assert cleared['latents'] == {}
    failed(client, 'DELETE', '/prompts/%s/videos' % prompt['id'])
    deleted = ok(client, 'DELETE', '/prompts/%s' % prompt['id'], {'force': True})
    assert deleted['status'] == 'deleted'


def test_export_package_and_download(client):
    _, episode, _, _, _ = base(client)
    result = ok(client, 'POST', '/episodes/%s/export' % episode['id'])
    assert result['missing']
    name = result['download'].rsplit('/', 1)[-1]
    response = client.get('/api/drama/exports/' + name)
    match_route(client, '/api/drama/exports/' + name, 'GET')
    assert response.status_code == 200
    assert response.content[:2] == b'PK'
    failed(client, 'GET', '/exports/not-exists.zip')


def test_reference_tasks_summaries_search_and_retry(client, monkeypatch):
    from backend.drama.reference import BiliClient

    def fake_list(self, mid, order='pubdate', limit=20):
        yield {'bvid': 'BV1xx411c7mD', 'title': '投稿一', 'pubdate': 1, 'length': '10:00'}

    monkeypatch.setattr(BiliClient, 'list_up_videos', fake_list)
    up = ok(client, 'POST', '/reference/up-videos', {'target': '12345', 'count': 5})
    assert up['videos'][0]['bvid'] == 'BV1xx411c7mD'

    task = ok(client, 'POST', '/reference/tasks', {
        'mode': 'up', 'target': '12345', 'cookie': 'SESSDATA=test',
        'count': 1, 'list_only': True})
    assert task['status'] == 'queued'
    assert ok(client, 'GET', '/reference/tasks')[0]['id'] == task['id']
    assert ok(client, 'GET', '/reference/tasks/%s' % task['id'])['id'] == task['id']
    assert ok(client, 'GET', '/reference/tasks/%s/wait' % task['id'])['id'] == task['id']
    selected = ok(client, 'POST', '/reference/tasks/%s/fetch-selected' % task['id'],
                  {'cookie': 'SESSDATA=test', 'bvids': ['BV1xx411c7mD']})
    assert selected['tasks'][0]['mode'] == 'single'
    direct = ok(client, 'POST', '/reference/fetch-selected',
                {'cookie': 'SESSDATA=test', 'bvids': ['BV1xx411c7mD']})
    assert direct['tasks'][0]['mode'] == 'single'
    retry = ok(client, 'POST', '/reference/tasks/%s/retry' % task['id'],
               {'cookie': 'SESSDATA=test', 'bvid': 'BV1xx411c7mD'})
    assert retry['retry']['target'] == 'BV1xx411c7mD'
    monkeypatch.setattr('backend.drama.reference.load_cookie', lambda: '')
    missing = failed(client, 'POST', '/reference/tasks', {'mode': 'single', 'target': 'BV1xx411c7mD'})
    assert missing['code'] == 'COOKIE_REQUIRED'

    project = base(client)[0]
    summary = ok(client, 'POST', '/reference/summaries', {
        'title': '写作技巧', 'type': '写作技巧', 'body': '第一行',
        'source_refs': [], 'project_ids': [project['id']]})
    with client.service.lock, client.service.db.transaction() as db:
        from backend.database import Entity
        row = db.get(Entity, summary['id'])
        client.service.db.change(row, {**row.data, 'segments': [
            {'start': 1.0, 'end': 2.0, 'text': '第一句台词'},
            {'start': 3.0, 'end': 4.5, 'text': '第二句台词'}]})
    listed = ok(client, 'GET', '/reference/episodes', params={'project_id': project['id']})
    assert listed[0]['id'] == summary['id']
    assert listed[0]['version'] >= 1 and listed[0]['status'] == 'active'
    assert listed[0]['source_refs'] == []
    assert listed[0]['is_summary'] is True
    detail = ok(client, 'GET', '/reference/episodes/%s' % summary['id'])
    assert detail['title'] == '写作技巧' and detail['is_summary'] is True
    hits = ok(client, 'GET', '/reference/episodes/%s/search' % summary['id'], params={'q': '第二句'})
    assert hits['hits'][0]['index'] == 2
    edited = ok(client, 'PUT', '/reference/summaries/%s' % summary['id'], {'body': '改过的正文'})
    assert edited['body'] == '改过的正文'
    meta = ok(client, 'PUT', '/reference/summaries/%s' % summary['id'],
              {'title': '新的标题', 'type': '内容', 'source_refs': [summary['id']]})
    assert meta['title'] == '新的标题' and meta['type'] == '内容'
    assert meta['source_refs'][0]['knowledge_id'] == summary['id']
    failed(client, 'GET', '/reference/episodes/%s/search' % summary['id'])
    failed(client, 'POST', '/reference/up-videos', {'target': '不是UID'})


def test_mcp_skill_query_write_and_isolation(client, tmp_path):
    skill_id = ensure_skill(client)
    assert mcp_ok(client, 'skill', {})['skills']
    detail = mcp_ok(client, 'skill', {'skill_id': skill_id})
    assert 'rules_token' not in detail
    project = mcp_ok(client, 'write', {'action': 'create_project', 'name': 'MCP接口剧'})
    episode = mcp_ok(client, 'write', {'action': 'create_episode',
                                      'project_id': project['id'], 'no': 1})
    segment = mcp_ok(client, 'write', {'action': 'create_segment',
                                       'episode_id': episode['id'], 'no': 1})
    shell = mcp_ok(client, 'write', {'action': 'create_prompt',
                                     'segment_id': segment['id'], 'pid': 'A'})
    credential = mcp_ok(client, 'query', {
        'action': 'prepare', 'project_id': project['id'],
        'episode_id': episode['id'], 'stage': '写提示词'})['credential']
    prompt_file = tmp_path / '提示词.md'
    prompt_file.write_text('提示词', encoding='utf-8')
    prompt = mcp_ok(client, 'write', {
        'action': 'upload_document', 'credential': credential, 'prompt_id': shell['id'],
        'file_path': str(prompt_file),
        'expected_version': shell['version'], 'expected_revision': shell['revision']})
    assert prompt['id'] == shell['id'] and shell['pid'] == 'A'
    assert mcp_ok(client, 'query', {'action': 'scopes'})['projects']
    assert mcp_ok(client, 'query', {'action': 'context', 'project_id': project['id']})['project']
    assert mcp_ok(client, 'query', {'action': 'tree', 'project_id': project['id']})['episodes']
    found = mcp_ok(client, 'query', {'action': 'search', 'project_id': project['id'], 'q': '提示词'})
    assert found
    grep = mcp_ok(client, 'query', {'action': 'grep', 'project_id': project['id'],
                                    'keywords': ['提示词']})
    assert grep['hits']
    for resource in ('project', 'episode', 'document', 'segment', 'prompt', 'role',
                     'asset', 'asset_request', 'knowledge_item', 'workflow_profile'):
        payload = {'action': 'list', 'resource': resource, 'project_id': project['id']}
        if resource in ('segment',):
            payload['episode_id'] = episode['id']
        if resource == 'prompt':
            payload['segment_id'] = segment['id']
        mcp_ok(client, 'query', payload)
    mcp_ok(client, 'query', {'action': 'detail', 'resource': 'project', 'project_id': project['id']})
    mcp_ok(client, 'query', {'action': 'detail', 'resource': 'episode', 'episode_id': episode['id']})
    mcp_ok(client, 'query', {'action': 'detail', 'resource': 'segment', 'segment_id': segment['id']})
    mcp_ok(client, 'query', {'action': 'detail', 'resource': 'prompt', 'prompt_id': prompt['id']})

    summary = mcp_ok(client, 'write', {'action': 'create_reference_summary',
                                      'title': 'MCP参考', 'type': '内容', 'body': '正文'})
    assert mcp_ok(client, 'query', {'action': 'detail', 'resource': 'reference_episode',
                                    'knowledge_id': summary['id']})['title'] == 'MCP参考'
    isolated = mcp_call(client, 'query', {'action': 'list', 'resource': 'reference_episode',
                                          'project_id': project['id']})
    assert not isolated.get('isError')
    assert isolated['data'] == []
    denied = mcp_call(client, 'query', {'action': 'detail', 'resource': 'reference_episode',
                                        'project_id': project['id'], 'knowledge_id': summary['id']})
    assert denied['isError'] and denied['error']['code'] == 'NOT_BOUND'
    mcp_ok(client, 'admin', {'action': 'bind_knowledge_item', 'project_id': project['id'],
                             'knowledge_id': summary['id']})
    assert mcp_ok(client, 'query', {'action': 'list', 'resource': 'reference_episode',
                                    'project_id': project['id']})[0]['id'] == summary['id']
    mcp_ok(client, 'write', {'action': 'edit_reference_summary', 'knowledge_id': summary['id'],
                             'body': '新正文'})
    profile = mcp_ok(client, 'write', {'action': 'create_workflow_profile', 'name': 'MCP档案',
                                       'stages': [{'stage': 'pass1'}]})
    assert mcp_ok(client, 'query', {'action': 'detail', 'resource': 'workflow_profile',
                                    'profile_id': profile['id']})['name'] == 'MCP档案'
    mcp_ok(client, 'write', {'action': 'update_workflow_profile', 'profile_id': profile['id'],
                             'notes': '更新'})
    mcp_ok(client, 'write', {'action': 'delete_workflow_profile', 'profile_id': profile['id']})
    mcp_ok(client, 'admin', {'action': 'unbind_knowledge_item', 'project_id': project['id'],
                             'knowledge_id': summary['id']})
    mcp_ok(client, 'write', {'action': 'set_run_mode', 'mode': 'IDLE'})
    error = mcp_call(client, 'write', {'action': 'create_workflow_profile',
                                       'stages': [{'stage': 'pass1'}]})
    assert error['isError'] and error['error']['code'] == 'INVALID_ARGUMENT'


def test_timeline_default_replace_adopt_and_export_targets(client):
    project, episode, scene, segment, prompt = base(client)
    service = client.service
    with service.db.transaction() as db:
        one = service.db.add(db, 'drama_asset', {
            'media_key': 'media-1', 'checksum': 'c1', 'size': 10, 'source_path': 'one.mp4',
        }, 'active', parent=project['id'])
        two = service.db.add(db, 'drama_asset', {
            'media_key': 'media-2', 'checksum': 'c2', 'size': 20, 'source_path': 'two.mp4',
        }, 'active', parent=project['id'])
        row = db.get(Entity, prompt['id'])
        service.db.change(row, {**row.data, 'videos': [
            {'asset_id': one.id, 'stage': 'pass1', 'media_key': 'media-1', 'checksum': 'c1',
             'size': 10, 'filename': 'one.mp4'},
            {'asset_id': two.id, 'stage': 'pass2', 'media_key': 'media-2', 'checksum': 'c2',
             'size': 20, 'filename': 'two.mp4'},
        ]})

    timeline = ok(client, 'GET', '/episodes/%s/timeline' % episode['id'])
    assert timeline['clips'][0]['stage'] == 'pass2' and timeline['clips'][0]['adopted']
    assert len(timeline['clips'][0]['candidates']) == 2

    replaced = ok(client, 'POST', '/episodes/%s/timeline/clips/%s/replace' % (episode['id'], segment['id']),
                  {'asset_id': one.id})
    assert replaced['clips'][0]['stage'] == 'pass1'
    unadopted = ok(client, 'POST', '/episodes/%s/timeline/clips/%s/unadopt' % (episode['id'], segment['id']))
    assert unadopted['clips'][0]['adopted'] is False
    adopted = ok(client, 'POST', '/episodes/%s/timeline/clips/%s/adopt' % (episode['id'], segment['id']))
    assert adopted['clips'][0]['adopted'] is True

    assert failed(client, 'POST', '/episodes/%s/timeline/clips/%s/replace' % (episode['id'], segment['id']),
                  {'asset_id': 'not-exists'})['code'] == 'INVALID_ARGUMENT'
    assert failed(client, 'POST', '/episodes/%s/export' % episode['id'],
                  {'target': 'premiere'})['code'] == 'INVALID_ARGUMENT'


def test_prompt_slots_versions_and_soft_delete(client):
    project, episode, scene, segment, prompt = base(client)
    role = ok(client, 'POST', '/projects/%s/roles' % project['id'],
              {'name': '陆不懂', 'desc': '原始人设'})
    image_one = ok(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '人物参考', 'name': '定妆一', 'owner': role['name'],
        'cat1': '角色定妆', 'desc': '正面'})
    image_two = ok(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '人物参考', 'name': '定妆二', 'owner': role['name'],
        'cat1': '角色定妆', 'desc': '侧面'})
    voice = ok(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '声音', 'name': '音色', 'cat1': '其他声音', 'desc': '角色音色'})

    first = ok(client, 'POST', '/prompts/%s/slots' % prompt['id'], {
        'version': prompt['version'], 'revision': prompt['revision'],
        'slots': {'Picture 1': image_one['id'], 'ref_audio_1': voice['id']}})
    assert first['slots'] == {'ref_image_1': image_one['id'], 'ref_audio_1': voice['id']}
    assert image_one['id'] in first['refs'] and voice['id'] in first['refs']

    second = ok(client, 'POST', '/prompts/%s/slots' % prompt['id'], {
        'version': first['version'], 'revision': first['revision'],
        'slots': {'ref_image_1': image_two['id']}})
    assert second['slots']['ref_image_1'] == image_two['id']
    assert image_one['id'] not in second['refs'] and voice['id'] in second['refs']
    assert second['versions'][1]['slots']['ref_image_1'] == image_one['id']

    assert failed(client, 'POST', '/prompts/%s/slots' % prompt['id'], {
        'version': second['version'], 'revision': second['revision'],
        'slots': {'ref_video_1': image_one['id']}})['code'] == 'INVALID_ARGUMENT'

    saved = ok(client, 'POST', '/prompts/%s/save' % prompt['id'], {'version': second['version']})
    revisions = ok(client, 'GET', '/prompts/%s/revisions' % prompt['id'])['revisions']
    assert len(revisions) == 3
    restored = ok(client, 'POST', '/prompts/%s/restore' % prompt['id'], {
        'version': saved['version'], 'v': 2})
    assert restored['slots']['ref_image_1'] == image_one['id']
    assert image_two['id'] not in restored['refs']

    ok(client, 'POST', '/segments/%s/select-prompt' % segment['id'], {'pid': 'A'})
    assert failed(client, 'DELETE', '/prompts/%s' % prompt['id'])['code'] == 'REFERENCED'
    deleted = ok(client, 'DELETE', '/prompts/%s' % prompt['id'], {'force': True})
    assert deleted['status'] == 'deleted' and deleted['selected_prompt_id'] == ''
    assert ok(client, 'GET', '/segments/%s/prompts' % segment['id']) == []

    extra = ok(client, 'POST', '/segments/%s/prompts' % segment['id'], {
        'pid': 'B', 'prompt': '第二行'})
    assert failed(client, 'DELETE', '/segments/%s' % segment['id'])['code'] == 'REFERENCED'
    removed = ok(client, 'DELETE', '/segments/%s' % segment['id'], {'force': True})
    assert removed['prompts'] == 1
    assert ok(client, 'GET', '/episodes/%s/segments' % episode['id']) == []

    knowledge = ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'title': '规则一', 'body': '正文一', 'scope': [project['id']],
        'tasks': ['写剧本'], 'timing': '创作前必读', 'priority': 2})
    edited = ok(client, 'PUT', '/knowledge/%s' % knowledge['id'], {
        'version': knowledge['version'], 'revision': knowledge['revision'],
        'title': '规则二', 'body': '正文二', 'save': True})
    assert edited['versions'][0]['title'] == '规则二'
    assert edited['versions'][0]['scope'] == [project['id']]
    assert ok(client, 'DELETE', '/knowledge/%s' % knowledge['id'])['status'] == 'deleted'

    bound = ok(client, 'POST', '/knowledge', {'kind': 'rule', 'title': '绑定规则', 'body': '正文'})
    ok(client, 'POST', '/projects/%s/bindings' % project['id'],
       {'knowledge_id': bound['id']})
    assert ok(client, 'DELETE', '/knowledge/%s' % bound['id'])['status'] == 'deleted'
    assert ok(client, 'GET', '/knowledge/%s/bindings' % bound['id']) == []

    reference = ok(client, 'POST', '/knowledge',
                   {'kind': 'reference', 'title': '参考一', 'body': '正文'})
    ok(client, 'POST', '/projects/%s/bindings' % project['id'],
       {'knowledge_id': reference['id']})
    assert failed(client, 'DELETE', '/knowledge/%s' % reference['id'])['code'] == 'REFERENCED'

    promoted = ok(client, 'POST', '/roles/%s/promote' % role['id'])
    assert promoted['avatar']['source_role_id'] == role['id']
    assert promoted['role']['linked_avatar_id'] == promoted['avatar']['id']


def test_prompt_and_knowledge_history_restore(client):
    project, _, _, segment, prompt = base(client)
    edited = ok(client, 'PUT', '/prompts/%s' % prompt['id'], {
        'version': prompt['version'], 'revision': prompt['revision'],
        'prompt': '新的提示词正文'})
    assert edited['prompt'] == '新的提示词正文'
    assert edited['versions'][0]['prompt'] == '第一行\n第二行'
    revisions = ok(client, 'GET', '/prompts/%s/revisions' % prompt['id'])
    assert revisions['revisions'][0]['v'] == 1
    restored = ok(client, 'POST', '/prompts/%s/restore' % prompt['id'], {
        'version': edited['version'], 'v': 1})
    assert restored['prompt'] == '第一行\n第二行'

    rule = ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'title': '规则一', 'body': '正文一', 'scope': ['通用'],
        'tasks': ['写剧本'], 'timing': '创作前必读', 'read': 'full', 'priority': 2})
    first = ok(client, 'PUT', '/knowledge/%s' % rule['id'], {
        'version': rule['version'], 'revision': rule['revision'],
        'title': '规则二', 'body': '正文二', 'timing': '执行前必读',
        'read': 'summary', 'priority': 1, 'save': True})
    second = ok(client, 'PUT', '/knowledge/%s' % rule['id'], {
        'version': first['version'], 'revision': first['revision'],
        'title': '规则三', 'body': '正文三', 'save': True})
    assert len(second['versions']) == 2
    history = ok(client, 'GET', '/knowledge/%s/revisions' % rule['id'])
    assert [item['v'] for item in history['revisions']] == [1, 2]
    restored_rule = ok(client, 'POST', '/knowledge/%s/restore' % rule['id'], {
        'version': second['version'], 'v': 1})
    assert restored_rule['title'] == '规则二' and restored_rule['body'] == '正文二'
    assert restored_rule['timing'] == '执行前必读'
    assert restored_rule['read'] == 'summary' and restored_rule['priority'] == 1


def test_skill_files_create_update_restore_and_type_switch(client):
    skill = ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'type': 'skill', 'skill_id': 'file-skill', 'title': '文件技能',
        'body': '# 文件技能\n\n主文档', 'scope': [], 'tasks': [], 'priority': 1,
        'files': [{'name': 'references/a.md', 'content': '第一版'}]})
    assert [item['name'] for item in skill['files']] == ['references/a.md']

    body_only = ok(client, 'PUT', '/knowledge/%s' % skill['id'], {
        'version': skill['version'], 'revision': skill['revision'],
        'body': '# 文件技能\n\n只改正文', 'save': True})
    assert body_only['files'][0]['content'] == '第一版'

    edited = ok(client, 'PUT', '/knowledge/%s' % skill['id'], {
        'version': body_only['version'], 'revision': body_only['revision'],
        'files': [{'name': 'references/a.md', 'content': '第二版'},
                  {'name': 'references/b.md', 'content': '新增附件'}], 'save': True})
    assert [item['name'] for item in edited['files']] == ['references/a.md', 'references/b.md']
    first_save = edited['versions'][0]
    assert [item['name'] for item in first_save['files']] == ['references/a.md']
    assert first_save['files'][0]['content'] == '第一版'
    assert [item['name'] for item in edited['files']] == ['references/a.md', 'references/b.md']

    restored = ok(client, 'POST', '/knowledge/%s/restore' % skill['id'], {
        'version': edited['version'], 'v': first_save['v']})
    assert [item['content'] for item in restored['files']] == ['第一版']
    assert restored['body'] == '# 文件技能\n\n只改正文'

    duplicate = failed(client, 'PUT', '/knowledge/%s' % skill['id'], {
        'version': restored['version'], 'revision': restored['revision'],
        'files': [{'name': 'references/a.md', 'content': '一'},
                  {'name': 'references/a.md', 'content': '二'}]})
    assert duplicate['code'] == 'DUPLICATE'
    invalid = failed(client, 'PUT', '/knowledge/%s' % skill['id'], {
        'version': restored['version'], 'revision': restored['revision'],
        'files': [{'name': 'SKILL.md', 'content': '不能作为附件'}]})
    assert invalid['code'] == 'INVALID_ARGUMENT'

    switched = ok(client, 'PUT', '/knowledge/%s' % skill['id'], {
        'version': restored['version'], 'revision': restored['revision'],
        'type': '其他规则', 'body': '# 文件技能\n\n改为普通规则'})
    assert 'files' not in switched and 'skill_id' not in switched

    rule = ok(client, 'POST', '/knowledge', {'kind': 'rule', 'title': '普通规则', 'body': '正文'})
    rejected = failed(client, 'PUT', '/knowledge/%s' % rule['id'], {
        'version': rule['version'], 'revision': rule['revision'],
        'files': [{'name': 'a.md', 'content': '正文'}]})
    assert rejected['code'] == 'INVALID_ARGUMENT'


def test_reference_cookie_episode_and_regenerate(client, tmp_path, monkeypatch):
    from backend.drama import reference
    monkeypatch.setattr(reference, 'COOKIE_FILE', tmp_path / 'cookie.enc')
    monkeypatch.setattr(reference, 'COOKIE_KEY_FILE', tmp_path / 'cookie.key')
    monkeypatch.setattr(reference, 'probe_login', lambda cookie: True)
    with client.service.lock:
        srt = client.service.store.put(
            BytesIO('1\n00:00:00,000 --> 00:00:01,000\n第一句\n\n'
                    '2\n00:00:01,000 --> 00:00:02,000\n第二句\n'.encode('utf-8')), 4096)
    with client.service.lock, client.service.db.transaction() as db:
        raw = client.service.db.add(db, 'drama_knowledge_item', {
            'kind': 'reference', 'title': '原始字幕｜测试', 'body': '第一句\n第二句',
            'type': '内容', 'read': 'full', 'revision': 1, 'versions': [],
            'is_summary': False,
            'source': {'platform': 'bilibili', 'bvid': 'BV1xx411c7mD',
                       'url': 'https://www.bilibili.com/video/BV1xx411c7mD',
                       'up_name': '测试UP'},
            'captured': {'srt': {'media_key': srt['key']}},
            'segments': [],
        }, 'active')
        raw_id = raw.id
    client.app.state.drama_reference.rebuild_missing_timelines()
    filled = ok(client, 'GET', '/reference/episodes/%s' % raw_id)
    assert filled['is_summary'] is False
    assert [line['text'] for line in filled['segments']] == ['第一句', '第二句']
    rebuilt = ok(client, 'POST', '/reference/episodes/%s/rebuild-timeline' % raw_id)
    assert [line['text'] for line in rebuilt['segments']] == ['第一句', '第二句']
    assert ok(client, 'PUT', '/reference/cookie', {'cookie': 'SESSDATA=test'})['configured']
    assert ok(client, 'GET', '/reference/cookie')['configured'] is True
    checked = ok(client, 'POST', '/reference/cookie/check', {'cookie': 'SESSDATA=test'})
    assert checked['configured'] is True and checked['login'] is True
    edited = ok(client, 'PUT', '/reference/episodes/%s' % raw_id,
                {'body': '改过的第一句\n改过的第二句'})
    assert [line['text'] for line in edited['segments']] == ['改过的第一句', '改过的第二句']
    assert ok(client, 'DELETE', '/reference/cookie')['configured'] is False
    assert failed(client, 'POST', '/reference/episodes/%s/refetch' % raw_id)['code'] == 'COOKIE_REQUIRED'
    summary = ok(client, 'POST', '/reference/summaries', {
        'title': '写作技巧', 'type': '写作技巧', 'body': '第一行',
        'source_refs': [{'knowledge_id': raw_id, 'start': 0.0, 'end': 1.0,
                         'quote': '第一句'}]})
    assert summary['source_refs'][0]['quote'] == '第一句'
    regenerated = ok(client, 'POST', '/reference/summaries/%s/regenerate' % summary['id'])
    assert regenerated['requested'] is True
    assert regenerated['regenerate_context']['sources'][0]['quote'] == '第一句'
    assert ok(client, 'DELETE', '/reference/episodes/%s' % raw_id)['status'] == 'deleted'


def test_knowledge_legacy_task_codes_are_normalized(client):
    project, episode, scene, segment, prompt = base(client)
    service = client.service
    with service.db.transaction() as db:
        legacy = service.db.add(db, 'drama_knowledge_item', {
            'kind': 'rule', 'title': '旧导入规则', 'body': '正文',
            'scope': [project['id']], 'tasks': ['script'], 'timing': 'before_write',
            'read': 'full', 'priority': 1, 'revision': 1, 'versions': []}, 'active')
    ok(client, 'POST', '/projects/%s/bindings' % project['id'],
       {'knowledge_id': legacy.id})
    rows = ok(client, 'GET', '/knowledge')
    assert rows[0]['tasks'] == ['写剧本'] and rows[0]['timing'] == '创作前必读'


def test_v12_source_review_and_sound_routes(client):
    """v1.2 新增接口逐个调用；错误分支只证明路由可达，业务断言在专项测试。"""
    ok(client, 'GET', '/categories')
    ok(client, 'GET', '/knowledge/scope-migration/preview')
    ok(client, 'POST', '/knowledge/scope-migration/apply', {})
    project = ok(client, 'POST', '/projects', {'name': 'v1.2路由', 'style': '喜剧'})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'],
                 {'title': '第01集', 'no': 1})
    body = '\n'.join('第%02d行' % number for number in range(1, 21))
    source = ok(client, 'POST', '/projects/%s/source-documents' % project['id'],
                {'title': '原文', 'body': body})
    ok(client, 'GET', '/projects/%s/source-documents' % project['id'])
    upload_path = '/api/drama/projects/%s/source-documents/upload' % project['id']
    uploaded = client.post(upload_path,
                           files={'file': ('extra.txt', '第一行\n第二行'.encode(), 'text/plain')},
                           data={'title': '文件导入原文'})
    match_route(client, upload_path, 'POST')
    assert uploaded.status_code == 200, uploaded.text
    ok(client, 'GET', '/source-documents/%s' % source['id'])
    ok(client, 'PUT', '/source-documents/%s' % source['id'], {'title': '原文一'})
    ok(client, 'GET', '/source-documents/%s/range' % source['id'],
       params={'start': 1, 'end': 5})
    ok(client, 'GET', '/source-documents/%s/revisions' % source['id'])
    ok(client, 'POST', '/source-documents/%s/text' % source['id'],
       {'mode': 'append', 'body': '\n第21行'})
    ok(client, 'GET', '/projects/%s/source-progress' % project['id'])
    ref = ok(client, 'POST', '/episodes/%s/source-refs' % episode['id'],
             {'document_id': source['id'], 'purpose': 'main',
              'ranges': [{'start': 1, 'end': 5}]})
    ok(client, 'GET', '/episodes/%s/source-refs' % episode['id'])
    ok(client, 'DELETE', '/source-refs/%s' % ref['id'])
    other = ok(client, 'POST', '/projects/%s/source-documents' % project['id'],
               {'title': '可删除原文', 'body': '正文'})
    ok(client, 'DELETE', '/source-documents/%s' % other['id'])

    task = ok(client, 'POST', '/creation-tasks',
              {'project_id': project['id'], 'episode_id': episode['id'],
               'stage': '写剧本'})
    ok(client, 'GET', '/episodes/%s/creation-tasks' % episode['id'])
    ok(client, 'GET', '/creation-tasks/%s' % task['id'])
    ok(client, 'POST', '/creation-tasks/%s/materials' % task['id'],
       {'title': '用户补充', 'body': '外部要求'})
    call(client, 'POST', '/stage-reviews/prepare',
         {'project_id': project['id'], 'episode_id': episode['id'],
          'stage': '写剧本', 'document_id': source['id']})
    call(client, 'POST', '/stage-reviews/submit',
         {'project_id': project['id'], 'episode_id': episode['id'],
          'stage': '写剧本', 'document_id': source['id']})
    ok(client, 'GET', '/stage-reviews', params={'episode_id': episode['id']})
    ok(client, 'GET', '/review-scheduler')
    call(client, 'GET', '/stage-reviews/missing')

    plan = ok(client, 'GET', '/episodes/%s/sound-plan' % episode['id'])
    ok(client, 'PUT', '/episodes/%s/sound-plan' % episode['id'],
       {'time_basis': 'estimate', 'version': plan['version']})
    clip = ok(client, 'POST', '/episodes/%s/sound-plan/clips' % episode['id'],
              {'category': '配乐', 'name': '主题', 'start_ms': 0, 'end_ms': 1000,
               'prompt': '低音乐器'})['clips'][0]
    ok(client, 'PUT', '/episodes/%s/sound-plan/clips/%s' % (episode['id'], clip['id']),
       {'name': '主题音乐'})
    ok(client, 'POST', '/episodes/%s/sound-plan/commit' % episode['id'], {})
    ok(client, 'GET', '/episodes/%s/sound-plan/versions' % episode['id'])
    ok(client, 'POST', '/episodes/%s/sound-plan/generation-preview' % episode['id'],
       {'clip_ids': [clip['id']]})
    call(client, 'POST', '/episodes/%s/sound-plan/clips/%s/generate'
         % (episode['id'], clip['id']), {})
    call(client, 'POST', '/episodes/%s/sound-plan/generate-batch' % episode['id'],
         {'clip_ids': [clip['id']]})
    call(client, 'POST', '/episodes/%s/sound-plan/clips/%s/apply'
         % (episode['id'], clip['id']), {})
    call(client, 'GET', '/episodes/%s/sound-plan/clips/%s/audio'
         % (episode['id'], clip['id']))
    ok(client, 'DELETE', '/episodes/%s/sound-plan/clips/%s' % (episode['id'], clip['id']))


def test_drama_edit_routes(client):
    """剧情剪辑路由在本文件登记覆盖；细节规则在 tests/test_drama_edit.py。"""
    project, episode, _, _, _ = base(client)
    ok(client, 'POST', '/episodes/%s/edit-timeline/initialize' % episode['id'])
    view = ok(client, 'POST', '/episodes/%s/edit-timeline/initialize' % episode['id'],
              {'confirm': True})
    ok(client, 'POST', '/episodes/%s/edit-timeline/sync' % episode['id'])
    ok(client, 'GET', '/episodes/%s/edit-timeline' % episode['id'])
    not_found = failed(client, 'PUT', '/episodes/%s/edit-timeline' % episode['id'],
                       {'revision': view['revision'] + 1, 'tracks': [], 'items': []})
    assert not_found['code'] == 'EDIT_VERSION_CONFLICT'
    blocked = failed(client, 'POST', '/episodes/%s/edit-export' % episode['id'],
                     {'target': 'jianying'})
    assert blocked['code'] == 'CONFIRM_REQUIRED'


def test_issue_routes(client):
    """审核问题库路由在本文件登记覆盖；状态机细节在 tests/test_drama_issues.py。"""
    project, episode, _, _, _ = base(client)
    issues = client.app.state.issues
    with client.service.db.transaction() as db:
        first = issues.create(db, {'project_id': project['id'], 'episode_id': episode['id'],
                                   'stage': '写剧本', 'type': '文本与可读性',
                                   'severity': 'P2', 'problem': '动作行出现乱码',
                                   'location': '场一', 'round': 1})
        second = issues.create(db, {'project_id': project['id'], 'episode_id': episode['id'],
                                    'stage': '写剧本', 'type': '文本与可读性',
                                    'severity': 'P2', 'problem': '标题行残字', 'round': 1})
    rows = ok(client, 'GET', '/issues',
              params={'project_id': project['id'], 'open_only': True})
    assert [row['code'] for row in rows] == [second['code'], first['code']]
    assert ok(client, 'GET', '/issues/%s' % first['code'])['status'] == 'open'
    assert ok(client, 'POST', '/issues/%s/submit' % first['code'],
              {'note': '已改'})['status'] == 'submitted'
    requested = ok(client, 'POST', '/issues/%s/merge-request' % first['code'],
                   {'into': second['code'], 'reason': '同一处乱码'})
    assert requested['merge_requests'][0]['decision'] == 'pending'
    decided = ok(client, 'POST', '/issues/%s/merge-decision' % first['code'],
                 {'into': second['code'], 'approved': True, 'reason': '确为同一处'})
    assert decided['status'] == 'merged'


def test_suggestion_routes(client):
    """审核建议库 REST 与 MCP 路由在本文件登记覆盖。"""
    project, episode, _, _, _ = base(client)
    with client.service.db.transaction() as db:
        created = client.app.state.suggestions.create(db, {
            'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '导演设计', 'severity': 'P2',
            'observation': '转身前可以留半拍'})
    rows = ok(client, 'GET', '/suggestions',
              params={'project_id': project['id'], 'stage': '导演设计'})
    assert rows[0]['code'] == created['code']
    assert ok(client, 'GET', '/suggestions/%s' % created['code'])['status'] == '待响应'
    assert ok(client, 'POST', '/suggestions/%s/respond' % created['code'],
              {'decision': 'adopt', 'note': '可试'})['status'] == '已采纳待修改'
    assert ok(client, 'POST', '/suggestions/%s/confirm' % created['code'],
              {'result': 'confirmed', 'note': '已核对'})['status'] == '已确认'
    response = client.post('/api/drama-mcp/suggestion', json={
        'action': 'query', 'project_id': project['id'], 'stage': '导演设计'})
    match_route(client, '/api/drama-mcp/suggestion', 'POST')
    assert response.status_code == 200 and response.json()['ok']


def test_feedback_issue_routes(client):
    """问题反馈页的 REST 路由：登记、列表、详情、跟进。"""
    project, _, _, _, _ = base(client)
    created = ok(client, 'POST', '/feedback-issues', {
        'title': '台词与口型不同步', 'user_report': '第三集念白对不上嘴。',
        'project_id': project['id'], 'category': '对白与台词', 'severity': 'P1'})
    rows = ok(client, 'GET', '/feedback-issues', params={'status': 'open'})
    assert created['code'] in [item['code'] for item in rows]
    assert ok(client, 'GET', '/feedback-issues/%s' % created['code'])['title'] == '台词与口型不同步'
    updated = ok(client, 'PUT', '/feedback-issues/%s' % created['code'],
                 {'status': 'verified', 'progress': '复测通过'})
    assert updated['status'] == 'verified'


def test_keyframe_feedback_and_shot_coverage(client):
    project, episode, scene, first, prompt = base(client)
    episode_id, project_id = episode['id'], project['id']
    segments_path = f'/episodes/{episode_id}/segments'
    assert failed(client, 'POST', segments_path, {'duration': 11})['code'] == 'INVALID_ARGUMENT'
    first = ok(client, 'PUT', f"/segments/{first['id']}", {
        'duration': 8, 'shot_coverage': [{'shot': 'S01', 'start': 0, 'end': 8}],
    })
    for wrong_start in (7, 9):
        rejected = failed(client, 'POST', segments_path, {
            'duration': 6, 'scene_id': scene['id'],
            'shot_coverage': [{'shot': 'S01', 'start': wrong_start, 'end': wrong_start + 6}],
        })
        assert rejected['code'] == 'SHOT_COVERAGE_CONFLICT'
    second = ok(client, 'POST', segments_path, {
        'duration': 6, 'scene_id': scene['id'],
        'shot_coverage': [{'shot': 'S01', 'start': 8, 'end': 14}],
    })

    def make_image(name, color):
        from PIL import Image
        buffer = BytesIO()
        Image.new('RGB', (4, 4), color).save(buffer, 'PNG')
        asset = ok(client, 'POST', f'/projects/{project_id}/assets',
                   {'type': '场景', 'name': name, 'cat1': '场景图', 'desc': '时点参照'})
        assert upload(client, f"/assets/{asset['id']}/file", buffer.getvalue()).status_code == 200
        return asset['id'], buffer.getvalue()

    a, pixels_a = make_image('第一张', 'blue')
    b, _ = make_image('第二张', 'green')
    c, _ = make_image('替换图', 'red')
    action = {'action': 'publish_keyframe', 'shot': 'S01', 'frame': 1}
    key = mcp_ok(client, 'write', {**action, 'segment_id': first['id'], 'asset_id': a})
    ok(client, 'POST', f"/prompts/{prompt['id']}/slots", {'slots': {'Picture 1': a}})
    no_grid = {'action': 'publish_keyframe', 'segment_id': second['id'], 'asset_id': a}
    assert mcp_call(client, 'write', no_grid)['error']['code'] == 'INVALID_ARGUMENT'
    grid = {'rows': 2, 'columns': 2,
            'cells': [{'row': r, 'column': c, 'shot': 'S01', 'purpose': '帧点'}
                      for r in (1, 2) for c in (1, 2)]}
    grid_frame = mcp_ok(client, 'write', {**no_grid, 'grid': grid})
    assert grid_frame['grid'] == grid
    ok(client, 'POST', f"/segments/{second['id']}/keyframes/review",
       {'keyframe_id': grid_frame['id'], 'status': 'confirmed'})
    writer = mcp_ok(client, 'query', {'action': 'prepare', 'stage': '写提示词',
                                     'project_id': project_id, 'episode_id': episode_id,
                                     'segment_id': second['id']})
    selected = writer['production_handoff']['confirmed_keyframes']
    assert [frame['grid'] for frame in selected] == [grid]
    dependent = mcp_ok(client, 'write', {**action, 'segment_id': second['id'], 'asset_id': b,
                                         'references': [{'asset_id': a, 'purpose': '上一帧'}]})
    review_path = f"/segments/{first['id']}/keyframes/review"
    video_path = f"/segments/{first['id']}/generate"
    client.app.state.drama_queue.config['enabled'] = True
    # 图片默认生效：关键帧发布即有图可用，未人工确认也能提交视频并排入队列。
    initial_video = ok(client, 'POST', video_path, {'prompt_id': prompt['id']})
    assert initial_video['status'] == 'queued'
    ok(client, 'POST', review_path, {'keyframe_id': key['id'], 'status': 'confirmed'})
    reference_path = f"/segments/{second['id']}/keyframes/{dependent['id']}/file?reference_id={a}"
    assert call(client, 'GET', reference_path).content == pixels_a
    response = ok(client, 'POST', f"/segments/{second['id']}/keyframes/review",
                  {'keyframe_id': dependent['id'], 'reference_id': a,
                   'status': 'changes_requested', 'note': '参考图的背景需要补光'})
    assert response['asset_id'] == a
    reference_feedback = mcp_ok(client, 'query', {'action': 'list', 'resource': 'keyframe',
                                                   'episode_id': episode_id, 'pending_only': True})['items']
    assert reference_feedback[0]['id'] == dependent['id']
    assert reference_feedback[0]['reference_images'][0]['used_in_video']
    assert reference_feedback[0]['reference_images'][0]['feedback']['notes'][0]['text'] == '参考图的背景需要补光'
    ok(client, 'POST', review_path, {'keyframe_id': key['id'], 'status': 'changes_requested',
                                     'note': '保留背景'})
    items = mcp_ok(client, 'query', {'action': 'list', 'resource': 'keyframe',
                                    'episode_id': episode_id, 'pending_only': True})['items']
    assert items[0]['notes'][0]['text'] == '保留背景'
    published = mcp_ok(client, 'write', {**action, 'segment_id': first['id'], 'asset_id': c,
                                         'expected_keyframe_id': key['id']})
    assert published['status'] == 'pending'
    assert failed(client, 'POST', review_path, {'keyframe_id': key['id'], 'status': 'confirmed'})
    frames = ok(client, 'GET', f'/episodes/{episode_id}/keyframes')
    assert any(item['changed_references'] == [a] for item in frames if item['segment_id'] == second['id'])
    assert call(client, 'GET', f"/segments/{first['id']}/keyframes/{key['id']}/file").content == pixels_a
    assert ok(client, 'POST', review_path, {'keyframe_id': published['id'],
                                           'status': 'confirmed'})['status'] == 'confirmed'
    updated = ok(client, 'GET', f"/segments/{first['id']}/prompts")[0]
    assert updated['slots']['ref_image_1'] == c and updated['keyframe_updated']
    with client.service.db.transaction() as db:
        frozen = db.get(Entity, initial_video['id']).data
        assert frozen['reference_slots']['ref_image_1'] == a
        assert frozen['keyframe_images'][a]['media_key'] == key['image']['media_key']
    ok(client, 'POST', f"/queue/{initial_video['id']}/cancel")
    new_video = ok(client, 'POST', video_path, {'prompt_id': prompt['id']})
    with client.service.db.transaction() as db:
        frozen = db.get(Entity, new_video['id']).data
        assert frozen['reference_slots']['ref_image_1'] == c
        assert frozen['keyframe_images'][c]['media_key'] == published['image']['media_key']


def test_white_model_h3_submission_and_collection(client, tmp_path, monkeypatch):
    import json
    from backend.drama.queue import _job_data

    project, episode, scene, segment, _ = base(client)
    scope = {'project_id': project['id'], 'episode_id': episode['id']}
    scene_id, segment_id = scene['id'], segment['id']
    ok(client, 'PUT', f'/segments/{segment_id}', {
        'shot_coverage': [{'shot': 'S01', 'start': 0, 'end': 6}],
    })
    images = []
    for index in (1, 2):
        asset = ok(client, 'POST', f"/projects/{project['id']}/assets",
                   {'type': '场景', 'name': f'参照{index}', 'cat1': '场景图', 'desc': '拍摄依据'})
        assert upload(client, f"/assets/{asset['id']}/file", png_bytes()).status_code == 200
        images.append(asset['id'])
    storyboard = ok(client, 'POST', '/documents', {
        **scope, 'scope': 'episode', 'type': 'storyboard', 'title': '分镜',
        'body': '# 分镜\n\n## 2.1 制作交接\n'
                '| 类别 | 事项或实际编号 | 状态 | 影响场/镜/组及受限步骤 | 下一步及验收证据 |\n'
                '| --- | --- | --- | --- | --- |\n'
                f'| 白模 | 白模截图 {images[0]} | 已具备 | 镜S01 | 用已核对截图 |\n'
                f'| 素材 | 图 {images[1]} | 已具备 | S01—S03 | 保持外观 |',
    })
    model = {'action': 'register_white_model', 'scene_id': scene_id,
             'model_id': 'office', 'model_version': 'main-v1', 'scene_state': '白天',
             'model': {'objects': []}, 'approved_scope': ['人物近景'], 'evidence': '正侧面审图'}
    root = mcp_ok(client, 'write', model)
    derived = mcp_ok(client, 'write', {**model, 'model_id': 'pose', 'model_version': 'pose-v1',
                                      'source_id': root['id']})
    capture = mcp_ok(client, 'write', {
        'action': 'register_white_model_capture', 'scene_id': scene_id, 'segment_id': segment_id,
        'white_model_id': derived['id'], 'storyboard_id': storyboard['id'], 'approved_use': '人物近景',
        'shot': 'S01', 'frame': 1, 'camera': 'side', 'dimensions': [8, 8],
        'description': '办公桌位于人物右侧', 'checks': {'people': '在画', 'background': '已核', 'props': '在桌面'},
        'asset_id': images[0],
    })
    library = mcp_ok(client, 'query', {'action': 'list', 'resource': 'white_model', **scope,
                                      'scene_id': scene_id})
    assert [item['id'] for item in library['models']] == [root['id'], derived['id']]
    graph = {'4': {'class_type': 'MiniMaxH3ImageConditioning',
                   'inputs': {'prompt': '', 'width': 2560, 'height': 1440}},
             '8': {'class_type': 'SaveImage', 'inputs': {'filename_prefix': 'test', 'images': ['4', 0]}}}
    template = tmp_path / 'h3-api.json'
    template.write_text(json.dumps({'prompt': graph}), encoding='utf-8')
    workflow = ok(client, 'POST', '/image-workflows', {
        'name': 'H3 Image', 'gen_mode': 'reference_to_image',
        'workflow': {'format': 'h3_api', 'source_path': str(template)},
    })
    request = {'type': '场景', 'cat1': '场景图', 'need': '正式帧', 'desc': '侧面',
               'gen_prompt': 'Side view, follow Picture 2', 'gen_mode': 'reference_to_image',
               'scene_id': scene_id, 'shot': 'S01', 'frame': 1, 'image_workflow_id': workflow['id'],
               'references': [{'asset_id': images[1], 'purpose': '画风'},
                              {'asset_id': images[0], 'purpose': '白模截图'}]}
    path = f'/segments/{segment_id}/asset-requests'
    queue = client.app.state.drama_queue
    queue.config['enabled'] = True
    first = ok(client, 'POST', path, {**request, 'image_no': 'cycle-a', 'shot': '', 'frame': None})
    second = ok(client, 'POST', path, {**request, 'image_no': 'cycle-b', 'shot': '', 'frame': None,
                'references': [{'request_id': first['id'], 'purpose': '前一轮'}]})
    ok(client, 'PUT', f"/asset-requests/{first['id']}", {
        'references': [{'request_id': second['id'], 'purpose': '前一轮'}]})
    cycle = failed(client, 'POST', f"/asset-requests/{first['id']}/generate")
    assert cycle['code'] == 'IMAGE_REFERENCE_CYCLE'
    assert cycle['request_ids'] == [first['id'], second['id'], first['id']]

    for index, ref in enumerate(request['references']):
        partial = ok(client, 'POST', path, {
            **request, 'image_no': f'partial-{index}', 'references': [ref]})
        error = failed(client, 'POST', f"/asset-requests/{partial['id']}/generate")
        assert error['code'] == 'IMAGE_HANDOFF_REFERENCES_MISSING'
        assert [item['id'] for item in error['missing']] == [images[index]]

    unchecked = ok(client, 'POST', path, {**request, 'image_no': 'unverified'})
    assert failed(client, 'POST', f"/asset-requests/{unchecked['id']}/generate")[
        'code'] == 'WHITE_MODEL_CHECK_REQUIRED'
    profile = mcp_ok(client, 'write', {'action': 'save_asset_profile', 'project_id': project['id'],
                                      'type': '场地', 'name': '办公室', 'description': '桌在中心'})
    state = mcp_ok(client, 'write', {'action': 'save_asset_state', 'project_id': project['id'],
                                    'profile_id': profile['id'], 'description': '桌在中心'})
    ready = ok(client, 'POST', path, {**request, 'image_no': 'verified',
                                     'profile_id': profile['id'], 'state_id': state['id'],
                                     'asset_purpose': '核对样图', 'white_model_capture_id': capture['id']})
    job = ok(client, 'POST', f"/asset-requests/{ready['id']}/generate")

    class StubComfy:
        def request(self, method, path):
            assert method == 'GET' and path.startswith('/object_info/')
            node = path.rsplit('/', 1)[-1]
            assert node in ('MiniMaxH3ImageConditioning', 'SaveImage', 'LoadImage', 'ImageCrop')
            return {node: {}}

        def download(self, output, limit):
            return BytesIO(png_bytes())

    stub = StubComfy()
    names = iter(('incoming/first.png', 'incoming/second.png'))
    monkeypatch.setattr(stub, 'upload', lambda source, name: next(names), raising=False)
    monkeypatch.setattr(queue, 'remote', stub)
    monkeypatch.setattr(queue, 'submit', lambda job_id: None)
    with client.service.db.transaction() as db:
        data = _job_data(db.get(Entity, job['id']))
    assert data['white_model'][0]['source_chain'][1]['id'] == root['id']
    queue.prepare_image(data)
    with client.service.db.transaction() as db:
        prepared = _job_data(db.get(Entity, job['id']))
    assert prepared['graph']['4']['inputs']['prompt'] == request['gen_prompt']
    inputs = prepared['graph']['4']['inputs']
    assert (inputs['width'], inputs['height']) == (1088, 1920)
    crop_id = prepared['graph']['8']['inputs']['images'][0]
    assert prepared['graph'][crop_id] == {'class_type': 'ImageCrop', 'inputs': {
        'width': 1080, 'height': 1920, 'x': 4, 'y': 0, 'image': ['4', 0],
    }}
    assert [prepared['graph'][inputs[f'images.image_{index}'][0]]['inputs']['image']
            for index in (0, 1)] == ['incoming/first.png', 'incoming/second.png']
    queue.collect_image({**prepared, 'output_history': {'8': {'images': [
        {'filename': 'out.png', 'subfolder': '', 'type': 'output'}]}}})
    with client.service.db.transaction() as db:
        assert db.get(Entity, job['id']).status == 'completed'
        assert db.get(Entity, ready['id']).data['candidate_media_key']
    detail = mcp_ok(client, 'query', {'action': 'detail', 'resource': 'asset_profile',
                                      'project_id': project['id'], 'profile_id': profile['id']})
    assert detail['states'][0]['images'][0]['asset_id'] == ready['asset_id']

    for index in range(3):
        extra = ok(client, 'POST', f"/projects/{project['id']}/assets",
                   {'type': '场景', 'name': f'补充参照{index}', 'cat1': '场景图', 'desc': '全景依据'})
        assert upload(client, f"/assets/{extra['id']}/file", png_bytes()).status_code == 200
        images.append(extra['id'])
    panorama = ok(client, 'POST', path, {
        **request, 'image_no': 'panorama', 'cat1': '全景母版', 'shot': '', 'frame': None,
        'references': [{'asset_id': asset_id, 'purpose': '全景参照'} for asset_id in images],
        'white_model_capture_id': capture['id'],
    })
    panorama_job = ok(client, 'POST', f"/asset-requests/{panorama['id']}/generate")
    with client.service.db.transaction() as db:
        panorama_data = _job_data(db.get(Entity, panorama_job['id']))
    uploads = iter(f'incoming/source-{index}.png' for index in range(5))
    monkeypatch.setattr(stub, 'upload', lambda source, name: next(uploads))
    queue.prepare_image(panorama_data)
    with client.service.db.transaction() as db:
        graph = _job_data(db.get(Entity, panorama_job['id']))['graph']
    inputs = graph['4']['inputs']
    assert (inputs['width'], inputs['height']) == (4096, 2048)
    assert [graph[inputs[f'images.image_{index}'][0]]['inputs']['image']
            for index in range(5)] == [f'incoming/source-{index}.png' for index in range(5)]

    intermediate = ok(client, 'POST', path, {
        **request, 'image_no': 'intermediate', 'shot': '', 'frame': None,
        'gen_prompt': 'Keep the camera and placement of Picture 1.',
        'references': [request['references'][1]], 'white_model_capture_id': capture['id'],
    })
    intermediate_job = ok(client, 'POST', f"/asset-requests/{intermediate['id']}/generate")
    with client.service.db.transaction() as db:
        intermediate_data = _job_data(db.get(Entity, intermediate_job['id']))
    queue.collect_image({**intermediate_data, 'output_node': '8',
                         'output_history': {'8': {'images': [
                             {'filename': 'prepared.png', 'subfolder': '', 'type': 'output'}]}}})
    followup = ok(client, 'POST', path, {
        **request, 'image_no': 'followup',
        'references': [{'request_id': intermediate['id'], 'purpose': '上一轮成品'},
                       request['references'][0]],
    })
    followup_job = ok(client, 'POST', f"/asset-requests/{followup['id']}/generate")
    with client.service.db.transaction() as db:
        followup_data = _job_data(db.get(Entity, followup_job['id']))
    assert [item['asset_id'] for item in followup_data['references']] == [intermediate['asset_id'], images[1]]
    assert [item['asset_id'] for item in followup_data['source_references']] == [images[0]]
    assert followup_data['white_model'][0]['id'] == capture['id']

    delivery = {'action': 'publish_keyframe', 'segment_id': segment_id, 'shot': 'S01', 'frame': 1}
    incomplete = mcp_call(client, 'write', {**delivery, 'asset_id': intermediate['asset_id']})
    assert incomplete['error']['code'] == 'IMAGE_HANDOFF_REFERENCES_MISSING'
    queue.collect_image({**followup_data, 'output_node': '8',
                         'output_history': {'8': {'images': [
                             {'filename': 'final.png', 'subfolder': '', 'type': 'output'}]}}})
    final = mcp_ok(client, 'write', {**delivery, 'asset_id': followup['asset_id']})
    assert final['status'] == 'pending'
    assert [item['asset_id'] for item in final['source_references']] == [images[0]]

    mcp_ok(client, 'write', {'action': 'update_scene', 'scene_id': scene_id,
                             'image_route': '白模出成片'})
    assert mcp_ok(client, 'query', {'action': 'list', 'resource': 'scene', **scope})[0][
        'image_route'] == '白模出成片'
    mcp_ok(client, 'write', {'action': 'update_segment', 'segment_id': segment_id,
                             'shot_routes': [{'shot': 'S01', 'category': 'A',
                                              'skill': '白模出成片', 'reason': '场地已审核'}]})
    assert mcp_ok(client, 'query', {'action': 'list', 'resource': 'segment', **scope})[0][
        'shot_routes'][0]['consistency'] == '未给出'

    mcp_ok(client, 'write', {**model, 'model_version': 'main-v2'})
    assert mcp_call(client, 'write', {'action': 'regenerate_image', 'request_id': ready['id']})[
        'error']['code'] == 'WHITE_MODEL_CHECK_REQUIRED'


def test_kb_routes_are_exercised(client):
    """知识中心 P0 路由冒烟：目录、分类字段、资源、关系、状态、改写、搜索、批量、删除预览与迁移盘点。"""
    project = ok(client, 'POST', '/projects', {'name': '知识中心冒烟剧'})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'],
                 {'no': 1, 'title': '第01集'})
    pid = project['id']
    kb = ok(client, 'GET', '/projects/%s/kb' % pid)
    assert kb['kb']['name'] == '项目知识库'
    person = ok(client, 'POST', '/projects/%s/kb/categories' % pid,
                {'code': 'person', 'name': '人物'})
    place = ok(client, 'POST', '/projects/%s/kb/categories' % pid,
               {'code': 'place', 'name': '场地'})
    assert ok(client, 'PUT', '/projects/%s/kb/categories/%s' % (pid, person['id']),
              {'version': person['version'], 'name': '主要人物'})['name'] == '主要人物'
    cloth = ok(client, 'POST', '/projects/%s/kb/categories/%s/fields' % (pid, person['id']),
               {'code': 'clothes', 'name': '服装', 'type': 'text'})
    level = ok(client, 'POST', '/projects/%s/kb/categories/%s/fields' % (pid, person['id']),
               {'code': 'level', 'name': '等级', 'type': 'single',
                'options': [{'code': 'a', 'label': '甲'}], 'required': True})
    assert ok(client, 'PUT', '/projects/%s/kb/fields/%s' % (pid, level['id']),
              {'version': level['version'], 'name': '实力等级'})['name'] == '实力等级'
    buddy = ok(client, 'POST', '/projects/%s/kb/resources' % pid,
               {'category_id': person['id'], 'name': '阿珍',
                'values': {'clothes': '红外套', 'level': 'a'}})
    hall = ok(client, 'POST', '/projects/%s/kb/resources' % pid,
              {'category_id': place['id'], 'name': '大厅'})
    assert ok(client, 'GET', '/projects/%s/kb/resources' % pid,
              params={'keyword': '阿珍'})['total'] >= 1
    assert ok(client, 'POST', '/projects/%s/kb/search' % pid,
              {'keyword': '大厅'})['total'] >= 1
    assert ok(client, 'GET', '/projects/%s/kb/resources/%s' % (pid, buddy['id']))['name'] == '阿珍'
    assert ok(client, 'PUT', '/projects/%s/kb/resources/%s' % (pid, buddy['id']),
              {'version': buddy['version'], 'summary': '女主角'})['summary'] == '女主角'
    relation = ok(client, 'POST', '/projects/%s/kb/relations' % pid,
                  {'from_id': buddy['id'], 'to_id': hall['id'],
                   'label': '常驻', 'description': '阿珍住大厅'})
    assert ok(client, 'GET', '/projects/%s/kb/resources/%s/relations' % (pid, buddy['id']))
    assert ok(client, 'POST', '/projects/%s/kb/resources/%s/states' % (pid, buddy['id']),
              {'episode_id': episode['id'], 'values': {'clothes': '蓝外套'}})['changes'] == ['clothes']
    assert ok(client, 'GET', '/projects/%s/kb/resources/%s/state' % (pid, buddy['id']),
              params={'episode_id': episode['id'], 'point': 'end'})['values']['clothes']['value'] == '蓝外套'
    assert ok(client, 'POST', '/projects/%s/kb/resources/%s/rewrite-preview' % (pid, buddy['id']),
              {'episode_id': episode['id'], 'values': {'clothes': '绿外套'}})['fields'] == ['clothes']
    assert ok(client, 'POST', '/projects/%s/kb/resources/%s/rewrite-apply' % (pid, buddy['id']),
              {'episode_id': episode['id'], 'values': {'clothes': '绿外套'}})['fields'] == ['clothes']
    batched = ok(client, 'POST', '/projects/%s/kb/batch' % pid, {'operations': [
        {'op': 'save_category', 'temp_id': 'tmp:c', 'code': 'prop', 'name': '道具'},
        {'op': 'save_field', 'category_id': 'tmp:c', 'code': 'owner', 'name': '归属', 'type': 'text'},
        {'op': 'save_resource', 'category_id': 'tmp:c', 'name': '钥匙'}]})
    assert set(batched['ids']) == {'tmp:c'}
    assert ok(client, 'POST', '/projects/%s/kb/delete-preview' % pid,
              {'kind': 'resource', 'id': hall['id']})['relations'] >= 1
    assert ok(client, 'POST', '/projects/%s/kb/delete' % pid,
              {'kind': 'relation', 'id': relation['id']})['status'] == 'deleted'
    assert ok(client, 'GET', '/projects/%s/kb/migrate-preview' % pid)['totals']['profiles'] >= 0
    assert cloth['code'] == 'clothes' and level['code'] == 'level'


def test_director_run_routes_are_exercised(client):
    """导演重跑 5 条 MCP 路由冒烟：开工建轮、快照、领取、交稿分支、图片任务与事件流。"""
    from backend.drama.pipeline import load_pipeline
    project = ok(client, 'POST', '/projects', {'name': '导演路由冒烟'})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'],
                 {'no': 1, 'title': '第01集'})
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'scope': 'episode', 'episode_id': episode['id'],
        'type': 'script', 'title': '第01集剧本', 'draft': '第一场。\n第二场。'})
    definition = load_pipeline().export()
    director = definition['director']
    stage_ids = [director[key] for key in ('ideas', 'analysis', 'design', 'review')]
    stage_ids += [director['artistic'][key] for key in ('explore', 'text')]
    relevant = {step['id']: step for step in definition['steps'] if step['id'] in stage_ids}
    with client.service.db.transaction() as db:
        existing = {row.data.get('title') for row in client.service.db.list(db, 'drama_knowledge_item')}
        for step in relevant.values():
            for title in step['rules']:
                if title in existing:
                    continue
                existing.add(title)
                body = ('## 1 全局说明\n\n### 1.6 基础正确性\n查事实。\n### 2.1 场景\n核对剧本拍法。'
                        if step['role'] == '审核' else '# %s\n执行本项。' % title)
                client.service.db.add(db, 'drama_knowledge_item',
                                      {'kind': 'rule', 'title': title, 'body': body})

    def mcp_post(path, payload):
        full = '/api/drama-mcp' + path
        response = client.post(full, json=payload)
        match_route(client, full, 'POST')
        assert response.status_code == 200, (full, response.text)
        return response.json()

    run = mcp_post('/director-run/start', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'script_document_id': script['id'], 'conversation': 'cov-smoke', 'request_id': 'r1'})
    assert not run.get('isError'), run
    run_id = run['data']['run_id']
    same = mcp_post('/director-run/start', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'script_document_id': script['id'], 'conversation': 'cov-smoke', 'request_id': 'r1'})
    assert same['data']['run_id'] == run_id
    view = mcp_post('/director-run/%s/snapshot' % run_id, {'conversation': 'cov-smoke'})
    assert view['data']['run_id'] == run_id
    if view['data'].get('active'):
        task = view['data']['active'][0]
        packet = mcp_post('/director-run/%s/claim' % run_id,
                          {'conversation': 'cov-smoke', 'task_id': task['task_id']})
        assert not packet.get('isError'), packet
        claimed = packet['data']
        bad_agent = mcp_post('/director-run/%s/submit' % run_id,
                             {'conversation': 'cov-smoke', 'task_id': claimed['task_id'],
                              'agent': 'not-the-agent', 'result': {}})
        assert bad_agent.get('isError'), bad_agent
        bad_material = mcp_post('/director-run/%s/material' % run_id,
                                {'conversation': 'cov-smoke', 'task_id': claimed['task_id'],
                                 'agent': claimed['agent'], 'material_id': ''})
        assert bad_material.get('isError'), bad_material
        bad_evidence = mcp_post('/director-run/%s/evidence' % run_id,
                                {'conversation': 'cov-smoke', 'task_id': 'no-such-task'})
        assert bad_evidence.get('isError'), bad_evidence
        resumed = mcp_post('/director-run/%s/resume' % run_id, {'conversation': 'cov-smoke'})
        assert resumed['data']['run_id'] == run_id, resumed
        failed = mcp_post('/director-run/%s/fail' % run_id,
                          {'conversation': 'cov-smoke', 'task_id': claimed['task_id'],
                           'error': '冒烟暂停'})
        assert not failed.get('isError'), failed
    images = mcp_post('/director-image-jobs', {'conversation': 'cov-smoke'})
    assert 'data' in images or images.get('isError'), images
    events = mcp_post('/director-image-events', {'conversation': 'cov-smoke'})
    assert 'data' in events or events.get('isError'), events
    wrong_chat = mcp_post('/director-events/%s' % run_id, {'conversation': 'other-chat'})
    assert wrong_chat.get('isError'), wrong_chat
    # 恢复通知通道先做同步可见性校验：缺对话直接拒绝，不建立长连接。
    recovery_guard = client.post('/api/drama-mcp/director-recovery-events', json={})
    assert recovery_guard.json().get('isError'), recovery_guard.text
    match_route(client, '/api/drama-mcp/director-recovery-events', 'POST')


def test_every_drama_route_is_exercised(client):
    routes = [route for route in client.app.routes if route.path.startswith('/api/drama')]
    missing = [(sorted(route.methods)[0], route.path) for route in routes
               if not ({method for method in route.methods if method != 'HEAD'}
                       & {item[0] for item in COVERED if item[1] == route.path})
               and not any((method, route.path) in COVERED_ELSEWHERE
                           for method in route.methods if method != 'HEAD')]
    assert not missing, '未覆盖接口：%s' % missing


def test_episode_image_summary_route_reports_counts_and_plan_items(client):
    """按集生图汇总路由返回独立计数、规划项与无法定位项，结构可被调用方直接读。"""
    project, episode, scene, segment, prompt = base(client)
    data = ok(client, 'GET', '/episodes/%s/image-summary' % episode['id'])
    assert set(data) == {'project_id', 'episode_id', 'adopted', 'counts', 'count_note',
                         'plan_items', 'unmatched', 'waiting_items', 'reused_items'}
    assert set(data['counts']) == {'positions', 'planned', 'registered',
                                   'reuse_relations', 'reused', 'waiting', 'ready'}
    assert data['plan_items'] == [] and data['unmatched'] == []
    assert data['counts']['registered'] == 0
