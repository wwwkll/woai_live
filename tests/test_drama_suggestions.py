"""审核建议库：固定编号、状态流转、响应确认、放行统计与 MCP 动作。"""
import pytest

from test_core import client  # noqa: F401


def payload(**extra):
    data = {
        'project_id': 'p1', 'episode_id': 'e1', 'stage': '导演设计',
        'target_type': 'document', 'target_id': 'doc1', 'target_revision': 3,
        'round_no': 1, 'range_type': 'beat', 'range_start': 'B1', 'range_end': 'B3',
        'range_label': '场四 B1-B3',
        'observation': '夏海转身反应过快，缺少停顿，情绪转折没有被看见',
        'evidence': [{'quote': '夏海猛地转身', 'range': '场四 B1'}],
        'options': [{'name': '方案一', 'start': '听见火星后停半拍', 'trigger': '台词落点',
                     'change': '增加一次呼吸', 'landing': '再转身', 'effect': '观众先看到犹豫'}],
        'cost': '多占半秒，需要压缩后一句动作',
        'keep_boundary': '不改变台词与信息揭示顺序',
        'missing_inputs': '',
        'verification': '文本看停顿位置；成片看反应节奏是否可读',
        'references': [{'skill_id': 'drama-camera-focus', 'revision': 2}],
        'severity': 'P1', 'source': 'matrix', 'rule_version': 'r1',
        'protocol_version': 'p1', 'model': 'm1', 'params': {},
        'stage_fields': {'scene_no': 4, 'beat_start': 'B1', 'beat_end': 'B3',
                         'design_unit': '反应', 'dramatic_intent': '压抑'},
    }
    data.update(extra)
    return data


def create(client, **extra):
    with client.service.db.transaction() as db:
        return client.app.state.suggestions.create(db, payload(**extra))


def respond(client, code, decision, note='', change_note=''):
    with client.service.db.transaction() as db:
        return client.app.state.suggestions.respond(db, code, decision, note, change_note)


def confirm(client, code, result, note=''):
    with client.service.db.transaction() as db:
        return client.app.state.suggestions.confirm(db, code, result, note)


def test_suggestion_code_is_fixed_and_incremental(client):
    first = create(client, stage='写剧本', range_type='scene',
                   stage_fields={'scene_no': 1, 'beat_start': 'B1', 'beat_end': 'B2',
                                 'character_ids': ['c1'], 'touches_dialogue': True})
    second = create(client, stage='转分镜', range_type='shot', round_no=2,
                    stage_fields={'shot_ids': ['s1'], 'storyboard_segment_id': 'seg1',
                                  'group_range': 'G1', 'cut_point': '转身后'})
    assert first['code'] == 'SUG-000001'
    assert second['code'] == 'SUG-000002'
    assert first['status'] == '待响应'
    assert first['incomplete'] is False


def test_stage_and_severity_are_validated(client):
    with pytest.raises(ValueError):
        create(client, stage='写提示词')
    with pytest.raises(ValueError):
        create(client, severity='P3')
    with pytest.raises(ValueError):
        create(client, target_type='asset')
    with pytest.raises(ValueError):
        create(client, range_type='paragraph')
    with pytest.raises(ValueError):
        create(client, episode_id='')


def test_incomplete_suggestion_is_still_stored(client):
    created = create(client, observation='', options=[], stage_fields={})
    assert created['status'] == '待响应'
    assert created['incomplete'] is True
    assert 'observation' in created['missing_fields']
    assert 'options' in created['missing_fields']
    assert 'stage_fields.scene_no' in created['missing_fields']


def test_respond_adopt_and_reject(client):
    adopted = create(client)
    result = respond(client, adopted['code'], 'adopt', '这个停顿值得试', '增加一次呼吸')
    assert result['status'] == '已采纳待修改'
    assert result['response_note'] == '这个停顿值得试'
    assert result['change_note'] == '增加一次呼吸'
    rejected = create(client)
    with pytest.raises(ValueError):
        respond(client, rejected['code'], 'reject')
    result = respond(client, rejected['code'], 'reject', '停半拍会拖慢节奏')
    assert result['status'] == '已响应不采纳'
    with pytest.raises(ValueError):
        respond(client, rejected['code'], 'agree')


