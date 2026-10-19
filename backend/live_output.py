"""两平台推流配置；地址和串流密钥只保存本机凭据引用。"""
from urllib.parse import urlsplit
from pydantic import Field, model_validator
from .schemas import Strict
from .database import Entity


class StreamSettings(Strict):
    server_url: str = Field(default='', max_length=2000)
    stream_key: str = Field(default='', max_length=2000)
    clear_credentials: bool = False
    width: int = Field(default=1280, ge=128, le=1920)
    height: int = Field(default=720, ge=128, le=1920)
    bitrate_kbps: int = Field(default=4000, ge=300, le=15000)

    @model_validator(mode='after')
    def valid(self):
        if self.width % 2 or self.height % 2 or self.width * self.height > 1920 * 1080:
            raise ValueError('推流尺寸须为偶数且不超过1920×1080像素总量')
        if self.server_url:
            u = urlsplit(self.server_url)
            if u.scheme not in ('rtmp', 'rtmps') or not u.hostname or u.username or u.password or u.fragment:
                raise ValueError('请填写有效RTMP/RTMPS推流地址')
        if any(c in self.server_url + self.stream_key for c in '\r\n\x00'):
            raise ValueError('推流信息含非法控制字符')
        return self


def settings(service, platform, values=None, private=False):
    if platform not in ('bilibili', 'douyin'):
        raise ValueError('不支持的平台')
    with service.lock, service.db.transaction() as db:
        row = db.get(Entity, 'stream_output_' + platform)
        data = dict(row.data) if row else StreamSettings().model_dump(exclude={'server_url', 'stream_key', 'clear_credentials'})
        if values is not None:
            refs = dict(data.get('credential_refs', {}))
            if values.clear_credentials:
                refs = {}
            for key in ('server_url', 'stream_key'):
                if getattr(values, key):
                    refs[key] = service.vault.put(getattr(values, key))
            data = {**values.model_dump(exclude={'server_url', 'stream_key', 'clear_credentials'}), 'credential_refs': refs}
            if row:
                service.db.change(row, data)
            else:
                service.db.add(db, 'settings', data, id='stream_output_' + platform)
        refs = data.pop('credential_refs', {})
        result = {**data, 'has_server_url': bool(refs.get('server_url')), 'has_stream_key': bool(refs.get('stream_key')),
                  'platform': platform, 'fps': 25}
        if private:
            server = service.vault.get(refs['server_url']) if refs.get('server_url') else ''
            key = service.vault.get(refs['stream_key']) if refs.get('stream_key') else ''
            if not server:
                raise ValueError('请先在后台配置该平台推流地址及所需密钥')
            result['target'] = server.rstrip('/') + '/' + key.lstrip('/') if key else server
        return result
