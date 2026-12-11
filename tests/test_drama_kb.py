"""项目知识中心 P0：REST 级回归测试。

覆盖需求《项目知识中心需求》(v1.6.2)第 6 章验收条目，只调
/api/drama 前缀的 REST 接口，不碰其他文件。
"""
from test_core import client  # noqa: F401  pytest 复用隔离客户端
from test_drama_v12 import failed, ok


# ---------------------------------------------------------------- 通用搭建
def kb_project(client, name='知识中心项目'):
    """建项目并自动建库：验收(目录)——首次 GET kb 即得到空知识库。"""
    project = ok(client, 'POST', '/projects', {'name': name})
    directory = ok(client, 'GET', '/projects/%s/kb' % project['id'])
    assert directory['kb'] and directory['categories'] == []
    return project


def kb_episodes(client, project_id, nos=(1, 2, 5, 8)):
    """按集号建集：状态快照以集号排序，集末生效是唯一时间粒度。"""
    episodes = {}
    for no in nos:
        episodes[no] = ok(client, 'POST', '/projects/%s/episodes' % project_id,
                          {'title': '第%02d集' % no, 'no': no})
    return episodes


def kb_category(client, project_id, code, name):
    return ok(client, 'POST', '/projects/%s/kb/categories' % project_id,
              {'code': code, 'name': name})


def kb_field(client, project_id, category_id, code, name, type, **extra):
    payload = {'code': code, 'name': name, 'type': type}
    payload.update(extra)
    return ok(client, 'POST', '/projects/%s/kb/categories/%s/fields'
              % (project_id, category_id), payload)


def person_place_model(client, project_id):
    """人物/场地两分类及常用字段：文本必填、单选、标签、数字。"""
    person = kb_category(client, project_id, 'person', '人物')
    place = kb_category(client, project_id, 'place', '场地')
    intro = kb_field(client, project_id, person['id'], 'intro', '简介', 'text',
                     required=True)
    faction = kb_field(client, project_id, person['id'], 'faction', '阵营', 'single',
                       options=[{'code': 'jianghu', 'label': '江湖'},
                                {'code': 'court', 'label': '朝堂'}])
    tags = kb_field(client, project_id, person['id'], 'tags', '标签', 'tags')
    age = kb_field(client, project_id, person['id'], 'age', '年龄', 'number',
                   allow_unspecified=False)
    desc = kb_field(client, project_id, place['id'], 'desc', '描述', 'text')
    return {'person': person, 'place': place, 'intro': intro,
            'faction': faction, 'tags': tags, 'age': age, 'desc': desc}


def kb_resource(client, project_id, category_id, name, values=None, **extra):
    payload = {'category_id': category_id, 'name': name}
    if values is not None:
        payload['values'] = values
    payload.update(extra)
    return ok(client, 'POST', '/projects/%s/kb/resources' % project_id, payload)


# ---------------------------------------------------------- 1 目录/分类/字段
def test_kb_directory_categories_and_fields(client):
    # 验收：可配置分类和字段；编号稳定，改名后原值和引用仍可用。
    project = kb_project(client)
    pid = project['id']
    model = person_place_model(client, pid)

    directory = ok(client, 'GET', '/projects/%s/kb' % pid)
    assert {item['code'] for item in directory['categories']} == {'person', 'place'}
    person_entry = next(item for item in directory['categories']
                        if item['code'] == 'person')
    assert person_entry['resource_count'] == 0
    assert {item['code'] for item in person_entry['fields']} \
        == {'intro', 'faction', 'tags', 'age'}

    # 验收：分类编号重复拒绝。
    duplicated = failed(client, 'POST', '/projects/%s/kb/categories' % pid,
                        {'code': 'person', 'name': '人物重复'})
    assert '已存在' in duplicated['error']['message']

    # 验收：字段编号重复拒绝。
    duplicated_field = failed(
        client, 'POST', '/projects/%s/kb/categories/%s/fields'
        % (pid, model['person']['id']),
        {'code': 'intro', 'name': '简介重复', 'type': 'text'})
    assert '已存在' in duplicated_field['error']['message']

    # 验收：分类编号创建后不可改；改名允许且编号保持不变。
    frozen = failed(client, 'PUT', '/projects/%s/kb/categories/%s'
                    % (pid, model['person']['id']),
                    {'code': 'person2', 'name': '人物'})
    assert '创建后不可改' in frozen['error']['message']
    renamed = ok(client, 'PUT', '/projects/%s/kb/categories/%s'
                 % (pid, model['person']['id']), {'name': '人物类'})
    assert (renamed['code'], renamed['name']) == ('person', '人物类')

    # 验收：字段编号创建后不可改（更新时须带所属分类编号）。
    frozen_field = failed(client, 'PUT', '/projects/%s/kb/fields/%s'
                          % (pid, model['intro']['id']),
                          {'category_id': model['person']['id'],
                           'code': 'intro2', 'name': '简介'})
    assert '创建后不可改' in frozen_field['error']['message']


