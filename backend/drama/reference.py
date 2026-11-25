"""参考库 B 站字幕抓取：单集、合集、UP 主三种入口，串行限速，只存字幕。

改编自 doc/版本/v1.1/参考资料/B站字幕抓取工具/bili_subs.py，把 requests 改为项目
已固定的 httpx。上游文件保持原样；本模块只做平台适配、去重、任务状态和入库。
Cookie 优先使用本机加密保存的凭证；请求里临时传入的 Cookie 只存在内存任务里，
不写数据库、不写日志，也不在接口响应里回显。
"""
import hashlib
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlencode, urlparse

import httpx
from fastapi import APIRouter
from sqlalchemy import select

from ..config import project_path
from ..database import Entity
from .service import DramaError, apply_line_edit, knowledge_version, now_iso


def _decode_srt_bytes(raw):
    """SRT 按 UTF-8 优先、GB18030 兜底解码；外部拷入的 GBK 字幕也能恢复时间轴。"""
    try:
        return raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        return raw.decode('gb18030')

COOKIE_FILE = Path('data') / 'drama' / 'reference_cookie.enc'
COOKIE_KEY_FILE = Path('data') / 'drama' / 'reference_cookie.key'

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
MIXIN_KEY_ENC_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35,
    27, 43, 5, 49, 33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13,
    37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
    22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52,
]
SUMMARY_TYPES = ('内容', '故事情节', '笑话', '写作技巧')
DONE = ('completed', 'failed', 'cancelled', 'rate_limited')


def _fernet():
    from cryptography.fernet import Fernet
    key_path = project_path(COOKIE_KEY_FILE)
    if not key_path.is_file():
        key_path.parent.mkdir(parents=True, exist_ok=True)
        key_path.write_bytes(Fernet.generate_key())
        try:
            os.chmod(key_path, 0o600)
        except OSError:
            pass
    return Fernet(key_path.read_bytes().strip())


def validate_cookie(value):
    """拦住最常见的误填：把视频链接或 BV 号当成 Cookie 粘进来。"""
    text = (value or '').strip()
    if not text:
        raise DramaError('INVALID_ARGUMENT', 'Cookie 不能为空')
    if text.startswith('http://') or text.startswith('https://'):
        raise DramaError('COOKIE_INVALID', '这里要填浏览器请求头里的整段 Cookie，不是视频链接')
    if re.fullmatch(r'BV[0-9A-Za-z]{10}', text):
        raise DramaError('COOKIE_INVALID', '这里要填 Cookie，视频 BV 号请填在目标链接里')
    if '=' not in text:
        raise DramaError('COOKIE_INVALID', 'Cookie 格式不对，应形如 SESSDATA=...; bili_jct=...')
    if 'SESSDATA=' not in text:
        raise DramaError('COOKIE_INVALID', 'Cookie 里缺少 SESSDATA，无法读取需要登录的字幕')
    return text


def probe_login(cookie):
    """问一次 B 站登录状态；网络异常时返回 None，不把用户卡在保存这一步。"""
    value = (cookie or '').strip()
    if not value:
        return None
    try:
        with httpx.Client(timeout=10, follow_redirects=True, trust_env=False) as client:
            response = client.get('https://api.bilibili.com/x/web-interface/nav',
                                  headers={'User-Agent': UA, 'Cookie': value,
                                           'Referer': 'https://www.bilibili.com'})
            body = response.json()
    except (httpx.HTTPError, ValueError):
        return None
    if body.get('code') != 0:
        return False
    return bool((body.get('data') or {}).get('isLogin'))


