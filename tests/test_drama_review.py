"""短剧“最后检查”：平台审核、次数限制、跳过和异步查询。"""
import json
import threading
from pathlib import Path

from test_core import client  # noqa: F401

from backend.database import Entity
from backend.drama.mcp_stdio import TOOLS
from backend.drama.review import (PlatformReviewer, PromptReviewService, ReviewBypass,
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


class FakeReviewer:
    def __init__(self, results=None):
        self.results = list(results or [])
        self.calls = []

    def review(self, snapshot):
        self.calls.append(snapshot)
        if self.results:
            return self.results.pop(0)
        return {'passed': True, 'reasons': [], 'issues': [], 'bypass': 'simulation'}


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


def test_review_input_includes_skill_full_content(client):
    """审核输入只包含提示词采用清单声明的技能，并带主文件和全部子文件。"""
    project, _, _, prompt, review = setup(client)
    ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'type': 'skill', 'skill_id': 'demo-skill',
        'title': '演示技能', 'body': '技能主文件正文', 'scope': [project['id']],
        'files': [{'name': 'references/notes.md', 'content': '子文件正文'}],
        'read': 'full', 'priority': 1})
    ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'type': 'skill', 'skill_id': 'unused-skill',
        'title': '未采用技能', 'body': '未采用正文', 'scope': [project['id']],
        'read': 'full', 'priority': 1})
    with client.service.db.transaction() as db:
        row = db.get(Entity, prompt['id'])
        client.service.db.change(row, {**row.data, 'used_skills': [{
            'skill_id': 'demo-skill', 'revision': 1}]}, row.status)
    reviewer = FakeReviewer([{'issues': []}])
    review.reviewer = reviewer
    mcp(client, {'action': 'submit_generation', 'wait': False, 'segment_id': prompt['parent'],
                 'prompt_id': prompt['id']})
    review.process_one()
    snapshot = reviewer.calls[0]
    assert len(snapshot['skills']) == 1
    assert snapshot['skills'][0]['skill_id'] == 'demo-skill'
    files = snapshot['skills'][0]['files']
    assert [item['name'] for item in files] == ['SKILL.md', 'references/notes.md']
    assert files[0]['content'] == '技能主文件正文'
    system, user = build_review_messages(snapshot)
    assert '技能资料' in system
    assert '技能主文件正文' in system and '子文件正文' in system
    assert '未采用正文' not in system
    assert '技能主文件正文' not in user


def test_review_fail_twice_then_skip(client):
    _, _, _, prompt, review = setup(client)
    reviewer = FakeReviewer([
        {'issues': [issue('P0', '第一条不通过')]},
        {'issues': [issue('P0', '第二条不通过')]},
    ])
    review.reviewer = reviewer

    first = mcp(client, {'action': 'submit_generation', 'wait': False, 'segment_id': prompt['parent'],
                         'prompt_id': prompt['id']})
    assert first['data']['status'] == 'queued'
    assert first['data']['review_id']
    review.process_one()
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': prompt['id']})['data']
    assert detail['review']['status'] == 'failed'
    assert detail['review']['count'] == 1
    assert detail['review']['reason'] == '第3段 detailed_description：第一条不通过'
    assert review.generation.jobs == []

    cached = mcp(client, {'action': 'submit_generation', 'wait': False, 'segment_id': prompt['parent'],
                          'prompt_id': prompt['id']})
    assert cached['data']['status'] == 'failed'
    assert len(reviewer.calls) == 1

    edit_prompt(client, prompt['id'], '第二版提示词')
    second = mcp(client, {'action': 'submit_generation', 'wait': False, 'segment_id': prompt['parent'],
                          'prompt_id': prompt['id']})
    assert second['data']['status'] == 'queued'
    review.process_one()
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': prompt['id']})['data']
    assert detail['review']['status'] == 'failed'
    assert detail['review']['count'] == 2
    assert len(reviewer.calls) == 2

    edit_prompt(client, prompt['id'], '第三版提示词')
    third = mcp(client, {'action': 'submit_generation', 'wait': False, 'segment_id': prompt['parent'],
                         'prompt_id': prompt['id']})
    assert third['data']['status'] == 'queued'
    assert third['data']['review']['review_status'] == 'skipped'
    assert len(review.generation.jobs) == 1
    assert len(reviewer.calls) == 2
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': prompt['id']})['data']
    assert detail['review']['status'] == 'skipped'
    assert detail['review']['count'] == 2


