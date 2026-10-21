"""场景与白平衡素材版本；耗时工作在事务外，整套代理/口型缓存原子发布。"""
import copy
import io
import tempfile
from pathlib import Path

from . import color_matching as colors, media
from .database import Entity, VideoGroup, dump, uid
from .config import project_path
from .adapters import LocalLipSync


class Materials:
    def scene_id(self, db, avatar_id):
        avatar = self.avatar(db, avatar_id)
        session = self.active(db)
        return (session.data.get('scene_id', '') if session and session.data.get('avatar_id') == avatar.id
                else avatar.data.get('scene_id', ''))

    def validate_scene(self, db, scene_id, owner):
        if scene_id:
            scene = db.get(Entity, scene_id)
            if scene is None or scene.kind != 'scene' or scene.data.get('avatar_id') != owner:
                raise ValueError('场景不存在或不属于当前数字人')

    def scenes(self, db, owner):
        self.avatar(db, owner)
        return [{'id': '', 'name': '历史待整理', 'avatar_id': owner}] + [
            dump(s) for s in self.db.list(db, 'scene') if s.data.get('avatar_id') == owner]

    def save_scene(self, owner, name, scene_id=None):
        name = str(name).strip()
        if not 1 <= len(name) <= 30:
            raise ValueError('场景名称须为1～30字')
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            owner = self.avatar(db, owner).id
            if any(s.data.get('avatar_id') == owner and s.data.get('name') == name and s.id != scene_id
                   for s in self.db.list(db, 'scene')):
                raise ValueError('同数字人的场景名称不能重复')
            if scene_id:
                self.validate_scene(db, scene_id, owner)
                row = db.get(Entity, scene_id)
                self.db.change(row, {**row.data, 'name': name})
            else:
                row = self.db.add(db, 'scene', {'avatar_id': owner, 'name': name}, id='scene-'+uid()[:12])
                self.db.add(db, 'pose', {'avatar_id': owner, 'scene_id': row.id,
                                         'name': '自然正面', 'reference': None}, id='P'+uid()[:12])
            return dump(row)

    def select_scene(self, owner, scene_id):
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            avatar = self.avatar(db, owner)
            self.validate_scene(db, scene_id, owner)
            self.db.change(avatar, {**avatar.data, 'scene_id': scene_id, 'initial_idle': ''})
            self.db.event(db, 'scene.selected', {'avatar_id': owner, 'scene_id': scene_id})
            return dump(avatar)

    def move_scene(self, asset_id, scene_id):
        """整个视频组归类，清空跨场景姿态引用；历史素材不凭名称自动复制姿态。"""
        from .video_groups import members
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            asset = db.get(Entity, asset_id)
            if asset is None or asset.kind != 'asset' or asset.status == 'removed':
                raise ValueError('素材不存在')
            owner = self.owner_id(db, asset.data)
            self.validate_scene(db, scene_id, owner)
            if asset.data.get('scene_id', '') == scene_id:
                return dump(asset)
            rows = members(db, asset.group_id) if asset.group_id else [asset]
            group = db.get(VideoGroup, asset.group_id) if asset.group_id else None
            if group:
                group.data = {**group.data, 'scene_id': scene_id, 'start': '', 'end': ''}
                group.version += 1
            for row in rows:
                if row.data.get('scene_id', '') == scene_id:
                    continue
                self.db.change(row, {**row.data, 'scene_id': scene_id, 'start': '', 'end': '',
                                    'head': None, 'tail': None, 'confirmed': False, 'enabled': False,
                                    'color_managed': True, 'color_pending': True,
                                    'media_state': 'queued', 'lip_cache_state': 'pending',
                                    'color_analysis': {'state': 'waiting_reference', 'warnings': ['新场景需补选起始动作']},
                                    'color_generation': row.data.get('color_generation', 0)+1,
                                    'variants': {}, 'color_version': None, 'color_centers': None}, 'incomplete')
                self.pipeline.put((row.id, row.data.get('resolution')))
            self.db.event(db, 'asset.scene_changed', {'asset_id': asset_id, 'scene_id': scene_id})
            return dump(asset)

    def color_request(self, db, row, force=False):
        """事务内标记持久化待办；已成功版本不因动作/图片编辑重算。"""
        if row.status == 'removed' or not row.data.get('object'):
            return False
        data = row.data
        if data.get('color_version') and not force:
            return False
        pose = db.get(Entity, data.get('start')) if data.get('start') else None
        ref = pose.data.get('reference') if pose and pose.kind == 'pose' else None
        ready = (ref and self.owner_id(db, pose.data) == self.owner_id(db, data)
                 and pose.data.get('scene_id', '') == data.get('scene_id', ''))
        signature = colors.fingerprint({'source': data['object'], 'scene': data.get('scene_id', ''),
                                        'start': data.get('start'), 'reference': ref,
                                        'centers': data.get('color_centers'),
                                        'trim': [data.get('trim_start'), data.get('trim_end')]})
        if data.get('color_pending') and data.get('color_request_key') == signature and not force:
            return False
        if (not ready and data.get('color_request_key') == signature and not force
                and data.get('color_analysis', {}).get('state') == 'waiting_reference'):
            return False
        self.db.change(row, {**data, 'color_managed': True, 'color_pending': bool(ready),
                             'color_media_pending': True,
                             'color_request_key': signature,
                             'color_generation': data.get('color_generation', 0)+1,
                             'color_reference': copy.deepcopy(ref) if ready else None,
                             'color_pose': pose.id if ready else None,
                             'color_analysis': {'state': 'queued' if ready else 'waiting_reference',
                                                'warnings': [] if ready else ['请选择有参考图的起始动作']}})
        return bool(ready)

    def request_color(self, asset_id, force=False, centers=None, pose_id=None, reference_checksum=None):
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = db.get(Entity, asset_id)
            if row is None or row.kind != 'asset':
                raise ValueError('素材不存在')
            if row.status == 'removed':
                raise ValueError('素材已移除')
            if centers is not None:
                checked = [list(point) for point in colors.regions(centers)]
                pose = db.get(Entity, row.data.get('start')) if row.data.get('start') else None
                ref = pose.data.get('reference') if pose and pose.kind == 'pose' else None
                if (not ref or pose_id != pose.id or reference_checksum != ref.get('checksum')
                        or self.owner_id(db, pose.data) != self.owner_id(db, row.data)
                        or pose.data.get('scene_id', '') != row.data.get('scene_id', '')):
                    raise ValueError('已保存的起始动作或参考图已变化，请刷新图片后重新选择采样区域')
                self.db.change(row, {**row.data, 'color_centers': checked})
            queued = self.color_request(db, row, force or centers is not None)
            if centers is not None:
                self.db.event(db, 'asset.color_regions_saved', {'asset_id': asset_id, 'centers': checked,
                                                               'generation': row.data.get('color_generation')})
            result = dump(row)
        if queued:
            self.pipeline.put((asset_id, row.data.get('resolution')))
        return result

    def process_color_media(self, asset_id, resolution=None):
        """返回False时交旧流水线；新导入/显式校准素材走独立颜色版本。"""
        with self.lock, self.db.transaction() as db:
            row = db.get(Entity, asset_id)
            if row is None or row.kind != 'asset' or row.status == 'removed':
                return True
            if not row.data.get('color_managed'):
                return False
            if self.active(db):
                return True
            self.color_request(db, row)
            snapshot = copy.deepcopy(row.data)
            other_references = [(p.data.get('name', p.id), copy.deepcopy(p.data['reference']))
                                for p in self.db.list(db, 'pose') if p.data.get('reference')
                                and self.owner_id(db, p.data) == self.owner_id(db, snapshot)
                                and p.data.get('scene_id', '') == snapshot.get('scene_id', '')
                                and p.id != snapshot.get('start')]
            generation = snapshot.get('color_generation', 0)
            needs_color = snapshot.get('color_pending', False)
            requested = (snapshot.get('resolution', '1080p') if needs_color
                         else resolution or snapshot.get('resolution', '1080p'))
            if snapshot.get('color_building'):
                return True
            self.db.change(row, {**row.data, 'color_building': True,
                                 'color_analysis': {**snapshot.get('color_analysis', {}),
                                                    'state': 'analyzing' if needs_color else snapshot.get('color_analysis', {}).get('state', 'waiting_reference')}})
            lip = db.get(Entity, 'lip_sync')
            lip_data, lip_version = copy.deepcopy(lip.data), lip.version
        root = project_path(self.config['cache']['root'])
        report = snapshot.get('color_analysis') or {'state': 'waiting_reference', 'warnings': []}
        color = snapshot.get('color_version')
        try:
            root.mkdir(parents=True, exist_ok=True)
            if needs_color:
                try:
                    report = colors.analyze(self.store.path(snapshot['object']['key']),
                                            self.store.path(snapshot['color_reference']['key']),
                                            centers=snapshot.get('color_centers'),
                                            timeout=self.config['imports'].get('normalize_timeout_seconds', 900),
                                            cancelled=lambda: self.closed)
                    report['warnings'].extend(colors.compare_references(
                        self.store.path(snapshot['color_reference']['key']),
                        [(label, self.store.path(ref['key'])) for label, ref in other_references],
                        centers=report['centers']))
                    report['representatives'] = []
                    for seconds in report.get('representative_times', [])[:3]:
                        report['representatives'].append({'time': seconds,
                            'image': media.endpoint(self.store.path(snapshot['object']['key']), seconds, self.store)})
                    if report['usable']:
                        safety = colors.clipping(self.store.path(snapshot['object']['key']), report['gain'],
                                                 cancelled=lambda: self.closed)
                        report.update(safety)
                        if max(safety.values()) > .005:
                            report.update(usable=False, state='review', warnings=report['warnings']+['校色会造成新增过曝，请复查'])
                    if report['usable']:
                        with av_open(self.store.path(snapshot['object']['key'])) as container:
                            matrix = 'bt709' if int(container.streams.video[0].codec_context.colorspace) == 1 else 'bt601'
                        color = {**report, 'matrix': matrix, 'reference': snapshot['color_reference'],
                                 'pose_id': snapshot['color_pose'], 'generation': generation}
                        color['fingerprint'] = colors.fingerprint(color)
                    else:
                        color = None
                except Exception as exc:
                    report = {'state': 'review', 'warnings': [str(exc)[:180]], 'usable': False}
                    color = None
            # 不可靠的新校准不覆盖已有成功颜色版本。
            if needs_color and not color and snapshot.get('color_version'):
                raise ValueError('重新校准未通过，保留原颜色版本')
            with tempfile.TemporaryDirectory(prefix='color-', dir=root) as temporary:
                proxy_path = Path(temporary) / 'proxy.mp4'
                metadata = media.normalize(self.store.path(snapshot['object']['key']), proxy_path,
                                           timeout=self.config['imports'].get('normalize_timeout_seconds', 900),
                                           resolution=requested, **({'color': color} if color else {}))
                if color:
                    checked = colors.analyze(proxy_path, self.store.path(color['reference']['key']),
                                             centers=color['centers'], cancelled=lambda: self.closed)
                    if (checked.get('invalid_ratio', 1) > .2 or checked.get('before_delta_e76', 100) > 4
                            or checked.get('before_p95', 100) > 6):
                        raise ValueError('编码后白平衡复检未通过，未发布新代理')
                    report = {**report, 'encoded_delta_e76': checked.get('before_delta_e76'),
                              'encoded_frames': checked['frames']}
                with proxy_path.open('rb') as handle:
                    proxy = self.store.put(handle, self.config['imports']['max_file_mb'] * 1024**2)
                cache = {'lip_cache_state': 'skipped', 'lip_cache_key': None}
                if snapshot.get('allow_speech') and not self.simulation and lip_data.get('provider') == 'musetalk':
                    key = self.vault.get(lip_data['key_ref']) if lip_data.get('key_ref') else None
                    prepared = LocalLipSync(lip_data.get('endpoint'), key).prepare_avatar(self.store.path(proxy['key']))
                    cache = {'lip_cache_state': 'ready', 'lip_cache_key': str(prepared.get('key') or ''),
                             'lip_cache_frames': prepared.get('frames'), 'lip_cache_fps': prepared.get('fps'),
                             'lip_cache_seconds': prepared.get('seconds'), 'lip_cache_service_version': lip_version}
                variant = {**metadata, **cache, 'proxy': proxy, 'media_state': 'ready', 'media_error': None,
                           'lip_cache_error': None, 'color_fingerprint': color.get('fingerprint') if color else None}
                variant.pop('source_duration', None)  # 代理的时长不能覆盖原片裁剪边界。
            with self.lock, self.db.transaction() as db:
                row = db.get(Entity, asset_id)
                if row is None or row.status == 'removed':
                    return True
                current_lip = db.get(Entity, 'lip_sync')
                changed_lip = (snapshot.get('allow_speech') and not self.simulation
                               and lip_data.get('provider') == 'musetalk' and current_lip.version != lip_version)
                if (self.active(db) or row.data.get('color_generation', 0) != generation or changed_lip
                        or (needs_color and row.data.get('resolution', '1080p') != requested)):
                    self.db.change(row, {**row.data, 'color_building': False, 'color_media_pending': True})
                    return True
                variants = {**row.data.get('variants', {}), requested: variant}
                data = {**row.data, 'variants': variants, 'color_building': False, 'color_pending': False,
                        'color_media_pending': False,
                        'color_version': color, 'color_analysis': {**report, 'state': ('unchanged' if color and report.get('state') == 'unchanged'
                                                                                   else 'applied' if color else report.get('state', 'waiting_reference'))}}
                if requested == row.data.get('resolution', '1080p'):
                    data.update(variant)
                    data['trim_end'] = min(data.get('trim_end') or metadata['duration'], metadata['duration'])
                    data['duration'] = data['trim_end'] - data.get('trim_start', 0)
                    data['error'] = None
                    if data.pop('restore_enabled', False):
                        data['enabled'] = True
                self.db.change(row, data, 'incomplete' if row.status == 'failed' else row.status)
                self.db.event(db, 'asset.color_published', {'asset_id': asset_id, 'resolution': requested,
                                                          'state': data['color_analysis']['state'], 'generation': generation})
        except Exception as exc:
            with self.lock, self.db.transaction() as db:
                row = db.get(Entity, asset_id)
                if row and row.status != 'removed' and row.data.get('color_generation', 0) == generation:
                    data = {**row.data, 'color_building': False, 'color_pending': False,
                            'color_media_pending': False,
                            'color_analysis': {**report, 'state': 'failed',
                                               'warnings': list(report.get('warnings', []))+[str(exc)[:180]]}}
                    if not snapshot.get('proxy'):
                        data.update(media_state='failed', media_error=str(exc)[:180])
                    self.db.change(row, data)
                    self.db.event(db, 'asset.color_failed', {'asset_id': asset_id, 'generation': generation})
        return True


def av_open(path):
    import av
    return av.open(str(path))