def test_confirm_confirms_or_keeps_original(client):
    pending = create(client)
    with pytest.raises(ValueError):
        confirm(client, pending['code'], 'confirmed')
    respond(client, pending['code'], 'adopt', '', '已加停顿')
    # 退回继续修改，不进入终态。
    returned = confirm(client, pending['code'], 'rejected', '停顿位置还不对')
    assert returned['status'] == '已采纳待修改'
    done = confirm(client, pending['code'], 'confirmed', '已核对')
    assert done['status'] == '已确认'
    with pytest.raises(ValueError):
        respond(client, pending['code'], 'adopt')
    with pytest.raises(ValueError):
        confirm(client, pending['code'], 'confirmed')
    # 不采纳经回归确认后保留原案。
    kept = create(client)
    respond(client, kept['code'], 'reject', '会拖慢节奏')
    assert confirm(client, kept['code'], 'confirmed')['status'] == '保留原案'


def test_p0_blocks_release_until_confirmed(client):
    p0 = create(client, severity='P0')
    create(client, severity='P1')
    with client.service.db.transaction() as db:
        rows = client.app.state.suggestions.list(db, {'project_id': 'p1'})
    summary = client.app.state.suggestions.summary_counts(rows)
    assert summary['p0_pending'] == 1
    assert summary['p1_pending'] == 1
    assert summary['release_blocked'] is True
    respond(client, p0['code'], 'adopt')
    with client.service.db.transaction() as db:
        rows = client.app.state.suggestions.list(db, {'project_id': 'p1'})
    assert client.app.state.suggestions.summary_counts(rows)['release_blocked'] is True
    confirm(client, p0['code'], 'confirmed')
    with client.service.db.transaction() as db:
        rows = client.app.state.suggestions.list(db, {'project_id': 'p1'})
    summary = client.app.state.suggestions.summary_counts(rows)
    assert summary['p0_pending'] == 0
    assert summary['release_blocked'] is False


def test_suggestions_do_not_enter_issue_library(client):
    create(client)
    with client.service.db.transaction() as db:
        assert client.app.state.issues.list(db, {}) == []


def test_list_filters_and_detail_events(client):
    first = create(client, stage='导演设计', severity='P2', target_id='doc1')
    create(client, stage='转分镜', severity='P2', target_id='doc2', round_no=2,
           range_type='shot',
           stage_fields={'shot_ids': ['s1'], 'storyboard_segment_id': 'seg1',
                         'group_range': 'G1', 'cut_point': '转身后'})
    with client.service.db.transaction() as db:
        rows = client.app.state.suggestions.list(db, {'project_id': 'p1',
                                                      'stage': '导演设计',
                                                      'severity': 'P2',
                                                      'target_id': 'doc1',
                                                      'round_no': 1})
    assert [row['code'] for row in rows] == [first['code']]
    respond(client, first['code'], 'adopt')
    confirm(client, first['code'], 'confirmed')
    with client.service.db.transaction() as db:
        detail = client.app.state.suggestions.detail(db, first['code'])
    assert [item['record_type'] for item in detail['events']] == [
        'finding', 'response', 'confirmation']


def test_http_suggestion_endpoints(client):
    created = create(client)
    response = client.get('/api/drama/suggestions?project_id=p1&stage=导演设计')
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['ok'] and body['summary']['total'] == 1
    assert body['data'][0]['code'] == created['code']
    response = client.get('/api/drama/suggestions/%s' % created['code'])
    assert response.status_code == 200, response.text
    assert response.json()['data']['events'][0]['record_type'] == 'finding'
    response = client.post('/api/drama/suggestions/%s/respond' % created['code'],
                           json={'decision': 'adopt', 'note': '可试'})
    assert response.status_code == 200, response.text
    assert response.json()['data']['status'] == '已采纳待修改'
    response = client.post('/api/drama/suggestions/%s/confirm' % created['code'],
                           json={'result': 'confirmed', 'note': '已核对'})
    assert response.status_code == 200, response.text
    assert response.json()['data']['status'] == '已确认'