def test_submit_generation_locates_segment_from_prompt(client):
    """只传提示词也能提交，分镜段由提示词归属自动定位。"""
    _, _, segment, prompt, review = setup(client, with_rule=False)
    result = mcp(client, {'action': 'submit_generation', 'wait': False,
                          'prompt_id': prompt['id']})
    assert result['data']['status'] == 'queued'
    assert review.generation.jobs[0]['segment_id'] == segment['id']


def test_submit_generation_rejects_mismatched_segment(client):
    """提示词和分镜段同时传但不一致时明确拒绝，不猜测意图。"""
    _, _, _, prompt, review = setup(client, with_rule=False)
    result = mcp(client, {'action': 'submit_generation', 'wait': False,
                          'prompt_id': prompt['id'], 'segment_id': 'another-segment'})
    assert result['isError'] and result['error']['code'] == 'INVALID_ARGUMENT'
    assert review.generation.jobs == []


def test_review_pass_and_unconfigured_bypass(client):
    _, _, _, prompt, review = setup(client)
    review.reviewer = FakeReviewer([{'reasons': [], 'issues': []}])
    result = mcp(client, {'action': 'submit_generation', 'wait': False, 'segment_id': prompt['parent'],
                          'prompt_id': prompt['id']})
    assert result['data']['status'] == 'queued'
    review.process_one()
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': prompt['id']})['data']
    assert detail['review']['status'] == 'passed'
    assert detail['review']['count'] == 1
    assert len(review.generation.jobs) == 1

    _, _, _, empty_prompt, review2 = setup(client, with_rule=False)
    review2.reviewer = FakeReviewer()
    result = mcp(client, {'action': 'submit_generation', 'wait': False, 'segment_id': empty_prompt['parent'],
                          'prompt_id': empty_prompt['id']})
    assert result['data']['status'] == 'queued'
    assert result['data']['review']['bypassed'] == 'unconfigured'
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': empty_prompt['id']})['data']
    assert detail['review']['status'] == 'passed'
    assert detail['review']['bypassed'] == 'unconfigured'
    assert detail['review']['count'] == 0


def test_review_single_p1_fails_and_logs_issue(client):
    """任一条 P1 也不放行；问题项、模型输出和提示词快照写入本地留档。"""
    _, _, _, prompt, review = setup(client)
    review.reviewer = FakeReviewer([{'issues': [issue('P1', '轻微问题')],
                                     'raw': '{"issues": [{"severity": "P1"}]}'}])
    mcp(client, {'action': 'submit_generation', 'wait': False, 'segment_id': prompt['parent'],
                 'prompt_id': prompt['id']})
    review.process_one()
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': prompt['id']})['data']
    assert detail['review']['status'] == 'failed'
    assert detail['review']['count'] == 1
    assert detail['review']['issues'][0]['severity'] == 'P1'
    assert review.generation.jobs == []

    files = list(review.issue_log.root.glob('*.jsonl'))
    assert len(files) == 1
    entry = json.loads(files[0].read_text('utf-8').strip())
    assert entry['review_id'] == detail['review']['review_id']
    assert entry['issues'][0]['severity'] == 'P1'
    assert entry['prompt_snapshot']['prompt']['prompt'] == '第一版提示词'
    assert entry['prompt_snapshot']['segment']['no'] == 1
    assert entry['model_output']['raw'] == '{"issues": [{"severity": "P1"}]}'
    assert entry['model_output']['raw_chars'] == len(entry['model_output']['raw'])


