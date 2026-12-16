"""跨集档案复用与物理世界发布校验：只读差异预览、显式采用、合并去残留与错项。

全部用内存隔离库与构造数据，不连生产库、不操作真实轮次、不触发后续生产。
"""
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, Database, Entity
from backend.drama import pipeline_world
from backend.drama.service import DramaService

RUN_KIND = 'drama_pipeline_run'
OUTPUTS = ('资产记录', '本集变化与待确认项')


def make_env():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    drama = DramaService(SimpleNamespace(db=database, config={}))
    return engine, database, drama


def seed(database, drama):
    """项目 + 三集 + 第二集采用剧本与导演稿；档案在开工之后才新增，还原现场。"""
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '测试短剧', 'format': '横屏'}, id='project')
        database.add(db, 'drama_episode', {'no': 1}, id='ep1', parent='project')
        database.add(db, 'drama_episode', {'no': 2}, id='ep2', parent='project')
        database.add(db, 'drama_episode', {'no': 3}, id='ep3', parent='project')
        database.add(db, 'drama_document', {'type': 'script', 'episode_id': 'ep2', 'project_id': 'project',
                                            'title': '第02集剧本', 'draft': '第二集剧本正文。', 'revision': 2},
                     id='script2', parent='ep2')
        database.add(db, 'drama_document', {'type': 'director_design', 'episode_id': 'ep2',
                                            'project_id': 'project', 'title': '第02集导演稿',
                                            'draft': '场01 夕阳山下。', 'revision': 2},
                     id='director2', parent='ep2')
        database.add(db, RUN_KIND, {'request': {'project_id': 'project', 'episode_id': 'ep2'}}, 'running',
                     parent='project', id='run2')


def add_profile(database, drama, name, kind, description, *, episode_id=None, state=None, aliases=None):
    with database.transaction() as db:
        profile = drama.save_asset_profile(db, 'project', {
            'name': name, 'type': kind, 'description': description, **({'aliases': aliases} if aliases else {})})
        if state is not None:
            drama.save_asset_state(db, 'project', {'profile_id': profile['id'], 'description': state,
                                                   **({'episode_id': episode_id} if episode_id else {})})
        return profile['id']


def snapshot_of(drama, database, episode_id='ep2'):
    with database.transaction() as db:
        project, episode = db.get(Entity, 'project'), db.get(Entity, episode_id)
        return pipeline_world.world_assets(drama, db, project, episode)


def run_data(world=None, **extra):
    data = {'request': {'project_id': 'project', 'episode_id': 'ep2', 'revision': 1},
            'adopted': {'document_id': 'director2', 'revision': 2},
            'adopted_script': {'document_id': 'script2', 'revision': 2},
            'world': list(world or []), 'prior_check': None, 'prior_adoption': None,
            'agents': {'world': 'author-1'},
            'world_draft': {'资产记录': {'assets': [], 'relations': []},
                            '本集变化与待确认项': {'scenes': [{'scene': '场01', 'handoff': '按采用导演稿'}],
                                            'pending': []}}}
    data.update(extra)
    return data


def cand(assets, relations=None):
    records = {'assets': assets, 'relations': relations or []}
    handoff = {'scenes': [{'scene': '场01', 'handoff': '按采用导演稿场01核对'}], 'pending': []}
    return {'candidate': {OUTPUTS[0]: records, OUTPUTS[1]: handoff}, 'records': records,
            'checks': checks_full()}


def checks_full():
    return {key: {'result': 'passed', 'evidence': '对照采用导演稿与场01'}
            for key in DramaService.PHYSICAL_CHECKS}


def publish(drama, database, data, final):
    """在隔离库事务里走正式写回，异常由调用方断言。"""
    with database.transaction() as db:
        return pipeline_world.publish_world(drama, db, db.get(Entity, 'run2'), data, final)


def entity_versions(database):
    """记录所有实体的编号、版本与状态，用于证明校验没有写库。"""
    with database.transaction() as db:
        return [(row.id, row.kind, row.version, row.status, json.dumps(row.data, ensure_ascii=False,
                                                                       sort_keys=True))
                for row in db.scalars(select(Entity).order_by(Entity.id))]


