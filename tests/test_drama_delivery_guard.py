"""交付保护：只检查语义、分镜段落清单快照、正式稿完整性和嵌套六位编号。"""
import hashlib
import json
import pathlib
import tempfile
from types import SimpleNamespace

from sqlalchemy import select

from backend.database import Database, Entity
from backend.drama import mcp_api, pipeline_runs
from backend.drama.service import DramaError, DramaService
from backend.drama.short_ids import ShortIds
from test_core import client  # noqa: F401  pytest 复用隔离客户端


def call(client, tool, payload):
    response = client.post('/api/drama-mcp/' + tool, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def ok(client, tool, payload):
    data = call(client, tool, payload)
    assert not data.get('isError'), data
    return data['data']


def text_path(text, suffix='.md'):
    path = pathlib.Path(tempfile.mkdtemp()) / ('body' + suffix)
    path.write_text(text, encoding='utf-8')
    return str(path)


def mk(client, kind, data, parent=None, status='active', **kw):
    with client.service.db.transaction() as db:
        return client.service.db.add(db, kind, data, status=status, parent=parent, **kw)


def handoffs(client):
    with client.service.db.transaction() as db:
        return client.service.db.list(db, 'drama_harness_review_request')


def seed_script(client, *, body='第一场\n第二场', revision=3, pipeline=False):
    """项目、集和带正文的剧本；可选登记工作流产出标记。"""
    mk(client, 'drama_project', {'name': '交付保护剧', 'format': '横屏', 'style': '悬疑'},
       id='proj-guard')
    mk(client, 'drama_episode', {'no': 1, 'title': '第01集'}, parent='proj-guard',
       id='ep-guard')
    extra = {'pipeline_run_id': 'run-guard'} if pipeline else {}
    mk(client, 'drama_document', {'episode_id': 'ep-guard', 'type': 'script',
                                  'scope': 'episode', 'title': '第01集·剧本',
                                  'draft': body, 'revision': revision, **extra},
       parent='ep-guard', id='script-guard')
    return {'project': 'proj-guard', 'episode': 'ep-guard', 'document': 'script-guard'}


def prepare(client, project_id, episode_id, stage):
    prepared = ok(client, 'query', {'action': 'prepare', 'project_id': project_id,
                                    'episode_id': episode_id, 'stage': stage})
    return prepared['credential']


def upload(client, text, *, suffix='.md', **payload):
    body = {'action': 'upload_document', 'file_path': text_path(text, suffix), **payload}
    return call(client, 'write', body)


# ---------------------------------------------------------------- B8 只检查语义
def test_check_only_rechecks_current_input_instead_of_old_receipt(client):
    scope = seed_script(client)
    submit = {'action': 'submit_stage_review', 'stage': '写剧本',
              'project_id': scope['project'], 'episode_id': scope['episode'],
              'document_id': scope['document']}
    first = ok(client, 'write', submit)
    review_id = first['review_request_id']
    assert review_id and len(handoffs(client)) == 1

    # 已有回执：只检查仍重新核对本次输入，返回「已收稿」而不是「检查通过」。
    checked = ok(client, 'write', {**submit, 'dry_run': True})
    assert checked['valid'] is True and checked['checked_now'] is True
    assert checked['state'] == 'received' and checked['received'] is True
    assert checked['state_label'] == '已收稿'
    assert checked['receipt']['review_request_id'] == review_id
    assert checked['stale_receipt'] is False

    # 稿件修订变化后，旧回执不能用于本次内容，只检查不返回通过。
    with client.service.db.transaction() as db:
        row = db.get(Entity, scope['document'])
        Database.change(row, {**row.data, 'draft': '改过的正文', 'revision': 4})
    stale = ok(client, 'write', {**submit, 'dry_run': True})
    assert stale['valid'] is False and stale['stale_receipt'] is True
    assert stale['state'] == 'received'
    assert stale['handoff']['revision'] == 3
    assert '修订 4' in stale['reason']

    # 正式提交复核内容与当前任务：内容不同返回可重试的冲突，保留已有回执。
    conflict = call(client, 'write', submit)
    assert conflict['error']['code'] == 'CONFLICT'
    assert conflict['error']['retryable'] is True
    assert conflict['error']['review_request_id'] == review_id
    assert conflict['error']['current_revision'] == 4
    assert handoffs(client)[0].data.get('revision') == 3

    # 查询已收结果只回历史状态和回执，不对新正文作判定。
    history = ok(client, 'query', {'action': 'detail', 'resource': 'review_request',
                                   'review_request_id': review_id})
    assert history['history_only'] is True and history['revision'] == 3
    assert 'valid' not in history and 'state' not in history


def test_check_only_reports_released_and_written_project_states(client):
    scope = seed_script(client)
    submit = {'action': 'submit_stage_review', 'stage': '写剧本',
              'project_id': scope['project'], 'episode_id': scope['episode'],
              'document_id': scope['document']}
    review_id = ok(client, 'write', submit)['review_request_id']
    with client.service.db.transaction() as db:
        handoff = db.get(Entity, review_id)
        Database.change(handoff, {**handoff.data, 'run_id': 'run-released'})
    mk(client, 'drama_pipeline_run', {'conversation': 'chat'}, parent=scope['project'],
       status='released', id='run-released')

    released = ok(client, 'write', {**submit, 'dry_run': True})
    assert released['state'] == 'released' and released['state_label'] == '已放行'
    assert released['valid'] is False and released['checked_now'] is False
    assert '已放行' in released['reason']

    # 已写入项目：放行记录里已有写入项目的成果，单独区分状态。
    with client.service.db.transaction() as db:
        run = db.get(Entity, 'run-released')
        Database.change(run, {**run.data, 'documents': {'script': {'id': 'script-guard'}}})
    written = ok(client, 'write', {**submit, 'dry_run': True})
    assert written['state'] == 'written' and written['state_label'] == '已写入项目'
    assert written['checked_now'] is False and written['valid'] is False


# ------------------------------------------------------------ B10 分镜段落清单
def seed_storyboard_ready(client):
    """项目、集、已放行的物理世界和空分镜稿，供整篇上传使用。"""
    mk(client, 'drama_project', {'name': '分镜快照剧', 'format': '横屏', 'style': '悬疑'},
       id='proj-sb')
    mk(client, 'drama_episode', {'no': 1, 'title': '第01集'}, parent='proj-sb',
       id='ep-sb')
    mk(client, 'drama_document', {'episode_id': 'ep-sb', 'type': 'director_design',
                                  'scope': 'episode', 'title': '导演设计',
                                  'draft': '# 导演设计\n\n单元已定。', 'revision': 1},
       parent='ep-sb', id='director-sb')
    mk(client, 'drama_document', {'episode_id': 'ep-sb', 'type': 'world',
                                  'scope': 'episode', 'title': '物理世界整理',
                                  'draft': '# 物理世界整理\n\n门的位置已核对。', 'revision': 1},
       parent='ep-sb', id='world-sb')
    with client.service.db.transaction() as db:
        episode = db.get(Entity, 'ep-sb')
        Database.change(episode, {**episode.data, 'physical_world_check': {
            'released': True, 'director_id': 'director-sb', 'world_id': 'world-sb',
            'director_revision': 1, 'world_revision': 1}})
    scope = {'project_id': 'proj-sb', 'episode_id': 'ep-sb'}
    storyboard = ok(client, 'write', {'action': 'create_document', **scope,
                                      'type': 'storyboard', 'title': '第01集·分镜稿'})
    return {**scope, 'storyboard_id': storyboard['id'],
            'storyboard_version': storyboard['version'],
            'storyboard_revision': storyboard['revision']}


def test_storyboard_snapshot_conflict_details_and_consistent_save(client):
    scope = seed_storyboard_ready(client)
    credential = prepare(client, scope['project_id'], scope['episode_id'], '转分镜')
    first = upload(client, '第一行\n第二行', document_id=scope['storyboard_id'],
                   expected_version=scope['storyboard_version'],
                   expected_revision=scope['storyboard_revision'],
                   used_documents=[], credential=credential)
    assert first['ok'] is True, first
    assert first['data']['resource'] == 'document'
    listed = ok(client, 'query', {'action': 'list', 'resource': 'segment',
                                  'episode_id': scope['episode_id']})
    assert listed == []

    # 尚无段落时上传成功；随后建立 10 段，标记分镜稿难以核对。
    created = ok(client, 'write', {
        'action': 'create_segments', 'episode_id': scope['episode_id'],
        'segments': [{'no': number, 'duration': 5} for number in range(1, 11)]})
    assert created['storyboard_check']['needs_check'] is True
    assert created['storyboard_check']['items'][0]['current_segment_count'] == 10
    assert created['storyboard_check']['items'][0]['original_segment_count'] == 0
    listed = ok(client, 'query', {'action': 'list', 'resource': 'segment',
                                  'episode_id': scope['episode_id']})
    current = [{'no': item['no'], 'order': item['order'], 'duration': item['duration']}
               for item in listed]
    detail = ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                  'document_id': scope['storyboard_id']})

    # 作者核对版和当前段不一致：拒绝保存，并给出当前修订、原段数、当前段数、首处差异和清单入口。
    wrong = [dict(item) for item in current]
    wrong[3]['duration'] = 9
    conflict = upload(client, '核对后的正文', document_id=scope['storyboard_id'],
                      expected_version=detail['version'],
                      expected_revision=detail['revision'],
                      storyboard_segments=wrong, used_documents=[], credential=credential)
    error = conflict['error']
    assert error['code'] == 'STORYBOARD_SYNC_CONFLICT'
    assert error['retryable'] is True
    assert error['current_revision'] == detail['revision']
    assert error['original_segment_count'] == 0
    assert error['current_segment_count'] == 10
    assert error['first_mismatch']['position'] == 4
    assert error['first_mismatch']['fields'] == ['duration']
    assert error['first_mismatch']['expected']['duration'] == 9
    assert error['full_list']['episode_id'] == scope['episode_id']
    assert '第 4 段' in error['reason']

    # 一致时同一次保存正文与段落清单。
    saved_raw = upload(client, '核对后的正文', document_id=scope['storyboard_id'],
                   expected_version=detail['version'],
                   expected_revision=detail['revision'],
                   storyboard_segments=current, used_documents=[], credential=credential)
    assert saved_raw.get('ok') is True, saved_raw
    saved = saved_raw['data']
    assert saved['storyboard_segments']['submitted_count'] == 10
    assert saved['storyboard_segments']['saved_count'] == 10

    # 并发改段后再传旧清单：重新提示差异，不强制覆盖。
    with client.service.db.transaction() as db:
        segment = db.get(Entity, listed[0]['id'])
        Database.change(segment, {**segment.data, 'duration': 8})
    saved = ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                 'document_id': scope['storyboard_id']})
    again = upload(client, '第三次正文', document_id=scope['storyboard_id'],
                   expected_version=saved['version'],
                   expected_revision=saved['revision'],
                   storyboard_segments=current, used_documents=[], credential=credential)
    assert again['error']['code'] == 'STORYBOARD_SYNC_CONFLICT'
    assert again['error']['first_mismatch']['position'] == 1


