"""审核双线、Skill 父子与组合迭代、采用清单与两轮矩阵的接入测试。"""
import pytest

from test_core import client  # noqa: F401
from test_drama_v12 import _review_model, _rule, ok
from backend.database import Entity


def failed(client, method, path, payload=None, params=None):
    response = client.request(method, '/api/drama' + path, json=payload, params=params)
    assert response.status_code >= 400, response.text
    return response.json()


def skill_call(client, payload):
    response = client.post('/api/drama-mcp/skill', json=payload)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['ok'], data
    return data['data']


def make_skill(client, **extra):
    payload = {'action': 'upload', 'name': '表演技能', 'body': '技能正文',
               'keywords': ['表演'], 'stage_scope': ['写剧本'], 'line': 'both'}
    payload.update(extra)
    return skill_call(client, payload)


def script_document(client, project, episode, draft='第一场。人物在城门口停下。'):
    return ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '第01集剧本', 'draft': draft})


def test_suggestion_line_uses_only_suggestion_rules(client):
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '规则线检查', 'type': '其他规则',
                   'timing': '交付前检查', 'tasks': ['最后检查'],
                   'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '规则线正文。'})
    _rule(client, {'kind': 'rule', 'title': '建议规则', 'type': '其他规则',
                   'line': 'suggestion', 'tasks': ['写剧本'], 'scope': ['通用'],
                   'body': '建议线正文。'})
    script = script_document(client, project, episode)
    suggestion = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id'], 'line': 'suggestion'})
    assert suggestion['line'] == 'suggestion'
    titles = [item['title'] for item in suggestion['required']
              if item['kind'] == 'rule']
    assert titles == ['建议规则']
    rule = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    titles = [item['title'] for item in rule['required'] if item['kind'] == 'rule']
    assert titles == ['规则线检查']
    error = failed(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写提示词', 'line': 'suggestion'})
    assert error['error']['code'] == 'INVALID_ARGUMENT'


class SuggestionReviewer:
    def __init__(self, items):
        self.items = items

    def review(self, package):
        return {'suggestions': self.items}


def test_suggestion_matrix_records_and_p0_blocks(client):
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '建议规则', 'type': '其他规则',
                   'line': 'suggestion', 'tasks': ['写剧本'], 'scope': ['通用'],
                   'body': '从表演与调度给出可选方向。'})
    script = script_document(client, project, episode)
    stage = client.app.state.stage_reviews
    stage.reviewer = SuggestionReviewer([{
        'observation': '转身前可以留半拍，让犹豫被看见',
        'severity': 'P0', 'range_type': 'beat', 'range_start': 'B1',
        'range_end': 'B2', 'range_label': '第一场 B1-B2',
        'options': [{'name': '方案一', 'change': '增加一次呼吸'}],
        'keep_boundary': '不改变台词', 'verification': '文本与成片都看停顿'}])
    submitted = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id'], 'line': 'suggestion'})
    stage.run(submitted['id'])
    detail = ok(client, 'GET', '/stage-reviews/%s' % submitted['id'])
    assert detail['line'] == 'suggestion'
    assert detail['suggestions'] and detail['suggestion_summary']['p0_pending'] == 1
    assert detail['status'] == 'failed'
    with client.service.db.transaction() as db:
        rows = client.app.state.suggestions.list(db, {'project_id': project['id'],
                                                      'stage': '写剧本'})
    assert len(rows) == 1 and rows[0]['code'].startswith('SUG-')
    assert rows[0]['protocol_version'] == 'suggestion-v1'
    assert rows[0]['target_id'] == script['id']


