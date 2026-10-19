"""直播来源协议、持久去重与有界接收；抖音使用授权工具的本地事件桥。"""
import hashlib
import hmac
import json
import struct
import threading
import time
import uuid
import zlib
from urllib.parse import urlsplit

import brotli
import httpx
from pydantic import Field, model_validator
from sqlalchemy import select
from websockets.sync.client import connect

from .database import Entity, dump
from .schemas import Strict


class LiveConnection(Strict):
    mode: str = Field(default='bridge', pattern='^(bridge|bilibili_open)$')
    room_id: str = Field(default='', max_length=100)
    app_id: int = Field(default=0, ge=0)
    access_key_id: str = Field(default='', max_length=200)
    access_key_secret: str = Field(default='', max_length=2000)
    identity_code: str = Field(default='', max_length=500)
    bridge_url: str = Field(default='ws://127.0.0.1:9898', max_length=500)
    bridge_token: str = Field(default='', max_length=2000)
    test_mode: bool = False
    clear_credentials: bool = False

    @model_validator(mode='after')
    def local_bridge(self):
        u = urlsplit(self.bridge_url)
        if (u.scheme not in ('ws', 'wss') or u.hostname not in ('127.0.0.1', 'localhost', '::1')
                or u.username or u.password or u.fragment or u.query):
            raise ValueError('事件桥只允许本机WebSocket地址；凭据请填独立令牌字段')
        return self


class LiveEvent(Strict):
    event_id: str = Field(min_length=1, max_length=200)
    room_id: str = Field(min_length=1, max_length=100)
    event_type: str = Field(pattern='^(comment|gift)$')
    viewer_id: str = Field(default='', max_length=200)
    display_name: str = Field(default='', max_length=100)
    source_time: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    text: str = Field(default='', max_length=500)
    gift_id: str = Field(default='', max_length=200)
    gift_name: str = Field(default='', max_length=100)
    quantity: int = Field(default=1, ge=1, le=1000000000)
    quantity_mode: str = Field(default='incremental', pattern='^(incremental|cumulative)$')
    combo_id: str = Field(default='', max_length=200)
    test: bool = False

    @model_validator(mode='after')
    def complete(self):
        if self.event_type == 'comment' and not self.text:
            raise ValueError('评论内容不能为空')
        if self.quantity_mode == 'cumulative' and not self.combo_id:
            raise ValueError('累计礼物必须带稳定连击编号')
        return self


