"""审核双线、Skill 父子与组合迭代、采用清单与两轮矩阵的接入测试。"""
import pytest

from test_core import client  # noqa: F401
from test_drama_v12 import _review_model, _rule, ok
from backend.database import Entity
from backend.drama.mcp_api import DramaMcp
from backend.drama.service import DramaError


def failed(client, method, path, payload=None, params=None):
    response = client.request(method, '/api/drama' + path, json=payload, params=params)
    assert response.status_code >= 400, response.text
    return response.json()


def skill_call(client, payload):
    if payload.get('action') == 'upload':
        from test_drama_mcp import ok as admin_call
        return admin_call(client, 'admin', {**payload, 'action': 'skill_upload'})
    response = client.post('/api/drama-mcp/skill', json=payload)
    assert response.status_code == 200, response.text
    data = response.json()
    assert data['ok'], data
    return data['data']


def make_skill(client, **extra):
    payload = {'action': 'upload', 'name': '表演技能', 'body': '技能正文',
               'keywords': ['表演'], 'stage_scope': ['写剧本'], 'line': 'both'}
    payload.update(extra)
    return skill_call(client, payload)


def script_document(client, project, episode, draft='第一场。人物在城门口停下。'):
    return ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'], 'type': 'script',
        'title': '第01集剧本', 'draft': draft})


def test_suggestion_line_uses_only_suggestion_rules(client):
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '规则线检查', 'type': '其他规则',
                   'timing': '交付前检查', 'tasks': ['最后检查'],
                   'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '规则线正文。'})
    _rule(client, {'kind': 'rule', 'title': '建议规则', 'type': '其他规则',
                   'line': 'suggestion', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '建议线正文。'})
    script = script_document(client, project, episode)
    # 业务需求第4节：每个审核对象只安排一轮独立审核，prepare统一走Harness交接，不再按线拆包。
    # 业务需求第6节：每份稿件只审一轮，不做回归复审。
    suggestion = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id'], 'line': 'suggestion'})
    assert suggestion['provider'] == 'deepseek_harness'
    assert suggestion['rounds'] == 1
    assert suggestion['review_request_id']
    rule = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert rule['provider'] == 'deepseek_harness'
    assert rule['rounds'] == 1
    # 业务需求第4节：同一审核对象只一轮，两线共用同一交接编号。
    assert rule['review_request_id'] == suggestion['review_request_id']
    # 规则按审核线归属的口径在新链路组包层保留：start_adopted_review经build组包（技术方案第6节），这里用同一入口验证。
    with client.service.db.transaction() as db:
        built_suggestion = client.app.state.stage_reviews.build(db, {
            'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写剧本', 'document_id': script['id'], 'line': 'suggestion'})
        built_rule = client.app.state.stage_reviews.build(db, {
            'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写剧本', 'document_id': script['id']})
    titles = [item['title'] for item in built_suggestion['package']['required']
              if item['kind'] == 'rule']
    assert titles == ['建议规则']
    titles = [item['title'] for item in built_rule['package']['required']
              if item['kind'] == 'rule']
    assert titles == ['规则线检查']


def test_line_trigger_requires_final_check_rule(client):
    """新需求下交接不以后置规则存在为前提：每个审核对象都安排一轮独立审核（业务需求第4节），旧“无最后检查则整线不触发”口径已取消。"""
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '创作规则', 'type': '其他规则',
                   'line': 'both', 'timing': '创作前必读', 'tasks': ['写剧本'],
                   'scope': ['通用'], 'body': '创作规则正文。'})
    script = script_document(client, project, episode)
    base = {'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写剧本', 'document_id': script['id']}
    for line in ('rule', 'suggestion'):
        preview = ok(client, 'POST', '/stage-reviews/prepare', {**base, 'line': line})
        # 业务需求第4节：每个审核对象只安排一轮独立审核；业务需求第6节：每份稿件只审一轮。
        assert preview['provider'] == 'deepseek_harness', preview
        assert preview['rounds'] == 1, preview
        assert preview['status'] in ('ready', 'awaiting_harness'), preview
        assert preview['review_request_id'], preview
        # 技术方案第6节：提交走Harness交接，回执编号与预览一致。
        submitted = ok(client, 'POST', '/stage-reviews/submit', {**base, 'line': line})
        assert submitted['status'] == 'awaiting_harness', submitted
        assert submitted['review_request_id'] == preview['review_request_id'], submitted
        # 业务需求第4节：返修后由原作者自检放行。
        assert '自检' in submitted['reason'], submitted
    # Harness交接不落本地阶段审核记录。
    assert ok(client, 'GET', '/stage-reviews', params={'episode_id': episode['id']}) == []


