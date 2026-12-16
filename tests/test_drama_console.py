"""运行主控台：总览、叫停、重跑、续接，下游版本对齐。"""
from backend.database import Entity
from backend.drama.pipeline_runs import RUN_KIND
from test_core import client  # noqa: F401
from test_drama_serial import _adopt_flow, _make_script, _mcp, _register_rules
from test_drama_v12 import _rule, ok


def _script_rule(client):
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'],
                   'scope': ['通用'], 'body': '规则正文。'})


def _project_source(client, name, lines, conversation=None):
    project = ok(client, 'POST', '/projects', {'name': name})
    source = ok(client, 'POST', '/projects/%s/source-documents' % project['id'], {
        'title': '原文', 'body': '\n'.join('第%d行' % index for index in range(1, lines + 1))})
    return project, source


def _episode(client, project, no):
    return ok(client, 'POST', '/projects/%s/episodes' % project['id'],
              {'no': no, 'title': '第%02d集' % no})


def _episodes(client, project):
    with client.service.db.transaction() as db:
        return {row.data['no']: row for row in client.service.db.list(db, 'drama_episode', project['id'])
                if row.status != 'deleted'}


def _runs(client, project):
    with client.service.db.transaction() as db:
        return list(client.service.db.list(db, RUN_KIND, project['id']))


def _directors(runs, script_id=None):
    found = [row for row in runs
             if (row.data.get('request') or {}).get('script_document_id')
             and row.status != 'abandoned']
    if script_id is not None:
        found = [row for row in found
                 if (row.data.get('request') or {}).get('script_document_id') == script_id]
    return found


def _adopted_revision(client, script_id):
    return ok(client, 'GET', '/documents/%s' % script_id)['revision']


def _start_director(client, project, episode_id, script_id, revision, conversation, request_id):
    return _mcp(client, '/director-run/start', {
        'project_id': project['id'], 'episode_id': episode_id,
        'script_document_id': script_id, 'revision': revision,
        'conversation': conversation, 'request_id': request_id})['data']


def _status(client, project, conversation):
    return _mcp(client, '/query', {'action': 'workflow_status', 'resource': 'workflow_status',
                                   'project_id': project['id'],
                                   'conversation': conversation})['data']


def test_overview_lists_all_runs_with_adopted_versions(client):
    _register_rules(client)
    _script_rule(client)
    project, source = _project_source(client, '主控台总览', 4)
    episode = _episode(client, project, 1)
    script_id = _make_script(client, project, episode['id'], source, 1, 2, 1)
    _mcp(client, '/write', {'action': 'set_serial_plan', 'project_id': project['id'],
                            'script_target': 2, 'downstream_target': 1,
                            'conversation': 'cov-console'})
    _adopt_flow(client, project, episode['id'], script_id, 'cov-console')
    status = _status(client, project, 'cov-console')
    runs = {row['run_id']: row for row in status['runs']}
    assert len(runs) == 3, status['runs']
    adopted = next(row for row in runs.values() if row['raw_status'] == 'released')
    assert adopted['stage'] == '写剧本' and adopted['adopted_revision'] == 1, adopted
    assert adopted['stale'] is False and adopted['current_task'] is None
    scripts = [row for row in runs.values()
               if row['stage'] == '写剧本' and row['raw_status'] == 'running']
    assert len(scripts) == 1 and scripts[0]['current_task'], scripts
    directors = [row for row in runs.values() if row['stage'] == '导演设计']
    assert len(directors) == 1 and directors[0]['raw_status'] == 'running', directors
    assert all(row['waiting_on'] is None for row in runs.values())
    assert status['serial']['current_episode'] == 1, status['serial']


