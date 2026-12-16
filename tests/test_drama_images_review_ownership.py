"""图片审核归属：按项目、集和有效轮次沿革确定归属，换司机与重复创建用例。

覆盖产品复核提出的 P1-1：废弃轮在前或在后都不得占据归属，换司机的会话能查到同一
有效审核，单张与整批切换、部分重叠、返修换图沿用同一轮审核不重复创建，并发开工
只建一轮，有效旧回执可找回，无权访问不返回轮次资料。全部使用隔离 SQLite 与模拟
队列，不连生产库、不调用模型或真实生成引擎。
"""
from concurrent.futures import ThreadPoolExecutor
import json

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, Database, Entity
from backend.drama.pipeline_images import image_review_owners
from backend.drama.pipeline_runs import RUN_KIND, DirectorRuns
from test_drama_production_pipeline import image_pipeline  # noqa: F401  复用隔离生图管线样本


def memory_database():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    return engine, database


def add_review_run(database, run_id, request_ids, *, project='project', episode='episode-1',
                   conversation='driver-a', created=1.0, status='running', **extra):
    """写一条隔离的图片审核轮次；creation 顺序决定有效轮次沿革。"""
    data = {
        'conversation': conversation,
        'request': {'project_id': project, 'episode_id': episode},
        'production_stage': 'image_review',
        'inputs': {'images': [{'request_id': request_id} for request_id in request_ids]},
        'tasks': [], 'agents': {},
        **extra,
    }
    with database.transaction() as db:
        row = database.add(db, RUN_KIND, data, status=status, parent=project, id=run_id)
        row.created = created
    return run_id


def owners_of(database, episode='episode-1', project='project'):
    with database.transaction() as db:
        return image_review_owners(db, project, episode)


def owner_ids(owners):
    return {request_id: row.id for request_id, row in owners.items()}


def review_runs(database, project='p'):
    with database.transaction() as db:
        return [row for row in db.scalars(select(Entity).where(
            Entity.kind == RUN_KIND, Entity.parent == project))
                if (row.data or {}).get('production_stage') == 'image_review']


def start_review(pipe, prepared, request_id='review-call', *, conversation=None, **fields):
    payload = {'project_id': 'p', 'episode_id': 'e', 'storyboard_document_id': 'storyboard',
               'image_preparation_run_id': prepared['run_id'], 'stage': 'image_review',
               'conversation': conversation or 'native-chat', 'request_id': request_id, **fields}
    return pipe.client.post('/api/drama-mcp/director-run/start', json=payload).json()


def test_abandoned_review_round_never_owns_the_image():
    """同项目同集同需求：废弃轮在前或在前都不占归属，只有有效轮次能被选中。"""
    engine, database = memory_database()
    try:
        add_review_run(database, 'abandoned-first', ['req-1'], created=1.0, status='abandoned',
                       abandoned={'by': 'driver-a', 'at': 1, 'reason': '改路线'})
        add_review_run(database, 'running-after', ['req-1'], created=2.0, status='running')
        assert owner_ids(owners_of(database)) == {'req-1': 'running-after'}

        # 反过来：有效轮次在前、之后废弃的轮次在后，也不能顶掉有效归属。
        add_review_run(database, 'running-before', ['req-2'], created=3.0, status='running')
        add_review_run(database, 'abandoned-after', ['req-2'], created=4.0, status='abandoned')
        assert owner_ids(owners_of(database)) == {'req-1': 'running-after', 'req-2': 'running-before'}
    finally:
        engine.dispose()


def test_deleted_and_superseded_review_rounds_do_not_own_images():
    """删除、被重跑替代和没有状态留痕的轮次都不占用归属；最新有效轮次生效。"""
    engine, database = memory_database()
    try:
        add_review_run(database, 'deleted-round', ['req-1'], created=1.0, status='deleted')
        add_review_run(database, 'superseded-round', ['req-1'], created=2.0, status='released',
                       superseded_by={'run_id': 'new-round'})
        add_review_run(database, 'valid-old', ['req-1'], created=3.0, status='released')
        add_review_run(database, 'valid-new', ['req-1'], created=4.0, status='paused')
        assert owner_ids(owners_of(database)) == {'req-1': 'valid-new'}
        # 非图片审核轮次即使带相同需求编号也不参与归属。
        add_review_run(database, 'prepare-round', ['req-1'], created=5.0, status='running',
                       production_stage='image_prepare')
        assert owner_ids(owners_of(database)) == {'req-1': 'valid-new'}
    finally:
        engine.dispose()


def test_review_ownership_ignores_driver_conversation_so_handover_finds_the_round():
    """换司机后仍能查到同一有效审核轮次，不会因为会话不同再建一轮。"""
    engine, database = memory_database()
    try:
        add_review_run(database, 'review-a', ['req-1'], created=1.0, status='running',
                       conversation='driver-a')
        with database.transaction() as db:
            # 既有调用带会话参数：归属不按会话过滤，换司机的会话也查到同一轮。
            delegated = DirectorRuns._image_review_owners(db, 'project', 'episode-1', 'driver-b')
        assert owner_ids(delegated) == {'req-1': 'review-a'}
        assert delegated['req-1'].data['conversation'] == 'driver-a'
    finally:
        engine.dispose()