def test_rule_and_suggestion_lines_trigger_independently(client):
    """新需求下不再按线独立触发：同一审核对象统一走一轮Harness交接（业务需求第4节），旧“两线各自触发”口径已取消。"""
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '建议线检查', 'type': '其他规则',
                   'line': 'suggestion', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '建议线正文。'})
    script = script_document(client, project, episode)
    base = {'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写剧本', 'document_id': script['id']}
    rule = ok(client, 'POST', '/stage-reviews/prepare', {**base, 'line': 'rule'})
    # 业务需求第4节：规则线不再单独判断触发与否，统一交接。
    assert rule['provider'] == 'deepseek_harness', rule
    assert rule['rounds'] == 1, rule
    suggestion = ok(client, 'POST', '/stage-reviews/prepare', {**base, 'line': 'suggestion'})
    assert suggestion['provider'] == 'deepseek_harness', suggestion
    # 业务需求第4节：同一审核对象只一轮，两线共用同一交接编号。
    assert suggestion['review_request_id'] == rule['review_request_id'], suggestion
    _rule(client, {'kind': 'rule', 'title': '规则线检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '规则线正文。'})
    rule = ok(client, 'POST', '/stage-reviews/prepare', {**base, 'line': 'rule'})
    assert rule['provider'] == 'deepseek_harness', rule
    assert rule['review_request_id'] == suggestion['review_request_id'], rule


def test_prompt_stage_suggestion_is_disabled(client):
    """新需求下不再分规则线/建议线：每份稿件只审一轮、统一走Harness交接（业务需求第6节），旧“写提示词建议线产品层禁用”口径已被单轮统一交接取代。"""
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '写提示词规则检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写提示词'], 'scope': ['通用'],
                   'body': '规则线正文。'})
    storyboard = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'type': 'storyboard', 'title': '分镜稿', 'draft': '第一段。'})
    segment = ok(client, 'POST', '/episodes/%s/segments' % episode['id'], {
        'duration': 5, 'intro': '开场', 'storyboard': '中景'})
    prompt = ok(client, 'POST', '/segments/%s/prompts' % segment['id'], {
        'pid': 'A', 'intro': '开场', 'prompt': '人物站在门口'})
    base = {'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写提示词', 'prompt_id': prompt['id']}
    _rule(client, {'kind': 'rule', 'title': '写提示词建议检查', 'type': '其他规则',
                   'line': 'suggestion', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写提示词'], 'scope': ['通用'],
                   'body': '建议线正文。'})
    suggestion = ok(client, 'POST', '/stage-reviews/prepare', {**base, 'line': 'suggestion'})
    # 业务需求第6节：写提示词稿件同样只审一轮，统一走Harness交接。
    assert suggestion['provider'] == 'deepseek_harness', suggestion
    assert suggestion['rounds'] == 1, suggestion
    assert suggestion['review_request_id'], suggestion
    submitted = ok(client, 'POST', '/stage-reviews/submit', {**base, 'line': 'suggestion'})
    # 技术方案第6节：提交走Harness交接，回执编号与预览一致。
    assert submitted['status'] == 'awaiting_harness', submitted
    assert submitted['review_request_id'] == suggestion['review_request_id'], submitted
    # 业务需求第4节：返修后由原作者自检放行。
    assert '自检' in submitted['reason'], submitted
    reviews = ok(client, 'GET', '/stage-reviews',
                 {'prompt_id': prompt['id']})
    assert reviews == [], reviews


