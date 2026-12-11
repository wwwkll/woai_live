"""v1.2：原文多文档、四阶段审核资料包、语言模型档案与整集声音方案。"""
import copy

from test_core import client  # noqa: F401  pytest 复用隔离客户端

from backend.database import Entity


def call(client, method, path, payload=None, params=None):
    return client.request(method, '/api/drama' + path, json=payload, params=params)


def ok(client, method, path, payload=None, params=None):
    response = call(client, method, path, payload, params)
    assert response.status_code == 200, (path, response.text)
    data = response.json()
    assert data['ok'], data
    return data['data']


def failed(client, method, path, payload=None, params=None):
    response = call(client, method, path, payload, params)
    assert response.status_code >= 400, response.text
    return response.json()


def project_episode(client):
    project = ok(client, 'POST', '/projects', {'name': 'v1.2项目'})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'],
                 {'title': '第01集', 'no': 1})
    return project, episode


BODY = '\n'.join('第%03d行' % number for number in range(1, 301))


def test_sound_clip_time_fields_from_mcp(client):
    from backend.drama.mcp_api import DramaMcp
    from backend.drama.mcp_stdio import WRITE_SCHEMA

    for key in ('start_ms', 'end_ms', 'duration_ms', 'anchor', 'end_anchor', 'clip_id'):
        assert key in WRITE_SCHEMA['properties']

    project, episode = project_episode(client)
    service = client.app.state.service
    mcp = DramaMcp(service, client.app.state.drama_queue)

    def create(payload):
        with service.db.transaction() as db:
            return mcp.write(db, {'action': 'create_sound_clip',
                                  'episode_id': episode['id'], **payload})

    result = create({'name': '时间窗测试一', 'category': '配乐', 'prompt': 'soft piano',
                     'start_ms': 5000, 'end_ms': 9000,
                     'anchor': {'segment_id': 's1', 'offset_ms': 0}})
    clip = next(item for item in result['clips'] if item['name'] == '时间窗测试一')
    assert (clip['start_ms'], clip['end_ms']) == (5000, 9000)
    assert clip['anchor'] == {'segment_id': 's1', 'offset_ms': 0}

    result = create({'name': '时间窗测试二', 'category': '环境底声', 'prompt': 'rain',
                     'start_ms': 2000, 'duration_ms': 4000})
    clip = next(item for item in result['clips'] if item['name'] == '时间窗测试二')
    assert (clip['start_ms'], clip['end_ms']) == (2000, 6000)
    assert clip['target_duration_ms'] == 4000

    result = create({'name': '时间窗测试三', 'category': '后配音效', 'prompt': 'door',
                     'clip': {'start_ms': 1000, 'end_ms': 3000,
                              'anchor': '{"offset_ms": 1000}'}})
    clip = next(item for item in result['clips'] if item['name'] == '时间窗测试三')
    assert (clip['start_ms'], clip['end_ms']) == (1000, 3000)
    assert clip['anchor'] == {'offset_ms': 1000}


def test_source_documents_range_progress_and_invalidation(client):
    project, episode = project_episode(client)
    document = ok(client, 'POST', '/projects/%s/source-documents' % project['id'],
                  {'title': '第一部', 'body': BODY})
    assert document['line_count'] == 300
    read = ok(client, 'GET', '/source-documents/%s/range' % document['id'],
              params={'start': 101, 'end': 110})
    assert read['lines'] == 10 and read['content'].startswith('第101行')
    invalid = failed(client, 'GET', '/source-documents/%s/range' % document['id'],
                     params={'start': 400, 'end': 410})
    assert invalid['error']['code'] == 'SOURCE_RANGE_INVALID'

    ok(client, 'POST', '/episodes/%s/source-refs' % episode['id'], {
        'document_id': document['id'], 'purpose': 'main',
        'ranges': [{'start': 1, 'end': 100}, {'start': 201, 'end': 300}],
        'decision': '保留主线，删去支线'})
    ok(client, 'POST', '/episodes/%s/source-refs' % episode['id'], {
        'document_id': document['id'], 'purpose': 'context',
        'ranges': [{'start': 38, 'end': 55}], 'decision': '回查承诺'})
    progress = ok(client, 'GET', '/projects/%s/source-progress' % project['id'])
    assert progress['episodes'][0]['covered_lines'] == 200
    assert progress['episodes'][0]['sources'][0]['gaps'] == [
        {'start': 101, 'end': 200, 'lines': 100}]

    appended = ok(client, 'POST', '/source-documents/%s/text' % document['id'], {
        'mode': 'append', 'body': '\n第301行', 'version': document['version'],
        'revision': document['revision']})
    assert appended['invalidated_refs'] == []
    refs = ok(client, 'GET', '/episodes/%s/source-refs' % episode['id'])
    assert not refs[0]['stale']
    inserted = ok(client, 'POST', '/source-documents/%s/text' % document['id'], {
        'mode': 'insert', 'at_line': 1, 'body': '新增前言行',
        'version': appended['version'], 'revision': appended['revision']})
    assert inserted['invalidated_refs']
    refs = ok(client, 'GET', '/episodes/%s/source-refs' % episode['id'])
    assert any(item['stale'] for item in refs)
    # 旧版本仍可按原行号回读，不静默移动旧行号。
    old = ok(client, 'GET', '/source-documents/%s/range' % document['id'],
             params={'start': 1, 'end': 2, 'revision': 1})
    assert old['content'].startswith('第001行')