def test_review_p2_only_passes_without_issue_log(client):
    """只有 P2 时仍放行，且不写问题留档。"""
    _, _, _, prompt, review = setup(client)
    review.reviewer = FakeReviewer([{'issues': [issue('P2', '可选优化')]}])
    mcp(client, {'action': 'submit_generation', 'wait': False, 'segment_id': prompt['parent'],
                 'prompt_id': prompt['id']})
    review.process_one()
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': prompt['id']})['data']
    assert detail['review']['status'] == 'passed'
    assert len(review.generation.jobs) == 1
    assert not list(review.issue_log.root.glob('*.jsonl'))


def test_review_issue_log_cleanup(tmp_path):
    """问题留档按日期文件保存，超过 15 天自动清理。"""
    from datetime import datetime, timedelta
    from backend.drama.review import ReviewIssueLog

    old = tmp_path / ((datetime.now() - timedelta(days=16)).strftime('%Y-%m-%d') + '.jsonl')
    old.write_text('{}\n', encoding='utf-8')
    recent = tmp_path / (datetime.now().strftime('%Y-%m-%d') + '.jsonl')
    recent.write_text('{}\n', encoding='utf-8')
    ReviewIssueLog(tmp_path, retention_days=15)
    assert not old.exists()
    assert recent.exists()


class RetryReviewer:
    def __init__(self, succeed=True):
        self.calls = 0
        self.succeed = succeed
        self.modes = []
        self.last_raw = None

    def review(self, snapshot):
        return self._run(snapshot, 'thinking')

    def retry(self, snapshot):
        return self._run(snapshot, 'plain')

    def _run(self, snapshot, mode):
        self.calls += 1
        self.modes.append(mode)
        self.last_raw = {'content': '不是JSON-' + str(self.calls),
                         'reasoning': '思考内容', 'finish_reason': 'stop',
                         'thinking': mode == 'thinking'}
        if mode == 'thinking' or not self.succeed:
            raise ReviewBypass('invalid_output', '审核输出无法解析，按通过处理')
        return {'issues': []}


def test_review_invalid_output_retries_once_then_passes(client):
    _, _, _, prompt, review = setup(client)
    reviewer = RetryReviewer(succeed=True)
    review.reviewer = reviewer
    mcp(client, {'action': 'submit_generation', 'wait': False, 'segment_id': prompt['parent'],
                 'prompt_id': prompt['id']})
    review.process_one()
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': prompt['id']})['data']
    assert detail['review']['status'] == 'passed'
    assert detail['review']['count'] == 1
    assert reviewer.calls == 2
    assert reviewer.modes == ['thinking', 'plain']
    assert len(review.generation.jobs) == 1
    log = Path(client.service.config['logging']['root']) / 'review.jsonl'
    assert log.exists()
    text = log.read_text(encoding='utf-8')
    assert 'review.parse_failed' in text and '不是JSON-1' in text
    assert 'review.retry_passed' in text and '"thinking": false' in text


def test_review_invalid_output_twice_records_error_then_allows_generation(client):
    _, _, _, prompt, review = setup(client)
    reviewer = RetryReviewer(succeed=False)
    review.reviewer = reviewer
    mcp(client, {'action': 'submit_generation', 'wait': False, 'segment_id': prompt['parent'],
                 'prompt_id': prompt['id']})
    review.process_one()
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': prompt['id']})['data']
    assert detail['review']['status'] == 'error'
    assert detail['review']['error_code'] == 'invalid_output'
    assert detail['review']['count'] == 0
    assert reviewer.calls == 2
    assert reviewer.modes == ['thinking', 'plain']
    assert len(review.generation.jobs) == 0

    mcp(client, {'action': 'submit_generation', 'wait': False,
                 'segment_id': prompt['parent'], 'prompt_id': prompt['id'],
                 'allow_error': True})
    assert len(review.generation.jobs) == 1
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': prompt['id']})['data']
    assert detail['review']['status'] == 'error'
    assert detail['review']['bypassed'] == 'error'