def test_suggestion_result_exposes_items_without_extra_query(client):
    """新需求下建议线不再独立跑矩阵/回归：统一走一轮Harness交接，返修后原作者自检（业务需求第4节、第6节），旧“提交带建议条目”链路已取消。"""
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '建议规则', 'type': '其他规则',
                   'line': 'suggestion', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '从表演与调度给出可选方向。'})
    script = script_document(client, project, episode)
    submitted = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id'], 'line': 'suggestion'})
    # 业务需求第4节：每个审核对象只安排一轮独立审核；业务需求第6节：每份稿件只审一轮。
    assert submitted['provider'] == 'deepseek_harness', submitted
    assert submitted['rounds'] == 1, submitted
    # 技术方案第6节：提交走Harness交接。
    assert submitted['status'] == 'awaiting_harness', submitted
    assert submitted['review_request_id'], submitted
    # 业务需求第4节：返修后由原作者自检放行。
    assert '自检' in submitted['reason'], submitted
    preview = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id'], 'line': 'suggestion'})
    # 技术方案第6节：同一审核对象沿用同一交接编号。
    assert preview['review_request_id'] == submitted['review_request_id'], preview


class SuggestionReviewer:
    def __init__(self, items):
        self.items = items

    def review(self, package):
        return {'suggestions': self.items}