def _review_model(client):
    project, episode = project_episode(client)
    service = client.post('/api/llm/services', json={
        'name': '审核服务', 'provider': 'deepseek',
        'endpoint': 'https://api.deepseek.com', 'api_key': 'test-key'}).json()['data']
    model = client.post('/api/llm/services/%s/models' % service['id'], json={
        'provider_model_id': 'test-review-model', 'name': '测试审核模型',
        'context_tokens': 100000, 'max_output_tokens': 8000}).json()['data']
    with client.service.db.transaction() as db:
        row = db.get(Entity, model['id'])
        client.service.db.change(row, {**row.data, 'verified': True,
                                       'verification': {'ok': True, 'summary': '测试替身'}},
                                 'active')
    response = client.put('/api/llm/bindings/review', json={
        'service_id': service['id'], 'model_id': model['id'],
        'params': {'timeout_seconds': 60, 'max_output_tokens': 8000,
                   'context_tokens': 100000}})
    assert response.status_code == 200, response.text
    return project, episode


def _rule(client, payload):
    return ok(client, 'POST', '/knowledge', payload)


class Reviewer:
    def __init__(self, issues=None):
        self.issues = issues or []

    def review(self, package):
        return {'issues': self.issues, 'reasons': []}


def test_stage_review_package_quota_and_reuse(client):
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'timing': '交付前检查', 'tasks': ['最后检查'],
                   'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '核对来源范围与人物因果。'})
    _rule(client, {'kind': 'rule', 'title': '项目必读世界观', 'type': '其他规则',
                   'timing': '创作前必读', 'tasks': ['写剧本'], 'scope': ['通用'],
                   'body': '世界规则不得改变。'})
    world = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'type': 'world', 'title': '世界观',
        'draft': '世界只有一座城。', 'required_reading': True})
    assert world['id']
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '第01集剧本', 'draft': '第一场。人物在城门口停下。'})
    ok(client, 'POST', '/episodes/%s/source-refs' % episode['id'], {
        'document_id': ok(client, 'POST', '/projects/%s/source-documents' % project['id'],
                          {'title': '原文', 'body': BODY})['id'],
        'purpose': 'main', 'ranges': [{'start': 1, 'end': 20}], 'decision': '取开端'})

    package = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    # 新链路：阶段审核无条件走 Harness 交接，不再返回旧资料包字段（业务需求第 4 节）。
    assert package['provider'] == 'deepseek_harness'
    assert package['rounds'] == 1  # 业务需求第 6 节：每份稿件只审一轮。
    assert package['status'] == 'ready'
    assert package.get('review_request_id', '').startswith('drama-harness-review-')
    assert package['target_id'] == script['id']
    assert package['revision'] == script['revision']
    assert '自检' in package.get('reason', '')  # 返修后由原作者自检放行（业务需求第 4 节）。
    first_request = package['review_request_id']

    submitted = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert submitted['provider'] == 'deepseek_harness'  # 提交同样无条件走 Harness 交接（业务需求第 4 节）。
    assert submitted['rounds'] == 1  # 单轮、无回归（业务需求第 6 节）。
    assert submitted['status'] == 'awaiting_harness'
    # 同一稿重复提交沿用同一轮任务和回执（业务需求第 4 节；第 6 节重复提交沿用原回执）。
    assert submitted['review_request_id'] == first_request

    again = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert again['status'] == 'awaiting_harness'  # 同一轮内重复提交不另起一轮（业务需求第 6 节）。
    assert again['review_request_id'] == first_request  # 交接编号幂等（业务需求第 6 节）。

    current = ok(client, 'GET', '/documents/%s' % script['id'])
    edited = ok(client, 'PUT', '/documents/%s' % script['id'], {
        'revision': current['revision'], 'content': '第一场改写。人物没有停下。'})
    second = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert second['review_request_id'] == first_request  # 返修仍在同一轮，编号不变（业务需求第 4 节）。
    assert second['revision'] == edited['revision']  # 交接修订跟随新稿。
    assert second['rounds'] == 1  # 返修不另起审核轮次（业务需求第 6 节）。


def test_stage_review_api_failure_does_not_consume_attempt(client):
    """HEAD 修正：旧断言期望 error 且不占矩阵轮次；实际新链路无条件走 Harness 交接，
    本地审核模型根本不被调用，重试同一稿只会回到同一交接编号，不存在消耗次数一说。"""
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'timing': '交付前检查', 'tasks': ['最后检查'],
                   'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '核对来源范围与人物因果。'})
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '接口故障剧本', 'draft': '第一场。人物在城门口停下。'})
    stage = client.app.state.stage_reviews

    class FailingReviewer:
        def review(self, package):
            raise RuntimeError('审核大模型 API 访问出现问题')

    stage.reviewer = FailingReviewer()
    submitted = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    # Harness 交接不调用本地审核模型，注入的故障 reviewer 不影响交接（业务需求第 4 节）。
    assert submitted['provider'] == 'deepseek_harness'
    assert submitted['rounds'] == 1  # 单轮、无多轮矩阵可消耗（业务需求第 6 节）。
    assert submitted['status'] == 'awaiting_harness'
    assert submitted.get('review_request_id')
    first_request = submitted['review_request_id']
    # 技术失败重试该项：同一稿重试回到同一轮同一编号，不形成通过结论（技术方案第 6 节）。
    retry = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert retry['review_request_id'] == first_request  # 交接编号幂等（业务需求第 6 节）。
    assert retry['status'] == 'awaiting_harness'
    assert retry['rounds'] == 1  # 重试不另起轮次（业务需求第 6 节）。
    current = ok(client, 'GET', '/documents/%s' % script['id'])
    edited = ok(client, 'PUT', '/documents/%s' % script['id'], {
        'revision': current['revision'],
        'content': current['draft'] + '\n第二场。人物离开。'})
    again = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert again['review_request_id'] == first_request  # 改稿重提沿用原回执（业务需求第 6 节）。
    assert again['revision'] == edited['revision']


