"""人物图片仅原样保存；不触发素材、姿态或模型处理。"""
import io
from PIL import Image
from backend.database import Entity
from test_core import client, started


def picture(format='PNG'):
    data = io.BytesIO()
    Image.new('RGB', (12, 16), (20, 90, 130)).save(data, format)
    return data.getvalue()


def upload(client, owner='avatar', name='人设图.png', data=None):
    return client.post(f'/api/avatars/{owner}/images', files={
        'file': (name, picture() if data is None else data, 'image/png')})


def test_multiple_images_original_bytes_and_no_processing(client):
    with client.service.db.transaction() as db:
        original = db.get(Entity, 'avatar').data.copy()
        pose_count = len(client.service.db.list(db, 'pose'))
    queue_size = client.service.pipeline.qsize()
    first = upload(client).json()
    second = upload(client, name='第二张.jpg', data=picture('JPEG')).json()
    rows = client.get('/api/avatars/avatar/images').json()
    assert {r['id'] for r in rows} == {first['id'], second['id']}
    response = client.get(f"/api/avatars/avatar/images/{first['id']}/file")
    assert response.content == picture()
    assert response.headers['content-type'] == 'image/png'
    assert client.get(f"/api/avatars/avatar/images/{second['id']}/file").headers['content-type'] == 'image/jpeg'
    with client.service.db.transaction() as db:
        assert db.get(Entity, 'avatar').data == original
        assert len(client.service.db.list(db, 'pose')) == pose_count
        assert not client.service.db.list(db, 'asset')
        assert not client.service.db.list(db, 'task')
    assert client.service.pipeline.qsize() == queue_size


def test_owner_isolation_and_avatar_deletion(client):
    owner = client.post('/api/avatars', json={'name': '第二人物'}).json()['id']
    row = upload(client, owner=owner).json()
    assert client.get('/api/avatars/avatar/images').json() == []
    assert client.get(f"/api/avatars/avatar/images/{row['id']}/file").status_code == 409
    assert upload(client, owner='missing').status_code == 409
    assert client.delete('/api/avatars/' + owner).status_code == 200
    with client.service.db.transaction() as db:
        assert db.get(Entity, row['id']) is None


def test_invalid_file_limits_and_authentication(client, monkeypatch):
    assert upload(client, data=b'not an image').status_code == 409
    assert upload(client, data=b'').status_code == 409
    from backend import avatar_images
    monkeypatch.setattr(avatar_images, 'MAX_BYTES', 10)
    assert upload(client).status_code == 409
    assert client.post('/api/avatars/avatar/images', headers={'x-control-token': 'wrong'},
                       files={'file': ('x.png', picture(), 'image/png')}).status_code == 403
    assert client.get('/api/avatars/avatar/images').json() == []


def test_upload_during_session_does_not_change_avatar_or_session(client):
    session = started(client)
    with client.service.db.transaction() as db:
        before = db.get(Entity, 'avatar').version
    assert upload(client).status_code == 200
    with client.service.db.transaction() as db:
        assert db.get(Entity, 'avatar').version == before
        assert db.get(Entity, session['id']).status == 'running'
