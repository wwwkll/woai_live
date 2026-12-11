"""短剧队列、导出包和参考库接口的最小回归。"""
from test_core import client  # noqa: F401  pytest 复用隔离客户端

from backend.database import Entity
from backend.drama import export as drama_export


def ok(response):
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload.get('ok'), payload
    return payload['data']


def base(client):
    project = ok(client.post('/api/drama/projects', json={'name': '运行时短剧'}))
    episode = ok(client.post('/api/drama/projects/%s/episodes' % project['id'],
                             json={'no': 1, 'title': '第01集'}))
    segment = ok(client.post('/api/drama/episodes/%s/segments' % episode['id'],
                             json={'no': 1, 'duration': 5, 'intro': '第一段'}))
    prompt = ok(client.post('/api/drama/segments/%s/prompts' % segment['id'],
                            json={'pid': 'A', 'intro': '单人', 'prompt': '第一行\n第二行'}))
    ok(client.post('/api/drama/segments/%s/select-prompt' % segment['id'], json={'pid': 'A'}))
    return project, episode, segment, prompt


def test_generation_queue_enqueue_and_cancel(client):
    client.app.state.drama_queue.config['enabled'] = True
    project, episode, segment, prompt = base(client)
    job = ok(client.post('/api/drama/segments/%s/generate' % segment['id'], json={}))
    assert job['status'] == 'queued'
    assert client.app.state.drama_queue.active_hint is True
    assert client.app.state.drama_queue.wake.is_set()
    snapshot = ok(client.get('/api/drama/queue'))
    assert [item['id'] for item in snapshot['queued']] == [job['id']]
    assert snapshot['mode'] == 'DRAMA'
    with client.service.lock, client.service.db.transaction() as db:
        row = db.get(Entity, prompt['id'])
        client.service.db.change(row, {**row.data, 'video_status': 'generating'})
    cancelled = ok(client.post('/api/drama/queue/%s/cancel' % job['id']))
    assert cancelled['id'] == job['id']
    prompts = ok(client.get('/api/drama/segments/%s/prompts' % segment['id']))
    assert prompts[0].get('video_status') == 'draft'


def test_mcp_generation_queue_actions(client):
    client.app.state.drama_queue.config['enabled'] = True
    project, episode, segment, prompt = base(client)
    snapshot = ok(client.post('/api/drama-mcp/query',
                              json={'action': 'list', 'resource': 'generation_queue'}))
    assert snapshot['mode'] in ('IDLE', 'DRAMA')
    job = ok(client.post('/api/drama-mcp/write',
                         json={'action': 'submit_generation', 'segment_id': segment['id']}))
    # 新链路：生成提交先走 Harness 交接（独立审核一轮），不再直接进生成队列。
    assert job['status'] == 'awaiting_harness', job
    assert job['review_request_id'], job
    cancelled = client.post('/api/drama-mcp/write',
                            json={'action': 'cancel_generation', 'job_id': 'missing-job'})
    assert cancelled.status_code == 200 and cancelled.json().get('isError'), cancelled.text


def test_unknown_job_times_out_and_releases_queue(client, monkeypatch):
    """远端日志已丢失的未知任务超过总期限后应失败，不能永久占住当前位。"""
    from backend.drama import queue as drama_queue
    client.app.state.drama_queue.config['enabled'] = True
    _, _, segment, _ = base(client)
    job = ok(client.post('/api/drama/segments/%s/generate' % segment['id'], json={}))
    queue = client.app.state.drama_queue
    with client.service.lock, client.service.db.transaction() as db:
        row = db.get(Entity, job['id'])
        client.service.db.change(row, {
            **row.data, 'remote_prompt_id': 'remote-lost',
            'submitted_at': 1.0}, 'unknown')
        current = drama_queue._job_data(row)
    monkeypatch.setattr(queue.remote, 'queue',
                        lambda: {'queue_running': [], 'queue_pending': []})
    monkeypatch.setattr(queue.remote, 'history', lambda prompt_id: {})
    assert queue.watch(current) is True
    with client.service.lock, client.service.db.transaction() as db:
        assert db.get(Entity, job['id']).status == 'failed'
    assert queue.active_job is None


def test_snapshot_keeps_dirty_when_change_happens_during_build(client, monkeypatch):
    """重建期间发生入队等变化时，下一次快照仍要刷新，不能丢掉这次变化。"""
    queue = client.app.state.drama_queue
    original = queue._build_snapshot

    def build():
        queue.cache_dirty = True
        return original()

    queue.cache_dirty = True
    monkeypatch.setattr(queue, '_build_snapshot', build)
    queue.snapshot()
    assert queue.cache_dirty is True
    monkeypatch.setattr(queue, '_build_snapshot', original)
    queue.snapshot()
    assert queue.cache_dirty is False


def test_export_package_without_videos(client, tmp_path, monkeypatch):
    monkeypatch.setattr(drama_export, 'EXPORT_ROOT', tmp_path / 'exports')
    project, episode, segment, prompt = base(client)
    result = drama_export.export_episode(client.service, episode['id'])
    assert result['clips'] == 0
    assert result['missing'][0]['segment_no'] == 1
    assert result['path'].endswith('.zip')
    assert __import__('pathlib').Path(result['path']).is_file()


