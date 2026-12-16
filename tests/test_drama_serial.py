"""多集连写：定目标、同一写手自动开下一集、到集进下游、有问题暂停。"""
from backend.database import Entity
from backend.drama.pipeline import load_pipeline
from backend.drama.pipeline_runs import RUN_KIND, SERIAL_PLAN_KIND
from test_core import client  # noqa: F401
from test_drama_v12 import _rule, ok


def _register_rules(client):
    definition = load_pipeline().export()
    director = definition['director']
    stage_ids = [director[key] for key in ('ideas', 'analysis', 'design', 'review')]
    stage_ids += [director['artistic'][key] for key in ('explore', 'text')]
    script_review = next(item for item in definition['steps']
                         if item['id'] == definition['production']['script']['review'])
    script_write = next(item for item in definition['steps']
                        if item['id'] == definition['production']['script']['step'])
    steps = [step for step in definition['steps']
             if step['id'] in stage_ids or step['id'] in (script_review['id'], script_write['id'])]
    with client.service.db.transaction() as db:
        existing = {row.data.get('title') for row in client.service.db.list(db, 'drama_knowledge_item')}
        for step in steps:
            for title in dict.fromkeys(step['rules']):
                if title in existing:
                    continue
                existing.add(title)
                client.service.db.add(
                    db, 'drama_knowledge_item',
                    {'kind': 'rule', 'title': title,
                     'body': '## 1 全局说明\n\n### 1.6 基础正确性\n查事实。'
                             if step['role'] == '审核' else '# %s\n执行本项。' % title})


def _review_model(client):
    project = ok(client, 'POST', '/projects', {'name': '连写剧'})
    source = ok(client, 'POST', '/projects/%s/source-documents' % project['id'], {
        'title': '原文', 'body': '第一行\n第二行\n第三行\n第四行'})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'],
                 {'no': 1, 'title': '第01集'})
    with client.service.db.transaction() as db:
        script = client.service.db.add(db, 'drama_document', {
            'project_id': project['id'], 'episode_id': episode['id'], 'scope': 'episode',
            'type': 'script', 'title': '第01集剧本', 'draft': '第一场。', 'revision': 1,
            'adopted_source': {'document_id': source['id'], 'revision': 1, 'start': 1, 'end': 2},
        }, 'draft', parent=episode['id'])
        script_id = script.id
    return project, episode, source, script_id


def _mcp(client, path, payload):
    response = client.post('/api/drama-mcp' + path, json=payload)
    assert response.status_code == 200, (path, response.text)
    return response.json()


def _make_script(client, project, episode_id, source, start, end, no):
    with client.service.db.transaction() as db:
        script = client.service.db.add(db, 'drama_document', {
            'project_id': project['id'], 'episode_id': episode_id, 'scope': 'episode',
            'type': 'script', 'title': '第%02d集剧本' % no, 'draft': '第一场。', 'revision': 1,
            'adopted_source': {'document_id': source['id'], 'revision': 1,
                                'start': start, 'end': end},
        }, 'draft', parent=episode_id)
        return script.id


def _adopt_flow(client, project, episode_id, script_id, conversation='cov-serial',
                author='serial-author'):
    submitted = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode_id,
        'stage': '写剧本', 'document_id': script_id})
    run = _mcp(client, '/director-run/start', {
        'stage': 'adopted_review', 'review_request_id': submitted['review_request_id'],
        'author_session_id': author, 'conversation': conversation})['data']
    assert run['status'] == 'running', run

    def active():
        view = _mcp(client, '/director-run/%s/snapshot' % run['run_id'],
                    {'conversation': conversation})['data']
        return view['active']

    review_task = active()[0]
    packet = _mcp(client, '/director-run/%s/claim' % run['run_id'],
                  {'conversation': conversation, 'task_id': review_task['task_id']})['data']
    clause = packet.get('clause') or {}
    verdict = {'clause': clause.get('number', clause.get('id')), 'verdict': 'issues',
               'issues': [{'location': '第一场', 'evidence': '对白', 'change': '改一句'}],
               'reason': '有一处对白要改。'}
    first = _mcp(client, '/director-run/%s/submit' % run['run_id'], {
        'conversation': conversation, 'task_id': packet['task_id'], 'agent': packet['agent'],
        'result': verdict})['data']
    # 同一交稿重交返回同一回执，不重复推进。
    again = _mcp(client, '/director-run/%s/submit' % run['run_id'], {
        'conversation': conversation, 'task_id': packet['task_id'], 'agent': packet['agent'],
        'result': verdict})['data']
    assert again['receipt_id'] == first['receipt_id'], (first, again)
    release_tasks = active()
    assert release_tasks, release_tasks
    release = _mcp(client, '/director-run/%s/claim' % run['run_id'],
                   {'conversation': conversation,
                    'task_id': release_tasks[0]['task_id']})['data']
    assert release['phase'] == 'production_release', release
    issue_ids = [item['id'] for item in release.get('issues', [])]
    _mcp(client, '/director-run/%s/submit' % run['run_id'], {
        'conversation': conversation, 'task_id': release['task_id'], 'agent': release['agent'],
        'result': {'candidate': {'body': '第一场（修订）。'},
                   'resolutions': {iid: '已修正' for iid in issue_ids},
                   'self_checked': True}})
    done = _mcp(client, '/director-run/%s/snapshot' % run['run_id'],
                {'conversation': conversation})['data']
    assert done['status'] == 'released', done
    return done


