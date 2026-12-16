"""短剧 MCP 入口：六位短编号解析、只读开工预览和交稿前只检查。"""
import json
import threading

from sqlalchemy import func, select

from backend.database import Entity, Event
from backend.drama import mcp_api
from backend.drama.image_handoff import IMAGE_CHECKS
from backend.drama.service import DramaError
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


def seed_workflow(client, revision=3):
    """直接建项目、集和带正文的采用剧本；入口行为用 MCP 调用验证。"""
    with client.service.db.transaction() as db:
        client.service.db.add(db, 'drama_project',
                              {'name': '短编号剧', 'format': '横屏', 'style': '悬疑'}, id='proj-long')
        client.service.db.add(db, 'drama_episode', {'no': 1, 'title': '第01集'},
                              parent='proj-long', id='ep-long')
        client.service.db.add(db, 'drama_source_document',
                              {'title': '原文', 'revision': 1, 'line_count': 2,
                               'body': '甲\n乙'}, parent='proj-long', id='source-long')
        client.service.db.add(db, 'drama_document',
                              {'episode_id': 'ep-long', 'type': 'script', 'scope': 'episode',
                               'title': '第01集·剧本', 'draft': '第一场\n第二场',
                               'revision': revision}, parent='ep-long', id='doc-long')


def seed_codes(client):
    """按平台登记口径为对象登记六位短编号，返回编号映射。"""
    with client.service.db.transaction() as db:
        short = ShortIds(client.service.db)
        return {
            'project': short.code_for(db, 'project', 'proj-long'),
            'episode': short.code_for(db, 'episode', 'ep-long', scope='proj-long'),
            'document': short.code_for(db, 'document', 'doc-long', scope='ep-long'),
            'source': short.code_for(db, 'document', 'source-long', scope='proj-long'),
        }


def snapshot(client):
    """项目业务快照：编号、状态、版本和 JSON 内容，用于证明入口不改业务状态。

    六位短编号登记行是技术登记表（存量对象按需补号），不属于业务状态，单独核对。
    """
    with client.service.db.transaction() as db:
        rows = db.scalars(select(Entity).order_by(Entity.id)).all()
        return [(row.id, row.kind, row.parent, row.status, row.version,
                 json.dumps(row.data, ensure_ascii=False, sort_keys=True))
                for row in rows if row.kind != 'drama_short_code']


def handoffs(client):
    with client.service.db.transaction() as db:
        return client.service.db.list(db, 'drama_harness_review_request')


def runs(client):
    with client.service.db.transaction() as db:
        return client.service.db.list(db, 'drama_pipeline_run')


def test_six_digit_codes_resolve_on_query_prepare_and_write_entries(client):
    seed_workflow(client, revision=3)
    codes = seed_codes(client)

    # 查询入口：文档、集短编号都解析到同一对象。
    detail = ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                  'document_id': codes['document']})
    assert detail['id'] == 'doc-long' and detail['revision'] == 3
    episode = ok(client, 'query', {'action': 'detail', 'resource': 'episode',
                                   'episode_id': codes['episode']})
    assert episode['id'] == 'ep-long'

    # 原文读取入口：短编号按行范围取回原文。
    source = ok(client, 'query', {'action': 'detail', 'resource': 'source_range',
                                  'document_id': codes['source'], 'start': 1, 'end': 2})
    assert source['content'] == '甲\n乙'

    # 流程状态入口：按项目短编号读取运行状态。
    status = ok(client, 'query', {'action': 'list', 'resource': 'workflow_status',
                                  'project_id': codes['project']})
    assert status['project']['id'] == 'proj-long'
    assert any(item['id'] == 'ep-long' for item in status['episodes'])

    # 开工准备入口：项目、集、采用稿全部用短编号填写。
    prepared = ok(client, 'query', {'action': 'prepare_workflow',
                                    'project_id': codes['project'],
                                    'episode_id': codes['episode'],
                                    'script_document_id': codes['document']})
    assert prepared['project_id'] == 'proj-long'
    assert prepared['episode_id'] == 'ep-long'
    assert prepared['adopted'] == {'document_id': 'doc-long', 'revision': 3}

    # 写入入口：带集编号修改成功。
    saved = ok(client, 'write', {'action': 'update_episode',
                                 'episode_id': codes['episode'], 'title': '改过的第01集'})
    assert saved['id'] == 'ep-long' and saved['title'] == '改过的第01集'

    # 审核提交入口：短编号同样可直接用于只检查。
    checked = ok(client, 'write', {'action': 'submit_stage_review', 'stage': '写剧本',
                                   'project_id': codes['project'],
                                   'episode_id': codes['episode'],
                                   'document_id': codes['document'], 'dry_run': True})
    assert checked['valid'] is True and checked['check']['revision'] == 3

    # 历史长编号继续有效。
    legacy = ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                  'document_id': 'doc-long'})
    assert legacy['id'] == 'doc-long'

    # 输错编号：格式合法但未登记返回不存在，且指明字段。
    missing = call(client, 'query', {'action': 'detail', 'resource': 'document',
                                     'document_id': 'ZZZZZZ'})
    assert missing['error']['code'] == 'NOT_FOUND'
    assert missing['error']['field'] == 'document_id'

    # 类型不符：项目短编号填到文档位置被拒绝，不泄露对象详情。
    wrong_kind = call(client, 'query', {'action': 'detail', 'resource': 'document',
                                        'document_id': codes['project']})
    assert wrong_kind['error']['code'] == 'SCOPE_MISMATCH'
    assert wrong_kind['error']['field'] == 'document_id'

    # 格式不符：六位但含易混字符，按格式错误提示，不当作已删除对象。
    bad_shape = call(client, 'query', {'action': 'detail', 'resource': 'document',
                                       'document_id': 'ABC01O'})
    assert bad_shape['error']['code'] == 'INVALID_ARGUMENT'
    assert bad_shape['error']['field'] == 'document_id'


def test_prepare_workflow_preview_is_read_only(client):
    seed_workflow(client, revision=3)
    before = snapshot(client)

    preview = ok(client, 'query', {'action': 'prepare_workflow',
                                   'project_id': 'proj-long', 'episode_id': 'ep-long',
                                   'script_document_id': 'doc-long',
                                   'conversation': 'mcp-chat-1',
                                   'write_granularity': 'whole_episode',
                                   'review_granularity': 'full'})
    assert snapshot(client) == before

    view = preview['preview']
    assert view['readonly'] is True
    assert view['start_at'] == preview['start_at'] and view['start_name']
    assert view['adopted']['document_id'] == 'doc-long'
    assert view['adopted']['revision'] == 3
    assert view['episode_no'] == 1 and view['episode_count'] == 1
    assert view['dispatch']['write'] == 'whole_episode'
    assert view['dispatch']['write_label'] == '整集'
    assert view['dispatch']['review'] == 'full'
    assert view['dispatch']['review_label'] == '全量'
    assert 'missing' in view and isinstance(view['missing'], list)
    # 从采用剧本起自动接续导演及后续工序，起点与链条与工作流配置一致。
    assert view['chain'][0]['id'] == 'director'
    assert view['auto_until']

    # 只读预览同时不创建轮次、不登记审核交接。
    assert not runs(client) and not handoffs(client)


def test_review_submission_check_only_then_submit_once(client):
    seed_workflow(client, revision=3)
    before = snapshot(client)
    submit = {'action': 'submit_stage_review', 'stage': '写剧本',
              'project_id': 'proj-long', 'episode_id': 'ep-long', 'document_id': 'doc-long'}

    checked = ok(client, 'write', {**submit, 'dry_run': True})
    assert checked['dry_run'] is True and checked['valid'] is True
    assert checked['check']['stage'] == '写剧本'
    assert checked['check']['target_id'] == 'doc-long'
    assert checked['check']['revision'] == 3
    assert snapshot(client) == before
    assert not handoffs(client)

    # 缺字段返回具体位置。
    no_target = call(client, 'write', {'action': 'submit_stage_review', 'stage': '写剧本',
                                       'project_id': 'proj-long', 'episode_id': 'ep-long',
                                       'dry_run': True})
    assert no_target['error']['code'] == 'INVALID_ARGUMENT'
    assert no_target['error']['field'] == 'document_id'

    no_stage = call(client, 'write', {'action': 'submit_stage_review', 'dry_run': True})
    assert no_stage['error']['code'] == 'INVALID_ARGUMENT'
    assert no_stage['error']['field'] == 'stage'

    # 结构错误：提示词阶段却交文档编号，位置指向 prompt_id。
    wrong_stage = call(client, 'write', {'action': 'submit_stage_review', 'stage': '写提示词',
                                         'project_id': 'proj-long', 'episode_id': 'ep-long',
                                         'dry_run': True})
    assert wrong_stage['error']['code'] == 'INVALID_ARGUMENT'
    assert wrong_stage['error']['field'] == 'prompt_id'

    # 检查不占审核次数、不留交接；正式提交才登记一次。
    first = ok(client, 'write', submit)
    assert first['review_request_id'] and first['status'] == 'awaiting_harness'
    assert len(handoffs(client)) == 1

    again = ok(client, 'write', submit)
    assert again['review_request_id'] == first['review_request_id']
    assert len(handoffs(client)) == 1

    # 稿件正文和修订在检查与提交过程中保持不变。
    detail = ok(client, 'query', {'action': 'detail', 'resource': 'document',
                                  'document_id': 'doc-long'})
    assert detail['draft'] == '第一场\n第二场' and detail['revision'] == 3


def test_adopted_review_check_reads_handoff_without_creating_run(client):
    seed_workflow(client, revision=3)
    submitted = ok(client, 'write', {'action': 'submit_stage_review', 'stage': '写剧本',
                                     'project_id': 'proj-long', 'episode_id': 'ep-long',
                                     'document_id': 'doc-long'})
    review_id = submitted['review_request_id']
    with client.service.db.transaction() as db:
        handoff_code = ShortIds(client.service.db).code_for(db, 'handoff', review_id)
    before = snapshot(client)

    response = client.post('/api/drama-mcp/director-run/start', json={
        'stage': 'adopted_review', 'review_request_id': handoff_code,
        'author_session_id': 'author-session-1', 'conversation': 'main-chat-1',
        'dry_run': True})
    assert response.status_code == 200, response.text
    data = response.json()['data']
    assert data['dry_run'] is True
    assert data['check']['stage'] == '写剧本'
    assert data['check']['target_id'] == 'doc-long'
    assert data['check']['revision'] == 3
    # 缺少本项目审核规则时指出缺项，但仍不建轮次、不改状态。
    assert data['valid'] is False and data['check']['missing']
    assert snapshot(client) == before
    assert not runs(client)


def test_internal_error_is_sanitized_for_callers_and_keeps_stack_in_control_log():
    """内部错误对外只给脱敏提示，完整堆栈写入本机控制日志便于定位。"""
    events = []
    original = mcp_api._ERROR_SINK
    mcp_api._ERROR_SINK = lambda kind, **fields: events.append((kind, fields))
    try:
        try:
            raise AttributeError("'str' object has no attribute 'items'")
        except Exception as exc:  # noqa: BLE001 这里就是要模拟未预期的内部错误
            data = mcp_api.internal_error('write', exc)
    finally:
        mcp_api._ERROR_SINK = original
    assert data['isError'] is True
    assert data['error']['code'] == 'INTERNAL_ERROR'
    assert '未返回堆栈' in data['error']['message']
    assert events and events[0][0] == 'drama_mcp.internal_error'
    assert 'AttributeError' in events[0][1]['message'], '控制日志应保留完整堆栈用于定位'
    assert 'traceback' not in data['error'], '对调用方的返回不能带堆栈或路径'


# ------------------------------------------------------ B12 研发验收入口
def admin(client, payload, password='123456'):
    return call(client, 'admin', {**payload, 'password': password})


def admin_ok(client, payload, password='123456'):
    data = admin(client, payload, password)
    assert not data.get('isError'), data
    return data['data']


def acceptance_start(client, **overrides):
    payload = {'action': 'acceptance_start', 'project_id': 'proj-long',
               'conversation': 'chat-accept', 'line': '导演设计实测线路',
               'episodes': [1], 'stages': ['director'],
               'promoter': '推进人甲', 'acceptor': '验收人乙',
               'scope': '从采用剧本开工到导演设计放行'}
    payload.update(overrides)
    return admin_ok(client, payload)


