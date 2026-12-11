"""短剧“最后检查”：平台审核、次数限制、跳过和异步查询。"""
import json
import threading
from pathlib import Path

from test_core import client  # noqa: F401

from backend.database import Entity
from backend.drama.mcp_stdio import TOOLS
from backend.drama.review import (ReviewBypass,
                                  build_review_messages, parse_review_output,
                                  parse_review_output_tolerant, review_passed,
                                  review_rules, snapshot_hash)

def call(client, method, path, payload=None):
    return client.request(method, '/api/drama' + path, json=payload)


def test_tolerant_parse_keeps_complete_items_when_truncated():
    text = ('{"issues": ['
            '{"segment": "S1", "location": "a", "severity": "P1", "problem": "甲", "fix": "改甲"},'
            '{"segment": "S2", "location": "b", "severity": "P1", "problem": "乙"')
    parsed = parse_review_output_tolerant(text)
    assert [item['problem'] for item in parsed['issues']] == ['甲']
    assert parsed['level'] == 3


def test_tolerant_parse_skips_invalid_items_without_dropping_batch():
    text = ('{"issues": [{"problem": "缺等级"},'
            '{"severity": "P9", "problem": "等级非法"},'
            '{"severity": "p2", "problem": "正常", "location": "x"}]}')
    parsed = parse_review_output_tolerant(text)
    assert len(parsed['issues']) == 1
    assert parsed['issues'][0]['severity'] == 'P2'
    assert parsed['skipped'] == 2


def test_tolerant_parse_reports_empty_output():
    parsed = parse_review_output_tolerant('')
    assert parsed['issues'] == []
    assert parsed['level'] == 0
    assert parsed['error'] == '审核输出为空'


def test_tolerant_parse_accepts_empty_issue_list_as_pass():
    parsed = parse_review_output_tolerant('{"issues": []}')
    assert parsed['issues'] == []
    assert parsed['level'] == 1
    assert parsed['error'] == ''


def test_tolerant_parse_falls_back_to_field_extraction():
    text = ('前置说明\n{"segment": "S1", "location": "a", "severity": "P1", '
            '"problem": "甲", "fix": "改甲"}\n中间说明\n'
            '{"segment": "S2", "location": "b", "severity": "P2", "problem": "乙"}')
    parsed = parse_review_output_tolerant(text)
    assert len(parsed['issues']) == 2
    assert parsed['level'] == 3


def ok(client, method, path, payload=None):
    response = call(client, method, path, payload)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['ok'], data
    return data['data']