def _adopt_first_script(client, project, episode, script_id, conversation='cov-serial'):
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'],
                   'scope': ['通用'], 'body': '规则正文。'})
    ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script_id})
    return _adopt_flow(client, project, episode['id'], script_id, conversation)


def test_serial_plan_writes_next_episode_and_downstream(client):
    _register_rules(client)
    project, episode, source, script_id = _review_model(client)
    plan = _mcp(client, '/write', {
        'action': 'set_serial_plan', 'project_id': project['id'],
        'script_target': 2, 'downstream_target': 1, 'conversation': 'cov-serial'})['data']
    assert plan['serial']['status'] == 'active', plan
    assert plan['serial']['script_target'] == 2
    run = _adopt_first_script(client, project, episode, script_id)
    assert run['status'] == 'released', run

    with client.service.db.transaction() as db:
        episodes = {row.data['no']: row for row in client.service.db.list(db, 'drama_episode', project['id'])
                    if row.status != 'deleted'}
        assert 2 in episodes, sorted(episodes)
        ep2 = episodes[2]
        runs = list(client.service.db.list(db, RUN_KIND, project['id']))
    # 下一集剧本轮已自动开工，且是同一写手，从上一集结束处往后写
    script_runs = [row for row in runs
                   if (row.data.get('production_stage') == 'script'
                       and (row.data.get('request') or {}).get('episode_id') == ep2.id)]
    assert len(script_runs) == 1, [row.id for row in runs]
    assert script_runs[0].data['agents']['production'] == 'serial-author'
    assert {x['kind'] for x in run['started']} == {'script', 'director'}
    previous = script_runs[0].data['inputs']['previous_episode']
    assert previous['document_id'] == script_id and previous['ending']
    assert previous['revision'] == run['documents']['reviewed_work']['revision']
    assert script_runs[0].data['request']['start'] == 3, script_runs[0].data['request']
    # 本集导演轮已自动开工
    director_runs = [row for row in runs
                     if (row.data.get('request') or {}).get('script_document_id') == script_id]
    assert director_runs, [row.id for row in runs]
    # 进度可在流程状态里看到
    status = _mcp(client, '/query', {'action': 'workflow_status', 'resource': 'workflow_status',
                                   'project_id': project['id']})['data']
    assert status['serial']['current_episode'] == 1, status['serial']
    assert status['serial']['script_target'] == 2


def test_document_declares_adopted_source(client):
    """MCP 建稿/传稿可声明采用出处，平台核对后存入，供连写自动续集。"""
    project = ok(client, 'POST', '/projects', {'name': '出处声明剧'})
    source = ok(client, 'POST', '/projects/%s/source-documents' % project['id'], {
        'title': '原文', 'body': '第一行\n第二行\n第三行\n第四行'})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'],
                 {'no': 1, 'title': '第01集'})
    base = {'project_id': project['id'], 'scope': 'episode', 'episode_id': episode['id'],
            'type': 'script', 'title': '第01集剧本'}
    doc = ok(client, 'POST', '/documents', {
        **base, 'adopted_source': {'document_id': source['id'], 'revision': 1,
                                   'start': 1, 'end': 2}})
    assert doc['adopted_source'] == {'document_id': source['id'], 'revision': 1,
                                     'start': 1, 'end': 2}, doc
    bad = client.post('/api/drama/documents', json={
        **base, 'adopted_source': {'document_id': source['id'], 'revision': 1,
                                   'start': 3, 'end': 2}})
    assert bad.status_code == 400, bad.text
    assert bad.json()['error']['code'] == 'INVALID_ARGUMENT'
    assert bad.json()['error']['field'] == 'adopted_source'
    written = ok(client, 'POST', '/documents/%s/save' % doc['id'], {
        'version': doc['version'], 'draft': '第一场改。',
        'adopted_source': {'document_id': source['id'], 'revision': 1,
                           'start': 1, 'end': 4}})
    assert written['adopted_source']['end'] == 4, written