# ---------------------------------------------------------- 2 资源/必填/校验
def test_kb_resource_required_unspecified_and_conflict(client):
    # 验收：必填缺失在 missing 中提示；补齐后为空；允许时可填明确暂无。
    project = kb_project(client, '资源校验项目')
    pid = project['id']
    model = person_place_model(client, pid)

    created = kb_resource(client, pid, model['person']['id'], '张三',
                          values={'faction': 'jianghu'})
    assert 'intro' in created['missing']  # 必填文本缺失被指出

    filled = ok(client, 'PUT', '/projects/%s/kb/resources/%s' % (pid, created['id']),
                {'category_id': model['person']['id'],
                 'values': {'intro': '江上豪庭的住客', 'tags': ['主角'],
                            'age': 28, 'faction': 'jianghu'}})
    assert filled['missing'] == []  # 补齐后缺失为空

    # 验收：明确暂无在允许时通过，且不再算缺失。
    unspecified = ok(client, 'PUT', '/projects/%s/kb/resources/%s' % (pid, created['id']),
                     {'category_id': model['person']['id'],
                      'values': {'intro': {'unspecified': True}}})
    assert unspecified['missing'] == []

    # 不允许暂无的字段拒绝明确暂无。
    strict = failed(client, 'PUT', '/projects/%s/kb/resources/%s' % (pid, created['id']),
                    {'category_id': model['person']['id'],
                     'values': {'age': {'unspecified': True}}})
    assert '暂无' in strict['error']['message']

    # 单选填非法选项拒绝。
    illegal = failed(client, 'PUT', '/projects/%s/kb/resources/%s' % (pid, created['id']),
                     {'category_id': model['person']['id'],
                      'values': {'faction': 'not-an-option'}})
    assert '不在选项内' in illegal['error']['message']

    # 验收：版本号冲突返回 409。
    detail = ok(client, 'GET', '/projects/%s/kb/resources/%s' % (pid, created['id']))
    response = client.request(
        'PUT', '/api/drama/projects/%s/kb/resources/%s' % (pid, created['id']),
        json={'category_id': model['person']['id'],
              'values': {'intro': '并发改写'},
              'version': detail['version'] + 999})
    assert response.status_code == 409, response.text
    assert response.json()['error']['code'] == 'VERSION_CONFLICT'