def test_admin_acceptance_records_dev_check_separately_from_review(client):
    """B12 四个验收入口可在对话中登记；只写研发验收，不动生产审核与轮次。"""
    seed_workflow(client)
    with client.service.db.transaction() as db:
        client.service.db.add(db, 'drama_pipeline_run', {
            'conversation': 'chat-accept',
            'request': {'episode_id': 'ep-long', 'project_id': 'proj-long'},
            'tasks': [{'id': 'task-1', 'phase': 'production_review', 'state': 'received',
                       'receipt': {'receipt_id': 'receipt-1', 'task_id': 'task-1'}}],
        }, parent='proj-long', status='released', id='run-accept')
    before_handoffs = [row.id for row in handoffs(client)]

    started = acceptance_start(client)
    assert started['status'] == 'running' and started['result'] is None
    assert started['promoter'] == '推进人甲' and started['acceptor'] == '验收人乙'
    assert started['episodes'] == [1] and started['stages'] == ['director']

    listed = admin_ok(client, {'action': 'acceptance_list', 'project_id': 'proj-long',
                               'conversation': 'chat-accept'})
    assert [item['acceptance_id'] for item in listed] == [started['acceptance_id']]
    assert admin_ok(client, {'action': 'acceptance_list', 'project_id': 'proj-long',
                             'conversation': 'other-chat'}) == []

    detail = admin_ok(client, {'action': 'acceptance_detail', 'project_id': 'proj-long',
                               'conversation': 'chat-accept',
                               'acceptance_id': started['acceptance_id']})
    assert detail['result'] is None
    assert [item['run_id'] for item in detail['runs']] == ['run-accept']

    # 收尾必须显式给核验结果；通过须关联实际版本与真实轮次回执。
    no_result = admin(client, {'action': 'acceptance_finish',
                               'acceptance_id': started['acceptance_id'],
                               'conversation': 'chat-accept'})
    assert no_result['error']['code'] == 'INVALID_ARGUMENT'
    no_versions = admin(client, {'action': 'acceptance_finish',
                                 'acceptance_id': started['acceptance_id'],
                                 'conversation': 'chat-accept', 'result': 'pass',
                                 'rounds': [{'run_id': 'run-accept',
                                             'receipt_ids': ['receipt-1']}]})
    assert no_versions['error']['code'] == 'INVALID_ARGUMENT'

    finished = admin_ok(client, {'action': 'acceptance_finish',
                                 'acceptance_id': started['acceptance_id'],
                                 'conversation': 'chat-accept', 'result': 'pass',
                                 'plugin_version': 'plugin-1.6.2',
                                 'service_version': 'backend-1.6.2',
                                 'rounds': [{'run_id': 'run-accept',
                                             'receipt_ids': ['receipt-1'],
                                             'adopted_revision': 1}],
                                 'unverified': ['真实 DSH 并发未测']})
    assert finished['status'] == 'finished' and finished['result'] == 'pass'
    assert finished['rounds'][0]['receipt_ids'] == ['receipt-1']
    assert finished['unverified'] == ['真实 DSH 并发未测']

    with client.service.db.transaction() as db:
        record = db.get(Entity, started['acceptance_id'])
        assert record.kind == 'drama_acceptance_record'
        # 生产审核交接和轮次回执没有被研发验收改写。
        assert [row.id for row in handoffs(client)] == before_handoffs
        assert db.get(Entity, 'run-accept').data['tasks'][0]['receipt']['receipt_id'] == 'receipt-1'


def test_admin_acceptance_checks_control_token_and_conversation(client):
    """B12 验收入口接受本机控制凭证或管理员口令，并校验记录归属对话。"""
    seed_workflow(client)
    # MCP 桥接会自动带本机控制令牌，对话里不必另懂管理员口令。
    token_only = call(client, 'admin', {
        'action': 'acceptance_start', 'project_id': 'proj-long',
        'conversation': 'chat-token', 'line': '导演设计实测线路',
        'episodes': [1], 'stages': ['director'],
        'promoter': '推进人甲', 'acceptor': '验收人乙'})
    assert not token_only.get('isError'), token_only
    assert token_only['data']['status'] == 'running'

    # 管理员口令路径继续可用。
    with_password = admin(client, {'action': 'acceptance_list', 'project_id': 'proj-long',
                                   'conversation': 'chat-token'})
    assert not with_password.get('isError'), with_password
    assert [item['conversation'] for item in with_password['data']] == ['chat-token']

    no_conversation = call(client, 'admin', {'action': 'acceptance_start',
                                             'project_id': 'proj-long'})
    assert no_conversation['error']['code'] == 'INVALID_ARGUMENT'
    assert no_conversation['error']['field'] == 'conversation'

    started = acceptance_start(client)
    other_chat = admin(client, {'action': 'acceptance_finish',
                                'acceptance_id': started['acceptance_id'],
                                'conversation': 'other-chat', 'result': 'fail',
                                'reasons': ['放行回执与项目稿件不一致']})
    assert other_chat['error']['code'] == 'SCOPE_MISMATCH'

    # 缺少本机控制令牌时，中间件直接拒绝，验收入口不可被其他来源调用。
    response = client.post('/api/drama-mcp/admin',
                           json={'action': 'acceptance_list', 'project_id': 'proj-long',
                                 'conversation': 'chat-accept', 'password': '123456'},
                           headers={'x-control-token': ''})
    assert response.status_code == 403

"""v1.6.2 MCP 入口：模型清单与执行设置、图片需求与批量提交、返修、视频引擎参数。"""
import io

from PIL import Image

from backend.database import Entity


def http_ok(response):
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload.get('ok'), payload
    return payload['data']


def seed_episode(client, name='生图入口剧'):
    """建项目、集、分镜段和提示词；只走隔离测试库，不触发生成。"""
    project = http_ok(client.post('/api/drama/projects', json={'name': name}))
    episode = http_ok(client.post('/api/drama/projects/%s/episodes' % project['id'],
                                  json={'no': 1, 'title': '第01集'}))
    scene = http_ok(client.post('/api/drama/episodes/%s/scenes' % episode['id'],
                                json={'title': '办公室', 'location': '办公室', 'time': '日'}))
    segment = http_ok(client.post('/api/drama/episodes/%s/segments' % episode['id'],
                                  json={'no': 1, 'duration': 5, 'intro': '第一段',
                                        'scene_id': scene['id'],
                                        'shot_coverage': [{'shot': 'S01', 'start': 0, 'end': 5}]}))
    prompt = http_ok(client.post('/api/drama/segments/%s/prompts' % segment['id'],
                                 json={'pid': 'A', 'intro': '单人', 'prompt': '第一行\n第二行'}))
    return project, episode, segment, prompt


def png_asset(client, project_id, name):
    """上传一张最小 PNG 素材，供关键帧和参考图使用。"""
    buffer = io.BytesIO()
    Image.new('RGB', (4, 4), 'blue').save(buffer, 'PNG')
    asset = http_ok(client.post('/api/drama/projects/%s/assets' % project_id,
                                json={'type': '场景', 'name': name, 'cat1': '场景图',
                                      'desc': '参照'}))
    response = client.post('/api/drama/assets/%s/file' % asset['id'],
                           files={'file': ('a.png', buffer.getvalue(), 'image/png')})
    assert response.status_code == 200, response.text
    return asset


def create_image_requests(client, project, segment, requests):
    return ok(client, 'write', {'action': 'create_asset_request',
                                'project_id': project['id'],
                                'segment_id': segment['id'],
                                'requests': requests})['requests']


def image_request_payload(image_no, shot='S01', frame=1, **extra):
    return {'slot': 'Picture 1', 'type': '场景', 'need': image_no, 'desc': '分镜图',
            'cat1': '场景', 'gen_prompt': '画面描述', 'gen_mode': 'text_to_image',
            'image_no': image_no, 'shot': shot, 'frame': frame, **extra}


def test_models_query_reports_scope_and_normalizes_capabilities(client):
    """模型清单：未上报时说明范围，自报清单按服务商分开并标能力是否已知。"""
    missing = ok(client, 'query', {'action': 'models'})
    assert missing['source'] == 'not_reported'
    assert missing['complete'] is False
    assert '无法确认完整性' in missing['note'] and '范围' in missing['note']

    reported = ok(client, 'query', {'action': 'models', 'available_models': [
        {'provider': 'deepseek', 'model': 'deepseek-v4', 'available': True,
         'levels': ['low', 'high'], 'supports_off': True, 'supports_auto': True,
         'capabilities_known': True},
        {'provider': 'other', 'model': 'deepseek-v4', 'available': False},
    ]})
    assert reported['source'] == 'caller_reported' and reported['count'] == 2
    assert [item['provider'] for item in reported['available_models']] == ['deepseek', 'other']
    assert reported['level_options'] == ['high', 'low']
    assert reported['unavailable_models'] == ['deepseek-v4']
    assert reported['capabilities_unknown'] == ['deepseek-v4']
    assert reported['available_models'][1]['capabilities_known'] is False


def test_run_settings_reads_start_effective_and_authorization(client):
    """任务执行设置：发起设置、授权覆盖后的实际设置和授权范围都可追溯。"""
    project, episode, segment, prompt = seed_episode(client, '设置剧')
    settings = {'provider': 'deepseek', 'model': 'deepseek-v4',
                'reasoning_effort': 'high', 'source': 'user', 'initiator': 'chat-a',
                'recorded_at': '2026-12-13T10:00:00+08:00'}
    authorization = {'target': {'reasoning_effort': 'max'}, 'scope': 'run',
                     'source': 'user', 'authorized_at': '2026-12-13T10:05:00+08:00',
                     'expires_at': 4102444800, 'on_expiry': 'restore'}
    with client.service.db.transaction() as db:
        client.service.db.add(db, 'drama_pipeline_run', {
            'conversation': 'chat-a', 'request': {}, 'adopted': {},
            'task_settings': settings,
            'task_settings_authorization': authorization,
            'available_models': [{'provider': 'deepseek', 'model': 'deepseek-v4',
                                  'available': True, 'levels': ['high', 'max']}],
        }, status='running', parent=project['id'], id='run-settings')

    view = ok(client, 'query', {'action': 'run_settings', 'run_id': 'run-settings'})
    assert view['task_settings']['model'] == 'deepseek-v4'
    assert view['task_settings_effective']['basis'] == 'authorization'
    assert view['task_settings_effective']['reasoning_effort'] == 'max'
    assert view['task_settings_authorization']['active'] is True
    assert '用户授权切换' in view['task_settings_text']

    models = ok(client, 'query', {'action': 'models', 'run_id': 'run-settings'})
    assert models['source'] == 'run_record' and models['complete'] is True
    assert models['available_models'][0]['levels'] == ['high', 'max']
    assert models['run_settings']['task_settings_authorization']['scope'] == 'run'


def test_image_requests_and_dependencies_expose_status_and_levels(client):
    """图片需求：状态、缺项、复用来源、可选原因、历史入口和依赖层级一次可读。"""
    project, episode, segment, prompt = seed_episode(client, '图需剧')
    first = create_image_requests(client, project, segment, [
        image_request_payload('K1', **{'gen_mode': 'text_to_image'})])
    k1 = first[0]['id']
    second = ok(client, 'write', {'action': 'create_asset_request',
                                  'project_id': project['id'],
                                  'segment_id': segment['id'],
                                  'slot': 'Picture 1', 'type': '场景', 'need': 'K2',
                                  'desc': '分镜图', 'cat1': '场景',
                                  'gen_prompt': '画面描述', 'gen_mode': 'reference_to_image',
                                  'image_no': 'K2', 'shot': 'S01', 'frame': 1,
                                  'references': [{'request_id': k1, 'purpose': '上一帧'}]})
    k2 = second['id']

    data = ok(client, 'query', {'action': 'image_requests', 'episode_id': episode['id']})
    items = {item['image_no']: item for item in data['items']}
    assert data['project_id'] == project['id'] and data['count'] == 2
    assert items['K1']['level'] == 1 and items['K1']['selectable'] is True
    assert items['K1']['status'] == 'ready'
    assert items['K2']['level'] == 2 and items['K2']['selectable'] is False
    assert '上游' in items['K2']['selectable_reason']
    assert items['K2']['missing']
    assert any(missing.get('request_id') == k1 for missing in items['K2']['missing'])
    for field in ('request_id', 'image_no', 'shot', 'frame', 'segment_ids', 'purpose',
                  'status_label', 'revision', 'prompt', 'history'):
        assert field in items['K1'], field
    assert items['K1']['history'] == [] or isinstance(items['K1']['history'], list)

    filtered = ok(client, 'query', {'action': 'image_requests', 'episode_id': episode['id'],
                                    'image_no': 'K2'})
    assert filtered['count'] == 1 and filtered['items'][0]['image_no'] == 'K2'

    graph = ok(client, 'query', {'action': 'image_dependencies', 'episode_id': episode['id']})
    assert graph['edges'] and graph['edges'][0]['from'] == k1 and graph['edges'][0]['to'] == k2
    assert graph['cycles'] == [] and graph['blocked'] == []
    assert any(group for group in graph['levels'])


def test_image_dependencies_report_cycles(client):
    """循环引用要标出路径并阻止相关图位开工。"""
    project, episode, segment, prompt = seed_episode(client, '循环剧')
    created = create_image_requests(client, project, segment, [
        image_request_payload('L1', **{'gen_mode': 'text_to_image'}),
        image_request_payload('L2', **{'gen_mode': 'text_to_image'}),
    ])
    a, b = created[0]['id'], created[1]['id']
    with client.service.db.transaction() as db:
        row = db.get(Entity, a)
        client.service.db.change(row, {**row.data, 'references': [
            {'request_id': b, 'purpose': '互引'}]})
        row = db.get(Entity, b)
        client.service.db.change(row, {**row.data, 'references': [
            {'request_id': a, 'purpose': '互引'}]})
    graph = ok(client, 'query', {'action': 'image_dependencies', 'episode_id': episode['id']})
    assert graph['cycles'] and graph['cycles'][0]['path']
    assert len(graph['blocked']) == 2
    requests = ok(client, 'query', {'action': 'image_requests', 'episode_id': episode['id']})
    assert all(item['selectable'] is False for item in requests['items'])
    assert any('循环' in (item['selectable_reason'] or '') for item in requests['items'])


