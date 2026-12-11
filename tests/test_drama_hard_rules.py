"""开工下发的阶段硬规则：分镜段时长上限与画面分辨率。"""
from test_core import client  # noqa: F401  pytest 复用隔离客户端
from test_drama_mcp import upload_text
from test_drama_v12 import _review_model, release_physical_world


def _final_check_rule(client, title, stage):
    response = client.post('/api/drama/knowledge', json={
        'kind': 'rule', 'type': '其他规则', 'title': title, 'body': title + '正文',
        'line': 'rule', 'timing': '创作前必读', 'tasks': ['最后检查'],
        'review_stages': [stage], 'scope': ['通用'], 'scope_mode': 'general',
        'categories': []})
    assert response.status_code == 200, response.text
    return response.json()['data']


def mcp(client, tool, payload):
    response = client.post('/api/drama-mcp/' + tool, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def ok(client, tool, payload):
    data = mcp(client, tool, payload)
    assert not data.get('isError'), data
    return data['data']


def _project(client, **extra):
    payload = {'action': 'create_project', 'name': '硬规则项目', **extra}
    return ok(client, 'write', payload)


def _episode(client, project_id):
    return ok(client, 'write', {'action': 'create_episode', 'project_id': project_id,
                                'no': 1, 'title': '第01集'})


def _prepare(client, project_id, episode_id, stage):
    return ok(client, 'query', {'action': 'prepare', 'project_id': project_id,
                                'episode_id': episode_id, 'stage': stage})


def test_project_write_returns_aspect_and_resolution(client):
    project = _project(client)
    assert project['format'] == '横屏'
    assert project['aspect'] == '16:9'
    assert project['resolution'] == {'width': 1920, 'height': 1080}
    portrait = _project(client, format='竖屏', name='竖屏项目')
    assert portrait['aspect'] == '9:16'
    assert portrait['resolution'] == {'width': 1080, 'height': 1920}


def test_storyboard_stage_receives_hard_rules(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    release_physical_world(client, project, episode)
    prepared = _prepare(client, project['id'], episode['id'], '转分镜')
    rules = {item['key']: item for item in prepared['hard_rules']['rules']}
    assert rules['segment_max_seconds']['value'] == 10
    assert rules['segment_max_seconds']['unit'] == '秒'
    assert rules['resolution']['value'] == '16:9'
    assert rules['resolution']['width'] == 1920 and rules['resolution']['height'] == 1080
    assert '最长 10 秒' in prepared['hard_rules']['text']
    assert '1920×1080' in prepared['hard_rules']['text']
    assert '最长 10 秒' in prepared['next_action']
    upload = next(item for item in prepared['workflow'] if item.get('action') == 'upload_document')
    assert '最长 10 秒' in upload['note']


def test_prompt_stage_receives_hard_rules(client):
    project = _project(client, format='竖屏')
    episode = _episode(client, project['id'])
    segment = ok(client, 'write', {'action': 'create_segment',
                                   'episode_id': episode['id'], 'duration': 5})
    prepared = _prepare(client, project['id'], episode['id'], '写提示词')
    rules = {item['key']: item for item in prepared['hard_rules']['rules']}
    assert rules['segment_max_seconds']['value'] == 10
    assert rules['resolution']['value'] == '9:16'
    assert rules['resolution']['width'] == 1080
    step4 = next(item for item in prepared['workflow'] if item['step'] == 4)
    assert '最长 10 秒' in step4['note']
    assert '1080×1920' in step4['note']
    assert segment['duration'] == 5


def test_script_stages_have_no_parameter_hard_rules(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    for stage in ('写剧本', '导演设计'):
        prepared = _prepare(client, project['id'], episode['id'], stage)
        assert prepared['hard_rules']['rules'] == []
        assert '没有额外的硬性参数限制' in prepared['hard_rules']['text']


def test_segment_duration_cap_is_enforced_with_reason(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    error = mcp(client, 'write', {'action': 'create_segment', 'episode_id': episode['id'],
                                  'duration': 11})['error']
    assert error['code'] == 'INVALID_ARGUMENT'
    assert '最长 10 秒' in error['message']
    assert ok(client, 'write', {'action': 'create_segment', 'episode_id': episode['id'],
                                'duration': 10})['duration'] == 10


def test_segment_reads_carry_the_duration_cap(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    segment = ok(client, 'write', {'action': 'create_segment',
                                   'episode_id': episode['id'], 'duration': 5})
    listed = ok(client, 'query', {'action': 'list', 'resource': 'segment',
                                  'episode_id': episode['id']})
    assert listed[0]['max_seconds'] == 10
    assert listed[0]['min_seconds'] == 1
    detail = ok(client, 'query', {'action': 'detail', 'resource': 'segment',
                                  'segment_id': segment['id']})
    assert detail['max_seconds'] == 10
    assert detail['min_seconds'] == 1
    assert segment['duration'] == 5


def test_review_package_carries_hard_rules_for_prompt_stage(client):
    project = _project(client, format='竖屏')
    episode = _episode(client, project['id'])
    _review_model(client)
    _final_check_rule(client, '提示词检查', '写提示词')
    segment = ok(client, 'write', {'action': 'create_segment',
                                   'episode_id': episode['id'], 'duration': 5})
    prompt = ok(client, 'write', {'action': 'create_prompt',
                                  'segment_id': segment['id'], 'pid': 'A'})
    upload_result = upload_text(client, 'A woman walks.', prompt_id=prompt['id'],
                               expected_version=prompt['version'],
                               expected_revision=prompt['revision'])
    assert upload_result['resource'] == 'prompt'
    response = client.post('/api/drama/stage-reviews/prepare', json={
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写提示词', 'prompt_id': prompt['id']})
    assert response.status_code == 200, response.text
    data = response.json()['data']
    assert data['triggered'] is True, data
    rules = {item['key']: item for item in data['project'].get('hard_rules') or []}
    assert rules['segment_max_seconds']['value'] == 10
    assert rules['resolution']['value'] == '9:16'
    assert rules['resolution']['width'] == 1080 and rules['resolution']['height'] == 1920


def test_review_package_omits_hard_rules_for_script_stage(client):
    project = _project(client)
    episode = _episode(client, project['id'])
    _review_model(client)
    _final_check_rule(client, '剧本检查', '写剧本')
    document = ok(client, 'write', {'action': 'create_document', 'project_id': project['id'],
                                    'episode_id': episode['id'], 'type': 'script',
                                    'title': '第01集剧本'})
    upload_text(client, '第一场。', document_id=document['id'],
                expected_version=document['version'],
                expected_revision=document['revision'])
    prepared_review = client.post('/api/drama/stage-reviews/prepare', json={
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': document['id']})
    assert prepared_review.status_code == 200, prepared_review.text
    assert 'hard_rules' not in prepared_review.json()['data']['project']