def test_job_context_snapshot_is_frozen(client):
    client.app.state.drama_queue.config['enabled'] = True
    project, episode, segment, prompt = base(client)
    ok(client.put('/api/drama/projects/%s' % project['id'],
                  json={'version': project['version'], 'style': '喜剧'}))
    rule = ok(client.post('/api/drama/knowledge', json={
        'kind': 'rule', 'title': '编剧要求', 'body': '旧规则',
        'tasks': ['写剧本'], 'read': 'full'}))
    category_rule = ok(client.post('/api/drama/knowledge', json={
        'kind': 'rule', 'title': '喜剧规则', 'body': '喜剧正文',
        'scope_mode': 'categories', 'categories': ['喜剧'],
        'tasks': ['写剧本'], 'read': 'full'}))
    other_rule = ok(client.post('/api/drama/knowledge', json={
        'kind': 'rule', 'title': '文艺规则', 'body': '文艺正文',
        'scope_mode': 'categories', 'categories': ['文艺'],
        'tasks': ['写剧本'], 'read': 'full'}))
    document = ok(client.post('/api/drama/documents', json={
        'project_id': project['id'], 'type': 'setting', 'title': '人设',
        'draft': '旧人设'}))
    job = ok(client.post('/api/drama/segments/%s/generate' % segment['id'], json={}))
    with client.service.lock, client.service.db.transaction() as db:
        from backend.database import Entity
        snapshot = db.get(Entity, job['id']).data['context_snapshot']
    assert snapshot['documents'][0]['id'] == document['id']
    titles = {item['title'] for item in snapshot['knowledge']}
    assert '编剧要求' in titles and '喜剧规则' in titles
    assert '文艺规则' not in titles
    assert snapshot['rule_set']['version']
    ok(client.put('/api/drama/knowledge/%s' % rule['id'],
                  json={'version': rule['version'], 'revision': rule['revision'],
                        'body': '新规则'}))
    with client.service.lock, client.service.db.transaction() as db:
        from backend.database import Entity
        frozen = db.get(Entity, job['id']).data['context_snapshot']
    assert next(item for item in frozen['knowledge'] if item['id'] == rule['id'])['body'] == '旧规则'
    ok(client.post('/api/drama/queue/%s/cancel' % job['id']))


def test_export_lists_unsecondpassed_and_pass2_auto_adopts(client, tmp_path, monkeypatch):
    monkeypatch.setattr(drama_export, 'EXPORT_ROOT', tmp_path / 'exports')
    project, episode, segment, prompt = base(client)
    with client.service.lock, client.service.db.transaction() as db:
        from backend.database import Entity
        row = db.get(Entity, prompt['id'])
        client.service.db.change(row, {**row.data, 'videos': [
            {'asset_id': 'pass1-old', 'stage': 'pass1', 'media_key': '', 'filename': ''}]})
    from backend.drama import queue as drama_queue
    adopted = drama_queue._adopt_pass2
    with client.service.lock, client.service.db.transaction() as db:
        from backend.database import Entity
        client.service.db.add(db, 'drama_timeline', {'clips': {segment['id']: {
            'asset_id': 'pass1-old', 'stage': 'pass1', 'filename': '', 'in': 0,
            'out': 5, 'adopted': True}}}, 'active', id='timeline-' + episode['id'],
            parent=episode['id'])
        changed = adopted(client.service, db, {
            'episode_id': episode['id'], 'segment_id': segment['id']},
            {'asset_id': 'pass2-new', 'stage': 'pass2', 'filename': 'S01.mp4'})
        assert changed is True
        saved = db.get(Entity, 'timeline-' + episode['id']).data['clips'][segment['id']]
        assert saved['asset_id'] == 'pass2-new' and saved['previous_asset_id'] == 'pass1-old'
    result = drama_export.export_episode(client.service, episode['id'])
    assert result['unsecondpassed'][0]['segment_no'] == 1


def test_reference_cookie_validation_and_summary_edit(client, tmp_path, monkeypatch):
    from backend.drama import reference
    monkeypatch.setattr(reference, 'COOKIE_FILE', tmp_path / 'cookie.enc')
    monkeypatch.setattr(reference, 'COOKIE_KEY_FILE', tmp_path / 'cookie.key')
    missing = client.post('/api/drama/reference/tasks',
                          json={'mode': 'single', 'target': 'BV1n7EvzYEyn'})
    assert missing.status_code == 400
    assert missing.json()['error']['code'] == 'COOKIE_REQUIRED'
    bad = client.post('/api/drama/reference/tasks',
                      json={'mode': 'single', 'target': 'not-a-video', 'cookie': 'SESSDATA=x'})
    assert bad.status_code == 400
    summary = ok(client.post('/api/drama/reference/summaries',
                             json={'title': '开场结构', 'type': '故事情节',
                                   'body': '第一行\n第二行'}))
    edited = ok(client.put('/api/drama/reference/summaries/' + summary['id'],
                           json={'operation': 'replace_line', 'line_no': 1,
                                 'expected_line': '第一行', 'content': '改过的第一行'}))
    assert edited['body'] == '改过的第一行\n第二行'