def save_cookie(cookie):
    """校验并加密保存；返回是否已保存以及 B 站登录状态。"""
    value = validate_cookie(cookie)
    login = probe_login(value)
    path = project_path(COOKIE_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(_fernet().encrypt(value.encode('utf-8')))
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return {'configured': True, 'login': login,
            'message': 'Cookie 已保存' if login is not False else 'Cookie 已保存，但 B 站返回未登录'}


def check_saved_cookie():
    """重新验证本机保存的 Cookie，只返回登录状态，不回显内容。"""
    value = load_cookie()
    if not value:
        return {'configured': False, 'login': None, 'message': '本机还没有保存 Cookie'}
    login = probe_login(value)
    message = {True: '登录状态有效', False: 'B 站返回未登录，Cookie 可能已过期',
               None: '本次没有连上 B 站，稍后再试'}[login]
    return {'configured': True, 'login': login, 'message': message}


def load_cookie():
    path = project_path(COOKIE_FILE)
    if not path.is_file():
        return ''
    try:
        return _fernet().decrypt(path.read_bytes()).decode('utf-8').strip()
    except Exception:
        return ''


def clear_cookie():
    path = project_path(COOKIE_FILE)
    if path.is_file():
        path.unlink()
    return {'configured': False}


def cookie_configured():
    return bool(load_cookie())


def sync_segments(segments, body):
    """字幕全文修改后同步时间轴；行数变化时按原总时长重新均分。"""
    old = list(segments or [])
    lines = [line.strip() for line in (body or '').splitlines() if line.strip()]
    if not lines:
        return []
    if len(lines) == len(old):
        return [{**item, 'text': line} for item, line in zip(old, lines)]
    total = float(old[-1].get('end') or 0) if old else float(len(lines))
    if total <= 0:
        total = float(len(lines))
    step = total / len(lines)
    return [{'start': round(index * step, 2), 'end': round((index + 1) * step, 2),
             'text': line} for index, line in enumerate(lines)]


def normalize_source_refs(db, refs):
    """把来源统一成带集、时间段和短引用的结构，兼容旧的纯 ID 写法。"""
    result = []
    for ref in refs or []:
        if isinstance(ref, str):
            knowledge_id = ref
            extra = {}
        elif isinstance(ref, dict):
            knowledge_id = str(ref.get('knowledge_id') or ref.get('id') or '')
            extra = ref
        else:
            raise DramaError('INVALID_ARGUMENT', '来源必须是条目编号或来源对象')
        row = db.get(Entity, knowledge_id) if knowledge_id else None
        if row is None or row.kind != 'drama_knowledge_item':
            raise DramaError('NOT_FOUND', '来源条目不存在', 404)
        source = row.data.get('source') or {}
        start = extra.get('start')
        end = extra.get('end')
        quote = str(extra.get('quote') or '')[:200]
        result.append({
            'knowledge_id': row.id,
            'title': str(extra.get('title') or row.data.get('title') or ''),
            'url': str(extra.get('url') or source.get('url') or ''),
            'start': float(start) if isinstance(start, (int, float)) else None,
            'end': float(end) if isinstance(end, (int, float)) else None,
            'quote': quote,
        })
    return result


def _source_excerpts(db, source_refs):
    """为重新生成准备来源片段，只保留短句和时间点，不复制整段字幕。"""
    result = []
    for ref in source_refs or []:
        row = db.get(Entity, ref.get('knowledge_id')) if ref.get('knowledge_id') else None
        if row is None:
            continue
        segments = row.data.get('segments') or []
        start = ref.get('start')
        end = ref.get('end')
        if isinstance(start, (int, float)) or isinstance(end, (int, float)):
            lower = float(start or 0)
            upper = float(end if isinstance(end, (int, float)) else lower + 30)
            segments = [item for item in segments
                        if float(item.get('end') or 0) >= lower
                        and float(item.get('start') or 0) <= upper]
        text = ' '.join(str(item.get('text') or '') for item in segments)[:600]
        result.append({'knowledge_id': ref.get('knowledge_id'), 'title': ref.get('title'),
                       'url': ref.get('url'), 'start': start, 'end': end,
                       'quote': ref.get('quote') or '', 'excerpt': text})
    return result


class BiliError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


@dataclass
class Transcript:
    bvid: str
    cid: int
    title: str = ''
    pubdate: int = 0
    mid: int = 0
    up_name: str = ''
    lan: str = ''
    is_ai: bool = False
    segments: list = field(default_factory=list)

    @property
    def text(self):
        return '\n'.join(item['text'] for item in self.segments)

    def to_dict(self):
        return {'bvid': self.bvid, 'cid': self.cid, 'title': self.title,
                'pubdate': self.pubdate, 'mid': self.mid, 'up_name': self.up_name,
                'lan': self.lan, 'is_ai': self.is_ai, 'segments': self.segments,
                'full_text': ' '.join(item['text'] for item in self.segments)}


def parse_bvid(raw):
    match = re.search(r'(BV[0-9A-Za-z]{10})', raw or '')
    return match.group(1) if match else None


def parse_mid(raw):
    raw = (raw or '').strip()
    if raw.isdigit():
        return int(raw)
    match = re.search(r'space\.bilibili\.com/(\d+)', raw)
    return int(match.group(1)) if match else None


def parse_p(raw):
    match = re.search(r'[?&]p=(\d+)', raw or '')
    return int(match.group(1)) if match else None


SHORT_LINK = re.compile(r'https?://b23\.tv/[0-9A-Za-z]+')


def resolve_short_link(raw):
    """把分享出来的 b23.tv 短链跟到最终地址；失败时原样返回。"""
    text = (raw or '').strip()
    match = SHORT_LINK.search(text)
    if not match:
        return text
    try:
        with httpx.Client(timeout=15, follow_redirects=True, trust_env=False) as client:
            response = client.get(match.group(0), headers={'User-Agent': UA})
        return str(response.url) or text
    except httpx.HTTPError:
        return text


def absolute_subtitle_url(url):
    """B 站字幕地址可能是 // 开头，也可能已是完整链接，不能直接替换 //。"""
    value = (url or '').strip()
    if value.startswith('//'):
        return 'https:' + value
    if value.startswith('http://'):
        return 'https://' + value[len('http://'):]
    return value


def parse_srt(text):
    """把 SRT 解析成起止时间与文本行；用于补齐旧导入字幕的时间轴。"""
    def seconds(value):
        clock = value.replace(',', '.').split(':')
        return int(clock[0]) * 3600 + int(clock[1]) * 60 + float(clock[2])

    rows = []
    for block in re.split(r'\r?\n\s*\r?\n', text.lstrip('\ufeff').strip()):
        lines = [line.strip() for line in block.splitlines() if line.strip()]
        if not lines:
            continue
        index = 0 if '-->' in lines[0] else 1
        if index >= len(lines) or '-->' not in lines[index]:
            continue
        match = re.match(r'(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})\s*-->\s*'
                         r'(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})', lines[index])
        if not match:
            continue
        body = '\n'.join(lines[index + 1:]).strip()
        if body:
            rows.append({'start': seconds(match.group(1)),
                         'end': seconds(match.group(2)), 'text': body})
    return rows


def to_srt(segments):
    def clock(value):
        ms = int(round(float(value) * 1000))
        hour, ms = divmod(ms, 3600000)
        minute, ms = divmod(ms, 60000)
        second, ms = divmod(ms, 1000)
        return '%02d:%02d:%02d,%03d' % (hour, minute, second, ms)

    return '\n'.join('%d\n%s --> %s\n%s\n' % (
        index, clock(item['start']), clock(item['end']), item['text'])
        for index, item in enumerate(segments, 1))


class BiliClient:
    def __init__(self, cookie='', timeout=15, delay=1.2):
        self.timeout = timeout
        self.delay = delay
        self.cookie = (cookie or '').strip()
        self._mixin = None

    def _get(self, url, params=None, referer='https://www.bilibili.com'):
        headers = {'User-Agent': UA, 'Referer': referer}
        if self.cookie:
            headers['Cookie'] = self.cookie
        try:
            with httpx.Client(timeout=self.timeout, follow_redirects=True, trust_env=False) as client:
                response = client.get(url, params=params, headers=headers)
        except httpx.HTTPError:
            raise BiliError('NETWORK', '网络连接失败，请稍后重试') from None
        if response.status_code == 412:
            raise BiliError('RATE_LIMITED', 'B 站请求被限流，请降低抓取频率')
        try:
            data = response.json()
        except ValueError:
            raise BiliError('NETWORK', 'B 站返回内容不是 JSON') from None
        if data.get('code') == -101:
            raise BiliError('NOT_LOGGED_IN', '未登录或 Cookie 失效，请重新填写 Cookie')
        return data

    def _mixin_key(self):
        if self._mixin:
            return self._mixin
        data = self._get('https://api.bilibili.com/x/web-interface/nav')
        try:
            wbi = data['data']['wbi_img']
            img = wbi['img_url'].rsplit('/', 1)[1].split('.')[0]
            sub = wbi['sub_url'].rsplit('/', 1)[1].split('.')[0]
        except (KeyError, TypeError, IndexError):
            return None
        raw = img + sub
        self._mixin = ''.join(raw[i] for i in MIXIN_KEY_ENC_TAB)[:32]
        return self._mixin

    def _sign(self, params):
        mixin = self._mixin_key()
        if not mixin:
            return params
        values = dict(params)
        values['wts'] = int(time.time())
        values = {key: ''.join(ch for ch in str(value) if ch not in "!'()*")
                  for key, value in sorted(values.items())}
        query = urlencode(values)
        values['w_rid'] = hashlib.md5((query + mixin).encode()).hexdigest()
        return values

    def video_info(self, bvid, p=None):
        data = self._get('https://api.bilibili.com/x/web-interface/view', {'bvid': bvid})
        if data.get('code') != 0:
            raise BiliError('VIDEO_UNAVAILABLE', '视频不存在或不可访问')
        body = data['data']
        rights = body.get('rights') or {}
        if any(rights.get(key) for key in
               ('pay', 'ugc_pay', 'is_upower_exclusive', 'is_upower_play')) \
                or body.get('is_upower_exclusive') or body.get('is_upower_play'):
            raise BiliError('PAID_REQUIRED', '该视频为付费或充电专属，无法抓取字幕')
        pages = body.get('pages') or []
        cid = body.get('cid')
        if pages and p and 1 <= p <= len(pages):
            cid = pages[p - 1].get('cid')
        elif pages:
            cid = pages[0].get('cid')
        owner = body.get('owner') or {}
        return {'bvid': bvid, 'cid': int(cid) if cid else None,
                'title': body.get('title', ''), 'pubdate': body.get('pubdate', 0),
                'mid': owner.get('mid', 0), 'up_name': owner.get('name') or ''}

    def subtitle_tracks(self, bvid, cid):
        params = {'bvid': bvid, 'cid': cid}
        data = self._get('https://api.bilibili.com/x/player/wbi/v2', params,
                         referer='https://www.bilibili.com/video/' + bvid)
        if data.get('code') != 0:
            data = self._get('https://api.bilibili.com/x/player/wbi/v2', self._sign(params),
                             referer='https://www.bilibili.com/video/' + bvid)
        if data.get('code') == -101:
            raise BiliError('NOT_LOGGED_IN', '未登录或 Cookie 失效，请重新填写 Cookie')
        if data.get('code') != 0:
            return []
        return ((data.get('data') or {}).get('subtitle') or {}).get('subtitles') or []

    @staticmethod
    def pick_track(tracks):
        def chinese(track):
            lan = (track.get('lan') or '').lower()
            return lan.startswith('zh') or lan == 'ai-zh'
        for track in tracks:
            if chinese(track) and not str(track.get('lan', '')).lower().startswith('ai'):
                return track
        for track in tracks:
            if chinese(track):
                return track
        return tracks[0] if tracks else None

    def fetch(self, target):
        bvid = parse_bvid(target)
        if not bvid:
            raise BiliError('INVALID_TARGET', '没有识别到 BV 号')
        info = self.video_info(bvid, parse_p(target))
        if not info['cid']:
            raise BiliError('NO_SUBTITLE', '视频没有可读取的字幕分 P')
        tracks = self.subtitle_tracks(bvid, info['cid'])
        if not tracks:
            raise BiliError('NO_SUBTITLE', '视频没有字幕')
        track = self.pick_track(tracks)
        url = absolute_subtitle_url(track.get('subtitle_url'))
        if not url:
            raise BiliError('NO_SUBTITLE', '字幕地址为空')
        try:
            with httpx.Client(timeout=self.timeout, trust_env=False) as client:
                response = client.get(url, headers={'User-Agent': UA,
                                                    'Referer': 'https://www.bilibili.com'})
                if response.status_code >= 400:
                    raise BiliError('NETWORK', '字幕下载失败（HTTP %d）' % response.status_code)
                body = response.json()
        except httpx.HTTPError:
            raise BiliError('NETWORK', '字幕下载失败') from None
        except ValueError:
            raise BiliError('NETWORK', '字幕文件不是有效内容') from None
        rows = body.get('body') or []
        segments = [{'start': float(row.get('from', 0)), 'end': float(row.get('to', 0)),
                     'text': (row.get('content') or '').strip()}
                    for row in rows if (row.get('content') or '').strip()]
        if not segments:
            raise BiliError('NO_SUBTITLE', '字幕内容为空')
        lan = track.get('lan') or ''
        return Transcript(bvid=bvid, cid=info['cid'], title=info['title'],
                          pubdate=info['pubdate'], mid=info['mid'],
                          up_name=info.get('up_name') or '', lan=lan,
                          is_ai=lan.lower().startswith('ai'), segments=segments)

    def season_info(self, target):
        bvid = parse_bvid(target)
        if not bvid:
            return '', []
        data = self._get('https://api.bilibili.com/x/web-interface/view', {'bvid': bvid})
        body = data.get('data') or {}
        season = body.get('ugc_season') or {}
        episodes = []
        for section in season.get('sections') or []:
            for item in section.get('episodes') or []:
                episodes.append({'bvid': item.get('bvid'), 'title': item.get('title') or ''})
        return season.get('title') or body.get('title', ''), episodes

    def list_up_videos(self, mid, order='pubdate', limit=20):
        page = 1
        got = 0
        referer = 'https://space.bilibili.com/%d/video' % mid
        while True:
            params = self._sign({'mid': mid, 'ps': 30, 'pn': page, 'order': order,
                                 'platform': 'web', 'web_location': 1550101})
            data = self._get('https://api.bilibili.com/x/space/wbi/arc/search', params,
                             referer=referer)
            if data.get('code') == 412:
                raise BiliError('RATE_LIMITED', 'B 站请求被限流，请稍后重试')
            if data.get('code') != 0:
                raise BiliError('UP_LIST_FAILED', '获取 UP 主投稿失败：' + str(data.get('message', '')))
            body = data.get('data') or {}
            rows = ((body.get('list') or {}).get('vlist') or [])
            if not rows:
                return
            for row in rows:
                yield {'bvid': row.get('bvid'), 'title': row.get('title'),
                       'pubdate': row.get('created'), 'length': row.get('length'),
                       'author': row.get('author') or ''}
                got += 1
                if limit and got >= limit:
                    return
            if limit and got >= limit:
                return
            total = (body.get('page') or {}).get('count', 0)
            if got >= total:
                return
            page += 1


class ReferenceWorker:
    """内存任务队列，数据库只保存任务状态；Cookie 用完即丢。"""

    def __init__(self, service):
        self.service = service
        self.stop = threading.Event()
        self.changed = threading.Event()
        self.thread = None
        self.queue = []
        self.lock = threading.Lock()
        self.delay = float((service.config.get('drama') or {}).get('reference_delay_seconds', 1.2))

    def initialize(self, background=True):
        with self.service.lock, self.service.db.transaction() as db:
            for row in self.service.db.list(db, 'drama_reference_task'):
                if row.status in ('queued', 'running'):
                    self.service.db.change(row, {**row.data, 'error': '服务重启，任务已停止'},
                                           'failed')
        self.rebuild_missing_timelines()
        if background:
            self.thread = threading.Thread(target=self.loop, name='drama-reference', daemon=True)
            self.thread.start()

    def rebuild_missing_timelines(self):
        """启动时的一次性修复：旧导入的原始字幕缺时间轴时，从已保存的 SRT 补齐。"""
        with self.service.lock, self.service.db.transaction() as db:
            rows = [row for row in self.service.db.list(db, 'drama_knowledge_item')
                    if row.data.get('kind') == 'reference'
                    and not row.data.get('is_summary')
                    and not row.data.get('segments')]
        for row in rows:
            key = ((row.data.get('captured') or {}).get('srt') or {}).get('media_key')
            if not key:
                continue
            try:
                with self.service.store.get(key) as handle:
                    segments = parse_srt(_decode_srt_bytes(handle.read()))
            except Exception:
                continue
            if not segments:
                continue
            with self.service.lock, self.service.db.transaction() as db:
                fresh = db.get(Entity, row.id)
                if fresh is not None and not fresh.data.get('segments'):
                    self.service.db.change(fresh, {**fresh.data, 'segments': segments})

    def shutdown(self):
        self.stop.set()
        if self.thread:
            self.thread.join()

    def submit(self, payload):
        mode = payload.get('mode') or 'single'
        if mode not in ('single', 'season', 'up'):
            raise DramaError('INVALID_ARGUMENT', '抓取模式只能是 single、season 或 up')
        target = str(payload.get('target') or '').strip()
        if not target:
            raise DramaError('INVALID_ARGUMENT', '请填写视频链接、BV 号、合集链接或 UP 主')
        target = resolve_short_link(target)
        cookie = str(payload.get('cookie') or '').strip() or load_cookie()
        if not cookie:
            raise DramaError('COOKIE_REQUIRED', '请先在页面填写 B 站 Cookie，否则 AI 字幕通常抓不到')
        cookie = validate_cookie(cookie)
        if mode == 'up' and not parse_mid(target):
            raise DramaError('INVALID_ARGUMENT', '没有识别到 UP 主 UID')
        if mode in ('single', 'season') and not parse_bvid(target):
            raise DramaError('INVALID_ARGUMENT', '没有识别到 BV 号；短链解析失败时请直接粘贴完整视频链接或 BV 号')
        list_only = bool(payload.get('list_only'))
        if list_only and mode != 'up':
            raise DramaError('INVALID_ARGUMENT',
                             '“只列投稿”只适用于 UP 主模式；单集或合集请取消勾选后再抓取')
        count = int(payload.get('count') or (1 if mode == 'single' else 10))
        start = int(payload.get('start') or 1)
        if mode == 'single':
            count = 1
        if count < 1 or start < 1:
            raise DramaError('INVALID_ARGUMENT', '数量和起始集必须是正整数')
        if mode == 'up' and count > 100:
            raise DramaError('INVALID_ARGUMENT', 'UP 主模式一次最多抓取 100 条投稿')
        with self.service.lock, self.service.db.transaction() as db:
            row = self.service.db.add(db, 'drama_reference_task', {
                'mode': mode, 'target': target, 'start': start, 'count': count,
                'order': payload.get('order') or 'pubdate',
                'list_only': list_only,
                'total': 1 if mode == 'single' else 0,
                'done': 0, 'items': [], 'videos': [], 'error': None,
            }, 'queued')
            task_id = row.id
        with self.lock:
            self.queue.append({'id': task_id, 'cookie': cookie})
        return self.detail(task_id)

    def _update(self, task_id, status=None, **fields):
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, task_id)
            if row is None:
                return
            self.service.db.change(row, {**row.data, **fields}, status)
        self.changed.set()

    def loop(self):
        while not self.stop.is_set():
            with self.lock:
                item = self.queue.pop(0) if self.queue else None
            if item is None:
                self.stop.wait(0.5)
                continue
            try:
                self.run(item['id'], item['cookie'])
            except Exception:
                self._update(item['id'], 'failed', error='抓取任务异常，已保留已成功条目')
            finally:
                item['cookie'] = ''

    def run(self, task_id, cookie):
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, task_id)
            if row is None:
                return
            task = {**row.data, 'id': row.id}
        self._update(task_id, 'running', error=None, started_at=now_iso())
        client = BiliClient(cookie=cookie, delay=self.delay)
        try:
            if task['mode'] == 'single':
                videos = [{'bvid': parse_bvid(task['target']), 'title': ''}]
            elif task['mode'] == 'season':
                name, episodes = client.season_info(task['target'])
                selected = episodes[task['start'] - 1:]
                if task['count']:
                    selected = selected[:task['count']]
                videos = selected
                self._update(task_id, total=len(videos), season=name)
            else:
                mid = parse_mid(task['target'])
                videos = list(client.list_up_videos(mid, task['order'], task['count']))
                self._update(task_id, total=len(videos), up_mid=mid)
            if task.get('list_only'):
                self._update(task_id, 'completed', videos=videos, done=0,
                             finished_at=now_iso())
                return

            with self.service.lock, self.service.db.transaction() as db:
                existing = self.service.db.list(db, 'drama_knowledge_item')
            known_urls = {(row.data.get('source') or {}).get('url', '') for row in existing
                          if row.data.get('kind') == 'reference'}
            known_titles = {(row.data.get('source') or {}).get('title', '') for row in existing
                            if row.data.get('kind') == 'reference'}
            items, done = [], 0
            for video in videos:
                if self.stop.is_set():
                    break
                bvid = video.get('bvid')
                if not bvid:
                    continue
                url = 'https://www.bilibili.com/video/' + bvid
                title = video.get('title') or ''
                if url in known_urls or (title and title in known_titles):
                    items.append({'bvid': bvid, 'title': title, 'status': 'skipped',
                                  'reason': '已抓取过'})
                    continue
                try:
                    transcript = client.fetch(bvid)
                except BiliError as exc:
                    items.append({'bvid': bvid, 'title': title, 'status': exc.code,
                                  'reason': exc.message})
                    if exc.code == 'RATE_LIMITED':
                        self._update(task_id, 'rate_limited', items=items, done=done,
                                     error=exc.message, finished_at=now_iso())
                        return
                    time.sleep(self.delay)
                    continue
                document_id = self._save(task, transcript)
                items.append({'bvid': bvid, 'title': transcript.title,
                              'status': 'completed', 'document_id': document_id,
                              'segments': len(transcript.segments)})
                known_urls.add(url)
                known_titles.add(transcript.title)
                done += 1
                self._update(task_id, items=items, done=done)
                time.sleep(self.delay)
            self._update(task_id, 'completed', items=items, done=done,
                         finished_at=now_iso())
        except BiliError as exc:
            status = 'rate_limited' if exc.code == 'RATE_LIMITED' else 'failed'
            self._update(task_id, status, error=exc.message, finished_at=now_iso())
        except httpx.HTTPError:
            self._update(task_id, 'failed', error='网络连接失败', finished_at=now_iso())

    def _save(self, task, transcript):
        body = transcript.text
        with self.service.lock, self.service.db.transaction() as db:
            row = self.service.db.add(db, 'drama_knowledge_item', {
                'kind': 'reference', 'title': '原始字幕｜' + transcript.title,
                'body': body, 'scope': [], 'tasks': ['reference'], 'timing': '',
                'read': 'full', 'priority': 2, 'revision': 1, 'versions': [],
                'type': '内容',
                'source': {'platform': 'bilibili', 'bvid': transcript.bvid,
                           'cid': transcript.cid, 'title': transcript.title,
                           'url': 'https://www.bilibili.com/video/' + transcript.bvid,
                           'pubdate': transcript.pubdate, 'mid': transcript.mid,
                           'up_name': transcript.up_name},
                'segments': transcript.segments, 'lan': transcript.lan,
                'is_ai': transcript.is_ai, 'is_summary': False, 'task_id': task['id'],
                'bound_projects': [],
            }, 'active')
            return row.id

    def list_up_videos(self, payload):
        """抓取前先列出 UP 主投稿，供用户勾选；不写任务、不保存字幕。"""
        target = str(payload.get('target') or '').strip()
        mid = parse_mid(target)
        if not mid:
            raise DramaError('INVALID_ARGUMENT', '没有识别到 UP 主 UID')
        limit = int(payload.get('count') or 20)
        if limit < 1 or limit > 100:
            raise DramaError('INVALID_ARGUMENT', '投稿数量必须是 1～100')
        cookie = str(payload.get('cookie') or '').strip() or load_cookie()
        client = BiliClient(cookie=cookie, delay=self.delay)
        try:
            videos = list(client.list_up_videos(mid, payload.get('order') or 'pubdate', limit))
        except BiliError as exc:
            raise DramaError(exc.code, exc.message, 409) from None
        return {'mid': mid, 'order': payload.get('order') or 'pubdate', 'videos': videos}

    def task_videos(self, task_id):
        detail = self.detail(task_id)
        return {'id': detail['id'], 'status': detail['status'],
                'videos': detail.get('videos') or []}

    def fetch_selected(self, task_id, payload):
        """按用户勾选的投稿创建单集抓取任务。"""
        task = self.detail(task_id)
        result = self.fetch_bvids(payload)
        result['task_id'] = task['id']
        return result

    def fetch_bvids(self, payload):
        cookie = str(payload.get('cookie') or '').strip() or load_cookie()
        if not cookie:
            raise DramaError('COOKIE_REQUIRED', '请先填写 B 站 Cookie，再抓取勾选的投稿')
        bvids = payload.get('bvids') or []
        if not isinstance(bvids, list) or not bvids:
            raise DramaError('INVALID_ARGUMENT', '请先勾选要抓取的投稿')
        created = []
        for bvid in bvids:
            if not parse_bvid(str(bvid)):
                continue
            created.append(self.submit({'mode': 'single', 'target': str(bvid),
                                        'cookie': cookie, 'count': 1}))
        if not created:
            raise DramaError('INVALID_ARGUMENT', '勾选的投稿里没有可用 BV 号')
        return {'tasks': created}

    def retry_item(self, task_id, payload):
        """对失败条目单条重试，不重跑整批。"""
        task = self.detail(task_id)
        cookie = str(payload.get('cookie') or '').strip() or load_cookie()
        if not cookie:
            raise DramaError('COOKIE_REQUIRED', '请先填写 B 站 Cookie，再单条重试')
        bvid = str(payload.get('bvid') or '').strip()
        if not parse_bvid(bvid):
            raise DramaError('INVALID_ARGUMENT', '单条重试需要失败的 BV 号')
        created = self.submit({'mode': 'single', 'target': bvid,
                               'cookie': cookie, 'count': 1})
        return {'task_id': task['id'], 'retry': created}

    def _raw_episode(self, db, knowledge_id):
        row = db.get(Entity, knowledge_id)
        if row is None or row.kind != 'drama_knowledge_item' \
                or row.data.get('kind') != 'reference':
            raise DramaError('NOT_FOUND', '参考条目不存在', 404)
        if row.status == 'deleted':
            raise DramaError('NOT_FOUND', '参考条目已删除', 404)
        if not row.data.get('segments'):
            raise DramaError('INVALID_ARGUMENT', '该条目不是原始字幕，不能在字幕页删除或重抓')
        return row

    def _require_unbound(self, db, row):
        bindings = [item for item in self.service.db.list(db, 'drama_binding')
                    if item.data.get('knowledge_id') == row.id and item.status != 'deleted']
        names = []
        for item in bindings:
            project = db.get(Entity, item.parent)
            names.append((project.data.get('name') if project is not None else item.parent) or item.parent)
        names.extend(row.data.get('bound_projects') or [])
        if names:
            raise DramaError('REFERENCED', '字幕已绑定项目：' + '、'.join(names) + '，请先解绑', 409)

    def delete_episode(self, knowledge_id, payload=None):
        """删除原始字幕；已绑定项目的条目先解绑，避免项目上下文突然失效。"""
        with self.service.lock, self.service.db.transaction() as db:
            row = self._raw_episode(db, knowledge_id)
            self._require_unbound(db, row)
            self.service.db.change(row, {**row.data}, 'deleted')
            return {'id': row.id, 'status': 'deleted'}

    def refetch_episode(self, knowledge_id, payload=None):
        """按原视频地址重新抓取，先提交新任务成功后再软删除旧字幕。"""
        with self.service.lock, self.service.db.transaction() as db:
            row = self._raw_episode(db, knowledge_id)
            self._require_unbound(db, row)
            bvid = (row.data.get('source') or {}).get('bvid') or ''
            if not parse_bvid(bvid):
                raise DramaError('INVALID_ARGUMENT', '原条目没有可重抓的 BV 号')
        cookie = str((payload or {}).get('cookie') or '').strip() or load_cookie()
        if not cookie:
            raise DramaError('COOKIE_REQUIRED', '请先填写 B 站 Cookie，再重新抓取')
        task = self.submit({'mode': 'single', 'target': bvid, 'cookie': cookie, 'count': 1})
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, knowledge_id)
            if row is not None:
                self.service.db.change(row, {**row.data}, 'deleted')
        return {'task': task, 'deleted': knowledge_id}

    def list_tasks(self):
        with self.service.lock, self.service.db.transaction() as db:
            rows = self.service.db.list(db, 'drama_reference_task')
            return [self._public(row) for row in rows][-100:][::-1]

    def detail(self, task_id):
        with self.service.lock, self.service.db.transaction() as db:
            row = db.get(Entity, task_id)
            if row is None or row.kind != 'drama_reference_task':
                raise DramaError('NOT_FOUND', '抓取任务不存在', 404)
            return self._public(row)

    def wait_detail(self, task_id, version=None, timeout=20):
        """等任务变化再返回；用于页面在提交后自动更新，不按固定间隔查库。"""
        deadline = time.monotonic() + min(max(float(timeout or 20), 1.0), 30.0)
        while True:
            self.changed.clear()
            detail = self.detail(task_id)
            if detail['status'] in DONE or detail.get('version') != version \
                    or self.changed.is_set():
                return detail
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return detail
            self.changed.wait(remaining)

    @staticmethod
    def _public(row):
        return {'id': row.id, 'status': row.status, 'version': row.version,
                'created': row.created, 'updated': row.updated,
                **{key: value for key, value in row.data.items() if key not in ('cookie',)}}