def test_serial_plan_validation_and_stop(client):
    project = ok(client, 'POST', '/projects', {'name': '连写校验'})
    bad = client.post('/api/drama-mcp/write', json={
        'action': 'set_serial_plan', 'project_id': project['id'],
        'conversation': 'cov-serial'})
    assert bad.status_code == 200 and bad.json().get('isError'), bad.text
    bad = client.post('/api/drama-mcp/write', json={
        'action': 'set_serial_plan', 'project_id': project['id'],
        'script_target': 2, 'downstream_target': 5, 'conversation': 'cov-serial'})
    assert bad.json().get('isError'), bad.text
    plan = _mcp(client, '/write', {
        'action': 'set_serial_plan', 'project_id': project['id'],
        'script_target': 2, 'conversation': 'cov-serial'})['data']
    assert plan['serial']['downstream_target'] == 0, plan
    stopped = _mcp(client, '/write', {
        'action': 'set_serial_plan', 'project_id': project['id'],
        'conversation': 'cov-serial', 'stop': True})['data']
    assert stopped['serial']['status'] == 'done', stopped


def _serial_runs(client, project):
    with client.service.db.transaction() as db:
        return list(client.service.db.list(db, RUN_KIND, project['id']))


def test_serial_plan_chains_three_episodes_to_done(client):
    _register_rules(client)
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'],
                   'scope': ['通用'], 'body': '规则正文。'})
    project = ok(client, 'POST', '/projects', {'name': '连写三集'})
    source = ok(client, 'POST', '/projects/%s/source-documents' % project['id'], {
        'title': '原文', 'body': '\n'.join('第%d行' % index for index in range(1, 9))})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'],
                 {'no': 1, 'title': '第01集'})
    script_id = _make_script(client, project, episode['id'], source, 1, 2, 1)
    plan = _mcp(client, '/write', {
        'action': 'set_serial_plan', 'project_id': project['id'],
        'script_target': 3, 'downstream_target': 1, 'conversation': 'cov-chain'})['data']
    assert plan['serial']['status'] == 'active', plan
    _adopt_flow(client, project, episode['id'], script_id, 'cov-chain')
    with client.service.db.transaction() as db:
        episodes = {row.data['no']: row for row in client.service.db.list(db, 'drama_episode', project['id'])
                    if row.status != 'deleted'}
    assert sorted(episodes) == [1, 2], sorted(episodes)
    second = _make_script(client, project, episodes[2].id, source, 3, 4, 2)
    _adopt_flow(client, project, episodes[2].id, second, 'cov-chain')
    with client.service.db.transaction() as db:
        episodes = {row.data['no']: row for row in client.service.db.list(db, 'drama_episode', project['id'])
                    if row.status != 'deleted'}
    assert sorted(episodes) == [1, 2, 3], sorted(episodes)
    third = _make_script(client, project, episodes[3].id, source, 5, 6, 3)
    _adopt_flow(client, project, episodes[3].id, third, 'cov-chain')
    # 到目标后计划结束，不再建第 4 集；下游只到第 1 集，第 2、3 集不进导演。
    runs = _serial_runs(client, project)
    directors = [row for row in runs
                 if (row.data.get('request') or {}).get('script_document_id')]
    assert len(directors) == 1, [row.id for row in runs]
    status = _mcp(client, '/query', {'action': 'workflow_status', 'resource': 'workflow_status',
                                     'project_id': project['id']})['data']
    assert status['serial']['status'] == 'done', status['serial']
    assert status['serial']['current_episode'] == 3, status['serial']
    with client.service.db.transaction() as db:
        episodes = {row.data['no']: row for row in client.service.db.list(db, 'drama_episode', project['id'])
                    if row.status != 'deleted'}
    assert sorted(episodes) == [1, 2, 3], sorted(episodes)