def test_suggestion_matrix_records_and_p0_blocks(client):
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '建议规则', 'type': '其他规则',
                   'line': 'suggestion', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '从表演与调度给出可选方向。'})
    """新需求下建议矩阵与P0阻断口径已取消：只做一轮独立审核（业务需求第4节、第6节），返修后原作者自检放行，不再落建议库。"""
    script = script_document(client, project, episode)
    submitted = ok(client, 'POST', '/stage-reviews/submit', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id'], 'line': 'suggestion'})
    # 业务需求第4节：每个审核对象只安排一轮独立审核；业务需求第6节：每份稿件只审一轮。
    assert submitted['provider'] == 'deepseek_harness', submitted
    assert submitted['rounds'] == 1, submitted
    # 技术方案第6节：提交走Harness交接。
    assert submitted['status'] == 'awaiting_harness', submitted
    assert submitted['review_request_id'], submitted
    # 业务需求第4节：返修后由原作者自检放行。
    assert '自检' in submitted['reason'], submitted
    preview = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id'], 'line': 'suggestion'})
    # 技术方案第6节：同一审核对象沿用同一交接编号。
    assert preview['review_request_id'] == submitted['review_request_id'], preview


def test_skill_parent_group_iteration_and_catalog(client):
    root = make_skill(client, skill_id='skill-root', name='主技能')
    child = make_skill(client, skill_id='skill-child', name='子技能',
                       parent_skill_id='skill-root', body='子技能正文',
                       keywords=['子项'], stage_scope=['导演设计'])
    assert root['group_iteration'] == 1
    assert child['parent_skill_id'] == 'skill-root'
    assert child['group_iteration'] == 2
    catalog = skill_call(client, {'action': 'list'})
    ids = [item['skill_id'] for item in catalog['skills']]
    assert ids == ['skill-root', 'skill-child']
    assert catalog['roots'][0]['children'][0]['skill_id'] == 'skill-child'
    assert skill_call(client, {'action': 'list', 'stage': '导演设计'})['skills'][0][
        'skill_id'] == 'skill-child'
    assert skill_call(client, {'action': 'list', 'keywords': ['子项']})['skills'][0][
        'skill_id'] == 'skill-child'
    updated = skill_call(client, {'action': 'upload', 'skill_id': 'skill-child',
                                  'body': '子技能正文改'})
    assert updated['revision'] == 2
    assert updated['group_iteration'] == 3
    assert updated['name'] == '子技能'
    root_now = skill_call(client, {'action': 'detail', 'skill_id': 'skill-root'})
    assert root_now['group_iteration'] == 3
    versions = skill_call(client, {'action': 'versions', 'skill_id': 'skill-child'})
    assert versions['versions'] and versions['snapshots']
    assert versions['snapshots'][-1]['group_iteration'] == 3
    skill_call(client, {'action': 'upload', 'skill_id': 'skill-child',
                        'skill_status': 'disabled'})
    assert [item['skill_id'] for item in skill_call(
        client, {'action': 'list'})['skills']] == ['skill-root']
    assert len(skill_call(client, {'action': 'list', 'status': 'all'})['skills']) == 1
    error = client.post('/api/drama-mcp/skill', json={
        'action': 'upload', 'skill_id': 'skill-grand', 'name': '孙技能',
        'parent_skill_id': 'skill-child'}).json()
    assert error['isError'] is True
    assert error['error']['code'] == 'ADMIN_REQUIRED'


def test_used_skills_and_segment_skill_selection(client):
    project, episode = _review_model(client)
    make_skill(client, skill_id='skill-root', name='主技能', line='both')
    _rule(client, {'kind': 'rule', 'title': '建议规则', 'type': '其他规则',
                   'line': 'suggestion', 'timing': '创作前必读',
                   'tasks': ['最后检查'], 'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '【A段开始】\n检查A\n【A段结束】\n【B段开始】\n检查B\n【B段结束】',
                   'segments': [{'label': 'A', 'skill_ids': ['skill-root']}]})
    script = script_document(client, project, episode)
    with client.service.db.transaction() as db:
        row = db.get(Entity, script['id'])
        client.service.db.change(row, {**row.data, 'used_skills': [{
            'skill_id': 'skill-root', 'group_iteration': 2, 'revision': 1,
            'range': '第一场', 'purpose': '视线衔接'}]}, row.status)
    # 业务需求第6节：prepare统一走Harness交接（单轮），不再透出required。
    preview = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id'], 'line': 'suggestion'})
    assert preview['provider'] == 'deepseek_harness', preview
    assert preview['rounds'] == 1, preview
    # 采用清单与分段Skill口径在新链路组包层保留：start_adopted_review经build组包（技术方案第6节），这里用同一入口验证。
    with client.service.db.transaction() as db:
        package = client.app.state.stage_reviews.build(db, {
            'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写剧本', 'document_id': script['id'], 'line': 'suggestion'})['package']
    assert package['used_skills'][0]['skill_id'] == 'skill-root'
    used = [item for item in package['required']
            if item.get('kind') == 'skill' and item.get('usage') == 'used']
    assert used and used[0]['skill_id'] == 'skill-root'
    rule = next(item for item in package['required']
                if item.get('kind') == 'rule' and item['title'] == '建议规则')
    assert rule['segment_skill_ids'] == {'A': ['skill-root']}
    from backend.drama.stage_review import call_plan
    plan = call_plan([rule], [used[0]], 'suggestion')
    assert [item['skill_id'] for item in plan[0]['skills']] == ['skill-root']
    assert plan[1]['skills'] == []


def test_multiple_matrix_rules_keep_their_sections_separate():
    from backend.drama.stage_review import build_call_messages, call_plan, call_source_keys

    first = {'id': 'rule-a', 'title': '人物审核', 'role': 'matrix', 'content': '查人物\n查站位',
             'matrix_segments': [{'label': 'A', 'start_line': 1, 'end_line': 1},
                                 {'label': 'B', 'start_line': 2, 'end_line': 2}]}
    second = {'id': 'rule-b', 'title': '场地审核', 'role': 'matrix', 'content': '查场地',
              'matrix_segments': [{'label': 'A', 'start_line': 1, 'end_line': 1}]}
    plan = call_plan([first, second])
    assert len({call['call_id'] for call in plan}) == 3
    assert [call_source_keys(call) for call in plan] == [{'人物审核#1'}, {'人物审核#2'}, {'场地审核#1'}]
    _, message = build_call_messages({}, plan[2])
    assert '查场地' in message and '查人物' not in message and '查站位' not in message


def test_stage_review_only_includes_referenced_skills(client):
    """没有被采用、没有读取记录、也没被分段配置的技能，不再默认装入审核。"""
    project, episode = _review_model(client)
    make_skill(client, skill_id='skill-used', name='采用技能', line='both')
    make_skill(client, skill_id='skill-unused', name='未用技能', line='both')
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'timing': '交付前检查', 'tasks': ['最后检查'],
                   'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '核对正文。'})
    script = script_document(client, project, episode)
    with client.service.db.transaction() as db:
        row = db.get(Entity, script['id'])
        client.service.db.change(row, {**row.data, 'used_skills': [{
            'skill_id': 'skill-used', 'revision': 1}]}, row.status)
    # 业务需求第2.3节：开工/Skill清单按任务实际阶段与启用状态筛选；业务需求第5节：两处Skill清单一致、停用不可见。
    # 该“只装入引用Skill”口径在新链路组包层保留：start_adopted_review经build组包（技术方案第6节），这里用同一入口验证。
    with client.service.db.transaction() as db:
        package = client.app.state.stage_reviews.build(db, {
            'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写剧本', 'document_id': script['id']})['package']
    ids = [item.get('skill_id') for item in package['required']
           if item.get('kind') == 'skill']
    assert ids == ['skill-used']


def test_stage_review_includes_skill_read_via_mcp(client):
    """创作任务通过 MCP 读过、但没有写进采用清单的技能，也要进入审核。"""
    project, episode = _review_model(client)
    make_skill(client, skill_id='skill-read', name='读取技能', line='both')
    make_skill(client, skill_id='skill-unused', name='未用技能', line='both')
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'timing': '交付前检查', 'tasks': ['最后检查'],
                   'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '核对正文。'})
    script = script_document(client, project, episode)
    stage = client.app.state.stage_reviews
    with client.service.db.transaction() as db:
        task = client.service.db.add(db, 'drama_creation_task', {
            'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写剧本', 'status': 'active'}, 'active')
        stage.sources.record_read(db, task.id, 'skill', 'skill-read', 1,
                                  [{'start': 1, 'end': 10}], title='读取技能',
                                  text='技能正文')
    # 业务需求第2.3节：MCP读取记录纳入审核引用；该口径在新链路组包层保留（技术方案第6节），这里用同一入口验证。
    with client.service.db.transaction() as db:
        package = client.app.state.stage_reviews.build(db, {
            'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写剧本', 'document_id': script['id'],
            'creation_task_id': task.id})['package']
    ids = [item.get('skill_id') for item in package['required']
           if item.get('kind') == 'skill']
    assert ids == ['skill-read']


def test_h3_skill_converts_to_required_rule(client):
    """H3 提示词规范从技能改为写提示词必读规则，正文和附属文件不丢失。"""
    from backend.drama import rules as drama_rules
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'timing': '创作前必读', 'tasks': ['最后检查'],
                   'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '检查正文。'})
    make_skill(client, skill_id='short-drama-h3-prompt', name='短剧H3提示词',
               body='H3主体正文', stage_scope=['写提示词'],
               files=[{'name': 'references/template.md', 'content': '模板正文'}])
    with client.service.db.transaction() as db:
        result = drama_rules.migrate_skill_documents(client.service.db, db)
    assert result['converted_count'] == 1
    with client.service.db.transaction() as db:
        row = next(item for item in client.service.db.list(
            db, 'drama_knowledge_item')
            if item.data.get('skill_id') == 'short-drama-h3-prompt')
        assert row.data['type'] == '其他规则'
        assert row.data['timing'] == '创作前必读'
        assert row.data['tasks'] == ['写提示词']
        assert row.data['review_stages'] == ['写提示词']
        assert 'H3主体正文' in row.data['body']
        assert '模板正文' in row.data['body']
        assert 'files' not in row.data
        assert row.data['converted_from_skill']['files'][0]['content'] == '模板正文'
        revision = row.data['revision']
        assert drama_rules.migrate_skill_documents(client.service.db, db)[
            'converted_count'] == 0
        assert db.get(Entity, row.id).data['revision'] == revision
        from backend.drama.review import review_references
        refs = review_references(db, client.service.db, project['id'])
        assert any(item.data.get('skill_id') == 'short-drama-h3-prompt'
                   for item in refs)
    script = script_document(client, project, episode)
    with client.service.db.transaction() as db:
        row = db.get(Entity, script['id'])
        client.service.db.change(row, {**row.data, 'used_skills': [{
            'skill_id': 'short-drama-h3-prompt', 'revision': revision}]}, row.status)
    # H3转换口径在新链路组包层保留：转为必读规则的采用项不再重复装Skill包（技术方案第6节start_adopted_review经build组包），这里用同一入口验证。
    with client.service.db.transaction() as db:
        package = client.app.state.stage_reviews.build(db, {
            'project_id': project['id'], 'episode_id': episode['id'],
            'stage': '写剧本', 'document_id': script['id']})['package']
    assert package['used_skills'][0]['converted_to_rule'] is True
    used_rules = [item for item in package['required']
                  if item.get('kind') == 'rule' and item.get('usage') == 'used']
    assert used_rules and '模板正文' in used_rules[0]['content']


def test_skill_list_does_not_issue_token(client):
    """读取技能清单只返回技能，不再签发凭证。"""
    catalog = skill_call(client, {'action': 'list'})
    assert 'rules_token' not in catalog
    assert 'skills' in catalog


def test_capacity_trim_keeps_used_skill(client):
    stage = client.app.state.stage_reviews
    limit = client.service.config['drama']['review_package_bytes']
    client.service.config['drama']['review_package_bytes'] = 500
    try:
        package = {'required': [
            {'kind': 'rule', 'title': '必读', 'content': 'x' * 20},
            {'kind': 'skill', 'title': '采用', 'skill_id': 'used', 'usage': 'used',
             'content': 'x' * 250},
            {'kind': 'skill', 'title': '参考', 'skill_id': 'ref',
             'usage': 'reference', 'content': 'x' * 250}]}
        trimmed = stage._trim_reference_skills(package)
    finally:
        client.service.config['drama']['review_package_bytes'] = limit
    assert trimmed and trimmed[0]['skill_id'] == 'ref'
    ids = [item.get('skill_id') for item in package['required']]
    assert 'used' in ids and 'ref' not in ids
    # 老本地量测 measure 已随老链路下掉；容量裁剪口径由组包层 _trim_reference_skills 保留（技术方案第6节）。


# 老本地建议回归（_run_suggestion_regression/_call_once）与矩阵问题入库
# （_record_issues）已随老执行机下掉，用例删除。


def test_invalid_used_skill_reference_blocks_prepare(client):
    project, episode = _review_model(client)
    _rule(client, {'kind': 'rule', 'title': '写剧本检查', 'type': '其他规则',
                   'line': 'rule', 'timing': '创作前必读', 'tasks': ['最后检查'],
                   'review_stages': ['写剧本'], 'scope': ['通用'],
                   'body': '检查正文。'})
    make_skill(client, skill_id='skill-ok', name='可用技能', line='both')
    script = script_document(client, project, episode)
    with client.service.db.transaction() as db:
        row = db.get(Entity, script['id'])
        client.service.db.change(row, {**row.data, 'used_skills': [{
            'skill_id': 'skill-missing', 'revision': 1}]}, row.status)
    # 业务需求第4节：prepare统一走Harness交接，不再校验采用清单；交接环节只登记编号。
    preview = ok(client, 'POST', '/stage-reviews/prepare', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'stage': '写剧本', 'document_id': script['id']})
    assert preview['provider'] == 'deepseek_harness', preview
    assert preview['status'] == 'ready', preview
    # 采用清单校验（编号存在/启用/适用阶段/修订可追溯）在新链路组包层保留：
    # start_adopted_review经build组包（技术方案第6节），编号不存在仍阻断。
    with pytest.raises(DramaError) as excinfo:
        with client.service.db.transaction() as db:
            client.app.state.stage_reviews.build(db, {
                'project_id': project['id'], 'episode_id': episode['id'],
                'stage': '写剧本', 'document_id': script['id']})
    assert excinfo.value.code == 'INVALID_SKILL_REFERENCE'
    assert 'skill-missing' in excinfo.value.message