def test_batch_submit_dedupes_and_keeps_engine_fixed(client, monkeypatch):
    """批量提交：去重请求号、逐项原因、图片固定 ComfyUI；入队用桩，不连真实引擎。"""
    project, episode, segment, prompt = seed_episode(client, '批量剧')
    first = create_image_requests(client, project, segment, [
        image_request_payload('B1', **{'gen_mode': 'text_to_image'})])
    b1 = first[0]['id']
    b2 = ok(client, 'write', {'action': 'create_asset_request',
                              'project_id': project['id'],
                              'segment_id': segment['id'],
                              'slot': 'Picture 1', 'type': '场景', 'need': 'B2',
                              'desc': '分镜图', 'cat1': '场景',
                              'gen_prompt': '画面描述', 'gen_mode': 'reference_to_image',
                              'image_no': 'B2', 'shot': 'S01', 'frame': 1,
                              'references': [{'request_id': b1, 'purpose': '母版'}]})['id']
    view = ok(client, 'query', {'action': 'image_requests', 'episode_id': episode['id']})
    revisions = {item['request_id']: item['revision'] for item in view['items']}
    calls = []

    def stub_enqueue(request_id, options):
        calls.append((request_id, options))
        return {'id': 'stub-' + request_id, 'status': 'queued'}

    queue = client.app.state.drama_queue
    monkeypatch.setattr(queue, 'enqueue_image', stub_enqueue)
    result = ok(client, 'write', {'action': 'submit_image_requests',
                                  'episode_id': episode['id'],
                                  'engine': 'comfyui', 'dedupe_key': 'mcp-batch-1',
                                  'items': [
                                      {'request_id': b1, 'revision': revisions[b1]},
                                      {'request_id': b1, 'revision': revisions[b1]},
                                      {'request_id': b2, 'revision': revisions[b2]},
                                  ]})
    assert result['engine'] == 'comfyui' and result['source'] == 'mcp'
    assert result['accepted'] == 1 and len(result['tasks']) == 1
    assert result['tasks'][0]['request_id'] == b1
    assert any(item['code'] == 'DUPLICATE' for item in result['skipped'])
    assert any(item['request_id'] == b2 for item in result['deferred'])
    assert len(calls) == 1 and calls[0][0] == b1
    # 桩拦住真实入队：没有生成任务写入隔离库，也没有真实引擎调用。
    with client.service.db.transaction() as db:
        assert client.service.db.list(db, 'drama_job') == []
        row = db.get(Entity, b1)
        assert row.data.get('batch_dedupe_key') == 'mcp-batch-1'

    wrong_revision = ok(client, 'write', {'action': 'submit_image_requests',
                                          'episode_id': episode['id'], 'engine': 'comfyui',
                                          'items': [{'request_id': b1,
                                                     'revision': revisions[b1] + 5}]})
    assert wrong_revision['accepted'] == 0
    assert wrong_revision['skipped'][0]['code'] == 'REVISION_CHANGED'

    rejected = call(client, 'write', {'action': 'submit_image_requests',
                                      'episode_id': episode['id'], 'engine': 'tela',
                                      'items': [{'request_id': b1}]})
    assert rejected['error']['code'] == 'INVALID_ARGUMENT'
    assert len(calls) == 1


def test_repair_opinions_and_impact_list_decision_reasons(client):
    """返修意见与影响清单：用户版本、实际采用版本、重做/人工判断/沿用及理由。"""
    project, episode, segment, prompt = seed_episode(client, '返修剧')
    frame_asset = png_asset(client, project['id'], '帧图')
    reference_asset = png_asset(client, project['id'], '参考图')
    frame = ok(client, 'write', {'action': 'publish_keyframe',
                                 'segment_id': segment['id'], 'shot': 'S01', 'frame': 1,
                                 'asset_id': frame_asset['id'],
                                 'references': [{'asset_id': reference_asset['id'],
                                                 'purpose': '上一帧'}]})
    review_path = '/api/drama/segments/%s/keyframes/review' % segment['id']
    http_ok(client.post(review_path, json={
        'keyframe_id': frame['id'], 'status': 'changes_requested',
        'reference_id': reference_asset['id'], 'note': '参考图人物朝向不对'}))
    http_ok(client.post(review_path, json={
        'keyframe_id': frame['id'], 'status': 'changes_requested',
        'note': '整张光线偏暗'}))

    opinions = ok(client, 'query', {'action': 'repair_opinions', 'episode_id': episode['id'],
                                    'status': '待处理'})
    assert opinions['count'] == 1
    item = opinions['items'][0]
    assert item['keyframe_id'] == frame['id'] and item['status'] == '待处理'
    assert any('人物朝向' in note.get('text', '') for note in item['notes'])
    assert any('光线' in note.get('text', '') for note in item['notes'])
    assert item['adopted_version']['asset_id'] == frame_asset['id']
    assert item['user_seen_version']['asset_id'] == reference_asset['id']
    assert item['history_executor'] == []
    assert '无法核实' in item['history_executor_note']
    assert ok(client, 'query', {'action': 'repair_opinions',
                                'episode_id': episode['id'],
                                'shot': 'S99'})['count'] == 0

    created = create_image_requests(client, project, segment, [
        image_request_payload('R1', **{'gen_mode': 'text_to_image'}),
        image_request_payload('R2', **{'gen_mode': 'text_to_image'}),
    ])
    first, second = created[0]['id'], created[1]['id']
    with client.service.db.transaction() as db:
        row = db.get(Entity, second)
        client.service.db.change(row, {**row.data, 'references': [
            {'request_id': first, 'purpose': '沿用上游'}]})
    impact = ok(client, 'query', {'action': 'repair_impact', 'episode_id': episode['id'],
                                  'request_ids': [first]})
    assert impact['changed'] == [first]
    affected = {entry['request_id']: entry for entry in impact['affected']}
    assert second in affected and affected[second]['decision'] == 'needs_review'
    assert affected[second]['decision_label'] == '需人工判断'
    assert impact['summary']['需人工判断'] >= 1
    assert '实际生成记录' in affected[second]['reason']


def test_repair_restore_modes_and_handoff(client):
    """恢复旧图区分简单/复杂，复杂先要用户确认；交回作者给出可执行信息。"""
    project, episode, segment, prompt = seed_episode(client, '恢复剧')
    old_asset = png_asset(client, project['id'], '旧图')
    created = create_image_requests(client, project, segment, [
        image_request_payload('S1', **{'gen_mode': 'text_to_image'}),
        image_request_payload('S2', **{'gen_mode': 'text_to_image'}),
        image_request_payload('S3', **{'gen_mode': 'text_to_image'}),
    ])
    alone, depended, other = created[0]['id'], created[1]['id'], created[2]['id']
    media_key = old_asset['id'] + '.png'
    history = [{'kind': 'generated', 'asset_id': old_asset['id'], 'version': 1,
                'media_key': media_key, 'mime': 'image/png', 'status': 'done'}]
    with client.service.db.transaction() as db:
        for request_id in (alone, depended):
            row = db.get(Entity, request_id)
            client.service.db.change(row, {**row.data, 'image_history': list(history)})
        row = db.get(Entity, other)
        client.service.db.change(row, {**row.data, 'references': [
            {'request_id': depended, 'purpose': '下游'}]})

    simple = ok(client, 'write', {'action': 'restore_image_request',
                                  'request_id': alone, 'restore_mode': 'simple',
                                  'asset_id': old_asset['id']})
    assert simple['mode'] == 'simple' and simple['requires_confirmation'] is False
    assert simple['restored']['asset_id'] == old_asset['id']

    complex_plan = ok(client, 'write', {'action': 'restore_image_request',
                                        'request_id': depended,
                                        'restore_mode': 'complex',
                                        'asset_id': old_asset['id']})
    assert complex_plan['requires_confirmation'] is True
    assert complex_plan['mode'] == 'complex'
    assert complex_plan['proposed']['reasons']
    assert isinstance(complex_plan['affected_tasks'], list)

    handoff = ok(client, 'query', {'action': 'repair_handoff', 'episode_id': episode['id'],
                                   'request_ids': [alone]})
    assert handoff['available'] is False and handoff['mode'] == 'manual'
    assert handoff['target']['request_ids'] == [alone]
    assert str(episode['id']) in handoff['handoff']['message']

    with client.service.db.transaction() as db:
        client.service.db.add(db, 'drama_pipeline_run', {
            'conversation': 'chat-image-review', 'request': {'episode_id': episode['id']},
            'production_stage': 'image_review',
            'tasks': [{'id': 'task-1', 'phase': 'image_review', 'state': 'received',
                       'agent': 'agent-image-1'}],
        }, status='running', parent=project['id'], id='run-image-review')
    handoff = ok(client, 'query', {'action': 'repair_handoff', 'episode_id': episode['id'],
                                   'request_ids': [alone]})
    assert handoff['available'] is True and handoff['mode'] == 'original_session'
    assert handoff['original_author']['conversation'] == 'chat-image-review'
    assert handoff['handoff']['agent'] == 'agent-image-1'


def test_submit_videos_saves_engine_and_rejects_unknown_params(client, monkeypatch):
    """视频提交：默认 Tela、可切 ComfyUI，引擎与参数随任务保存；入队用桩。"""
    project, episode, segment, prompt = seed_episode(client, '视频剧')
    second_prompt = http_ok(client.post('/api/drama/segments/%s/prompts' % segment['id'],
                                       json={'pid': 'B', 'intro': '双人',
                                             'prompt': '第三行\n第四行'}))
    queue = client.app.state.drama_queue
    calls = []

    def stub_enqueue(segment_id, options):
        calls.append((segment_id, options))
        return {'id': 'stub-' + str(len(calls)), 'status': 'queued'}

    monkeypatch.setattr(queue, 'enqueue', stub_enqueue)
    default = ok(client, 'write', {'action': 'submit_videos',
                                   'segment_id': segment['id'], 'prompt_id': prompt['id']})
    assert default['engine'] == 'tela' and default['source'] == 'mcp'
    assert default['accepted'] == 1 and calls[0][1]['engine'] == 'tela'
    assert calls[0][1]['source'] == 'mcp' and calls[0][1]['engine_params'] == {}

    comfy = ok(client, 'write', {'action': 'submit_videos',
                                 'segment_id': segment['id'], 'prompt_id': prompt['id'],
                                 'engine': 'comfyui', 'engine_params': {'seed': 42}})
    assert comfy['engine'] == 'comfyui' and calls[1][1]['engine_params'] == {'seed': 42}

    batch = ok(client, 'write', {'action': 'submit_videos',
                                 'prompt_ids': [prompt['id'], second_prompt['id']],
                                 'engine': 'tela'})
    assert batch['accepted'] == 2 and len(calls) == 4

    bad_params = call(client, 'write', {'action': 'submit_videos',
                                        'segment_id': segment['id'],
                                        'engine_params': {'steps': 8}})
    assert bad_params['error']['code'] == 'INVALID_ARGUMENT'
    bad_engine = call(client, 'write', {'action': 'submit_videos',
                                        'segment_id': segment['id'], 'engine': 'other'})
    assert bad_engine['error']['code'] == 'INVALID_ARGUMENT'
    tela_pass2 = call(client, 'write', {'action': 'submit_videos',
                                        'segment_id': segment['id'],
                                        'stage': 'pass2', 'engine': 'tela'})
    assert tela_pass2['error']['code'] == 'INVALID_ARGUMENT'
    assert len(calls) == 4
    # 桩拦住真实入队：隔离库没有生成任务，未连接任何真实引擎或子进程。
    with client.service.db.transaction() as db:
        assert client.service.db.list(db, 'drama_job') == []

def test_video_engine_defaults_and_validation_are_pure(client):
    """视频引擎口径是入口层的纯校验：默认 Tela、参数只收 seed、Tela 不接二采。"""
    from backend.drama.mcp_api import DramaMcp

    mcp = DramaMcp(client.service)
    assert mcp._video_engine({}) == ('tela', {}, 'pass1')
    assert mcp._video_engine({'engine': 'comfyui', 'engine_params': {'seed': 7},
                              'stage': 'pass2'}) == ('comfyui', {'seed': 7}, 'pass2')
    for bad in ({'engine': 'other'}, {'engine_params': {'steps': 8}},
                {'engine_params': {'seed': 'x'}},
                {'engine': 'tela', 'stage': 'pass2'}, {'stage': 'pass3'}):
        try:
            mcp._video_engine(bad)
        except Exception as exc:  # DramaError
            assert getattr(exc, 'code', '') == 'INVALID_ARGUMENT', exc
        else:
            raise AssertionError('应当拒绝：%r' % (bad,))

def test_repair_actions_accept_six_digit_request_codes(client):
    """图片需求六位短编号在返修入口可解析；未登记的六位编号明确报错，不回退成长编号。"""
    from backend.drama.short_ids import ShortIds

    project, episode, segment, prompt = seed_episode(client, '短编号剧')
    created = create_image_requests(client, project, segment, [
        image_request_payload('C1', **{'gen_mode': 'text_to_image'})])
    request_id = created[0]['id']
    with client.service.db.transaction() as db:
        code = ShortIds(client.service.db).code_for(db, 'asset_request', request_id,
                                                    scope=project['id'])
    impact = ok(client, 'query', {'action': 'repair_impact', 'episode_id': episode['id'],
                                  'request_ids': [code]})
    assert impact['changed'] == [request_id]
    assert impact['request_ids'] == [request_id]

    unknown = call(client, 'write', {'action': 'replace_image_request',
                                     'request_id': 'ABCDEF'})
    assert unknown.get('isError') is True
    assert unknown['error']['code'] in ('NOT_FOUND', 'INVALID_ARGUMENT', 'SCOPE_MISMATCH')


# ---------------------------------------------------------------- 派工身份与任务恢复
def seed_binding(client, run_id='run-bind', conversation='driver-chat', dispatcher='driver-1',
                 run_status='running', task_updates=None, extra_runs=()):
    """隔离库里的轮次与任务；作者、调度和接管代次按派工记录登记。"""
    with client.service.db.transaction() as db:
        if db.get(Entity, 'proj-bind') is None:
            client.service.db.add(db, 'drama_project', {'name': '派工恢复剧'},
                                  id='proj-bind')
        task = {'id': 'task-bind', 'phase': 'world_release', 'name': '世界放行',
                'outputs': ['assets', 'scenes'], 'agent': 'author-1', 'state': 'running',
                'claimed_at': 100, 'assigned_at': 90, 'order': 0}
        task.update(task_updates or {})
        row = client.service.db.add(
            db, 'drama_pipeline_run',
            {'conversation': conversation, 'request': {},
             'dispatch_owner': {'agent_id': dispatcher, 'takeovers': 1},
             'adopted': {'document_id': 'doc-long', 'revision': 1},
             'tasks': [task], 'agents': {}, 'documents': {}},
            status=run_status, parent='proj-bind', id=run_id)
        run_code = ShortIds(client.service.db).code_for(db, 'run', run_id, scope='proj-bind')
        task_code = ShortIds(client.service.db).code_for(db, 'task', task['id'], scope='proj-bind')
        others = []
        for other_id, other_dispatcher in extra_runs:
            other = client.service.db.add(
                db, 'drama_pipeline_run',
                {'conversation': 'driver-chat', 'request': {},
                 'dispatch_owner': {'agent_id': other_dispatcher, 'takeovers': 0},
                 'adopted': {'document_id': 'doc-long', 'revision': 1},
                 'tasks': [dict(task, id='task-' + other_id)], 'agents': {}, 'documents': {}},
                status='running', parent='proj-bind', id=other_id)
            others.append(other_id)
    return {'run_id': run_id, 'run_code': run_code, 'task_id': task['id'],
            'task_code': task_code, 'extra_runs': others}


