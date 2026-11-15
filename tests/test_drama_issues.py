"""审核问题库：固定编号、状态流转、合并申请与未关闭清单。"""
import pytest

from test_core import client  # noqa: F401


def call(client, method, path, payload=None):
    return client.request(method, '/api/drama' + path, json=payload)


def ok(client, method, path, payload=None):
    response = call(client, method, path, payload)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['ok'], data
    return data['data']


def create(client, **extra):
    payload = {'project_id': 'p1', 'episode_id': 'e1', 'stage': '导演设计',
               'type': '信息权限与因果', 'severity': 'P1', 'location': '场四 B1',
               'problem': '夏海在场四就知道火星，正文到第五场才揭示',
               'fix': '把信息权限表改为第五场首次揭示', 'round': 1}
    payload.update(extra)
    with client.service.db.transaction() as db:
        return client.app.state.issues.create(db, payload)


def test_issue_code_is_fixed_and_incremental(client):
    first = create(client, stage='写剧本', type='字段与自包含', severity='P2',
                   problem='段块缺关键道具字段')
    second = create(client, stage='写剧本', type='文本与可读性', severity='P2',
                    problem='动作行出现乱码', round=2)
    assert first['code'] == 'ISS-000001'
    assert second['code'] == 'ISS-000002'
    assert first['status'] == 'open'


def test_issue_type_must_be_in_frozen_list(client):
    with pytest.raises(ValueError):
        create(client, stage='写剧本', type='模型自己发明的新类型', problem='测试')


def test_ruling_closes_and_reopens(client):
    issues = client.app.state.issues
    created = create(client, stage='写剧本', type='动作与道具连续性',
                     problem='外套未借出却已穿上')
    with client.service.db.transaction() as db:
        closed = issues.ruling(db, created['id'], 'fixed', '场四已补可见交接动作', 2)
    assert closed['status'] == 'closed'
    with client.service.db.transaction() as db:
        reopened = issues.ruling(db, created['id'], 'present', '场四仍直接穿在身上', 3)
    assert reopened['status'] == 'reopened'
    assert reopened['occurrences'] == 2


def test_uncertain_never_closes(client):
    issues = client.app.state.issues
    created = create(client, stage='写剧本', type='台词与声音', problem='台词跨段拆断')
    with client.service.db.transaction() as db:
        result = issues.ruling(db, created['id'], 'uncertain', '资料不足', 2)
    assert result['status'] == 'uncertain'


def test_submit_does_not_close(client):
    issues = client.app.state.issues
    created = create(client, stage='写剧本', type='空间与机位', severity='P2',
                     problem='机位标注不可执行')
    with client.service.db.transaction() as db:
        submitted = issues.mark_submitted(db, created['id'], '已补机位说明')
    assert submitted['status'] == 'submitted'
    with client.service.db.transaction() as db:
        still = issues.detail(db, created['id'])
    assert still['status'] == 'submitted'


def test_merge_request_needs_ruling(client):
    issues = client.app.state.issues
    a = create(client, stage='写剧本', problem='角色提前知道火星秘密')
    b = create(client, stage='写剧本', problem='信息权限错误：提前知情')
    with client.service.db.transaction() as db:
        requested = issues.request_merge(db, a['id'], b['id'], '同一处提前知情', 'mcp')
    assert requested['status'] == 'open'
    assert requested['merge_requests'][0]['decision'] == 'pending'
    with client.service.db.transaction() as db:
        merged = issues.decide_merge(db, a['id'], b['id'], True, '确为同一处', 2)
    assert merged['status'] == 'merged'
    assert merged['merged_into'] == b['id']


def test_open_list_filters_by_episode_and_stage(client):
    issues = client.app.state.issues
    create(client, stage='导演设计', type='空间与机位', problem='朝向冲突')
    closed = create(client, stage='导演设计', type='文本与可读性', severity='P2',
                    problem='错字')
    create(client, episode_id='e2', stage='导演设计', type='空间与机位',
           problem='另一集的朝向')
    with client.service.db.transaction() as db:
        issues.ruling(db, closed['id'], 'fixed', '已改', 2)
        rows = issues.open_list(db, 'p1', 'e1', '导演设计')
    assert len(rows) == 1
    assert rows[0]['problem'] == '朝向冲突'