def test_serial_plan_pauses_without_source_and_retarget_continues(client):
    _register_rules(client)
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'],
                   'scope': ['通用'], 'body': '规则正文。'})
    project = ok(client, 'POST', '/projects', {'name': '连写断料'})
    source = ok(client, 'POST', '/projects/%s/source-documents' % project['id'], {
        'title': '原文', 'body': '第一行\n第二行'})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'],
                 {'no': 1, 'title': '第01集'})
    with client.service.db.transaction() as db:
        script = client.service.db.add(db, 'drama_document', {
            'project_id': project['id'], 'episode_id': episode['id'], 'scope': 'episode',
            'type': 'script', 'title': '第01集剧本', 'draft': '第一场。', 'revision': 1,
        }, 'draft', parent=episode['id'])
        script_id = script.id
    _mcp(client, '/write', {
        'action': 'set_serial_plan', 'project_id': project['id'],
        'script_target': 2, 'conversation': 'cov-pause'})
    _adopt_flow(client, project, episode['id'], script_id, 'cov-pause')
    status = _mcp(client, '/query', {'action': 'workflow_status', 'resource': 'workflow_status',
                                     'project_id': project['id']})['data']
    assert status['serial']['status'] == 'paused', status['serial']
    assert '出处' in status['serial']['reason'], status['serial']


def test_serial_plan_retarget_continues_from_breakpoint(client):
    _register_rules(client)
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'],
                   'scope': ['通用'], 'body': '规则正文。'})
    project = ok(client, 'POST', '/projects', {'name': '连写改目标'})
    source = ok(client, 'POST', '/projects/%s/source-documents' % project['id'], {
        'title': '原文', 'body': '\n'.join('第%d行' % index for index in range(1, 7))})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'],
                 {'no': 1, 'title': '第01集'})
    script_id = _make_script(client, project, episode['id'], source, 1, 2, 1)
    _mcp(client, '/write', {
        'action': 'set_serial_plan', 'project_id': project['id'],
        'script_target': 1, 'conversation': 'cov-retarget'})
    _adopt_flow(client, project, episode['id'], script_id, 'cov-retarget')
    status = _mcp(client, '/query', {'action': 'workflow_status', 'resource': 'workflow_status',
                                     'project_id': project['id']})['data']
    assert status['serial']['status'] == 'done', status['serial']
    # 改目标即时生效：目标放宽后按当前进度补齐，第 2 集自动建集开工。
    plan = _mcp(client, '/write', {
        'action': 'set_serial_plan', 'project_id': project['id'],
        'script_target': 2, 'conversation': 'cov-retarget'})['data']
    assert plan['serial']['status'] == 'active', plan
    with client.service.db.transaction() as db:
        episodes = {row.data['no']: row for row in client.service.db.list(db, 'drama_episode', project['id'])
                    if row.status != 'deleted'}
        runs = list(client.service.db.list(db, RUN_KIND, project['id']))
    assert 2 in episodes, sorted(episodes)
    assert [row for row in runs
            if (row.data.get('production_stage') == 'script'
                and (row.data.get('request') or {}).get('episode_id') == episodes[2].id)], \
        [row.id for row in runs]