# -------------------------------------------------------------- B11 原稿保护
SCRIPT_BODY = (
    '# 改编剧本\n\n## 剧本正文\n\n'
    + '\n\n'.join('第%d场\n甲走进门，乙抬头。' % number for number in range(1, 7))
    + '\n\n## 结束状态与后续接续\n\n甲乙已见面，下一场继续对峙。\n')
SCRIPT_SHORT = (
    '# 改编剧本\n\n## 剧本正文\n\n第1场\n甲走进门，乙抬头。\n\n'
    '## 结束状态与后续接续\n\n甲乙已见面，下一场继续对峙。\n')


def test_full_replace_requires_structure_and_reason(client):
    scope = seed_script(client, body=SCRIPT_BODY, revision=1, pipeline=True)
    credential = prepare(client, scope['project'], scope['episode'], '写剧本')
    detail = ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                  'document_id': scope['document']})

    # 缺必交章节、用摘要代替正文：直接退回，不写入。
    missing = upload(client, '本集讲甲乙第一次见面，结尾留悬念。', document_id=scope['document'],
                     expected_version=detail['version'], expected_revision=detail['revision'],
                     used_documents=[], credential=credential)
    assert missing['error']['code'] == 'DELIVERY_INCOMPLETE'
    assert '必交结构' in missing['error']['message']
    assert ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                'document_id': scope['document']})['revision'] == 1

    # 大量删改但没说明修改范围：先展示差异，等确认后再写入。
    diff = upload(client, SCRIPT_SHORT, document_id=scope['document'],
                  expected_version=detail['version'], expected_revision=detail['revision'],
                  used_documents=[], credential=credential)
    assert diff['error']['code'] == 'DELIVERY_DIFF_CONFIRM'
    assert diff['error']['retryable'] is True
    assert diff['error']['diff']['removed_units']
    assert diff['error']['diff']['previous_chars'] > diff['error']['diff']['chars']

    # 说明修改范围后写入，并保留原文、修订关系、原因和操作者。
    saved_raw = upload(client, SCRIPT_SHORT, document_id=scope['document'],
                       expected_version=detail['version'], expected_revision=detail['revision'],
                       used_documents=[], credential=credential,
                       change_reason='按审核意见合并前六场为一场', operator='导演Agent')
    assert saved_raw['ok'] is True, saved_raw
    saved = saved_raw['data']
    assert saved['revision'] == 2
    assert saved['delivery_integrity']['mode'] == 'replace'
    assert saved['delivery_integrity']['reason'] == '按审核意见合并前六场为一场'
    assert saved['delivery_record']
    with client.service.db.transaction() as db:
        record = db.get(Entity, saved['delivery_record'])
        assert record.kind == 'drama_delivery_record'
        assert record.data['reason'] == '按审核意见合并前六场为一场'
        assert record.data['operator'] == '导演Agent'
        assert record.data['previous_revision'] == 1
        assert record.data['previous_sha256'] == hashlib.sha256(
            SCRIPT_BODY.encode('utf-8')).hexdigest()

    # 无修改时确认原修订，不生成重复修订和历史版本。
    saved_detail = ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                        'document_id': scope['document']})
    unchanged_raw = upload(client, SCRIPT_SHORT, document_id=scope['document'],
                           expected_version=saved_detail['version'],
                           expected_revision=saved_detail['revision'],
                           used_documents=[], credential=credential)
    assert unchanged_raw['ok'] is True, unchanged_raw
    unchanged = unchanged_raw['data']
    assert unchanged['unchanged'] is True
    assert unchanged['confirmed_revision'] == saved['revision']
    assert ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                'document_id': scope['document']})['revision'] == saved['revision']