def test_admin_restore_scheduler_without_starting_run(client):
    scope = seed_binding(client)
    payload = {'action': 'restore_scheduler', 'dispatcher': 'new-driver', 'reason': '旧对话删除',
               'run_id': scope['run_code'], 'project_id': 'proj-bind'}
    assert admin(client, payload, password='wrong').get('isError')
    pending = admin_ok(client, payload)
    assert pending['status'] == 'handover_pending' and pending['dispatcher'] == 'driver-1'
    with client.service.db.transaction() as db:
        assert db.get(Entity, scope['run_id']).data['dispatch_owner']['agent_id'] == 'driver-1'
    auth = {'conversation': 'new-driver', 'dispatcher': 'new-driver', 'delegate_capable': True,
            'target_resolution': {'agent_id': 'new-driver', 'verified': True, 'delegate_capable': True},
            'handover_id': pending['pending_handover']['handover_id']}
    route = '/api/drama-mcp/director-run/%s/takeover' % scope['run_code']
    restored = client.post(route, json=auth).json()['data']
    assert restored['dispatcher'] == 'new-driver'
    assert client.post(route, json=auth).json()['data']['reused'] is True
    assert admin_ok(client, payload)['takeovers'] == restored['takeovers']
    with client.service.db.transaction() as db:
        run = db.get(Entity, scope['run_id'])
        assert run.status == 'running'
        task = run.data['tasks'][0]
        assert task['original_agent'] == 'author-1' and task['agent'] != 'author-1'
        assert task['state'] == 'ready' and task.get('claimed_at') is None
        assert run.data['dispatch_owner']['history'][-1]['by'] == 'admin'


class _BindingRuns:
    """轮次侧替身：只提供任务定位与恢复所需的最小方法，不触碰生成与真实服务。"""

    short_ids = None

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


def test_recovery_query_locates_run_by_short_code_and_rejects_wrong_identity(client, monkeypatch):
    """任务恢复查询：短码定位轮次、省略任务唯一匹配、跨会话/跨轮次拒绝且不泄露。"""
    scope = seed_binding(client)
    monkeypatch.setattr(mcp_api.DramaMcp, '_director_runs',
                        lambda self: _BindingRuns())
    base = {'action': 'dispatch_binding', 'conversation': 'driver-1'}

    by_run = ok(client, 'query', {**base, 'run_id': scope['run_code'],
                                  'task_id': scope['task_code']})
    assert by_run['run_id'] == scope['run_id'] and by_run['run_code'] == scope['run_code']
    assert by_run['task_id'] == scope['task_id'] and by_run['task_code'] == scope['task_code']
    assert by_run['author'] == 'author-1' and by_run['dispatcher'] == 'driver-1'
    assert by_run['takeover_generation'] == 1 and by_run['claimed'] is True
    assert by_run['delivery_mode'] == 'document' and by_run['category'] == 'running'
    assert by_run['auto_dispatch_allowed'] is False      # 已领取，不再自动派工
    assert 'next_action' in by_run

    # 已知任务短码可定位所属轮次；长短编号结果一致。
    by_task_code = ok(client, 'query', {**base, 'run_id': scope['task_code'],
                                        'task_id': scope['task_code']})
    by_long = ok(client, 'query', {**base, 'run_id': scope['run_id'],
                                   'task_id': scope['task_id']})
    assert by_task_code['run_id'] == by_long['run_id'] == scope['run_id']

    # 省略任务且只有一个匹配时自动关联。
    auto = ok(client, 'query', {**base, 'run_id': scope['run_code']})
    assert auto['task_id'] == scope['task_id'] and auto['task_code'] == scope['task_code']

    # 跨会话：不泄露轮次和任务内容，只给稳定原因码与下一步。
    other_chat = call(client, 'query', {**base, 'conversation': 'other-chat',
                                        'run_id': scope['run_code']})
    assert other_chat['error']['code'] == 'DISPATCH_SESSION_MISMATCH'
    assert 'reason_code' in other_chat['error'] and 'next_action' in other_chat['error']
    assert scope['task_code'] not in str(other_chat)

    # 跨轮次任务短码被拒；轮次里逐项列出候选任务短码。
    with client.service.db.transaction() as db:
        client.service.db.add(db, 'drama_pipeline_run',
                              {'conversation': 'driver-chat', 'request': {},
                               'dispatch_owner': {'agent_id': 'driver-1', 'takeovers': 1},
                               'adopted': {'document_id': 'doc-long', 'revision': 1},
                               'tasks': [{'id': 'task-other', 'phase': 'world_release',
                                          'state': 'ready', 'agent': 'author-1'}],
                               'agents': {}, 'documents': {}},
                              status='running', parent='proj-bind', id='run-other')
        other_code = ShortIds(client.service.db).code_for(
            db, 'task', 'task-other', scope='proj-bind')
    mismatch = call(client, 'query', {**base, 'run_id': scope['run_code'],
                                      'task_id': other_code})
    assert mismatch['error']['code'] == 'TASK_NOT_IN_RUN'
    assert mismatch['error']['candidates'][0]['task_code'] == scope['task_code']

    # 多项匹配：不擅自选一个，列出该作者可查看的任务短码。
    with client.service.db.transaction() as db:
        run = db.get(Entity, 'run-other')
        client.service.db.change(run, {**run.data, 'tasks': [
            {'id': 'task-other', 'phase': 'world_release', 'state': 'ready',
             'agent': 'author-1'}]})
    multiple = call(client, 'query', base)
    assert multiple['error']['code'] == 'TASK_NOT_IN_RUN'
    codes = {item['task_code'] for item in multiple['error']['candidates']}
    assert scope['task_code'] in codes and other_code in codes


def test_mcp_candidates_watch_and_reassign_actions_route_to_same_run_checks(client, monkeypatch):
    """MCP 新动作只做参数编排：候选查询、确认、监督登记和接手确认都落到轮次侧同一校验器。"""
    scope = seed_binding(client)
    calls = []

    class Runs:
        def candidates(self, run_id, conversation, payload):
            calls.append(('candidates', run_id, conversation, payload))
            return {'state': 'multiple', 'candidate_set_version': 'v1',
                    'candidates': [{'candidate_code': 'cand-a'}],
                    'excluded': [{'candidate_code': 'bad-1', 'reason_code': 'validation_failed'}]}

        def confirm_candidate(self, run_id, conversation, payload):
            calls.append(('confirm_candidate', run_id, conversation, payload))
            return {'confirmed': True, 'selected': {'candidate_code': 'cand-a'},
                    'candidate_set_version': 'v2'}

        def watch(self, run_id, conversation, payload):
            calls.append(('watch', run_id, conversation, payload))
            return {'run_id': run_id, 'watch': {'active': True, 'generation': 1},
                    'sequence': 3}

        def ack_notices(self, run_id, conversation, payload):
            calls.append(('ack_notices', run_id, conversation, payload))
            return {'run_id': run_id, 'acked': 1, 'acked_notice_ids': ['n-1'],
                    'pending_count': 0, 'recipient': conversation,
                    'target': {'run_id': run_id}}

        def confirm_reassign(self, run_id, conversation, payload):
            calls.append(('confirm_reassign', run_id, conversation, payload))
            return {'reassign_confirmed': True, 'pending_id': payload.get('pending_id'),
                    'dispatch_binding': {'run_id': run_id}}

        def _locate_run(self, db, run_id, payload):
            return type('Row', (), {'id': scope['run_id']})()

    monkeypatch.setattr(mcp_api.DramaMcp, '_director_runs', lambda self: Runs())
    monkeypatch.setattr(mcp_api.DramaMcp, '_submission_scope',
                        lambda self, db, runs, payload, **kwargs: {
                            'run_id': scope['run_id'], 'task_id': scope['task_id']})
    monkeypatch.setattr(mcp_api.DramaMcp, '_resolve_dispatch_scope',
                        lambda self, db, runs, payload: {
                            'run_id': scope['run_id'], 'task_id': scope['task_id']})

    listed = ok(client, 'query', {
        'action': 'delivery_candidates', 'task_id': scope['task_code'],
        'conversation': 'driver-chat', 'agent': 'author-1'})
    assert listed['candidate_set_version'] == 'v1'
    assert listed['excluded'][0]['reason_code'] == 'validation_failed'

    selected = ok(client, 'write', {
        'action': 'confirm_delivery_candidate', 'task_id': scope['task_code'],
        'conversation': 'driver-chat', 'agent': 'author-1',
        'candidate_code': 'cand-a', 'candidate_set_version': 'v1',
        'acknowledge_unavailable': True})
    assert selected['confirmed'] is True
    assert calls[-1][0] == 'confirm_candidate'
    assert calls[-1][3]['candidate_code'] == 'cand-a'
    assert calls[-1][3]['acknowledge_unavailable'] is True

    watched = ok(client, 'write', {
        'action': 'watch_director_run', 'run_id': scope['run_code'],
        'conversation': 'driver-chat', 'dispatcher': 'driver-1',
        'supervisor_id': 'driver-1', 'state': 'watching'})
    assert watched['watch']['active'] is True
    assert calls[-1][0] == 'watch' and calls[-1][2] == 'driver-chat'

    acked = ok(client, 'write', {
        'action': 'ack_notices', 'run_id': scope['run_code'],
        'conversation': 'driver-chat', 'dispatcher': 'driver-1',
        'notice_ids': ['n-1']})
    assert acked['acked'] == 1 and acked['acked_notice_ids'] == ['n-1']
    assert acked['pending_count'] == 0 and acked['recipient'] == 'driver-chat'
    assert calls[-1][0] == 'ack_notices' and calls[-1][2] == 'driver-chat'
    assert calls[-1][3]['notice_ids'] == ['n-1']

    confirmed = ok(client, 'write', {
        'action': 'confirm_director_reassign', 'run_id': scope['run_code'],
        'pending_id': 'pending-1', 'conversation': 'author-2',
        'dispatcher': 'driver-1'})
    assert confirmed['reassign_confirmed'] is True
    assert confirmed['pending_id'] == 'pending-1'
    assert calls[-1][0] == 'confirm_reassign'
    assert calls[-1][1] == scope['run_id'] and calls[-1][2] == 'author-2'


def test_pipeline_task_actions_reject_unauthorized_submitter_and_unclaimed_task(client, monkeypatch):
    """MCP 派工任务入口：授权范围外的提交人、调度会话与领取记录不成立时按稳定原因码拒绝。"""
    scope = seed_binding(client)
    monkeypatch.setattr(mcp_api.DramaMcp, '_director_runs', lambda self: _BindingRuns())
    run = {'run_id': scope['run_code'], 'conversation': 'driver-1',
           'result': {'assets': [], 'scenes': []}}

    unauthorized = call(client, 'write', {'action': 'check_director_task', **run,
                                          'task_id': scope['task_code'],
                                          'author': 'author-2'})
    assert unauthorized['error']['code'] == 'SUBMITTER_NOT_AUTHORIZED'
    assert '本轮授权范围' in unauthorized['error']['message']
    assert unauthorized['error']['reason_code'] == 'SUBMITTER_NOT_AUTHORIZED'
    assert unauthorized['error']['next_action']

    wrong_chat = call(client, 'write', {'action': 'check_director_task', **run,
                                        'conversation': 'other-chat',
                                        'task_id': scope['task_code'],
                                        'agent': 'author-1'})
    assert wrong_chat['error']['code'] == 'DISPATCH_SESSION_MISMATCH'

    no_run = call(client, 'write', {'action': 'submit_director_task',
                                    'conversation': 'driver-1', 'run_id': 'run-missing',
                                    'result': {}})
    assert no_run['error']['code'] == 'RUN_NOT_FOUND'

    unclaimed = seed_binding(client, run_id='run-free', task_updates={'state': 'ready',
                                                                      'claimed_at': None})
    refused = call(client, 'write', {'action': 'submit_director_task',
                                     'conversation': 'driver-1',
                                     'run_id': unclaimed['run_code'],
                                     'task_id': unclaimed['task_code'],
                                     'agent': 'author-1', 'result': {}})
    assert refused['error']['code'] == 'NOT_CLAIMED'
    assert '未领取' in refused['error']['message']


def test_world_writer_change_from_mcp_with_short_codes(client):
    ids = seed_binding(client, task_updates={'scope': None})
    with client.service.db.transaction() as db:
        row = db.get(Entity, ids['run_id'])
        client.service.db.change(row, {**row.data, 'production_stage': 'world',
            'request': {'episode_id': 'ep2'}, 'steps': {'world': {'instructions': '自检', 'rules': []}},
            'project': {'name': '隔离测试'}, 'script': '本集', 'director': '导演稿', 'fingerprint': 'fp',
            'adopted_script': {}, 'issues': [], 'skill_refs': [], 'rules': {}, 'world_draft': {}, 'world': [],
            'world_resolutions': {}, 'document_delivery': ['world_release'], 'policy': {}})
    ref = dict(run_id=ids['run_code'], task_id=ids['task_code'], conversation='driver-1')
    view = ok(client, 'query', {**ref, 'action': 'dispatch_binding'})
    packet = ok(client, 'write', {**ref, 'action': 'claim_director_task', 'reason': '接替作者',
                                  'expected_sequence': view['sequence'], 'reassign_to': 'writer-2'})
    assert packet['dispatch_binding']['writer_generation'] == 1
    assert packet['agent'] == 'writer-2' and packet['delivery'] == 'tool'
    assert packet['script'] == '本集'