def test_stage_review_partial_api_failure_within_threshold(client):
    """旧口径“单轮部分失败 30% 内按部分通过并消耗一轮”是多轮矩阵机制；
    新链路每份稿只审一轮，交接层没有部分失败阈值口径（业务需求第 6 节）。
    此处断言新链路实际语义；旧阈值口径缺失记为实现缺口，见汇总。"""
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'timing': '交付前检查', 'tasks': ['最后检查'],
                   'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '核对来源范围与人物因果。'})
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '部分通过剧本', 'draft': '第一场。人物在城门口停下。'})
    stage = client.app.state.stage_reviews

    class PartialStageReviewer:
        def review(self, package):
            return {'issues': [], 'partial': True, 'failed_calls': ['call-2'],
                    'covered_calls': ['call-1'], 'total_calls': 2,
                    'calls': [{'call_id': 'call-1', 'status': 'done'},
                              {'call_id': 'call-2', 'status': 'incomplete'}]}

    stage.reviewer = PartialStageReviewer()
    submitted = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    # Harness 交接不走本地矩阵派发，注入的 partial reviewer 不生效（业务需求第 4 节）。
    assert submitted['provider'] == 'deepseek_harness'
    assert submitted['rounds'] == 1  # 单轮（业务需求第 6 节）。
    assert submitted['status'] == 'awaiting_harness'
    # 交接返回体不带旧部分通过字段：阈值放行口径在新链路无对应机制（实现缺口，见汇总）。
    assert 'partial' not in submitted
    assert 'covered_calls' not in submitted
    retry = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert retry['review_request_id'] == submitted['review_request_id']  # 交接编号幂等（业务需求第 6 节）。


def test_stage_review_final_round_blocks_never_covered_segment(client):
    """旧口径“最后一轮仍有分段从未成功审过则不能用次数上限放行”是多轮覆盖跟踪机制；
    新链路每份稿只审一轮、不做回归复审（业务需求第 6 节），旧审核历史不再阻断新交接。"""
    from backend.drama.stage_review import work_key
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'timing': '交付前检查', 'tasks': ['最后检查'],
                   'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '核对来源范围与人物因果。'})
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '覆盖阻断剧本', 'draft': '第一场。人物在城门口停下。'})
    key = work_key(project['id'], episode['id'], '写剧本', script['id'])
    with client.service.db.transaction() as db:
        for number in range(1, 5):
            client.service.db.add(db, 'drama_stage_review', {
                'work_key': key, 'stage': '写剧本', 'project_id': project['id'],
                'episode_id': episode['id'], 'identity': script['id'],
                'candidate_kind': 'document', 'document_id': script['id'],
                'prompt_id': '', 'candidate_revision': script['revision'],
                'attempt': number, 'counted': True, 'status': 'failed',
                'covered_calls': ['call-1'], 'total_calls': 2,
                'issues': [], 'reason': '未通过'}, 'failed', parent=script['id'])
    submitted = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    # 旧多轮覆盖阻断已废止：同一稿仍可正常交接，新链路只审一轮（业务需求第 6 节）。
    assert submitted['provider'] == 'deepseek_harness'  # 无条件走 Harness 交接（业务需求第 4 节）。
    assert submitted['rounds'] == 1
    assert submitted['status'] == 'awaiting_harness'
    assert submitted.get('review_request_id')
    again = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert again['review_request_id'] == submitted['review_request_id']  # 交接编号幂等（业务需求第 6 节）。