# --------------------------------------------------------- B8 导演工作流检查
def test_director_check_endpoint_is_wired_to_local_recheck(client):
    """导演工作流交稿前检查保持原端点，由平台重新核对本次输入。"""
    scope = seed_script(client)
    calls = {}
    original = mcp_api.DramaMcp.check_director_submission

    def spy(self, run_id, payload):
        calls.update({'run_id': run_id, 'payload': payload})
        return {'valid': True, 'state': 'passed', 'checked_now': True, 'check_only': True}

    mcp_api.DramaMcp.check_director_submission = spy
    try:
        response = client.post('/api/drama-mcp/director-run/run-abc/check', json={
            'conversation': 'chat-1', 'task_id': 'task-1', 'agent': 'agent-1',
            'result': {'正式导演设计': {}}})
    finally:
        mcp_api.DramaMcp.check_director_submission = original
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['ok'] is True and body['data']['state'] == 'passed'
    assert calls['run_id'] == 'run-abc'
    assert calls['payload']['result'] == {'正式导演设计': {}}
    assert scope['project']


class _FakeRuns:
    """只读的导演工作流替身：验证检查入口的判定顺序，不跑真实工作流。"""

    def __init__(self, row, task, normalized=None):
        self.row, self.task = row, task
        self.normalized = normalized
        self.check_calls = 0
        self.checked_results = []

    def _run(self, db, run_id, conversation):
        return self.row

    def _task(self, data, task_id, db=None):
        return self.task

    def _normalize_result(self, data, task, result):
        return self.normalized if self.normalized is not None else result

    def check(self, run_id, conversation, payload):
        self.check_calls += 1
        return {'valid': True, 'checked': {'phase': self.task['phase'],
                                           'task_id': self.task['id']},
                'receipt': None, 'check_only': True}