def test_review_ownership_keeps_project_and_episode_scope():
    """归属只在同一项目同一集内成立；其他项目、其他集和无权访问的查询拿不到资料。"""
    engine, database = memory_database()
    try:
        add_review_run(database, 'own-project', ['req-1'], created=1.0, status='running')
        add_review_run(database, 'other-project', ['req-2'], project='project-2', episode='episode-1',
                       created=2.0, status='running')
        add_review_run(database, 'other-episode', ['req-3'], episode='episode-2', created=3.0,
                       status='running')
        assert owner_ids(owners_of(database)) == {'req-1': 'own-project'}
        assert owner_ids(owners_of(database, episode='episode-2')) == {'req-3': 'other-episode'}
        assert owner_ids(owners_of(database, project='project-2')) == {'req-2': 'other-project'}
        assert owners_of(database, project='project-2', episode='episode-2') == {}
        assert owners_of(database, episode='episode-9') == {}
        assert owners_of(database, project='project-9') == {}
    finally:
        engine.dispose()


def test_single_and_batch_reviews_map_each_image_to_its_latest_valid_round():
    """单张与整批切换、部分重叠时，每张图各自归属到最新有效审核轮次。"""
    engine, database = memory_database()
    try:
        add_review_run(database, 'batch-round', ['req-1', 'req-2'], created=1.0, status='running')
        # 之后单独补发的一张图有自己的轮次：只改这张的归属，整批里另一张保持原轮次。
        add_review_run(database, 'single-round', ['req-2'], created=2.0, status='paused')
        assert owner_ids(owners_of(database)) == {'req-1': 'batch-round', 'req-2': 'single-round'}
    finally:
        engine.dispose()


def test_abandoned_round_before_valid_round_starts_a_new_review(image_pipeline):
    """先建废弃的整批审核轮再单张发审：归属选有效轮，废弃轮不挡住新审核。"""
    pipe = image_pipeline
    prepared, _author = pipe.prepare(['S01', 'S02'])
    first, second = prepared['documents']['image_requests']
    pipe.complete_image(first, 'first')
    pipe.complete_image(second, 'second')
    generation = {'image_preparation_run_id': prepared['run_id']}
    initial = pipe.start('image_review', 'initial-batch', **generation)
    abandoned = pipe.call('write', action='abandon_run', project_id='p', run_id=initial['run_id'],
                          conversation='native-chat', reason='改走另一条路线')
    assert abandoned['status'] == 'abandoned'
    again = start_review(pipe, prepared, 'after-abandon', image_request_id=first).get('data')
    assert again['run_id'] != initial['run_id']
    assert again['status'] == 'running'
    with pipe.db.transaction() as db:
        owners = image_review_owners(db, 'p', 'e')
    # 单独发审的图归新建的有效轮次；同一废弃轮里另一张图不再占归属。
    assert owners[first].id == again['run_id']
    assert second not in owners
    round_ids = {row.id: row.status for row in review_runs(pipe.db)}
    assert round_ids[initial['run_id']] == 'abandoned' and round_ids[again['run_id']] == 'running'


def test_abandoned_round_can_be_started_again_with_a_new_number(image_pipeline):
    """叫停后对同一张图重新发审：另起新轮次号建轮，不撞上已废弃的旧轮次。"""
    pipe = image_pipeline
    prepared, _author = pipe.prepare(['S01'])
    first = prepared['documents']['image_requests'][0]
    pipe.complete_image(first, 'first')
    generation = {'image_preparation_run_id': prepared['run_id']}
    initial = pipe.start('image_review', 'initial-single', image_request_id=first, **generation)
    abandoned = pipe.call('write', action='abandon_run', project_id='p', run_id=initial['run_id'],
                          conversation='native-chat', reason='叫停后重新发审')
    assert abandoned['status'] == 'abandoned'
    again = start_review(pipe, prepared, 'after-abandon-same-image', image_request_id=first)['data']
    assert again['run_id'] != initial['run_id'] and again['status'] == 'running'
    with pipe.db.transaction() as db:
        owners = image_review_owners(db, 'p', 'e')
    assert owners[first].id == again['run_id']
    # 之后再按整批开工同一张图：沿用新轮次，不重复建轮。
    reused = start_review(pipe, prepared, 'batch-after-restart')['data']
    assert reused['run_id'] == again['run_id']
    rounds = {row.id: row.status for row in review_runs(pipe.db)}
    assert rounds == {initial['run_id']: 'abandoned', again['run_id']: 'running'}