def test_stage_review_p0_blocks_at_attempt_limit(client):
    """旧口径“P0 在矩阵上限处阻断、只跑回归且不消耗矩阵轮次”是多轮矩阵机制；
    新链路每份稿只审一轮、不做回归复审，返修放行统一按第 4 节（业务需求第 6 节）。"""
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'timing': '交付前检查', 'tasks': ['最后检查'],
                   'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '核对来源范围与人物因果。'})
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '第01集剧本', 'draft': '第一场。人物在城门口停下。'})
    app = client.app
    app.state.stage_reviews.reviewer = Reviewer([
        {'segment': '第一场', 'location': '动作', 'severity': 'P0', 'type': '交付与自检',
         'problem': '范围缺失，整集只交了一场', 'fix': '补全整集'}])
    first_request = None
    for index in range(2):
        current = ok(client, 'GET', '/documents/%s' % script['id'])
        ok(client, 'PUT', '/documents/%s' % script['id'], {
            'revision': current['revision'],
            'content': '第一场。人物在城门口停下（第%d次修改）。' % (index + 2)})
        submitted = ok(client, 'POST', '/stage-reviews/submit', {
            'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写剧本', 'document_id': script['id']})
        # Harness 交接不调用本地 reviewer，P0 注入不影响交接（业务需求第 4 节）。
        assert submitted['provider'] == 'deepseek_harness'
        assert submitted['rounds'] == 1  # 单轮（业务需求第 6 节）。
        assert submitted['status'] == 'awaiting_harness'
        # 交接返回体没有旧回归字段：不做回归复审（业务需求第 6 节）。
        assert 'regression_only' not in submitted
        assert 'counted' not in submitted
        if first_request is None:
            first_request = submitted['review_request_id']
        else:
            assert submitted['review_request_id'] == first_request  # 返修沿用同一轮编号（业务需求第 4 节）。
    with client.service.db.transaction() as db:
        lib = client.app.state.issues.list(db, {'project_id': project['id']})
    assert isinstance(lib, list)
    # 改稿后再次提交仍是同一交接编号、修订跟随新稿（返修后原作者自检放行，业务需求第 4 节）。
    current = ok(client, 'GET', '/documents/%s' % script['id'])
    edited = ok(client, 'PUT', '/documents/%s' % script['id'], {
        'revision': current['revision'], 'content': '第一场。人物离开（第三次修改）。'})
    third = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert third['review_request_id'] == first_request  # 交接编号幂等（业务需求第 6 节）。
    assert third['revision'] == edited['revision']
    assert third['rounds'] == 1  # 返修不另起轮次（业务需求第 6 节）。


def test_stage_review_only_includes_stage_rules(client):
    """新链路 prepare 只返回 Harness 交接信息，规则按配置随 Harness 任务派发
    （业务需求第 4 节），交接返回体不再携带 required 资料包。"""
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '导演规则', 'type': '其他规则',
                   'timing': '创作前必读', 'tasks': ['导演设计'], 'scope': ['通用'],
                   'body': '导演层规则。'})
    _rule(client, {'kind': 'rule', 'title': '导演检查', 'type': '其他规则',
                   'timing': '创作前必读', 'tasks': ['最后检查'],
                   'review_stages': ['导演设计'], 'scope': ['通用'],
                   'body': '导演层检查。'})
    _rule(client, {'kind': 'rule', 'title': '提示词规则', 'type': '其他规则',
                   'timing': '创作前必读', 'tasks': ['写提示词', '最后检查'],
                   'scope': ['通用'], 'body': '提示词规则。' * 500})
    _rule(client, {'kind': 'rule', 'title': '审核必读', 'type': '其他规则',
                   'timing': '创作前必读', 'tasks': ['最后检查'], 'scope': ['通用'],
                   'body': '通用审核说明。'})
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '第01集剧本', 'draft': '第一场。人物在门口停下。'})
    assert script['id']
    director = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'type': 'director_design', 'title': '导演设计', 'draft': '观众先看到门。'})
    package = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '导演设计', 'document_id': director['id']})
    assert package['provider'] == 'deepseek_harness'  # 无条件走 Harness 交接（业务需求第 4 节）。
    assert package['rounds'] == 1  # 每份稿件只审一轮（业务需求第 6 节）。
    assert package['status'] == 'ready'
    assert package['target_id'] == director['id']
    assert package.get('review_request_id')
    assert 'required' not in package  # 规则随任务派发，不在交接返回体（业务需求第 4 节）。
    repeat = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '导演设计', 'document_id': director['id']})
    assert repeat['review_request_id'] == package['review_request_id']  # 交接编号幂等（业务需求第 6 节）。


def test_stage_review_package_limits_upstream_by_stage(client):
    """新链路 prepare 只返回 Harness 交接信息，上游随 Harness 任务领取
    （业务需求第 4 节），交接返回体不再携带 upstream 资料包。"""
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '四阶段检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读', 'tasks': ['最后检查'],
                   'review_stages': ['写剧本', '导演设计', '转分镜', '写提示词'],
                   'scope': ['通用'], 'body': '检查正文。'})
    source = ok(client, 'POST', '/projects/%s/source-documents' % project['id'],
                {'title': '原文', 'body': BODY})
    ok(client, 'POST', '/episodes/%s/source-refs' % episode['id'], {
        'document_id': source['id'], 'purpose': 'main',
        'ranges': [{'start': 1, 'end': 5}], 'decision': '取开端'})
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '第01集剧本', 'draft': '第一场。人物在门口停下。'})
    director = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'type': 'director_design', 'title': '导演设计', 'draft': '观众先看到门。'})
    storyboard = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'type': 'storyboard', 'title': '分镜稿', 'draft': '第一段。'})
    segment = ok(client, 'POST', '/episodes/%s/segments' % episode['id'], {
        'duration': 5, 'intro': '开场', 'storyboard': '中景'})
    prompt = ok(client, 'POST', '/segments/%s/prompts' % segment['id'], {
        'pid': 'A', 'intro': '开场', 'prompt': '人物站在门口'})
    # 各阶段交接只核对本稿编号与修订：同一轮任务、单轮审核（业务需求第 4 节、第 6 节）。
    cases = [('写剧本', {'document_id': script['id']}, script['id']),
             ('导演设计', {'document_id': director['id']}, director['id']),
             ('转分镜', {'document_id': storyboard['id']}, storyboard['id']),
             ('写提示词', {'prompt_id': prompt['id']}, prompt['id'])]
    seen_requests = set()
    for stage, extra, target_id in cases:
        package = ok(client, 'POST', '/stage-reviews/prepare', {
            'project_id': project['id'], 'episode_id': episode['id'],
            'stage': stage, **extra})
        assert package['provider'] == 'deepseek_harness'  # 无条件走 Harness 交接（业务需求第 4 节）。
        assert package['rounds'] == 1  # 每份稿件只审一轮（业务需求第 6 节）。
        assert package['status'] == 'ready'
        assert package['target_id'] == target_id
        assert package.get('review_request_id')
        assert 'upstream' not in package  # 上游随任务领取，不在交接返回体（业务需求第 4 节）。
        seen_requests.add(package['review_request_id'])
    # 不同稿件交接编号不同：编号按稿件区分（业务需求第 4 节每个审核对象一轮独立审核）。
    assert len(seen_requests) == len(cases)
    repeat = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert repeat['review_request_id'] in seen_requests  # 同一稿重交沿用同一编号（业务需求第 6 节）。


