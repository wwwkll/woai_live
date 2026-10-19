"""平台来源去重、礼物分流、真实WebSocket替身和凭据边界。"""
import hashlib
import hmac
import json
import struct
import threading
import time
import zlib

import brotli
import pytest
from websockets.sync.server import serve

from backend.database import Entity
from backend.live_platforms import LiveEvent, ingest, normalize, packet, unpack, signed_headers
from test_core import client, started


def event(id='e1', type='comment', **extra):
    return {'event_id': id, 'room_id': '123', 'event_type': type, 'text': '你好' if type == 'comment' else '',
            'viewer_id': 'u1', 'display_name': '观众', **extra}


def test_source_dedupe_persists_and_identical_text_distinct_events_queue(client):
    started(client)
    a = ingest(client.service, 'bilibili', event())
    assert not a['duplicate']
    assert ingest(client.service, 'bilibili', event())['duplicate']
    ingest(client.service, 'bilibili', event('e2'))
    ingest(client.service, 'douyin', event())
    with client.service.db.transaction() as db:
        rows = client.service.db.list(db, 'message')
        assert len(rows) == 3
        assert rows[0].data['source']['display_name'] == '观众'
        assert len(client.service.db.list(db, 'task')) == 0


def test_gifts_never_enter_ai_queue_and_cumulative_updates_not_summed(client):
    started(client)
    for i, count in enumerate((1, 3, 2, 5)):
        ingest(client.service, 'douyin', event(str(i), 'gift', gift_id='flower', quantity=count,
                                             quantity_mode='cumulative', combo_id='combo'))
    assert ingest(client.service, 'douyin', event('3', 'gift', quantity=5))['duplicate']
    client.service.tick()
    with client.service.db.transaction() as db:
        assert not client.service.db.list(db, 'message')
        assert not client.service.db.list(db, 'task')
        assert not client.service.db.list(db, 'model_call')
        rows = client.service.db.list(db, 'live_gift')
        assert len(rows) == 1 and rows[0].data['quantity'] == 5
    assert len(client.get('/api/live-records?kind=gift&platform=douyin').json()['items']) == 1


def test_idle_paused_stale_test_events_record_without_late_queue(client):
    ingest(client.service, 'douyin', event('before'))
    started(client)
    ingest(client.service, 'douyin', event('before'))
    ingest(client.service, 'douyin', event('old', source_time=time.time() - 120))
    ingest(client.service, 'douyin', event('test', test=True))
    client.post('/api/sessions/pause')
    ingest(client.service, 'douyin', event('paused'))
    with client.service.db.transaction() as db:
        assert not client.service.db.list(db, 'message')
        assert len(client.service.db.list(db, 'live_event')) == 4


def test_queue_capacity_unchanged_by_gifts(client):
    started(client)
    for i in range(8):
        ingest(client.service, 'bilibili', event('m' + str(i)))
        ingest(client.service, 'bilibili', event('g' + str(i), 'gift'))
    with client.service.db.transaction() as db:
        rows = client.service.db.list(db, 'message')
        assert sum(r.status == 'candidate' for r in rows) == 5
        assert len(client.service.db.list(db, 'live_gift')) == 8


def test_official_douyin_and_bilibili_event_mapping():
    payload = {'eventName': 'OPEN_LIVE_DATA', 'params': {'payload': [
        {'msg_id': 'e', 'msg_type': 2, 'content': '欢迎', 'timestamp': 100000, 'sec_open_id': 'u', 'nickname': '甲'},
        {'msg_id': 'g', 'msg_type': 3, 'sec_gift_id': 'rose', 'gift_num': 3},
        {'msg_id': 'like', 'msg_type': 1, 'like_num': 4}]}}
    comment, gift = normalize('douyin', payload, '123')
    assert comment['source_time'] == 100 and comment['text'] == '欢迎'
    assert gift['quantity'] == 3 and gift['gift_name'] == ''
    mapped = normalize('bilibili', {'cmd': 'LIVE_OPEN_PLATFORM_SEND_GIFT', 'data': {
        'msg_id': 'g', 'room_id': 123, 'uid': 777, 'gift_num': 2, 'gift_name': '花'}}, '')[0]
    assert mapped['viewer_id'] == '777' and mapped['gift_name'] == '花'
    assert normalize('bilibili', {'cmd': 'LIVE_OPEN_PLATFORM_SUPER_CHAT'}, '123') == []
    with pytest.raises(ValueError):
        LiveEvent.model_validate(event(quantity_mode='cumulative'))