def test_recovery_query_reuses_platform_entry(client):
    """真实平台恢复入口：MCP 只转发并平铺绑定字段，不另造定位和身份实现。"""
    scope = seed_binding(client)
    assert client.app.state.stage_reviews.harness_reviews is not None
    view = ok(client, 'query', {'action': 'dispatch_binding', 'conversation': 'driver-1',
                                'run_id': scope['task_code']})
    binding = view['dispatch_binding']
    assert view['run_id'] == scope['run_id'] and view['run_code'] == scope['run_code']
    assert binding['task_id'] == scope['task_id'] and binding['task_code'] == scope['task_code']
    assert binding['author'] == 'author-1' and binding['dispatcher'] == 'driver-1'
    assert binding['delivery_mode'] in ('document', 'tool')
    assert view['status'] == 'running' and view['recovered'] is True
    assert view['author_matches'] is None and 'next_action' in view

    wrong_author = call(client, 'query', {'action': 'dispatch_binding',
                                          'conversation': 'driver-1',
                                          'run_id': scope['run_code'],
                                          'task_id': scope['task_code'],
                                          'author': 'author-2'})
    assert wrong_author['error']['code'] == 'AUTHOR_MISMATCH'
    assert wrong_author['error']['next_action']
    # 其他对话不泄露轮次、任务和项目资料。
    other_chat = call(client, 'query', {'action': 'dispatch_binding',
                                        'conversation': 'other-chat',
                                        'run_id': scope['run_code']})
    assert other_chat['error']['code'] == 'RUN_NOT_FOUND'
    assert scope['task_code'] not in str(other_chat)


# ---------------------------------------------------------------- 交稿授权与自动接手登记
SUBMISSION_RESULT = {'初版规划': {'标题': '开场', '内容': '海边清晨'}}


def seed_submission_run(client, *, run_id='run-submit', author='author-1', reviewer=None,
                        task_updates=None):
    """隔离库里的创作轮次：开工会话、当前调度者、原作者和任务领取记录按平台口径登记。"""
    with client.service.db.transaction() as db:
        client.service.db.add(db, 'drama_project', {'name': '交稿授权剧'}, id='proj-sub')
        steps = {'ideas': {'name': '创意方向', 'outputs': ['初版规划']},
                 'analysis': {'name': '导演分析', 'outputs': ['导演分析']}}
        agents = {'director': author}
        if reviewer:
            agents['review_1'] = reviewer
        task = {'id': 'task-submit', 'phase': 'ideas', 'name': '创意方向',
                'outputs': ['初版规划'], 'scope': None, 'agent': author,
                'state': 'running', 'claimed_at': 100, 'claim_agent': author,
                'assigned_at': 90, 'order': 0}
        task.update(task_updates or {})
        client.service.db.add(
            db, 'drama_pipeline_run',
            {'conversation': 'driver-chat',
             'dispatch_owner': {'agent_id': 'dispatcher-1', 'takeovers': 0},
             'request': {'project_id': 'proj-sub', 'episode_id': 'ep-sub'},
             'adopted': {'document_id': 'doc-sub', 'revision': 1},
             'agents': agents, 'steps': steps,
             'issues': [], 'clauses': [], 'ranges': [],
             'tasks': [task], 'documents': {}},
            status='running', parent='proj-sub', id=run_id)
        run_code = ShortIds(client.service.db).code_for(db, 'run', run_id, scope='proj-sub')
        task_code = ShortIds(client.service.db).code_for(db, 'task', task['id'], scope='proj-sub')
    return {'run_id': run_id, 'run_code': run_code, 'task_id': task['id'],
            'task_code': task_code}


def test_mcp_submission_only_task_code_records_actual_submitter(client):
    """只给任务短码和正文：平台定位所属轮次，非作者但属授权范围的调度者直接收稿并留痕。"""
    scope = seed_submission_run(client)
    checked = ok(client, 'write', {'action': 'check_director_task',
                                   'task_id': scope['task_code'],
                                   'agent': 'dispatcher-1',
                                   'result': SUBMISSION_RESULT})
    assert checked['valid'] is True and checked['check_only'] is True
    assert checked['received'] is False

    submitted = ok(client, 'write', {'action': 'submit_director_task',
                                     'task_id': scope['task_code'],
                                     'agent': 'dispatcher-1',
                                     'result': SUBMISSION_RESULT})
    # 回执同时显示实际提交人和原作者；自动接手关系随回执返回，不要求先改派。
    assert submitted['submitted'] is True and submitted['received'] is True
    assert submitted['submitted_by'] == 'dispatcher-1'
    assert submitted['original_author'] == 'author-1'
    takeover = submitted['takeover']
    assert takeover['from'] == 'author-1' and takeover['to'] == 'dispatcher-1'
    assert takeover['automatic'] is True and takeover['generation'] == 1
    assert takeover['reason'] and takeover['at']
    assert submitted['receipt']['submitted_by'] == 'dispatcher-1'
    assert submitted['receipt']['task_code'] == scope['task_code']
    with client.service.db.transaction() as db:
        task = db.get(Entity, scope['run_id']).data['tasks'][0]
    assert task['agent'] == 'dispatcher-1'
    assert task['original_agent'] == 'author-1'
    assert task['writer_changes'][-1]['from'] == 'author-1'
    assert task['writer_changes'][-1]['automatic'] is True
    view = ok(client, 'query', {'action': 'dispatch_binding',
                                'conversation': 'dispatcher-1',
                                'task_id': scope['task_code']})
    assert view['submitted_by'] == 'dispatcher-1'
    assert view['original_author'] == 'author-1'
    assert view['takeover']['from'] == 'author-1'


def test_mcp_submission_rejects_reviewer_for_creation(client):
    """本轮独立审核员不能提交创作稿，预检和正式提交都拒绝并指向审核入口。"""
    scope = seed_submission_run(client, reviewer='reviewer-1')
    base = {'task_id': scope['task_code'], 'agent': 'reviewer-1',
            'result': SUBMISSION_RESULT}
    refused = call(client, 'write', {'action': 'submit_director_task', **base})
    assert refused['error']['code'] == 'REVIEWER_CANNOT_CREATE'
    assert '审核' in refused['error']['message']
    assert refused['error']['next_action']
    checked = call(client, 'write', {'action': 'check_director_task', **base})
    assert checked['error']['code'] == 'REVIEWER_CANNOT_CREATE'


def test_mcp_submission_rejects_unrelated_session_without_leaking(client):
    """与本轮无关的会话交稿被拒，错误里不出现轮次、任务和项目资料。"""
    scope = seed_submission_run(client)
    refused = call(client, 'write', {'action': 'submit_director_task',
                                     'task_id': scope['task_code'],
                                     'agent': 'other-chat',
                                     'result': SUBMISSION_RESULT})
    assert refused['error']['code'] in ('RUN_NOT_FOUND', 'SUBMITTER_NOT_AUTHORIZED')
    leaked = str(refused)
    assert scope['task_id'] not in leaked and scope['run_id'] not in leaked
    assert '交稿授权剧' not in leaked and '创意方向' not in leaked


def test_mcp_submission_continues_when_original_author_session_gone(client):
    """原作者会话不存在时，获授权的调度者直接续交，原作者和接手关系保留在回执里。"""
    scope = seed_submission_run(client, author='closed-author-session')
    view = ok(client, 'query', {'action': 'dispatch_binding',
                                'conversation': 'dispatcher-1',
                                'task_id': scope['task_code']})
    assert view['original_author'] == 'closed-author-session'
    submitted = ok(client, 'write', {'action': 'submit_director_task',
                                     'task_id': scope['task_code'],
                                     'agent': 'dispatcher-1',
                                     'result': SUBMISSION_RESULT})
    assert submitted['submitted_by'] == 'dispatcher-1'
    assert submitted['original_author'] == 'closed-author-session'
    assert submitted['takeover']['from'] == 'closed-author-session'


def test_mcp_submission_rejects_repeat_with_different_result(client):
    """已收稿不覆盖：同一任务再交不同正文时保留原回执并说明纠正入口。"""
    scope = seed_submission_run(client)
    first = ok(client, 'write', {'action': 'submit_director_task',
                                 'task_id': scope['task_code'],
                                 'agent': 'dispatcher-1',
                                 'result': SUBMISSION_RESULT})
    repeat = call(client, 'write', {'action': 'submit_director_task',
                                    'task_id': scope['task_code'],
                                    'agent': 'dispatcher-1',
                                    'result': {'初版规划': {'标题': '改写'}}})
    assert repeat['error']['code'] == 'ALREADY_RECEIVED'
    assert repeat['error']['next_action']
    with client.service.db.transaction() as db:
        task = db.get(Entity, scope['run_id']).data['tasks'][0]
    assert task['receipt']['receipt_id'] == first['receipt']['receipt_id']


# ---------------------------------------------------------------- 取消采用：登记不设规划前置
def image_prepare_request(image_no, segment_id, **extra):
    """一条结构完整、可正式登记的图片需求；不依赖已放行素材规划表。"""
    value = {'segment_id': segment_id, 'shot': 'S01', 'frame': 1, 'image_no': image_no,
             'type': '场景', 'cat1': '场景', 'need': '画面', 'desc': '画面',
             'gen_prompt': '画面', 'gen_mode': 'text_to_image',
             '图号绑定表': [],
             '路线记录': {'category': 'G', 'world_tier': '四档', 'skill': '文生图',
                         'reason': '空场'},
             '生成前检查表': {name: {'result': 'passed', 'evidence': '已核对'}
                             for name in IMAGE_CHECKS}}
    value.update(extra)
    return value


def test_image_registration_without_plan_is_readable_and_locatable(client):
    """没有已放行素材规划表时正式登记照常成功，返回可回读、可在分镜台定位的结果。"""
    project, episode, segment, prompt = seed_episode(client, '无规划登记剧')
    payload = image_prepare_request('noplan-1', segment['id'])
    preview = ok(client, 'write', {'action': 'precheck_image_requests',
                                   'project_id': project['id'],
                                   'episode_id': episode['id'],
                                   'requests': [payload]})
    assert preview['valid'] is True and preview['received'] is False
    assert preview['receipt'] is None
    assert 'IMAGE_PLAN_REQUIRED' not in {item['code'] for item in preview['errors']}
    assert any('素材规划' in item for item in preview['hints'])
    created = ok(client, 'write', {'action': 'create_asset_request',
                                   'project_id': project['id'],
                                   'episode_id': episode['id'],
                                   'segment_id': segment['id'],
                                   'submission': 'image_prepare',
                                   'submit_request_no': 'no-plan-1',
                                   'requests': [payload]})
    registered = created['requests']
    assert [item['image_no'] for item in registered] == ['noplan-1']
    summary = created['receipt']['registered'][0]
    request_id = summary['request_id']
    assert summary['location']
    assert created['read_back']['episode_id'] == episode['id']
    assert '不需要再执行确认或采用动作' in created['next_action']
    listed = ok(client, 'query', {'action': 'image_requests',
                                  'episode_id': episode['id'], 'verify': True})
    item = [entry for entry in listed['items'] if entry['request_id'] == request_id][0]
    assert item['shot'] == 'S01' and item['frame'] == 1
    assert segment['id'] in item['segment_ids']
    assert listed['read_back']['missing'] == []
    # 已登记不覆盖：同一提交请求号重复登记只回读，需求数量不变；正文不同则拒绝静默覆盖。
    repeat = ok(client, 'write', {'action': 'create_asset_request',
                                  'project_id': project['id'],
                                  'episode_id': episode['id'],
                                  'segment_id': segment['id'],
                                  'submission': 'image_prepare',
                                  'submit_request_no': 'no-plan-1',
                                  'requests': [payload]})
    assert repeat['receipt']['resumed'][0]['request_id'] == request_id
    assert repeat['receipt']['resumed'][0]['matched_by'] == '相同内容'
    conflict = call(client, 'write', {'action': 'create_asset_request',
                                      'project_id': project['id'],
                                      'episode_id': episode['id'],
                                      'segment_id': segment['id'],
                                      'submission': 'image_prepare',
                                      'submit_request_no': 'no-plan-1',
                                      'requests': [image_prepare_request(
                                          'noplan-1', segment['id'], gen_prompt='换一张画面')]})
    assert conflict['error']['code'] in ('SUBMIT_NO_CONFLICT', 'REQUEST_EXISTS')
    assert conflict['error'].get('next_action') or conflict['error'].get('reason')
    with client.service.db.transaction() as db:
        rows = [row for row in db.scalars(select(Entity).where(
            Entity.kind == 'drama_asset_request')) if row.status != 'deleted']
    assert len(rows) == 1