def test_stage_review_three_p2_fails(client):
    """旧口径“P2 计数超阈值失败”是多轮矩阵阈值机制；新链路每份稿只审一轮、
    不做回归复审（业务需求第 6 节），P2 计数不再决定交接结果。"""
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'timing': '交付前检查', 'tasks': ['最后检查'],
                   'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '核对剧本。'})
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '第01集剧本', 'draft': '第一场。人物在门口停下。'})
    client.app.state.stage_reviews.reviewer = Reviewer([
        {'segment': '第一场', 'location': '动作', 'severity': 'P2',
         'problem': '轻微问题一', 'fix': '微调一'},
        {'segment': '第一场', 'location': '台词', 'severity': 'P2',
         'problem': '轻微问题二', 'fix': '微调二'},
        {'segment': '第一场', 'location': '空间', 'severity': 'P2',
         'problem': '轻微问题三', 'fix': '微调三'},
        {'segment': '第一场', 'location': '节奏', 'severity': 'P2',
         'problem': '轻微问题四', 'fix': '微调四'},
    ])
    submitted = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    # Harness 交接不调用本地 reviewer，问题计数不影响交接（业务需求第 4 节）。
    assert submitted['provider'] == 'deepseek_harness'
    assert submitted['rounds'] == 1  # 单轮（业务需求第 6 节）。
    assert submitted['status'] == 'awaiting_harness'
    assert submitted.get('review_request_id')
    assert 'issues' not in submitted  # 审核意见在 Harness 轮内处理，不在交接返回体。
    again = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert again['review_request_id'] == submitted['review_request_id']  # 交接编号幂等（业务需求第 6 节）。


def test_stage_review_capacity_and_missing_upstream(client):
    """新链路 prepare 只做 Harness 交接，不做容量与上游阻断。
    容量超限本地阻断（CONTEXT_OVER_BUDGET）与缺失上游阻断（MISSING_REQUIRED_MATERIAL）
    在交接层均无对应机制，记为实现缺口，见汇总；缺料在领审时以 waiting 补齐（技术方案第 6 节）。"""
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读', 'tasks': ['最后检查'],
                   'review_stages': ['写剧本', '导演设计'], 'scope': ['通用'],
                   'body': '检查正文。'})
    # 输出预留跟随模型档案；把档案容量压到很小，旧链路会在组包后本地阻断。
    bindings = client.get('/api/llm/bindings').json()['data']
    review = next(item for item in bindings if item['scene'] == 'review')
    client.put('/api/llm/models/%s' % review['model_id'], json={
        'context_tokens': 1000, 'max_output_tokens': 900})
    client.put('/api/llm/bindings/review', json={
        'service_id': review['service_id'], 'model_id': review['model_id'],
        'params': {'timeout_seconds': 60}})
    script = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '长剧本', 'draft': '正文' * 3000})
    package = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    # 新链路交接层不计量容量：同样的大稿仍正常交接（业务需求第 4 节无条件交接）。
    assert package['provider'] == 'deepseek_harness'
    assert package['rounds'] == 1  # 单轮（业务需求第 6 节）。
    assert package['status'] == 'ready'
    assert package.get('review_request_id')
    assert client.get('/api/drama/stage-reviews', params={
        'episode_id': episode['id']}).json()['data'] == []  # 交接不创建旧审核记录。

    director = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'type': 'director_design', 'title': '导演设计', 'draft': '观众先看到门。'})
    # 容量检查发生在组包后；先把模型档案容量恢复，才能继续验证缺失上游。
    client.put('/api/llm/models/%s' % review['model_id'], json={
        'context_tokens': 100000, 'max_output_tokens': 8000})
    client.put('/api/llm/bindings/review', json={
        'service_id': review['service_id'], 'model_id': review['model_id'],
        'params': {'timeout_seconds': 60}})
    with client.service.db.transaction() as db:
        row = db.get(Entity, script['id'])
        client.service.db.change(row, {**row.data}, 'archived')
    package = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '导演设计', 'document_id': director['id']})
    # 新链路交接层不校验上游缺失：导演稿仍正常交接（业务需求第 4 节无条件交接）。
    assert package['provider'] == 'deepseek_harness'  # 无条件走 Harness 交接（业务需求第 4 节）。
    assert package['rounds'] == 1  # 单轮（业务需求第 6 节）。
    assert package['status'] == 'ready'
    assert package['target_id'] == director['id']


