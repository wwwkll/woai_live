"""短剧 REST API；只挂 /api/drama，不改变直播路由。"""
from fastapi import APIRouter
from fastapi.responses import FileResponse

from .service import DramaError, DramaService
from .timeline import adopt as adopt_timeline, build as build_timeline, replace as replace_timeline


def create_router(service):
    drama = DramaService(service)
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
    def list_project_documents(project_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_documents(db, project_id=project_id)}

    @api.get('/episodes/{episode_id}/documents')
    def list_episode_documents(episode_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_documents(db, episode_id=episode_id)}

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
    def list_segments(episode_id: str):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_segments(db, episode_id)}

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

    @api.post('/segments/{segment_id}/asset-requests')
    def create_asset_request(segment_id: str, payload: dict):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.create_asset_request(db, segment_id, payload)}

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

    @api.delete('/assets/{asset_id}')
    def delete_asset(asset_id: str, payload: dict | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.delete_asset(db, asset_id, body(payload))}

    @api.get('/assets/{asset_id}/file')
    def asset_file(asset_id: str):
        with service.db.transaction() as db:
            row = drama._row(db, asset_id, 'drama_asset')
            key = row.data.get('media_key')
            if not key:
                raise DramaError('NOT_FOUND', '素材没有可读取的文件', 404)
            try:
                path = service.store.path(key)
            except Exception:
                raise DramaError('NOT_FOUND', '素材文件不可读', 404) from None
            return FileResponse(path, media_type=row.data.get('mime') or None)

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

    @api.get('/knowledge')
    def list_knowledge(kind: str | None = None, project_id: str | None = None):
        with service.db.transaction() as db:
            return {'ok': True, 'data': drama.list_knowledge(db, kind=kind, project_id=project_id)}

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

    return api