def update_summary(db, knowledge_id, payload, service):
    row = db.get(Entity, knowledge_id)
    if row is None or row.kind != 'drama_knowledge_item' or row.data.get('kind') != 'reference':
        raise DramaError('NOT_FOUND', '总结文档不存在', 404)
    before = {**row.data}
    data = {**row.data}
    if payload.get('operation'):
        text, changed = apply_line_edit(data.get('body', ''), payload['operation'], payload)
        data['body'] = text
        data['last_changed_lines'] = changed
    elif 'body' in payload:
        data['body'] = str(payload.get('body') or '')
        data['last_changed_lines'] = []
    if 'title' in payload:
        data['title'] = str(payload.get('title') or '')
    if 'type' in payload:
        kind = str(payload.get('type') or '')
        if kind not in SUMMARY_TYPES:
            raise DramaError('INVALID_ARGUMENT', '总结类型只能是内容、故事情节、笑话或写作技巧')
        data['type'] = kind
    if 'source_refs' in payload:
        data['source_refs'] = normalize_source_refs(db, payload.get('source_refs') or [])
    if not (payload.get('operation') or any(key in payload for key in ('body', 'title', 'type', 'source_refs'))):
        raise DramaError('INVALID_ARGUMENT', '没有要修改的内容')
    # 重新生成时正文已经冻结过一次，写回相同内容时不重复追加历史版本。
    latest = (before.get('versions') or [])[-1] if before.get('versions') else None
    if latest is None or latest.get('body') != before.get('body') \
            or latest.get('revision') != before.get('revision'):
        versions, number = knowledge_version(before, 'edit')
        data['versions'] = versions
        data['version_no'] = number
    if data.get('segments') is not None and (payload.get('operation') or 'body' in payload):
        data['segments'] = sync_segments(data.get('segments'), data.get('body'))
    data['revision'] = data.get('revision', 1) + 1
    service.db.change(row, data)
    return {'id': row.id, 'title': data.get('title'), 'type': data.get('type'),
            'source_refs': data.get('source_refs') or [],
            'body': data['body'], 'revision': data['revision'],
            'version_no': data.get('version_no', 0),
            'segments': data.get('segments'),
            'changed_lines': data.get('last_changed_lines', [])}