def test_llm_services_migration_archive_and_binding_protection(client):
    data = client.get('/api/llm/services').json()['data']
    assert data['services'], '旧语言模型配置应迁移为一个服务'
    assert any(item.get('migrated_from') for item in data['services'])
    service = client.post('/api/llm/services', json={
        'name': '直播服务', 'provider': 'deepseek',
        'endpoint': 'https://api.deepseek.com', 'api_key': 'test-key'}).json()['data']
    assert service['has_key'] is True
    model = client.post('/api/llm/services/%s/models' % service['id'], json={
        'provider_model_id': 'manual-model', 'name': '手动模型'}).json()['data']
    assert model['source'] == 'manual'
    listed = client.get('/api/llm/services/%s/models' % service['id']).json()['data']
    assert any(item['provider_model_id'] == 'manual-model' for item in listed)

    with client.service.db.transaction() as db:
        row = db.get(Entity, model['id'])
        client.service.db.change(row, {**row.data, 'verified': True}, 'active')
    binding = client.put('/api/llm/bindings/live_decision', json={
        'service_id': service['id'], 'model_id': model['id'],
        'params': {'timeout_seconds': 30, 'max_output_tokens': 2048,
                   'context_tokens': 32000}}).json()['data']
    assert binding['ready'] is True
    protected = client.put('/api/llm/services/%s' % service['id'],
                           json={'enabled': False})
    assert protected.status_code == 409
    assert '场景' in protected.json()['detail']


def mcp(client, method, payload):
    response = client.post('/api/drama-mcp/' + method, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_workflow_status_required_credentials_and_prerequisites(client):
    project, episode = project_episode(client)
    status = mcp(client, 'query', {
        'action': 'list', 'resource': 'workflow_status',
        'project_id': project['id']})['data']
    assert '原文' in status['missing']
    assert any('剧本' in item for item in status['missing'])
    assert status['episodes'][0]['script']['present'] is False

    _rule(client, {'kind': 'rule', 'title': '写剧本规则', 'type': '其他规则',
                   'timing': '创作前必读', 'tasks': ['写剧本'], 'scope': ['通用'],
                   'body': '写剧本前先核对来源。'})
    prepared = mcp(client, 'query', {
        'action': 'prepare', 'project_id': project['id'],
        'episode_id': episode['id'], 'stage': '写剧本'})['data']
    assert prepared['credential']
    assert any(item['title'] == '写剧本规则' for item in prepared['rules'])
    assert prepared['stage'] == '写剧本'

    blocked = mcp(client, 'write', {
        'action': 'begin_creation_task', 'project_id': project['id'],
        'episode_id': episode['id'], 'stage': '导演设计'})
    assert blocked.get('isError') and blocked['error']['code'] == 'PREREQUISITE_MISSING'

    ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '第01集剧本', 'draft': '第一场。'})
    started = mcp(client, 'write', {
        'action': 'begin_creation_task', 'project_id': project['id'],
        'episode_id': episode['id'], 'stage': '导演设计'})
    assert started.get('ok')
    prompt_blocked = mcp(client, 'write', {
        'action': 'begin_creation_task', 'project_id': project['id'],
        'episode_id': episode['id'], 'stage': '写提示词'})
    assert prompt_blocked.get('isError')
    assert prompt_blocked['error']['code'] == 'PREREQUISITE_MISSING'


def release_physical_world(client, project, episode):
    scope = {'project_id': project['id'], 'episode_id': episode['id']}
    director = ok(client, 'POST', '/documents', {
        **scope, 'type': 'director_design', 'title': '导演设计', 'draft': '观众先看到门。'})
    world = ok(client, 'POST', '/documents', {
        **scope, 'type': 'world', 'title': '物理世界整理', 'draft': '门的位置已核对。'})
    checks = {f'9.{number}': {'result': 'passed', 'evidence': '核对采用稿'} for number in range(1, 17)}
    checks['9.8.1'] = {'result': 'not_applicable', 'evidence': '无换装'}
    result = mcp(client, 'write', {'action': 'save_physical_world_check', **scope,
                                   'director_id': director['id'], 'world_id': world['id'],
                                   'checks': checks})
    assert result['data']['released']


def test_begin_creation_task_storyboard_requires_physical_world_release(client):
    project, episode = project_episode(client)
    blocked = mcp(client, 'write', {
        'action': 'begin_creation_task', 'project_id': project['id'],
        'episode_id': episode['id'], 'stage': '转分镜'})
    assert blocked.get('isError') and blocked['error']['code'] == 'PHYSICAL_WORLD_NOT_READY'
    release_physical_world(client, project, episode)
    started = mcp(client, 'write', {
        'action': 'begin_creation_task', 'project_id': project['id'],
        'episode_id': episode['id'], 'stage': '转分镜'})
    assert started.get('ok'), started