def test_snapshot_missing_returns_every_same_name_candidate_in_one_preview():
    engine, database, drama = make_env()
    try:
        seed(database, drama)
        sunset = add_profile(database, drama, '夕阳山', '场地', '夕阳下的山坡')
        weiqing = add_profile(database, drama, '未晴', '人物', '短发少女')
        xiahai = add_profile(database, drama, '夏海', '人物', '沉默少年')
        reported = run_data(world=[])  # 开工时资产清单为空
        final = cand([{'name': '夕阳山', 'type': '场地', 'description': '夕阳山坡', 'initial_state': '午后'},
                      {'name': '未晴', 'type': '人物', 'description': '少女', 'initial_state': '刚出场'},
                      {'name': '夏海', 'type': '人物', 'description': '少年', 'initial_state': '站在海边'}])
        preview = pipeline_world.world_asset_reuse_preview(drama, database.factory(), None, reported, final)
        report = pipeline_world.world_release_validate(drama, database.factory(), None, reported, final)
        assert preview['valid'] is False and report['valid'] is False
        # 开工清单为空是已知状态，不再当成缺快照；同名候选仍逐项拦截并要求显式采用。
        assert report['diff']['missing_snapshot'] is False
        assert report['diff']['snapshot_state'] == 'empty'
        assert report['diff']['snapshot_empty'] is True
        assert report['diff']['snapshot_raw'] == []
        codes = [item['code'] for item in report['errors']]
        assert codes.count('WORLD_ASSET_CONFLICT') == 3
        assert 'WORLD_SNAPSHOT_MISSING' not in codes
        conflicts = [item for item in report['diff']['conflicts']
                     if item['code'] == 'WORLD_ASSET_CONFLICT']
        assert {item['name'] for item in conflicts} == {'夕阳山', '未晴', '夏海'}
        assert {item['profile_id'] for item in conflicts} == {sunset, weiqing, xiahai}
        assert {item['status'] for item in preview['items']} == {'candidate'}
        assert {item['name'] for item in preview['items']} == {'夕阳山', '未晴', '夏海'}
        actions = {item['code'] for item in report['actions']}
        assert {'PROVIDE_PROFILE_ID', 'REUSE_CURRENT', 'MANUAL_REVIEW'} <= actions
    finally:
        engine.dispose()


def test_filled_profile_id_without_refresh_is_still_blocked():
    engine, database, drama = make_env()
    try:
        seed(database, drama)
        sunset = add_profile(database, drama, '夕阳山', '场地', '夕阳下的山坡')
        reported = run_data(world=[])
        final = cand([{'name': '夕阳山', 'type': '场地', 'profile_id': sunset}])
        report = pipeline_world.world_release_validate(drama, database.factory(), None, reported, final)
        assert report['valid'] is False
        assert report['diff']['snapshot_state'] == 'empty'
        # 空清单只按“该档案不在开工快照中”逐项拦截，不再额外插一条整体缺快照。
        assert [item['code'] for item in report['errors']] == ['WORLD_SNAPSHOT_MISSING']
        assert '开工资产清单为空' in report['errors'][0]['reason']
        adopted = pipeline_world.world_asset_reuse_apply(
            drama, database.factory(), None, reported, final,
            adoptions=[{'name': '夕阳山', 'profile_id': sunset, 'adopted_version': 1}])
        assert adopted['valid'] is True and adopted['records']['assets'][0]['profile_id'] == sunset
        unrecorded = pipeline_world.world_release_validate(
            drama, database.factory(), None,
            {**run_data(world=[]), 'world_adoptions': [{'name': '夕阳山', 'profile_id': sunset,
                                                        'adopted_version': 1}]}, final)
        assert unrecorded['valid'] is False  # 有采用项但还没有确认记录，仍不放行
        assert any('确认记录' in item['reason'] for item in unrecorded['errors'])
        recorded = run_data(world=[], world_adoptions=[{'name': '夕阳山', 'profile_id': sunset,
                                                        'adopted_version': 1}],
                            world_reuse={'fingerprint': adopted['reuse']['fingerprint']})
        confirmed = pipeline_world.world_release_validate(drama, database.factory(), None, recorded, final)
        assert confirmed['valid'] is True, confirmed
    finally:
        engine.dispose()


def test_explicit_reuse_drops_initial_state_and_repeats_idempotently():
    engine, database, drama = make_env()
    try:
        seed(database, drama)
        sunset = add_profile(database, drama, '夕阳山', '场地', '夕阳下的山坡', state='山脚的石阶')
        world = snapshot_of(drama, database)
        draft = [{'name': '夕阳山', 'type': '场地', 'description': '夕阳山坡', 'initial_state': '午后',
                  'episode_end_state': '主角独自下山'}]
        final = cand(draft)
        data = run_data(world=world)
        preview = pipeline_world.world_asset_reuse_preview(drama, database.factory(), None, data, final)
        assert [item['profile_id'] for item in preview['recommended_adoptions']] == [sunset]
        assert preview['recommended_adoptions'][0]['snapshot_version'] == preview['items'][0]['candidates'][0][
            'current_version']
        adoptions = [{'name': '夕阳山', 'profile_id': sunset,
                      'adopted_version': preview['recommended_adoptions'][0]['adopted_version'],
                      'snapshot_version': preview['recommended_adoptions'][0]['snapshot_version']}]
        first = pipeline_world.world_asset_reuse_apply(drama, database.factory(), None, data, final,
                                                       adoptions=adoptions)
        second = pipeline_world.world_asset_reuse_apply(drama, database.factory(), None, data, final,
                                                        adoptions=adoptions)
        assert first['valid'] and second['valid']
        assert first['records'] == second['records']
        assert first['reuse'] == second['reuse']
        asset = first['records']['assets'][0]
        assert asset == {'name': '夕阳山', 'type': '场地', 'profile_id': sunset,
                         'episode_end_state': '主角独自下山'}
        assert 'initial_state' not in asset and 'description' not in asset
        assert first['reuse']['profiles'][0]['adopted_version'] == adoptions[0]['adopted_version']
        assert first['reuse']['profiles'][0]['adopted_state_id']
        stale = pipeline_world.world_release_validate(
            drama, database.factory(), None,
            {**data, 'world_adoptions': adoptions, 'world_reuse': {'fingerprint': 'stale'}},
            final)
        assert stale['valid'] is False
        assert any('失效' in item['reason'] for item in stale['errors'])
    finally:
        engine.dispose()