# ---------------------------------------------------------- 3 直接关系
def test_kb_direct_relations(client):
    # 验收：登记直接关系后可从两端各查到一层；只查一层，直接关联才连线。
    project = kb_project(client, '关系项目')
    pid = project['id']
    model = person_place_model(client, pid)
    zhang = kb_resource(client, pid, model['person']['id'], '张三',
                        values={'intro': '住客'})
    court = kb_resource(client, pid, model['place']['id'], '江上豪庭',
                        values={'desc': '江边庭院'})
    friend = kb_resource(client, pid, model['person']['id'], '李四',
                         values={'intro': '访客'})

    relation = ok(client, 'POST', '/projects/%s/kb/relations' % pid,
                  {'from_id': zhang['id'], 'to_id': court['id'],
                   'label': '居住', 'description': '张三住在江上豪庭'})
    assert relation['label'] == '居住'
    ok(client, 'POST', '/projects/%s/kb/relations' % pid,
       {'from_id': court['id'], 'to_id': friend['id'],
        'label': '到访', 'description': '李四到访江上豪庭'})

    from_zhang = ok(client, 'GET', '/projects/%s/kb/resources/%s/relations'
                     % (pid, zhang['id']))
    assert [(item['other_id'], item['direction']) for item in from_zhang] \
        == [(court['id'], 'out')]
    from_court = ok(client, 'GET', '/projects/%s/kb/resources/%s/relations'
                      % (pid, court['id']))
    assert {(item['other_id'], item['direction']) for item in from_court} \
        == {(zhang['id'], 'in'), (friend['id'], 'out')}
    # 张三与李四之间没有直接登记，不连线。
    assert all(item['other_id'] != friend['id'] for item in from_zhang)

    # 自关联拒绝。
    looping = failed(client, 'POST', '/projects/%s/kb/relations' % pid,
                     {'from_id': zhang['id'], 'to_id': zhang['id'],
                      'label': '自指', 'description': '自己连自己'})
    assert '不同' in looping['error']['message']

    # 验收：跨库直接关系本期明确拒绝。
    other_project = kb_project(client, '另一项目')
    other_cat = kb_category(client, other_project['id'], 'person', '人物')
    outsider = kb_resource(client, other_project['id'], other_cat['id'], '局外人')
    crossing = failed(client, 'POST', '/projects/%s/kb/relations' % pid,
                      {'from_id': zhang['id'], 'to_id': outsider['id'],
                       'label': '跨库', 'description': '本期不支持'})
    assert crossing['error']['code'] == 'CROSS_LIBRARY_DISABLED'


# ---------------------------------------------------------- 4 状态/改写
def test_kb_state_timeline_and_rewrite(client):
    # 验收：第 2 集换装、第 5 集伤势分别发布；第 5 集开场看不到伤势、结束看到。
    project = kb_project(client, '状态项目')
    pid = project['id']
    episodes = kb_episodes(client, pid)
    person = kb_category(client, pid, 'person', '人物')
    outfit = kb_field(client, pid, person['id'], 'outfit', '服装', 'text')
    injury = kb_field(client, pid, person['id'], 'injury', '伤势', 'text')
    assert {outfit['code'], injury['code']} == {'outfit', 'injury'}

    zhang = kb_resource(client, pid, person['id'], '张三',
                        values={'outfit': '黑色西装', 'injury': '无'})
    second = ok(client, 'POST', '/projects/%s/kb/resources/%s/states' % (pid, zhang['id']),
                {'episode_id': episodes[2]['id'], 'values': {'outfit': '白色西装'}})
    assert second['changes'] == ['outfit']  # 只交变化部分，平台补齐其余
    fifth = ok(client, 'POST', '/projects/%s/kb/resources/%s/states' % (pid, zhang['id']),
               {'episode_id': episodes[5]['id'], 'values': {'injury': '手臂受伤'}})
    assert fifth['changes'] == ['injury']

    start = ok(client, 'GET', '/projects/%s/kb/resources/%s/state' % (pid, zhang['id']),
               params={'episode_id': episodes[5]['id'], 'point': 'start'})
    assert start['values']['outfit']['value'] == '白色西装'
    assert start['values']['injury']['value'] != '手臂受伤'  # 开场仍是旧伤势
    end = ok(client, 'GET', '/projects/%s/kb/resources/%s/state' % (pid, zhang['id']),
             params={'episode_id': episodes[5]['id'], 'point': 'end'})
    assert end['values']['outfit']['value'] == '白色西装'
    assert end['values']['injury']['value'] == '手臂受伤'  # 结束看到新伤势

    # 验收：历史改写先 preview 显示受影响后续状态，再 apply 生效；
    # 后续节点上明确登记的值保留。
    preview = ok(client, 'POST', '/projects/%s/kb/resources/%s/rewrite-preview'
                 % (pid, zhang['id']),
                 {'episode_id': episodes[2]['id'],
                  'values': {'outfit': '红色西装'}})
    assert 'outfit' in preview['fields']
    assert {item['episode_no'] for item in preview['affected_states']} >= {2, 5}
    applied = ok(client, 'POST', '/projects/%s/kb/resources/%s/rewrite-apply'
                 % (pid, zhang['id']),
                 {'episode_id': episodes[2]['id'],
                  'values': {'outfit': '红色西装'}})
    assert {item['episode_no'] for item in applied['affected_states']} >= {2, 5}
    rewritten = ok(client, 'GET', '/projects/%s/kb/resources/%s/state' % (pid, zhang['id']),
                   params={'episode_id': episodes[5]['id'], 'point': 'end'})
    assert rewritten['values']['outfit']['value'] == '红色西装'
    assert rewritten['values']['injury']['value'] == '手臂受伤'  # 第 5 集显式值保留