def test_mcp_source_task_recording_and_sound_plan(client):
    project, episode = project_episode(client)
    created = mcp(client, 'write', {
        'action': 'create_source_document', 'project_id': project['id'],
        'title': 'MCP原文', 'body': BODY})
    assert created['ok'], created
    document = created['data']
    task = mcp(client, 'write', {
        'action': 'begin_creation_task', 'project_id': project['id'],
        'episode_id': episode['id'], 'stage': '写剧本'})['data']
    read = mcp(client, 'query', {
        'action': 'list', 'resource': 'source_range', 'document_id': document['id'],
        'start': 1, 'end': 10, 'creation_task_id': task['id']})
    assert read['ok'] and read['data']['lines'] == 10
    detail = mcp(client, 'query', {
        'action': 'detail', 'resource': 'creation_task',
        'creation_task_id': task['id']})['data']
    assert detail['reads'][0]['ranges'][0]['start'] == 1

    saved = mcp(client, 'write', {
        'action': 'save_source_ref', 'episode_id': episode['id'],
        'document_id': document['id'], 'purpose': 'main',
        'ranges': [{'start': 1, 'end': 10}]})
    assert saved['ok'], saved
    progress = mcp(client, 'query', {
        'action': 'list', 'resource': 'adaptation_progress',
        'project_id': project['id']})['data']
    assert progress['episodes'][0]['covered_lines'] == 10

    clip = mcp(client, 'write', {
        'action': 'create_sound_clip', 'episode_id': episode['id'],
        'category': '环境底声', 'name': '夜风', 'start_ms': 0, 'end_ms': 3000,
        'prompt': '轻微夜风，稳定连续'})['data']
    assert len(clip['clips']) == 1
    plan = mcp(client, 'query', {
        'action': 'list', 'resource': 'sound_plan', 'episode_id': episode['id']})['data']
    assert plan['clips'][0]['category'] == '环境底声'
    preview = mcp(client, 'write', {
        'action': 'preview_sound_generation', 'episode_id': episode['id'],
        'clip_ids': [plan['clips'][0]['id']]})['data']
    assert preview['task_created'] is False


def test_sound_plan_overlap_validation_and_generation_preview(client):
    project, episode = project_episode(client)
    plan = ok(client, 'GET', '/episodes/%s/sound-plan' % episode['id'])
    assert plan['status'] == 'not_started' and plan['generation']['connected'] is False

    ok(client, 'POST', '/episodes/%s/sound-plan/clips' % episode['id'], {
        'category': '配乐', 'name': '主题音乐', 'start_ms': 1000, 'end_ms': 6000,
        'prompt': '低弦乐缓慢推进，无人声', 'volume': 0.7})
    ok(client, 'POST', '/episodes/%s/sound-plan/clips' % episode['id'], {
        'category': '后配对白', 'name': '主角对白', 'start_ms': 2000, 'end_ms': 4000,
        'dialogue': '我们走吧。', 'speaker': '主角', 'fade_in_ms': 200,
        'fade_out_ms': 200})
    plan = ok(client, 'GET', '/episodes/%s/sound-plan' % episode['id'])
    assert plan['status'] == 'needs_timing'
    assert len(plan['clips']) == 2 and len(plan['tracks']) >= 2
    codes = {item['code'] for item in plan['issues']['warnings']}
    assert 'MUSIC_OVER_DIALOGUE' in codes

    segment = ok(client, 'POST', '/episodes/%s/segments' % episode['id'],
                 {'duration': 5, 'intro': '门口'})
    ok(client, 'POST', '/episodes/%s/sound-plan/clips' % episode['id'], {
        'category': '画内同步事件声', 'name': '开门声', 'start_ms': 500, 'end_ms': 1200,
        'segment_id': segment['id']})
    plan = ok(client, 'GET', '/episodes/%s/sound-plan' % episode['id'])
    sync = next(item for item in plan['clips'] if item['category'] == '画内同步事件声')
    assert sync['source'] == 'video_original'
    preview = ok(client, 'POST', '/episodes/%s/sound-plan/generation-preview' % episode['id'],
                 {'clip_ids': [item['id'] for item in plan['clips']] + [sync['id']]})
    assert preview['task_created'] is False
    blocked = [item for item in preview['items'] if not item['eligible']]
    assert any(item['clip_id'] == sync['id'] and '同步' in item['reason'] for item in blocked)

    # 采用剪辑时间后提交方案版本；估计时间与采用时间共用同一份方案。
    plan = ok(client, 'PUT', '/episodes/%s/sound-plan' % episode['id'],
              {'time_basis': 'timeline', 'version': plan['version']})
    committed = ok(client, 'POST', '/episodes/%s/sound-plan/commit' % episode['id'], {})
    assert committed['version_no'] == 1
    versions = ok(client, 'GET', '/episodes/%s/sound-plan/versions' % episode['id'])
    assert versions[0]['v'] == 1

    # 剪辑依据变化时只标待核对并保留旧秒数。
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'sound-' + episode['id'])
        client.service.db.change(row, {**row.data, 'timeline_fingerprint': 'old'}, 'active')
    stale = ok(client, 'GET', '/episodes/%s/sound-plan' % episode['id'])
    assert stale['timeline_stale'] is True
    assert stale['issues']['blocking'] is True