def mcp(client, payload):
    response = client.post('/api/drama-mcp/write', json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def query(client, payload):
    response = client.post('/api/drama-mcp/query', json=payload)
    assert response.status_code == 200, response.text
    return response.json()


class FakeQueue:
    def __init__(self):
        self.jobs = []

    def enqueue(self, segment_id, payload):
        job = {'id': 'job-%d' % (len(self.jobs) + 1), 'segment_id': segment_id, **payload}
        self.jobs.append(job)
        return job


def setup(client, with_rule=True):
    project = ok(client, 'POST', '/projects', {'name': '最后检查剧'})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'], {'no': 1})
    segment = ok(client, 'POST', '/episodes/%s/segments' % episode['id'],
                 {'no': 1, 'duration': 5, 'intro': 'S01'})
    prompt = ok(client, 'POST', '/segments/%s/prompts' % segment['id'],
                {'pid': 'A', 'prompt': '第一版提示词'})
    if with_rule:
        ok(client, 'POST', '/knowledge', {
            'kind': 'rule', 'type': '其他规则', 'title': '最后检查规则',
            'body': '检查人物、动作和台词是否一致。', 'scope': [project['id']],
            'tasks': ['最后检查'], 'timing': '交付前检查', 'read': 'full', 'priority': 1})
    review = client.app.state.prompt_review
    review.generation = FakeQueue()
    return project, episode, segment, prompt, review


def edit_prompt(client, prompt_id, text):
    current = ok(client, 'GET', '/prompts/%s' % prompt_id)
    return ok(client, 'PUT', '/prompts/%s' % prompt_id, {
        'version': current['version'], 'revision': current['revision'], 'prompt': text})


def issue(severity, problem='问题'):
    return {'segment': '第3段', 'location': 'detailed_description', 'severity': severity,
            'problem': problem, 'fix': '按规则修改'}


def test_review_message_only_returns_issues():
    system, _ = build_review_messages({'rules': []})
    assert '"issues"' in system
    assert 'P0' in system and 'P1' in system and 'P2' in system
    assert 'passed' not in system


def test_review_output_levels():
    """模型只给问题项；任一条 P0 或 P1 都不通过，P2 达到 3 条也不通过，少于 3 条 P2 或无问题通过。"""
    empty = parse_review_output('{"issues": []}')
    assert review_passed(empty['issues'])
    assert review_passed(parse_review_output(
        '```json\n{"issues": [%s]}\n```' % json.dumps(issue('P2')))['issues'])
    assert review_passed([issue('P2'), issue('P2')])
    assert not review_passed([issue('P2'), issue('P2'), issue('P2')])
    assert not review_passed([issue('P1')])
    assert not review_passed([issue('P1'), issue('P2')])
    assert not review_passed([issue('P0')])
    assert not review_passed([issue('P1'), issue('P1')])
    assert parse_review_output('{"issues": []}')['issues'] == []
    parsed = parse_review_output('{"issues": [%s]}' % json.dumps(issue('P1')))
    assert parsed['issues'][0]['severity'] == 'P1'
    assert parsed['issues'][0]['fix'] == '按规则修改'
    assert '第3段' in parsed['reasons'][0]


def test_review_output_invalid_level_bypasses():
    try:
        parse_review_output('{"issues": [{"severity": "P9", "problem": "问题"}]}')
    except ReviewBypass as exc:
        assert exc.code == 'invalid_output'
    else:
        raise AssertionError('无效等级应被拒绝')


def test_submit_generation_rejects_mismatched_segment(client):
    """提示词和分镜段同时传但不一致时明确拒绝，不猜测意图。"""
    _, _, _, prompt, review = setup(client, with_rule=False)
    result = mcp(client, {'action': 'submit_generation', 'wait': False,
                          'prompt_id': prompt['id'], 'segment_id': 'another-segment'})
    assert result['isError'] and result['error']['code'] == 'INVALID_ARGUMENT'
    assert review.generation.jobs == []


def test_mcp_has_review_query_and_no_batch_generation():
    write = next(item for item in TOOLS if item['name'] == 'write_drama')
    actions = write['inputSchema']['properties']['action']['enum']
    assert 'batch_generation' not in actions
    query_tool = next(item for item in TOOLS if item['name'] == 'query_drama')
    resources = query_tool['inputSchema']['properties']['resource']['enum']
    assert 'prompt_review' in resources


def test_mcp_review_only_action_in_schema():
    write = next(item for item in TOOLS if item['name'] == 'write_drama')
    actions = write['inputSchema']['properties']['action']['enum']
    assert 'submit_prompt_review' in actions
    assert 'submit_prompt_reviews' in actions and 'submit_generations' in actions
    assert 'batch_generation' not in actions


def test_issue_ids_are_stable_per_prompt_and_problem():
    from backend.drama.review import issue_id, stamp_issue_ids
    first = {'segment': '第3段', 'location': 'summary', 'problem': '时长不同数', 'fix': '改'}
    second = dict(first, problem='另一处矛盾')
    assert issue_id('p1', first) == issue_id('p1', first)
    assert issue_id('p1', first) != issue_id('p2', first)
    assert issue_id('p1', first) != issue_id('p1', second)
    stamped = stamp_issue_ids('p1', [first, second])
    assert stamped[0]['issue_id'].startswith('iss-')
    assert stamped[0]['issue_id'] != stamped[1]['issue_id']


def test_precheck_blocks_duration_and_missing_beat():
    from backend.drama.precheck import check_prompt
    snapshot = {
        'segment': {'duration': 8},
        'prompt': {'prompt': 'summary:\n[reference generation] 9 seconds, landscape 16:9. B7'},
        'upstream_documents': [{'type': 'director_design', 'content': 'B1｜拍一\nB3｜拍三'}],
    }
    issues = check_prompt(snapshot)
    assert [item['location'] for item in issues] == [
        'summary / 段长', 'detailed_description / 节拍引用']
    ok_snapshot = {
        'segment': {'duration': 8},
        'prompt': {'prompt': '[reference generation] 8 seconds, landscape 16:9. B3'},
        'upstream_documents': [{'type': 'director_design', 'content': 'B3｜拍三'}],
    }
    assert check_prompt(ok_snapshot) == []


def test_review_rules_only_use_rule_line(client):
    project = ok(client, 'POST', '/projects', {'name': '审核线筛选剧'})
    common = {
        'kind': 'rule', 'type': '其他规则', 'body': '检查内容',
        'scope': [project['id']], 'tasks': ['最后检查'], 'timing': '交付前检查',
        'read': 'full', 'review_stages': ['写提示词'], 'priority': 1,
    }
    ok(client, 'POST', '/knowledge', {**common, 'title': '规则线检查', 'line': 'rule'})
    ok(client, 'POST', '/knowledge',
       {**common, 'title': '建议线检查', 'line': 'suggestion'})
    with client.service.db.transaction() as db:
        rows = review_rules(db, client.service.db, project['id'])
    assert [row.data['title'] for row in rows] == ['规则线检查']