def test_review_timeout_records_error_and_history(client):
    _, _, _, prompt, review = setup(client)

    class TimeoutReviewer:
        def review(self, snapshot):
            raise ReviewBypass('timeout', '审核模型连续 60 秒没有新输出')

    review.reviewer = TimeoutReviewer()
    mcp(client, {'action': 'submit_generation', 'wait': False, 'segment_id': prompt['parent'],
                 'prompt_id': prompt['id']})
    review.process_one()
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': prompt['id']})['data']
    assert detail['review']['status'] == 'error'
    assert detail['review']['error_code'] == 'timeout'
    assert detail['review']['count'] == 0
    assert len(review.generation.jobs) == 0

    history = query(client, {'action': 'list', 'resource': 'prompt_review',
                             'prompt_id': prompt['id']})['data']
    assert len(history) == 1
    assert history[0]['status'] == 'error'
    assert history[0]['bypass'] == 'timeout'

    mcp(client, {'action': 'submit_generation', 'wait': False,
                 'segment_id': prompt['parent'], 'prompt_id': prompt['id'],
                 'allow_error': True})
    assert len(review.generation.jobs) == 1


def test_review_api_error_records_error_without_counting(client):
    _, _, _, prompt, review = setup(client)

    class ApiErrorReviewer:
        def review(self, snapshot):
            raise ReviewBypass('review_api_error', '审核接口返回 500')

    review.reviewer = ApiErrorReviewer()
    mcp(client, {'action': 'submit_generation', 'wait': False,
                 'segment_id': prompt['parent'], 'prompt_id': prompt['id']})
    review.process_one()
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': prompt['id']})['data']
    assert detail['review']['status'] == 'error'
    assert detail['review']['error_code'] == 'review_api_error'
    assert detail['review']['count'] == 0
    assert len(review.generation.jobs) == 0


def test_mcp_has_review_query_and_no_batch_generation():
    write = next(item for item in TOOLS if item['name'] == 'write_drama')
    actions = write['inputSchema']['properties']['action']['enum']
    assert 'batch_generation' not in actions
    query_tool = next(item for item in TOOLS if item['name'] == 'query_drama')
    resources = query_tool['inputSchema']['properties']['resource']['enum']
    assert 'prompt_review' in resources


def test_review_submit_waits_for_failed_result(client):
    _, _, _, prompt, review = setup(client)
    review.reviewer = FakeReviewer([{'issues': [issue('P0', '阻断问题')]}])
    worker = threading.Thread(target=review.process_one, args=(True,), daemon=True)
    worker.start()
    result = mcp(client, {'action': 'submit_generation', 'segment_id': prompt['parent'],
                          'prompt_id': prompt['id'], 'wait': True, 'wait_seconds': 5})
    worker.join(timeout=5)
    assert result['data']['status'] == 'failed'
    assert result['data']['review_status'] == 'failed'
    assert result['data']['issues'][0]['severity'] == 'P0'
    assert result['data']['wait_timed_out'] is False
    assert review.generation.jobs == []


def test_review_submit_waits_for_passed_result(client):
    _, _, _, prompt, review = setup(client)
    review.reviewer = FakeReviewer([{'issues': []}])
    worker = threading.Thread(target=review.process_one, args=(True,), daemon=True)
    worker.start()
    result = mcp(client, {'action': 'submit_generation', 'segment_id': prompt['parent'],
                          'prompt_id': prompt['id'], 'wait': True, 'wait_seconds': 5})
    worker.join(timeout=5)
    assert result['data']['status'] == 'passed'
    assert result['data']['review_status'] == 'passed'
    assert result['data']['generation_job_id']
    assert len(review.generation.jobs) == 1


def test_review_submit_wait_timeout_returns_reviewing(client):
    _, _, _, prompt, review = setup(client)
    result = mcp(client, {'action': 'submit_generation', 'segment_id': prompt['parent'],
                          'prompt_id': prompt['id'], 'wait': True, 'wait_seconds': 1})
    assert result['data']['status'] == 'reviewing'
    assert result['data']['wait_timed_out'] is True
    assert result['data']['review_id']


