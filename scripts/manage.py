"""显式迁移、备份恢复、模拟样片和文档检查；只操作本项目资源。"""
import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
import sqlite3
from contextlib import closing
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.config import load, project_path
from backend.database import Database, Entity
from backend.storage import create_store
from backend.media import ffmpeg


def migrate(args):
    from alembic.config import Config
    from alembic import command
    os.environ['WOAI_SIMULATION']='1' if args.simulation else '0'
    if args.config:
        os.environ['WOAI_CONFIG']=str(project_path(args.config))
    command.upgrade(Config(str(ROOT/'alembic.ini')), 'head')


def ensure_stopped(db):
    from sqlalchemy import text
    with db.transaction() as session:
        # 升级前旧schema还没有group_id，备份前不能使用新ORM加载整行。
        statuses = session.execute(text("SELECT status FROM entities WHERE kind='session'"))
        if any(row[0] in ('running','paused','pausing','ending','faulted') for row in statuses):
            raise ValueError('请结束会话后备份/恢复')


def check_video_groups(args):
    from sqlalchemy import select
    from backend.database import VideoGroup
    from backend.video_groups import shared
    database = Database(load(args.config, args.simulation))
    try:
        with database.transaction() as db:
            assets = database.list(db, 'asset')
            groups = {g.id: g for g in db.scalars(select(VideoGroup))}
            avatars = database.list(db, 'avatar')
            default = avatars[0].id if avatars else 'avatar'
            missing, wrong_owner, inconsistent = [], [], []
            for asset in assets:
                group = groups.get(asset.group_id)
                if group is None:
                    missing.append(asset.id)
                elif group.avatar_id != (asset.data.get('avatar_id') or default):
                    wrong_owner.append(asset.id)
                elif asset.status != 'removed':
                    group_shared = shared(group.data)
                    asset_shared = shared(asset.data)
                    # 旧组没有description时，成员说明尚未迁移为组说明，不据此判为不一致。
                    fields = [k for k in group_shared
                              if k != 'description' or 'description' in group.data]
                    if any(asset_shared[k] != group_shared[k] for k in fields):
                        inconsistent.append(asset.id)
            report = {'assets': len(assets), 'groups': len(groups), 'missing_group': missing,
                      'wrong_owner': wrong_owner, 'inconsistent_rules': inconsistent}
            print(json.dumps(report, ensure_ascii=False, indent=2))
            if missing or wrong_owner or inconsistent:
                raise ValueError('视频组核验失败，请检查迁移或分组数据；本命令未修改数据')
    finally:
        database.engine.dispose()


def backup(args):
    config=load(args.config,args.simulation)
    db=Database(config)
    try:
        _backup(args,config,db)
    finally:
        db.engine.dispose()


def _backup(args,config,db):
    ensure_stopped(db)
    store=create_store(config)
    if not args.output:
        raise ValueError('必须用 --output 指定本项目备份文件')
    output=project_path(args.output)
    if not output.is_relative_to(ROOT/'data'):
        raise ValueError('备份仅写入本项目data目录')
    output.parent.mkdir(parents=True,exist_ok=True)
    if output.exists():raise ValueError('备份文件已存在，使用新的文件名')
    pending=output.with_name(output.name+'.'+uuid.uuid4().hex+'.pending')
    if config['database']['driver']!='sqlite':
        raise ValueError('MySQL备份请按部署说明使用专用账号mysqldump；不得自动读取其他项目凭据')
    objects={}
    def scan(value):
        if isinstance(value,dict):
            if 'key' in value and 'checksum' in value:objects[value['key']]=value
            for sub in value.values():scan(sub)
        elif isinstance(value,list):
            for sub in value:scan(sub)
    manifest={'version':'0.5','schema':None,'objects':objects,'simulation':True}
    with zipfile.ZipFile(pending,'x',compression=zipfile.ZIP_DEFLATED) as archive:
        with tempfile.TemporaryDirectory(dir=ROOT/'data',prefix='backup-') as directory:
            snapshot=Path(directory)/'database.sqlite3'
            with closing(sqlite3.connect(project_path(config['database']['path']))) as source,closing(sqlite3.connect(snapshot)) as target:
                source.backup(target)
                version = target.execute('SELECT version_num FROM alembic_version').fetchall()
                if len(version) != 1 or version[0][0] not in ('0001', '0002', '0003'):
                    raise ValueError('schema不兼容')
                manifest['schema'] = version[0][0]
                # 媒体清单与会话状态必须取自同一一致性快照，不能先查活动库再复制另一时刻。
                for kind,status,data in target.execute('SELECT kind,status,data FROM entities'):
                    if kind=='session' and status in ('running','paused','pausing','ending','faulted'):
                        raise ValueError('快照中仍有活动会话，备份取消')
                    scan(json.loads(data))
            with snapshot.open('rb') as source:manifest['database_checksum']=hashlib.file_digest(source,'sha256').hexdigest()
            manifest['database_size']=snapshot.stat().st_size
            archive.write(snapshot,'database.sqlite3')
        for key,obj in objects.items():
            path=store.path(key)
            with path.open('rb') as source:digest=hashlib.file_digest(source,'sha256').hexdigest()
            if digest!=obj['checksum']:raise ValueError('对象校验失败，备份无效')
            archive.write(path,'objects/'+key)
        archive.writestr('清单.json',json.dumps(manifest,ensure_ascii=False))
    os.replace(pending,output)
    print('备份完成（不包含凭据、模型权重和缓存）:',output)


