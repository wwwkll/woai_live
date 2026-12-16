"""六位短编号登记与解析的隔离测试；用内存 SQLite，不连接真实数据库。"""

import random

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, Database, Entity
from backend.drama.service import DramaError
from backend.drama.short_ids import (CODE_ALPHABET, SHORT_CODE_KIND, ShortIds, is_valid,
                                     normalize_code)


def make_database():
    """按生产 Database 的同一套表结构建内存库，只注入工厂，不走真实配置。"""
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    return database


class ScriptedRandom:
    """按给定字符下标依次取字符，用来制造可预期的编号和碰撞。"""

    def __init__(self, indices):
        self.indices = list(indices)

    def choice(self, alphabet):
        return alphabet[self.indices.pop(0)]


class FloatRandom:
    """持续返回固定 0..1 数值的可调用随机源。"""

    def __init__(self, value=0.0):
        self.value = value

    def __call__(self):
        return self.value


def assert_code_shape(code):
    assert isinstance(code, str) and len(code) == 6
    assert is_valid(code)
    assert set(code) <= set(CODE_ALPHABET)
    assert not set(code) & set('01OI')


def test_same_object_keeps_code_and_different_objects_get_unique_codes():
    database = make_database()
    short = ShortIds(database, rng=random.Random(7))
    with database.transaction() as db:
        first = short.code_for(db, 'project', 'p1')
        again = short.code_for(db, 'project', 'p1')
        other = short.code_for(db, 'project', 'p2')
        scoped = short.code_for(db, 'document', 'd1', scope='p1')

        assert_code_shape(first)
        assert first == again
        assert first != other != scoped
        # 换一个随机源和实例，仍返回同一对象已登记的编号。
        assert ShortIds(database, rng=random.Random(99)).code_for(db, 'project', 'p1') == first


def test_scope_is_part_of_object_identity():
    database = make_database()
    short = ShortIds(database, rng=random.Random(3))
    with database.transaction() as db:
        root = short.code_for(db, 'task', 't1')
        scoped = short.code_for(db, 'task', 't1', scope='p9')
        assert root != scoped
        assert short.resolve(db, root, kind='task') == 't1'
        assert short.resolve(db, scoped, kind='task', scope='p9') == 't1'


def test_collision_retries_with_scripted_random_source():
    database = make_database()
    with database.transaction() as db:
        Database.add(db, SHORT_CODE_KIND, {'kind': 'project', 'target_id': 'used', 'at': 0.0},
                     status='active', id='222222')
        short = ShortIds(database, rng=ScriptedRandom([0] * 6 + [1] * 6), max_attempts=8)
        code = short.code_for(db, 'project', 'fresh')
        assert code == '333333'
        assert short.lookup(db, '222222')['target_id'] == 'used'


def test_collision_retries_with_callable_random_source():
    database = make_database()
    with database.transaction() as db:
        Database.add(db, SHORT_CODE_KIND, {'kind': 'project', 'target_id': 'used', 'at': 0.0},
                     status='active', id='222222')
        values = iter([0.0] * 6 + [0.05] * 6)
        short = ShortIds(database, rng=lambda: next(values), max_attempts=8)
        assert short.code_for(db, 'project', 'fresh') == '333333'


def test_retry_exhaustion_raises_conflict_and_leaves_no_record():
    database = make_database()
    with database.transaction() as db:
        Database.add(db, SHORT_CODE_KIND, {'kind': 'project', 'target_id': 'used', 'at': 0.0},
                     status='active', id='222222')
        short = ShortIds(database, rng=FloatRandom(0.0), max_attempts=4)
        with pytest.raises(DramaError) as error:
            short.code_for(db, 'project', 'fresh')
        assert error.value.code == 'CONFLICT'
        assert db.get(Entity, '222222').data['target_id'] == 'used'
        # 每次碰撞都回滚了保存点，未留下其它登记行。
        rows = [row for row in db.query(Entity).all() if row.kind == SHORT_CODE_KIND]
        assert len(rows) == 1