def test_production_release_triggers_serial_chain(client):
    """生产轮放行写剧本同样触发串链：不用走采用评审也自动开下一集与导演。"""
    _register_rules(client)
    project, episode, source, script_id = _review_model(client)
    runs = client.app.state.stage_reviews.harness_reviews
    with client.service.db.transaction() as db:
        client.service.db.add(db, RUN_KIND, {
            'production_stage': 'script', 'conversation': 'cov-chain',
            'request': {'project_id': project['id'], 'episode_id': episode['id']},
            'adopted': {'document_id': source['id'], 'revision': 1, 'start': 1, 'end': 2},
            'agents': {'production': 'chain-author'},
            'documents': {'script': {'id': script_id, 'revision': 1}},
            'tasks': []}, 'released', parent=project['id'], id='drama-pipeline-chain-s1')
        client.service.db.add(db, SERIAL_PLAN_KIND, {
            'script_target': 2, 'downstream_target': 1, 'conversation': 'cov-chain',
            'reason': '', 'skipped_downstream': []}, 'active', parent=project['id'],
            id='drama-serial-%s' % project['id'])
        row = db.get(Entity, 'drama-pipeline-chain-s1')
        runs._maybe_continue_serial(db, row, row.data, 'released')
    with client.service.db.transaction() as db:
        rows = list(client.service.db.list(db, RUN_KIND, project['id']))
        episodes = {row.data['no']: row for row in client.service.db.list(db, 'drama_episode', project['id'])
                    if row.status != 'deleted'}
        plan = runs.serial_plan(db, project['id'])
    assert plan.status == 'active' and plan.data['current_episode'] == 1, plan.data
    assert 2 in episodes, sorted(episodes)
    scripts = [row for row in rows
               if (row.data.get('production_stage') == 'script'
                   and (row.data.get('request') or {}).get('episode_id') == episodes[2].id)]
    assert len(scripts) == 1 and scripts[0].status == 'running', [row.id for row in rows]
    directors = [row for row in rows
                 if (row.data.get('request') or {}).get('script_document_id') == script_id]
    assert len(directors) == 1 and directors[0].status == 'running', [row.id for row in rows]


def test_serial_uses_published_breakpoint_and_per_script_director_id(client):
    """串链起点以发布产物记的实际消费断点为准；不同剧本稿各起各的导演轮，不共用轮号。"""
    _register_rules(client)
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'],
                   'scope': ['通用'], 'body': '规则正文。'})
    project = ok(client, 'POST', '/projects', {'name': '连写断点'})
    source = ok(client, 'POST', '/projects/%s/source-documents' % project['id'], {
        'title': '原文', 'body': '\n'.join('第%d行' % index for index in range(1, 111))})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'],
                 {'no': 1, 'title': '第01集'})
    with client.service.db.transaction() as db:
        old = client.service.db.add(db, 'drama_document', {
            'project_id': project['id'], 'episode_id': episode['id'], 'scope': 'episode',
            'type': 'script', 'title': '旧稿', 'draft': '第一场。', 'revision': 1}, 'draft', parent=episode['id'])
        new = client.service.db.add(db, 'drama_document', {
            'project_id': project['id'], 'episode_id': episode['id'], 'scope': 'episode',
            'type': 'script', 'title': '第01集剧本', 'draft': '第一场。', 'revision': 1,
            'adopted_source': {'document_id': source['id'], 'revision': 1, 'start': 5, 'end': 102},
            'source_next_start': 103}, 'draft', parent=episode['id'])
        client.service.db.add(db, RUN_KIND, {
            'request': {'script_document_id': old.id}, 'tasks': []}, 'released',
            parent=project['id'], id='drama-pipeline-old-director')
        client.service.db.add(db, RUN_KIND, {
            'production_stage': 'script', 'conversation': 'cov-break',
            'request': {'project_id': project['id'], 'episode_id': episode['id']},
            'adopted': {'document_id': source['id'], 'revision': 1, 'start': 5, 'end': 334},
            'agents': {'production': 'chain-author'},
            'documents': {'script': {'id': new.id, 'revision': 1}},
            'tasks': []}, 'released', parent=project['id'], id='drama-pipeline-chain-s1')
    plan = _mcp(client, '/write', {
        'action': 'set_serial_plan', 'project_id': project['id'],
        'script_target': 2, 'downstream_target': 1,
        'conversation': 'cov-break'})['data']
    assert plan['serial']['status'] == 'active', plan
    with client.service.db.transaction() as db:
        rows = list(client.service.db.list(db, RUN_KIND, project['id']))
        episodes = {row.data['no']: row for row in client.service.db.list(db, 'drama_episode', project['id'])
                    if row.status != 'deleted'}
    assert 2 in episodes, sorted(episodes)
    scripts = [row for row in rows
               if (row.data.get('production_stage') == 'script'
                   and (row.data.get('request') or {}).get('episode_id') == episodes[2].id)]
    assert len(scripts) == 1 and scripts[0].status == 'running', [row.id for row in rows]
    assert scripts[0].data['request']['start'] == 103, scripts[0].data['request']
    directors = [row for row in rows
                 if (row.data.get('request') or {}).get('script_document_id') == new.id]
    assert len(directors) == 1 and directors[0].status == 'running', [row.id for row in rows]
