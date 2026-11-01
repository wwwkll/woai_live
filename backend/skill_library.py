"""后端技能库：扫描技能目录、返回目录说明与单个技能的全部文本文件。

MCP 的独立 skill 工具复用本模块实现两级读取；策划系统提示词也从此读取 planning_rules。
技能正文位于 backend/skills，根目录 README.md 是总体说明，一级子目录即技能。
"""
import hashlib
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent / 'skills'
INDEX_FILE = 'README.md'
MAIN_FILE = 'SKILL.md'
TEXT_SUFFIXES = ('.md', '.txt')
TZ = timezone(timedelta(hours=8))


def _read(path):
    return path.read_text(encoding='utf-8')


def _relative(path, root):
    return path.relative_to(root).as_posix()


def _skill_name(body, fallback):
    match = re.search(r'^#\s+(.+)$', body, re.MULTILINE)
    return match.group(1).strip() if match else fallback


def _directory(skill_id):
    value = str(skill_id or '').strip()
    if not value or Path(value).name != value or value in ('.', '..'):
        raise ValueError('技能编号无效')
    path = (ROOT / value).resolve()
    if path.parent != ROOT.resolve() or not path.is_dir():
        raise ValueError('技能不存在')
    if not (path / MAIN_FILE).is_file():
        raise ValueError('技能缺少主体文件 SKILL.md')
    return path


def _files(directory):
    files = [path for path in directory.rglob('*')
             if path.is_file() and path.suffix.lower() in TEXT_SUFFIXES]
    return sorted(files, key=lambda path: (_relative(path, directory) != MAIN_FILE,
                                           _relative(path, directory).lower()))


def _updated(files):
    latest = max((path.stat().st_mtime for path in files), default=0)
    return datetime.fromtimestamp(latest, TZ).isoformat() if latest else ''


def catalog():
    """返回总体说明和全部可用技能目录，不读取具体技能正文。"""
    index = ROOT / INDEX_FILE
    content = _read(index) if index.is_file() else ''
    skills = []
    for directory in sorted(ROOT.iterdir(), key=lambda path: path.name.lower()):
        if not directory.is_dir() or not (directory / MAIN_FILE).is_file():
            continue
        files = _files(directory)
        skills.append({'skill_id': directory.name,
                       'name': _skill_name(_read(directory / MAIN_FILE), directory.name),
                       'main_file': MAIN_FILE,
                       'files': [_relative(path, directory) for path in files],
                       'updated_at': _updated(files) or _updated([index])})
    return {'content': content, 'skills': skills,
            'updated_at': _updated([index]) if index.is_file() else ''}


def detail(skill_id):
    """返回单个技能主体与全部子文件正文；正文摘要用于规则凭证。"""
    directory = _directory(skill_id)
    files = _files(directory)
    if not files:
        raise ValueError('技能没有可读取的文本文件')
    entries = []
    parts = []
    for path in files:
        rel = _relative(path, directory)
        body = _read(path)
        entries.append({'name': rel, 'bytes': len(body.encode('utf-8')),
                        'content': body, 'main': rel == MAIN_FILE})
        parts.append('<!-- file: %s -->\n%s' % (rel, body))
    content = '\n\n'.join(parts)
    digest = hashlib.sha256(content.encode('utf-8')).hexdigest()
    main = next(entry for entry in entries if entry['main'])
    return {'skill_id': directory.name,
            'name': _skill_name(main['content'], directory.name),
            'main_file': MAIN_FILE,
            'content': content,
            'files': entries,
            'digest': digest,
            'updated_at': _updated(files)}
