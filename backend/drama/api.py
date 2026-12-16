"""短剧 REST API；只挂 /api/drama，不改变直播路由。"""
import logging
from io import BytesIO
from pathlib import Path

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.responses import FileResponse, Response

from ..database import Entity
from .service import ASSET_UPLOAD_LIMIT, KB_RESOURCE_KIND, KB_STATE_KIND, DramaError, DramaService
from .feedback import FeedbackService
from .pipeline_images import (batch_submit_images, change_image_positions, image_dependencies,
                              image_request_view, image_summary, replace_image_request,
                              restore_image_request)
from .pipeline_materials import (create_model_asset, model_file, model_preview,
                                 store_model_file)
from .source import SourceService
from .short_ids import ShortIds
from . import repair_opinions as opinions
from . import rules
from .timeline import adopt as adopt_timeline, build as build_timeline, replace as replace_timeline

MEDIA_TYPES = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
               '.wav': 'audio/wav', '.mp3': 'audio/mpeg'}
LOG = logging.getLogger(__name__)


def _asset_upload(file):
    """校验需求响应文件：只收 png/jpg/wav/mp3，限制 50MB，并核对文件头。"""
    name = (file.filename or '素材').replace('\\', '/').rsplit('/', 1)[-1][:255] or '素材'
    mime = MEDIA_TYPES.get(Path(name).suffix.lower())
    if mime is None:
        raise DramaError('INVALID_ARGUMENT', '只支持 png、jpg、wav、mp3 文件')
    stream = file.file
    stream.seek(0, 2)
    size = stream.tell()
    stream.seek(0)
    if not 0 < size <= ASSET_UPLOAD_LIMIT:
        raise DramaError('INVALID_ARGUMENT', '文件不能为空且不能超过 50MB')
    head = stream.read(16)
    stream.seek(0)
    if mime == 'image/png' and not head.startswith(b'\x89PNG\r\n\x1a\n'):
        raise DramaError('INVALID_ARGUMENT', 'PNG 文件无法识别')
    if mime == 'image/jpeg' and not head.startswith(b'\xff\xd8\xff'):
        raise DramaError('INVALID_ARGUMENT', 'JPEG 文件无法识别')
    if mime == 'audio/wav' and not (head[:4] == b'RIFF' and head[8:12] == b'WAVE'):
        raise DramaError('INVALID_ARGUMENT', 'WAV 文件无法识别')
    if mime == 'audio/mpeg' and not (head.startswith(b'ID3')
                                     or (head[:1] == b'\xff' and (head[1] & 0xE0) == 0xE0)):
        raise DramaError('INVALID_ARGUMENT', 'MP3 文件无法识别')
    return name, mime