def test_delivery_shape_hint_names_type_structure_and_local_example():
    """B8 格式退回必须能读出实际类型、预期结构和局部正确示例。"""
    hollow = mcp_api.delivery_shape_hint(
        {'resolutions': []},
        DramaError('INVALID_ARGUMENT', '自检说明只填写下发的 0 个审核问题，交稿退回原因不列为审核问题'))
    assert hollow['received_type'] == '数组'
    assert '对象' in hollow['expected'] and '{}' in hollow['example']
    assert hollow['path'] == 'result.resolutions'
    assert hollow['field'] == 'result.resolutions'

    misplaced = mcp_api.delivery_shape_hint(
        {'resolutions': {}}, DramaError('INVALID_ARGUMENT', '请交原作者的第 9 节逐项自检结论与依据'))
    assert misplaced['received_type'] == '空值'
    assert '布尔值' in misplaced['expected'] and 'self_checked' in misplaced['example']
    assert misplaced['path'] == 'result.self_checked'

    wrong_body = mcp_api.delivery_shape_hint('普通说明文字', DramaError('INVALID_ARGUMENT', '任务产物必须是 JSON 对象'))
    assert wrong_body['received_type'] == '字符串' and wrong_body['path'] == 'result'

    # 已有字段更具体时不被补充字段覆盖。
    explicit = DramaError('INVALID_ARGUMENT', '少了字段', field='result.design')
    mcp_api.attach_delivery_hint(explicit, {'resolutions': []})
    assert explicit.field == 'result.design'
    assert 'field' not in explicit.extra


def test_director_check_and_submit_errors_carry_readable_retreat_fields(client, monkeypatch):
    """B8 导演交稿前检查与正式交稿退回都带 received_type / expected / example。"""
    def reject(self, run_id, payload):
        raise DramaError('INVALID_ARGUMENT',
                         '自检说明只填写下发的 0 个审核问题，交稿退回原因不列为审核问题')

    monkeypatch.setattr(mcp_api.DramaMcp, 'check_director_submission', reject)
    checked = call(client, 'director-run/run-abc/check',
                   {'conversation': 'chat-1', 'task_id': 'task-1', 'agent': 'agent-1',
                    'result': {'resolutions': []}})
    assert checked['isError'] is True
    error = checked['error']
    assert error['code'] == 'INVALID_ARGUMENT'
    assert error['received_type'] == '数组'
    assert '对象' in error['expected'] and '{}' in error['example']
    assert error['field'] == 'result.resolutions'

    def reject_submit(self, db, run_id, conversation, *, write=False):
        raise DramaError('INVALID_ARGUMENT', '自检说明只填写下发的 0 个审核问题，交稿退回原因不列为审核问题')

    # 路由在挂载时已绑定正式提交方法，这里让正式提交的第一步核对按本次正文退回。
    monkeypatch.setattr(pipeline_runs.DirectorRuns, '_run', reject_submit)
    submitted = call(client, 'director-run/run-abc/submit',
                     {'conversation': 'chat-1', 'task_id': 'task-1', 'agent': 'agent-1',
                      'result': {'resolutions': []}})
    assert submitted['error']['code'] == 'INVALID_ARGUMENT'
    assert submitted['error']['received_type'] == '数组'
    assert submitted['error']['path'] == 'result.resolutions'


def _director_mcp(client, row, task, monkeypatch, normalized=None):
    mcp = mcp_api.DramaMcp(client.service)
    runs = _FakeRuns(row, task, normalized)
    mcp.stage_reviews = SimpleNamespace(harness_reviews=runs)
    checked = []
    monkeypatch.setattr(mcp_api, 'delivery_check_result',
                        lambda task_arg, result_arg, data_arg: checked.append(result_arg))
    return mcp, runs, checked