def regenerate_summary(db, knowledge_id, payload, service):
    """记录一次重新生成请求并冻结旧版本，正文由 Agent 通过 MCP 写回。"""
    row = db.get(Entity, knowledge_id)
    if row is None or row.kind != 'drama_knowledge_item' \
            or row.data.get('kind') != 'reference' \
            or row.data.get('type') not in SUMMARY_TYPES:
        raise DramaError('NOT_FOUND', '总结文档不存在', 404)
    data = {**row.data}
    versions = list(data.get('versions') or [])
    number = max([item.get('v', 0) for item in versions] or [0]) + 1
    versions.append({'v': number, 'time': now_iso(), 'reason': 'regenerate',
                     'title': data.get('title', ''), 'type': data.get('type', ''),
                     'body': data.get('body', ''),
                     'source_refs': data.get('source_refs') or [],
                     'revision': data.get('revision', 1)})
    data['versions'] = versions
    data['version_no'] = number
    data['regenerate_requested_at'] = now_iso()
    data['regenerate_context'] = {
        'type': data.get('type') or '',
        'sources': _source_excerpts(db, data.get('source_refs') or []),
        'note': '旧版本已保存；等待 Agent 通过短剧 MCP 写回新正文。',
    }
    service.db.change(row, data)
    return {'id': row.id, 'requested': True, 'version_no': number,
            'regenerate_context': data['regenerate_context']}