def test_review_only_submit_passes_without_generation(client):
    """单独提交审核只审不生成：通过后不给生成队列排队，提示词进入已审核状态。"""
    _, _, _, prompt, review = setup(client)
    review.reviewer = FakeReviewer([{'issues': []}])
    worker = threading.Thread(target=review.process_one, args=(True,), daemon=True)
    worker.start()
    result = mcp(client, {'action': 'submit_prompt_review', 'prompt_id': prompt['id'],
                          'wait': True, 'wait_seconds': 5})
    worker.join(timeout=5)
    assert result['data']['status'] == 'passed'
    assert result['data'].get('generation_job_id') in ('', None)
    assert review.generation.jobs == []
    detail = ok(client, 'GET', '/prompts/%s' % prompt['id'])
    assert detail['review_status'] == 'passed'
    assert detail['review_count'] == 1


def test_review_submit_tolerates_text_priorities(client):
    """技能优先级写成 1、P2 等文本时，审核组包不能因排序比较崩溃。"""
    project, _, _, prompt, review = setup(client)
    created = []
    for skill_id, priority in (('priority-one', '1'), ('priority-p2', 'P2')):
        created.append(ok(client, 'POST', '/knowledge', {
            'kind': 'rule', 'type': 'skill', 'skill_id': skill_id,
            'title': '优先级技能-' + skill_id, 'body': '技能正文-' + skill_id,
            'scope': [project['id']], 'tasks': ['写提示词'],
            'read': 'full', 'priority': priority}))
    # 新建时文本优先级已经转成整数。
    assert [item['priority'] for item in created] == [1, 2]
    # 模拟历史数据里残留的文本优先级，审核仍应正常组包。
    with client.service.db.transaction() as db:
        row = db.get(Entity, created[1]['id'])
        client.service.db.change(row, {**row.data, 'priority': "'P1'"}, row.status)
    review.reviewer = FakeReviewer([{'issues': []}])
    worker = threading.Thread(target=review.process_one, args=(True,), daemon=True)
    worker.start()
    result = mcp(client, {'action': 'submit_prompt_review', 'prompt_id': prompt['id'],
                          'wait': True, 'wait_seconds': 5})
    worker.join(timeout=5)
    assert not result.get('isError'), result
    assert result['data']['status'] == 'passed'
    assert result['data']['review_status'] == 'passed'


def test_review_only_submit_failed_returns_issues(client):
    _, _, _, prompt, review = setup(client)
    review.reviewer = FakeReviewer([{'issues': [issue('P0', '阻断问题')]}])
    worker = threading.Thread(target=review.process_one, args=(True,), daemon=True)
    worker.start()
    result = mcp(client, {'action': 'submit_prompt_review', 'prompt_id': prompt['id'],
                          'wait': True, 'wait_seconds': 5})
    worker.join(timeout=5)
    assert result['data']['status'] == 'failed'
    assert result['data']['review_status'] == 'failed'
    assert result['data']['issues'][0]['severity'] == 'P0'
    assert review.generation.jobs == []


def test_review_only_pass_reuses_passed_result_in_generation(client):
    """单独审核通过且内容未变后，提交生成直接复用通过结果入队，不再审核。"""
    _, _, _, prompt, review = setup(client)
    review.reviewer = FakeReviewer([{'issues': []}])
    worker = threading.Thread(target=review.process_one, args=(True,), daemon=True)
    worker.start()
    result = mcp(client, {'action': 'submit_prompt_review', 'prompt_id': prompt['id'],
                          'wait': True, 'wait_seconds': 5})
    worker.join(timeout=5)
    assert result['data']['status'] == 'passed'

    result = mcp(client, {'action': 'submit_generation', 'prompt_id': prompt['id']})
    assert result['data']['status'] == 'queued'
    assert result['data']['review']['kind'] == 'queued'
    assert result['data']['review']['review_status'] == 'passed'
    assert len(review.reviewer.calls) == 1
    assert len(review.generation.jobs) == 1