def test_cross_episode_end_state_is_not_overwritten_and_downstream_is_visible():
    engine, database, drama = make_env()
    try:
        seed(database, drama)
        sunset = add_profile(database, drama, '夕阳山', '场地', '夕阳下的山坡')
        # 第三集已有的显式末态：第二集放行不得覆盖。
        with database.transaction() as db:
            drama.save_asset_state(db, 'project', {'profile_id': sunset, 'episode_id': 'ep3',
                                                  'description': '第三集：山顶坍塌后的废墟'})
        world = snapshot_of(drama, database)
        version = next(item['version'] for item in world if item['id'] == sunset)
        data = run_data(world=world)
        final = cand([{'name': '夕阳山', 'type': '场地', 'profile_id': sunset,
                       'episode_end_state': '第二集：主角独自下山'}])
        preview = pipeline_world.world_asset_reuse_preview(drama, database.factory(), None, data, final)
        downstream = preview['items'][0]['downstream']
        assert [item['episode_no'] for item in downstream] == [3]
        adoptions = [{'name': '夕阳山', 'profile_id': sunset, 'adopted_version': version,
                      'snapshot_version': version}]
        applied = pipeline_world.world_asset_reuse_apply(drama, database.factory(), None, data, final,
                                                          adoptions=adoptions)
        assert applied['valid'], applied['errors']
        result = publish(drama, database, {**data, 'world_adoptions': adoptions,
                                           'world_reuse': applied['reuse']},
                         {**final, 'candidate': applied['candidate'], 'records': applied['records']})
        assert result['world']['profiles']['夕阳山']['id'] == sunset
        with database.transaction() as db:
            profile = db.get(Entity, sunset)
            states = profile.data['states']
            assert states['ep2']['description'] == '第二集：主角独自下山'
            assert states['ep3']['description'] == '第三集：山顶坍塌后的废墟'
            assert db.get(Entity, 'ep2').data['physical_world_check']['released'] is True
            # 没有新增重复档案，也没有把新建初始状态写回
            profiles = [row for row in db.scalars(select(Entity).where(Entity.kind == 'drama_asset_profile'))
                        if row.status == 'active']
            assert len(profiles) == 1
            assert [state for state in states.values() if state.get('episode_id') is None] == []
    finally:
        engine.dispose()


def test_version_conflict_blocks_without_partial_write():
    engine, database, drama = make_env()
    try:
        seed(database, drama)
        sunset = add_profile(database, drama, '夕阳山', '场地', '夕阳下的山坡')
        world = snapshot_of(drama, database)
        # 开工后档案被另一处更新（版本 2），本集仍按快照版本 1 交稿。
        with database.transaction() as db:
            profile = db.get(Entity, sunset)
            database.change(profile, {**profile.data, 'description': '夕阳下的山坡（已改）'})
        data = run_data(world=world)
        final = cand([{'name': '夕阳山', 'type': '场地', 'profile_id': sunset}])
        report = pipeline_world.world_release_validate(drama, database.factory(), None, data, final)
        assert report['valid'] is False
        assert [item['code'] for item in report['errors']] == ['WORLD_VERSION_CHANGED']
        conflict = report['diff']['conflicts'][0]
        assert conflict['snapshot_version'] == 1 and conflict['current_version'] == 2
        before = entity_versions(database)
        with pytest.raises(Exception) as error:
            publish(drama, database, data, final)
        assert getattr(error.value, 'code', None) == 'WORLD_VERSION_CHANGED'
        assert entity_versions(database) == before  # 冲突时不部分写入
    finally:
        engine.dispose()