def test_binary_protocol_nested_and_corrupt_frames():
    raw = packet(5, b'{"cmd":"hello"}') + packet(3, b'1234')
    for version, compress in ((2, zlib.compress), (3, brotli.compress)):
        compressed = compress(raw)
        data = struct.pack('>IHHII', 16 + len(compressed), 16, version, 5, 1) + compressed
        assert list(unpack(data)) == [(5, b'{"cmd":"hello"}'), (3, b'1234')]
    for broken in (raw[:3], struct.pack('>IHHII', 5, 16, 1, 5, 1)):
        with pytest.raises(ValueError):
            list(unpack(broken))
    huge = zlib.compress(b'x' * (2**20 + 1))
    with pytest.raises(ValueError):
        list(unpack(struct.pack('>IHHII', 16 + len(huge), 16, 2, 5, 1) + huge))


def test_bili_signature_sorted_headers_and_body_exact():
    body = b'{"app_id":1}'
    headers = signed_headers(body, 'access', 'secret', timestamp=123, nonce='nonce')
    signing = '\n'.join(k + ':' + headers[k] for k in sorted(headers) if k.startswith('x-bili-'))
    assert headers['Authorization'] == hmac.new(b'secret', signing.encode(), hashlib.sha256).hexdigest()
    assert headers['x-bili-content-md5'] == hashlib.md5(body).hexdigest()
    assert headers['x-bili-signature-version'] == '1.0'


def test_credentials_masked_and_loopback_bridge_validation(client):
    data = {'room_id': '123', 'access_key_secret': 'secret-123', 'identity_code': 'identity-123', 'bridge_token': 'token-123'}
    saved = client.put('/api/live-inputs/douyin', json=data)
    assert saved.status_code == 200, saved.text
    assert saved.json()['has_access_key_secret']
    response = client.get('/api/live-inputs').text
    for key in ('secret-123', 'identity-123', 'token-123', 'credential_refs'):
        assert key not in response
    assert client.put('/api/live-inputs/douyin', json={'bridge_url': 'ws://remote.example/ws'}).status_code == 422
    assert client.post('/api/live-inputs/bilibili/connect').status_code == 409
    assert client.post('/api/live-inputs/invalid/connect').status_code == 409


def test_real_local_websocket_receive_dedupe_and_disconnect(client):
    started(client)
    release = threading.Event()
    def handler(ws):
        payload = json.dumps({'version': 1, 'event': event()})
        ws.send(payload)
        ws.send(payload)
        ws.send(json.dumps({'version': 1, 'event': event('gift', 'gift', gift_name='花')}))
        release.wait(4)
    with serve(handler, '127.0.0.1', 0) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        port = server.socket.getsockname()[1]
        saved = client.put('/api/live-inputs/douyin', json={'room_id': '123', 'bridge_url': f'ws://127.0.0.1:{port}'})
        assert saved.status_code == 200
        assert client.post('/api/live-inputs/douyin/connect').status_code == 200
        end = time.monotonic() + 4
        while time.monotonic() < end:
            if client.get('/api/live-inputs').json()['states']['douyin'].get('received') == 3:
                break
            time.sleep(.03)
        assert client.get('/api/live-inputs').json()['states']['douyin']['status'] == 'connected'
        with client.service.db.transaction() as db:
            assert len(client.service.db.list(db, 'message')) == 1
            assert len(client.service.db.list(db, 'live_gift')) == 1
        release.set()
        assert client.post('/api/live-inputs/douyin/disconnect').json()['status'] == 'disconnected'