def test_lookup_normalizes_and_rejects_bad_format():
    database = make_database()
    short = ShortIds(database, rng=random.Random(11))
    with database.transaction() as db:
        code = short.code_for(db, 'episode', 'e1', scope='p1')
        record = short.lookup(db, '  %s  ' % code.lower())
        assert record == {'code': code, 'kind': 'episode', 'target_id': 'e1', 'scope': 'p1',
                          'at': record['at'], 'status': 'active'}
        assert record['at'] is not None
        # 格式不合法（长度、易混字符、非字符串）一律返回 None。
        for value in ('ABCDE', 'ABCDEFG', '0ABCDE', 'OABCDE', '1ABCDE', 'IABCDE', '', None, 123):
            assert short.lookup(db, value) is None
        assert normalize_code(' k7m4q9 ') == 'K7M4Q9'
        assert not is_valid('K7M4Q1')


def test_resolve_reports_missing_type_and_scope():
    database = make_database()
    short = ShortIds(database, rng=random.Random(5))
    with database.transaction() as db:
        code = short.code_for(db, 'asset', 'a1', scope='p1')

        for value in ('ZZZZZZ', 'K7M4Q1', 'legacy-long-id-0001', None):
            with pytest.raises(DramaError) as error:
                short.resolve(db, value)
            assert error.value.code == 'NOT_FOUND'
            assert error.value.status == 404

        with pytest.raises(DramaError) as error:
            short.resolve(db, code, kind='document')
        assert error.value.code == 'SCOPE_MISMATCH'
        assert error.value.status == 409

        with pytest.raises(DramaError) as error:
            short.resolve(db, code, scope='p2')
        assert error.value.code == 'SCOPE_MISMATCH'

        assert short.resolve(db, code) == 'a1'
        assert short.resolve(db, code, kind='asset', scope='p1') == 'a1'


def test_inactive_registration_is_not_resolvable():
    database = make_database()
    short = ShortIds(database, rng=random.Random(13))
    with database.transaction() as db:
        code = short.code_for(db, 'handoff', 'h1')
        row = db.get(Entity, code)
        database.change(row, status='deleted')
        assert short.lookup(db, code) is None
        with pytest.raises(DramaError) as error:
            short.resolve(db, code)
        assert error.value.code == 'NOT_FOUND'


def test_code_for_rejects_empty_kind_and_target():
    database = make_database()
    short = ShortIds(database, rng=random.Random(17))
    with database.transaction() as db:
        for args in (('', 'p1'), ('project', ''), (None, 'p1'), ('project', None)):
            with pytest.raises(DramaError) as error:
                short.code_for(db, *args)
            assert error.value.code == 'INVALID_ARGUMENT'
        with pytest.raises(DramaError) as error:
            short.code_for(db, 'project', 'p1', scope='')
        assert error.value.code == 'INVALID_ARGUMENT'


def test_legacy_long_ids_are_not_rewritten():
    database = make_database()
    legacy_id = 'legacy-document-0001'
    short = ShortIds(database, rng=random.Random(19))
    with database.transaction() as db:
        Database.add(db, 'drama_document', {'title': '历史稿'}, id=legacy_id, parent='p1')
        before = db.get(Entity, legacy_id)
        assert before.version == 1 and before.id == legacy_id

        code = short.code_for(db, 'document', legacy_id, scope='p1')
        assert code != legacy_id and is_valid(code)
        # 原对象行和长编号保持有效，短编号只是另建一条对应关系。
        after = db.get(Entity, legacy_id)
        assert after.id == legacy_id and after.version == 1
        assert short.resolve(db, code) == legacy_id
        # 历史长编号本身不按六位短编号解析，交由调用方继续按原编号处理。
        with pytest.raises(DramaError) as error:
            short.resolve(db, legacy_id)
        assert error.value.code == 'NOT_FOUND'