def test_legacy_fields_and_duplicate_relations_report_precise_reasons():
    engine, database, drama = make_env()
    try:
        seed(database, drama)
        sunset = add_profile(database, drama, '夕阳山', '场地', '夕阳下的山坡', aliases=['日落坡'])
        world_qing = add_profile(database, drama, '未晴', '人物', '短发少女')
        final = cand(
            [{'name': '夕阳山', 'type': '场地', 'profile_id': sunset, 'initial_state': '午后',
              'description': '改写过的山坡'},
             {'name': '未晴', 'type': '人物', 'profile_id': world_qing}],
            relations=[{'from': '夕阳山', 'to': '未晴', 'label': '相遇', 'description': '日落时相遇'},
                       {'from': '夕阳山', 'to': '未晴', 'label': '相遇', 'description': '傍晚相遇'}])
        report = pipeline_world.world_release_validate(drama, database.factory(), None,
                                                       run_data(world=[]), final)
        reasons = '；'.join(item['reason'] for item in report['errors'])
        assert 'initial_state' in reasons or '初始状态' in reasons
        assert '公用说明' in reasons
        assert '说明冲突' in reasons and '傍晚相遇' in reasons
        codes = [item['code'] for item in report['errors']]
        assert codes.count('WORLD_LEGACY_FIELD_RESIDUE') == 2
        assert 'WORLD_REFERENCE_CONFLICT' in codes
        assert report['diff']['snapshot_version'] == ''
        assert report['diff']['missing_snapshot'] is False
        assert report['diff']['snapshot_state'] == 'empty'
        actions = {item['code'] for item in report['actions']}
        assert {'REMOVE_STALE_FIELDS', 'FIX_REFERENCES'} <= actions
    finally:
        engine.dispose()


def test_preview_and_validate_do_not_write_to_database():
    engine, database, drama = make_env()
    try:
        seed(database, drama)
        sunset = add_profile(database, drama, '夕阳山', '场地', '夕阳下的山坡')
        world = snapshot_of(drama, database)
        data = run_data(world=world)
        final = cand([{'name': '夕阳山', 'type': '场地', 'profile_id': sunset,
                       'episode_end_state': '主角独自下山'}])
        before = entity_versions(database)
        pipeline_world.world_release_validate(drama, database.factory(), None, data, final)
        pipeline_world.world_asset_reuse_preview(drama, database.factory(), None, data, final)
        pipeline_world.world_release_validate(drama, database.factory(), None, data, final,
                                              author='someone-else')
        assert entity_versions(database) == before
    finally:
        engine.dispose()


def test_unauthorized_caller_gets_no_project_material():
    engine, database, drama = make_env()
    try:
        seed(database, drama)
        sunset = add_profile(database, drama, '夕阳山', '场地', '夕阳下的山坡')
        final = cand([{'name': '夕阳山', 'type': '场地', 'description': 'x', 'initial_state': 'y'}])
        report = pipeline_world.world_release_validate(drama, database.factory(), None,
                                                       run_data(world=[]), final,
                                                       author='another-author')
        assert report['valid'] is False
        assert [item['code'] for item in report['errors']] == ['SCOPE_MISMATCH']
        assert report['diff']['redacted'] is True
        assert report['diff']['conflicts'] == []
        leaked = json.dumps(report, ensure_ascii=False)
        assert '夕阳山' not in leaked and sunset not in leaked and '山坡' not in leaked
        assert report['actions'][0]['code'] == 'MANUAL_REVIEW'
    finally:
        engine.dispose()


def test_changed_profile_is_published_only_after_explicit_adoption():
    engine, database, drama = make_env()
    try:
        seed(database, drama)
        sunset = add_profile(database, drama, '夕阳山', '场地', '夕阳下的山坡')
        world = snapshot_of(drama, database)
        with database.transaction() as db:
            profile = db.get(Entity, sunset)
            database.change(profile, {**profile.data, 'description': '夕阳下的山坡（补了石阶）'})
        final = cand([{'name': '夕阳山', 'type': '场地', 'profile_id': sunset,
                       'episode_end_state': '主角沿石阶上山'}])
        data = run_data(world=world)
        stale = pipeline_world.world_release_validate(
            drama, database.factory(), None,
            {**data, 'world_adoptions': [{'name': '夕阳山', 'profile_id': sunset, 'adopted_version': 1}],
             'world_reuse': {'fingerprint': 'x'}}, final)
        assert stale['valid'] is False
        assert any(item['code'] == 'WORLD_VERSION_CHANGED' and '已再次变化' in item['reason']
                   for item in stale['errors'])
        adoptions = [{'name': '夕阳山', 'profile_id': sunset, 'adopted_version': 2,
                      'snapshot_version': 1}]
        applied = pipeline_world.world_asset_reuse_apply(drama, database.factory(), None, data, final,
                                                          adoptions=adoptions)
        assert applied['valid'] is True, applied['errors']
        assert applied['records']['assets'][0] == {
            'name': '夕阳山', 'type': '场地', 'profile_id': sunset,
            'episode_end_state': '主角沿石阶上山'}
        result = publish(drama, database, {**data, 'world_adoptions': adoptions,
                                           'world_reuse': applied['reuse']},
                         {**final, 'candidate': applied['candidate'], 'records': applied['records']})
        assert result['world']['profiles']['夕阳山']['id'] == sunset
        with database.transaction() as db:
            profile = db.get(Entity, sunset)
            assert profile.data['description'] == '夕阳下的山坡（补了石阶）'
            assert profile.data['states']['ep2']['description'] == '主角沿石阶上山'
            active = [row for row in db.scalars(select(Entity).where(Entity.kind == 'drama_asset_profile'))
                      if row.status == 'active']
            assert len(active) == 1
    finally:
        engine.dispose()