def _task(**kv):
    base = {'id': 'task-1', 'phase': 'director_design', 'state': 'ready',
            'agent': 'agent-1', 'fingerprint': None, 'receipt': None}
    base.update(kv)
    return base


def test_director_check_reports_released_and_written_without_checking(client, monkeypatch):
    payload = {'conversation': 'chat', 'task_id': 'task-1', 'agent': 'agent-1',
               'result': {'formal': True}}
    mcp, runs, checked = _director_mcp(
        client, SimpleNamespace(data={}, status='released'), _task(state='received'),
        monkeypatch, normalized={'formal': True})
    released = mcp.check_director_submission('run-x', payload)
    assert released['state'] == 'released' and released['checked_now'] is False
    assert released['valid'] is False and '已放行' in released['reason']
    assert runs.check_calls == 0 and checked == []

    mcp, runs, checked = _director_mcp(
        client, SimpleNamespace(data={'documents': {'script': {'id': 'd'}}}, status='released'),
        _task(state='received'), monkeypatch, normalized={'formal': True})
    written = mcp.check_director_submission('run-x', payload)
    assert written['state'] == 'written' and written['state_label'] == '已写入项目'
    assert written['checked_now'] is False and runs.check_calls == 0


def test_director_check_rechecks_input_even_when_already_received(client, monkeypatch):
    payload = {'conversation': 'chat', 'task_id': 'task-1', 'agent': 'agent-1',
               'result': {'formal': True}}
    row = SimpleNamespace(data={}, status='running')
    normalized = {'formal': True}
    same = _task(state='received', fingerprint=mcp_api.delivery_digest(normalized),
                 receipt={'receipt_id': 'r1', 'task_id': 'task-1'})
    mcp, runs, checked = _director_mcp(client, row, same, monkeypatch, normalized=normalized)
    accepted = mcp.check_director_submission('run-x', payload)
    assert accepted['valid'] is True and accepted['checked_now'] is True
    assert accepted['received'] is True
    assert accepted['state'] == 'received' and accepted['stale_receipt'] is False
    assert accepted['receipt']['receipt_id'] == 'r1'
    assert len(checked) == 1 and runs.check_calls == 0   # 已收稿也重新核对本次输入

    changed = _task(state='received', fingerprint='old-fingerprint',
                    receipt={'receipt_id': 'r1', 'task_id': 'task-1'})
    mcp, runs, checked = _director_mcp(client, row, changed, monkeypatch, normalized=normalized)
    stale = mcp.check_director_submission('run-x', payload)
    assert stale['valid'] is False and stale['checked_now'] is True
    assert stale['stale_receipt'] is True
    assert stale['conflict']['code'] == 'ALREADY_RECEIVED'
    assert len(checked) == 1 and runs.check_calls == 0


# ---------------------------------------------------------- B9 嵌套六位编号
def test_nested_short_codes_resolve_and_do_not_fall_back(client):
    scope = seed_script(client)
    mk(client, 'drama_document', {'episode_id': scope['episode'], 'type': 'reference',
                                  'scope': 'episode', 'title': '参考资料', 'draft': '参考正文',
                                  'revision': 1}, parent=scope['episode'], id='ref-guard')
    mk(client, 'drama_asset_request', {'project_id': scope['project'], 'status': 'pending'},
       parent=scope['project'], id='req-guard')
    with client.service.db.transaction() as db:
        short = ShortIds(client.service.db)
        ref_code = short.code_for(db, 'document', 'ref-guard', scope=scope['episode'])
        request_code = short.code_for(db, 'asset_request', 'req-guard', scope=scope['project'])

    mcp = mcp_api.DramaMcp(client.service)
    with client.service.db.transaction() as db:
        # 参考资料声明里的六位编号：解析成内部编号，长编号原样保留。
        resolved = mcp.resolve_params(db, {'action': 'upload_document',
                                           'used_documents': [{'id': ref_code, 'note': '借鉴设定'}]})
        assert resolved['used_documents'][0]['id'] == 'ref-guard'
        assert resolved['used_documents'][0]['note'] == '借鉴设定'
        legacy = mcp.resolve_params(db, {'used_documents': ['ref-guard']})
        assert legacy['used_documents'] == ['ref-guard']
        # 批量生图请求编号也按明确对象类型解析。
        requests = mcp.resolve_params(db, {'action': 'submit_image_generations',
                                           'request_ids': [request_code]})
        assert requests['request_ids'] == ['req-guard']
        assert mcp._has_short_code({'used_documents': [{'id': ref_code}]}) is True
        assert mcp._has_short_code({'request_ids': [request_code]}) is True

        # 绑定不明时明确报错，不把六位编号当成长编号继续写。
        try:
            mcp.resolve_params(db, {'used_documents': ['ZZZZZZ']})
        except DramaError as exc:
            assert exc.code == 'NOT_FOUND' and exc.field == 'used_documents'
        else:  # pragma: no cover 未报错即失败
            raise AssertionError('未登记的嵌套编号不应按长编号继续')
        try:
            mcp.resolve_params(db, {'required_version_ids': ['ZZZZZZ']})
        except DramaError:  # 未知字段不参与解析
            raise AssertionError('未知字段不应触发编号解析')