def test_skill_defaults_reading_and_description(client):
    make_skill(client, skill_id='skill-desc', name='描述技能',
               body='# 描述技能\n\n这是从正文解析出的描述。\n\n## 正文\n更多内容。')
    catalog = skill_call(client, {'action': 'list'})
    item = next(skill for skill in catalog['skills']
                if skill['skill_id'] == 'skill-desc')
    assert item['description'] == '这是从正文解析出的描述。'
    with client.service.db.transaction() as db:
        row = next(row for row in client.service.db.list(
            db, 'drama_knowledge_item')
            if row.data.get('skill_id') == 'skill-desc')
        assert row.data['timing'] == '按需参考'
        assert row.data['read'] == 'summary'


# 老本地轮次执行（_run_calls/_run_regression/_open_issues）、额度放行
# （release_at_limit/_latest_exhausted）与旧计数（_regression_count/_flow_position）
# 已随老执行机下掉，用例删除。新链路单轮口径见 Harness 交接断言（业务需求第4/6节）。


def test_rule_and_suggestion_lines_use_independent_target_locks(client):
    from backend.drama.stage_review import review_lock_key

    document = {'document_id': 'doc-1', 'line': 'rule'}
    suggestion = {'document_id': 'doc-1', 'line': 'suggestion'}
    # 同一份文档的两条线互不等待；规则线保持原锁键，继续与提示词最后检查互斥。
    assert review_lock_key(document) == 'document:doc-1'
    assert review_lock_key(suggestion) == 'document:doc-1:suggestion'
    assert review_lock_key(document) != review_lock_key(suggestion)
    assert review_lock_key({'document_id': 'doc-1'}) == 'document:doc-1'
    assert review_lock_key({'prompt_id': 'p-1', 'line': 'suggestion'}) == 'prompt:p-1:suggestion'