def validate_archive(archive):
    try:
        names=archive.namelist()
        if len(names)!=len(set(names)):raise ValueError('备份包含重复文件名')
        manifest=json.loads(archive.read('清单.json'))
        if not isinstance(manifest,dict) or manifest.get('schema') not in ('0001','0002','0003'):raise ValueError('schema不兼容')
        objects=manifest.get('objects')
        if not isinstance(objects,dict):raise ValueError('备份对象清单格式错误')
        from backend.storage import safe_key
        for key,obj in objects.items():
            safe_key(key)
            checksum=obj.get('checksum') if isinstance(obj,dict) else None
            if (not isinstance(checksum,str) or len(checksum)!=64 or any(c not in '0123456789abcdef' for c in checksum)
                    or key!='sha256/'+checksum or obj.get('key')!=key or type(obj.get('size')) is not int or obj['size']<0):
                raise ValueError('备份对象编号或元数据非法')
            if archive.getinfo('objects/'+key).file_size!=obj['size']:raise ValueError('备份对象大小不匹配')
            with archive.open('objects/'+key) as source:
                if hashlib.file_digest(source,'sha256').hexdigest()!=checksum:raise ValueError('备份对象不完整')
        # 临时目录固定在本项目data下；连接以只读方式验证实际schema与完整性。
        with tempfile.TemporaryDirectory(dir=ROOT/'data',prefix='restore-validate-') as directory:
            snapshot=Path(directory)/'database.sqlite3'
            with archive.open('database.sqlite3') as source,snapshot.open('wb') as target:shutil.copyfileobj(source,target)
            if manifest.get('database_checksum'):
                with snapshot.open('rb') as source:digest=hashlib.file_digest(source,'sha256').hexdigest()
                if digest!=manifest['database_checksum']:raise ValueError('数据库SHA256校验失败')
            if 'database_size' in manifest and snapshot.stat().st_size!=manifest['database_size']:raise ValueError('数据库大小不匹配')
            with closing(sqlite3.connect(snapshot.as_uri()+'?mode=ro',uri=True)) as connection:
                version=connection.execute('SELECT version_num FROM alembic_version').fetchall()
                if version!=[(manifest['schema'],)]:raise ValueError('数据库schema与清单不一致')
                if connection.execute('PRAGMA quick_check').fetchone()!=('ok',):raise ValueError('数据库完整性校验失败')
                def scan(value):
                    if isinstance(value,dict):
                        if 'key' in value and 'checksum' in value:
                            if objects.get(value['key'])!=value:raise ValueError('数据库引用对象未完整列入备份')
                        for child in value.values():scan(child)
                    elif isinstance(value,list):
                        for child in value:scan(child)
                for (data,) in connection.execute('SELECT data FROM entities'):scan(json.loads(data))
        return manifest
    except (KeyError,TypeError,sqlite3.DatabaseError,zipfile.BadZipFile) as exc:
        raise ValueError('备份schema、结构或数据库不可读取') from exc


def restore_check(args):
    with zipfile.ZipFile(project_path(args.output)) as archive:manifest=validate_archive(archive)
    print('备份清单与全部对象校验通过；尚未覆盖当前数据。恢复步骤见部署说明。')
    if not manifest.get('database_checksum'):print('旧版备份没有数据库SHA256，仅验证实际schema和数据库完整性。')
    return manifest