def test_skill_parent_group_iteration_and_catalog(client):
    root = make_skill(client, skill_id='skill-root', name='主技能')
    child = make_skill(client, skill_id='skill-child', name='子技能',
                       parent_skill_id='skill-root', body='子技能正文',
                       keywords=['子项'], stage_scope=['导演设计'])
    assert root['group_iteration'] == 1
    assert child['parent_skill_id'] == 'skill-root'
    assert child['group_iteration'] == 2
    catalog = skill_call(client, {'action': 'list'})
    ids = [item['skill_id'] for item in catalog['skills']]
    assert ids == ['skill-root', 'skill-child']
    assert catalog['roots'][0]['children'][0]['skill_id'] == 'skill-child'
    assert skill_call(client, {'action': 'list', 'stage': '导演设计'})['skills'][0][
        'skill_id'] == 'skill-child'
    assert skill_call(client, {'action': 'list', 'keywords': ['子项']})['skills'][0][
        'skill_id'] == 'skill-child'
    updated = skill_call(client, {'action': 'upload', 'skill_id': 'skill-child',
                                  'body': '子技能正文改'})
    assert updated['revision'] == 2
    assert updated['group_iteration'] == 3
    assert updated['name'] == '子技能'
    root_now = skill_call(client, {'action': 'detail', 'skill_id': 'skill-root'})
    assert root_now['group_iteration'] == 3
    versions = skill_call(client, {'action': 'versions', 'skill_id': 'skill-child'})
    assert versions['versions'] and versions['snapshots']
    assert versions['snapshots'][-1]['group_iteration'] == 3
    skill_call(client, {'action': 'upload', 'skill_id': 'skill-child',
                        'skill_status': 'disabled'})
    assert [item['skill_id'] for item in skill_call(
        client, {'action': 'list'})['skills']] == ['skill-root']
    assert len(skill_call(client, {'action': 'list', 'status': 'all'})['skills']) == 2
    error = client.post('/api/drama-mcp/skill', json={
        'action': 'upload', 'skill_id': 'skill-grand', 'name': '孙技能',
        'parent_skill_id': 'skill-child'}).json()
    assert error['isError'] is True
    assert error['error']['code'] == 'INVALID_ARGUMENT'


def test_used_skills_and_segment_skill_selection(client):
    project, episode = _review_model(client)
    make_skill(client, skill_id='skill-root', name='主技能', line='both')
    _rule(client, {'kind': 'rule', 'title': '建议规则', 'type': '其他规则',
                   'line': 'suggestion', 'tasks': ['写剧本'], 'scope': ['通用'],
                   'body': '【A段开始】\n检查A\n【A段结束】\n【B段开始】\n检查B\n【B段结束】',
                   'segments': [{'label': 'A', 'skill_ids': ['skill-root']}]})
    script = script_document(client, project, episode)
    with client.service.db.transaction() as db:
        row = db.get(Entity, script['id'])
        client.service.db.change(row, {**row.data, 'used_skills': [{
            'skill_id': 'skill-root', 'group_iteration': 2, 'revision': 1,
            'range': '第一场', 'purpose': '视线衔接'}]}, row.status)
    package = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id'], 'line': 'suggestion'})
    assert package['used_skills'][0]['skill_id'] == 'skill-root'
    used = [item for item in package['required']
            if item.get('kind') == 'skill' and item.get('usage') == 'used']
    assert used and used[0]['skill_id'] == 'skill-root'
    rule = next(item for item in package['required']
                if item.get('kind') == 'rule' and item['title'] == '建议规则')
    assert rule['segment_skill_ids'] == {'A': ['skill-root']}
    from backend.drama.stage_review import call_plan
    plan = call_plan([rule], [used[0]], 'suggestion')
    assert [item['skill_id'] for item in plan[0]['skills']] == ['skill-root']
    assert plan[1]['skills'] == []


def test_capacity_trim_keeps_used_skill(client):
    stage = client.app.state.stage_reviews
    limit = client.service.config['drama']['review_package_bytes']
    client.service.config['drama']['review_package_bytes'] = 500
    try:
        package = {'required': [
            {'kind': 'rule', 'title': '必读', 'content': 'x' * 20},
            {'kind': 'skill', 'title': '采用', 'skill_id': 'used', 'usage': 'used',
             'content': 'x' * 250},
            {'kind': 'skill', 'title': '参考', 'skill_id': 'ref',
             'usage': 'reference', 'content': 'x' * 250}]}
        trimmed = stage._trim_reference_skills(package)
    finally:
        client.service.config['drama']['review_package_bytes'] = limit
    assert trimmed and trimmed[0]['skill_id'] == 'ref'
    ids = [item.get('skill_id') for item in package['required']]
    assert 'used' in ids and 'ref' not in ids
    # 上下文不足时同样先裁参考 Skill，采用项保留。
    package = {'required': [
        {'kind': 'skill', 'title': '采用', 'skill_id': 'used', 'usage': 'used',
         'content': 'x' * 20},
        {'kind': 'skill', 'title': '参考', 'skill_id': 'ref',
         'usage': 'reference', 'content': 'x' * 2000}]}
    result = stage.measure(None, package, {'params': {'context_tokens': 1200,
                                                      'max_output_tokens': 100}})
    assert result['bytes'] > 0
    assert [item.get('skill_id') for item in package['required']] == ['used']
    assert package['trimmed_skills'][0]['skill_id'] == 'ref'