def test_repair_view_shows_rejection_reason_operator_time_and_keeps_image(client):
    """返修视图补打回信息：原因、操作人、时间、是否回退；原图与生效记录保留。"""
    project, episode, segment, prompt = seed_episode(client, '打回留存剧')
    frame_asset = png_asset(client, project['id'], '成品帧图')
    create_image_requests(client, project, segment,
                          [image_request_payload('REJ-1')])
    frame = ok(client, 'write', {'action': 'publish_keyframe',
                                 'segment_id': segment['id'], 'shot': 'S01', 'frame': 1,
                                 'asset_id': frame_asset['id']})
    review_path = '/api/drama/segments/%s/keyframes/review' % segment['id']
    http_ok(client.post(review_path, json={
        'keyframe_id': frame['id'], 'status': 'changes_requested',
        'note': '整张光线偏暗', 'operator': '用户甲'}))
    opinions = ok(client, 'query', {'action': 'repair_opinions',
                                    'episode_id': episode['id'], 'status': '待返修'})
    assert opinions['count'] == 1
    item = opinions['items'][0]
    assert item['keyframe_id'] == frame['id']
    assert item['rework_status'] == '待返修'
    assert item['rejection_reason'] == '整张光线偏暗'
    assert item['rejected_by'] == '用户甲'
    assert item['rejected_at']
    assert item['rolled_back'] is False
    assert item['effective']['source'] == 'published'
    assert item['effective']['asset_id'] == frame_asset['id']
    with client.service.db.transaction() as db:
        rows = [row for row in db.scalars(select(Entity).where(
            Entity.kind == 'drama_asset_request'))]
        request = rows[0]
        assert request.data['rejection'][-1]['reason'] == '整张光线偏暗'
        assert request.data['rejection'][-1]['operator'] == '用户甲'
        assert request.data['rework_status'] == '待返修'
        assert request.data['effective']['asset_id'] == frame_asset['id']


# ---------------------------------------------------------------- 世界放行确认沿用（MCP 入口）

def test_world_reuse_confirm_from_mcp_uses_same_preview_and_needs_no_chat_id(client, monkeypatch):
    """插件与 MCP 共用同一确认动作：预检给出候选与版本，确认沿用只需任务短码和确认项。"""
    from types import SimpleNamespace

    from backend.drama import pipeline_runs as runs_module
    from backend.drama.pipeline_runs import DirectorRuns
    from backend.drama.service import DramaService

    db = client.service.db
    drama = DramaService(client.service)
    runs = DirectorRuns(SimpleNamespace(db=db, drama=drama),
                        {'review': {'concurrent_reviewers': 1}})
    monkeypatch.setattr(mcp_api.DramaMcp, '_director_runs', lambda self: runs)
    candidate = {'资产记录': {'assets': [
        {'name': '夕阳山', 'type': '场地', 'description': '夕阳山坡', 'initial_state': '午后'},
        {'name': '岸边树荫', 'type': '场地', 'description': '岸边树荫', 'initial_state': '空无一人'}],
        'relations': []},
        '本集变化与待确认项': {'scenes': [{'scene': '场01', 'handoff': '按采用导演稿'}],
                              'pending': []}}
    monkeypatch.setattr(runs_module, 'check_result',
                        lambda task, result, data: {'candidate': candidate,
                                                    'records': candidate['资产记录'], 'checks': {}})
    with db.transaction() as tx:
        db.add(tx, 'drama_project', {'name': '世界沿用剧'}, id='proj-world')
        db.add(tx, 'drama_episode', {'no': 2}, id='ep-world', parent='proj-world')
        db.add(tx, 'drama_document', {'type': 'script', 'episode_id': 'ep-world',
                                      'project_id': 'proj-world', 'title': '第02集剧本',
                                      'draft': '第二集剧本正文。', 'revision': 2},
               id='doc-world-script', parent='ep-world')
        db.add(tx, 'drama_document', {'type': 'director_design', 'episode_id': 'ep-world',
                                      'project_id': 'proj-world', 'title': '第02集导演稿',
                                      'draft': '场01 夕阳山下。', 'revision': 2},
               id='doc-world-director', parent='ep-world')
        sunset = drama.save_asset_profile(tx, 'proj-world', {
            'name': '夕阳山', 'type': '场地', 'description': '公用说明'})['id']
        db.add(tx, 'drama_pipeline_run', {
            'conversation': 'driver-chat',
            'dispatch_owner': {'agent_id': 'driver-1', 'takeovers': 0},
            'request': {'project_id': 'proj-world', 'episode_id': 'ep-world', 'revision': 1},
            'adopted': {'document_id': 'doc-world-director', 'revision': 2},
            'adopted_script': {'document_id': 'doc-world-script', 'revision': 2},
            'agents': {'world': 'author-1'},
            'steps': {'world': {'name': '物理世界整理',
                                 'outputs': ['资产记录', '本集变化与待确认项']},
                      'world_review': {'name': '物理世界记录审核', 'outputs': ['逐条审核结论']}},
            'production_stage': 'world', 'world': [], 'world_draft': candidate,
            'world_resolutions': {}, 'issues': [], 'skill_refs': [],
            'document_delivery': ['world_release'],
            'tasks': [{'id': 'task-world', 'phase': 'world_release',
                       'name': '物理世界整理自检',
                       'outputs': ['资产记录', '本集变化与待确认项'],
                       'scope': None, 'agent': 'author-1', 'state': 'running',
                       'claimed_at': 100, 'assigned_at': 90, 'order': 0}]},
               status='running', parent='proj-world', id='run-world')
        run_code = ShortIds(db).code_for(tx, 'run', 'run-world', scope='proj-world')
        task_code = ShortIds(db).code_for(tx, 'task', 'task-world', scope='proj-world')

    # 预检：不通过时同一次返回逐项候选、当前版本、位置、原因与允许操作，并给预览令牌。
    first = call(client, 'write', {'action': 'check_director_task', 'run_id': run_code,
                                   'task_id': task_code, 'agent': 'author-1',
                                   'result': {'candidate': candidate, 'self_checked': True}})
    assert not first.get('isError'), first
    checked = first['data']
    assert checked['valid'] is False and checked['state'] == 'world_conflict'
    preview = checked['reuse_preview']
    assert preview and checked['preview_version'] == preview['preview_version']
    item = next(entry for entry in preview['items'] if entry['name'] == '夕阳山')
    assert item['status'] == 'candidate' and item['location']
    assert item['candidates'][0]['profile_id'] == sunset
    assert item['candidates'][0]['current_version'] == 1
    assert item['reason'] and item['allowed_actions']
    assert checked['blockers'] and checked['next_action']
    token = checked['preview_version']

    adoptions = [{'name': '夕阳山', 'profile_id': sunset, 'adopted_version': 1}]
    confirmed = ok(client, 'write', {'action': 'confirm_world_reuse', 'run_id': run_code,
                                     'task_id': task_code, 'agent': 'author-1',
                                     'adoptions': adoptions, 'preview_version': token,
                                     'reason': '同名同实体，按当前档案沿用'})
    assert confirmed['confirmed'] is True and confirmed['state'] == 'world_reuse_confirmed'
    assert confirmed['state_label'] == '沿用已确认' and confirmed['blocker_count'] == 0
    with db.transaction() as tx:
        stored = tx.get(Entity, 'run-world').data
    assert [entry['profile_id'] for entry in stored['world_adoptions']] == [sunset]
    assert stored['world_reuse']['confirmation_id'] == confirmed['confirmation_id']
    assert stored['world'] == []

    # 同一份资料重复确认：返回原记录，不新增确认历史。
    repeated = ok(client, 'write', {'action': 'world_reuse_confirm', 'run_id': run_code,
                                    'task_id': task_code, 'agent': 'author-1',
                                    'adoptions': adoptions,
                                    'preview_version': confirmed['preview_version']})
    assert repeated['confirmed'] is True and repeated['already_confirmed'] is True
    with db.transaction() as tx:
        assert len(tx.get(Entity, 'run-world').data['world_reuse_history']) == 1

    # 预览后档案版本再变：按新差异退回，不静默沿用旧令牌。
    with db.transaction() as tx:
        row = tx.get(Entity, sunset)
        db.change(row, {**row.data, 'description': '公用说明（新）'})
    stale = ok(client, 'write', {'action': 'confirm_world_reuse', 'run_id': run_code,
                                 'task_id': task_code, 'agent': 'author-1',
                                 'adoptions': adoptions, 'preview_version': token})
    assert stale['confirmed'] is False and stale['code'] == 'WORLD_VERSION_CHANGED'
    assert stale['reuse_preview']['preview_version'] != token
    assert stale['blocker_count'] >= 1 and stale['next_action']

    # 无关会话：不确认轮次和任务是否存在，不回显编号。
    outsider = call(client, 'write', {'action': 'confirm_world_reuse', 'run_id': run_code,
                                      'task_id': task_code, 'agent': 'author-2',
                                      'conversation': 'other-chat', 'adoptions': adoptions})
    assert outsider.get('isError')
    assert outsider['error']['code'] in ('SUBMITTER_NOT_AUTHORIZED', 'RUN_NOT_FOUND')
    assert task_code not in str(outsider)

    # 六位但不是合法短编号：报编号无效，不按“轮次不存在”处理。
    invalid = call(client, 'write', {'action': 'check_director_task',
                                     'run_id': 'AAAAA0', 'agent': 'author-1',
                                     'result': {'candidate': candidate}})
    assert invalid.get('isError') and invalid['error']['code'] == 'INVALID_CODE'
    assert invalid['error']['reason_code'] == 'INVALID_CODE'
    assert invalid['error']['next_action']

# ---------------------------------------------------------------- 转分镜开工阶段判断
# 这些用例只建隔离项目与稿件：A-D 组都带导演稿、显式转分镜时必须进转分镜并核对采用修订；
# 预览只读；世界整理已放行时不新增世界轮次；废弃和僵尸轮次不遮蔽有效放行。

def _seed_storyboard_episode(client):
    """项目、集、剧本、导演稿、物理世界整理和转分镜所需规则。"""
    from backend.drama.pipeline import load_pipeline
    from backend.drama.pipeline_production import document_body
    definition = load_pipeline().export()
    with client.service.db.transaction() as db:
        client.service.db.add(db, 'drama_project', {'name': '转分镜隔离剧', 'format': '横屏'},
                              id='proj-board')
        client.service.db.add(db, 'drama_episode', {'no': 2, 'title': '第02集'},
                              parent='proj-board', id='ep-board')
        client.service.db.add(db, 'drama_document', {
            'project_id': 'proj-board', 'episode_id': 'ep-board', 'type': 'script', 'scope': 'episode',
            'title': '第02集·剧本', 'draft': '第一场 山顶。', 'revision': 3},
            parent='ep-board', id='doc-script')
        client.service.db.add(db, 'drama_document', {
            'project_id': 'proj-board', 'episode_id': 'ep-board', 'type': 'director_design',
            'scope': 'episode', 'title': '第02集·导演稿',
            'draft': document_body('正式导演设计', [{'正式导演设计': {'一_逐段连续拍法': [
                {'设计单元': [{'单元编号': '单元01'}]}]}}]),
            'adopted_script': {'document_id': 'doc-script', 'revision': 3},
            'revision': 1}, parent='ep-board', id='doc-director')
        client.service.db.add(db, 'drama_document', {
            'project_id': 'proj-board', 'episode_id': 'ep-board', 'type': 'world', 'scope': 'episode',
            'title': '第02集·物理世界整理', 'draft': '已整理山顶记录。', 'revision': 1},
            parent='ep-board', id='doc-world')
        titles = set()
        step_ids = [definition['world']['organize'], definition['world']['review'],
                    definition['production']['storyboard']['step'],
                    definition['production']['storyboard']['review']]
        for step_id in step_ids:
            titles.update(next(item for item in definition['steps'] if item['id'] == step_id)['rules'])
        existing = {row.data.get('title') for row in client.service.db.list(db, 'drama_knowledge_item')}
        for title in sorted(titles - existing):
            client.service.db.add(db, 'drama_knowledge_item', {
                'kind': 'rule', 'title': title, 'body': '# 规则\n\n## 2.1 样本核对\n对照采用稿。'})
    return {'project': 'proj-board', 'episode': 'ep-board',
            'script': 'doc-script', 'director': 'doc-director', 'world': 'doc-world'}


def _release_world(client, *, failed=(), missing=(), mutate=None):
    """按隔离稿登记本集物理世界检查；可模拟检查失败、缺项、放行后改稿或删稿。"""
    from backend.drama.service import DramaService
    with client.service.db.transaction() as db:
        drama = DramaService(client.service)
        checks = {key: {'result': 'failed' if key in failed else 'passed', 'evidence': '隔离样本'}
                  for key in drama.PHYSICAL_CHECKS if key not in missing}
        drama.save_physical_world_check(db, 'ep-board', {
            'director_id': 'doc-director', 'world_id': 'doc-world', 'checks': checks})
        if mutate == 'director':
            row = db.get(Entity, 'doc-director')
            client.service.db.change(row, {**row.data, 'revision': 2})
        elif mutate == 'world':
            row = db.get(Entity, 'doc-world')
            client.service.db.change(row, {**row.data, 'revision': 2})
        elif mutate == 'delete_world':
            row = db.get(Entity, 'doc-world')
            client.service.db.change(row, {**row.data}, 'deleted')


def _preview(client, **payload):
    return ok(client, 'director-run/start', {'project_id': 'proj-board', 'episode_id': 'ep-board',
                                             'conversation': 'chat-main', 'dry_run': True, **payload})


def _start(client, **payload):
    return ok(client, 'director-run/start', {'project_id': 'proj-board', 'episode_id': 'ep-board',
                                             'conversation': 'chat-main', **payload})


def _stage_runs(client, stage):
    runs = client.app.state.stage_reviews.harness_reviews
    with client.service.db.transaction() as db:
        return [row for row in client.service.db.list(db, 'drama_pipeline_run', 'proj-board')
                if runs._console_stage_of(row.data) == stage]


def _business_counts(client):
    """业务写入计数：轮次、审核交接和事件，用来证明预览不写库。"""
    with client.service.db.transaction() as db:
        runs = len(client.service.db.list(db, 'drama_pipeline_run', 'proj-board'))
        handoffs = len(client.service.db.list(db, 'drama_harness_review_request'))
        events = db.scalar(select(func.count()).select_from(Event)) or 0
        return runs, handoffs, events


