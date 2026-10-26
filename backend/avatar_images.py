"""人物人设图原样上传与列出，不参与任何生成或素材处理。"""
from PIL import Image, UnidentifiedImageError
from .database import Entity, dump

MAX_BYTES = 20 * 1024**2
FORMATS = {'PNG': 'image/png', 'JPEG': 'image/jpeg', 'WEBP': 'image/webp', 'GIF': 'image/gif'}


def upload(service, avatar_id, file):
    with service.db.transaction() as db:
        service.avatar(db, avatar_id)
    stream = file.file
    stream.seek(0, 2)
    if not 0 < stream.tell() <= MAX_BYTES:
        raise ValueError('图片不能为空且每张不得超过20MB')
    stream.seek(0)
    try:
        with Image.open(stream) as image:
            mime = FORMATS.get(image.format)
            if not mime:
                raise ValueError('请上传PNG、JPEG、WebP或GIF图片')
            image.verify()
    except (OSError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise ValueError('图片文件无效或无法读取') from exc
    stream.seek(0)
    obj = service.store.put(stream, MAX_BYTES)
    name = (file.filename or '图片').replace('\\', '/').rsplit('/', 1)[-1][:255] or '图片'
    with service.lock, service.db.transaction() as db:
        service.avatar(db, avatar_id)
        row = service.db.add(db, 'avatar_image', {'name': name, 'object': obj, 'mime': mime},
                             'stored', avatar_id)
        service.db.event(db, 'avatar.image_uploaded', {'avatar_id': avatar_id, 'image_id': row.id})
        return dump(row)


def listing(service, avatar_id):
    with service.db.transaction() as db:
        service.avatar(db, avatar_id)
        return [dump(row) for row in service.db.list(db, 'avatar_image', avatar_id)]


def image_file(service, avatar_id, image_id):
    with service.db.transaction() as db:
        service.avatar(db, avatar_id)
        row = db.get(Entity, image_id)
        if not row or row.kind != 'avatar_image' or row.parent != avatar_id:
            raise ValueError('该人物下不存在这张图片')
        return row.data.copy()
