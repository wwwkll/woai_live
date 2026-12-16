"""六位短编号的登记与解析：把对象类型、所属范围和内部编号对应到可转交的短编号。

平台统一用六位大写字母和数字展示项目、集、文档、素材、轮次、任务、交接和回执。
本模块只负责短编号与内部稳定编号的对应，不改写既有对象编号，也不生成业务编号。
"""

import random
import re
import time

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ..database import Database, Entity
from .service import DramaError

# 短编号登记记录固定在现有 entities 表里，行 id 即短编号。
SHORT_CODE_KIND = 'drama_short_code'
CODE_LENGTH = 6
# 去掉 0/O/1/I 等易混字符，统一大写展示。
CODE_ALPHABET = '23456789ABCDEFGHJKMNPQRSTUVWXYZ'
CODE_PATTERN = re.compile('^[%s]{%d}$' % (CODE_ALPHABET, CODE_LENGTH))
# 平台约定的对象类型；调用方也可传其它非空字符串，后续按同一口径登记。
OBJECT_KINDS = ('project', 'episode', 'document', 'asset', 'run', 'task', 'handoff',
                'receipt', 'segment')
# 生成段短编号只对某一轮次、某一版冻结段清单有效：换轮次或清单版本后旧短编号即过期。
SEGMENT_KIND = 'segment'
DEFAULT_MAX_ATTEMPTS = 8


def normalize_code(value):
    """把外部传入的短编号去掉首尾空格并转大写；非字符串返回空串。"""
    return value.strip().upper() if isinstance(value, str) else ''


def is_valid(value):
    """判断是否为合法的六位短编号（归一化后判断）。"""
    return bool(CODE_PATTERN.fullmatch(normalize_code(value)))


def _text(value, label, limit):
    """校验必填文本字段并返回去空格后的值。"""
    if not isinstance(value, str) or not value.strip():
        raise DramaError('INVALID_ARGUMENT', label + '不能为空')
    text = value.strip()
    if len(text) > limit:
        raise DramaError('INVALID_ARGUMENT', label + '最多 %d 字' % limit)
    return text


def _optional_text(value, label, limit):
    """校验可空文本字段；空值按 None 处理。"""
    if value is None:
        return None
    return _text(value, label, limit)