def test_events_are_append_only(client):
    issues = client.app.state.issues
    created = create(client, stage='写剧本', type='交付与自检', severity='P2',
                     problem='自检与正文不一致')
    # 修复方提交后回归才关闭：三条记录按发生顺序追加，缺一不可。
    with client.service.db.transaction() as db:
        issues.mark_submitted(db, created['id'], '已改自检')
        issues.ruling(db, created['id'], 'fixed', '正文已一致', 2)
        detail = issues.detail(db, created['id'])
    assert [item['record_type'] for item in detail['events']] == ['finding', 'manual', 'ruling']


def test_http_list_and_detail(client):
    created = create(client, stage='转分镜', type='时长与节奏', problem='镜长相加与总时长不符')
    rows = ok(client, 'GET', '/issues?project_id=p1&stage=转分镜')
    assert len(rows) == 1
    assert rows[0]['code'] == created['code']
    detail = ok(client, 'GET', '/issues/%s' % created['code'])
    assert detail['events'][0]['record_type'] == 'finding'


def mcp(client, payload):
    response = client.post('/api/drama-mcp/write', json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_mcp_issue_actions(client):
    created = create(client, episode_id='e9', stage='写剧本', type='文本与可读性',
                     severity='P2', problem='动作行出现乱码')
    # 查询：未关闭默认可见，合并申请不在列表里。
    data = mcp(client, {'action': 'issues_query', 'project_id': 'p1',
                        'episode_id': 'e9', 'stage': '写剧本'})
    assert data['ok']
    query = data['data']
    assert query['count'] == 1
    assert query['issues'][0]['code'] == created['code']
    assert 'merge_requests' not in query['issues'][0]
    # 合并申请：状态不变，等回归裁决。
    other = create(client, episode_id='e9', stage='写剧本', type='文本与可读性',
                   severity='P2', problem='同类乱码：标题行残字')
    data = mcp(client, {'action': 'issue_merge_request', 'issue_id': created['code'],
                        'into': other['code'], 'reason': '同一处乱码'})
    assert data['ok']
    assert data['data']['merge_requests'][0]['decision'] == 'pending'
    # 提交修改：只是主张，状态变化但不关闭。
    data = mcp(client, {'action': 'issue_submit', 'issue_id': created['code'], 'note': '已改'})
    assert data['ok']
    assert data['data']['issue']['status'] == 'submitted'
    with client.service.db.transaction() as db:
        detail = client.app.state.issues.detail(db, created['code'])
    assert detail['status'] == 'submitted'
    assert [item['record_type'] for item in detail['events']] == [
        'finding', 'manual', 'manual']


def test_mcp_issue_batch_submit(client):
    first = create(client, stage='写剧本', type='文本与可读性', severity='P2',
                   problem='动作行出现乱码')
    second = create(client, stage='写剧本', type='文本与可读性', severity='P2',
                    problem='标题行残字')
    closed = create(client, stage='写剧本', type='文本与可读性', severity='P2',
                    problem='已处理的问题')
    with client.service.db.transaction() as db:
        client.app.state.issues.ruling(db, closed['id'], 'fixed', '已核对', 2)
    data = mcp(client, {'action': 'issue_batch_submit', 'issue_items': [
        {'issue_id': first['code'], 'note': '已改'},
        {'id': second['code']},
        {'issue_id': closed['code']}]})
    assert data['ok']
    batch = data['data']
    assert (batch['updated'], batch['skipped'], batch['failed']) == (2, 1, 0)
    assert batch['items'][2]['result'] == 'skipped'


def test_mcp_missing_merge_target_rejected(client):
    data = mcp(client, {'action': 'issue_merge_request', 'issue_id': 'ISS-999999',
                        'into': 'ISS-999998'})
    assert data['isError'] is True
    assert data['error']['code'] == 'INVALID_ARGUMENT'