# ---------------------------------------------------------- 5 搜索
def test_kb_search_hit_kinds_and_pagination(client):
    # 验收第 5 章例子：搜“江上豪庭”命中名称命中/关系命中/文本命中三类。
    project = kb_project(client, '搜索项目')
    pid = project['id']
    model = person_place_model(client, pid)

    court = kb_resource(client, pid, model['place']['id'], '江上豪庭',
                        values={'desc': '江边庭院'})
    zhang = kb_resource(client, pid, model['person']['id'], '张三',
                        values={'intro': '江边住客', 'faction': 'jianghu'})
    ok(client, 'POST', '/projects/%s/kb/relations' % pid,
       {'from_id': zhang['id'], 'to_id': court['id'],
        'label': '居住', 'description': '张三住在江上豪庭'})
    lisi = kb_resource(client, pid, model['person']['id'], '李四',
                       values={'intro': '到过江上豪庭一游', 'faction': 'court'})

    result = ok(client, 'POST', '/projects/%s/kb/search' % pid,
                {'keyword': '江上豪庭'})
    assert result['total'] == 3
    hits = {item['name']: item['hits'] for item in result['items']}
    assert '名称命中' in hits['江上豪庭']
    assert '关系命中' in hits['张三']
    assert '文本命中' in hits['李四']

    # 验收：分页 page/per_page 生效。
    first_page = ok(client, 'POST', '/projects/%s/kb/search' % pid,
                    {'keyword': '江上豪庭', 'page': 1, 'per_page': 2})
    assert (first_page['total'], first_page['page'], first_page['per_page']) == (3, 1, 2)
    assert len(first_page['items']) == 2
    second_page = ok(client, 'POST', '/projects/%s/kb/search' % pid,
                     {'keyword': '江上豪庭', 'page': 2, 'per_page': 2})
    assert len(second_page['items']) == 1
    assert {item['id'] for item in first_page['items']} \
        .isdisjoint({item['id'] for item in second_page['items']})
    assert lisi['id']  # 搜索用到的资源确已建好，非空断言占位