# ---------------------------------------------------------------- 世界放行预检与正式提交一致
class _DeliveryRuns:
    """轮次侧替身：只记录平台检查/提交被调用，不写真实轮次、不触发发布。"""

    short_ids = None

    def __init__(self):
        self.checked = 0
        self.submitted = []
        self.expected_token = None

    def _run(self, db, run_id, conversation):
        row = db.get(Entity, run_id)
        if row is None:
            raise DramaError('NOT_FOUND', '该工作流不属于当前 Harness 对话', 404)
        return row

    def _task(self, data, task_id, db=None):
        task = next((item for item in data['tasks'] if item['id'] == task_id), None)
        if task is None:
            raise DramaError('NOT_FOUND', '导演任务不存在', 404)
        return task

    def _normalize_result(self, data, task, result):
        return result

    def check(self, run_id, conversation, payload):
        self.checked += 1
        return {'valid': True, 'check_only': True,
                'reason': '格式与完整性检查通过，未保存交付也未签发回执',
                'checked': {'phase': 'world_release', 'task_id': payload.get('task_id')}}

    def submit(self, run_id, conversation, payload):
        self.submitted.append({'run_id': run_id, 'payload': dict(payload)})
        token = payload.get('precheck_token')
        if token and self.expected_token and token != self.expected_token:
            raise DramaError('WORLD_VERSION_CHANGED', '预检后档案资料已有变化，请按新差异重新核对',
                             409, extra={'reason_code': 'WORLD_VERSION_CHANGED',
                                         'diff': {'input_fingerprint': self.expected_token},
                                         'actions': [{'code': 'REFRESH_SNAPSHOT', 'reason': ''}],
                                         'next_action': '按新差异重新预检'})
        return {'receipt_id': 'receipt-1', 'run_id': run_id,
                'task_id': payload.get('task_id'), 'agent': payload.get('agent')}


def seed_world_release(client, *, state='running', claimed=True, run_extra=None, task_updates=None):
    """隔离库里的世界放行任务；世界发布校验用桩，不读写档案、不连真实服务。"""
    mk(client, 'drama_project', {'name': '世界放行剧'}, id='proj-world')
    task = {'id': 'task-world', 'phase': 'world_release', 'name': '世界放行',
            'outputs': ['assets', 'scenes'], 'agent': 'author-world', 'state': state,
            'assigned_at': 50, 'claimed_at': 100 if claimed else None, 'order': 0}
    task.update(task_updates or {})
    mk(client, 'drama_pipeline_run',
       {'conversation': 'chat-world', 'request': {},
        'dispatch_owner': {'agent_id': 'driver-world', 'takeovers': 1},
        'adopted': {'document_id': 'director-world', 'revision': 2},
        'tasks': [task], 'agents': {}, 'documents': {}, **(run_extra or {})},
       status='running', parent='proj-world', id='run-world')
    with client.service.db.transaction() as db:
        short = ShortIds(client.service.db)
        return {'run_code': short.code_for(db, 'run', 'run-world', scope='proj-world'),
                'task_code': short.code_for(db, 'task', 'task-world', scope='proj-world')}


def world_view(valid=True, fingerprint='fp-1', code=None):
    """世界侧只读校验返回值：口径与 pipeline_world.world_release_validate 一致。"""
    errors = [] if valid else [{'code': code or 'WORLD_SNAPSHOT_MISSING',
                                'step': 'world_release', 'field': 'assets',
                                'location': '资产清单',
                                'reason': '开工时保存的资产清单为空，无法核对当前档案版本'}]
    return {'valid': valid, 'errors': errors,
            'diff': {'snapshot_version': 0, 'candidate_version': 1,
                     'input_fingerprint': fingerprint, 'conflicts': [],
                     'missing_snapshot': not valid},
            'actions': [] if valid else [{'code': 'REUSE_CURRENT', 'reason': '原作者确认复用'}],
            'available': True}


def bind_run_stub(monkeypatch, validator):
    runs = _DeliveryRuns()
    monkeypatch.setattr(mcp_api.DramaMcp, '_director_runs', lambda self: runs)
    monkeypatch.setattr(mcp_api, 'world_release_validator', lambda: validator)
    return runs


def business_snapshot(client):
    with client.service.db.transaction() as db:
        rows = db.scalars(select(Entity).order_by(Entity.id)).all()
        return [(row.id, row.kind, row.status, row.version,
                 json.dumps(row.data, ensure_ascii=False, sort_keys=True))
                for row in rows if row.kind not in ('drama_short_code',)]


