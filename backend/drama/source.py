"""项目原文多文档、按行引用、改编进度与创作任务读取记录。

原文正文以不可变版本保存，按 UTF-8/LF 的真实换行计算 1 基行号；范围读取只返回
请求区间，不把整篇长文塞进上下文。每集来源分开记录主要改编与上下文回查，
读取记录只在平台查询成功返回时追加，不轮询数据库。
"""
import hashlib
from datetime import datetime, timedelta, timezone

from ..database import Entity, dump, uid
from .service import DramaError, DramaService, alive, now_iso

TZ = timezone(timedelta(hours=8))
SOURCE_KIND = 'drama_source_document'
REF_KIND = 'drama_source_ref'
TASK_KIND = 'drama_creation_task'
READ_KIND = 'drama_read_record'
PURPOSES = ('main', 'context')
PURPOSE_LABELS = {'main': '主要改编', 'context': '上下文回查'}
STAGES = ('写剧本', '导演设计', '转分镜', '写提示词')
STAGE_DOC_TYPES = {'写剧本': 'script', '导演设计': 'director_design',
                   '转分镜': 'storyboard', '写提示词': 'prompt'}
TASK_STATUS = ('active', 'completed', 'cancelled')
MAX_RANGES = 50


def _project(service, db, project_id):
    row = db.get(Entity, project_id)
    if row is None or row.kind != 'drama_project' or row.status == 'deleted':
        raise DramaError('NOT_FOUND', '项目不存在', 404)
    return row


def _stage_document(database, db, episode_id, dtype):
    """取本集当前采用的最新阶段文档；已删除或已归档的不算。"""
    rows = [row for row in database.list(db, 'drama_document', episode_id)
            if row.status not in ('deleted', 'archived')
            and not row.data.get('archived')
            and row.data.get('type') == dtype]
    rows.sort(key=lambda row: (row.data.get('revision') or 0, row.updated))
    return rows[-1] if rows else None


def normalize_text(value):
    return str(value or '').replace('\r\n', '\n').replace('\r', '\n')


def line_count(text):
    return len(text.split('\n')) if text else 0


def sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _lines(text):
    return text.split('\n') if text else []


def range_text(text, start, end):
    """返回 1 基闭区间文本。"""
    lines = _lines(text)
    return '\n'.join(lines[start - 1:end])


