"""显式指定服务源码后的进程内契约测试；不启动端口，不加载模型。"""
import hashlib
import importlib.util
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.adapters import LocalLipSync


@pytest.fixture
def contract(tmp_path, monkeypatch):
    configured = os.environ.get('WOAI_MUSETALK_SOURCE')
    if not configured:
        pytest.skip('设置WOAI_MUSETALK_SOURCE为已确认的MuseTalk源码目录后执行契约测试')
    root = Path(configured).resolve()
    files = [root / 'avatar_store.py', root / 'lipsync_service.py']
    before = [hashlib.sha256(p.read_bytes()).hexdigest() for p in files]
    monkeypatch.setattr(sys, 'dont_write_bytecode', True)
    modules = []
    for name, file in zip(('avatar_store', 'woai_musetalk_contract'), files):
        spec = importlib.util.spec_from_file_location(name, file)
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)
        modules.append(module)
    store_module, server_module = modules
    engine = server_module.LipsyncEngine.__new__(server_module.LipsyncEngine)
    engine.avatars_root = str(tmp_path / 'avatars')
    Path(engine.avatars_root).mkdir()
    engine.avatar_store = store_module.AvatarStore(engine.avatars_root)
    engine.avatar_cache = {}
    engine._cache_lock = threading.RLock()
    engine.render_lock = threading.Lock()
    engine.version, engine.extra_margin, engine.vae_type, engine.fps = 'v15', 10, 'sd-vae', 25
    engine._log = lambda message: None
    def build(src, avatars_root, cancel, stats=None, key=None):
        directory = Path(avatars_root) / key
        frames = directory / 'frames'
        frames.mkdir(parents=True)
        frame = frames / '0.png'
        frame.write_bytes(b'frame')
        source = directory / 'source.mp4'
        source.write_bytes(Path(src).read_bytes())
        return {'dir': str(directory), 'img_list': [str(frame)], 'src_copy': str(source),
                'latents': [1], 'fps': 25}
    engine._build_avatar = build
    app = server_module.build_app(engine, SimpleNamespace(idle_grace=1), 'contract-token')
    source = tmp_path / 'input.mp4'
    source.write_bytes(b'contract-video')
    with TestClient(app) as remote:
        def forward(request):
            result = remote.request(request.method, str(request.url),
                                    headers=dict(request.headers), content=request.content)
            return httpx.Response(result.status_code, json=result.json())
        original = httpx.Client
        monkeypatch.setattr(httpx, 'Client', lambda *a, **kw:
                            original(*a, transport=httpx.MockTransport(forward), **kw))
        client = LocalLipSync('http://testserver', 'contract-token')
        client.cache_reference = {'owner_id': 'woai-contract', 'reference_id': 'asset:one:proxy'}
        yield client, engine, source
    assert before == [hashlib.sha256(p.read_bytes()).hexdigest() for p in files], '测试期间服务源码变动，需重新核对'


def test_prepare_force_inventory_and_delete_against_service_source(contract):
    client, engine, source = contract
    first = client.prepare_avatar(source)
    assert first['_reference_registered'] and first['cached'] is False
    warm = client.prepare_avatar(source)
    assert warm['cached'] is True and warm['cache_generation'] == first['cache_generation']
    rebuilt = client.prepare_avatar(source, force=True)
    assert rebuilt['rebuilt'] and rebuilt['cache_generation'] != first['cache_generation']
    inventory = client.avatar_inventory()
    assert inventory['complete'] and inventory['statistics_complete'] is False
    assert inventory['items'][0]['runtime_references'] is None
    args = (client.cache_reference['owner_id'], client.cache_reference['reference_id'])
    assert client.release_avatar(first['key'], first['cache_generation'], *args)['status'] == 'conflict'
    assert client.release_avatar(rebuilt['key'], rebuilt['cache_generation'], *args)['status'] == 'deleted'
    assert client.release_avatar(rebuilt['key'], rebuilt['cache_generation'], *args)['status'] == 'not_found'


def test_deferred_and_unknown_ownership_are_preserved(contract):
    client, engine, source = contract
    result = client.prepare_avatar(source)
    args = (client.cache_reference['owner_id'], client.cache_reference['reference_id'])
    with engine.render_lock:
        assert client.release_avatar(result['key'], result['cache_generation'], *args)['status'] == 'deferred_in_use'
    # 新prepare取消待删除并重新登记；模拟当前jobs对未知调用方的持久保护。
    result = client.prepare_avatar(source)
    with engine._cache_lock:
        engine.avatar_store.register(result['key'], None, None)
    released = client.release_avatar(result['key'], result['cache_generation'], *args)
    assert released['status'] == 'retained_shared' and released['unknown_ownership'] is True
    assert released['freed_bytes'] == 0