def test_stream_config_secrets_resolve_only_authenticated_active_session(client):
    saved = client.put('/api/streaming/settings/bilibili', json={
        'server_url': 'rtmp://example.test/live', 'stream_key': 'private-key'})
    assert saved.status_code == 200
    assert 'private-key' not in saved.text and 'example.test' not in saved.text
    assert client.post('/api/streaming/resolve/bilibili').status_code == 409
    started(client)
    resolved = client.post('/api/streaming/resolve/bilibili')
    assert resolved.json()['target'] == 'rtmp://example.test/live/private-key'
    assert client.post('/api/streaming/resolve/bilibili', headers={'x-control-token': 'wrong'}).status_code == 403
    assert client.get('/api/streaming/settings').json()['bilibili']['has_stream_key']
    assert client.put('/api/streaming/settings/douyin', json={'server_url': 'https://example.test'}).status_code == 422
    assert client.put('/api/streaming/settings/douyin', json={'width': 129}).status_code == 422


def test_invalid_credentials_not_echoed_in_validation_errors(client):
    result = client.put('/api/streaming/settings/douyin', json={'server_url': 'https://secret.test/key',
                                                              'stream_key': 'private-secret'})
    assert result.status_code == 422
    assert 'private-secret' not in result.text and 'secret.test' not in result.text
    with pytest.raises(ValueError, match='直播间'):
        normalize('douyin', {'version': 1, 'event': event(room_id='other')}, '123')


def test_official_bili_start_auth_heartbeat_receive_end_lifecycle(client, monkeypatch):
    import backend.live_platforms as live
    started(client)
    calls, sent = [], []
    def post(url, content, headers, timeout):
        calls.append((url, json.loads(content)))
        class Response:
            def raise_for_status(self): pass
            def json(self):
                return {'code': 0, 'data': {'game_info': {'game_id': 'game'},
                    'anchor_info': {'room_id': 123}, 'websocket_info': {
                        'wss_link': ['wss://bili.test/sub'], 'auth_body': '{"key":"auth"}'}}}
        return Response()
    class Socket:
        def __init__(self): self.i = 0
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def close(self): pass
        def send(self, raw): sent.append(raw)
        def recv(self, timeout):
            self.i += 1
            if self.i == 1: return packet(8, b'{"code":0}')
            if self.i == 2:
                return packet(5, json.dumps({'cmd': 'LIVE_OPEN_PLATFORM_DM', 'data': {
                    'msg_id': 'official', 'room_id': 123, 'msg': '真实结构'}}).encode())
            time.sleep(.01)
            raise TimeoutError()
    monkeypatch.setattr(live.httpx, 'post', post)
    monkeypatch.setattr(live, 'connect', lambda *args, **kwargs: Socket())
    assert client.put('/api/live-inputs/bilibili', json={'mode': 'bilibili_open', 'app_id': 1,
        'access_key_id': 'access', 'access_key_secret': 'secret', 'identity_code': 'identity'}).status_code == 200
    client.post('/api/live-inputs/bilibili/connect')
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        if client.get('/api/live-inputs').json()['states']['bilibili'].get('received') == 1: break
        time.sleep(.02)
    assert client.get('/api/live-inputs').json()['states']['bilibili']['status'] == 'connected'
    client.post('/api/live-inputs/bilibili/connect')  # 不重复开启官方场次。
    client.post('/api/live-inputs/bilibili/disconnect')
    assert sum(url.endswith('/start') for url, _ in calls) == 1
    assert any(url.endswith('/heartbeat') and data == {'game_id': 'game'} for url, data in calls)
    assert calls[-1][0].endswith('/end') and calls[-1][1]['game_id'] == 'game'
    assert list(unpack(sent[0])) == [(7, b'{"key":"auth"}')]
    assert any(list(unpack(raw))[0][0] == 2 for raw in sent)