def test_reuse_with_matching_snapshot_publishes_without_adoption():
    """开工快照版本一致时直接沿用档案：不新增档案、不写初始状态，行为与原来一致。"""
    engine, database, drama = make_env()
    try:
        seed(database, drama)
        tree = add_profile(database, drama, '老槐树', '场地', '码头边的老槐树', state='夏天浓荫')
        world = snapshot_of(drama, database)
        data = run_data(world=world)
        final = cand([{'name': '老槐树', 'type': '场地', 'profile_id': tree,
                       'episode_end_state': '秋天落叶'},
                      {'name': '木船', 'type': '道具', 'description': '破旧木船',
                       'initial_state': '停在码头'}],
                     relations=[{'from': '老槐树', 'to': '木船', 'label': '停靠',
                                 'description': '木船停在老槐树旁'}])
        report = pipeline_world.world_release_validate(drama, database.factory(), None, data, final)
        assert report['valid'] is True, report['errors']
        assert report['actions'] == []
        result = publish(drama, database, data, final)
        assert result['world']['profiles']['老槐树']['id'] == tree
        assert len(result['world']['profiles']['老槐树']['state_ids']) == 2
        with database.transaction() as db:
            profile = db.get(Entity, tree)
            assert profile.data['states']['ep2']['description'] == '秋天落叶'
            initial = [state for state in profile.data['states'].values()
                       if not state.get('episode_id')]
            assert len(initial) == 1 and initial[0]['description'] == '夏天浓荫'
    finally:
        engine.dispose()


def test_new_asset_without_collision_still_publishes_normally():
    engine, database, drama = make_env()
    try:
        seed(database, drama)
        data = run_data(world=[])
        final = cand([{'name': '旧码头', 'type': '场地', 'description': '废弃码头',
                       'initial_state': '白天无人', 'episode_end_state': '夜里被拆'},
                      {'name': '木船', 'type': '道具', 'description': '破旧木船',
                       'initial_state': '停在码头'}],
                     relations=[{'from': '旧码头', 'to': '木船', 'label': '停靠',
                                 'description': '木船停在码头边'}])
        report = pipeline_world.world_release_validate(drama, database.factory(), None, data, final)
        assert report['valid'] is True, report['errors']
        result = publish(drama, database, data, final)
        assert set(result['world']['profiles']) == {'旧码头', '木船'}
        with database.transaction() as db:
            assert len([row for row in db.scalars(select(Entity).where(Entity.kind == 'drama_asset_profile'))
                        if row.status == 'active']) == 2
            assert len([row for row in db.scalars(select(Entity).where(Entity.kind == 'drama_asset_relation'))
                        if row.status == 'active']) == 1
    finally:
        engine.dispose()



def test_snapshot_states_report_missing_field_type_and_entry_version_separately():
    engine, database, drama = make_env()
    try:
        seed(database, drama)
        sunset = add_profile(database, drama, '夕阳山', '场地', '夕阳下的山坡')
        final = cand([{'name': '夕阳山', 'type': '场地', 'description': '夕阳山坡',
                       'initial_state': '午后'}])
        # 1）字段缺失：仍按缺快照报，并保留“开工清单缺失”的原因。
        missing = run_data()
        del missing['world']
        report = pipeline_world.world_release_validate(drama, database.factory(), None, missing, final)
        assert report['diff']['missing_snapshot'] is True
        assert report['diff']['snapshot_state'] == 'missing'
        assert report['errors'][0]['code'] == 'WORLD_SNAPSHOT_MISSING'
        assert '字段缺失' in report['errors'][0]['reason']
        # 2）类型错误：不是列表时单独报类型错误并保留原值，不冒充“字段缺失”。
        typed = {**run_data(), 'world': {'夕阳山': sunset}}
        report = pipeline_world.world_release_validate(drama, database.factory(), None, typed, final)
        assert report['diff']['snapshot_state'] == 'invalid'
        assert report['diff']['missing_snapshot'] is True
        assert any(item['code'] == 'WORLD_SNAPSHOT_INVALID' and '类型错误' in item['reason']
                   for item in report['errors'])
        assert report['diff']['snapshot_raw'] == {'夕阳山': sunset}
        # 3）条目缺版本：逐项报出位置并保留原值，其它可用条目继续参与比对。
        partial = {**run_data(), 'world': [{'id': sunset, 'name': '夕阳山', 'type': '场地'}]}
        report = pipeline_world.world_release_validate(drama, database.factory(), None, partial, final)
        assert report['diff']['snapshot_state'] == 'present'
        assert report['diff']['missing_snapshot'] is False
        problems = report['diff']['snapshot_problems']
        assert len(problems) == 1 and problems[0]['field'] == 'version'
        assert problems[0]['profile_id'] == sunset and problems[0]['raw_value']['id'] == sunset
        assert any(item['code'] == 'WORLD_SNAPSHOT_INVALID' and '缺少档案版本' in item['reason']
                   for item in report['errors'])
        # 4）条目不是对象：逐项报出，不把整份快照判成缺失。
        broken = {**run_data(), 'world': ['坏条目', {'id': sunset, 'name': '夕阳山',
                                                     'type': '场地', 'version': 1}]}
        report = pipeline_world.world_release_validate(drama, database.factory(), None, broken, final)
        assert report['diff']['snapshot_state'] == 'present'
        assert report['diff']['snapshot_problems'][0]['raw_value'] == '坏条目'
        assert report['diff']['snapshot_version']  # 可用条目仍参与版本指纹
    finally:
        engine.dispose()


