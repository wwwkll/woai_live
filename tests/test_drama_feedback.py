"""用户反馈问题库：MCP 读写、编号、筛选与页面接口。"""
from test_core import client  # noqa: F401  pytest 复用隔离客户端


def mcp(client, tool, payload):
    response = client.post('/api/drama-mcp/' + tool, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def ok(client, tool, payload):
    data = mcp(client, tool, payload)
    assert not data.get('isError'), data
    return data['data']


def failed(client, tool, payload):
    data = mcp(client, tool, payload)
    assert data.get('isError') is True, data
    return data['error']


def create_issue(client, **extra):
    payload = {'action': 'feedback_create', 'title': '成片台词与口型不同步',
               'user_report': '第三集念白对不上嘴。', 'category': '对白与台词',
               'severity': 'P1',
               'agent_findings': [{'finding': '语速超过每秒5字',
                                   'evidence': '第03集分镜稿第12行'}],
               'snapshots': [{'type': 'document', 'id': 'doc-1', 'title': '第03集分镜稿',
                              'version': 4, 'revision': 2}],
               'progress': '已定位原因'}
    payload.update(extra)
    return ok(client, 'write', payload)['issue']


def test_feedback_create_assigns_code_and_keeps_user_words(client):
    issue = create_issue(client)
    assert issue['code'] == 'FB-000001'
    assert issue['status'] == 'open'
    assert issue['user_report'] == '第三集念白对不上嘴。'
    second = create_issue(client, title='另一条')
    assert second['code'] == 'FB-000002'


def test_feedback_requires_title_and_user_report(client):
    error = failed(client, 'write', {'action': 'feedback_create', 'title': '缺原话'})
    assert error['code'] == 'INVALID_ARGUMENT'
    error = failed(client, 'write', {'action': 'feedback_create', 'user_report': '缺标题'})
    assert error['code'] == 'INVALID_ARGUMENT'


def test_feedback_query_filters_and_detail_by_code(client):
    create_issue(client)
    other = create_issue(client, title='画面闪烁', category='画面与素材', severity='P2',
                         status='fixed')
    listed = ok(client, 'write', {'action': 'feedback_query'})
    assert listed['count'] == 2
    opened = ok(client, 'write', {'action': 'feedback_query', 'status': 'open'})
    assert [item['code'] for item in opened['issues']] == ['FB-000001']
    by_category = ok(client, 'write', {'action': 'feedback_query', 'category': '画面与素材'})
    assert [item['code'] for item in by_category['issues']] == [other['code']]
    detail = ok(client, 'write', {'action': 'feedback_query', 'issue_id': other['code']})
    assert detail['issue']['title'] == '画面闪烁'


def test_feedback_update_progress_and_resolution(client):
    issue = create_issue(client)
    updated = ok(client, 'write', {'action': 'feedback_update', 'issue_id': issue['code'],
                                   'status': 'fixed', 'progress': '已修改语速',
                                   'resolved': ['语速压到每秒4字'],
                                   'unresolved': ['第四集是否同样问题待查'],
                                   'solution': '统一按每秒3—5字重排台词'})
    row = updated['issue']
    assert row['status'] == 'fixed'
    assert row['progress'] == '已修改语速'
    assert row['resolved'] == ['语速压到每秒4字']
    assert row['unresolved'] == ['第四集是否同样问题待查']
    assert row['solution'] == '统一按每秒3—5字重排台词'
    assert row['code'] == issue['code']


def test_feedback_update_rejects_unknown_status(client):
    issue = create_issue(client)
    error = failed(client, 'write', {'action': 'feedback_update', 'issue_id': issue['code'],
                                     'status': 'done'})
    assert error['code'] == 'INVALID_ARGUMENT'


def test_feedback_page_endpoints_share_same_records(client):
    issue = create_issue(client)
    listed = client.get('/api/drama/feedback-issues').json()['data']
    assert [item['code'] for item in listed] == [issue['code']]
    detail = client.get('/api/drama/feedback-issues/' + issue['code']).json()['data']
    assert detail['title'] == issue['title']
    response = client.put('/api/drama/feedback-issues/' + issue['code'],
                          json={'status': 'verified', 'progress': '复测通过'})
    assert response.status_code == 200, response.text
    assert response.json()['data']['status'] == 'verified'
