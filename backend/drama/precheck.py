"""提交前机械一致性核对（灰度）。

只做两类低误报检查：
1. 时长一致：提示词正文声明的秒数必须与分镜段锁定时长相同；
2. 引用完整性：提示词引用的 B 节拍号、LOCK 锁号必须在上游文档中存在。

上游文档本身没有使用 B 编号或 LOCK 锁号时跳过对应检查，避免在规则尚未
启用的项目上产生误报。检查只读审核快照，不查询数据库，不调用模型。
"""
import re

SECONDS_PATTERN = re.compile(
    r'\[reference generation\]\s*(\d+)\s*seconds|(\d+)\s*seconds,\s*landscape',
    re.IGNORECASE)
BEAT_PATTERN = re.compile(r'(?:B段|B)\s*(\d+)')
LOCK_PATTERN = re.compile(r'LOCK-[A-Z0-9][A-Z0-9_-]*', re.IGNORECASE)


def _prompt_duration(text):
    """取 summary 首行声明的段长；没有声明时返回 None。"""
    match = SECONDS_PATTERN.search(text or '')
    if match is None:
        return None
    return int(match.group(1) or match.group(2))


def _document(snapshot, kind):
    for item in snapshot.get('upstream_documents') or []:
        if item.get('type') == kind:
            return str(item.get('content') or '')
    return ''


def check_prompt(snapshot):
    """返回阻塞项列表；空列表表示通过。每项带对象定位和最小修法。"""
    data = snapshot or {}
    segment = data.get('segment') or {}
    prompt = data.get('prompt') or {}
    text = str(prompt.get('prompt') or '')
    issues = []

    duration = segment.get('duration')
    stated = _prompt_duration(text)
    if stated is not None and duration and stated != int(duration):
        issues.append({
            'severity': 'P1',
            'location': 'summary / 段长',
            'problem': '提示词声明 %d 秒，分镜段锁定 %d 秒，时长不同数' % (stated, int(duration)),
            'fix': '按分镜段锁定时长改写提示词时间窗；上游修订后下游残留旧值同样按此处理',
        })

    beat_source = _document(data, 'director_design')
    if beat_source:
        known = {int(value) for value in BEAT_PATTERN.findall(beat_source)}
        if known:
            missing = sorted({int(value) for value in BEAT_PATTERN.findall(text)} - known)
            if missing:
                issues.append({
                    'severity': 'P1',
                    'location': 'detailed_description / 节拍引用',
                    'problem': '提示词引用的节拍在上游导演设计中不存在：' +
                               '、'.join('B%d' % value for value in missing),
                    'fix': '改为上游已有节拍号，或退回导演设计补该拍后再写提示词',
                })

    lock_source = '\n'.join(str(item.get('content') or '')
                            for item in data.get('upstream_documents') or [])
    known_locks = {value.upper() for value in LOCK_PATTERN.findall(lock_source)}
    if known_locks:
        missing_locks = sorted({value for value in LOCK_PATTERN.findall(text)
                                if value.upper() not in known_locks})
        if missing_locks:
            issues.append({
                'severity': 'P1',
                'location': 'subject_definitions / 锁面',
                'problem': '提示词携带的锁面在上游文档中不存在：' + '、'.join(missing_locks),
                'fix': '核对锁号并在上游登记锁面；锁面须逐字携带，不自行改写',
            })
    return issues