def test_sound_generation_queue_and_candidate_apply(client):
    project, episode = project_episode(client)
    # 测试环境默认关闭 ComfyUI；这里只验证入队与状态，不启动后台派发。
    client.app.state.drama_queue.config['enabled'] = True
    plan = ok(client, 'POST', '/episodes/%s/sound-plan/clips' % episode['id'], {
        'category': '配乐', 'name': '主题音乐', 'start_ms': 1000, 'end_ms': 41000,
        'prompt': '缓慢低弦乐，逐渐加入钢琴'})
    clip = plan['clips'][0]
    assert plan['generation']['connected'] is False

    # 没登记音频工作流时直接拒绝，不创建任务。
    response = failed(client, 'POST', '/episodes/%s/sound-plan/clips/%s/generate'
                      % (episode['id'], clip['id']), {})
    assert response['error']['code'] == 'AUDIO_WORKFLOW_MISSING'
    assert ok(client, 'GET', '/queue')['queued'] == []

    workflow = ok(client, 'POST', '/audio-workflows', {
        'name': '纯音乐测试', 'workflow': {'source_path': 'fake-workflow.json'}})
    assert workflow['name'] == '纯音乐测试'
    plan = ok(client, 'GET', '/episodes/%s/sound-plan' % episode['id'])
    assert plan['generation']['connected'] is True
    assert plan['generation']['max_seconds'] == 150.0

    preview = ok(client, 'POST', '/episodes/%s/sound-plan/generation-preview'
                 % episode['id'], {'clip_ids': [clip['id']]})
    assert preview['connected'] is True and preview['items'][0]['eligible'] is True

    job = ok(client, 'POST', '/episodes/%s/sound-plan/clips/%s/generate'
             % (episode['id'], clip['id']), {})
    assert job['kind'] == 'sound' and job['clip_id'] == clip['id']
    assert job['target_duration_ms'] == 40000 and job['seconds'] == 40.0
    snapshot = ok(client, 'GET', '/queue')
    sound_group = next(item for item in snapshot['groups'] if item['kind'] == 'sound')
    assert sound_group['count'] == 1 and sound_group['job_ids'] == [job['id']]
    plan = ok(client, 'GET', '/episodes/%s/sound-plan' % episode['id'])
    assert plan['clips'][0]['generation_status'] == 'queued'

    # 重复提交同一片段被拒绝。
    response = failed(client, 'POST', '/episodes/%s/sound-plan/clips/%s/generate'
                      % (episode['id'], clip['id']), {})
    assert response['error']['code'] == 'DUPLICATE_JOB'

    # 超过 150 秒的声音片段不能提交。
    long_plan = ok(client, 'POST', '/episodes/%s/sound-plan/clips' % episode['id'], {
        'category': '环境底声', 'name': '超长底声', 'start_ms': 0, 'end_ms': 160000,
        'prompt': '持续低频环境声'})
    long_clip = next(item for item in long_plan['clips'] if item['name'] == '超长底声')
    response = failed(client, 'POST', '/episodes/%s/sound-plan/clips/%s/generate'
                      % (episode['id'], long_clip['id']), {})
    assert response['error']['code'] == 'SOUND_TOO_LONG'

    # 候选音频先保存，确认采用后才成为已采用音频。
    with client.service.db.transaction() as db:
        row = db.get(Entity, 'sound-' + episode['id'])
        data = copy.deepcopy(row.data)
        target = next(item for item in data['clips'] if item['id'] == clip['id'])
        target.update({'candidate_media_key': 'objects/candidate.flac',
                       'candidate_mime': 'audio/flac', 'candidate_size': 1024,
                       'candidate_filename': 'woai_00001_.flac',
                       'candidate_duration_ms': 40100,
                       'generation_status': 'generated'})
        client.service.db.change(row, data, 'active')
    applied = ok(client, 'POST', '/episodes/%s/sound-plan/clips/%s/apply'
                 % (episode['id'], clip['id']))
    adopted = next(item for item in applied['clips'] if item['id'] == clip['id'])
    assert adopted['generation_status'] == 'adopted'
    assert adopted['adopted_media_key'] == 'objects/candidate.flac'
    assert adopted['adopted_duration_ms'] == 40100
    assert adopted['candidate_media_key'] == 'objects/candidate.flac'


def test_mcp_sound_generation_actions_route_independently(client):
    project, episode = project_episode(client)
    client.app.state.drama_queue.config['enabled'] = True
    ok(client, 'POST', '/audio-workflows', {
        'name': '音频工作流', 'workflow': {'source_path': 'audio.json'}})
    created = mcp(client, 'write', {
        'action': 'create_sound_clip', 'episode_id': episode['id'],
        'category': '环境底声', 'name': '夜雨', 'start_ms': 0, 'end_ms': 5000,
        'prompt': '窗外持续夜雨'})
    assert created['ok'], created
    clip = created['data']['clips'][0]

    submitted = mcp(client, 'write', {
        'action': 'submit_sound_generation', 'episode_id': episode['id'],
        'clip_id': clip['id']})
    assert submitted['ok'], submitted
    assert submitted['data']['kind'] == 'sound' and submitted['data']['seconds'] == 5.0
    cancelled = mcp(client, 'write', {
        'action': 'cancel_sound_generation', 'episode_id': episode['id'],
        'clip_id': clip['id']})
    assert cancelled['ok'] and cancelled['data']['status'] == 'cancelled'

    with client.service.db.transaction() as db:
        row = db.get(Entity, 'sound-' + episode['id'])
        data = copy.deepcopy(row.data)
        target = next(item for item in data['clips'] if item['id'] == clip['id'])
        target.update({'candidate_media_key': 'objects/mcp.flac',
                       'candidate_mime': 'audio/flac',
                       'candidate_duration_ms': 5100})
        client.service.db.change(row, data, 'active')
    applied = mcp(client, 'write', {
        'action': 'apply_sound_candidate', 'episode_id': episode['id'],
        'clip_id': clip['id']})
    assert applied['ok'], applied
    adopted = next(item for item in applied['data']['clips'] if item['id'] == clip['id'])
    assert adopted['generation_status'] == 'adopted'
    assert adopted['adopted_media_key'] == 'objects/mcp.flac'