def test_reuse_preview_lists_location_candidates_versions_and_blockers():
    engine, database, drama = make_env()
    try:
        seed(database, drama)
        sunset = add_profile(database, drama, '夕阳山', '场地', '夕阳下的山坡')
        other = add_profile(database, drama, '夕阳山', '场地', '另一座夕阳山')
        final = cand([{'name': '夕阳山', 'type': '场地', 'description': '夕阳山坡',
                       'initial_state': '午后'}])
        preview = pipeline_world.world_asset_reuse_preview(
            drama, database.factory(), None, run_data(world=[]), final)
        assert preview['valid'] is False and preview['preview_version']
        item = preview['items'][0]
        assert item['location'] == '资产[0] 夕阳山'
        assert item['status'] == 'candidate' and item['blocking'] is True
        assert {candidate['profile_id'] for candidate in item['candidates']} == {sunset, other}
        assert {'CHOOSE_CANDIDATE', 'MANUAL_REVIEW'} <= set(item['allowed_actions'])
        assert item['snapshot_version'] is None
        assert preview['blockers'][0]['location'] == '资产[0] 夕阳山'
        assert {candidate['profile_id'] for candidate in preview['blockers'][0]['candidates']} == {
            sunset, other}
        # 推荐项带预览令牌和开工时间证据，确认时原样带回即可核对是否过期。
        assert preview['recommended_adoptions'] == []
        assert preview['input_fingerprint'] == preview['preview_version']
    finally:
        engine.dispose()


def test_reuse_preview_and_confirm_advice_follow_single_candidate():
    engine, database, drama = make_env()
    try:
        seed(database, drama)
        sunset = add_profile(database, drama, '夕阳山', '场地', '夕阳下的山坡')
        final = cand([{'name': '夕阳山', 'type': '场地', 'description': '夕阳山坡',
                       'initial_state': '午后'}])
        preview = pipeline_world.world_asset_reuse_preview(
            drama, database.factory(), None, run_data(world=[]), final)
        assert preview['blockers']
        recommendation = preview['recommended_adoptions'][0]
        assert recommendation['profile_id'] == sunset
        assert recommendation['preview_version'] == preview['preview_version']
        assert recommendation['evidence']['in_snapshot'] is False
        adoption = {key: recommendation[key] for key in
                    ('name', 'profile_id', 'adopted_version', 'snapshot_version')}
        applied = pipeline_world.world_asset_reuse_apply(
            drama, database.factory(), None, run_data(world=[]), final,
            adoptions=[adoption], reason='同名候选唯一，确认是同一实体',
            preview_version=preview['preview_version'])
        assert applied['valid'] is True, applied['errors']
        reuse = applied['reuse']
        assert reuse['reason'] == '同名候选唯一，确认是同一实体'
        assert reuse['preview_version'] == preview['preview_version']
        assert reuse['confirmation_id']
        # 同一份资料重复确认得到同一条记录；档案版本再变化时明确报版本已变。
        again = pipeline_world.world_asset_reuse_apply(
            drama, database.factory(), None, run_data(world=[]), final, adoptions=[adoption],
            reason='同名候选唯一，确认是同一实体',
            preview_version=preview['preview_version'])
        assert again['reuse'] == reuse
        with database.transaction() as db:
            profile = db.get(Entity, sunset)
            database.change(profile, {**profile.data, 'description': '夕阳下的山坡（新版）'})
        changed = pipeline_world.world_asset_reuse_apply(
            drama, database.factory(), None, run_data(world=[]), final, adoptions=[adoption])
        assert changed['valid'] is False
        assert any(item['code'] == 'WORLD_VERSION_CHANGED' for item in changed['errors'])
    finally:
        engine.dispose()