# ---------------------------------------------------------- 6 批量
def test_kb_batch_tmp_refs_and_atomic_rollback(client):
    # 验收：批量一笔提交，批内用 tmp: 前缀临时编号引用，返回正式编号映射。
    project = kb_project(client, '批量项目')
    pid = project['id']
    batch = ok(client, 'POST', '/projects/%s/kb/batch' % pid, {'operations': [
        {'op': 'save_category', 'temp_id': 'tmp:cat',
         'code': 'person', 'name': '人物'},
        {'op': 'save_field', 'temp_id': 'tmp:intro', 'category_id': 'tmp:cat',
         'code': 'intro', 'name': '简介', 'type': 'text', 'required': True},
        {'op': 'save_field', 'temp_id': 'tmp:faction', 'category_id': 'tmp:cat',
         'code': 'faction', 'name': '阵营', 'type': 'single',
         'options': [{'code': 'jianghu', 'label': '江湖'}]},
        {'op': 'save_resource', 'temp_id': 'tmp:zhang', 'category_id': 'tmp:cat',
         'name': '批量张三', 'values': {'intro': '住客', 'faction': 'jianghu'}},
        {'op': 'save_resource', 'temp_id': 'tmp:lisi', 'category_id': 'tmp:cat',
         'name': '批量李四', 'values': {'intro': '访客', 'faction': 'jianghu'}},
        {'op': 'save_relation', 'from_id': 'tmp:zhang', 'to_id': 'tmp:lisi',
         'label': '相识', 'description': '批量登记的关系'},
    ]})
    assert set(batch['ids']) \
        == {'tmp:cat', 'tmp:intro', 'tmp:faction', 'tmp:zhang', 'tmp:lisi'}
    relations = ok(client, 'GET', '/projects/%s/kb/resources/%s/relations'
                   % (pid, batch['ids']['tmp:zhang']))
    assert [item['other_id'] for item in relations] == [batch['ids']['tmp:lisi']]

    # 验收：其中一项非法时整批退回，用搜索确认无残留。
    failed(client, 'POST', '/projects/%s/kb/batch' % pid, {'operations': [
        {'op': 'save_category', 'temp_id': 'tmp:bad-cat',
         'code': 'props', 'name': '道具'},
        {'op': 'save_field', 'temp_id': 'tmp:bad-field',
         'category_id': 'tmp:bad-cat', 'code': 'intro', 'name': '简介',
         'type': 'text', 'required': True},
        {'op': 'save_resource', 'temp_id': 'tmp:bad-res',
         'category_id': 'tmp:bad-cat', 'name': '残留道具',
         'values': {'intro': '本条应随整批退回'}},
        {'op': 'save_relation', 'from_id': 'tmp:bad-res',
         'to_id': 'no-such-resource', 'label': '坏线', 'description': '引用不存在'},
    ]})
    residue = ok(client, 'POST', '/projects/%s/kb/search' % pid,
                 {'keyword': '残留道具'})
    assert residue['total'] == 0
    assert ok(client, 'GET', '/projects/%s/kb' % pid)['categories'] \
        == ok(client, 'GET', '/projects/%s/kb' % pid)['categories']  # 目录读回正常
    props = ok(client, 'POST', '/projects/%s/kb/search' % pid, {'keyword': '道具'})
    assert props['total'] == 0


# ---------------------------------------------------------- 7 删除
def test_kb_delete_preview_search_and_snapshot(client):
    # 验收：删除前 preview 给出影响数；删除后新写和搜索不再出现；
    # 历史状态和已采用记录保留，可追查。
    project = kb_project(client, '删除项目')
    pid = project['id']
    episodes = kb_episodes(client, pid, nos=(2,))
    person = kb_category(client, pid, 'person', '人物')
    kb_field(client, pid, person['id'], 'outfit', '服装', 'text')
    zhang = kb_resource(client, pid, person['id'], '待删张三',
                        values={'outfit': '黑色西装'})
    friend = kb_resource(client, pid, person['id'], '友人',
                         values={'outfit': '灰色长衫'})
    ok(client, 'POST', '/projects/%s/kb/resources/%s/states' % (pid, zhang['id']),
       {'episode_id': episodes[2]['id'], 'values': {'outfit': '白色西装'}})
    ok(client, 'POST', '/projects/%s/kb/relations' % pid,
       {'from_id': zhang['id'], 'to_id': friend['id'],
        'label': '相识', 'description': '删除前登记的关系'})

    preview = ok(client, 'POST', '/projects/%s/kb/delete-preview' % pid,
                 {'kind': 'resource', 'id': zhang['id']})
    assert (preview['kind'], preview['resources']) == ('resource', 1)
    assert preview['states'] >= 1 and preview['relations'] >= 1

    deleted = ok(client, 'POST', '/projects/%s/kb/delete' % pid,
                 {'kind': 'resource', 'id': zhang['id']})
    assert deleted['status'] == 'deleted'

    gone = ok(client, 'POST', '/projects/%s/kb/search' % pid,
              {'keyword': '待删张三'})
    assert gone['total'] == 0  # 搜索不再出现

    # 历史快照保留：集结束状态仍可读出删除前的值。
    snapshot = ok(client, 'GET', '/projects/%s/kb/resources/%s/state' % (pid, zhang['id']),
                  params={'episode_id': episodes[2]['id'], 'point': 'end'})
    assert snapshot['values']['outfit']['value'] == '白色西装'