def test_abandon_previews_skips_rebuild_and_rejects_released(client):
    _register_rules(client)
    _script_rule(client)
    project, source = _project_source(client, '主控台叫停', 4)
    episode = _episode(client, project, 1)
    script_id = _make_script(client, project, episode['id'], source, 1, 2, 1)
    _mcp(client, '/write', {'action': 'set_serial_plan', 'project_id': project['id'],
                            'script_target': 2, 'downstream_target': 1,
                            'conversation': 'cov-abandon'})
    _adopt_flow(client, project, episode['id'], script_id, 'cov-abandon')
    director = _directors(_runs(client, project))[0]
    preview = _mcp(client, '/write', {'action': 'abandon_run', 'project_id': project['id'],
                                      'run_id': director.id, 'conversation': 'cov-abandon',
                                      'reason': '导演方向不对', 'preview_only': True})['data']
    assert preview['preview'] is True and preview['status'] == 'running', preview
    assert '跳过' in (preview['impact']['serial_plan_effect'] or ''), preview['impact']
    done = _mcp(client, '/write', {'action': 'abandon_run', 'project_id': project['id'],
                                   'run_id': director.id, 'conversation': 'cov-abandon',
                                   'reason': '导演方向不对'})['data']
    assert done['status'] == 'abandoned', done
    assert done['abandoned']['reason'] == '导演方向不对'
    assert done['skipped_downstream'] == [1], done
    # 连写不再自动重建第 1 集导演；第 2 集采用后计划直接结束。
    episodes = _episodes(client, project)
    second = _make_script(client, project, episodes[2].id, source, 3, 4, 2)
    _adopt_flow(client, project, episodes[2].id, second, 'cov-abandon')
    assert _directors(_runs(client, project)) == []
    status = _status(client, project, 'cov-abandon')
    assert status['serial']['status'] == 'done', status['serial']
    # 已放行的不能叫停，只能重跑；跨对话动不了。
    adopted = next(row for row in _runs(client, project)
                   if row.status == 'released')
    bad = client.post('/api/drama-mcp/write', json={
        'action': 'abandon_run', 'project_id': project['id'], 'run_id': adopted.id,
        'conversation': 'cov-abandon', 'reason': '试试'})
    assert bad.json().get('isError'), bad.text
    bad = client.post('/api/drama-mcp/write', json={
        'action': 'abandon_run', 'project_id': project['id'], 'run_id': director.id,
        'conversation': 'other-chat', 'reason': '试试'})
    assert bad.json().get('isError'), bad.text


def test_rerun_script_wait_new_pauses_downstream(client):
    _register_rules(client)
    _script_rule(client)
    project, source = _project_source(client, '主控台重跑等新版', 6)
    episode = _episode(client, project, 1)
    script_id = _make_script(client, project, episode['id'], source, 1, 2, 1)
    _adopt_flow(client, project, episode['id'], script_id, 'cov-wait')
    _start_director(client, project, episode['id'], script_id, _adopted_revision(client, script_id),
                    'cov-wait', 'd-wait')
    # 下游怎么办必须二选一，不猜。
    bad = client.post('/api/drama-mcp/write', json={
        'action': 'rerun_stage', 'project_id': project['id'], 'episode_no': 1,
        'stage': '写剧本', 'conversation': 'cov-wait', 'reason': '重写'})
    assert bad.json().get('isError'), bad.text
    rerun = _mcp(client, '/write', {'action': 'rerun_stage', 'project_id': project['id'],
                                    'episode_no': 1, 'stage': '写剧本',
                                    'downstream': 'wait_new', 'conversation': 'cov-wait',
                                    'reason': '第一版不行，重写'})['data']
    assert rerun['supersedes'], rerun
    assert rerun['run_id'] != rerun['supersedes'], rerun
    assert [item['action'] for item in rerun['downstream']] == ['paused_wait_new']
    director = _directors(_runs(client, project), script_id)[0]
    assert director.status == 'paused', director.status
    assert (director.data.get('waiting_on') or {}).get('run_id') == rerun['run_id']
    status = _status(client, project, 'cov-wait')
    view = next(row for row in status['runs'] if row['run_id'] == director.id)
    assert view['status'] == '暂停' and '等第1集写剧本' in (view['waiting_on'] or ''), view