def test_review_only_submit_skips_generation_via_segment(client):
    """单独提交审核支持传 segment_id + prompt_id，只审不生成。"""
    _, _, _, prompt, review = setup(client)
    review.reviewer = FakeReviewer([{'passed': True, 'issues': [], 'bypass': 'simulation'}])
    worker = threading.Thread(target=review.process_one, args=(True,), daemon=True)
    worker.start()
    result = mcp(client, {'action': 'submit_prompt_review',
                          'segment_id': prompt['parent'], 'prompt_id': prompt['id'],
                          'wait': True, 'wait_seconds': 5})
    worker.join(timeout=5)
    assert result['data']['status'] == 'passed'
    assert review.generation.jobs == []
    detail = ok(client, 'GET', '/prompts/%s' % prompt['id'])
    assert detail['review_status'] == 'passed'


def test_mcp_review_only_action_in_schema():
    write = next(item for item in TOOLS if item['name'] == 'write_drama')
    actions = write['inputSchema']['properties']['action']['enum']
    assert 'submit_prompt_review' in actions
    assert 'submit_prompt_reviews' in actions and 'submit_generations' in actions
    assert 'batch_generation' not in actions


def test_segmented_last_check_runs_matrix(client, monkeypatch):
    """最后检查规则有完整分段时按段派发，不再整份单次发送。"""
    import backend.drama.review as review_module
    monkeypatch.setattr(review_module, 'CACHE_WARMUP_MIN_SECONDS', 0)
    monkeypatch.setattr(review_module, 'CACHE_TOKENS_PER_SECOND', 10 ** 9)
    project, _, _, prompt, review = setup(client, with_rule=False)
    ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'type': '其他规则', 'title': '最后检查规则',
        'body': '【A段开始】检查人物一致\n【A段结束】\n【B段开始】检查台词一致\n【B段结束】',
        'scope': [project['id']], 'tasks': ['最后检查'], 'timing': '交付前检查',
        'read': 'full', 'priority': 1})

    class SegmentReviewer:
        def __init__(self):
            self.segments = []
            self.lock = threading.Lock()

        def review(self, snapshot, thinking=True, segment_index=None):
            with self.lock:
                self.segments.append(segment_index)
            return {'issues': [], 'reasons': [], 'usage': {
                'prompt_tokens': 100, 'completion_tokens': 1, 'total_tokens': 101,
                'cache_hit_tokens': 0, 'cache_miss_tokens': 100, 'cache_hit_rate': 0.0}}

    reviewer = SegmentReviewer()
    review.reviewer = reviewer
    worker = threading.Thread(target=review.process_one, args=(True,), daemon=True)
    worker.start()
    result = mcp(client, {'action': 'submit_prompt_review', 'prompt_id': prompt['id'],
                          'wait': True, 'wait_seconds': 5})
    worker.join(timeout=5)
    assert result['data']['status'] == 'passed'
    assert sorted(reviewer.segments) == [1, 2]
    assert review.generation.jobs == []


def segmented_rule(client, project, count):
    body = '\n'.join('【%s段开始】检查第%s段\n【%s段结束】' % (
        chr(65 + index), index + 1, chr(65 + index)) for index in range(count))
    ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'type': '其他规则', 'title': '分段规则',
        'body': body, 'scope': [project['id']], 'tasks': ['最后检查'],
        'timing': '交付前检查', 'read': 'full', 'priority': 1})


class PartialReviewer:
    def __init__(self, failed):
        self.failed = set(failed)
        self.calls = []
        self.lock = threading.Lock()

    def review(self, snapshot, thinking=True, segment_index=None):
        with self.lock:
            self.calls.append(segment_index)
        if segment_index in self.failed:
            raise ReviewBypass('model_error', '接口故障')
        return {'issues': [], 'reasons': [], 'usage': {}}