def test_suggestion_regression_confirms_after_response(client):
    from backend.drama.stage_review import parse_suggestion_regression_output
    project, episode = _review_model(client)
    with client.service.db.transaction() as db:
        created = client.app.state.suggestions.create(db, {
            'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写剧本', 'severity': 'P2',
            'observation': '可以留半拍'})
        client.app.state.suggestions.respond(db, created['code'], 'adopt', '可试')
        opened = client.app.state.suggestions.list(db, {
            'project_id': project['id'], 'stage': '写剧本',
            'status': list(client.app.state.suggestions.PENDING_STATUSES)})
    parsed = parse_suggestion_regression_output(
        '{"suggestions": [], "rulings": [{"code": "%s", "result": "confirmed", '
        '"note": "已加停顿"}]}' % created['code'])
    assert parsed['ok'] and parsed['rulings'][0]['result'] == 'confirmed'
    stage = client.app.state.stage_reviews
    original = stage._call_once
    try:
        stage._call_once = lambda *args, **kwargs: {
            'content': '{"suggestions": [], "rulings": [{"code": "%s", '
                       '"result": "confirmed", "note": "已加停顿"}]}' % created['code'],
            'usage': {}}
        result = stage._run_suggestion_regression(
            {'stage': '写剧本', 'project': {'id': project['id']},
             'episode': {'id': episode['id']}, 'required': []},
            opened, {}, {}, 'session', 'review', 2)
    finally:
        stage._call_once = original
    assert result['status'] == 'done' and result['rulings']
    with client.service.db.transaction() as db:
        detail = client.app.state.suggestions.detail(db, created['code'])
    assert detail['status'] == '已确认'


def test_record_issues_handles_rule_entities(client):
    project, episode = _review_model(client)
    rule = _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                          'timing': '交付前检查', 'tasks': ['最后检查'],
                          'review_stages': ['写剧本'], 'scope': ['通用'],
                          'body': '核对来源范围与人物因果。'})
    stage = client.app.state.stage_reviews
    data = {'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写剧本', 'bypass': '',
            'issues': [{'call_id': 'call-1', 'segment': '第一场',
                        'location': '动作', 'severity': 'P2',
                        'type': '文本与可读性', 'problem': '动作不够具体',
                        'fix': '补可见动作'}]}
    calls = [{'call_id': 'call-1', 'segment_index': 1, 'matrix_ids': [rule['id']]}]
    with client.service.db.transaction() as db:
        stage._record_issues(db, 'review-acceptance', data, calls, 1, 'failed')
        rows = client.app.state.issues.list(db, {'project_id': project['id']})
        detail = client.app.state.issues.detail(db, rows[0]['code'])
    assert rows and detail['events'][0]['source_key'] == '写剧本检查#1'


def test_two_round_limits_and_regression_gate(client):
    from backend.drama.stage_review import (MATRIX_LIMIT, round_limits, work_key,
                                            StageReviewService)
    assert MATRIX_LIMIT == 2
    assert round_limits(1)['P1'] == 0 and round_limits(2)['P1'] == 1
    assert work_key('p', 'e', '写剧本', 'd', 'rule') != work_key(
        'p', 'e', '写剧本', 'd', 'suggestion')
    stage = client.app.state.stage_reviews
    original_open = stage._open_issues
    original_regression = stage._run_regression
    try:
        stage._open_issues = lambda package: [{'code': 'ISS-000001', 'severity': 'P1',
                                               'problem': '未修', 'location': '场一'}]
        stage._run_regression = lambda *args, **kwargs: {'status': 'done', 'rulings': []}
        result = stage._run_calls({}, [], [], {}, {}, matrix_count=1, line='rule')
        assert result['regression_only'] is True
        assert result['matrix_ran'] is False and result['released'] is False
        stage._open_issues = lambda package: []
        result = stage._run_calls({}, [], [], {}, {}, matrix_count=2, line='rule')
        assert result['regression_only'] is True and result['released'] is True
    finally:
        stage._open_issues = original_open
        stage._run_regression = original_regression
