"""场景与白平衡素材版本；耗时工作在事务外，整套代理/口型缓存原子发布。"""
import copy
import io
import tempfile
import time
from pathlib import Path

from . import color_matching as colors, media
from .database import Entity, VideoGroup, dump, uid
from .config import project_path
from .adapters import LocalLipSync
from .lip_cache import evidence as cache_evidence


class Materials:
    def live_context(self, db, avatar):
        """直播预览与任务接纳共用的文字身份/场景资料，不附带图像引用。"""
        scene_id = self.scene_id(db, avatar.id)
        scene = db.get(Entity, scene_id).data if scene_id else avatar.data.get('legacy_scene', {})
        return {'avatar_context': {'id': avatar.id, 'name': avatar.data.get('name', '')},
                'scene_context': {'id': scene_id, 'name': scene.get('name', '历史待整理'),
                    'appearance': scene.get('appearance', ''), 'background': scene.get('background', '')},
                'pose_context': [{'id': p.id, 'name': p.data.get('name', ''), 'description': p.data.get('description', '')}
                    for p in self.db.list(db, 'pose') if self.owner_id(db, p.data) == avatar.id
                    and p.data.get('scene_id', '') == scene_id and not p.data.get('chain_only')]}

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
        avatar = self.avatar(db, owner)
        return [{'id': '', 'name': '历史待整理', 'avatar_id': owner, **avatar.data.get('legacy_scene', {})}] + [
            dump(s) for s in self.db.list(db, 'scene') if s.data.get('avatar_id') == owner]

    def save_scene(self, owner, name, scene_id=None, *, appearance=None, background=None, version=None):
        name = str(name).strip()
        if not 1 <= len(name) <= 30:
            raise ValueError('场景名称须为1～30字')
        for value in (appearance, background):
            if value is not None and (not isinstance(value, str) or len(value) > 4000):
                raise ValueError('服装外貌和场景背景说明各不超过4000字')
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            owner = self.avatar(db, owner).id
            if scene_id == '__legacy__':
                avatar = self.avatar(db, owner)
                legacy = {**avatar.data.get('legacy_scene', {}), 'appearance': appearance or '', 'background': background or ''}
                self.db.change(avatar, {**avatar.data, 'legacy_scene': legacy})
                return {'id': '', 'name': '历史待整理', 'avatar_id': owner, **legacy}
            if any(s.data.get('avatar_id') == owner and s.data.get('name') == name and s.id != scene_id
                   for s in self.db.list(db, 'scene')):
                raise ValueError('同数字人的场景名称不能重复')
            if scene_id:
                self.validate_scene(db, scene_id, owner)
                row = db.get(Entity, scene_id)
                if version is not None and row.version != version:
                    raise ValueError('场景已变化，请刷新后修改')
                self.db.change(row, {**row.data, 'name': name,
                    'appearance': row.data.get('appearance', '') if appearance is None else appearance,
                    'background': row.data.get('background', '') if background is None else background})
            else:
                row = self.db.add(db, 'scene', {'avatar_id': owner, 'name': name,
                    'appearance': appearance or '', 'background': background or '', 'initial_idle': ''}, id='scene-'+uid()[:12])
                self.db.add(db, 'pose', {'avatar_id': owner, 'scene_id': row.id,
                                         'name': '自然正面', 'reference': None}, id='P'+uid()[:12])
            return dump(row)

    def select_scene(self, owner, scene_id):
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            avatar = self.avatar(db, owner)
            self.validate_scene(db, scene_id, owner)
            old_id = avatar.data.get('scene_id', '')
            if old_id == scene_id:
                return dump(avatar)
            data = dict(avatar.data)
            if old_id:
                old = db.get(Entity, old_id)
                if old.data.get('initial_idle', '') != data.get('initial_idle', ''):
                    self.db.change(old, {**old.data, 'initial_idle': data.get('initial_idle', '')})
            else:
                data['legacy_scene'] = {**data.get('legacy_scene', {}), 'initial_idle': data.get('initial_idle', '')}
            selected = db.get(Entity, scene_id).data if scene_id else data.get('legacy_scene', {})
            self.db.change(avatar, {**data, 'scene_id': scene_id, 'initial_idle': selected.get('initial_idle', '')})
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
                                    'variants': {}, 'color_version': None, 'color_centers': None, 'color_review': None}, 'incomplete')
                self.pipeline.put((row.id, row.data.get('resolution')))
            self.db.event(db, 'asset.scene_changed', {'asset_id': asset_id, 'scene_id': scene_id})
            return dump(asset)

    def scene_color_centers(self, db, data):
        avatar = self.avatar(db, self.owner_id(db, data))
        scene = db.get(Entity, data['scene_id']) if data.get('scene_id') else None
        settings = scene.data if scene else avatar.data.get('legacy_scene', {})
        return settings.get('color_centers')

    def save_scene_sampling(self, owner, scene_id, centers, pose_id, reference_checksum):
        checked = [list(point) for point in colors.regions(centers)]
        pending = []
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            avatar = self.avatar(db, owner)
            self.validate_scene(db, scene_id, avatar.id)
            pose = db.get(Entity, pose_id)
            if (not pose or pose.kind != 'pose' or self.owner_id(db, pose.data) != avatar.id
                    or pose.data.get('scene_id', '') != scene_id
                    or not pose.data.get('reference')
                    or pose.data['reference'].get('checksum') != reference_checksum):
                raise ValueError('参考图已变化或不属于当前场景，请刷新后重新选择')
            rows = [r for r in self.db.list(db, 'asset') if r.status != 'removed'
                    and self.owner_id(db, r.data) == avatar.id and r.data.get('scene_id', '') == scene_id]
            if any(r.data.get('color_building') for r in rows):
                raise ValueError('当前场景正在处理白平衡，请完成后再保存统一采样位置')
            if scene_id:
                scene = db.get(Entity, scene_id)
                self.db.change(scene, {**scene.data, 'color_centers': checked})
            else:
                self.db.change(avatar, {**avatar.data, 'legacy_scene': {
                    **avatar.data.get('legacy_scene', {}), 'color_centers': checked}})
            for row in rows:
                if self.color_request(db, row, force=True):
                    pending.append((row.id, row.data.get('resolution')))
                elif row.data.get('color_media_pending'):
                    pending.append((row.id, row.data.get('resolution')))
            self.db.event(db, 'scene.color_regions_saved', {'avatar_id': avatar.id,
                          'scene_id': scene_id, 'centers': checked, 'assets': len(rows)})
        for item in pending:
            self.pipeline.put(item)
        return {'centers': checked, 'queued': len(pending)}

    def color_review_key(self, db, data):
        return colors.fingerprint({'source': data.get('object'), 'scene': data.get('scene_id', ''),
            'centers': self.scene_color_centers(db, data), 'trim': [data.get('trim_start'), data.get('trim_end')]})

    def review_color(self, asset_id, version, mode):
        queued = False
        with self.lock, self.db.transaction() as db:
            self.unlocked(db)
            row = db.get(Entity, asset_id)
            if row is None or row.kind != 'asset' or row.status == 'removed' or not row.data.get('object'):
                raise ValueError('素材或源文件不存在')
            if mode not in ('current', 'original'):
                raise ValueError('请选择保留当前画面或使用原片颜色')
            if row.version != version:
                raise ValueError('素材已变化，请刷新后重新核对画面')
            data = row.data
            if data.get('color_building') or data.get('color_pending') or data.get('color_media_pending'):
                raise ValueError('素材仍在处理中，请完成后再人工处理白平衡')
            reusable = data.get('media_state') == 'ready' and bool(data.get('proxy'))
            if mode == 'current' and not reusable:
                raise ValueError('当前没有可用画面，请选择使用原片颜色继续处理')
            self.store.stat(data['object']['key'])
            if reusable:
                self.store.stat(data['proxy']['key'])
            applied = bool(reusable and (mode == 'current' or not data.get('color_version')))
            review = {'mode': mode, 'applied': applied, 'reviewed_at': time.time(),
                      'input_key': self.color_review_key(db, data)}
            updated = {**data, 'color_review': review}
            if not applied:
                queued = True
                updated.update(color_managed=True, color_pending=False, color_media_pending=True,
                               color_generation=data.get('color_generation', 0)+1)
            self.db.change(row, updated)
            self.db.event(db, 'asset.color_reviewed', {'asset_id': asset_id, 'mode': mode, 'applied': applied})
            result = dump(row)
        if queued:
            self.pipeline.put((asset_id, result.get('resolution')))
        return result

    def color_request(self, db, row, force=False):
        """事务内标记持久化待办；已成功版本不因动作/图片编辑重算。"""
        if row.status == 'removed' or not row.data.get('object'):
            return False
        data = row.data
        review = data.get('color_review')
        if review:
            if not force and review.get('input_key') == self.color_review_key(db, data):
                return False
            data = {**data, 'color_review': None}
            self.db.change(row, data)
        if data.get('color_version') and not force:
            return False
        pose = db.get(Entity, data.get('start')) if data.get('start') else None
        ref = pose.data.get('reference') if pose and pose.kind == 'pose' else None
        ready = (ref and self.owner_id(db, pose.data) == self.owner_id(db, data)
                 and pose.data.get('scene_id', '') == data.get('scene_id', ''))
        end_pose = db.get(Entity, data.get('end')) if data.get('end') else None
        end_ref = (end_pose.data.get('reference') if end_pose and end_pose.kind == 'pose'
                   and self.owner_id(db, end_pose.data) == self.owner_id(db, data)
                   and end_pose.data.get('scene_id', '') == data.get('scene_id', '') else None)
        centers = self.scene_color_centers(db, data)
        signature = colors.fingerprint({'source': data['object'], 'scene': data.get('scene_id', ''),
                                        'start': data.get('start'), 'reference': ref,
                                        'end': data.get('end'), 'end_reference': end_ref,
                                        'centers': centers,
                                        'trim': [data.get('trim_start'), data.get('trim_end')]})
        if data.get('color_pending') and data.get('color_request_key') == signature and not force:
            return False
        if (not ready and data.get('color_request_key') == signature and not force
                and data.get('color_analysis', {}).get('state') == 'waiting_reference'):
            return False
        self.db.change(row, {**data, 'color_managed': True, 'color_pending': bool(ready),
                             'color_centers': centers,
                             'color_media_pending': True,
                             'color_request_key': signature,
                             'color_generation': data.get('color_generation', 0)+1,
                             'color_reference': copy.deepcopy(ref) if ready else None,
                             'color_end_reference': copy.deepcopy(end_ref),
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
                raise ValueError('请在素材页底部参考图片区统一设置当前场景的白平衡采样位置')
            self.db.change(row, {**row.data, 'asset_update_cancelled': False})
            queued = self.color_request(db, row, force)
            result = dump(row)
        if queued:
            self.pipeline.put((asset_id, row.data.get('resolution')))
        return result

    def reusable_media_candidate(self, data, resolution=None):
        candidate = data.get('media_candidate') or {}
        signature = colors.fingerprint({k: data.get(k) for k in
            ('object', 'trim_start', 'trim_end', 'resolution', 'color_generation', 'color_request_key')})
        if (candidate.get('signature') == signature
                and candidate.get('resolution') == (resolution or data.get('resolution', '1080p'))):
            try:
                self.store.stat(candidate['proxy']['key'])
                return candidate
            except Exception:
                pass
        return None

    def process_color_media(self, asset_id, resolution=None):
        """返回False时交旧流水线；口型缓存移交GPU线程时返回'gpu'，其余True表示已处理。"""
        with self.lock, self.db.transaction() as db:
            row = db.get(Entity, asset_id)
            if row is None or row.kind != 'asset' or row.status == 'removed':
                return True
            if not row.data.get('color_managed'):
                return False
            if self.active(db):
                return True
            if not self.reusable_media_candidate(row.data, resolution):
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
            steps = {'transcode': {'state': 'pending'}, 'lip_cache': {'state': 'pending'},
                     'white_balance': {'state': 'processing' if needs_color else 'ready' if snapshot.get('color_version') else 'skipped'}}
            self.db.change(row, {**row.data, 'color_building': True,
                                 'media_steps': steps, 'media_failure_stage': None,
                                 'color_analysis': {**snapshot.get('color_analysis', {}),
                                                    'state': 'analyzing' if needs_color else snapshot.get('color_analysis', {}).get('state', 'waiting_reference')}})
            lip = db.get(Entity, 'lip_sync')
            lip_data, lip_version = copy.deepcopy(lip.data), lip.version
        root = project_path(self.config['cache']['root'])
        report = snapshot.get('color_analysis') or {'state': 'waiting_reference', 'warnings': []}
        manual_original = (snapshot.get('color_review') or {}).get('mode') == 'original'
        candidate = self.reusable_media_candidate(snapshot, requested)
        color = candidate.get('color') if candidate else None if manual_original else snapshot.get('color_version')
        if candidate:
            report = candidate['report']
            steps = copy.deepcopy(candidate['steps'])
        stage = 'prepare'
        def progress(next_stage):
            nonlocal stage
            self.asset_updates.checkpoint(asset_id)
            if steps.get(stage, {}).get('state') == 'processing':
                steps[stage] = {**steps[stage], 'state': 'ready'}
            stage = next_stage
            steps[stage] = {'state': 'processing'}
            with self.lock, self.db.transaction() as db:
                current = db.get(Entity, asset_id)
                if current and current.status != 'removed' and current.data.get('color_generation', 0) == generation:
                    self.db.change(current, {**current.data, 'media_steps': copy.deepcopy(steps),
                                             'media_current_stage': stage})

        def color_failure(exc):
            # 统一失败收口；口型/转码失败不能改写独立的白平衡分析结论。
            nonlocal report
            with self.lock, self.db.transaction() as db:
                row = db.get(Entity, asset_id)
                if row and row.status != 'removed' and row.data.get('color_generation', 0) == generation:
                    steps[stage] = {'state': 'failed', 'error': str(exc)[:180]}
                    if stage == 'white_balance' and report.get('state') != 'review':
                        report = {**report, 'state': 'failed',
                                  'warnings': list(report.get('warnings', []))+[str(exc)[:180]]}
                    data = {**row.data, 'color_building': False, 'color_pending': False,
                            'color_media_pending': False,
                            'media_steps': steps, 'media_failure_stage': stage, 'color_analysis': report}
                    # 显式重建缓存已进入queued，失败必须结束待办，不能因保有旧代理而永久排队。
                    # 从ready发起的白平衡重校准仍保留整套可用旧版本及缓存状态。
                    if not snapshot.get('proxy') or snapshot.get('media_state') != 'ready':
                        data.update(media_state='failed', media_error=str(exc)[:180], error='媒体处理失败：'+str(exc)[:160])
                        if snapshot.get('allow_speech') and stage == 'lip_cache':
                            data.update(lip_cache_state='failed', lip_cache_error=str(exc)[:180])
                    self.db.change(row, data)
                    self.db.event(db, 'asset.color_failed', {'asset_id': asset_id, 'generation': generation, 'stage': stage})

        def publish_variant(variant, cache):
            # 发布成功版本；活动会话/代次/服务变化时仅保留持久化待办，不发布旧结果。
            with self.lock, self.db.transaction() as db:
                row = db.get(Entity, asset_id)
                if row is None or row.status == 'removed':
                    return
                self.asset_updates.checkpoint(asset_id)
                current_lip = db.get(Entity, 'lip_sync')
                changed_lip = (snapshot.get('allow_speech') and not self.simulation
                               and lip_data.get('provider') == 'musetalk' and current_lip.version != lip_version)
                if (self.active(db) or row.data.get('color_generation', 0) != generation or changed_lip
                        or (needs_color and row.data.get('resolution', '1080p') != requested)):
                    self.db.change(row, {**row.data, 'color_building': False, 'color_media_pending': True})
                    return
                variants = {**row.data.get('variants', {}), requested: variant}
                data = {**row.data, 'variants': variants, 'color_building': False, 'color_pending': False,
                        'media_steps': {**steps, 'transcode': {'state': 'ready', 'published': True}, 'publish': {'state': 'ready'}}, 'media_failure_stage': None,
                        'color_media_pending': False, 'media_candidate': None,
                        'color_version': color, 'color_analysis': {**report, 'state': ('unchanged' if color and report.get('state') == 'unchanged'
                                                                                       else 'applied' if color else report.get('state', 'waiting_reference'))}}
                if requested == row.data.get('resolution', '1080p'):
                    data.update(variant)
                    data['trim_end'] = min(data.get('trim_end') or variant['duration'], variant['duration'])
                    data['duration'] = data['trim_end'] - data.get('trim_start', 0)
                    data['error'] = None
                    if data.pop('restore_enabled', False):
                        data['enabled'] = True
                if snapshot.get('color_review'):
                    data['color_review'] = {**snapshot['color_review'], 'applied': True,
                                           'input_key': self.color_review_key(db, data)}
                self.db.change(row, data, 'incomplete' if row.status == 'failed' else row.status)
                self.asset_updates.published(db, asset_id)
                self.db.event(db, 'asset.color_published', {'asset_id': asset_id, 'resolution': requested,
                                                          **{k: cache.get(k) for k in ('lip_cache_cached', 'lip_cache_rebuilt', 'lip_cache_generation')},
                                                          'state': data['color_analysis']['state'], 'generation': generation})
        try:
            root.mkdir(parents=True, exist_ok=True)
            if needs_color:
                progress('white_balance')
                try:
                    report = colors.analyze(self.store.path(snapshot['object']['key']),
                                            self.store.path(snapshot['color_reference']['key']),
                                            centers=snapshot.get('color_centers'),
                                            end_reference=(self.store.path(snapshot['color_end_reference']['key'])
                                                           if snapshot.get('color_end_reference') else None),
                                            timeout=self.config['imports'].get('normalize_timeout_seconds', 900),
                                            cancelled=lambda: self.closed or self.asset_updates.cancelled(asset_id))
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
                                                 cancelled=lambda: self.closed or self.asset_updates.cancelled(asset_id))
                        report.update(safety)
                        if max(safety.values()) > .005:
                            report.update(usable=False, state='review', warnings=report['warnings']+['校色会造成新增过曝，请复查'])
                    if report['usable']:
                        with av_open(self.store.path(snapshot['object']['key'])) as container:
                            matrix = 'bt709' if int(container.streams.video[0].codec_context.colorspace) == 1 else 'bt601'
                        color = {**report, 'matrix': matrix, 'reference': snapshot['color_reference'],
                                 'end_reference': snapshot.get('color_end_reference'),
                                 'pose_id': snapshot['color_pose'], 'generation': generation}
                        color['fingerprint'] = colors.fingerprint(color)
                    else:
                        color = None
                except Exception as exc:
                    report = {'state': 'review', 'warnings': [str(exc)[:180]], 'usable': False}
                    color = None
                steps['white_balance'] = {'state': 'ready' if color else 'review', 'verified': False, 'detail': report.get('warnings', [])}
            # 不可靠的新校准不覆盖已有成功颜色版本。
            if needs_color and not color and snapshot.get('color_version'):
                raise ValueError('重新校准未通过，保留原颜色版本')
            with tempfile.TemporaryDirectory(prefix='color-', dir=root) as temporary:
                proxy_path = Path(temporary) / 'proxy.mp4'
                if candidate and not needs_color:
                    proxy, metadata = candidate['proxy'], candidate['metadata']
                else:
                    progress('transcode')
                    metadata = media.normalize(self.store.path(snapshot['object']['key']), proxy_path,
                                               timeout=self.config['imports'].get('normalize_timeout_seconds', 900),
                                               resolution=requested, **({'color': color} if color else {}))
                    steps['transcode'] = {'state': 'ready', 'published': False}
                    if color:
                        progress('white_balance')
                        checked = colors.verify_encoded(self.store.path(snapshot['object']['key']), proxy_path,
                        self.store.path(color['reference']['key']), color['centers'], color['gain'],
                        cancelled=lambda: self.closed or self.asset_updates.cancelled(asset_id),
                        end_reference=(self.store.path(color['end_reference']['key']) if color.get('end_reference') else None))
                        report = {**report, **{k: v for k, v in checked.items() if k != 'usable'}}
                        if not checked['usable']:
                            # 带上全部实测指标，失败时能直接看出卡在哪一条阈值。
                            metrics = [
                                '中位偏差 %.2f' % float(checked.get('encoded_delta_e76') or 0),
                                '95分位 %.2f' % float(checked.get('encoded_p95') or 0),
                                '编码误差 %.2f' % float(checked.get('encoding_error_p95') or 0),
                                '无效帧 %.0f%%' % (float(checked.get('encoded_invalid_ratio') or 0) * 100),
                            ]
                            if 'encoded_region_p95_max' in checked:
                                metrics.append('分区95分位 %.2f'
                                               % float(checked['encoded_region_p95_max']))
                            for side, item in (checked.get('encoded_endpoint_checks') or {}).items():
                                label = {'start': '首', 'end': '尾'}.get(side, side)
                                metrics.append('%s帧色差 %.2f/限 %.2f' % (
                                    label, float(item.get('after_delta_e76') or 0),
                                    float(item.get('limit') or 0)))
                            raise ValueError('编码后白平衡复检未通过（'
                                             + '、'.join(metrics) + '），未发布新代理')
                        steps['white_balance'] = {'state': 'ready', 'verified': True}
                    progress('store_proxy')
                    with proxy_path.open('rb') as handle:
                        proxy = self.store.put(handle, self.config['imports']['max_file_mb'] * 1024**2)
                    candidate = {'proxy': proxy, 'metadata': metadata, 'color': color, 'report': report,
                                 'steps': copy.deepcopy(steps), 'resolution': requested,
                                 'signature': colors.fingerprint({k: snapshot.get(k) for k in
                                     ('object', 'trim_start', 'trim_end', 'resolution', 'color_generation', 'color_request_key')})}
                    with self.lock, self.db.transaction() as db:
                        current = db.get(Entity, asset_id)
                        if current and current.status != 'removed' and current.data.get('color_generation', 0) == generation:
                            self.db.change(current, {**current.data, 'media_candidate': candidate})
                cache = {'lip_cache_state': 'skipped', 'lip_cache_key': None, **cache_evidence({})}
                if snapshot.get('allow_speech') and not self.simulation and lip_data.get('provider') == 'musetalk':
                    progress('lip_cache')
                    key = self.vault.get(lip_data['key_ref']) if lip_data.get('key_ref') else None
                    def gpu_stage():
                        # GPU线程串行执行prepare与发布；期间CPU流水线继续处理下一条素材。
                        try:
                            prepared = self.lip_cache.prepare(LocalLipSync(lip_data.get('endpoint'), key),
                                self.store.path(proxy['key']), asset_id, requested, proxy, lip_data,
                                force=bool(snapshot.get('process_force_pending')))
                        except Exception as exc:
                            color_failure(exc)
                            return
                        try:
                            cache = {'lip_cache_state': 'ready', 'lip_cache_key': str(prepared.get('key') or ''),
                                     **cache_evidence(prepared),
                                     'lip_cache_frames': prepared.get('frames'), 'lip_cache_fps': prepared.get('fps'),
                                     'lip_cache_seconds': prepared.get('seconds'), 'lip_cache_service_version': lip_version}
                            steps['lip_cache'] = {'state': cache['lip_cache_state']}
                            variant = {**metadata, **cache, 'proxy': proxy, 'media_state': 'ready', 'media_error': None,
                                       'lip_cache_error': None, 'color_fingerprint': color.get('fingerprint') if color else None}
                            variant.pop('source_duration', None)  # 代理的时长不能覆盖原片裁剪边界。
                            progress('publish')
                        except Exception as exc:
                            color_failure(exc)
                            return
                        try:
                            publish_variant(variant, cache)
                        except Exception as exc:
                            color_failure(exc)
                    self.gpu_pipeline.put((asset_id, requested, gpu_stage))
                    return 'gpu'
                steps['lip_cache'] = {'state': cache['lip_cache_state']}
                variant = {**metadata, **cache, 'proxy': proxy, 'media_state': 'ready', 'media_error': None,
                           'lip_cache_error': None, 'color_fingerprint': color.get('fingerprint') if color else None}
                variant.pop('source_duration', None)  # 代理的时长不能覆盖原片裁剪边界。
                progress('publish')
                publish_variant(variant, cache)
        except Exception as exc:
            color_failure(exc)
        return True


def av_open(path):
    import av
    return av.open(str(path))