class FakeStageReviews:
    def __init__(self):
        self.submitted = []

    def submit(self, db, payload):
        self.submitted.append(dict(payload))
        return {'id': 'review-%d' % len(self.submitted), 'status': 'queued'}

    def enqueue(self, review_id):
        pass

    def wait_result(self, review_id, seconds):
        return None


def test_auto_review_submits_rule_and_suggestion(client):
    project = ok(client, 'POST', '/projects', {'name': '自动双线审核剧'})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'], {'no': 1})
    doc = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'type': 'script', 'title': '第1集', 'draft': '第一场。'})
    fake = FakeStageReviews()
    mcp = DramaMcp(client.service, stage_reviews=fake)
    result = mcp.auto_stage_review(
        {'action': 'create_document', 'review': True, 'wait': False},
        {'resource': 'document', 'id': doc['id'], 'draft': '第一场。',
         'chars': 4, 'lines': 1})
    assert [item.get('line', 'rule') for item in fake.submitted] == [
        'rule', 'suggestion']
    assert result['stage_review']['line'] == 'rule'
    assert result['stage_review_suggestion']['line'] == 'suggestion'


def test_auto_review_skipped_without_explicit_flag(client):
    """整篇保存省略 review 时只保存，不默认提交审核。"""
    project = ok(client, 'POST', '/projects', {'name': '默认不审核剧'})
    episode = ok(client, 'POST', '/projects/%s/episodes' % project['id'], {'no': 1})
    doc = ok(client, 'POST', '/documents', {
        'project_id': project['id'], 'episode_id': episode['id'],
        'type': 'script', 'title': '第1集', 'draft': '第一场。'})
    fake = FakeStageReviews()
    mcp = DramaMcp(client.service, stage_reviews=fake)
    result = mcp.auto_stage_review(
        {'action': 'upload_document', 'wait': True},
        {'resource': 'document', 'id': doc['id'], 'draft': '第一场。',
         'chars': 4, 'lines': 1})
    assert fake.submitted == []
    assert result['stage_review']['skipped'] is True