@pytest.mark.parametrize('single_first', [True, False])
def test_overlapping_single_and_batch_reviews_reuse_the_same_rounds(image_pipeline, single_first):
    """单张与整批切换、部分重叠：重叠的图沿用原轮次，只给新图建一轮，不重复审核。"""
    pipe = image_pipeline
    prepared, _author = pipe.prepare(['S01', 'S02'])
    first, second = prepared['documents']['image_requests']
    pipe.complete_image(first, 'first')
    pipe.complete_image(second, 'second')
    generation = {'image_preparation_run_id': prepared['run_id']}
    if single_first:
        single = pipe.start('image_review', 'single-first', image_request_id=first, **generation)
        batch = pipe.start('image_review', 'batch-after-single', **generation)
        assert batch['review_runs'][1]['run_id'] == single['run_id']
        # 再按单张开工已审核过的图：返回原轮次，不新建。
        repeat = pipe.start('image_review', 'repeat-first', image_request_id=first, **generation)
        assert repeat['run_id'] == single['run_id']
        with pipe.db.transaction() as db:
            owners = image_review_owners(db, 'p', 'e')
        assert owners[first].id == single['run_id']
        assert owners[second].id == batch['run_id']
        assert len(review_runs(pipe.db)) == 2
    else:
        batch = pipe.start('image_review', 'batch-first', **generation)
        # 整批已覆盖两张，再按单张发审同一张：沿用整批轮次，不新建。
        single = pipe.start('image_review', 'single-after-batch', image_request_id=first, **generation)
        assert single['run_id'] == batch['run_id']
        with pipe.db.transaction() as db:
            owners = image_review_owners(db, 'p', 'e')
        assert owners[first].id == batch['run_id'] and owners[second].id == batch['run_id']
        assert len(review_runs(pipe.db)) == 1


def test_rework_with_replaced_image_keeps_one_review_round_and_receipt(image_pipeline):
    """返修换图沿用一轮审核：重出图后续跑原轮次，之后开工返回同一轮和有效旧回执。"""
    pipe = image_pipeline
    prepared, _author = pipe.prepare(['S01'])
    first = prepared['documents']['image_requests'][0]
    pipe.complete_image(first, 'first')
    generation = {'image_preparation_run_id': prepared['run_id']}
    review = pipe.start('image_review', 'review', image_request_id=first, **generation)
    _task, audit_receipt = pipe.verdict(review, issue=True)
    repair = pipe.claim(review)
    checked = {'candidate': {'approved': [], 'waiting': [{'scope': 'S01', 'reason': '返修'}]},
               'resolutions': {repair['issues'][0]['id']: '重出后自检'}, 'self_checked': True}
    pipe.submit(review, repair, checked)
    assert pipe.action(review, 'snapshot')['status'] == 'paused'
    pipe.complete_image(first, 'first-repaired')
    pipe.action(review, 'resume')
    repair = pipe.claim(review)
    assert [item['image']['media_key'] for item in repair['inputs']['replacement_images']] == [
        'first-repaired.png']
    pipe.submit(review, repair, {'candidate': {'approved': [first], 'waiting': []},
                                 'self_checked': True,
                                 'resolutions': {repair['issues'][0]['id']: '已复核修正后的实际成品'}})
    finished = pipe.start('image_review', 'repeat-after-rework', image_request_id=first, **generation)
    assert finished['run_id'] == review['run_id'] and finished['status'] == 'released'
    assert [receipt for receipt in finished['receipts'] if receipt['phase'] == 'production_review'] == [
        audit_receipt]


def test_concurrent_review_starts_create_only_one_round(image_pipeline):
    """两人同时发同一张图的审核：只建一轮，两边拿到同一轮次编号。"""
    pipe = image_pipeline
    prepared, _author = pipe.prepare(['S01'])
    first = prepared['documents']['image_requests'][0]
    pipe.complete_image(first, 'first')

    def launch(index):
        return start_review(pipe, prepared, 'concurrent-%d' % index, image_request_id=first)['data']

    with ThreadPoolExecutor(max_workers=2) as pool:
        views = list(pool.map(launch, (1, 2)))
    assert views[0]['run_id'] == views[1]['run_id']
    assert len(review_runs(pipe.db)) == 1


def test_review_start_without_authorized_preparation_returns_no_round_material(image_pipeline):
    """无权限的会话拿别人的备图轮次开工：被授权校验拦住，不返回轮次资料也不建审核轮。"""
    pipe = image_pipeline
    prepared, _author = pipe.prepare(['S01'])
    first = prepared['documents']['image_requests'][0]
    pipe.complete_image(first, 'first')
    # 当前对话先正常发审，形成一条有效审核轮次。
    reviewed = pipe.start('image_review', 'authorized-review', image_request_id=first,
                          image_preparation_run_id=prepared['run_id'])
    reply = start_review(pipe, prepared, 'stranger-start', image_request_id=first,
                         conversation='other-driver')
    assert reply.get('ok') is not True
    body = json.dumps(reply, ensure_ascii=False)
    assert first not in body and prepared['run_id'] not in body
    assert reviewed['run_id'] not in body
    with pipe.db.transaction() as db:
        owners = image_review_owners(db, 'p', 'e')
    assert owners[first].data['conversation'] == 'native-chat'
    assert len(review_runs(pipe.db)) == 1