def create_router(service):
    drama = DramaService(service)
    sources = SourceService(service)
    feedback = FeedbackService(service)
    short_ids = ShortIds(service.db)
    api = APIRouter(prefix='/api/drama')

    def body(payload):
        return payload or {}

    # ---------------------------------------------------------------- 项目
    @api.get('/projects')
    def list_projects():
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_projects(db)}

    @api.post('/projects')
    def create_project(payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_project(db, body(payload))}

    @api.get('/projects/{project_id}')
    def project_detail(project_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.project_detail(db, project_id)}

    @api.put('/projects/{project_id}')
    def update_project(project_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.update_project(db, project_id, payload)}

    # ---------------------------------------------------------------- 项目原文
    @api.get('/projects/{project_id}/source-documents')
    def list_source_documents(project_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.list_documents(db, project_id)}

    @api.post('/projects/{project_id}/source-documents')
    def create_source_document(project_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.create_document(db, project_id, payload)}

    @api.post('/projects/{project_id}/source-documents/upload')
    def upload_source_document(project_id: str, file: UploadFile = File(...),
                               title: str = ''):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.create_from_upload(
                db, project_id, title, file.file, file.filename)}

    @api.get('/source-documents/{document_id}')
    def source_document_detail(document_id: str, body: bool = False,
                               revision: int | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.document_detail(
                db, document_id, include_body=body, revision=revision)}

    @api.put('/source-documents/{document_id}')
    def update_source_document(document_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.update_document(db, document_id, payload)}

    @api.post('/source-documents/{document_id}/text')
    def apply_source_text(document_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.apply_text(db, document_id, payload)}

    @api.get('/source-documents/{document_id}/range')
    def read_source_range(document_id: str, start: int, end: int | None = None,
                          revision: int | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.read_range(db, document_id, start, end,
                                                           revision)}

    @api.get('/source-documents/{document_id}/revisions')
    def source_revisions(document_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.revisions(db, document_id)}

    @api.delete('/source-documents/{document_id}')
    def delete_source_document(document_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.delete_document(db, document_id)}

    @api.get('/projects/{project_id}/source-progress')
    def source_progress(project_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.progress(db, project_id)}

    @api.get('/episodes/{episode_id}/source-refs')
    def list_source_refs(episode_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.list_refs(db, episode_id)}

    @api.post('/episodes/{episode_id}/source-refs')
    def save_source_ref(episode_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.save_ref(db, episode_id, payload)}

    @api.delete('/source-refs/{ref_id}')
    def delete_source_ref(ref_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.delete_ref(db, ref_id)}

    # ---------------------------------------------------------------- 创作任务
    @api.get('/episodes/{episode_id}/creation-tasks')
    def list_creation_tasks(episode_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.list_tasks(db, episode_id)}

    @api.post('/creation-tasks')
    def begin_creation_task(payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.begin_task(db, payload)}

    @api.get('/creation-tasks/{task_id}')
    def creation_task_detail(task_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.task_detail(db, task_id)}

    @api.post('/creation-tasks/{task_id}/materials')
    def attach_creation_material(task_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': sources.attach_material(db, task_id, payload)}

    # ---------------------------------------------------------------- 集
    @api.get('/projects/{project_id}/episodes')
    def list_episodes(project_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_episodes(db, project_id)}

    @api.post('/projects/{project_id}/episodes')
    def create_episode(project_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_episode(db, project_id, body(payload))}

    @api.put('/episodes/{episode_id}')
    def update_episode(episode_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.update_episode(db, episode_id, payload)}

    # ---------------------------------------------------------------- 文档
    @api.get('/projects/{project_id}/documents')
    def list_project_documents(project_id: str, scope: str | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_documents(db, project_id=project_id,
                                                             scope=scope)}

    @api.get('/episodes/{episode_id}/documents')
    def list_episode_documents(episode_id: str, scope: str | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_documents(db, episode_id=episode_id,
                                                             scope=scope)}

    @api.post('/documents')
    def create_document(payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_document(db, payload)}

    @api.get('/documents/{document_id}')
    def document_detail(document_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.document_detail(db, document_id)}

    @api.put('/documents/{document_id}')
    def update_document(document_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.update_document(db, document_id, payload)}

    @api.post('/documents/{document_id}/save')
    def save_document(document_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.save_document(db, document_id, body(payload))}

    @api.post('/documents/{document_id}/sync-storyboard')
    def sync_storyboard(document_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.sync_storyboard(db, document_id, body(payload))}

    @api.get('/documents/{document_id}/revisions')
    def document_revisions(document_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.document_revisions(db, document_id)}

    @api.post('/documents/{document_id}/restore')
    def restore_document(document_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.restore_document(db, document_id, payload)}

    @api.post('/documents/{document_id}/archive')
    def archive_document(document_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.archive_document(db, document_id, body(payload))}

    @api.post('/documents/{document_id}/set-scope')
    def set_document_scope(document_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.set_document_scope(db, document_id, payload)}

    # ---------------------------------------------------------------- 场
    @api.get('/episodes/{episode_id}/scenes')
    def list_scenes(episode_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_scenes(db, episode_id)}

    @api.post('/episodes/{episode_id}/scenes')
    def create_scene(episode_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_scene(db, episode_id, body(payload))}

    @api.put('/scenes/{scene_id}')
    def update_scene(scene_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.update_scene(db, scene_id, payload)}

    # ---------------------------------------------------------------- 分镜与提示词
    @api.get('/episodes/{episode_id}/segments')
    def list_segments(episode_id: str, sort: str = 'order'):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_segments(db, episode_id, sort)}

    @api.post('/episodes/{episode_id}/segments/reorder')
    def reorder_segments(episode_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.reorder_segments(db, episode_id, payload)}

    @api.post('/segments/{segment_id}/move')
    def move_segment(segment_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.move_segment(db, segment_id, payload)}

    @api.post('/episodes/{episode_id}/segments')
    def create_segment(episode_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_segment(db, episode_id, body(payload))}

    @api.put('/segments/{segment_id}')
    def update_segment(segment_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.update_segment(db, segment_id, payload)}

    @api.put('/segments/{segment_id}/refs')
    def set_segment_refs(segment_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.set_segment_refs(db, segment_id, payload)}

    @api.delete('/segments/{segment_id}')
    def delete_segment(segment_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.delete_segment(db, segment_id, body(payload))}

    @api.get('/episodes/{episode_id}/keyframes')
    def list_keyframes(episode_id: str):
        with service.lock, service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_keyframes(db, episode_id)}

    @api.post('/segments/{segment_id}/keyframes/review')
    def review_keyframe(segment_id: str, payload: dict):
        with service.lock, service.db.transaction() as db:
            return {'ok': True, 'data': drama.review_keyframe(
                db, segment_id, payload, user_review=True)}

    @api.get('/segments/{segment_id}/keyframes/{keyframe_id}/file')
    def keyframe_file(segment_id: str, keyframe_id: str, reference_id: str | None = None):
        with service.db.transaction() as db:
            row = drama._row(db, segment_id, 'drama_segment')
            frame = next((item for item in row.data.get('keyframes') or []
                          if item['id'] == keyframe_id), None)
            if row.status == 'deleted' or frame is None:
                raise DramaError('NOT_FOUND', '关键帧不存在', 404)
            image = frame['image']
            if reference_id:
                image = next((item for item in frame['references'] if item['asset_id'] == reference_id), None)
                if image is None:
                    raise DramaError('NOT_FOUND', '该关键帧没有引用这张参考图片', 404)
                asset = db.get(Entity, reference_id)
                image = {**image, 'mime': image.get('mime') or (asset.data.get('mime') if asset else None)}
            try:
                path = service.store.path(image['media_key'])
            except Exception:
                raise DramaError('NOT_FOUND', '关键帧文件不可读', 404) from None
            return FileResponse(path, media_type=image.get('mime'))

    @api.get('/segments/{segment_id}/prompts')
    def list_prompts(segment_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_prompts(db, segment_id)}

    @api.post('/segments/{segment_id}/prompts')
    def create_prompt(segment_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_prompt(db, segment_id, body(payload))}

    @api.get('/prompts/{prompt_id}')
    def prompt_detail(prompt_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.prompt_detail(db, prompt_id)}

    @api.put('/prompts/{prompt_id}')
    def update_prompt(prompt_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.update_prompt(db, prompt_id, payload)}

    @api.post('/prompts/{prompt_id}/slots')
    def set_prompt_slots(prompt_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.set_prompt_slots(db, prompt_id, body(payload))}

    @api.post('/prompts/{prompt_id}/save')
    def save_prompt_version(prompt_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.save_prompt_version(db, prompt_id, body(payload))}

    @api.get('/prompts/{prompt_id}/revisions')
    def prompt_revisions(prompt_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.prompt_revisions(db, prompt_id)}

    @api.post('/prompts/{prompt_id}/restore')
    def restore_prompt(prompt_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.restore_prompt(db, prompt_id, payload)}

    @api.delete('/prompts/{prompt_id}')
    def delete_prompt(prompt_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.delete_prompt(db, prompt_id, body(payload))}

    @api.delete('/prompts/{prompt_id}/videos')
    def delete_prompt_videos(prompt_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.delete_prompt_videos(db, prompt_id, body(payload))}

    @api.post('/segments/{segment_id}/select-prompt')
    def select_prompt(segment_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.select_prompt(db, segment_id, payload)}

    # ---------------------------------------------------------------- 素材需求
    @api.get('/segments/{segment_id}/asset-requests')
    def list_segment_requests(segment_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_asset_requests(db, segment_id=segment_id)}

    @api.get('/projects/{project_id}/asset-requests')
    def list_project_requests(project_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_asset_requests(db, project_id=project_id)}

    @api.post('/projects/{project_id}/asset-requests')
    def create_project_asset_request(project_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_asset_request(
                db, '', {**payload, 'project_id': project_id})}

    @api.post('/segments/{segment_id}/asset-requests')
    def create_asset_request(segment_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_asset_request(db, segment_id, payload)}

    @api.post('/asset-requests/{request_id}/upload')
    def upload_asset_request(request_id: str, file: UploadFile = File(...)):
        name, mime = _asset_upload(file)
        obj = service.store.put(file.file, ASSET_UPLOAD_LIMIT)
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.respond_asset_request_file(
                db, request_id, obj, mime, name)}

    @api.post('/asset-requests/{request_id}/link')
    def link_asset_request(request_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.respond_asset_request_link(
                db, request_id, payload)}

    @api.post('/asset-requests/{request_id}/link-prompt')
    def link_asset_request_to_prompt(request_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.link_asset_request(db, request_id, payload)}

    @api.put('/asset-requests/{request_id}')
    def update_asset_request(request_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.update_asset_request(db, request_id, payload)}

    @api.post('/asset-requests/{request_id}/bind')
    def bind_asset(request_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.bind_asset(db, request_id, payload)}

    @api.post('/asset-requests/{request_id}/apply')
    def apply_asset_request(request_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.apply_asset_request(db, request_id, body(payload))}

    @api.post('/asset-requests/{request_id}/replace')
    def replace_asset_request(request_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.replace_asset_request(db, request_id, payload)}

    @api.post('/asset-requests/{request_id}/cancel')
    def cancel_asset_request(request_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.cancel_asset_request(db, request_id, body(payload))}

    # ---------------------------------------------------------------- 角色、素材、知识库
    @api.get('/projects/{project_id}/roles')
    def list_roles(project_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_roles(db, project_id)}

    @api.post('/projects/{project_id}/roles')
    def create_role(project_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_role(db, project_id, payload)}

    @api.put('/roles/{role_id}')
    def update_role(role_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.update_role(db, role_id, payload)}

    @api.post('/roles/{role_id}/promote')
    def promote_role(role_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.promote_role(db, role_id, body(payload))}

    @api.get('/projects/{project_id}/assets')
    def list_assets(project_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_assets(db, project_id)}

    @api.post('/projects/{project_id}/assets')
    def create_asset(project_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_asset(db, project_id, payload)}

    @api.put('/assets/{asset_id}')
    def update_asset(asset_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.update_asset(db, asset_id, payload)}

    @api.post('/assets/{asset_id}/file')
    def replace_asset_file(asset_id: str, file: UploadFile = File(...)):
        name, mime = _asset_upload(file)
        obj = service.store.put(file.file, ASSET_UPLOAD_LIMIT)
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.replace_asset_file(
                db, asset_id, obj, mime, name)}

    @api.delete('/assets/{asset_id}')
    def delete_asset(asset_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.delete_asset(db, asset_id, body(payload))}

    @api.get('/assets/{asset_id}/file')
    def asset_file(asset_id: str, state_id: str | None = None, field: str | None = None):
        with service.db.transaction() as db:
            row = drama._row(db, asset_id, 'drama_asset')
            key = row.data.get('media_key')
            if state_id:
                state = drama._row(db, state_id, KB_STATE_KIND)
                resource = drama._row(db, state.parent, KB_RESOURCE_KIND)
                project = drama._project_of(db, resource)
                ref = (state.data.get('values', {}).get(field) or {}).get('value')
                if (not project or project.id != row.parent or not isinstance(ref, dict)
                        or ref.get('asset_id') != row.id):
                    raise DramaError('NOT_FOUND', '该状态未登记此素材', 404)
                key = ref.get('media_key')
            if not key:
                raise DramaError('NOT_FOUND', '素材没有可读取的文件', 404)
            try:
                path = service.store.path(key)
            except Exception:
                raise DramaError('NOT_FOUND', '素材文件不可读', 404) from None
            return FileResponse(path, media_type=row.data.get('mime') or None)

    @api.get('/assets/{asset_id}/preview')
    def asset_preview(asset_id: str):
        with service.db.transaction() as db:
            row = drama._row(db, asset_id, 'drama_asset')
            key = row.data.get('media_key')
            mime = row.data.get('mime') or ''
            if not key:
                raise DramaError('NOT_FOUND', '素材没有可读取的文件', 404)
        try:
            path = service.store.path(key)
        except Exception:
            raise DramaError('NOT_FOUND', '素材文件不可读', 404) from None
        if mime.startswith('audio/'):
            return FileResponse(path, media_type=mime)
        try:
            from PIL import Image
            with Image.open(path) as image:
                image.thumbnail((512, 512))
                buffer = BytesIO()
                image.save(buffer, 'PNG')
            return Response(buffer.getvalue(), media_type='image/png')
        except Exception:
            raise DramaError('NOT_FOUND', '素材预览生成失败', 404) from None

    # ---------------------------------------------------------------- 分镜台图片需求与依赖
    @api.get('/episodes/{episode_id}/image-requests')
    def list_episode_image_requests(episode_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': image_request_view(drama, db, episode_id)}

    @api.get('/episodes/{episode_id}/image-dependencies')
    def list_episode_image_dependencies(episode_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': image_dependencies(drama, db, episode_id)}

    @api.get('/episodes/{episode_id}/image-summary')
    def episode_image_summary(episode_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': image_summary(drama, db, episode_id)}

    @api.post('/episodes/{episode_id}/image-requests/batch-submit')
    def submit_episode_image_batch(episode_id: str, request: Request,
                                   payload: dict | None = None):
        queue = getattr(request.app.state, 'drama_queue', None)
        if queue is None:
            raise DramaError('QUEUE_UNAVAILABLE', '图片生成队列尚未就绪，请稍后再试', 409)
        return {'ok': True, 'data': batch_submit_images(
            drama, episode_id, body(payload),
            lambda request_id, options: queue.enqueue_image(request_id, options))}

    @api.post('/image-requests/{request_id}/replace')
    def replace_episode_image_request(request_id: str, payload: dict | None = None):
        with service.lock, service.db.transaction() as db:
            return {'ok': True, 'data': replace_image_request(drama, db, request_id, body(payload))}

    @api.post('/image-requests/{request_id}/restore')
    def restore_episode_image_request(request_id: str, payload: dict | None = None):
        with service.lock, service.db.transaction() as db:
            return {'ok': True, 'data': restore_image_request(drama, db, request_id, body(payload))}

    @api.post('/episodes/{episode_id}/image-positions')
    def change_episode_image_positions(episode_id: str, payload: dict | None = None):
        with service.lock, service.db.transaction() as db:
            return {'ok': True, 'data': change_image_positions(drama, db, episode_id, body(payload))}

    # ---------------------------------------------------------------- 素材库三维模型
    @api.post('/projects/{project_id}/model-assets')
    def upload_model_asset(project_id: str, file: UploadFile = File(...),
                           related_files: list[UploadFile] = File(default=[]),
                           name: str = '', desc: str = ''):
        main = store_model_file(service, file)
        related = [store_model_file(service, item, related=True) for item in (related_files or [])]
        with service.lock, service.db.transaction() as db:
            return {'ok': True, 'data': create_model_asset(
                drama, db, project_id, main, related, name=name, desc=desc)}

    @api.get('/assets/{asset_id}/model-preview')
    def asset_model_preview(asset_id: str, project_id: str | None = None,
                            version: int | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': model_preview(
                service, drama, db, asset_id, project_id=project_id, version=version)}

    @api.get('/assets/{asset_id}/model-files/{file_id}')
    def asset_model_file(asset_id: str, file_id: str, project_id: str | None = None):
        with service.db.transaction() as db:
            result = model_file(service, drama, db, asset_id, file_id, project_id=project_id)
        return FileResponse(result['path'], media_type=result['mime'])

    # ---------------------------------------------------------------- 场景大类
    @api.get('/projects/{project_id}/scene-categories')
    def list_scene_categories(project_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_scene_categories(db, project_id)}

    @api.post('/projects/{project_id}/scene-categories')
    def create_scene_category(project_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_scene_category(db, project_id, payload)}

    @api.put('/scene-categories/{category_id}')
    def update_scene_category(category_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.update_scene_category(db, category_id, payload)}

    @api.delete('/scene-categories/{category_id}')
    def delete_scene_category(category_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.delete_scene_category(db, category_id)}

    @api.get('/categories')
    def list_categories():
        with service.db.transaction() as db:
            return {'ok': True, 'data': rules.category_catalog(service.db, db)}

    @api.get('/knowledge')
    def list_knowledge(kind: str | None = None, project_id: str | None = None,
                       category: str | None = None, include_disabled: bool = False):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_knowledge(
                db, kind=kind, project_id=project_id, category=category,
                include_disabled=include_disabled)}

    @api.get('/knowledge/scope-migration/preview')
    def scope_migration_preview():
        with service.db.transaction() as db:
            return {'ok': True, 'data': rules.migration_preview(service.db, db)}

    @api.post('/knowledge/scope-migration/apply')
    def scope_migration_apply(payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': rules.migrate(service.db, db)}

    @api.get('/knowledge/{knowledge_id}/bindings')
    def knowledge_bindings(knowledge_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.knowledge_bindings(db, knowledge_id)}

    @api.post('/knowledge')
    def create_knowledge(payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_knowledge(db, payload)}

    @api.put('/knowledge/{knowledge_id}')
    def update_knowledge(knowledge_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.update_knowledge(db, knowledge_id, payload)}

    @api.get('/knowledge/{knowledge_id}/revisions')
    def knowledge_revisions(knowledge_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.knowledge_revisions(db, knowledge_id)}

    @api.post('/knowledge/{knowledge_id}/restore')
    def restore_knowledge(knowledge_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.restore_knowledge(db, knowledge_id, payload)}

    @api.delete('/knowledge/{knowledge_id}')
    def delete_knowledge(knowledge_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.delete_knowledge(db, knowledge_id, body(payload))}

    @api.post('/projects/{project_id}/bindings')
    def bind_knowledge(project_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.bind_knowledge(db, project_id, payload)}

    @api.delete('/projects/{project_id}/bindings/{knowledge_id}')
    def unbind_knowledge(project_id: str, knowledge_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.unbind_knowledge(db, project_id, knowledge_id)}

    # ---------------------------------------------------------------- 工作流档案
    @api.get('/workflow-profiles')
    def list_profiles():
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_workflow_profiles(db)}

    @api.post('/workflow-profiles')
    def create_profile(payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_workflow_profile(db, payload)}

    @api.put('/workflow-profiles/{profile_id}')
    def update_profile(profile_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.update_workflow_profile(db, profile_id, payload)}

    @api.delete('/workflow-profiles/{profile_id}')
    def delete_profile(profile_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.delete_workflow_profile(db, profile_id)}

    # ---------------------------------------------------------------- 生图工作流
    @api.get('/image-workflows')
    def list_image_workflows():
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_image_workflows(db)}

    @api.post('/image-workflows')
    def create_image_workflow(payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_image_workflow(db, payload)}

    @api.put('/image-workflows/{workflow_id}')
    def update_image_workflow(workflow_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.update_image_workflow(db, workflow_id, payload)}

    @api.delete('/image-workflows/{workflow_id}')
    def delete_image_workflow(workflow_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.delete_image_workflow(db, workflow_id)}

    # ---------------------------------------------------------------- 音频工作流
    @api.get('/audio-workflows')
    def list_audio_workflows():
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_audio_workflows(db)}

    @api.post('/audio-workflows')
    def create_audio_workflow(payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_audio_workflow(db, payload)}

    @api.put('/audio-workflows/{workflow_id}')
    def update_audio_workflow(workflow_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.update_audio_workflow(db, workflow_id, payload)}

    @api.delete('/audio-workflows/{workflow_id}')
    def delete_audio_workflow(workflow_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.delete_audio_workflow(db, workflow_id)}

    # ---------------------------------------------------------------- 集时间线
    @api.get('/episodes/{episode_id}/timeline')
    def get_timeline(episode_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': build_timeline(service, db, episode_id)}

    @api.post('/episodes/{episode_id}/timeline/clips/{segment_id}/replace')
    def replace_clip(episode_id: str, segment_id: str, payload: dict | None = None):
        asset_id = body(payload).get('asset_id')
        if not asset_id:
            raise DramaError('INVALID_ARGUMENT', '请选择要替换的视频')
        with service.db.transaction() as db:
            return {'ok': True, 'data': replace_timeline(service, db, episode_id, segment_id, asset_id)}

    @api.post('/episodes/{episode_id}/timeline/clips/{segment_id}/adopt')
    def adopt_clip(episode_id: str, segment_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': adopt_timeline(service, db, episode_id, segment_id, True)}

    @api.post('/episodes/{episode_id}/timeline/clips/{segment_id}/unadopt')
    def unadopt_clip(episode_id: str, segment_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': adopt_timeline(service, db, episode_id, segment_id, False)}

    # ---------------------------------------------------------------- 项目知识中心
    @api.get('/projects/{project_id}/kb')
    def kb_directory(project_id: str, catalog: bool = False):
        with service.db.transaction() as db:
            read = drama.kb_catalog if catalog else drama.kb_directory
            return {'ok': True, 'data': read(db, project_id)}

    @api.get('/projects/{project_id}/kb/profiles/{profile_id}')
    def kb_profile(project_id: str, profile_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.kb_profile(db, project_id, profile_id)}

    @api.post('/projects/{project_id}/kb/configure')
    def kb_configure(project_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.kb_configure(db, project_id, body(payload))}

    @api.post('/projects/{project_id}/kb/pair')
    def kb_pair(project_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.kb_pair(db, project_id, body(payload))}

    @api.post('/projects/{project_id}/kb/read')
    def kb_read(project_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.kb_read(db, project_id, body(payload))}

    @api.post('/projects/{project_id}/kb/migrate')
    def kb_migrate(project_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.kb_migrate(db, project_id)}

    @api.post('/projects/{project_id}/kb/categories')
    def kb_create_category(project_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.save_kb_category(db, project_id, body(payload))}

    @api.put('/projects/{project_id}/kb/categories/{category_id}')
    def kb_update_category(project_id: str, category_id: str, payload: dict):
        data = body(payload)
        data['category_id'] = category_id
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.save_kb_category(db, project_id, data)}

    @api.post('/projects/{project_id}/kb/delete-preview')
    def kb_delete_preview(project_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.kb_delete_preview(db, project_id, body(payload))}

    @api.post('/projects/{project_id}/kb/delete')
    def kb_delete_object(project_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.delete_kb_object(db, project_id, body(payload))}

    @api.post('/projects/{project_id}/kb/categories/{category_id}/fields')
    def kb_create_field(project_id: str, category_id: str, payload: dict):
        data = body(payload)
        data['category_id'] = category_id
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.save_kb_field(db, project_id, data)}

    @api.put('/projects/{project_id}/kb/fields/{field_id}')
    def kb_update_field(project_id: str, field_id: str, payload: dict):
        data = body(payload)
        data['field_id'] = field_id
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.save_kb_field(db, project_id, data)}

    @api.get('/projects/{project_id}/kb/resources')
    def kb_list_resources(project_id: str, keyword: str | None = None,
                          category_id: str | None = None, page: int | None = None,
                          per_page: int | None = None):
        params: dict = {}
        if keyword:
            params['keyword'] = keyword
        if category_id:
            params['category_id'] = category_id
        if page:
            params['page'] = page
        if per_page:
            params['per_page'] = per_page
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.kb_search(db, project_id, params)}

    @api.post('/projects/{project_id}/kb/search')
    def kb_search(project_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.kb_search(db, project_id, body(payload))}

    @api.post('/projects/{project_id}/kb/resources')
    def kb_create_resource(project_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.save_kb_resource(db, project_id, body(payload))}

    @api.get('/projects/{project_id}/kb/resources/{resource_id}')
    def kb_resource_detail(project_id: str, resource_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.kb_resource_detail(db, project_id, resource_id)}

    @api.put('/projects/{project_id}/kb/resources/{resource_id}')
    def kb_update_resource(project_id: str, resource_id: str, payload: dict):
        data = body(payload)
        data['resource_id'] = resource_id
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.save_kb_resource(db, project_id, data)}

    @api.post('/projects/{project_id}/kb/relations')
    def kb_create_relation(project_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.save_kb_relation(db, project_id, body(payload))}

    @api.get('/projects/{project_id}/kb/resources/{resource_id}/relations')
    def kb_list_relations(project_id: str, resource_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.kb_relations(db, project_id, resource_id)}

    @api.post('/projects/{project_id}/kb/resources/{resource_id}/states')
    def kb_publish_state(project_id: str, resource_id: str, payload: dict):
        data = body(payload)
        data['resource_id'] = resource_id
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.publish_kb_state(db, project_id, data)}

    @api.get('/projects/{project_id}/kb/resources/{resource_id}/state')
    def kb_read_state(project_id: str, resource_id: str, episode_id: str,
                      point: str | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.kb_state_at(
                db, project_id, resource_id, episode_id, point or 'end')}

    @api.post('/projects/{project_id}/kb/resources/{resource_id}/rewrite-preview')
    def kb_rewrite_preview(project_id: str, resource_id: str, payload: dict):
        data = body(payload)
        data['resource_id'] = resource_id
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.kb_rewrite_preview(db, project_id, data)}

    @api.post('/projects/{project_id}/kb/resources/{resource_id}/rewrite-apply')
    def kb_rewrite_apply(project_id: str, resource_id: str, payload: dict):
        data = body(payload)
        data['resource_id'] = resource_id
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.kb_rewrite_apply(db, project_id, data)}

    @api.post('/projects/{project_id}/kb/batch')
    def kb_batch(project_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.kb_batch(db, project_id, body(payload))}

    @api.get('/projects/{project_id}/kb/migrate-preview')
    def kb_migrate_preview(project_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.kb_migrate_preview(db, project_id)}

    # ---------------------------------------------------------------- 运行模式
    @api.get('/mode')
    def get_mode():
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.get_mode(db)}

    @api.put('/mode')
    def set_mode(payload: dict):
        with service.db.transaction() as db:
            result = drama.set_mode(db, payload)
        service.wake_all()
        return {'ok': True, 'data': result}

    # ---------------------------------------------------------------- 用户反馈问题库
    @api.get('/feedback-issues')
    def list_feedback_issues(project_id: str | None = None, episode_id: str | None = None,
                             status: str | None = None, category: str | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': feedback.list(
                db, project_id=project_id, episode_id=episode_id,
                status=status, category=category)}

    @api.post('/feedback-issues')
    def create_feedback_issue(payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': feedback.create(db, payload)}

    @api.get('/feedback-issues/{issue_id}')
    def get_feedback_issue(issue_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': feedback.detail(db, issue_id)}

    @api.put('/feedback-issues/{issue_id}')
    def update_feedback_issue(issue_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': feedback.update(db, issue_id, payload)}

    # ---------------------------------------------------------------- 返修意见（统一存储、合并查询）
    def query_payload(request):
        payload = {}
        for key, value in request.query_params.multi_items():
            if key in payload:
                existing = payload[key]
                payload[key] = [*existing, value] if isinstance(existing, list) else [existing, value]
            else:
                payload[key] = value
        return payload

    @api.post('/repair-opinions')
    def create_repair_opinion(payload: dict):
        try:
            return {'ok': True, 'data': opinions.submit_opinion(
                drama, service, body(payload), short_ids=short_ids)}
        except DramaError:
            raise
        except Exception as exc:
            LOG.exception('保存返修意见内部错误')
            raise DramaError('INTERNAL_ERROR', '保存返修意见失败，请稍后重试', 500,
                             extra={'reason_code': type(exc).__name__}) from exc

    @api.get('/repair-opinions')
    def list_repair_opinions(request: Request):
        try:
            with service.db.transaction() as db:
                data = opinions.query_opinions(drama, db, query_payload(request),
                                               short_ids=short_ids)
            return {'ok': True, 'data': data}
        except DramaError:
            raise
        except Exception as exc:
            LOG.exception('查询返修意见内部错误')
            raise DramaError('INTERNAL_ERROR', '查询返修意见失败，请稍后重试', 500,
                             extra={'reason_code': type(exc).__name__}) from exc

    @api.get('/repair-opinions/{opinion_ref}')
    def get_repair_opinion(opinion_ref: str, request: Request):
        try:
            payload = query_payload(request)
            payload['opinion_id'] = opinion_ref
            with service.db.transaction() as db:
                data = opinions.query_opinions(drama, db, payload, short_ids=short_ids)
            if not data.get('items'):
                raise DramaError('NOT_FOUND', f'意见 {opinion_ref} 不存在或已移除', 404,
                                 field='opinion_id')
            data['item'] = data['items'][0]
            return {'ok': True, 'data': data}
        except DramaError:
            raise
        except Exception as exc:
            LOG.exception('读取返修意见内部错误')
            raise DramaError('INTERNAL_ERROR', '读取返修意见失败，请稍后重试', 500,
                             extra={'reason_code': type(exc).__name__}) from exc

    return api