def test_world_release_precheck_is_read_only_and_shows_not_received(client, monkeypatch):
    """世界放行只检查：与正式发布同一校验器，返回已预检（未收稿），不写库、不占回执。"""
    scope = seed_world_release(client)
    calls = []

    def validator(drama, db, row, data, final=None, *, author=None, task=None):
        calls.append({'run_id': row.id, 'task_id': task['id'] if task else None,
                      'author': author})
        return world_view(fingerprint='fp-1')

    runs = bind_run_stub(monkeypatch, validator)
    before = business_snapshot(client)
    checked = ok(client, 'write', {'action': 'check_director_task',
                                   'run_id': scope['run_code'],
                                   'task_id': scope['task_code'],
                                   'conversation': 'driver-world',
                                   'agent': 'author-world',
                                   'result': {'assets': [], 'scenes': []}})
    after = business_snapshot(client)

    assert checked['valid'] is True and checked['check_only'] is True
    assert checked['state'] == 'prechecked'
    assert checked['state_label'] == '已预检（未收稿）'
    assert checked['received'] is False and checked['dry_run'] is True
    assert checked['delivery_mode'] == 'document'
    assert checked['precheck_token'] == 'fp-1'
    assert checked['world']['valid'] is True
    # 预检不写业务记录、不签发回执、不推进任务；只调用了平台检查器。
    assert after == before
    assert runs.submitted == [] and runs.checked == 1
    assert calls and calls[0]['author'] == 'author-world'


def test_formal_submit_delegates_to_platform_and_reports_concurrent_change(client, monkeypatch):
    """正式提交交给平台同一校验器；预检令牌过期时返回新差异且不落任何内容。"""
    scope = seed_world_release(client)
    holder = {'fingerprint': 'fp-1'}

    def validator(drama, db, row, data, final=None, *, author=None, task=None):
        return world_view(fingerprint=holder['fingerprint'])

    runs = bind_run_stub(monkeypatch, validator)
    base = {'action': 'submit_director_task', 'run_id': scope['run_code'],
            'task_id': scope['task_code'], 'conversation': 'driver-world',
            'agent': 'author-world', 'result': {'assets': [], 'scenes': []}}

    # 预检后资料变化：轮次侧正式提交返回新差异；MCP 原样带出稳定码、差异和下一步。
    holder['fingerprint'] = 'fp-2'
    runs.expected_token = 'fp-2'
    stale = call(client, 'write', {**base, 'precheck_token': 'fp-1'})
    assert stale['error']['code'] == 'WORLD_VERSION_CHANGED'
    assert '预检后' in stale['error']['message']
    assert stale['error']['diff']['input_fingerprint'] == 'fp-2'
    assert stale['error']['next_action']
    assert len(runs.submitted) == 1       # 已交给轮次侧同一校验器，由它在事务内拒收

    # 无预检令牌时直接交给轮次侧正式提交；入口不重复实现发布校验。
    submitted = ok(client, 'write', base)
    assert submitted['submitted'] is True and submitted['delivery_mode'] == 'document'
    assert submitted['receipt']['receipt_id'] == 'receipt-1'
    assert len(runs.submitted) == 2
    assert runs.submitted[1]['payload']['task_id'] == 'task-world'


def test_world_release_errors_carry_stable_code_reason_and_action(client, monkeypatch):
    """世界放行冲突：稳定错误码 + 中文原因 + 下一步动作，允许动作可见。"""
    scope = seed_world_release(client)
    bind_run_stub(monkeypatch, lambda *args, **kwargs: world_view(valid=False))
    result = ok(client, 'write', {'action': 'check_director_task',
                                  'run_id': scope['run_code'],
                                  'task_id': scope['task_code'],
                                  'conversation': 'driver-world',
                                  'agent': 'author-world',
                                  'result': {'assets': [], 'scenes': []}})
    assert result['valid'] is False
    assert result['code'] == 'WORLD_SNAPSHOT_MISSING'
    assert '资产清单为空' in result['reason']
    assert result['next_action']
    assert '按当前档案复用' in result['allowed_actions']
    assert result['world']['errors'][0]['location'] == '资产清单'
    # 旧字段残留同样按稳定原因码返回。
    residual = world_view(valid=False, code='WORLD_LEGACY_FIELD_RESIDUE')
    bind_run_stub(monkeypatch, lambda *args, **kwargs: residual)
    result = ok(client, 'write', {'action': 'check_director_task',
                                  'run_id': scope['run_code'],
                                  'task_id': scope['task_code'],
                                  'conversation': 'driver-world',
                                  'agent': 'author-world',
                                  'result': {'assets': [], 'scenes': []}})
    assert result['code'] == 'WORLD_LEGACY_FIELD_RESIDUE' and result['next_action']


def test_world_precheck_without_platform_validator_never_claims_pass(client, monkeypatch):
    """平台尚未提供完整世界校验时，只检查如实说明不能认定可放行，不冒充通过。"""
    scope = seed_world_release(client)
    bind_run_stub(monkeypatch, None)
    result = ok(client, 'write', {'action': 'check_director_task',
                                  'run_id': scope['run_code'],
                                  'task_id': scope['task_code'],
                                  'conversation': 'driver-world',
                                  'agent': 'author-world',
                                  'result': {'assets': [], 'scenes': []}})
    assert result['valid'] is False
    assert result['code'] == 'WORLD_VALIDATOR_MISSING'
    assert '不能认定可放行' in result['reason']
    assert result['next_action']


