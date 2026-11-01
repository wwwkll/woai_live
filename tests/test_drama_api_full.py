"""短剧 REST 与 MCP 接口全量冒烟：逐个调用并校验返回。

本文件按业务区块逐个调用 `/api/drama` 和 `/api/drama-mcp` 下的所有路由；
最后一个用例遍历应用路由，确认没有遗漏未调用的接口。
"""
from io import BytesIO

from starlette.routing import Match

from backend.database import Entity
from test_core import client  # noqa: F401  pytest 复用隔离客户端

COVERED = set()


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


def mcp_call(client, tool, payload):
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
    project, episode, _, _, _ = base(client)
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
    synced = ok(client, 'POST', '/documents/%s/save' % storyboard['id'],
                {'version': storyboard['version'], 'segment_snapshot': snapshot})
    assert synced['version_no'] == 1


def test_asset_request_full_states(client):
    project, _, _, segment, prompt = base(client)
    role = ok(client, 'POST', '/projects/%s/roles' % project['id'],
              {'name': '米小满', 'desc': '仓鼠精'})
    asset = ok(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '人物参考', 'name': '定妆', 'owner': role['name'], 'cat1': '角色定妆',
        'desc': '正面半身'})
    request = ok(client, 'POST', '/segments/%s/asset-requests' % segment['id'], {
        'slot': 'Picture 1', 'type': '人物参考', 'need': '缺图', 'desc': '正面半身',
        'prompt_ids': ['A']})
    assert ok(client, 'GET', '/segments/%s/asset-requests' % segment['id'])[0]['id'] == request['id']
    assert ok(client, 'GET', '/projects/%s/asset-requests' % project['id'])[0]['id'] == request['id']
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
        'slot': 'Picture 2', 'type': '人物参考', 'need': '取消', 'desc': '取消'})
    cancelled = ok(client, 'POST', '/asset-requests/%s/cancel' % cancel_target['id'])
    assert cancelled['status'] == 'ignored'
    assets = ok(client, 'GET', '/projects/%s/assets' % project['id'])
    assert any(item['references'] for item in assets)


def test_asset_apply_marks_rerun_for_generated_prompt(client):
    project, _, _, segment, prompt = base(client)
    role = ok(client, 'POST', '/projects/%s/roles' % project['id'],
              {'name': '米小满', 'desc': '仓鼠精'})
    asset = ok(client, 'POST', '/projects/%s/assets' % project['id'], {
        'type': '人物参考', 'name': '新定妆', 'owner': role['name'],
        'cat1': '角色定妆', 'desc': '正面'})
    request = ok(client, 'POST', '/segments/%s/asset-requests' % segment['id'], {
        'slot': 'Picture 1', 'type': '人物参考', 'need': '缺图', 'desc': '正面'})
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
    assert ok(client, 'GET', '/knowledge', params={'project_id': project['id']}) == []

    profile = ok(client, 'POST', '/workflow-profiles', {
        'name': 'MiniMax 一采二采', 'model': 'minimax_h3',
        'stages': [{'stage': 'pass1', 'name': '一采'}, {'stage': 'pass2', 'name': '二采'}]})
    assert ok(client, 'GET', '/workflow-profiles')[0]['id'] == profile['id']
    updated = ok(client, 'PUT', '/workflow-profiles/%s' % profile['id'], {
        'version': profile['version'], 'notes': '备注'})
    assert updated['notes'] == '备注'
    assert ok(client, 'DELETE', '/workflow-profiles/%s' % profile['id'])['status'] == 'deleted'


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
    assert ok(client, 'POST', '/queue/pause', {'paused': True})['paused'] is True
    assert ok(client, 'POST', '/queue/pause', {'paused': False})['paused'] is False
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
    selected = ok(client, 'POST', '/reference/tasks/%s/fetch-selected' % task['id'],
                  {'cookie': 'SESSDATA=test', 'bvids': ['BV1xx411c7mD']})
    assert selected['tasks'][0]['mode'] == 'single'
    direct = ok(client, 'POST', '/reference/fetch-selected',
                {'cookie': 'SESSDATA=test', 'bvids': ['BV1xx411c7mD']})
    assert direct['tasks'][0]['mode'] == 'single'
    retry = ok(client, 'POST', '/reference/tasks/%s/retry' % task['id'],
               {'cookie': 'SESSDATA=test', 'bvid': 'BV1xx411c7mD'})
    assert retry['retry']['target'] == 'BV1xx411c7mD'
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


def test_mcp_skill_query_write_and_isolation(client):
    skill_id = ensure_skill(client)
    assert mcp_ok(client, 'skill', {})['skills']
    token = mcp_ok(client, 'skill', {'skill_id': skill_id})['rules_token']
    project = mcp_ok(client, 'write', {'action': 'create_project', 'name': 'MCP接口剧'})
    episode = mcp_ok(client, 'write', {'action': 'create_episode',
                                      'project_id': project['id'], 'no': 1})
    segment = mcp_ok(client, 'write', {'action': 'create_segment',
                                       'episode_id': episode['id'], 'no': 1})
    prompt = mcp_ok(client, 'write', {'action': 'create_prompt', 'rules_token': token,
                                      'segment_id': segment['id'], 'pid': 'A',
                                      'prompt': '提示词'})
    assert prompt['pid'] == 'A'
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
    mcp_ok(client, 'write', {'action': 'bind_knowledge_item', 'project_id': project['id'],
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
    mcp_ok(client, 'write', {'action': 'unbind_knowledge_item', 'project_id': project['id'],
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


def test_reference_cookie_episode_and_regenerate(client, tmp_path, monkeypatch):
    from backend.drama import reference
    monkeypatch.setattr(reference, 'COOKIE_FILE', tmp_path / 'cookie.enc')
    monkeypatch.setattr(reference, 'COOKIE_KEY_FILE', tmp_path / 'cookie.key')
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


def test_every_drama_route_is_exercised(client):
    routes = [route for route in client.app.routes if route.path.startswith('/api/drama')]
    missing = [(sorted(route.methods)[0], route.path) for route in routes
               if not ({method for method in route.methods if method != 'HEAD'}
                       & {item[0] for item in COVERED if item[1] == route.path})]
    assert not missing, '未覆盖接口：%s' % missing