def create_router(worker, service):
    api = APIRouter(prefix='/api/drama')

    @api.post('/reference/tasks')
    def submit(payload: dict):
        return {'ok': True, 'data': worker.submit(payload)}

    @api.get('/reference/tasks')
    def tasks():
        return {'ok': True, 'data': worker.list_tasks()}

    @api.get('/reference/cookie')
    def cookie_status():
        return {'ok': True, 'data': {'configured': cookie_configured()}}

    @api.put('/reference/cookie')
    def cookie_save(payload: dict):
        return {'ok': True, 'data': save_cookie(payload.get('cookie'))}

    @api.post('/reference/cookie/check')
    def cookie_check(payload: dict | None = None):
        typed = str((payload or {}).get('cookie') or '').strip()
        if typed:
            return {'ok': True, 'data': {'configured': cookie_configured(),
                                         'login': probe_login(validate_cookie(typed))}}
        return {'ok': True, 'data': check_saved_cookie()}

    @api.delete('/reference/cookie')
    def cookie_clear():
        return {'ok': True, 'data': clear_cookie()}

    @api.post('/reference/up-videos')
    def up_videos(payload: dict):
        return {'ok': True, 'data': worker.list_up_videos(payload)}

    @api.post('/reference/fetch-selected')
    def fetch_bvids(payload: dict):
        return {'ok': True, 'data': worker.fetch_bvids(payload)}

    @api.post('/reference/tasks/{task_id}/fetch-selected')
    def fetch_selected(task_id: str, payload: dict):
        return {'ok': True, 'data': worker.fetch_selected(task_id, payload)}

    @api.post('/reference/tasks/{task_id}/retry')
    def retry_item(task_id: str, payload: dict):
        return {'ok': True, 'data': worker.retry_item(task_id, payload)}

    @api.get('/reference/tasks/{task_id}/wait')
    def wait_task(task_id: str, version: int | None = None, timeout: int = 20):
        return {'ok': True, 'data': worker.wait_detail(task_id, version, timeout)}

    @api.get('/reference/tasks/{task_id}')
    def task(task_id: str):
        return {'ok': True, 'data': worker.detail(task_id)}

    @api.get('/reference/episodes')
    def episodes(project_id: str | None = None):
        with service.db.transaction() as db:
            bound = set()
            if project_id:
                bound = {x.data.get('knowledge_id')
                         for x in service.db.list(db, 'drama_binding', project_id)
                         if x.status != 'deleted'}
            rows = [row for row in service.db.list(db, 'drama_knowledge_item')
                    if row.data.get('kind') == 'reference'
                    and (not project_id or row.id in bound
                         or project_id in (row.data.get('bound_projects') or []))]
            return {'ok': True, 'data': [
                {'id': row.id, 'title': row.data.get('title'),
                 'type': row.data.get('type'), 'source': row.data.get('source'),
                 'segments': len(row.data.get('segments') or []),
                 'has_subtitle': bool(row.data.get('segments')),
                 'is_summary': bool(row.data.get('is_summary')
                                    or 'source_refs' in row.data),
                 'version': row.version, 'status': row.status, 'created': row.created,
                 'source_refs': row.data.get('source_refs') or [],
                 'bound_projects': row.data.get('bound_projects') or [],
                 'body': (row.data.get('body') or '')[:200]} for row in rows]}

    @api.get('/reference/episodes/{knowledge_id}')
    def episode(knowledge_id: str):
        with service.db.transaction() as db:
            row = db.get(Entity, knowledge_id)
            if row is None or row.kind != 'drama_knowledge_item':
                raise DramaError('NOT_FOUND', '参考条目不存在', 404)
            return {'ok': True, 'data': {'id': row.id, 'version': row.version,
                                         'status': row.status, **row.data,
                                         'is_summary': bool(row.data.get('is_summary')
                                                            or 'source_refs' in row.data)}}

    @api.put('/reference/episodes/{knowledge_id}')
    def edit_episode(knowledge_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': update_summary(db, knowledge_id, payload, service)}

    @api.delete('/reference/episodes/{knowledge_id}')
    def delete_episode(knowledge_id: str, payload: dict | None = None):
        return {'ok': True, 'data': worker.delete_episode(knowledge_id, payload)}

    @api.post('/reference/episodes/{knowledge_id}/refetch')
    def refetch_episode(knowledge_id: str, payload: dict | None = None):
        return {'ok': True, 'data': worker.refetch_episode(knowledge_id, payload)}

    @api.post('/reference/episodes/{knowledge_id}/rebuild-timeline')
    def rebuild_timeline(knowledge_id: str):
        with service.db.transaction() as db:
            row = db.get(Entity, knowledge_id)
            if row is None or row.kind != 'drama_knowledge_item' \
                    or row.data.get('kind') != 'reference':
                raise DramaError('NOT_FOUND', '参考条目不存在', 404)
            if row.data.get('is_summary'):
                raise DramaError('INVALID_ARGUMENT', '总结文档没有字幕时间轴')
            key = ((row.data.get('captured') or {}).get('srt') or {}).get('media_key')
            if not key:
                raise DramaError('TIMELINE_UNAVAILABLE', '这条字幕没有保存 SRT 文件，请重新抓取', 409)
            try:
                with service.store.get(key) as handle:
                    segments = parse_srt(_decode_srt_bytes(handle.read()))
            except Exception as exc:
                raise DramaError('TIMELINE_UNAVAILABLE', '时间轴文件读取失败，请重新抓取', 409) from exc
            if not segments:
                raise DramaError('TIMELINE_UNAVAILABLE', 'SRT 文件里没有可用的时间轴', 409)
            service.db.change(row, {**row.data, 'segments': segments})
            return {'ok': True, 'data': {'id': row.id, 'segments': segments}}

    @api.get('/reference/episodes/{knowledge_id}/search')
    def search_subtitles(knowledge_id: str, q: str = ''):
        with service.db.transaction() as db:
            row = db.get(Entity, knowledge_id)
            if row is None or row.kind != 'drama_knowledge_item':
                raise DramaError('NOT_FOUND', '参考条目不存在', 404)
            keyword = (q or '').strip().lower()
            if not keyword:
                raise DramaError('INVALID_ARGUMENT', '请输入要搜索的字幕内容')
            hits = [{'index': index, **line} for index, line in
                    enumerate(row.data.get('segments') or [], 1)
                    if keyword in (line.get('text') or '').lower()]
            return {'ok': True, 'data': {'id': row.id, 'query': q, 'hits': hits}}

    @api.post('/reference/summaries')
    def summary(payload: dict):
        kind = payload.get('type') or '内容'
        if kind not in SUMMARY_TYPES:
            raise DramaError('INVALID_ARGUMENT', '总结类型只能是内容、故事情节、笑话或写作技巧')
        with service.db.transaction() as db:
            row = service.db.add(db, 'drama_knowledge_item', {
                'kind': 'reference', 'title': str(payload.get('title') or '未命名总结'),
                'body': str(payload.get('body') or ''), 'scope': [], 'tasks': ['reference'],
                'timing': '', 'read': 'full', 'priority': 2, 'revision': 1, 'versions': [],
                'type': kind, 'is_summary': True,
                'source_refs': normalize_source_refs(db, payload.get('source_refs') or []),
                'bound_projects': payload.get('project_ids') or [],
            }, 'active')
            for project_id in payload.get('project_ids') or []:
                service.db.add(db, 'drama_binding', {'knowledge_id': row.id},
                               'active', parent=project_id)
            return {'ok': True, 'data': {'id': row.id, **row.data}}

    @api.put('/reference/summaries/{knowledge_id}')
    def edit_summary(knowledge_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': update_summary(db, knowledge_id, payload, service)}

    @api.post('/reference/summaries/{knowledge_id}/regenerate')
    def regenerate(knowledge_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': regenerate_summary(
                db, knowledge_id, payload or {}, service)}

    return api