def test_matrix_failure_over_30_percent_does_not_count(client, monkeypatch):
    import backend.drama.review as review_module
    monkeypatch.setattr(review_module, 'CACHE_WARMUP_MIN_SECONDS', 0)
    monkeypatch.setattr(review_module, 'CACHE_TOKENS_PER_SECOND', 10 ** 9)
    project, _, _, prompt, review = setup(client, with_rule=False)
    segmented_rule(client, project, 2)
    reviewer = PartialReviewer({2})
    review.reviewer = reviewer
    worker = threading.Thread(target=review.process_one, args=(True,), daemon=True)
    worker.start()
    result = mcp(client, {'action': 'submit_prompt_review', 'prompt_id': prompt['id'],
                          'wait': True, 'wait_seconds': 5})
    worker.join(timeout=5)
    assert sorted(reviewer.calls) == [1, 2]
    assert result['data']['status'] == 'error'
    assert result['data']['bypass'] == 'partial_api_failure'
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': prompt['id']})['data']
    assert detail['review']['count'] == 0
    assert detail['review']['status'] == 'error'
    assert detail['review']['error_code'] == 'partial_api_failure'


def test_matrix_failure_within_30_percent_is_partial_pass(client, monkeypatch):
    import backend.drama.review as review_module
    monkeypatch.setattr(review_module, 'CACHE_WARMUP_MIN_SECONDS', 0)
    monkeypatch.setattr(review_module, 'CACHE_TOKENS_PER_SECOND', 10 ** 9)
    project, _, _, prompt, review = setup(client, with_rule=False)
    segmented_rule(client, project, 4)
    review.reviewer = PartialReviewer({4})
    worker = threading.Thread(target=review.process_one, args=(True,), daemon=True)
    worker.start()
    result = mcp(client, {'action': 'submit_prompt_review', 'prompt_id': prompt['id'],
                          'wait': True, 'wait_seconds': 5})
    worker.join(timeout=5)
    assert result['data']['status'] == 'passed'
    assert result['data']['partial'] is True
    assert result['data']['covered_calls'] == [1, 2, 3]
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': prompt['id']})['data']
    assert detail['review']['count'] == 1
    assert detail['review']['partial'] is True


def test_queued_prompt_review_resumes_after_restart(client):
    _, _, _, prompt, review = setup(client)
    result = mcp(client, {'action': 'submit_prompt_review', 'prompt_id': prompt['id'],
                          'wait': False})
    review_id = result['data']['review_id']
    assert result['data']['status'] == 'queued'
    while True:
        try:
            review.jobs.get_nowait()
        except Exception:
            break
    review.initialize(background=False)
    assert review.jobs.get_nowait() == review_id




def test_review_anchor_carries_previous_issues_and_rule_revisions(client):
    """重提时把上一轮结论和规则修订变化放进审核上下文，避免无依据改口。"""
    project, _, _, prompt, review = setup(client)
    reviewer = FakeReviewer([
        {'issues': [issue('P0', '时长应为4秒')]},
        {'issues': []},
    ])
    review.reviewer = reviewer
    mcp(client, {'action': 'submit_generation', 'wait': False,
                 'prompt_id': prompt['id']})
    review.process_one()

    rule = next(item for item in ok(client, 'GET', '/knowledge')
                if item['title'] == '最后检查规则')
    ok(client, 'PUT', '/knowledge/%s' % rule['id'], {
        'version': rule['version'], 'revision': rule['revision'],
        'body': '检查人物、动作和台词是否一致。新增时长规范。'})
    edit_prompt(client, prompt['id'], '第二版提示词')
    mcp(client, {'action': 'submit_generation', 'wait': False,
                 'prompt_id': prompt['id']})
    review.process_one()

    snapshot = reviewer.calls[1]
    context = snapshot['review_context']
    assert context['status'] == 'failed'
    assert context['issues'][0]['problem'] == '时长应为4秒'
    assert context['rule_changes'][0]['from'] == 1
    assert context['rule_changes'][0]['to'] == 2
    system, user = build_review_messages(snapshot)
    assert '上一轮审核锚点' in user
    assert '时长应为4秒' in user and '修订 1→2' in user
    assert '规范更新' in system
    assert snapshot_hash(snapshot) == snapshot_hash(
        {key: value for key, value in snapshot.items() if key != 'review_context'})