def test_patch_null_removes_field_for_reuse_and_names_the_asset():
    from backend.drama.pipeline_runs import repaired_design
    from backend.drama.pipeline_world import validate_world
    outputs = ['records', 'handoff']
    draft = {'assets': [{'name': '夕阳山', 'type': '场地', 'profile_id': 'p1',
                         'description': '山坡', 'initial_state': '山脚'},
                        {'name': '连衣裙', 'type': '道具', 'profile_id': 'p2',
                         'description': '浅色', 'initial_state': '挂树杈'}],
             'relations': [], 'scenes': [{'scene': '段01', 'handoff': '采用导演稿段01'}],
             'pending': []}
    changes = [{'batch': 1, 'path': ['assets', 0, 'initial_state'], 'value': None},
               {'batch': 1, 'path': ['assets', 1, 'initial_state'], 'value': None}]
    merged = repaired_design({'changes': changes}, [draft])[0]
    records, _handoff = validate_world(merged, outputs)
    assert 'initial_state' not in records['assets'][0]
    assert records['assets'][1] == {'name': '连衣裙', 'type': '道具', 'profile_id': 'p2',
                                    'description': '浅色'}
    bad = {'assets': [{'name': '连衣裙', 'type': '道具', 'description': '浅色'}],
           'relations': [], 'scenes': [{'scene': '段01', 'handoff': '采用导演稿段01'}],
           'pending': []}
    with pytest.raises(Exception) as error:
        validate_world(bad, outputs)
    assert '连衣裙' in str(error.value) and '初始状态' in str(error.value)