def test_legacy_director_route_keeps_codes_and_marks_reason(client, monkeypatch):
    """旧导演工作流入口保留原错误码，详情里标稳定 reason_code，调用方仍可精确处理。"""
    scope = seed_world_release(client)
    bind_run_stub(monkeypatch, lambda *args, **kwargs: world_view())
    refused = call(client, 'director-run/run-world/submit',
                   {'conversation': 'chat-world', 'task_id': scope['task_code'],
                    'agent': 'not-the-author', 'result': {}})
    assert refused['error']['code'] == 'SCOPE_MISMATCH'
    assert refused['error']['reason_code'] == 'SUBMITTER_NOT_AUTHORIZED'
    assert refused['error']['next_action']


def test_submission_fallback_authorization_uses_workflow_scope(client):
    """轮次侧缺提交授权方法时的只读回退：按本轮登记身份放行，无关会话和审核员越权照拒。"""
    import pytest

    runs = client.app.state.stage_reviews.harness_reviews
    mcp = runs.mcp
    row = SimpleNamespace(status='running')
    task = {'phase': 'ideas', 'agent': 'author-1'}
    data = {'conversation': 'driver-chat',
            'dispatch_owner': {'agent_id': 'dispatcher-1', 'takeovers': 0},
            'agents': {'director': 'author-1', 'review_1': 'reviewer-1'},
            'tasks': [task]}
    # 原作者、主 Agent、当前调度者和本轮登记的责任人都属于授权范围。
    for identity in ('author-1', 'driver-chat', 'dispatcher-1', 'reviewer-1'):
        payload = {'agent': identity}
        if identity == 'reviewer-1':
            continue
        mcp._fallback_submission_authorization(row, data, task, payload)
    with pytest.raises(DramaError) as refused:
        mcp._fallback_submission_authorization(row, data, task, {'agent': 'stranger'})
    assert refused.value.code == 'SUBMITTER_NOT_AUTHORIZED'
    assert refused.value.extra['reason_code'] == 'SUBMITTER_NOT_AUTHORIZED'
    with pytest.raises(DramaError) as reviewer:
        mcp._fallback_submission_authorization(row, data, task, {'agent': 'reviewer-1'})
    assert reviewer.value.code == 'REVIEWER_CANNOT_CREATE'
    assert reviewer.value.extra['next_action']


def test_director_check_without_conversation_uses_declared_submitter(client, monkeypatch):
    """预检不必抄对话号：只给任务短码和提交人身份即可由平台定位并核对授权。"""
    scope = seed_world_release(client)
    bind_run_stub(monkeypatch, lambda *args, **kwargs: world_view())
    result = ok(client, 'write', {'action': 'check_director_task',
                                  'task_id': scope['task_code'],
                                  'agent': 'author-world',
                                  'result': {'assets': [], 'scenes': []}})
    assert result['check_only'] is True and result['dry_run'] is True


def test_world_release_precheck_reuses_real_platform_validator(client):
    """真实平台世界校验：预检与正式发布同一校验器，差异原样带出，全程不写库。"""
    candidate = {'assets': [{'name': '旧仓库', 'type': '场景', 'description': '旧仓库',
                             'initial_state': '空置'}],
                 'relations': [],
                 'scenes': [{'scene': '场01', 'handoff': '按采用导演稿场01核对'}],
                 'pending': []}
    scope = seed_world_release(client, run_extra={
        'request': {'project_id': 'proj-world', 'episode_id': 'ep-world'},
        'adopted': None, 'world_draft': candidate})
    runs = client.app.state.stage_reviews.harness_reviews
    drama = runs.mcp.drama
    with client.service.db.transaction() as db:
        drama.save_asset_profile(db, 'proj-world', {'name': '旧仓库', 'type': '场景',
                                                    'description': '旧仓库'})
        client.service.db.add(db, 'drama_episode', {'no': 1}, parent='proj-world', id='ep-world')
    payload = {'action': 'check_director_task', 'run_id': scope['run_code'],
               'task_id': scope['task_code'], 'conversation': 'driver-world',
               'agent': 'author-world',
               'result': {'world': candidate,
                          'checks': {key: {'result': 'passed', 'evidence': '对照采用导演稿'}
                                     for key in DramaService.PHYSICAL_CHECKS},
                          'self_checked': True}}
    before = business_snapshot(client)
    result = ok(client, 'write', payload)
    after = business_snapshot(client)
    # 开工快照为空且候选沿用了同名档案：平台世界校验器按首条错误放行前拦下。
    assert result['valid'] is False and result['dry_run'] is True
    assert result['code'] == 'WORLD_SNAPSHOT_MISSING'
    assert result['errors'] and result['errors'][0]['code'] == 'WORLD_SNAPSHOT_MISSING'
    assert result['diff']['missing_snapshot'] is True
    assert result['next_action']
    # 预检不写业务记录、不占回执。
    assert after == before
    with client.service.db.transaction() as db:
        task = next(item for item in db.get(Entity, 'run-world').data['tasks']
                    if item['id'] == 'task-world')
    assert not task.get('receipt') and task.get('state') == 'running'