def test_batch_generation_and_review_actions(client):
    """批量生成和批量审核逐条进入同一审核队列，返回汇总和逐条结果。"""
    _, _, segment, prompt, review = setup(client, with_rule=False)
    second = ok(client, 'POST', '/segments/%s/prompts' % segment['id'],
                {'pid': 'B', 'prompt': '第二条提示词'})
    generated = mcp(client, {'action': 'submit_generations',
                             'prompt_ids': [prompt['id'], second['id']]})
    data = generated['data']
    assert data['count'] == 2 and data['queued'] == 2
    assert len(review.generation.jobs) == 2

    _, _, segment2, prompt2, review2 = setup(client)
    second2 = ok(client, 'POST', '/segments/%s/prompts' % segment2['id'],
                 {'pid': 'B', 'prompt': '第二条待审提示词'})
    review2.reviewer = FakeReviewer([{'issues': []}, {'issues': []}])
    reviewed = mcp(client, {'action': 'submit_prompt_reviews',
                            'prompt_ids': [prompt2['id'], second2['id']]})
    data = reviewed['data']
    assert data['count'] == 2 and data['queued'] == 2
    review2.process_one()
    review2.process_one()
    assert review2.generation.jobs == []
    for prompt_id in (prompt2['id'], second2['id']):
        detail = ok(client, 'GET', '/prompts/%s' % prompt_id)
        assert detail['review_status'] == 'passed'

    partial = mcp(client, {'action': 'submit_prompt_reviews',
                           'prompt_ids': [prompt2['id'], 'missing-prompt']})['data']
    assert partial['count'] == 2 and partial['error'] == 1
    assert partial['items'][1]['error']['code'] == 'NOT_FOUND'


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


class BarrierReviewer(PlatformReviewer):
    """用屏障确认两条审核确实同时在跑，而不是先后执行。"""

    def __init__(self, service, gate, stats):
        super().__init__(service)
        self.gate = gate
        self.stats = stats

    def review(self, snapshot, thinking=True, segment_index=None):
        with self.stats['lock']:
            self.stats['active'] += 1
            self.stats['max'] = max(self.stats['max'], self.stats['active'])
        try:
            self.gate.wait(timeout=10)
        except threading.BrokenBarrierError:
            pass
        finally:
            with self.stats['lock']:
                self.stats['active'] -= 1
        return {'issues': []}


def test_batch_reviews_run_in_parallel(client):
    """并发条数为 2 时，两条批量审核同时进入模型调用。"""
    _, _, segment, prompt, _ = setup(client)
    second = ok(client, 'POST', '/segments/%s/prompts' % segment['id'],
                {'pid': 'B', 'prompt': '第二条待审提示词'})
    service = client.service
    service.config['models']['llm']['review_concurrency'] = 2
    gate = threading.Barrier(2)
    stats = {'active': 0, 'max': 0, 'lock': threading.Lock()}
    review = PromptReviewService(service, FakeQueue(),
                                 reviewer=BarrierReviewer(service, gate, stats))
    review._new_platform_reviewer = lambda: BarrierReviewer(service, gate, stats)
    review.initialize(background=True)
    try:
        first = review.submit({'segment_id': segment['id'], 'prompt_id': prompt['id'],
                               'review_only': True, 'wait': False})
        other = review.submit({'segment_id': segment['id'], 'prompt_id': second['id'],
                               'review_only': True, 'wait': False})
        assert first['status'] == 'queued' and other['status'] == 'queued'
        first_result = review.wait_review(first['review_id'], 20)
        other_result = review.wait_review(other['review_id'], 20)
    finally:
        review.shutdown()
    assert stats['max'] >= 2
    assert first_result['status'] == 'passed' and other_result['status'] == 'passed'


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