def test_batch_allocation_matches_one_by_one():
    items = [('project', 'p1', None), ('episode', 'e1', 'p1'), ('document', 'd1', 'e1')]

    sequential_db = make_database()
    with sequential_db.transaction() as db:
        sequential = ShortIds(sequential_db, rng=random.Random(42))
        one_by_one = {item: sequential.code_for(db, item[0], item[1], scope=item[2])
                      for item in items}

    batch_db = make_database()
    with batch_db.transaction() as db:
        batch = ShortIds(batch_db, rng=random.Random(42))
        assert batch.codes_for(db, items) == one_by_one

    with batch_db.transaction() as db:
        # 批量接口对已登记对象同样返回原编号。
        assert ShortIds(batch_db, rng=random.Random(1)).codes_for(db, items) == one_by_one
        for code in one_by_one.values():
            assert_code_shape(code)


def test_segment_codes_are_scoped_by_run_and_list_version():
    """生成段短编号按轮次与清单版本唯一：同一段另一版本另发一个，旧版本编号不串用。"""
    database = make_database()
    short = ShortIds(database, rng=random.Random(23))
    segment = '12bc0df9fc0e4f38866f72bfbd6fb3d3'
    with database.transaction() as db:
        code = short.code_for_segment(db, 'run-1', 'version-a', segment)
        assert_code_shape(code)
        assert short.code_for_segment(db, 'run-1', 'version-a', segment) == code
        other_version = short.code_for_segment(db, 'run-1', 'version-b', segment)
        other_run = short.code_for_segment(db, 'run-2', 'version-a', segment)
        assert len({code, other_version, other_run}) == 3

        record = short.lookup_segment(db, ' %s ' % code.lower())
        assert record['target_id'] == segment
        assert record['run_id'] == 'run-1' and record['segment_list_version'] == 'version-a'
        assert short.resolve_segment(db, code, run_id='run-1',
                                     segment_list_version='version-a') == segment
        # 换清单版本或换轮次解析都按过期处理，并带出编号实际所属范围。
        for run_id, version in (('run-1', 'version-b'), ('run-2', 'version-a')):
            with pytest.raises(DramaError) as error:
                short.resolve_segment(db, code, run_id=run_id,
                                      segment_list_version=version)
            assert error.value.code == 'SCOPE_MISMATCH'
            assert error.value.status == 409
            assert error.value.extra['reason_code'] == 'SEGMENT_CODE_EXPIRED'
            assert error.value.extra['code_segment_list_version'] == 'version-a'


def test_segment_lookup_ignores_non_segment_codes():
    """普通对象短编号不能当段短编号用；未登记或已失效同样不可解析。"""
    database = make_database()
    short = ShortIds(database, rng=random.Random(29))
    with database.transaction() as db:
        project_code = short.code_for(db, 'project', 'p1')
        assert short.lookup_segment(db, project_code) is None
        with pytest.raises(DramaError) as error:
            short.resolve_segment(db, project_code, run_id='run-1',
                                  segment_list_version='version-a')
        assert error.value.code == 'NOT_FOUND'
        with pytest.raises(DramaError) as error:
            short.resolve_segment(db, 'ZZZZZZ', run_id='run-1',
                                  segment_list_version='version-a')
        assert error.value.code == 'NOT_FOUND'


def test_segment_batch_codes_match_single_allocation():
    """批量段短编号与逐个取号一致；同一段重复出现只分配一次。"""
    database = make_database()
    segments = ['seg-a', 'seg-b', 'seg-a']
    with database.transaction() as db:
        batch = ShortIds(database, rng=random.Random(31)).segment_codes(
            db, 'run-1', 'version-a', segments)
        single = ShortIds(database, rng=random.Random(1)).code_for_segment(
            db, 'run-1', 'version-a', 'seg-a')
        assert set(batch) == {'seg-a', 'seg-b'}
        assert batch['seg-a'] == single
        assert_code_shape(batch['seg-a']) and assert_code_shape(batch['seg-b'])