def _int(value, field, minimum=1, maximum=None):
    if isinstance(value, bool) or not isinstance(value, int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise DramaError('INVALID_ARGUMENT', field + ' 必须是整数',
                             field=field) from None
    if value < minimum or (maximum is not None and value > maximum):
        suffix = '～%d' % maximum if maximum is not None else '以上'
        raise DramaError('INVALID_ARGUMENT', '%s 必须是%s的整数' % (field, suffix),
                         field=field)
    return value


def _episode_bounds(start, end):
    """原文覆盖集范围：两个都空表示未登记，只填一个或顺序颠倒都拒绝。"""
    if start in (None, '') and end in (None, ''):
        return None, None
    if start in (None, '') or end in (None, ''):
        raise DramaError('INVALID_ARGUMENT', '起始集与结束集必须同时填写',
                         field='episode_start')
    start = _int(start, 'episode_start')
    end = _int(end, 'episode_end')
    if start > end:
        raise DramaError('INVALID_ARGUMENT', '起始集不能大于结束集', field='episode_start')
    return start, end


def _chapter_positions(lines, chapters):
    """章节标题在正文中的首次出现行；没有可定位标题时不推断。"""
    marks = []
    for item in chapters or []:
        title = str((item or {}).get('title') or '').strip()
        if not title:
            continue
        for number, line in enumerate(lines, 1):
            if title in line:
                marks.append((number, title))
                break
    marks.sort()
    return marks


def _chapter_at(marks, line_no):
    current = ''
    for number, title in marks:
        if number > line_no:
            break
        current = title
    return current


class SourceService:
    def __init__(self, service):
        self.service = service
        self.db = service.db
        self.limit = int((service.config.get('drama') or {}).get('source_max_chars', 2000000))

    # ------------------------------------------------------------ 原文文档
    def summary(self, row):
        data = row.data
        return {'id': row.id, 'project_id': data.get('project_id'), 'title': data.get('title'),
                'order': data.get('order') or 0, 'revision': data.get('revision') or 1,
                'line_count': data.get('line_count') or 0,
                'chars': len(data.get('body') or ''),
                'chapters': data.get('chapters') or [],
                'episode_start': data.get('episode_start'),
                'episode_end': data.get('episode_end'),
                'version_no': data.get('version_no') or 0,
                'updated_at': data.get('updated_at') or now_iso(),
                'status': row.status, 'version': row.version}

    def list_documents(self, db, project_id):
        _project(self.service, db, project_id)
        rows = [row for row in self.db.list(db, SOURCE_KIND, project_id)
                if row.status != 'deleted']
        rows.sort(key=lambda row: (row.data.get('order') or 0, row.created, row.id))
        return [self.summary(row) for row in rows]

    def search_text(self, db, project_id, matcher, source_ids=None, line_start=None,
                    line_end=None, episode=None, context_lines=0, title_contains='',
                    hit_limit=2000):
        """在项目原文正文中按行检索；多份原文分别返回，不跨文件合并。

        集号筛选依赖每份原文登记的开始集与结束集；未登记的文件不参与集号检索，
        并在返回中计入 skipped_no_range，调用方可据此判断是否真的没有内容。
        """
        from ..text_search import with_context
        _project(self.service, db, project_id)
        wanted = [str(item).strip() for item in (source_ids or [])
                  if str(item or '').strip()]
        rows = [row for row in self.db.list(db, SOURCE_KIND, project_id)
                if row.status != 'deleted']
        rows.sort(key=lambda row: (row.data.get('order') or 0, row.created, row.id))
        if wanted:
            rows = [row for row in rows if row.id in wanted]
        missing = [sid for sid in wanted if all(row.id != sid for row in rows)]
        start = _int(line_start, 'line_start') if line_start is not None else None
        end = _int(line_end, 'line_end') if line_end is not None else None
        if (start is None) != (end is None):
            raise DramaError('INVALID_ARGUMENT', '行号范围必须同时提供起止行',
                             field='line_start')
        if start is not None and start > end:
            raise DramaError('INVALID_ARGUMENT', '起始行不能大于结束行', field='line_start')
        target_episode = _int(episode, 'episode') if episode is not None else None
        needle = str(title_contains or '').lower()
        groups, total, scanned_docs, scanned_lines = [], 0, 0, 0
        skipped_no_range, truncated = 0, False
        for row in rows:
            data = row.data
            title = data.get('title') or ''
            if needle and needle not in str(title).lower():
                continue
            ep_start, ep_end = data.get('episode_start'), data.get('episode_end')
            if target_episode is not None:
                if ep_start is None or ep_end is None:
                    skipped_no_range += 1
                    continue
                if not (ep_start <= target_episode <= ep_end):
                    continue
            body = data.get('body') or ''
            lines = body.split('\n')
            scanned_docs += 1
            scanned_lines += len(lines)
            marks = _chapter_positions(lines, data.get('chapters') or [])
            hits = []
            for item in matcher.lines(body):
                number = item['line_no']
                if start is not None and (number < start or number > end):
                    continue
                hits.append({**item, 'chapter': _chapter_at(marks, number)})
            if not hits:
                continue
            remaining = hit_limit - total
            if remaining <= 0:
                truncated = True
                break
            if len(hits) > remaining:
                hits = hits[:remaining]
                truncated = True
            with_context(body, hits, context_lines)
            total += len(hits)
            groups.append({
                'id': row.id, 'title': title, 'revision': data.get('revision') or 1,
                'order': data.get('order') or 0, 'line_count': data.get('line_count') or 0,
                'episode_start': ep_start, 'episode_end': ep_end,
                'chapters': data.get('chapters') or [], 'hits': hits})
        reason = ''
        if not groups:
            if wanted and not rows:
                reason = 'source_not_found'
            elif target_episode is not None and rows and skipped_no_range == len(rows):
                reason = 'episode_range_missing'
            elif rows:
                reason = 'no_match'
            else:
                reason = 'project_has_no_source'
        return {'project_id': project_id, 'groups': groups, 'total': total,
                'scanned': {'source_document': scanned_docs, 'source_lines': scanned_lines},
                'skipped_no_range': skipped_no_range, 'not_found': missing,
                'empty_reason': reason, 'truncated': truncated}

    def _source(self, db, source_id):
        row = db.get(Entity, source_id)
        if row is None or row.kind != SOURCE_KIND or row.status == 'deleted':
            raise DramaError('NOT_FOUND', '原文文档不存在', 404)
        return row

    def create_document(self, db, project_id, payload):
        _project(self.service, db, project_id)
        title = str(payload.get('title') or '').strip()[:120] or '未命名原文'
        body = normalize_text(payload.get('body') or payload.get('content') or '')
        self._check_size(body)
        rows = [row for row in self.db.list(db, SOURCE_KIND, project_id)
                if row.status != 'deleted']
        number = max([int(row.data.get('order') or 0) for row in rows] or [0]) + 1
        episode_start, episode_end = _episode_bounds(payload.get('episode_start'),
                                                     payload.get('episode_end'))
        version = {'v': 1, 'time': now_iso(), 'body': body,
                   'line_count': line_count(body), 'sha256': sha256(body)}
        row = self.db.add(db, SOURCE_KIND, {
            'project_id': project_id, 'title': title,
            'order': payload.get('order') or number,
            'episode_start': episode_start, 'episode_end': episode_end,
            'body': body, 'revision': 1, 'version_no': 1,
            'line_count': version['line_count'], 'encoding': 'UTF-8', 'eol': 'LF',
            'chapters': payload.get('chapters') or [],
            'notes': str(payload.get('notes') or '')[:2000],
            'versions': [version], 'updated_at': now_iso(),
        }, 'active', parent=project_id)
        return self.summary(row)

    def create_from_upload(self, db, project_id, title, stream, filename=''):
        """原文专用文件导入：分块读取并在超限时中止，不沿用短文档 1MB 上限。"""
        _project(self.service, db, project_id)
        chunks = []
        total = 0
        byte_limit = self.limit * 4
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > byte_limit:
                raise DramaError('SOURCE_TOO_LARGE',
                                 '原文文件超过当前导入上限，未写入；请拆分文件或调整部署上限',
                                 extra={'limit': self.limit})
            chunks.append(chunk)
        raw = b''.join(chunks)
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            try:
                text = raw.decode('gb18030')
            except UnicodeDecodeError:
                raise DramaError('SOURCE_ENCODING',
                                 '原文必须是 UTF-8 或 GB18030 编码；未写入任何内容') from None
        name = str(filename or '').rsplit('/', 1)[-1].rsplit('\\', 1)[-1]
        return self.create_document(db, project_id, {
            'title': title or name or '未命名原文', 'body': text,
        })

    def document_detail(self, db, source_id, include_body=False, revision=None):
        row = self._source(db, source_id)
        data = self.summary(row)
        data['versions'] = [{key: item[key] for key in ('v', 'time', 'line_count', 'sha256')}
                            for item in (row.data.get('versions') or [])]
        data['notes'] = row.data.get('notes') or ''
        if include_body:
            body = self._body(row, revision)
            data['body'] = body
            data['body_revision'] = revision or row.data.get('revision') or 1
        return data

    def _body(self, row, revision=None):
        if revision in (None, '', row.data.get('revision')):
            return row.data.get('body') or ''
        target = next((item for item in (row.data.get('versions') or [])
                       if item.get('v') == revision), None)
        if target is None:
            raise DramaError('NOT_FOUND', '原文版本不存在', 404)
        return target.get('body') or ''

    def read_range(self, db, source_id, start, end=None, revision=None):
        row = self._source(db, source_id)
        body = self._body(row, revision)
        total = line_count(body)
        start = _int(start, 'start')
        end = _int(end, 'end') if end is not None else min(total, start + 199)
        if start > total:
            raise DramaError('SOURCE_RANGE_INVALID',
                             '起始行 %d 超过文档总行数 %d' % (start, total),
                             field='start', extra={'total_lines': total})
        if end < start:
            raise DramaError('SOURCE_RANGE_INVALID', '结束行必须不早于起始行',
                             field='end')
        actual_end = min(end, total)
        text = range_text(body, start, actual_end)
        return {
            'document_id': row.id, 'title': row.data.get('title'),
            'revision': revision or row.data.get('revision') or 1,
            'total_lines': total, 'requested_start': start, 'requested_end': end,
            'start': start, 'end': actual_end, 'lines': actual_end - start + 1,
            'truncated': actual_end < end, 'at_end': actual_end >= total,
            'next_start': actual_end + 1 if actual_end < total else None,
            'content': text, 'sha256': sha256(text),
        }

    def _check_size(self, body):
        if len(body) > self.limit:
            raise DramaError('SOURCE_TOO_LARGE',
                             '原文超过当前导入上限 %d 字，未写入；请拆分文档或调整部署上限'
                             % self.limit, extra={'limit': self.limit, 'chars': len(body)})

    def update_document(self, db, source_id, payload):
        row = self._source(db, source_id)
        data = {**row.data}
        for key in ('title', 'chapters', 'notes'):
            if key in payload:
                data[key] = payload[key]
        if 'order' in payload:
            data['order'] = _int(payload.get('order'), 'order', minimum=0)
        if 'episode_start' in payload or 'episode_end' in payload:
            start = payload.get('episode_start') if 'episode_start' in payload else data.get(
                'episode_start')
            end = payload.get('episode_end') if 'episode_end' in payload else data.get(
                'episode_end')
            data['episode_start'], data['episode_end'] = _episode_bounds(start, end)
        data['updated_at'] = now_iso()
        self.db.change(row, data, row.status)
        return self.summary(row)

    def apply_text(self, db, source_id, payload):
        """追加、插入或整篇替换正文；版本化保存并核对旧引用区间是否仍成立。"""
        row = self._source(db, source_id)
        if payload.get('version') is not None and int(payload['version']) != row.version:
            raise DramaError('VERSION_CONFLICT', '原文已被修改，请刷新后重试', 409)
        if payload.get('revision') is not None and int(payload['revision']) != int(
                row.data.get('revision') or 1):
            raise DramaError('REVISION_CONFLICT', '原文版本已变化，请刷新后重试', 409)
        text = normalize_text(payload.get('body') or payload.get('content') or '')
        if not text.strip():
            raise DramaError('INVALID_ARGUMENT', '正文不能为空', field='body')
        existing = row.data.get('body') or ''
        mode = payload.get('mode') or 'append'
        if mode == 'append':
            # 尾部追加保持旧行号不变；缺少换行时补一个，避免把新内容粘到最后一行。
            separator = '' if not existing or existing.endswith('\n') or text.startswith('\n') else '\n'
            body = existing + separator + text
        elif mode == 'replace':
            body = text
        elif mode == 'insert':
            at_line = _int(payload.get('at_line'), 'at_line')
            lines = _lines(existing)
            if at_line > len(lines) + 1:
                raise DramaError('SOURCE_RANGE_INVALID', '插入行超过文档范围',
                                 field='at_line')
            lines[at_line - 1:at_line - 1] = _lines(text)
            body = '\n'.join(lines)
        else:
            raise DramaError('INVALID_ARGUMENT', 'mode 只能是 append、insert 或 replace',
                             field='mode')
        self._check_size(body)
        old_revision = row.data.get('revision') or 1
        old_body = existing
        versions = list(row.data.get('versions') or [])
        number = max([item.get('v', 0) for item in versions] or [0]) + 1
        versions.append({'v': number, 'time': now_iso(), 'body': body,
                         'line_count': line_count(body), 'sha256': sha256(body)})
        data = {**row.data, 'body': body, 'revision': old_revision + 1,
                'version_no': number, 'line_count': line_count(body),
                'versions': versions, 'updated_at': now_iso(),
                'body_sha256': sha256(body)}
        self.db.change(row, data, row.status)
        invalidated = self._check_refs(db, row.id, old_body, body)
        return {**self.summary(row), 'invalidated_refs': invalidated,
                'old_revision': old_revision}

    def revisions(self, db, source_id):
        row = self._source(db, source_id)
        return {'document_id': row.id,
                'revisions': [{key: item[key] for key in ('v', 'time', 'line_count', 'sha256')}
                              for item in (row.data.get('versions') or [])]}

    def delete_document(self, db, source_id):
        row = self._source(db, source_id)
        refs = [item for item in self.db.list(db, REF_KIND)
                if item.status != 'deleted' and item.data.get('document_id') == row.id]
        if refs:
            raise DramaError('SOURCE_IN_USE', '该原文已被分集引用，请先解除来源引用', 409)
        self.db.change(row, {**row.data, 'deleted_at': now_iso()}, 'deleted')
        return {'id': row.id, 'deleted': True}

    # ------------------------------------------------------------ 每集来源
    def _check_refs(self, db, document_id, old_body, new_body):
        """比较引用区间在变更前后的文本；内容不变不失效，变化只标待复核。"""
        invalidated = []
        for row in self.db.list(db, REF_KIND):
            if row.status == 'deleted' or row.data.get('document_id') != document_id:
                continue
            data = {**row.data}
            changed = False
            hashes = []
            for item in data.get('ranges') or []:
                start, end = int(item.get('start') or 0), int(item.get('end') or 0)
                before = range_text(old_body, start, end)
                after = range_text(new_body, start, end)
                hashes.append({'start': start, 'end': end, 'sha256': sha256(after),
                               'changed': before != after})
                changed = changed or before != after
            data['range_hashes'] = hashes
            if changed and not data.get('stale'):
                data.update({'stale': True, 'stale_at': now_iso(),
                             'stale_reason': '原文引用区间内容已变化，请重新核对来源与行号'})
                invalidated.append(row.id)
            self.db.change(row, data, row.status)
        return invalidated

    def save_ref(self, db, episode_id, payload):
        episode = db.get(Entity, episode_id)
        if episode is None or episode.kind != 'drama_episode' or episode.status == 'deleted':
            raise DramaError('NOT_FOUND', '集不存在', 404)
        project_id = episode.parent
        document_id = str(payload.get('document_id') or '')
        document = self._source(db, document_id)
        if document.data.get('project_id') != project_id:
            raise DramaError('SCOPE_MISMATCH', '原文文档不属于当前项目')
        revision = _int(payload.get('revision') or document.data.get('revision') or 1,
                        'revision')
        body = self._body(document, revision)
        total = line_count(body)
        raw_ranges = payload.get('ranges') or []
        if not isinstance(raw_ranges, list) or not raw_ranges:
            raise DramaError('INVALID_ARGUMENT', '请至少填写一个起止行范围',
                             field='ranges')
        if len(raw_ranges) > MAX_RANGES:
            raise DramaError('INVALID_ARGUMENT', '单次最多登记 %d 个范围' % MAX_RANGES,
                             field='ranges')
        ranges = []
        for item in raw_ranges:
            if isinstance(item, dict):
                start, end = item.get('start'), item.get('end')
            elif isinstance(item, (list, tuple)) and len(item) == 2:
                start, end = item
            else:
                raise DramaError('INVALID_ARGUMENT', '范围必须包含 start 和 end',
                                 field='ranges')
            start, end = _int(start, 'ranges.start'), _int(end, 'ranges.end')
            if end < start:
                raise DramaError('SOURCE_RANGE_INVALID', '范围结束行必须不早于起始行',
                                 field='ranges')
            if end > total:
                raise DramaError('SOURCE_RANGE_INVALID',
                                 '范围 %d-%d 超过原文总行数 %d' % (start, end, total),
                                 field='ranges', extra={'total_lines': total})
            text = range_text(body, start, end)
            ranges.append({'start': start, 'end': end, 'lines': end - start + 1,
                           'sha256': sha256(text)})
        purpose = payload.get('purpose') or 'main'
        if purpose not in PURPOSES:
            raise DramaError('INVALID_ARGUMENT', '用途只能是 main 或 context',
                             field='purpose')
        decision = str(payload.get('decision') or '')[:4000]
        ref_id = payload.get('id') or payload.get('source_ref_id')
        data = {
            'document_id': document.id, 'document_title': document.data.get('title'),
            'revision': revision, 'ranges': ranges, 'purpose': purpose,
            'purpose_label': PURPOSE_LABELS[purpose],
            'decision': decision, 'stale': False, 'stale_reason': '',
            'range_hashes': [{'start': item['start'], 'end': item['end'],
                              'sha256': item['sha256'], 'changed': False}
                             for item in ranges],
            'updated_at': now_iso(),
        }
        row = db.get(Entity, ref_id) if ref_id else None
        if row is None:
            row = self.db.add(db, REF_KIND, data, 'active', parent=episode_id)
        else:
            if row.kind != REF_KIND or row.parent != episode_id:
                raise DramaError('SCOPE_MISMATCH', '来源引用不属于当前集')
            self.db.change(row, data, 'active')
        return dump(row)

    def list_refs(self, db, episode_id):
        episode = db.get(Entity, episode_id)
        if episode is None or episode.kind != 'drama_episode':
            raise DramaError('NOT_FOUND', '集不存在', 404)
        rows = [row for row in self.db.list(db, REF_KIND, episode_id)
                if row.status != 'deleted']
        rows.sort(key=lambda row: (row.data.get('purpose') != 'main', row.created, row.id))
        return [dump(row) for row in rows]

    def delete_ref(self, db, ref_id):
        row = db.get(Entity, ref_id)
        if row is None or row.kind != REF_KIND or row.status == 'deleted':
            raise DramaError('NOT_FOUND', '来源引用不存在', 404)
        self.db.change(row, {**row.data, 'deleted_at': now_iso()}, 'deleted')
        return {'id': row.id, 'deleted': True}

    # ------------------------------------------------------------ 改编进度
    def progress(self, db, project_id):
        _project(self.service, db, project_id)
        documents = [row for row in self.db.list(db, SOURCE_KIND, project_id)
                     if row.status != 'deleted']
        docs = {row.id: row for row in documents}
        episodes = [row for row in self.db.list(db, 'drama_episode', project_id)
                    if row.status != 'deleted']
        episodes.sort(key=lambda row: (row.data.get('no') or 0, row.created, row.id))
        refs = [row for row in self.db.list(db, REF_KIND) if row.status != 'deleted']
        refs_by_episode = {}
        for row in refs:
            if row.parent:
                refs_by_episode.setdefault(row.parent, []).append(row)
        result = []
        project_covered = 0
        project_total = 0
        for episode in episodes:
            rows = refs_by_episode.get(episode.id, [])
            per_doc = {}
            for row in rows:
                document = docs.get(row.data.get('document_id'))
                if document is None:
                    continue
                item = per_doc.setdefault(document.id, {
                    'document_id': document.id, 'title': document.data.get('title'),
                    'revision': document.data.get('revision'),
                    'line_count': document.data.get('line_count') or 0,
                    'main': [], 'context': [], 'stale': False, 'decisions': []})
                ranges = row.data.get('ranges') or []
                if row.data.get('purpose') == 'main':
                    item['main'].extend(ranges)
                    if row.data.get('decision'):
                        item['decisions'].append(row.data['decision'])
                else:
                    item['context'].extend(ranges)
                item['stale'] = item['stale'] or bool(row.data.get('stale'))
            sources = []
            covered_total = 0
            for item in per_doc.values():
                intervals = self._merge([(int(x.get('start') or 0), int(x.get('end') or 0))
                                         for x in item['main']])
                gaps = self._gaps(intervals, item['line_count'])
                covered = sum(int(item['end']) - int(item['start']) + 1
                              for item in intervals)
                covered_total += covered
                sources.append({
                    'document_id': item['document_id'], 'title': item['title'],
                    'revision': item['revision'], 'line_count': item['line_count'],
                    'main_ranges': intervals, 'context_ranges': [
                        {'start': int(x.get('start') or 0), 'end': int(x.get('end') or 0)}
                        for x in item['context']],
                    'covered_lines': covered, 'gaps': gaps,
                    'stale': item['stale'], 'decisions': item['decisions'],
                })
            result.append({
                'episode_id': episode.id, 'no': episode.data.get('no'),
                'title': episode.data.get('title'), 'sources': sources,
                'covered_lines': covered_total,
                'stale': any(item['stale'] for item in sources),
            })
        for row in documents:
            project_total += int(row.data.get('line_count') or 0)
        for episode in result:
            project_covered += episode['covered_lines']
        return {
            'project_id': project_id,
            'documents': [self.summary(row) for row in documents],
            'episodes': result,
            'covered_lines': project_covered,
            'total_lines': project_total,
            'percent': round(project_covered * 100 / project_total, 1) if project_total else 0,
            'note': '进度按每集主要改编范围合并计算；上下文回查与读取不推进改编覆盖。',
        }

    @staticmethod
    def _merge(ranges):
        values = sorted((start, end) for start, end in ranges if start and end and end >= start)
        merged = []
        for start, end in values:
            if merged and start <= merged[-1][1] + 1:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        return [{'start': start, 'end': end, 'lines': end - start + 1}
                for start, end in merged]

    @staticmethod
    def _gaps(intervals, total):
        gaps = []
        cursor = 1
        for item in intervals:
            start, end = int(item['start']), int(item['end'])
            if start > cursor:
                gaps.append({'start': cursor, 'end': start - 1,
                             'lines': start - cursor})
            cursor = max(cursor, end + 1)
        if cursor <= total:
            gaps.append({'start': cursor, 'end': total, 'lines': total - cursor + 1})
        return gaps

    def source_text(self, db, document_id, revision, ranges):
        """按保存的版本重建引用区间文本，供审核资料包使用。"""
        row = self._source(db, document_id)
        body = self._body(row, revision)
        return '\n'.join(range_text(body, int(item['start']), int(item['end']))
                         for item in ranges or [])

    # ------------------------------------------------------------ 创作任务
    def _task(self, db, task_id, allow_closed=False):
        row = db.get(Entity, task_id)
        if row is None or row.kind != TASK_KIND or row.status == 'deleted':
            raise DramaError('NOT_FOUND', '创作任务不存在', 404)
        if not allow_closed and row.data.get('status') != 'active':
            raise DramaError('TASK_CLOSED', '创作任务已结束，请恢复或新建任务', 409)
        return row

    def begin_task(self, db, payload):
        project_id = str(payload.get('project_id') or '')
        _project(self.service, db, project_id)
        episode_id = str(payload.get('episode_id') or '')
        episode = db.get(Entity, episode_id)
        if episode is None or episode.kind != 'drama_episode' or episode.parent != project_id:
            raise DramaError('SCOPE_MISMATCH', '集不属于当前项目')
        stage = payload.get('stage') or '写剧本'
        if stage not in STAGES:
            raise DramaError('INVALID_ARGUMENT', '阶段只能是写剧本、导演设计、转分镜或写提示词',
                             field='stage', allowed_values=list(STAGES))
        missing = []
        warnings = []
        legacy = bool(payload.get('allow_legacy_upstream'))
        if stage == '导演设计' and _stage_document(self.db, db, episode_id, 'script') is None:
            missing.append('script')
        if stage == '转分镜':
            DramaService(self.service).require_physical_world_release(db, episode_id)
        if stage == '写提示词':
            if _stage_document(self.db, db, episode_id, 'storyboard') is None:
                if legacy and alive(self.db.list(db, 'drama_segment', episode_id)):
                    warnings.append('未找到分镜稿文档，按旧项目既有分镜段继续')
                else:
                    missing.append('storyboard')
        if stage == '写剧本':
            sources = [row for row in self.db.list(db, SOURCE_KIND, project_id)
                       if row.status != 'deleted']
            if not sources and not self.list_refs(db, episode_id):
                warnings.append('未登记原文来源；如为原创输入可继续')
        next_action = {
            'script': '先完成并采用本集剧本',
            'director_design': '先完成导演设计；旧项目可在提交时显式标记沿用既有制作稿',
            'storyboard': '先完成本集分镜稿',
        }
        work_id = str(payload.get('work_id') or '')
        rows = [row for row in self.db.list(db, TASK_KIND, episode_id)
                if row.status != 'deleted' and row.data.get('status') == 'active'
                and row.data.get('stage') == stage
                and (not work_id or row.data.get('work_id') == work_id)]
        if rows:
            row = rows[-1]
            return {**dump(row), 'resumed': True,
                    'reads': self.read_records(db, row.id), 'warnings': warnings}
        if missing:
            raise DramaError('PREREQUISITE_MISSING',
                             '缺少前置阶段：' + '、'.join(missing),
                             409, extra={
                                 'missing': missing,
                                 'next_action': [next_action[item] for item in missing],
                             })
        row = self.db.add(db, TASK_KIND, {
            'project_id': project_id, 'episode_id': episode_id, 'stage': stage,
            'work_id': work_id, 'status': 'active', 'materials': [],
            'started_at': now_iso(), 'updated_at': now_iso(),
        }, 'active', parent=episode_id)
        return {**dump(row), 'resumed': False, 'reads': [], 'warnings': warnings}

    def resume_task(self, db, task_id):
        row = self._task(db, task_id)
        if row.data.get('stage') == '转分镜':
            DramaService(self.service).require_physical_world_release(db, row.parent)
        data = {**row.data, 'status': 'active', 'updated_at': now_iso()}
        if row.data.get('status') != 'active':
            self.db.change(row, data, 'active')
        return {**dump(row), 'reads': self.read_records(db, row.id)}

    def close_task(self, db, task_id):
        row = self._task(db, task_id)
        self.db.change(row, {**row.data, 'status': 'completed',
                             'completed_at': now_iso(), 'updated_at': now_iso()}, 'completed')
        return dump(row)

    def task_detail(self, db, task_id):
        row = self._task(db, task_id, allow_closed=True)
        return {**dump(row), 'reads': self.read_records(db, row.id)}

    def list_tasks(self, db, episode_id):
        rows = [row for row in self.db.list(db, TASK_KIND, episode_id)
                if row.status != 'deleted']
        rows.sort(key=lambda row: row.created)
        return [{**dump(row), 'reads': len(self.read_records(db, row.id))}
                for row in rows]

    def attach_material(self, db, task_id, payload):
        row = self._task(db, task_id)
        title = str(payload.get('title') or '').strip()[:200]
        body = str(payload.get('body') or payload.get('content') or '')
        if not title or not body:
            raise DramaError('INVALID_ARGUMENT', '补充材料需要标题和正文')
        materials = list(row.data.get('materials') or [])
        item = {'id': uid(), 'title': title, 'body': body,
                'source': str(payload.get('source') or '用户补充')[:200],
                'trust': str(payload.get('trust') or '平台外资料，未自动核验')[:200],
                'added_at': now_iso()}
        materials.append(item)
        self.db.change(row, {**row.data, 'materials': materials,
                             'updated_at': now_iso()})
        return item

    def check_task_scope(self, db, task_id, project_id=None, episode_id=None, stage=None):
        row = self._task(db, task_id)
        if project_id and row.data.get('project_id') != project_id:
            raise DramaError('SCOPE_MISMATCH', '创作任务不属于当前项目')
        if episode_id and row.data.get('episode_id') != episode_id:
            raise DramaError('SCOPE_MISMATCH', '创作任务不属于当前集')
        if stage and row.data.get('stage') != stage:
            raise DramaError('SCOPE_MISMATCH', '创作任务的阶段不一致')
        return row

    def record_read(self, db, task_id, resource_type, resource_id, revision, ranges=None,
                    purpose='read', text=None, title=None):
        """只在成功返回后追加；同资源同版本合并区间，不同来源分开保留。"""
        task = self.check_task_scope(db, task_id)
        rows = [row for row in self.db.list(db, READ_KIND, task.id)
                if row.status != 'deleted' and row.data.get('resource_type') == resource_type
                and row.data.get('resource_id') == resource_id
                and int(row.data.get('revision') or 0) == int(revision or 0)
                and row.data.get('purpose') == purpose]
        normalized = []
        for item in ranges or []:
            if isinstance(item, dict):
                start, end = item.get('start'), item.get('end')
            else:
                start, end = item
            try:
                start, end = int(start), int(end)
            except (TypeError, ValueError):
                continue
            if start and end and end >= start:
                normalized.append({'start': start, 'end': end})
        if rows:
            row = rows[0]
            data = {**row.data}
            merged = self._merge([(int(x.get('start') or 0), int(x.get('end') or 0))
                                  for x in (data.get('ranges') or []) + normalized])
            data['ranges'] = merged
            data['last_read_at'] = now_iso()
            if text and not data.get('text'):
                data['text'] = text
            if title:
                data['title'] = title
            self.db.change(row, data, row.status)
        else:
            data = {
                'resource_type': resource_type, 'resource_id': resource_id,
                'revision': revision or 0, 'ranges': self._merge(
                    [(x['start'], x['end']) for x in normalized]),
                'purpose': purpose, 'title': title or resource_type,
                'text': text or '', 'read_at': now_iso(),
            }
            row = self.db.add(db, READ_KIND, data, 'active', parent=task.id)
        task_data = {**task.data, 'updated_at': now_iso()}
        self.db.change(task, task_data)
        return dump(row)

    def read_records(self, db, task_id):
        rows = [row for row in self.db.list(db, READ_KIND, task_id)
                if row.status != 'deleted']
        rows.sort(key=lambda row: (row.data.get('resource_type') or '', row.created))
        return [dump(row) for row in rows]

    def record_project_read(self, db, project_id, resource_type, resource_id, revision,
                            ranges=None, purpose='read', text=None, title=None, asset_read=None):
        """没有创作任务时按项目记账，使开工前读过的资料也能进入参考清单。"""
        data = {
            'project_id': project_id, 'resource_type': resource_type,
            'resource_id': resource_id, 'revision': revision or 0,
            'ranges': self._merge([(int(x.get('start') or 0), int(x.get('end') or 0))
                                   for x in (ranges or []) if isinstance(x, dict)]),
            'purpose': purpose, 'title': title or resource_type,
            'text': text or '', 'read_at': now_iso(), 'last_read_at': now_iso(),
        }
        if asset_read is not None:
            data['asset_reads'] = {asset_read['episode_id']: asset_read['state_ids']}
        # 实体编号上限 64 个字符：直接拼接项目、类型和资源编号会超长，改用摘要。
        key = hashlib.sha1(('%s|%s|%s' % (project_id, resource_type, resource_id))
                           .encode('utf-8')).hexdigest()[:40]
        row_id = 'readproj-' + key
        row = db.get(Entity, row_id)
        if row is None or row.kind != READ_KIND:
            self.db.add(db, READ_KIND, data, 'active', parent=project_id, id=row_id)
            return data
        merged = self._merge([(int(x.get('start') or 0), int(x.get('end') or 0))
                              for x in (row.data.get('ranges') or []) + data['ranges']])
        updated = {**row.data, 'ranges': merged, 'revision': revision or 0,
                   'last_read_at': now_iso()}
        if asset_read is not None:
            updated['asset_reads'] = {**(row.data.get('asset_reads') or {}), **data['asset_reads']}
        if text and not updated.get('text'):
            updated['text'] = text
        if title:
            updated['title'] = title
        self.db.change(row, updated, row.status)
        return updated

    def project_read_records(self, db, project_id):
        """按项目记下的读取记录，含每份资料读过的行和总行数。"""
        rows = [row for row in self.db.list(db, READ_KIND, project_id)
                if row.status != 'deleted' and (row.data or {}).get('project_id') == project_id]
        rows.sort(key=lambda row: (row.created, row.id))
        result = []
        for row in rows:
            data = row.data or {}
            text = str(data.get('text') or '')
            total = len(text.split('\n')) if text else 0
            covered = set()
            for item in data.get('ranges') or []:
                start = int(item.get('start') or 0)
                end = int(item.get('end') or 0)
                if start and end >= start:
                    covered.update(range(max(1, start), end + 1))
            result.append({'resource_type': data.get('resource_type'),
                           'resource_id': data.get('resource_id'),
                           'title': data.get('title') or '',
                           'revision': int(data.get('revision') or 0),
                           'purpose': data.get('purpose') or 'read',
                           'ranges': list(data.get('ranges') or []),
                           'lines_read': len(covered),
                           'lines_total': total,
                           'full_read': bool(total) and len(covered) >= total,
                           **({'asset_reads': data['asset_reads']} if 'asset_reads' in data else {}),
                           'read_at': data.get('read_at'),
                           'last_read_at': data.get('last_read_at')})
        return result

    @staticmethod
    def merge_reads(rows):
        """同资源、同版本、同用途合并区间；不同版本保留为冲突候选。"""
        merged = {}
        for row in rows:
            key = (row.get('resource_type'), row.get('resource_id'),
                   int(row.get('revision') or 0), row.get('purpose') or 'read')
            item = merged.get(key)
            if item is None:
                merged[key] = {**row, 'ranges': list(row.get('ranges') or [])}
                continue
            intervals = [(int(x.get('start') or 0), int(x.get('end') or 0))
                         for x in (item.get('ranges') or []) + (row.get('ranges') or [])]
            item['ranges'] = SourceService._merge(intervals)
            if not item.get('text') and row.get('text'):
                item['text'] = row['text']
        return list(merged.values())