def test_explicit_storyboard_with_director_document_goes_to_storyboard(client):
    ids = _seed_storyboard_episode(client)
    _release_world(client)
    before = snapshot(client)
    preview = _preview(client, stage='storyboard', director_document_id=ids['director'], revision=1)
    assert snapshot(client) == before
    assert preview['status'] == 'ready', preview
    assert preview['stage_id'] == 'storyboard' and preview['requested_stage_id'] == 'storyboard'
    assert preview['stage_source'] == 'requested' and preview['intent'] == 'explicit'
    assert preview['adopted'] == {'document_id': ids['director'], 'revision': 1}
    assert preview['existing_release']['director']['revision'] == 1
    assert preview['existing_release']['world']['revision'] == 1
    assert not preview['blockers'] and preview['preview_version']
    counts = _business_counts(client)
    started = _start(client, stage='storyboard', director_document_id=ids['director'], revision=1,
                     request_id='board-explicit')
    assert started['status'] == 'running', started
    assert started['stage'] == 'storyboard'
    assert started['adopted'] == {'document_id': ids['director'], 'revision': 1}
    assert _business_counts(client)[0] == counts[0] + 1
    assert not _stage_runs(client, 'world')
    assert len(_stage_runs(client, 'storyboard')) == 1


def test_start_entry_ignores_recovery_scope_arguments(client):
    """恢复范围参数只对恢复动作生效：开工带上来也照常开工，不报参数错误、不改开工依据。"""
    ids = _seed_storyboard_episode(client)
    _release_world(client)
    preview = _preview(client, stage='storyboard', director_document_id=ids['director'], revision=1,
                       only_current=True, recover_only=True, stop_after_release=False)
    assert preview['status'] == 'ready', preview
    started = _start(client, stage='storyboard', director_document_id=ids['director'], revision=1,
                     request_id='board-scope-ignore')
    assert started['status'] == 'running', started
    # 同一开工编号再带恢复范围参数：按幂等复用原轮次，不因多余字段另开一轮。
    again = _start(client, stage='storyboard', director_document_id=ids['director'], revision=1,
                   request_id='board-scope-ignore', only_current=True,
                   recover_only=True, stop_after_release=False)
    assert again['run_id'] == started['run_id'] and again['reused'] is True, again
    assert len(_stage_runs(client, 'storyboard')) == 1


def test_stage_only_storyboard_uses_released_world(client):
    """自动接续只带阶段不带导演稿编号：仍按已放行版本进转分镜。"""
    ids = _seed_storyboard_episode(client)
    _release_world(client)
    before = snapshot(client)
    preview = _preview(client, stage='storyboard')
    assert snapshot(client) == before
    assert preview['status'] == 'ready' and preview['stage_id'] == 'storyboard'
    assert preview['adopted'] == {'document_id': ids['director'], 'revision': 1}
    started = _start(client, stage='storyboard', request_id='board-auto')
    assert started['status'] == 'running' and started['stage'] == 'storyboard'
    assert started['adopted'] == {'document_id': ids['director'], 'revision': 1}
    assert not _stage_runs(client, 'world')


def test_explicit_world_start_refused_after_release(client):
    ids = _seed_storyboard_episode(client)
    _release_world(client)
    before = snapshot(client)
    preview = _preview(client, stage='world', director_document_id=ids['director'], revision=1)
    assert snapshot(client) == before
    assert preview['status'] == 'waiting' and preview['requested_stage_id'] == 'world'
    assert 'already_released' in {item['reason_code'] for item in preview['blockers']}
    assert preview['adopted'] == {'document_id': ids['director'], 'revision': 1}
    refused = _start(client, stage='world', director_document_id=ids['director'], revision=1,
                     request_id='world-again')
    assert refused['status'] == 'waiting' and refused['stage_id'] == 'world'
    assert refused['blockers'] and refused['next_action']
    assert '已放行' in ' '.join(refused['missing'])
    assert not _stage_runs(client, 'world')


def test_storyboard_without_world_reports_missing_world(client):
    ids = _seed_storyboard_episode(client)
    before = snapshot(client)
    preview = _preview(client, stage='storyboard', director_document_id=ids['director'], revision=1)
    assert snapshot(client) == before
    assert preview['status'] == 'waiting'
    assert [item['reason_code'] for item in preview['blockers']] == ['world_not_ready']
    refused = _start(client, stage='storyboard', director_document_id=ids['director'], revision=1,
                     request_id='board-no-world')
    assert refused['status'] == 'waiting' and '物理世界整理' in ' '.join(refused['missing'])
    assert not _stage_runs(client, 'storyboard')


def test_storyboard_lists_failed_world_checks(client):
    ids = _seed_storyboard_episode(client)
    _release_world(client, failed=('9.3', '9.10'))
    preview = _preview(client, stage='storyboard', director_document_id=ids['director'], revision=1)
    assert preview['status'] == 'waiting'
    blocker = next(item for item in preview['blockers'] if item['reason_code'] == 'world_check_failed')
    assert '9.3' in blocker['message'] and '9.10' in blocker['message']
    refused = _start(client, stage='storyboard', director_document_id=ids['director'], revision=1,
                     request_id='board-failed')
    assert refused['status'] == 'waiting' and '9.3' in ' '.join(refused['missing'])
    assert not _stage_runs(client, 'storyboard')


def test_storyboard_reports_revision_changed_after_release(client):
    ids = _seed_storyboard_episode(client)
    _release_world(client, mutate='director')
    preview = _preview(client, stage='storyboard', director_document_id=ids['director'], revision=1)
    assert preview['status'] == 'waiting'
    assert 'revision_changed' in {item['reason_code'] for item in preview['blockers']}
    refused = _start(client, stage='storyboard', director_document_id=ids['director'], revision=1,
                     request_id='board-changed')
    assert refused['status'] == 'waiting' and '修订' in ' '.join(refused['missing'])
    assert not _stage_runs(client, 'storyboard')


def test_storyboard_reports_deleted_world_document(client):
    ids = _seed_storyboard_episode(client)
    _release_world(client, mutate='delete_world')
    preview = _preview(client, stage='storyboard', director_document_id=ids['director'], revision=1)
    assert preview['status'] == 'waiting'
    assert 'document_missing' in {item['reason_code'] for item in preview['blockers']}
    refused = _start(client, stage='storyboard', director_document_id=ids['director'], revision=1,
                     request_id='board-deleted')
    assert refused['status'] == 'waiting' and '失效' in ' '.join(refused['missing'])
    assert not _stage_runs(client, 'storyboard')


def test_storyboard_rejects_director_version_mismatch(client):
    ids = _seed_storyboard_episode(client)
    _release_world(client)
    preview = _preview(client, stage='storyboard', director_document_id=ids['director'], revision=2)
    assert preview['status'] == 'waiting'
    assert 'revision_changed' in {item['reason_code'] for item in preview['blockers']}
    assert preview['adopted'] == {'document_id': ids['director'], 'revision': 1}
    refused = _start(client, stage='storyboard', director_document_id=ids['director'], revision=2,
                     request_id='board-version')
    assert refused['status'] == 'waiting'
    assert not _stage_runs(client, 'storyboard')


def test_legacy_director_only_preview_points_to_storyboard_after_release(client):
    ids = _seed_storyboard_episode(client)
    _release_world(client)
    before = snapshot(client)
    preview = _preview(client, director_document_id=ids['director'], revision=1)
    assert snapshot(client) == before
    assert preview['stage_id'] == 'storyboard' and preview['intent'] == 'continue'
    assert preview['needs_stage'] is True
    assert preview['adopted'] == {'document_id': ids['director'], 'revision': 1}
    refused = _start(client, director_document_id=ids['director'], revision=1, request_id='legacy-a')
    assert refused['status'] == 'waiting' and refused['needs_stage'] is True
    assert refused['next_action']
    assert not _stage_runs(client, 'storyboard') and not _stage_runs(client, 'world')


def test_legacy_director_only_starts_world_before_release_and_reuses_it(client):
    ids = _seed_storyboard_episode(client)
    started = _start(client, director_document_id=ids['director'], revision=1, request_id='legacy-w1')
    assert started['status'] == 'running' and started['stage'] == 'world'
    repeated = _start(client, director_document_id=ids['director'], revision=1, request_id='legacy-w2')
    assert repeated['run_id'] == started['run_id'] and repeated.get('reused') is True
    assert len(_stage_runs(client, 'world')) == 1


def test_legacy_director_only_revision_change_requires_repreview(client):
    ids = _seed_storyboard_episode(client)
    _release_world(client)
    preview = _preview(client, director_document_id=ids['director'], revision=0)
    assert preview['status'] == 'waiting'
    assert 'revision_changed' in {item['reason_code'] for item in preview['blockers']}
    refused = _start(client, director_document_id=ids['director'], revision=0, request_id='legacy-bad')
    assert refused['status'] == 'waiting' and refused['needs_stage'] is True
    assert not _stage_runs(client, 'storyboard') and not _stage_runs(client, 'world')


def test_abandoned_and_zombie_rounds_do_not_shadow_valid_release(client):
    ids = _seed_storyboard_episode(client)
    _release_world(client)
    with client.service.db.transaction() as db:
        client.service.db.add(db, 'drama_pipeline_run', {
            'conversation': 'old-chat',
            'request': {'project_id': 'proj-board', 'episode_id': 'ep-board', 'stage': 'storyboard'},
            'production_stage': 'storyboard', 'adopted': {'document_id': ids['director'], 'revision': 1},
            'tasks': [], 'documents': {}, 'steps': {}, 'agents': {}},
            'abandoned', parent='proj-board', id='run-abandoned')
        client.service.db.add(db, 'drama_pipeline_run', {
            'conversation': 'old-chat',
            'request': {'project_id': 'proj-board', 'episode_id': 'ep-board',
                        'director_document_id': ids['director'], 'revision': 1},
            'production_stage': 'world', 'adopted': {'document_id': ids['director'], 'revision': 1},
            'tasks': [], 'documents': {}, 'steps': {}, 'agents': {}},
            'running', parent='proj-board', id='run-zombie')
    preview = _preview(client, stage='storyboard', director_document_id=ids['director'], revision=1)
    assert preview['status'] == 'ready'
    assert preview['existing_round'] is None
    started = _start(client, stage='storyboard', director_document_id=ids['director'], revision=1,
                     request_id='board-clean')
    assert started['run_id'] != 'run-abandoned' and started['stage'] == 'storyboard'
    assert [row.id for row in _stage_runs(client, 'storyboard') if row.status != 'abandoned'] == \
        [started['run_id']]


def test_concurrent_storyboard_starts_create_one_round(client):
    ids = _seed_storyboard_episode(client)
    _release_world(client)
    results, errors = [], []

    def worker(conversation, request_id):
        try:
            results.append(_start(client, stage='storyboard', director_document_id=ids['director'],
                                  revision=1, request_id=request_id, conversation=conversation))
        except Exception as error:  # noqa: BLE001 记录线程异常，主线程统一断言
            errors.append(error)

    threads = [threading.Thread(target=worker, args=('chat-main-%d' % index, 'same-%d' % index))
               for index in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert len(_stage_runs(client, 'storyboard')) == 1
    assert sum(1 for item in results if item.get('status') == 'running') == 1
    waiting = [item for item in results if item.get('status') == 'waiting']
    assert waiting and waiting[0].get('duplicate') is True
    assert waiting[0].get('run_id') is None


def test_storyboard_reports_world_document_revision_changed(client):
    ids = _seed_storyboard_episode(client)
    _release_world(client, mutate='world')
    preview = _preview(client, stage='storyboard', director_document_id=ids['director'], revision=1)
    assert preview['status'] == 'waiting'
    assert 'revision_changed' in {item['reason_code'] for item in preview['blockers']}
    refused = _start(client, stage='storyboard', director_document_id=ids['director'], revision=1,
                     request_id='board-world-changed')
    assert refused['status'] == 'waiting' and '修订' in ' '.join(refused['missing'])
    assert refused['next_action']
    assert not _stage_runs(client, 'storyboard')


def test_preview_then_version_drift_requires_repreview(client):
    """预览之后导演稿又改：正式开工按新版本退回，不静默沿用旧预览。"""
    ids = _seed_storyboard_episode(client)
    _release_world(client)
    preview = _preview(client, stage='storyboard', director_document_id=ids['director'], revision=1)
    assert preview['status'] == 'ready' and preview['preview_version']
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'doc-director')
        client.service.db.change(row, {**row.data, 'revision': 2})
    refused = _start(client, stage='storyboard', director_document_id=ids['director'], revision=1,
                     request_id='board-drift')
    assert refused['status'] == 'waiting'
    assert 'revision_changed' in {item['reason_code'] for item in refused['blockers']}
    assert preview['preview_version'] != refused.get('preview_version')
    assert not _stage_runs(client, 'storyboard')


def test_legacy_preview_shows_inflight_storyboard_round(client):
    """已有分镜工作在途时，旧请求预览展示原轮次，正式请求复用原轮次不新建。"""
    ids = _seed_storyboard_episode(client)
    _release_world(client)
    started = _start(client, stage='storyboard', director_document_id=ids['director'], revision=1,
                     request_id='board-inflight')
    preview = _preview(client, director_document_id=ids['director'], revision=1)
    assert preview['stage_id'] == 'storyboard'
    existing = preview['existing_round']
    assert existing and existing.get('run_id') == started['run_id']
    assert existing.get('status') == 'running' and existing.get('in_progress') is True
    repeated = _start(client, director_document_id=ids['director'], revision=1,
                      request_id='legacy-again')
    assert repeated['run_id'] == started['run_id'] and repeated.get('reused') is True
    assert len(_stage_runs(client, 'storyboard')) == 1