def restore(args):
    if not args.destination:raise ValueError('必须指定新的 --destination data/恢复目录')
    destination=project_path(args.destination)
    if not destination.is_relative_to(ROOT/'data') or destination.exists():
        raise ValueError('只允许恢复到本项目data下不存在的新目录，不覆盖现有数据')
    try:
        with zipfile.ZipFile(project_path(args.output)) as archive:
            manifest=validate_archive(archive)
            destination.mkdir(parents=True)
            with archive.open('database.sqlite3') as source,(destination/'database.sqlite3').open('wb') as target:
                shutil.copyfileobj(source,target)
            from backend.storage import safe_key
            for key in manifest['objects']:
                safe_key(key)
                target=(destination/'objects'/key).resolve()
                if not target.is_relative_to(destination):raise ValueError('备份对象路径越界')
                target.parent.mkdir(parents=True,exist_ok=True)
                with archive.open('objects/'+key) as source,target.open('wb') as out:shutil.copyfileobj(source,out)
        # 恢复后不重播；Service.initialize也会再次保证异常终态。
        with closing(sqlite3.connect(destination/'database.sqlite3')) as db:
            version=db.execute('select version_num from alembic_version').fetchone()
            if version is None or version[0]!=manifest['schema']:raise ValueError('数据库schema与清单不一致')
        config=load(development=True)
        config['database']['path']=str((destination/'database.sqlite3').relative_to(ROOT))
        config['storage']['local_root']=str((destination/'objects').relative_to(ROOT))
        (destination/'config.private.json').write_text(json.dumps(config,ensure_ascii=False,indent=2),'utf-8')
    except Exception:
        # 保留失败目录便于诊断，不递归删除用户路径。
        raise ValueError('恢复失败，未覆盖当前数据；请检查新恢复目录') from None
    print('恢复到独立目录:',destination,'；凭据须重新设置，历史任务不会重播。')


def sample(args):
    directory=ROOT/'data'/'samples'
    directory.mkdir(parents=True,exist_ok=True)
    for name,color in (('模拟待机','0x214c66'),('模拟说话','0x327e76')):
        target=directory/(name+'.mp4')
        subprocess.run([ffmpeg(),'-y','-v','error','-f','lavfi','-i',f'color=c={color}:s=640x360:r=25:d=2',
                        '-c:v','libx264','-pix_fmt','yuv420p',str(target)],check=True,timeout=30)
    print('合成测试视频已生成:',directory,'；不是真人素材，不验证口型。')


def check_docs(args):
    excluded={'.git','.venv','node_modules','dist','data','logs','models','__pycache__','.pytest_cache'}
    extensions={'.py','.ts','.vue','.qml','.css','.html','.ps1','.json','.ini'}
    failures=[]
    count=0
    for directory,dirs,files in os.walk(ROOT):
        dirs[:]=[d for d in dirs if d not in excluded and d!='doc']
        for name in files:
            path=Path(directory)/name;relative=path.relative_to(ROOT)
            if path.name in ('package-lock.json','config.local.json') or '.private.' in path.name:continue
            if path.suffix in extensions or path.name=='requirements.txt':
                count+=1
                description=ROOT/'doc'/'代码文件说明'/Path(str(relative)+'.md')
                if not description.is_file():failures.append(str(relative))
    import re
    for path in (ROOT/'doc').rglob('*.md'):
        text=path.read_text('utf-8')
        for ref in re.findall(r'\]\(([^)]+)\)',text):
            if '://' in ref or ref.startswith('#'):continue
            target=ref.split('#')[0]
            if target and not (path.parent/target).exists():failures.append(f'{path.relative_to(ROOT)} -> {ref}')
    if failures:raise ValueError('说明或链接缺失：\n'+'\n'.join(failures))
    print(f'{count}个代码/配置文件说明及文档本地链接检查通过')


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['migrate','backup','restore-check','restore','sample','check-docs','check-video-groups'])
    parser.add_argument('--simulation',action='store_true')
    parser.add_argument('--config')
    parser.add_argument('--output')
    parser.add_argument('--destination')
    args=parser.parse_args()
    {'migrate':migrate,'backup':backup,'restore-check':restore_check,'restore':restore,'sample':sample,'check-docs':check_docs,
     'check-video-groups':check_video_groups}[args.action](args)


if __name__=='__main__':main()