def event_key(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def ingest(service, platform, value):
    """来源事件与候选/礼物在同一事务提交，重连和重启均不重置首次接收时间。"""
    value = LiveEvent.model_validate(value)
    identity = event_key(platform, value.room_id, value.event_type, value.event_id, value.test)
    now = time.time()
    with service.lock, service.db.transaction() as db:
        previous = db.get(Entity, identity)
        if previous:
            return {'duplicate': True, 'event': dump(previous)}
        data = {**value.model_dump(), 'platform': platform, 'received_at': now}
        session = service.active(db)
        row = service.db.add(db, 'live_event', data, 'recorded', session.id if session else None, id=identity)
        if value.event_type == 'gift':
            gift_identity = event_key('gift', platform, value.room_id, value.viewer_id, value.gift_id,
                                      value.combo_id if value.quantity_mode == 'cumulative' else value.event_id,
                                      value.test)
            gift = db.get(Entity, gift_identity)
            if gift:
                total = max(gift.data['quantity'], value.quantity)
                service.db.change(gift, {**gift.data, 'quantity': total,
                                        'last_event_id': value.event_id, 'last_received_at': now})
            else:
                service.db.add(db, 'live_gift', {**data, 'last_event_id': value.event_id,
                                               'last_received_at': now}, 'recorded', row.parent, id=gift_identity)
        elif (session and session.status == 'running' and not service.suspended and not value.test
              and (value.source_time is None or now - value.source_time <= 60)):
            message = service.db.add(db, 'message', {'text': value.text, 'received_at': now,
                'source': {k: data[k] for k in ('platform', 'room_id', 'event_id', 'viewer_id',
                                               'display_name', 'source_time')}, 'live_event_id': identity},
                'candidate', session.id)
            service.db.change(row, {**data, 'message_id': message.id}, 'queued')
            candidates = [m for m in service.db.list(db, 'message', session.id) if m.status == 'candidate']
            candidates.sort(key=lambda m: (m.data.get('received_at', m.created), m.id))
            for old in candidates[:-service.config['scheduler']['candidate_limit']]:
                service.db.change(old, status='evicted')
            service.db.event(db, 'message.received', {'message_id': message.id, 'platform': platform}, session_id=session.id)
        elif value.event_type == 'comment':
            service.db.change(row, status='not_queued')
        return {'duplicate': False, 'event': dump(row)}


def normalize(platform, payload, room):
    """只识别普通弹幕/礼物；官方原始结构或版本1标准事件，缺稳定事件号拒绝。"""
    if payload.get('version') == 1:
        event = LiveEvent.model_validate(payload['event'])
        if event.room_id != room:
            raise ValueError('事件直播间与配置不一致')
        return [event.model_dump()]
    if platform == 'bilibili':
        cmd, data = payload.get('cmd'), payload.get('data', {})
        if cmd not in ('LIVE_OPEN_PLATFORM_DM', 'LIVE_OPEN_PLATFORM_SEND_GIFT'):
            return []
        event = {'event_id': str(data.get('msg_id') or ''), 'room_id': str(data.get('room_id') or room),
                 'event_type': 'comment' if cmd.endswith('_DM') else 'gift',
                 'viewer_id': str(data.get('open_id') or data.get('uid') or ''),
                 'display_name': data.get('uname', ''), 'source_time': data.get('timestamp')}
        if room and event['room_id'] != room:
            raise ValueError('B站事件直播间不匹配')
        if event['event_type'] == 'comment':
            event['text'] = data.get('msg', '')
        else:
            event.update(gift_id=str(data.get('gift_id') or ''), gift_name=data.get('gift_name', ''),
                         quantity=data.get('gift_num', 1))
        return [LiveEvent.model_validate(event).model_dump()]
    if payload.get('eventName') != 'OPEN_LIVE_DATA':
        return []
    result = []
    for data in payload.get('params', {}).get('payload', []):
        kind = data.get('msg_type')
        if kind not in (2, 3):
            continue
        event = {'event_id': str(data.get('msg_id') or ''), 'room_id': room,
                 'event_type': 'comment' if kind == 2 else 'gift',
                 'viewer_id': str(data.get('sec_open_id') or ''), 'display_name': data.get('nickname', ''),
                 'source_time': data['timestamp'] / 1000 if data.get('timestamp') is not None else None}
        if kind == 2:
            event['text'] = data.get('content', '')
        else:
            event.update(gift_id=str(data.get('sec_gift_id') or ''), gift_name=data.get('gift_name', ''),
                         quantity=data.get('gift_num', 1))
        result.append(LiveEvent.model_validate(event).model_dump())
    return result


def packet(op, body=b''):
    return struct.pack('>IHHII', 16 + len(body), 16, 1, op, 1) + body


def unpack(data, depth=0):
    if depth > 3 or len(data) > 2**20:
        raise ValueError('B站消息超出协议上限')
    offset = 0
    while offset < len(data):
        if len(data) - offset < 16:
            raise ValueError('B站消息头不完整')
        length, header, version, op, _ = struct.unpack_from('>IHHII', data, offset)
        if not 16 <= header <= length <= len(data) - offset:
            raise ValueError('B站消息长度错误')
        body = data[offset + header:offset + length]
        if version == 2:
            decoder = zlib.decompressobj()
            expanded = decoder.decompress(body, 2**20 + 1)
            if len(expanded) > 2**20 or decoder.unconsumed_tail:
                raise ValueError('压缩消息过大')
            yield from unpack(expanded, depth + 1)
        elif version == 3:
            decoder = brotli.Decompressor()
            expanded = bytearray()
            for i in range(0, len(body), 64):
                expanded.extend(decoder.process(body[i:i + 64]))
                if len(expanded) > 2**20:
                    raise ValueError('压缩消息过大')
            yield from unpack(bytes(expanded), depth + 1)
        else:
            yield op, body
        offset += length


def signed_headers(body, access, secret, timestamp=None, nonce=None):
    headers = {'x-bili-accesskeyid': access, 'x-bili-content-md5': hashlib.md5(body).hexdigest(),
               'x-bili-signature-method': 'HMAC-SHA256', 'x-bili-signature-nonce': nonce or uuid.uuid4().hex,
               'x-bili-signature-version': '1.0', 'x-bili-timestamp': str(timestamp or int(time.time()))}
    content = '\n'.join(f'{key}:{headers[key]}' for key in sorted(headers))
    return {**headers, 'Authorization': hmac.new(secret.encode(), content.encode(), hashlib.sha256).hexdigest(),
            'Content-Type': 'application/json', 'Accept': 'application/json'}


class LiveInputs:
    """每平台一个显式启动的接收器；退出可取消，最多5次退避重连。"""
    def __init__(self, service):
        self.service = service
        self.lock = threading.RLock()
        self.workers = {}
        self.states = {}

    def settings(self, platform, private=False):
        if platform not in ('douyin', 'bilibili'):
            raise ValueError('不支持的平台')
        with self.service.db.transaction() as db:
            row = db.get(Entity, 'live_input_' + platform)
            data = dict(row.data) if row else LiveConnection().model_dump(exclude={'access_key_secret', 'identity_code', 'bridge_token', 'clear_credentials'})
        refs = data.pop('credential_refs', {})
        for key in ('access_key_secret', 'identity_code', 'bridge_token'):
            data['has_' + key] = bool(refs.get(key))
            if private:
                data[key] = self.service.vault.get(refs[key]) if refs.get(key) else ''
        return data

    def save(self, platform, values):
        self.settings(platform)
        if platform == 'douyin' and values.mode != 'bridge':
            raise ValueError('抖音当前使用本地授权事件桥')
        with self.lock:
            if platform in self.workers and self.workers[platform]['thread'].is_alive():
                raise ValueError('请先断开平台接收再修改配置')
            data = values.model_dump(exclude={'access_key_secret', 'identity_code', 'bridge_token', 'clear_credentials'})
            with self.service.lock, self.service.db.transaction() as db:
                row = db.get(Entity, 'live_input_' + platform)
                refs = dict(row.data.get('credential_refs', {})) if row else {}
                for key in ('access_key_secret', 'identity_code', 'bridge_token'):
                    if values.clear_credentials:
                        refs.pop(key, None)
                    if getattr(values, key):
                        refs[key] = self.service.vault.put(getattr(values, key))
                data['credential_refs'] = refs
                if row:
                    self.service.db.change(row, data)
                else:
                    self.service.db.add(db, 'settings', data, id='live_input_' + platform)
        return self.settings(platform)

    def status(self):
        with self.lock:
            return {p: dict(self.states.get(p, {'status': 'disconnected'})) for p in ('bilibili', 'douyin')}

    def set_state(self, platform, **data):
        with self.lock:
            self.states[platform] = {**self.states.get(platform, {}), **data}

    def start(self, platform):
        with self.lock:
            config = self.settings(platform, True)
            if platform in self.workers and self.workers[platform]['thread'].is_alive():
                return self.status()[platform]
            if not config['room_id'] and config['mode'] == 'bridge':
                raise ValueError('请填写直播间编号')
            if config['mode'] == 'bilibili_open' and not all(config.get(k) for k in
                    ('app_id', 'access_key_id', 'access_key_secret', 'identity_code')):
                raise ValueError('请填写B站应用ID、AccessKey、Secret及主播身份码')
            worker = {'stop': threading.Event(), 'socket': None}
            worker['thread'] = threading.Thread(target=self.run, args=(platform, config, worker), daemon=True)
            self.workers[platform] = worker
            self.states[platform] = {'status': 'connecting', 'error': '', 'received': 0, 'rejected': 0,
                                     'test_mode': config.get('test_mode', False)}
            worker['thread'].start()
            return self.status()[platform]

    def stop(self, platform):
        self.settings(platform)
        with self.lock:
            worker = self.workers.get(platform)
            if worker:
                worker['stop'].set()
                socket = worker.get('socket')
                if socket:
                    socket.close()
            self.set_state(platform, status='disconnected')
        if worker:
            worker['thread'].join(timeout=6)
        return self.status()[platform]

    def shutdown(self):
        for platform in ('bilibili', 'douyin'):
            self.stop(platform)

    def deliver(self, platform, payload, room, test_mode=False):
        try:
            for value in normalize(platform, payload, room):
                value['test'] = value.get('test', False) or test_mode
                ingest(self.service, platform, value)
                with self.lock:
                    state = self.states[platform]
                    state.update(received=state.get('received', 0) + 1, last_event_at=time.time())
        except (ValueError, TypeError, KeyError):
            with self.lock:
                state = self.states[platform]
                state['rejected'] = state.get('rejected', 0) + 1

    def run(self, platform, config, worker):
        game = None
        def api(path, data):
            body = json.dumps(data, separators=(',', ':')).encode()
            response = httpx.post('https://live-open.biliapi.com' + path, content=body,
                headers=signed_headers(body, config['access_key_id'], config['access_key_secret']), timeout=5)
            response.raise_for_status()
            result = response.json()
            if result.get('code') != 0:
                raise ValueError('B站开放平台拒绝请求（请核对应用权限及主播身份码）')
            return result.get('data', {})
        try:
            if config['mode'] == 'bilibili_open':
                info = api('/v2/app/start', {'code': config['identity_code'], 'app_id': config['app_id']})
                game = info['game_info']['game_id']
                wsinfo = info['websocket_info']
                url = wsinfo['wss_link'][0]
                room = str(info.get('anchor_info', {}).get('room_id') or config['room_id'])
                auth = wsinfo['auth_body'].encode()
                if urlsplit(url).scheme != 'wss':
                    raise ValueError('B站长连地址必须使用TLS')
            else:
                url, room, auth = config['bridge_url'], config['room_id'], None
            for attempt in range(6):
                if worker['stop'].is_set():
                    break
                try:
                    headers = {'Authorization': 'Bearer ' + config['bridge_token']} if config.get('bridge_token') else None
                    with connect(url, additional_headers=headers, open_timeout=5, close_timeout=1,
                                 max_size=2**20, max_queue=8, proxy=None) as ws:
                        worker['socket'] = ws
                        if auth:
                            ws.send(packet(7, auth))
                        else:
                            self.set_state(platform, status='connected', error='', room_id=room, route='local_bridge')
                        heartbeat = 0
                        last_response = time.monotonic()
                        while not worker['stop'].is_set():
                            if auth and time.monotonic() - heartbeat >= 20:
                                ws.send(packet(2))
                                api('/v2/app/heartbeat', {'game_id': game})
                                heartbeat = time.monotonic()
                            if auth and time.monotonic() - last_response > 60:
                                raise ValueError('B站心跳或认证响应超时')
                            try:
                                raw = ws.recv(timeout=1)
                            except TimeoutError:
                                continue
                            if auth:
                                for op, body in unpack(raw):
                                    if op in (3, 8):
                                        last_response = time.monotonic()
                                    if op == 8:
                                        if json.loads(body).get('code') != 0:
                                            raise ValueError('B站长连认证失败')
                                        self.set_state(platform, status='connected', error='', room_id=room, route='bilibili_open')
                                    elif op == 5:
                                        self.deliver(platform, json.loads(body), room, config.get('test_mode', False))
                            else:
                                self.deliver(platform, json.loads(raw), room, config.get('test_mode', False))
                except Exception:
                    if worker['stop'].is_set():
                        break
                    self.set_state(platform, status='failed' if attempt == 5 else 'reconnecting',
                                   error='接收连接失败，请检查工具是否启动、网络及平台凭据/权限', attempt=attempt + 1)
                    if worker['stop'].wait(min(15, 2 ** attempt)):
                        break
                finally:
                    worker['socket'] = None
        except Exception:
            self.set_state(platform, status='failed', error='平台初始化失败，请检查应用权限、身份码及网络')
        finally:
            if game:
                try:
                    api('/v2/app/end', {'app_id': config['app_id'], 'game_id': game})
                except Exception:
                    pass
            if worker['stop'].is_set():
                self.set_state(platform, status='disconnected')
