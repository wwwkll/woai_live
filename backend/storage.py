"""内容寻址 BlobStore；用户文件名不参与 key。"""
import hashlib
import os
import tempfile
from pathlib import Path
from .config import env, project_path


def safe_key(key):
    if not key or key.startswith('/') or '\\' in key or any(p in ('', '.', '..') for p in key.split('/')):
        raise ValueError('非法对象 key')
    return key


class LocalStore:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, key):
        path = (self.root / safe_key(key)).resolve()
        if not path.is_relative_to(self.root):
            raise ValueError('对象越界')
        return path

    def put(self, stream, limit):
        digest = hashlib.sha256()
        size = 0
        fd, name = tempfile.mkstemp(dir=self.root, prefix='.pending-')
        try:
            with os.fdopen(fd, 'wb') as target:
                while chunk := stream.read(1024 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise ValueError('文件超过导入大小限制')
                    digest.update(chunk)
                    target.write(chunk)
            checksum = digest.hexdigest()
            key = 'sha256/' + checksum
            dest = self.path(key)
            dest.parent.mkdir(parents=True, exist_ok=True)
            def verify_existing():
                # 不替换正在预览的同内容对象；Windows打开句柄可能禁止替换。
                with dest.open('rb') as existing:
                    if dest.stat().st_size != size or hashlib.file_digest(existing, 'sha256').hexdigest() != checksum:
                        raise ValueError('已存在对象校验失败，请检查受管素材库')
                os.utime(dest, None)
            if dest.exists():
                verify_existing()
            else:
                try:
                    os.replace(name, dest)
                except (PermissionError, FileExistsError):
                    # 并发写入同一内容时，另一个线程可能已先完成 replace。
                    if not dest.exists():
                        raise
                    verify_existing()
            return {'key': key, 'checksum': checksum, 'size': size}
        finally:
            Path(name).unlink(missing_ok=True)

    def get(self, key):
        return self.path(key).open('rb')

    def stat(self, key):
        return self.path(key).stat().st_size

    def delete(self, key):
        self.path(key).unlink(missing_ok=True)


class S3Store:
    def __init__(self, config, cache):
        import boto3
        self.config = config
        self.cache = LocalStore(cache)
        self.client = boto3.client('s3', endpoint_url=config['endpoint_url'], region_name=config['region'],
                                  aws_access_key_id=env(config['access_key_env']),
                                  aws_secret_access_key=env(config['secret_key_env']), verify=config['verify_tls'],
                                  config=__import__('botocore.config', fromlist=['Config']).Config(
                                      s3={'addressing_style': config['addressing_style']}, retries={'max_attempts': 2}))

    def key(self, key):
        return self.config['prefix'].strip('/') + '/' + safe_key(key)

    def put(self, stream, limit):
        result = self.cache.put(stream, limit)
        with self.cache.get(result['key']) as source:
            self.client.upload_fileobj(source, self.config['bucket'], self.key(result['key']))
        return result

    def path(self, key):
        path = self.cache.path(key)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix('.pending')
            self.client.download_file(self.config['bucket'], self.key(key), str(temporary))
            if hashlib.sha256(temporary.read_bytes()).hexdigest() != key.split('/')[-1]:
                temporary.unlink()
                raise ValueError('下载对象校验失败')
            os.replace(temporary, path)
        return path

    def get(self, key):
        return self.path(key).open('rb')

    def stat(self, key):
        return self.client.head_object(Bucket=self.config['bucket'], Key=self.key(key))['ContentLength']

    def delete(self, key):
        self.client.delete_object(Bucket=self.config['bucket'], Key=self.key(key))


def create_store(config):
    s = config['storage']
    return LocalStore(project_path(s['local_root'])) if s['driver'] == 'local' else S3Store(s['s3'], project_path(config['cache']['root']) / 'objects')
