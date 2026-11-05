"""短剧“最后检查”：平台审核、次数限制、跳过和异步查询。"""
import json
import threading
from pathlib import Path

from test_core import client  # noqa: F401

from backend.drama.mcp_stdio import TOOLS
from backend.drama.review import (ReviewBypass, build_review_messages, parse_review_output,
                                  review_passed)


def call(client, method, path, payload=None):
    return client.request(method, '/api/drama' + path, json=payload)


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
    """审核输入包含项目适用技能的主文件和全部子文件。"""
    project, _, _, prompt, review = setup(client)
    ok(client, 'POST', '/knowledge', {
        'kind': 'rule', 'type': 'skill', 'skill_id': 'demo-skill',
        'title': '演示技能', 'body': '技能主文件正文', 'scope': [project['id']],
        'files': [{'name': 'references/notes.md', 'content': '子文件正文'}],
        'read': 'full', 'priority': 1})
    reviewer = FakeReviewer([{'issues': []}])
    review.reviewer = reviewer
    mcp(client, {'action': 'submit_generation', 'wait': False, 'segment_id': prompt['parent'],
                 'prompt_id': prompt['id']})
    review.process_one()
    snapshot = reviewer.calls[0]
    assert len(snapshot['skills']) == 1
    files = snapshot['skills'][0]['files']
    assert [item['name'] for item in files] == ['SKILL.md', 'references/notes.md']
    assert files[0]['content'] == '技能主文件正文'
    system, user = build_review_messages(snapshot)
    assert '技能资料' in system
    assert '技能主文件正文' in system and '子文件正文' in system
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
    assert first['data']['status'] == 'reviewing'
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
    assert second['data']['status'] == 'reviewing'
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
    assert result['data']['status'] == 'reviewing'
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


def test_review_invalid_output_twice_bypasses_generation(client):
    _, _, _, prompt, review = setup(client)
    reviewer = RetryReviewer(succeed=False)
    review.reviewer = reviewer
    mcp(client, {'action': 'submit_generation', 'wait': False, 'segment_id': prompt['parent'],
                 'prompt_id': prompt['id']})
    review.process_one()
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': prompt['id']})['data']
    assert detail['review']['status'] == 'passed'
    assert detail['review']['bypassed'] == 'invalid_output'
    assert detail['review']['count'] == 0
    assert reviewer.calls == 2
    assert reviewer.modes == ['thinking', 'plain']
    assert len(review.generation.jobs) == 1


def test_review_timeout_bypass_and_history(client):
    _, _, _, prompt, review = setup(client)

    class TimeoutReviewer:
        def review(self, snapshot):
            raise ReviewBypass('timeout', '审核模型连续 60 秒没有新输出')

    review.reviewer = TimeoutReviewer()
    result = mcp(client, {'action': 'submit_generation', 'wait': False, 'segment_id': prompt['parent'],
                          'prompt_id': prompt['id']})
    review.process_one()
    detail = query(client, {'action': 'detail', 'resource': 'prompt',
                            'prompt_id': prompt['id']})['data']
    assert detail['review']['status'] == 'passed'
    assert detail['review']['bypassed'] == 'timeout'
    assert detail['review']['count'] == 0
    assert len(review.generation.jobs) == 1

    history = query(client, {'action': 'list', 'resource': 'prompt_review',
                             'prompt_id': prompt['id']})['data']
    assert len(history) == 1
    assert history[0]['status'] == 'passed'
    assert history[0]['bypass'] == 'timeout'
    assert result['data']['review_id'] == history[0]['id']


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