class ShortIds:
    """短编号登记与解析。database 提供事务，rng 和重试次数可在测试中注入。"""

    def __init__(self, database, *, rng=None, max_attempts=DEFAULT_MAX_ATTEMPTS):
        if not isinstance(database, Database):
            raise TypeError('database 必须是 backend.database.Database')
        if not isinstance(max_attempts, int) or isinstance(max_attempts, bool) or max_attempts < 1:
            raise ValueError('max_attempts 必须是正整数')
        self.database = database
        self.rng = rng if rng is not None else random.Random()
        self.max_attempts = max_attempts

    @staticmethod
    def is_valid(value):
        """判断是否为合法的六位短编号（归一化后判断）。"""
        return is_valid(value)

    def code_for(self, db, kind, target_id, *, scope=None):
        """取对象已有短编号；没有则分配一个并登记。

        同一对象以（对象类型、内部编号、所属范围）识别，已有编号时原样返回，
        不再生成新编号。登记行 id 唯一；碰撞时重试，重试耗尽抛 CONFLICT。
        scope 为所属范围（如项目编号），根级对象可传 None。
        """
        kind = _text(kind, '对象类型', 40)
        target_id = _text(target_id, '内部编号', 64)
        scope = _optional_text(scope, '所属范围', 64)
        existing = self._find(db, kind, target_id, scope)
        if existing is not None:
            return existing
        for _ in range(self.max_attempts):
            code = self._generate()
            if db.get(Entity, code) is not None:
                continue
            try:
                # 用保存点隔离单次登记：主键冲突只回滚本次尝试，不影响外层事务。
                with db.begin_nested():
                    Database.add(db, SHORT_CODE_KIND,
                                 {'kind': kind, 'target_id': target_id, 'at': time.time()},
                                 status='active', parent=scope, id=code)
                return code
            except IntegrityError:
                continue
        raise DramaError('CONFLICT', '短编号分配冲突，请稍后重试', 409)

    def codes_for(self, db, items):
        """批量取/分配短编号。items 为 [(对象类型, 内部编号, 所属范围)]，返回按原三元组索引的映射。"""
        result = {}
        for item in items:
            if not isinstance(item, (tuple, list)) or len(item) != 3:
                raise DramaError('INVALID_ARGUMENT', '批量编号的每一项须为（对象类型、内部编号、所属范围）')
            kind, target_id, scope = item
            key = (kind, target_id, scope)
            if key not in result:
                result[key] = self.code_for(db, kind, target_id, scope=scope)
        return result

    def code_for_segment(self, db, run_id, segment_list_version, segment_id):
        """为某一轮次某一版冻结段清单里的生成段取回或分配短编号。

        短编号只在该轮次与清单版本内有效；清单版本变化后旧短编号仍然保留但不再解析，
        避免上一版清单的段号被静默套到新一版。同一段重复取号稳定返回原编号。
        """
        run_id = _text(run_id, '轮次编号', 64)
        version = _text(segment_list_version, '段清单版本', 64)
        segment_id = _text(segment_id, '生成段编号', 64)
        existing = self._find_segment(db, run_id, version, segment_id)
        if existing is not None:
            return existing
        for _ in range(self.max_attempts):
            code = self._generate()
            if db.get(Entity, code) is not None:
                continue
            try:
                # 保存点隔离单次登记，主键碰撞只回滚本次尝试。
                with db.begin_nested():
                    Database.add(db, SHORT_CODE_KIND,
                                 {'kind': SEGMENT_KIND, 'target_id': segment_id,
                                  'run_id': run_id, 'segment_list_version': version,
                                  'at': time.time()},
                                 status='active', parent=run_id, id=code)
                return code
            except IntegrityError:
                continue
        raise DramaError('CONFLICT', '短编号分配冲突，请稍后重试', 409)

    def segment_codes(self, db, run_id, segment_list_version, segment_ids):
        """批量取/分配段短编号，返回 {完整段编号: 短编号}，与逐个分配结果一致。"""
        result = {}
        for segment_id in segment_ids or []:
            if segment_id not in result:
                result[segment_id] = self.code_for_segment(db, run_id, segment_list_version,
                                                           segment_id)
        return result

    def lookup_segment(self, db, code):
        """按短编号查生成段登记；不是生成段短编号、未登记或已失效返回 None。"""
        record = self.lookup(db, code)
        if record is None or record['kind'] != SEGMENT_KIND:
            return None
        row = db.get(Entity, record['code'])
        data = (row.data or {}) if row is not None else {}
        return {**record, 'run_id': data.get('run_id'),
                'segment_list_version': data.get('segment_list_version')}

    def resolve_segment(self, db, code, *, run_id, segment_list_version):
        """把生成段短编号解析成完整段编号；只在本轮次本轮清单版本内有效。

        编号不存在、不是生成段短编号抛 NOT_FOUND；属于其他轮次或旧清单版本抛
        SCOPE_MISMATCH，并带出该编号实际所属的轮次与清单版本，便于调用方提示重新选择。
        """
        record = self.lookup_segment(db, code)
        if record is None:
            raise DramaError('NOT_FOUND', '短编号不存在或已移除', 404)
        if record.get('run_id') != run_id or \
                record.get('segment_list_version') != segment_list_version:
            raise DramaError('SCOPE_MISMATCH',
                             '短编号属于另一轮次或另一版段清单，请按本轮清单重新选择',
                             409,
                             extra={'reason_code': 'SEGMENT_CODE_EXPIRED',
                                    'code_run_id': record.get('run_id'),
                                    'code_segment_list_version':
                                        record.get('segment_list_version'),
                                    'run_id': run_id,
                                    'segment_list_version': segment_list_version,
                                    'next_action': '按本轮下发的段清单重新填写，或改填完整段编号'})
        return record['target_id']

    def lookup(self, db, code):
        """归一化后查登记记录；格式不合法、未登记或已失效返回 None。"""
        text = normalize_code(code)
        if not CODE_PATTERN.fullmatch(text):
            return None
        row = db.get(Entity, text)
        if row is None or row.kind != SHORT_CODE_KIND or row.status != 'active':
            return None
        data = row.data or {}
        return {'code': row.id, 'kind': data.get('kind'), 'target_id': data.get('target_id'),
                'scope': row.parent, 'at': data.get('at'), 'status': row.status}

    def resolve(self, db, code, *, kind=None, scope=None):
        """把短编号解析成内部编号；只返回目标编号，不返回对象详情。

        编号不存在或已失效抛 NOT_FOUND；传入对象类型或所属范围与登记不符时抛 SCOPE_MISMATCH。
        kind、scope 为 None 时不做对应校验。
        """
        record = self.lookup(db, code)
        if record is None:
            raise DramaError('NOT_FOUND', '编号不存在或已移除', 404)
        if kind is not None and record['kind'] != kind:
            raise DramaError('SCOPE_MISMATCH', '编号与指定对象类型不符', 409)
        if scope is not None and record['scope'] != scope:
            raise DramaError('SCOPE_MISMATCH', '编号与指定所属范围不符', 409)
        return record['target_id']

    def _find(self, db, kind, target_id, scope):
        """按（对象类型、内部编号、所属范围）找现有有效登记，返回短编号或 None。"""
        parent = Entity.parent.is_(None) if scope is None else Entity.parent == scope
        rows = db.scalars(select(Entity).where(Entity.kind == SHORT_CODE_KIND,
                                               Entity.status == 'active', parent)
                          .order_by(Entity.created, Entity.id))
        for row in rows:
            data = row.data or {}
            if data.get('kind') == kind and data.get('target_id') == target_id:
                return row.id
        return None

    def _find_segment(self, db, run_id, segment_list_version, segment_id):
        """按（轮次、清单版本、段编号）找现有有效段短编号登记。"""
        rows = db.scalars(select(Entity).where(Entity.kind == SHORT_CODE_KIND,
                                               Entity.status == 'active',
                                               Entity.parent == run_id)
                          .order_by(Entity.created, Entity.id))
        for row in rows:
            data = row.data or {}
            if (data.get('kind') == SEGMENT_KIND and data.get('target_id') == segment_id
                    and data.get('run_id') == run_id
                    and data.get('segment_list_version') == segment_list_version):
                return row.id
        return None

    def _generate(self):
        """按注入的随机源生成一个六位短编号；随机源可以是 random.Random 或返回 0..1 的可调用对象。"""
        if hasattr(self.rng, 'choice'):
            return ''.join(self.rng.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        size = len(CODE_ALPHABET)
        return ''.join(CODE_ALPHABET[min(size - 1, max(0, int(self.rng() * size)))]
                       for _ in range(CODE_LENGTH))