def mcp(client, payload_value):
    response = client.post('/api/drama-mcp/suggestion', json=payload_value)
    assert response.status_code == 200, response.text
    return response.json()


def test_mcp_suggestion_actions(client):
    created = create(client)
    data = mcp(client, {'action': 'query', 'project_id': 'p1',
                        'episode_id': 'e1', 'stage': '导演设计'})
    assert data['ok']
    query = data['data']
    assert query['count'] == 1
    assert query['groups']['导演设计']['待响应'] == 1
    assert query['summary']['release_blocked'] is False
    data = mcp(client, {'action': 'query', 'code': created['code']})
    assert data['ok']
    assert data['data']['events'][0]['record_type'] == 'finding'
    data = mcp(client, {'action': 'respond', 'code': created['code'],
                        'decision': 'adopt', 'note': '可以试'})
    assert data['ok']
    assert data['data']['suggestion']['status'] == '已采纳待修改'
    data = mcp(client, {'action': 'confirm', 'code': created['code'],
                        'result': 'confirmed', 'note': '已核对'})
    assert data['ok']
    assert data['data']['suggestion']['status'] == '已确认'


def test_mcp_suggestion_errors(client):
    data = mcp(client, {'action': 'respond', 'decision': 'adopt'})
    assert data['isError'] is True
    assert data['error']['code'] == 'INVALID_ARGUMENT'
    data = mcp(client, {'action': 'unknown'})
    assert data['isError'] is True
    assert data['error']['code'] == 'INVALID_ARGUMENT'
    data = mcp(client, {'action': 'confirm', 'code': 'SUG-999999',
                        'result': 'confirmed'})
    assert data['isError'] is True
    assert data['error']['code'] == 'INVALID_ARGUMENT'


def test_batch_respond_updates_skips_and_fails(client):
    first = create(client)
    second = create(client)
    third = create(client)
    respond(client, third['code'], 'adopt', '')
    confirm(client, third['code'], 'confirmed')
    data = mcp(client, {'action': 'batch_respond', 'responses': [
        {'code': first['code'], 'decision': 'adopt', 'note': '可以试'},
        {'code': second['code'], 'decision': 'reject'},
        {'code': third['code'], 'decision': 'adopt'},
        {'code': 'SUG-999999', 'decision': 'adopt'}]})
    assert data['ok']
    batch = data['data']
    assert (batch['updated'], batch['skipped'], batch['failed']) == (1, 1, 2)
    assert batch['items'][0]['status'] == '已采纳待修改'
    assert batch['items'][1]['reason'] == '不采纳必须填写理由'
    assert batch['items'][2]['result'] == 'skipped'


def test_batch_respond_rejects_duplicate_codes(client):
    created = create(client)
    data = mcp(client, {'action': 'batch_respond', 'responses': [
        {'code': created['code'], 'decision': 'adopt'},
        {'code': created['code'], 'decision': 'adopt'}]})
    assert data['isError'] is True
    assert data['error']['code'] == 'INVALID_ARGUMENT'


def test_stdio_declares_suggestion_tool():
    from backend.drama.mcp_stdio import SUGGESTION_SCHEMA, TOOLS
    names = [tool['name'] for tool in TOOLS]
    assert names == ['skill', 'query_drama', 'write_drama', 'suggestion', 'admin']
    assert SUGGESTION_SCHEMA['properties']['action']['enum'] == [
        'query', 'respond', 'batch_respond', 'confirm']
    assert SUGGESTION_SCHEMA['properties']['stage']['enum'] == [
        '写剧本', '导演设计', '转分镜']