def test_rerun_does_not_affect_unrelated_older_revision(client):
    _register_rules(client)
    _script_rule(client)
    project, source = _project_source(client, '主控台钉旧版', 6)
    episode = _episode(client, project, 1)
    script_id = _make_script(client, project, episode['id'], source, 1, 2, 1)
    # 导演先按第 1 版开工；剧本改到第 2 版后采用：导演拿的还是第 1 版，标过时。
    _start_director(client, project, episode['id'], script_id, 1, 'cov-pin', 'd-pin')
    current = ok(client, 'GET', '/documents/%s' % script_id)
    ok(client, 'POST', '/documents/%s/save' % script_id,
       {'version': current['version'], 'draft': '第一场（修订）。'})
    _adopt_flow(client, project, episode['id'], script_id, 'cov-pin')
    status = _status(client, project, 'cov-pin')
    director = next(row for row in status['runs'] if row['stage'] == '导演设计')
    assert director['stale'] is True, director
    rerun = _mcp(client, '/write', {'action': 'rerun_stage', 'project_id': project['id'],
                                    'episode_no': 1, 'stage': '写剧本',
                                    'downstream': 'keep_old', 'conversation': 'cov-pin',
                                    'reason': '再改一版剧本'})['data']
    # 旧修订已经过时，不属于本次重跑的采用版本，不联动。
    assert rerun['downstream'] == []
    with client.service.db.transaction() as db:
        row = db.get(Entity, _directors(_runs(client, project), script_id)[0].id)
        assert row.data['adopted']['revision'] == 1
        assert 'pinned_to' not in row.data
    status = _status(client, project, 'cov-pin')
    director = next(row for row in status['runs'] if row['stage'] == '导演设计')
    assert director['raw_status'] == 'running' and director['stale'] is True, director


def test_rerun_without_source_reports_missing(client):
    _register_rules(client)
    _script_rule(client)
    project, source = _project_source(client, '主控台缺料', 4)
    episode = _episode(client, project, 1)
    script_id = _make_script(client, project, episode['id'], source, 1, 2, 1)
    _adopt_flow(client, project, episode['id'], script_id, 'cov-miss')
    ok(client, 'DELETE', '/source-documents/%s' % source['id'])
    before = len(_runs(client, project))
    waiting = _mcp(client, '/write', {'action': 'rerun_stage', 'project_id': project['id'],
                                      'episode_no': 1, 'stage': '写剧本',
                                      'downstream': 'wait_new', 'conversation': 'cov-miss',
                                      'reason': '重写'})['data']
    assert waiting['status'] == 'waiting' and waiting['missing'], waiting
    assert len(_runs(client, project)) == before


def test_rerun_script_rewind_pauses_serial_plan(client):
    _register_rules(client)
    _script_rule(client)
    project, source = _project_source(client, '主控台倒退', 6)
    episode = _episode(client, project, 1)
    script_id = _make_script(client, project, episode['id'], source, 1, 2, 1)
    _mcp(client, '/write', {'action': 'set_serial_plan', 'project_id': project['id'],
                            'script_target': 2, 'downstream_target': 1,
                            'conversation': 'cov-rewind'})
    _adopt_flow(client, project, episode['id'], script_id, 'cov-rewind')
    rerun = _mcp(client, '/write', {'action': 'rerun_stage', 'project_id': project['id'],
                                    'episode_no': 1, 'stage': '写剧本',
                                    'downstream': 'wait_new', 'conversation': 'cov-rewind',
                                    'reason': '第一集重写'})['data']
    assert rerun['run_id'], rerun
    assert rerun['plan'] is not None and '倒退' in rerun['plan'], rerun
    status = _status(client, project, 'cov-rewind')
    assert status['serial']['status'] == 'paused', status['serial']


def test_rerun_pins_same_adopted_revision(client):
    _register_rules(client)
    _script_rule(client)
    project, source = _project_source(client, '同版继续', 6)
    episode = _episode(client, project, 1)
    sid = _make_script(client, project, episode['id'], source, 1, 2, 1)
    _adopt_flow(client, project, episode['id'], sid, 'same-version')
    revision = _adopted_revision(client, sid)
    _start_director(client, project, episode['id'], sid, revision, 'same-version', 'pin')
    result = _mcp(client, '/write', {'action':'rerun_stage','project_id':project['id'],'episode_no':1,
                        'stage':'写剧本','downstream':'keep_old','conversation':'same-version','reason':'修改'})['data']
    assert [r['action'] for r in result['downstream']] == ['pinned_keep_old']
    with client.service.db.transaction() as db:
        director = db.get(Entity, result['downstream'][0]['run_id'])
        assert director.status == 'running' and director.data['pinned_to']['revision'] == revision