def test_acceptance_a5sh63_empty_snapshot_and_six_candidate_conclusions():
    """验收依据：只读复核 A5SH63 / 任务 ZAXZQ2（2026-12-14，未改生产数据）。

    轮次开工时项目资产清单为空，6 份档案在开工后 4 分 53 秒才建立；放行被“夕阳山未填档案编号”
    拦在第一条。这里用同一批稳定编号与候选 6 项复现：空清单按未知处理、五类问题分别报出、
    补齐档案编号并按当前版本确认后可以正常放行。
    """
    # 现场稳定编号：档案编号随隔离库生成，知识库资源编号按现场原值构造。
    kb_weiqing = 'f635231d66514623859ef09b2f273fb1'
    kb_xiahai = '90128a6d11bc464c8b05e2d9a378a221'
    kb_coat = '940b8ff30f664a73933a253c45f80b8d'
    engine, database, drama = make_env()
    try:
        seed(database, drama)
        # 项目 6 份档案：编号与版本取自只读复核，版本用连续更新补齐。
        profiles = {}
        for name, kind, description, version in [
                ('夕阳山', '场地', '公用说明：夕阳山坡', 2),
                ('雨中山道', '场地', '公用说明：雨中山道', 4),
                ('山顶', '场地', '公用说明：山顶', 9),
                ('未晴', '人物', '未晴：长发（推断为黑色长直发）', 3),
                ('夏海', '人物', '夏海：第 3 集口径', 3),
                ('奶奶（未晴的奶奶）', '人物', '奶奶', 2)]:
            profile_id = add_profile(database, drama, name, kind, description)
            with database.transaction() as db:
                row = db.get(Entity, profile_id)
                for _ in range(version - 1):
                    database.change(row, {**row.data})
                profiles[name] = profile_id
        # 现场档案编号分别为 be46b0b2…、3c0b5c97…、61e3f123…；隔离库按名称取本次生成的编号。
        sunset_id, weiqing_id, xiahai_id = (profiles['夕阳山'], profiles['未晴'], profiles['夏海'])
        # 另一套并行编号：候选里填的是知识库资源编号，不是档案编号。
        with database.transaction() as db:
            for resource_id, title in [(kb_weiqing, '未晴'), (kb_xiahai, '夏海'), (kb_coat, '夏海的外套')]:
                database.add(db, 'drama_kb_resource', {'title': title}, parent='project', id=resource_id)
        # 候选草稿的 6 项资产与 6 条关系：名称、类型、草稿填的编号、旧说明与初始状态都按现场。
        candidate_assets = [
            {'name': '岸边树荫', 'type': '场地', 'description': '岸边树荫', 'initial_state': '空无一人'},
            {'name': '夕阳山', 'type': '场地', 'description': '夕阳山坡', 'initial_state': '午后'},
            {'name': '未晴', 'type': '人物', 'profile_id': kb_weiqing,
             'description': '少女，栗红棕色长卷发（剧本明确）', 'initial_state': '刚出场'},
            {'name': '夏海', 'type': '人物', 'profile_id': kb_xiahai,
             'description': '看书少年，手持书本（第 1 集口径）', 'initial_state': '看书'},
            {'name': '夏海的外套', 'type': '道具', 'profile_id': kb_coat,
             'description': '夏海的外套', 'initial_state': '穿着'},
            {'name': '未晴的连衣裙', 'type': '道具', 'description': '未晴的连衣裙', 'initial_state': '穿着'},
        ]
        relations = [
            {'from': '夕阳山', 'to': '岸边树荫', 'label': '位于', 'description': '同一处岸边'},
            {'from': '未晴', 'to': '夕阳山', 'label': '位于', 'description': '场01'},
            {'from': '未晴', 'to': '夏海', 'label': '同行', 'description': '场01'},
            {'from': '夏海', 'to': '夏海的外套', 'label': '穿着', 'description': '场01'},
            {'from': '未晴', 'to': '未晴的连衣裙', 'label': '穿着', 'description': '场01'},
            {'from': '夏海', 'to': '岸边树荫', 'label': '朝向', 'description': '场01'},
        ]
        final = cand(candidate_assets, relations)
        data = run_data(world=[])

        # 1. 开工快照为空是已知状态：不报缺快照、不整篇判坏，只按未知逐项核对。
        report = pipeline_world.world_release_validate(drama, database.factory(), None, data, final)
        assert report['valid'] is False
        assert report['diff']['snapshot_state'] == 'empty'
        assert report['diff']['missing_snapshot'] is False
        assert '空列表' in report['diff']['snapshot_reason']
        codes = [item['code'] for item in report['errors']]
        assert 'WORLD_SNAPSHOT_MISSING' not in codes
        assert 'WORLD_SNAPSHOT_INVALID' not in codes
        reasons = [(item.get('location'), item['reason'], item.get('field'))
                   for item in report['errors'] if item['code'] == 'WORLD_ASSET_CONFLICT']
        # 夕阳山未填编号：按同名候选给出可执行处理路径，不把它与知识库编号混成同一句。
        sunset_error = next(item for item in reasons if item[0] == '资产[1] 夕阳山')
        assert '请填写档案编号显式采用' in sunset_error[1]
        assert f'版本 2' in sunset_error[1] and sunset_id in sunset_error[1]
        # 未晴、夏海、夏海的外套填的是知识库编号：逐项说明对象类型不符并给出同名档案。
        kb_errors = [(location, reason) for location, reason, field in reasons
                     if '知识库资源编号' in reason]
        assert {location for location, _ in kb_errors} == {
            '资产[2] 未晴', '资产[3] 夏海', '资产[4] 夏海的外套'}
        weiqing_reason = next(reason for location, reason in kb_errors if location == '资产[2] 未晴')
        assert f'版本 3' in weiqing_reason and weiqing_id in weiqing_reason
        kb_coat_reason = next(reason for location, reason in kb_errors if location == '资产[4] 夏海的外套')
        assert '项目内同名档案' not in kb_coat_reason
        # 候选 6 项里只有岸边树荫与未晴的连衣裙不带上述五类问题。
        preview = pipeline_world.world_asset_reuse_preview(
            drama, database.factory(), None, data, final)
        items = {item['name']: item for item in preview['items']}
        assert items['岸边树荫']['status'] == 'new' and items['岸边树荫']['blocking'] is False
        assert items['未晴的连衣裙']['status'] == 'new' and items['未晴的连衣裙']['blocking'] is False
        assert items['夕阳山']['status'] == 'candidate' and items['夕阳山']['blocking'] is True
        assert items['夕阳山']['candidates'][0]['current_version'] == 2
        assert items['未晴']['candidates'][0]['current_version'] == 3
        assert preview['preview_version'] == preview['input_fingerprint']

        # 2. 先按修订移除误填的知识库编号，再确认沿用当前 3 份同名档案后重验。
        fixed_assets = [dict(asset) for asset in candidate_assets]
        for index in (2, 3):
            fixed_assets[index].pop('profile_id')
        fixed_assets[4] = {'name': '夏海的外套', 'type': '道具', 'description': '夏海的外套',
                           'initial_state': '穿着'}
        fixed_final = cand(fixed_assets, relations)
        adoptions = [{'name': '夕阳山', 'profile_id': sunset_id, 'adopted_version': 2},
                     {'name': '未晴', 'profile_id': weiqing_id, 'adopted_version': 3},
                     {'name': '夏海', 'profile_id': xiahai_id, 'adopted_version': 3}]
        applied = pipeline_world.world_asset_reuse_apply(
            drama, database.factory(), None, data, fixed_final, adoptions=adoptions,
            reason='同名同实体，按当前档案版本沿用')
        assert applied['valid'] is True, applied['errors']
        merged = {asset['name']: asset for asset in applied['records']['assets']}
        for name, profile_id in (('夕阳山', sunset_id), ('未晴', weiqing_id), ('夏海', xiahai_id)):
            assert merged[name]['profile_id'] == profile_id
            assert 'initial_state' not in merged[name] and 'description' not in merged[name]
        assert merged['岸边树荫']['initial_state'] == '空无一人'
        assert merged['夏海的外套']['initial_state'] == '穿着'
        # 3. 按确认结果放行：档案按编号写回，本集末状态不越过当前集，旧编号不写成档案。
        result = publish(drama, database, {**data, 'world_adoptions': adoptions,
                                           'world_reuse': applied['reuse']},
                         {**fixed_final, 'candidate': applied['candidate'],
                          'records': applied['records']})
        written = result['world']['profiles']
        assert written['夕阳山']['id'] == sunset_id
        assert written['未晴']['id'] == weiqing_id
        assert written['夏海']['id'] == xiahai_id
        assert written['夏海的外套']['id'] not in (kb_coat,)
        with database.transaction() as db:
            active = [row for row in db.scalars(select(Entity)
                                               .where(Entity.kind == 'drama_asset_profile'))
                      if row.status == 'active']
            assert len(active) == 9  # 原 6 份档案 + 新建岸边树荫、夏海的外套、未晴的连衣裙
    finally:
        engine.dispose()