def test_prepare_workflow_preview_moves_to_storyboard_after_world_release(client):
    """MCP 开工预览与导演开工共用阶段判断：放行后起点改为转分镜，且预览零写入。"""
    ids = _seed_storyboard_episode(client)
    payload = {'action': 'prepare_workflow', 'project_id': 'proj-board', 'episode_id': 'ep-board',
               'director_document_id': ids['director'], 'revision': 1}
    before = snapshot(client)
    early = ok(client, 'query', payload)
    assert snapshot(client) == before
    assert early['start_at'] == 'world' and early['preview']['start_at'] == 'world'
    _release_world(client)
    before = snapshot(client)
    later = ok(client, 'query', payload)
    assert snapshot(client) == before
    assert later['start_at'] == 'storyboard' and later['preview']['start_at'] == 'storyboard'
    assert later['start_name'] == '转分镜'
    assert later['adopted']['document_id'] == ids['director']
    assert later['adopted']['revision'] == 1
    assert later['preview']['adopted']['revision'] == 1
    assert later['preview']['chain'][0]['id'] == 'storyboard'
    assert later['start_decision']['intent'] == 'continue'
    assert later['start_decision']['needs_stage'] is True


# ---------------------------------------------------------------- 跨入口隐患 P0-1 / P0-3 / P1-2
def test_mcp_submit_after_user_stop_saves_pending_without_reporting_received(client):
    """用户明确叫停后迟到的正式交稿：MCP 只回“已保存为待处理内容”，不能回成已收稿。"""
    scope = seed_submission_run(client, run_id='run-stopped')
    with client.service.db.transaction() as db:
        row = db.get(Entity, scope['run_id'])
        client.service.db.change(row, {**row.data, 'pause': {
            'kind': 'user_stop', 'message': '用户在现场叫停', 'task_id': scope['task_id'],
            'at': 1}}, 'paused')

    held = ok(client, 'write', {'action': 'submit_director_task',
                                'task_id': scope['task_code'], 'agent': 'author-1',
                                'result': SUBMISSION_RESULT})
    assert held['submitted'] is False and held['received'] is False
    assert held['held'] is True and held['saved_pending'] is True
    assert held['receipt'] is None and held['reason_code'] == 'USER_STOPPED'
    assert held['retryable'] is False and held['auto_retry_allowed'] is False
    assert '待处理' in held['state_label']
    assert held['pending']['status'] == 'pending_user_stop'
    assert held['stop']['kind'] == 'user_stop'
    with client.service.db.transaction() as db:
        stored = db.get(Entity, scope['run_id'])
        task = stored.data['tasks'][0]
    assert stored.status == 'paused' and task['state'] == 'running'
    assert 'receipt' not in task
    assert task['held_submissions'][0]['status'] == 'pending_user_stop'

    # 预检入口同样明确“已叫停”：不是通过、不给回执，只说明恢复后才能转正式收稿。
    checked = ok(client, 'write', {'action': 'check_director_task',
                                   'task_id': scope['task_code'], 'agent': 'author-1',
                                   'result': SUBMISSION_RESULT})
    assert checked['valid'] is False and checked['checked_now'] is False
    assert checked['state'] == 'manual_stop' and checked['user_stopped'] is True
    assert checked['reason_code'] == 'USER_STOPPED' and checked['receipt'] is None
    assert '明确继续' in checked['next_action']


def test_mcp_recoverable_pause_still_accepts_submission(client):
    """待补料、超时等可恢复暂停不是用户叫停：MCP 预检和交稿照常，收稿后按原因恢复。"""
    scope = seed_submission_run(client, run_id='run-timeout')
    with client.service.db.transaction() as db:
        row = db.get(Entity, scope['run_id'])
        client.service.db.change(row, {**row.data, 'pause': {
            'kind': 'timeout', 'message': '等待子 Agent 超时', 'task_id': scope['task_id'],
            'at': 1}}, 'paused')
    checked = ok(client, 'write', {'action': 'check_director_task',
                                   'task_id': scope['task_code'], 'agent': 'author-1',
                                   'result': SUBMISSION_RESULT})
    assert checked['valid'] is True and checked['checked_now'] is True
    assert checked.get('user_stopped') is not True
    submitted = ok(client, 'write', {'action': 'submit_director_task',
                                     'task_id': scope['task_code'], 'agent': 'author-1',
                                     'result': SUBMISSION_RESULT})
    assert submitted['submitted'] is True and submitted['received'] is True
    assert submitted.get('held') is not True and submitted['receipt']['receipt_id']


def test_mcp_check_tells_same_receipt_from_different_content(client):
    """已收稿后只检查：同稿只读返回原回执；不同稿明确“不是同一份”，不带出旧回执当本次回执。"""
    scope = seed_submission_run(client, run_id='run-receipt')
    accepted = ok(client, 'write', {'action': 'submit_director_task',
                                    'task_id': scope['task_code'], 'agent': 'author-1',
                                    'result': SUBMISSION_RESULT})
    receipt_id = accepted['receipt']['receipt_id']

    same = ok(client, 'write', {'action': 'check_director_task',
                                'task_id': scope['task_code'], 'agent': 'author-1',
                                'result': SUBMISSION_RESULT})
    assert same['valid'] is True and same['received'] is True
    assert same['same_content'] is True and same['content_match'] == 'same'
    assert same['stale_receipt'] is False
    assert same['receipt']['receipt_id'] == receipt_id
    # 快照回执与预检返回的两类内容指纹同名同值，插件不用自己换算。
    assert same['receipt']['raw_fingerprint'] and same['receipt']['normalized_fingerprint']
    assert same['raw_fingerprint'] == same['receipt']['raw_fingerprint']
    assert same['normalized_fingerprint'] == same['receipt']['normalized_fingerprint']
    assert same['content_verdict']['raw_fingerprint'] == same['raw_fingerprint']
    assert same['content_verdict']['normalized_fingerprint'] == same['normalized_fingerprint']

    different_result = {'初版规划': {'标题': '开场', '内容': '海边傍晚'}}
    different = ok(client, 'write', {'action': 'check_director_task',
                                     'task_id': scope['task_code'], 'agent': 'author-1',
                                     'result': different_result})
    assert different['valid'] is False and different['received'] is False
    assert different['same_content'] is False and different['content_match'] == 'different'
    assert different['stale_receipt'] is True and different['already_received'] is True
    assert different['receipt'] is None
    assert different['conflict']['code'] == 'ALREADY_RECEIVED'
    assert different['reason_code'] == 'CONTENT_MISMATCH'
    assert different['raw_fingerprint'] == same['receipt']['raw_fingerprint']
    assert different['normalized_fingerprint'] == same['receipt']['normalized_fingerprint']

    # 正式提交异稿仍按冲突退回，原回执不受影响。
    refused = call(client, 'write', {'action': 'submit_director_task',
                                     'task_id': scope['task_code'], 'agent': 'author-1',
                                     'result': different_result})
    assert refused['error']['code'] == 'ALREADY_RECEIVED'
    assert refused['error']['content_match'] == 'different'
    with client.service.db.transaction() as db:
        stored = db.get(Entity, scope['run_id'])
    assert stored.data['tasks'][0]['receipt']['receipt_id'] == receipt_id


def test_restart_after_director_revision_reports_input_change(client):
    """已有分镜轮次后导演稿改版：重开先报输入差异与原轮次入口，不再静默沿用旧进度。"""
    ids = _seed_storyboard_episode(client)
    _release_world(client)
    started = _start(client, stage='storyboard', director_document_id=ids['director'],
                     revision=1, request_id='board-signature-a')
    assert started['status'] == 'running'
    with client.service.db.transaction() as db:
        row = db.get(Entity, ids['director'])
        client.service.db.change(row, {**row.data, 'revision': 2})
    refused = _start(client, stage='storyboard', director_document_id=ids['director'],
                     revision=1, request_id='board-signature-b')
    assert refused['status'] == 'waiting'
    assert refused['reason_code'] == 'INPUT_VERSION_CHANGED' and refused['input_changed'] is True
    assert refused['existing_round']['run_id'] == started['run_id']
    assert refused['continue']['action'] == 'resume'
    changed = {item['field']: item for item in refused['blockers']}
    assert changed['director_document_id']['previous_revision'] == 1
    assert changed['director_document_id']['current_revision'] == 2
    assert refused['next_action']
    assert len(_stage_runs(client, 'storyboard')) == 1


# ---------------------------------------------------------------- 派工归属、交法与日志（P1）
class _CaptureCheckRuns(_BindingRuns):
    """只记录 MCP 交稿前检查收到的载荷，验证入口渠道标记，不触真实交稿。"""

    def __init__(self):
        self.payloads = []

    def check(self, run_id, conversation, payload):
        self.payloads.append(dict(payload))
        return {'valid': True, 'checked': {'phase': 'world_release',
                                           'task_id': payload.get('task_id'),
                                           'required_delivery': 'document'},
                'delivery_mode': 'document'}


def test_mcp_recovery_carries_delivery_contract_and_binding_check(client):
    """MCP 恢复同样返回唯一交稿动作、派工核对和缺失本地记录时的恢复来源。"""
    scope = seed_binding(client)
    view = ok(client, 'query', {'action': 'dispatch_binding', 'conversation': 'driver-1',
                                'run_id': scope['run_code'], 'trigger': 'reconnect'})
    check = view['binding_check']
    assert check['trigger'] == 'reconnect'
    assert check['claim_state'] == 'claimed'
    assert check['local_binding_missing'] is True
    assert check['restored_from'] == 'platform_dispatch'
    assert view['submit_action']['mode'] in ('document', 'tool')
    assert view['submit_action']['requires_full_text'] is True
    binding = view['dispatch_binding']
    assert binding['required_delivery'] == binding['delivery_mode']
    assert 'dispatch_generation' in binding and 'turn_id' in binding


def test_mcp_task_actions_mark_actual_channel_and_keep_platform_validation(client, monkeypatch):
    """MCP 入口保留并标记实际渠道，定位与校验仍走平台同一套实现。"""
    scope = seed_binding(client)
    runs = _CaptureCheckRuns()
    monkeypatch.setattr(mcp_api.DramaMcp, '_director_runs', lambda self: runs)
    checked = call(client, 'write', {'action': 'check_director_task',
                                     'conversation': 'driver-1',
                                     'run_id': scope['run_code'],
                                     'task_id': scope['task_code'],
                                     'agent': 'author-1',
                                     'result': {'assets': [], 'scenes': []}})
    assert checked.get('ok'), checked
    payload = runs.payloads[-1]
    assert payload['delivery_channel'] == 'mcp_submit'
    assert payload['message_source'] == 'mcp'
    assert checked['data']['delivery_mode'] == 'document'

def test_mcp_precheck_returns_segment_list_version_and_coverage(client, monkeypatch):
    """预检不再过滤段清单：版本、逐段短编号与覆盖范围原样返回，作者可按同版修正段号。"""
    project, episode, segment, prompt = seed_episode(client)
    report = {'ok': False, 'received': False,
              'errors': [{'code': 'SEGMENT_CODE_INVALID', 'field': 'requests[0].segment_id',
                          'message': '第 1 段短编号错误'}],
              'hints': [], 'preview': {}, 'template': {'segments': []},
              'normalized': {'missing': [], 'waiting': [], 'reused': []},
              'segment_list_version': '0123456789ab',
              'segment_list': {'opening': {'version': '0123456789ab', 'count': 1},
                               'checked': {'version': '0123456789ab', 'count': 1},
                               'changed': False, 'changes': [], 'additions': []},
              'segments': [{'segment_id': segment['id'], 'label': '第 1 段', 'no': 1,
                            'scene_id': None, 'duration': 5, 'short_code': 'SEG001',
                            'shots': ['S01'], 'coverage': [{'shot': 'S01', 'start': 0, 'end': 5}]}]}
    monkeypatch.setattr(mcp_api.image_handoff, 'validate_submission',
                        lambda *args, **kwargs: report)
    checked = ok(client, 'write', {'action': 'precheck_image_requests',
                                   'project_id': project['id'], 'episode_id': episode['id'],
                                   'requests': [image_request_payload('P1', segment_id=segment['id'])]})
    assert checked['segment_list_version'] == '0123456789ab'
    assert checked['segment_list']['opening']['version'] == '0123456789ab'
    assert checked['segments'][0]['short_code'] == 'SEG001'
    assert checked['segments'][0]['coverage'][0]['end'] == 5


def test_mcp_register_passes_run_and_declared_segment_list_version(client, monkeypatch):
    """正式登记把当前轮次与调用方段清单版本交给同平台实现，便于写入前复核清单变化。"""
    project, episode, segment, prompt = seed_episode(client)
    with client.service.db.transaction() as db:
        client.service.db.add(db, 'drama_pipeline_run',
                              {'conversation': 'chat', 'production_stage': 'image_prepare',
                               'request': {'episode_id': episode['id'], 'project_id': project['id']},
                               'inputs': {'segments': []}, 'adopted': {}, 'tasks': [],
                               'agents': {}, 'documents': {}},
                              status='running', parent=project['id'], id='run-img-prep')
    captured = {}

    def fake_register(mcp, db, episode_id, payload, *, submit_request_no=None, run=None):
        captured.update(episode_id=episode_id, payload=payload, run=run,
                        submit_request_no=submit_request_no)
        return {'requests': [], 'receipt': {'segment_list_version': '0123456789ab'}}

    monkeypatch.setattr(mcp_api.image_handoff, 'register_submission', fake_register)
    registered = ok(client, 'write', {'action': 'create_asset_request',
                                      'submission': 'image_prepare',
                                      'project_id': project['id'],
                                      'episode_id': episode['id'],
                                      'run_id': 'run-img-prep',
                                      'segment_list_version': '0123456789ab',
                                      'requests': [image_request_payload(
                                          'P1', segment_id=segment['id'])]})
    assert registered['receipt']['segment_list_version'] == '0123456789ab'
    assert captured['episode_id'] == episode['id']
    assert captured['payload']['segment_list_version'] == '0123456789ab'
    assert captured['run'] is not None and captured['run'].id == 'run-img-prep'
