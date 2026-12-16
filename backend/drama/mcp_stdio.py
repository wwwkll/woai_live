"""短剧 MCP stdio 桥：把标准 MCP 工具调用转发到本机控制服务。

业务实现位于 backend/drama/mcp_api.py；本文件只负责 JSON-RPC 协议、工具描述和
stdio 传输。控制服务未运行时返回 BACKEND_UNAVAILABLE，不缓存旧结果。

启动：python -m backend.drama.mcp_stdio [--config 配置路径]
"""
import argparse
import json
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from ..config import load


def _ensure_utf8_stdio():
    """把 stdio 固定成 UTF-8：MCP 协议按 UTF-8 传中文，不跟窗口代码页走。"""
    for stream_name in ('stdin', 'stdout'):
        stream = getattr(sys, stream_name, None)
        reconfigure = getattr(stream, 'reconfigure', None)
        if callable(reconfigure):
            try:
                reconfigure(encoding='utf-8')
            except Exception:
                pass

PROTOCOL_VERSION = '2024-11-05'

SKILL_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'action': {'type': 'string', 'enum': ['list', 'detail', 'versions'],
                   'description': '不传时，带 skill_id 返回详情，不带返回清单'},
        'skill_id': {'type': 'string',
                     'description': '技能编号；不传时列出清单，传技能编号可读取主体和附属文件'},
        'keywords': {'type': 'array', 'items': {'type': 'string'},
                     'description': '技能关键词，用于清单过滤'},
        'stage': {'type': 'string', 'enum': ['写剧本', '导演设计', '物理世界整理', '转分镜', '生图', '写提示词'],
                  'description': '当前业务阶段；清单包含各阶段通用和适用本阶段的技能。携带创作任务编号时以该任务阶段为准'},
        'category': {'type': 'string', 'description': '按题材分类筛选技能'},
        'creation_task_id': {'type': 'string',
                             'description': '携带时按实际任务的项目和阶段列出、读取技能；读取正文后记录实际版本'},
        'project_id': {'type': 'string',
                       'description': '题材分类适用时用于校验技能是否适用于当前项目'},
    },
}

QUERY_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['action'],
    'properties': {
        'action': {'type': 'string', 'enum': ['scopes', 'context', 'prepare', 'list', 'detail', 'revision',
                                              'search', 'grep', 'tree', 'get_workflow', 'prepare_workflow',
                                              'directory', 'state', 'relations', 'read', 'batch_read', 'migrate_preview',
                                              'models', 'run_settings', 'image_requests', 'image_dependencies',
                                              'repair_opinions', 'repair_impact', 'repair_handoff',
                                              'model_preview', 'dispatch_binding', 'delivery_candidates'],
                   'description': 'get_workflow 读取整条短剧工作流。prepare_workflow 按项目及所选原文、采用剧本或导演稿'
                                  '核对开工资料，返回实际起点、集数、采用稿与修订、分镜按场或整集写、审核按段或全量、'
                                  '自动接续到哪一步及缺项；该预览只读，不创建轮次、不改状态。dispatch_binding 查询当前对话'
                                  '可恢复的派工任务与身份绑定（轮次、任务短码、原作者、领取记录、调度会话、接管代次、'
                                  '交付方式、恢复状态）；可用任务短码直接定位所属轮次，省略任务且唯一匹配时自动关联，'
                                  '多项匹配时列出候选任务短码，不返回无权限会话与资料。delivery_candidates 查询当前任务'
                                  '的有效候选稿、候选集版本、已确认候选、被排除稿件与是否需要作者确认；只读，不登记候选、'
                                  '不触发恢复、不返回正文。六位短编号可直接填写，'
                                  '平台先解析成内部编号；历史长编号继续有效。知识库（resource=kb）查询用 directory（知识库目录，需 project_id）、'
                                  'search（搜索，透传 keyword、category_id、episode_id、point、page、per_page）、'
                                  'detail（资源详情，需 resource_id）、state（时间状态，需 resource_id、episode_id、point）、'
                                  'relations（直接关系，需 resource_id）。'},
        'resource': {'type': 'string', 'enum': [
            'project', 'episode', 'document', 'document_revision', 'scene', 'segment', 'prompt',
            'prompt_revision', 'asset_request', 'role', 'asset', 'asset_profile', 'knowledge_item', 'keyframe', 'white_model', 'voice_audio',
            'knowledge_revision', 'reference_source', 'reference_episode', 'reference_doc',
            'queue_job', 'edit_clip', 'generation_queue', 'reference_task', 'workflow_profile',
            'image_workflow', 'audio_workflow',
            'prompt_review', 'source_document', 'source_range', 'source_ref',
            'adaptation_progress', 'creation_task', 'review_package', 'stage_review',
            'sound_plan', 'sound_plan_versions', 'category_catalog',
            'workflow_status', 'required_credentials', 'kb',
            'image_request', 'image_requests', 'image_dependency', 'model_catalog']},
        'project_id': {'type': 'string', 'description': '项目编号；支持六位短编号，历史长编号继续有效'},
        'write_granularity': {'type': 'string', 'enum': ['per_scene', 'whole_episode'],
                              'description': '开工预览：分镜按场（per_scene）或整集（whole_episode）写；'
                                             '不传取平台配置默认值'},
        'review_granularity': {'type': 'string', 'enum': ['per_segment', 'full'],
                               'description': '开工预览：审核按段（per_segment）或全量（full）；'
                                              '不传取平台配置默认值'},
        'items': {'type': 'array', 'items': {'type': 'object'},
                  'description': 'batch_read 每项传 resource_id，可选 mode、fields、episode_id、point'},
        'fields': {'type': 'array', 'items': {'type': 'string'}},
        'episode_from': {'type': 'integer', 'minimum': 1},
        'episode_to': {'type': 'integer', 'minimum': 1},
        'keyword': {'type': 'string', 'description': '知识库搜索关键词；匹配名称、别名、简述、文字字段、标签、直接关联对象名、素材名及用途'},
        'category_id': {'type': 'string', 'description': '知识库资源分类编号；搜索过滤、资源归属用'},
        'resource_id': {'type': 'string', 'description': '知识库资源编号；详情、时间状态、直接关系用，也可用 id'},
        'point': {'type': 'string', 'enum': ['start', 'end'],
                 'description': '知识库时间状态：start 取该集开场（上一个已生效状态），end 取该集结束完整状态'},
        'per_page': {'type': 'integer', 'minimum': 1, 'maximum': 100,
                    'description': '知识库搜索每页条数；与 page 配套'},
        'episode_id': {'type': 'string'},
        'scope': {'type': 'string', 'enum': ['all', 'episode', 'project'],
                  'description': '文档归属筛选：episode 只看集内、project 只看项目全局、all 全部；'
                                 '不传保持现有范围。与 episode_id 同传时先按集收窄再按归属过滤'},
        'segment_id': {'type': 'string'},
        'prompt_id': {'type': 'string'},
        'document_id': {'type': 'string', 'description': 'prepare_workflow 时可指定采用的原文'},
        'script_document_id': {'type': 'string', 'description': '开工或物理世界整理所采用的剧本'},
        'director_document_id': {'type': 'string', 'description': '物理世界整理采用的导演稿'},
        'workflow_profile_id': {'type': 'string', 'description': '生图规划采用的视频工作流档案'},
        'profile_id': {'type': 'string', 'description': 'asset_profile 详情的资产档案编号'},
        'pending_only': {'type': 'boolean', 'description': '关键帧仅返回本集待处理意见'},
        'request_id': {'type': 'string',
                       'description': '图片需求编号；支持平台六位短编号，历史长编号继续有效'},
        'request_ids': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 100,
                        'description': '返修影响清单/交接要检查的图片需求编号列表；支持六位短编号'},
        'image_no': {'type': 'string', 'description': '图片编号；查询或返修时按图号定位'},
        'opinion_id': {'type': 'string',
                       'description': '返修意见编号（OP-000001 或内部编号）；传 opinion 时只回读该条意见，'
                                      '也接受存量记录的 repair_id，跨项目或不存在返回 404'},
        'opinion_code': {'type': 'string', 'description': '返修意见对外编号，如 OP-000001；与 opinion_id 等价'},
        'target_type': {'type': 'string',
                        'enum': ['shot', 'request', 'plan', 'keyframe', 'reference'],
                        'description': '返修意见目标类型：shot 仅镜头、request 图片需求、plan 规划占位、'
                                       'keyframe 关键帧、reference 参考图'},
        'keyframe_id': {'type': 'string', 'description': '关键帧编号；按关键帧筛选返修意见'},
        'reference_asset_id': {'type': 'string', 'description': '参考素材编号；按参考图筛选返修意见'},
        'plan_key': {'type': 'string', 'description': '素材规划占位编号；按规划条目筛选返修意见'},
        'client_request_id': {'type': 'string',
                              'description': '提交返修意见时的请求编号；用于回读本次提交，找不到返回空列表'},
        'shot': {'type': 'string', 'description': '镜头号；查询图片需求或返修意见时按镜头过滤'},
        'frame': {'type': 'integer', 'minimum': 1,
                  'description': '帧序；查询图片需求或返修意见时按图位过滤'},
        'level': {'type': 'integer', 'minimum': 1,
                  'description': '依赖层级；只返回该层级的图片需求'},
        'selectable': {'type': 'boolean',
                       'description': '只返回当前可提交（true）或不可提交（false）的图片需求'},
        'verify': {'type': 'boolean',
                   'description': 'image_requests 回读核对：把本次过滤命中的正式需求按集回读，'
                                  '核对段、镜、帧与当前修订，返回 verified 与 read_back；'
                                  '只读不写库，可代替页面核验前的自查'},
        'run_id': {'type': 'string',
                   'description': '运行轮次编号；models 读取该轮保存的模型清单，run_settings 读取该轮执行设置；'
                                  'dispatch_binding 可传轮次长/短码，也可用任务短码定位所属轮次'},
        'task_id': {'type': 'string',
                    'description': '任务编号；dispatch_binding 与派工任务预检/提交用，支持任务六位短编号'},
        'dispatch_binding': {'type': 'object', 'additionalProperties': True,
                             'description': '派工绑定；查询候选时可原样携带最新领取结果，用于核对当前派工代次'},
        'agent': {'type': 'string', 'description': '本次提交人身份；按本轮授权范围判定，不需要等于原作者'},
        'author_session_id': {'type': 'string', 'description': '本次实际提交人身份；平台按本轮登记身份记录实际提交人'},
        'dispatcher': {'type': 'string', 'description': '当前调度者身份；接管后旧调度者不能继续推进'},
        'takeover_generation': {'type': 'integer', 'minimum': 0,
                                'description': '接管代次；与轮次记录不一致时拒绝继续'},
        'available_models': {'type': 'array', 'items': {'type': 'object'},
                             'description': 'models 用来核对的外部平台自报清单，会标明来源，不当成平台探测结果'},
        'engine': {'type': 'string', 'enum': ['comfyui', 'tela'],
                   'description': '生成引擎；图片固定 comfyui，视频默认 tela、可切 comfyui'},
        'engine_params': {'type': 'object',
                          'description': '引擎参数；当前只允许保存 seed（整数）'},
        'dedupe_key': {'type': 'string',
                       'description': '批量提交的去重请求号；同一批相同需求只提交一次，便于调用方重试'},
        'role_id': {'type': 'string'},
        'asset_id': {'type': 'string'},
        'knowledge_id': {'type': 'string'},
        'job_id': {'type': 'string'},
        'bvid': {'type': 'string'},
        'id': {'type': 'string'},
        'review_id': {'type': 'string', 'description': '审核记录编号；也可用 id'},
        'conversation': {'type': 'string',
                        'description': 'Harness 对话绑定；流程状态按对话过滤运行一览'},
        'ids': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 50},
        'q': {'type': 'string'},
        'keywords': {'type': ['string', 'array'], 'items': {'type': 'string'}, 'maxItems': 20},
        'mode': {'type': 'string', 'enum': ['all', 'any', 'overview', 'detail', 'fields', 'state']},
        'regex': {'type': 'boolean'},
        'case_sensitive': {'type': 'boolean'},
        'context_lines': {'type': 'integer', 'minimum': 0, 'maximum': 3},
        'resources': {'type': 'array', 'items': {'type': 'string'}},
        'title_contains': {'type': 'string'},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 500},
        'offset': {'type': 'integer', 'minimum': 0},
        'v': {'type': 'integer'},
        'status': {'type': ['string', 'array'], 'items': {'type': 'string'},
                   'description': '素材需求查询可按 pending/applied/resolved/ignored/deleted 过滤；'
                                  '返修意见可按 待处理/待返修/已处理 或 open/rework/resolved 过滤，'
                                  '多个状态用逗号分隔或数组；待处理含待返修，不传状态时返回全部（含刚提交的待处理）'},
        'include_deleted': {'type': 'boolean'},
        'summary': {'type': 'boolean', 'description': '列表返回按状态/类型/槽位/所属汇总'},
        'slot': {'type': 'string'},
        'owner': {'type': 'string'},
        'type': {'type': 'string'},
        'filters': {'type': 'object'},
        'detail_options': {'type': 'object'},
        'page': {'type': 'integer', 'minimum': 1},
        'page_size': {'type': 'integer', 'minimum': 1, 'maximum': 50},
        'sort': {'type': 'string'},
        'creation_task_id': {'type': 'string',
                             'description': '创作任务编号；查询时携带即记录本次实际返回范围'},
        'start': {'type': 'integer', 'minimum': 1,
                  'description': 'source_range 起始行，1 基'},
        'end': {'type': 'integer', 'minimum': 1, 'description': 'source_range 结束行，闭区间'},
        'source_ids': {'type': ['string', 'array'], 'items': {'type': 'string'},
                       'maxItems': 50,
                       'description': '原文检索限定文件编号；也可用 document_ids 或 source_document_ids'},
        'document_ids': {'type': ['string', 'array'], 'items': {'type': 'string'},
                         'maxItems': 50, 'description': '同 source_ids，原文检索限定文件'},
        'source_document_ids': {'type': ['string', 'array'], 'items': {'type': 'string'},
                                'maxItems': 50, 'description': '同 source_ids，原文检索限定文件'},
        'line_start': {'type': 'integer', 'minimum': 1,
                       'description': '原文检索起始行，1 基，须与 line_end 同时填写'},
        'line_end': {'type': 'integer', 'minimum': 1,
                     'description': '原文检索结束行，闭区间，须与 line_start 同时填写'},
        'episode': {'type': 'integer', 'minimum': 1,
                    'description': '按集检索原文，依赖原文登记的起始集与结束集'},
        'episode_no': {'type': 'integer', 'minimum': 1, 'description': '同 episode'},
        'revision': {'type': 'integer', 'minimum': 1},
        'purpose': {'type': 'string', 'enum': ['read', 'main', 'context']},
        'stage': {'type': 'string', 'enum': ['写剧本', '导演设计', '物理世界整理', '转分镜', '生图', '写提示词']},
        'purpose': {'type': 'string', 'enum': ['create', 'edit'],
                    'description': '开工用途：create 新增（一次写多集剧本，凭证覆盖本项目还没有导演设计稿的集，只限写剧本阶段）；'
                                   'edit 修改（缺省，凭证只锁开工时给的这一集和阶段）'},
        'include_body': {'type': 'boolean'},
        'category': {'type': 'string', 'description': '按题材分类筛选规则'},
    },
}

WRITE_SCHEMA = {
    'type': 'object',
    # 每个动作使用的顶层字段不同；除下面声明的常用字段外，允许动作自带字段通过，
    # 由服务端按动作校验，避免单条新建分镜段、提示词等被 schema 误挡。
    'additionalProperties': True,
    'required': ['action'],
    'properties': {
        'action': {'type': 'string', 'enum': [
            'create_project', 'update_project', 'create_episode', 'update_episode',
            'create_document', 'save_document', 'upload_document',
            'archive_document', 'set_document_scope',
            'create_scene', 'update_scene', 'create_segment', 'create_segments',
            'reorder_segments', 'move_segment',
            'update_segment', 'delete_segment', 'delete_segments',
            'set_segment_refs', 'set_segment_review_state', 'create_prompt', 'create_prompts',
            'set_prompt_slots', 'save_prompt_version', 'delete_prompt',
            'delete_prompts', 'delete_prompt_videos',
            'select_prompt',
            'create_role', 'create_asset',
            'edit_role', 'edit_asset', 'replace_asset_file',
            'create_workflow_profile', 'update_workflow_profile', 'delete_workflow_profile',
            'create_image_workflow', 'update_image_workflow', 'delete_image_workflow',
            'create_audio_workflow', 'update_audio_workflow', 'delete_audio_workflow',
            'set_run_mode',
            'create_asset_request', 'precheck_image_requests', 'link_asset_request',
            'update_asset_request',
            'save_physical_world_check', 'publish_keyframe', 'process_keyframe_feedback',
            'register_white_model', 'register_white_model_capture',
            'save_asset_profile', 'save_asset_state', 'save_asset_relation',
            'save_camera', 'invalidate_camera', 'save_camera_image', 'invalidate_camera_image', 'render_voice_reverb',
            'cancel_asset_request',
            'delete_asset_request',
            'bind_asset_to_request', 'apply_asset_request', 'replace_asset_request',
            'submit_generation', 'generate_prompt', 'submit_prompt_review',
            'submit_prompt_reviews', 'submit_generations',
            'submit_image_generations', 'regenerate_image',
            'submit_image_requests', 'replace_image_request', 'restore_image_request',
            'change_image_positions', 'submit_videos',
            'cancel_generation', 'pause_generation',
            'submit_refine', 'submit_workflow', 'compile_workflow',
            'validate_workflow', 'export_episode', 'fetch_reference',
            'create_reference_summary', 'edit_reference_summary', 'edit_reference_episode',
            'replace_timeline_clip',
            'create_source_document', 'update_source_document', 'apply_source_document',
            'delete_source_document', 'save_source_ref', 'delete_source_ref',
            'begin_creation_task', 'resume_creation_task', 'close_creation_task',
            'attach_task_material', 'prepare_stage_review', 'submit_stage_review',
            'issues_query', 'issue_submit', 'issue_batch_submit', 'issue_merge_request',
            'feedback_query', 'feedback_create', 'feedback_update',
            'save_sound_plan', 'create_sound_clip', 'update_sound_clip',
            'delete_sound_clip', 'commit_sound_plan', 'preview_sound_generation',
            'generate_sound_prompt', 'submit_sound_generation',
            'submit_sound_generations', 'apply_sound_candidate',
            'cancel_sound_generation',
            'kb_save_category', 'kb_save_field', 'kb_save_resource', 'kb_save_relation',
            'kb_publish_state', 'kb_rewrite_preview', 'kb_rewrite_apply',
            'kb_delete', 'kb_delete_preview', 'kb_batch', 'kb_pair', 'kb_migrate', 'kb_configure',
            'set_serial_plan', 'abandon_run', 'rerun_stage',
            'claim_director_task', 'check_director_task', 'submit_director_task',
            'confirm_delivery_candidate', 'watch_director_run', 'confirm_director_reassign',
            'confirm_reassign', 'reassign_director_task', 'ack_notices']},
        'project_id': {'type': 'string', 'description': '项目编号；支持六位短编号，历史长编号继续有效'},
        'episode_id': {'type': 'string',
                       'description': '集编号（支持六位短编号）；集内文档的所属集；scope=project 时不传'},
        'scope': {'type': 'string', 'enum': ['episode', 'project'],
                  'description': '文档归属：episode 归到某一集（必须带 episode_id）、'
                                 'project 项目全局（不能带 episode_id）；新建不传时按 episode_id 推断，'
                                 '编辑只改归属用 set_document_scope'},
        'enabled': {'type': 'boolean',
                    'description': '启停用：false 停用后不再进入 MCP 列表、流程状态和审核资料包，'
                                   '详情仍可读并标注已停用；阶段文档（改编剧本、导演设计、分镜稿）不可停用；'
                                   '规则和技能的启停用由管理员工具维护'},
        'segment_id': {'type': 'string'},
        'prompt_id': {'type': 'string',
                      'description': '单条提示词编号；批量审核或生成改用顶层 prompt_ids 数组'},
        'scene_id': {'type': 'string',
                     'description': '更新场次时指定目标；创建分镜段或素材需求时指定所属场次'},
        'profile_id': {'type': 'string', 'description': '资产档案编号；新建资产档案时省略'},
        'state_id': {'type': 'string', 'description': '素材需求出图后归属的资产状态编号，须同时填写 profile_id'},
        'asset_purpose': {'type': 'string', 'description': '素材存入资产状态时的用途'},
        'camera_id': {'type': 'string', 'description': '场地档案中的机位编号'},
        'camera_position': {'type': 'string', 'description': '场地档案中机位的相对位置'},
        'view': {'type': 'string', 'description': '机位视角'},
        'direction': {'type': 'string', 'description': '机位朝向'},
        'angle_group': {'type': 'string', 'description': '机位角度组'},
        'image_kind': {'enum': ['空景底图', '白模截图', '深度图', '关键帧'], 'description': '机位图片的用途'},
        'image_source': {'type': 'object', 'description': '机位图片的来源与参数'},
        'invalid_reason': {'type': 'string', 'description': '机位或机位图片作废的实际原因'},
        'preset': {'enum': ['light', 'medium', 'strong'], 'description': '人物心声混响预设'},
        'strength': {'type': 'number', 'exclusiveMinimum': 0, 'maximum': 0.8, 'description': '人物心声混响强度，与预设二选一'},
        'description': {'type': 'string', 'description': '资产档案公用说明、该状态的完整说明或资产关联说明'},
        'abstract': {'type': 'boolean', 'description': '概念资产只存介绍、文字状态和关系'},
        'aliases': {'type': 'array', 'items': {'type': 'string'}, 'description': '资产档案别名'},
        'scene_ids': {'type': 'array', 'items': {'type': 'string'}, 'description': '资产档案实际出现的场次编号'},
        'from_id': {'type': 'string', 'description': '资产关联起点档案编号'},
        'to_id': {'type': 'string', 'description': '资产关联终点档案编号'},
        'label': {'type': 'string', 'description': '资产关联的关系标签'},
        'images': {'type': 'array', 'items': {'type': 'object'}, 'description': '状态图片，每项传 asset_id 和 purpose'},
        'audio': {'type': 'array', 'items': {'type': 'object'}, 'description': '状态的音频，每项传 asset_id 和 purpose，可附 tone、occasion'},
        'white_models': {'type': 'array', 'items': {'type': 'object'}, 'description': '状态的白模版本，每项传 scene_id 和已登记的 model_id'},
        'image_route': {'type': 'string', 'description': '新建或更新场次的本场路线'},
        'pid': {'type': 'string',
                'description': '提示词编号，如 A；select_prompt 可用 prompt_id 或 pid 选择，二者同时传时必须一致'},
        'document_id': {'type': 'string', 'description': '文档编号；正式生图需求可指定本镜采用的分镜'},
        'id': {'type': 'string',
               'description': '对象编号；编辑、保存、同步分镜稿、归档或恢复文档时可直接用它代替 document_id'},
        'director_id': {'type': 'string', 'description': '物理世界检查所用导演稿编号'},
        'world_id': {'type': 'string', 'description': '本集物理世界整理结果文档编号'},
        'checks': {'type': 'object', 'description': '第9节条款为键，每项填 result（passed/failed/not_applicable）与 evidence'},
        'keyframe_id': {'type': 'string', 'description': '要处理意见的当前关键帧编号'},
        'reference_id': {'type': 'string', 'description': '处理参考图片意见时填写关键帧实际引用的素材编号'},
        'grid': {'type': 'object', 'description': '段级格图填写 rows、columns、cells；每格含 row、column、shot、purpose'},
        'white_model_capture_id': {'type': 'string', 'description': '正式白模生图引用的截图核对记录'},
        'category_id': {'type': 'string', 'description': '知识库资源分类编号'},
        'field_id': {'type': 'string', 'description': '知识库字段编号；新建字段时省略'},
        'resource_id': {'type': 'string', 'description': '知识库资源编号；新建资源时省略'},
        'code': {'type': 'string', 'description': '知识库分类或字段编号；创建后不可改'},
        'media': {'type': 'boolean', 'description': '知识库分类是否配置素材字段'},
        'doc_link': {'type': 'boolean', 'description': '知识库分类是否关联项目文档'},
        'operation_id': {'type': 'string', 'description': '知识中心同一写入请求重试编号'},
        'work': {'type': 'string', 'description': '同一作品的中英文项目填相同名称'},
        'language': {'type': 'string', 'description': '知识中心语言，中文或英文'},
        'other_project_id': {'type': 'string'},
        'other_id': {'type': 'string', 'description': '中英文对应的另一端资源编号'},
        'origin': {'type': 'object', 'description': '来源 mode 取未处理、采用、改编、独立新增，采用或改编填写 document_id、revision、start、end，改编填写 content'},
        'conversion': {'type': 'string', 'description': '确认字段类型转换时回传预览的校验值'},
        'doc_id': {'type': 'string', 'description': '知识库资源关联的项目文档编号'},
        'required': {'type': 'boolean', 'description': '知识库字段是否必填'},
        'allow_unspecified': {'type': 'boolean', 'description': '知识库字段是否允许填“暂无”'},
        'options': {'type': 'array', 'items': {'type': 'object'},
                   'description': '知识库单选多选字段的选项；每项 code + label'},
        'values': {'type': 'object',
                  'description': '知识库字段值，按字段编号逐项填写；状态写入只交本次变化的部分'},
        'operations': {'type': 'array', 'items': {'type': 'object'},
                      'description': '知识库批量操作；每项 op（save_category/save_field/save_resource/save_relation/publish_state/delete）、'
                                     'temp_id（须以 tmp: 开头，批内引用同批新记录），其余字段与单条动作同名'},
        'aliases': {'type': 'array', 'items': {'type': 'string'}, 'description': '知识库资源别名'},
        'summary': {'type': 'string', 'description': '知识库资源简述'},
        'point': {'type': 'string', 'enum': ['start', 'end'],
                 'description': '知识库状态写入或改写的时间节点归属；查询用 query_drama 的 point'},
        'expected_keyframe_id': {'type': 'string', 'description': '重出后提交新图时，填写将被替换的当前关键帧编号'},
        'shot': {'type': 'string', 'description': '正式分镜镜号；段级参考图留空'},
        'frame': {'type': 'integer', 'minimum': 1, 'description': '镜头的帧序，缺省为1'},
        'references': {'type': 'array', 'items': {'type': 'object'},
                       'description': '实际引用顺序，每项填 asset_id 或 request_id 和 purpose。普通登记有多图时，提示词逐行写“图1：用途”'
                                      '，须与各项 purpose 一致；换图、加图或调序须同时提交核对后的 gen_prompt。'
                                      '参考生图用 repaint_base=true 标明唯一重绘底图；都只借风格时逐项填 false。'
                                      '可附 white_model_capture_id；成品的手工声明用 asset_id。'},
        'image_workflow_id': {'type': 'string',
                              'description': '该图采用的生图工作流编号；从 query_drama 的 list/image_workflow'
                                             ' 按已确认路线、生成形式和参考图张数选择。填写后随需求保存，不在提交时换模板。'},
        'image_width': {'type': 'integer', 'minimum': 1, 'description': '输出宽度，缺省按工作流；如显式覆盖须与 image_height 一起填写，固定配方不可覆盖'},
        'image_height': {'type': 'integer', 'minimum': 1, 'description': '输出高度，缺省按工作流；如显式覆盖须与 image_width 一起填写，固定配方不可覆盖'},
        'workflow_profile_id': {'type': 'string', 'description': '生成段采用的视频工作流档案编号'},
        'max_segment_seconds': {'type': 'integer', 'description': '视频工作流档案的单次生成时长上限，缺省10秒'},
        'shot_coverage': {'type': 'array', 'items': {'type': 'object'},
                          'description': '每项填 shot、start、end 表示原镜号与覆盖起止；可附 source_duration 声明原镜完整长度'},
        'shot_routes': {'type': 'array', 'items': {'type': 'object'},
                        'description': '生成段的每镜路线，填写 shot、category、skill、reason、consistency、world_tier、frame_count、missing'},
        'continuity': {'type': 'string', 'description': '前后生成段接点的画面、表演及声音'},
        'segment_snapshot': {'type': 'array', 'items': {
                                 'type': 'object',
                                 'properties': {'no': {'type': ['integer', 'null']},
                                                'duration': {'type': ['integer', 'null']}}},
                             'description': '旧版段落清单参数，只有段号和时长；新调用请用 storyboard_segments'},
        'storyboard_segments': {'type': 'array', 'items': {
                                    'type': 'object',
                                    'properties': {'no': {'type': 'integer'},
                                                   'order': {'type': 'integer'},
                                                   'duration': {'type': 'integer'}}},
                                'required': ['no', 'order', 'duration'],
                                'description': 'upload_document 上传分镜稿时随正文提交的段落清单：'
                                               '每项填段号 no、顺序 order、时长 duration（整数秒）。'
                                               '平台在同一事务内重读版本、段号、顺序和时长，一致才同时保存正文与清单；'
                                               '不一致返回 STORYBOARD_SYNC_CONFLICT，带当前修订、原段数、当前段数、首处差异和完整清单入口'},
        'request_id': {'type': 'string',
                       'description': '图片需求编号；替换或恢复旧图用，支持平台六位短编号'},
        'items': {'type': 'array', 'items': {'type': 'object'},
                  'description': 'submit_image_requests 批量提交用；每项必须传 request_id（支持六位短编号）'
                                 '和目标 revision，同一批重复选择只提交一次；缺号或无法解析时整单拒绝'
                                 '（IMAGE_REQUEST_REQUIRED/IMAGE_REQUEST_NOT_FOUND），不创建任何推理任务'},
        'engine': {'type': 'string', 'enum': ['comfyui', 'tela'],
                   'description': '视频提交引擎：默认 tela，可切 comfyui；图片固定 comfyui'},
        'engine_params': {'type': 'object',
                          'description': '视频引擎参数，当前只允许 {"seed": 整数}'},
        'dedupe_key': {'type': 'string',
                       'description': 'submit_image_requests 去重请求号：重试同一批时沿用同一个值'},
        'restore_mode': {'type': 'string', 'enum': ['simple', 'complex'],
                         'description': '恢复旧图方式：simple 输入未变直接切回；complex 交 Agent 提交修改清单并等用户确认'},
        'asset_version': {'type': 'integer', 'minimum': 1,
                          'description': '恢复旧图时目标历史版本的素材版本号'},
        'index': {'type': 'integer', 'minimum': 0,
                  'description': '恢复旧图时按历史列表序号选择，也可用 asset_id 或 media_key'},
        'op': {'type': 'string',
               'description': '图位调整操作：insert/reorder/split/merge/delete'},
        'orders': {'type': 'array', 'items': {'type': 'object'},
                   'description': '图位调整每项传 request_id 和目标 segment_id、shot、frame'},
        'confirmation': {'type': 'object',
                         'description': '复杂恢复的用户确认记录，含确认人与确认内容'},
        'role_id': {'type': 'string'},
        'asset_id': {'type': 'string'},
        'knowledge_id': {'type': 'string'},
        'job_id': {'type': 'string'},
        'profile_id': {'type': 'string'},
        'workflow_id': {'type': 'string',
                        'description': '生图或音频工作流编号；创建后由返回结果给出'},
        'audio_workflow_id': {'type': 'string',
                              'description': '音频工作流编号；创建后由返回结果给出'},
        'workflow': {'type': 'object',
                     'description': '生图工作流文件登记：{"source_path": "本机JSON路径"} 或 {"media_key": "已上传对象键"}；多图流程在登记中用 reference_node_ids 填实际图号对应的 LoadImage 节点编号'},
        'model_overrides': {'type': 'object',
                            'description': '按节点类型覆盖模型文件名，例如 {"UNETLoader":{"unet_name":"..."},"CLIPLoader":{"clip_name":"..."},"VAELoader":{"vae_name":"..."}}；用于同一画布在不同机器上替换模型'},
        'slots': {'type': 'object', 'additionalProperties': {'type': 'string'},
                  'description': '提示词槽位，如 {"Picture 1": "素材编号", "Audio 1": "素材编号"}'},
        'segments': {'type': 'array', 'items': {'type': 'object'},
                     'description': 'create_segments 用；每项可传 scene_id、duration、shot_coverage、continuity、workflow_profile_id、intro、storyboard、dialogue、refs、position'},
        'prompts': {'type': 'array', 'items': {'type': 'object'},
                    'description': 'create_prompts 用；每项可传 pid、intro、prompt、refs、slots'},
        'no': {'type': 'integer', 'description': '集、场或分镜段编号；省略时自动取当前最大值加一'},
        'duration': {'type': ['integer', 'string'],
                     'description': '分镜段时长，1～10 整数秒；集时长可写字符串'},
        'intro': {'type': 'string', 'description': '简介、画面概述或素材用途'},
        'storyboard': {'type': 'string'},
        'dialogue': {'type': 'string', 'description': '台词，逐句对应本集剧本，由转分镜审核核对'},
        'prompt': {'type': 'string',
                   'description': '提示词正文；新建提示词时留空，正文只能由 upload_document 上传的 .md/.txt 提供'},
        'draft': {'type': 'string', 'description': '文档正文；新建四阶段文档时留空，正文只能由 upload_document 上传'},
        'operation': {'type': 'string',
                      'enum': ['replace_line', 'replace_text', 'insert_lines', 'delete_lines'],
                      'description': '已停用：四阶段正文只接受整篇上传，规则编辑由管理员工具维护'},
        'line_no': {'type': 'integer', 'minimum': 1,
                    'description': '行级编辑目标行，从 1 开始；replace_text 可省略（全文定位）'},
        'line': {'type': 'integer', 'minimum': 1,
                 'description': 'line_no 的兼容写法，等价于 line_no'},
        'expected_line': {'type': 'string',
                          'description': '行级编辑防错位：目标行当前应等于此内容，不一致报 LINE_MISMATCH'},
        'old_text': {'type': 'string', 'description': 'replace_text：行内被替换的原文片段'},
        'new_text': {'type': 'string', 'description': 'replace_text：替换后的文字'},
        'lines': {'type': 'array', 'items': {'type': 'string'},
                  'description': 'insert_lines/delete_lines 用：要插入或删除的多行文本'},
        'anchor_line': {'type': 'integer', 'minimum': 1,
                        'description': 'insert_lines 的锚点行'},
        'expected_anchor': {'type': 'string',
                            'description': 'insert_lines 防错位：锚点行当前应等于此内容'},
        'changed_lines': {'type': 'array', 'items': {'type': 'integer'},
                          'description': '行级编辑返回：本次发生变化的行号'},
        'files': {'type': 'array', 'items': {'type': 'object'},
                  'description': '技能条目的附属文件；每项 name + content'},
        'format': {'type': 'string', 'description': '项目画幅，如 横屏、竖屏'},
        'location': {'type': 'string'},
        'time': {'type': 'string'},
        'ordered_ids': {'type': 'array', 'items': {'type': 'string'},
                        'description': 'reorder_segments 用：本集全部分镜段编号的新顺序'},
        'creation_task_id': {'type': 'string'},
        'script_target': {'type': 'integer', 'minimum': 1,
                         'description': '多集连写：剧本写到第几集；只说集数没说范围时先问清再调'},
        'downstream_target': {'type': 'integer', 'minimum': 0,
                             'description': '多集连写：下游（导演及以后）做到第几集，不传或 0 表示只写剧本'},
        'run_id': {'type': 'string', 'description': '运行主控台：被叫停轮次的编号；派工任务动作可不填：只给任务短编号时平台反查所属轮次'},
        'task_id': {'type': 'string',
                    'description': '派工任务编号；支持任务六位短编号。交稿和预检只需任务短编号与正文，所属轮次、调度会话、原作者和当前版本由平台解析；省略时按当前对话与身份唯一匹配自动关联'},
        'agent': {'type': 'string', 'description': '实际提交人（宿主会话标识）。创作可由原作者、主 Agent、当前调度者或本轮登记的其他责任人提交；独立审核只由本任务审核员交结论，作者和调度者不能代审'},
        'reassign_to': {'type': 'string', 'description': '仅限未收的创作、返修或放行任务。调度者用 claim_director_task 指定接手会话，传 reason 与最新 sequence 作为 expected_sequence。审核未开工先核对监督、领取、投递，不用此参数改派审核员'},
        'expected_sequence': {'type': 'integer', 'minimum': 0},
        'dispatch_binding': {'type': 'object', 'additionalProperties': True, 'description': '接手后预检与正式交稿原样携带最新领取结果中的派工绑定'},
        'author_session_id': {'type': 'string', 'description': '实际提交人身份；可与 agent 二选一，平台按本轮登记身份记录实际提交人'},
        'dispatcher': {'type': 'string', 'description': '当前调度者身份；接管后旧调度者不能继续推进'},
        'takeover_generation': {'type': 'integer', 'minimum': 0,
                                'description': '接管代次；与轮次记录不一致时拒绝提交'},
        'precheck_token': {'type': 'string',
                           'description': 'check_director_task 返回的预检令牌；正式提交时资料已变化会返回新差异'},
        'candidate_code': {'type': 'string',
                           'description': 'confirm_delivery_candidate 要确认的候选短码；须来自当前候选集'},
        'candidate_set_version': {'type': 'string',
                                  'description': '候选集版本；与当前不一致时须重新查询候选后再确认'},
        'acknowledge_unavailable': {'type': 'boolean',
                                    'description': '确认时暂不能读取候选正文：平台只记录作者已知情，不据此取正文或判定通过'},
        'pending_id': {'type': 'string', 'description': 'confirm_director_reassign：待目标本人确认的改派编号'},
        'supervisor_id': {'type': 'string', 'description': '当前轮次监督会话；claim/watch 用于登记与核对监督'},
        'supervisor_generation': {'type': 'integer', 'minimum': 0,
                                  'description': '监督代次；旧监督或被取代的监督不能继续领取'},
        'state': {'type': 'string', 'enum': ['watching', 'established', 'exited'],
                  'description': 'watch_director_run：监督登记状态；退出只记录，不自动改变轮次状态'},
        'exit_reason': {'type': 'string',
                        'description': 'watch 退出原因：normal/owner_released/host_restart/'
                                       'user_stop/dispatch_failed/manual_stop；只报宿主侧事实，'
                                       'manual_stop 不等于整轮叫停'},
        'last_confirmed_sequence': {'type': 'integer', 'minimum': 0,
                                    'description': 'watch 退出时宿主最后确认到的轮次序号，用于说明退出位置'},
        'host_sender': {'type': 'string',
                        'description': '宿主侧发送者/唤醒根，只用于归属与诊断，不授予平台轮次权限'},
        'notice_ids': {'type': 'array', 'items': {'type': 'string'},
                       'description': 'ack_notices：要确认消费的通知编号；不传时按游标或全部当前待领确认'},
        'cursor': {'type': 'string', 'description': 'ack_notices：确认到该游标为止的通知'},
        'after_sequence': {'type': 'integer', 'minimum': 0,
                           'description': 'watch 查询时只取该序号之后的通知'},
        'since': {'type': 'string', 'description': '恢复通知游标；缺少或已失效时先返回当前快照'},
        'target_resolution': {'type': 'object', 'additionalProperties': True,
                              'description': '宿主对改派目标的核实结果：agent_id、display_name、verified；只有 verified=true 且 agent_id 等于真实接手会话才视为核实'},
        'reassign_display_name': {'type': 'string', 'description': '接手目标的展示名，仅作显示与待确认标签，不授予权限'},
        'confirm_required': {'type': 'boolean', 'description': '仅提供显示名时必须为 true。仅登记待确认，须由目标会话本人确认后才切换，不是由调度者自己接手'},
        'expected_writer_generation': {'type': 'integer', 'minimum': 0,
                                       'description': '改派时核对当前作者代次，避免基于旧作者信息改派'},
        'content_ref': {'type': 'string', 'description': '正文在插件本地的文件位置或引用；平台不存正文，只存引用'},
        'content_length': {'type': 'integer', 'minimum': 0, 'description': '本次正文长度，用于日志与候选展示'},
        'delivery_id': {'type': 'string', 'description': '插件为一次交付生成的编号；同一交付的预检、暂存、提交与重送共用'},
        'stop_after_release': {'type': 'boolean',
                               'description': '放行即停：只恢复当前节点，不自动连带启动下游；仅明确恢复全流程才解除'},
        'episode_no': {'type': 'integer', 'minimum': 1,
                      'description': '运行主控台：按集号指定集（与 episode_id 二选一）'},
        'adopted_revision': {'type': 'integer', 'minimum': 1,
                            'description': '运行主控台：重跑时指定采用旧版修订；不传用最新'},
        'downstream': {'type': 'string', 'enum': ['wait_new', 'keep_old'],
                      'description': '运行主控台：重跑时下游怎么办，二选一必填；等新版暂停下游，继续旧版钉死旧修订'},
        'preview_only': {'type': 'boolean',
                        'description': '运行主控台：只预览影响不执行，叫停与重跑通用'},
        'line': {'type': 'string', 'enum': ['rule', 'suggestion'],
                 'description': '阶段审核线：rule 规则线（默认），suggestion 建议线；建议线不含写提示词'},
        'used_skills': {'type': 'array', 'items': {'type': 'object'},
                        'description': '文档或提示词采用的 Skill 清单；每项 skill_id、group_iteration、revision、range、purpose，随保存写入'},
        'used_documents': {'type': 'array', 'items': {'anyOf': [
            {'type': 'string'}, {'type': 'integer'}, {'type': 'object'}]},
                           'description': '参考资料声明，可传同项目资料编号、清单序号，或对象 id、note。资产采用指定状态时，同一对象传 state_ids'},
        'adopted_source': {'type': 'object',
                           'description': '采用出处声明：MCP 建稿/传稿时写明用了哪份原文（document_id）、修订（revision）与行段（start/end）；平台核对原文归属、修订与行数，存入稿件供连写自动续集'},
        'stage': {'type': 'string', 'enum': ['写剧本', '导演设计', '物理世界整理', '转分镜', '素材规划', '生图备图', '图片审核', '写提示词',
                                              'script', 'director', 'world', 'storyboard', 'image_plan', 'image_prepare', 'image_review', 'video_prompt']},
        'conversation': {'type': 'string'},
        'ranges': {'type': 'array', 'items': {'type': 'object'},
                   'description': '原文来源范围；每项 start、end，均为 1 基闭区间'},
        'purpose': {'type': 'string', 'enum': ['main', 'context']},
        'body': {'type': 'string', 'description': '原文正文；apply_source_document 用'},
        'mode': {'type': 'string', 'enum': ['append', 'insert', 'replace']},
        'at_line': {'type': 'integer', 'minimum': 1},
        'review_stages': {'type': 'array', 'items': {'type': 'string'},
                          'description': '最后检查规则适用的环节，可多选：写剧本、导演设计、物理世界整理、转分镜、生图、写提示词。'
                                         '写剧本、导演设计、转分镜、写提示词由四阶段审核执行；物理世界整理和生图的最后检查由工作流对应审核步骤执行。'
                                         '最后检查没有独立 type，写入时仍须同时提交 tasks=["最后检查"]，页面把最后检查显示为类型不改变存储口径'},
        'scope_mode': {'type': 'string', 'enum': ['general', 'categories'],
                       'description': '规则适用模式；旧 scope 项目范围写入会提示升级'},
        'categories': {'type': 'array', 'items': {'type': 'string'},
                       'description': '规则适用的题材分类，按项目风格与题材去重'},
        'allow_legacy_upstream': {'type': 'boolean',
                                  'description': '转分镜旧项目可显式沿用既有制作稿'},
        'time_basis': {'type': 'string', 'enum': ['estimate', 'timeline']},
        'tracks': {'type': 'array', 'items': {'type': 'object'}},
        'clip_ids': {'type': 'array', 'items': {'type': 'string'}},
        'clip': {'type': 'object',
                 'description': '本集声音设计中的时间轴片段。后配心声用旁白，后配对白用后配对白，填 speaker、dialogue、performance、voice_ref、start_ms、end_ms、anchor、end_anchor；已有同范围片段用更新。配乐、环境底声和后配音效填对应类别'},
        'clip_id': {'type': 'string', 'description': '声音片段编号；更新或删除时使用'},
        'track_id': {'type': 'string', 'description': '声音片段所属音轨；省略时按类别自动建轨'},
        'category': {'type': 'string',
                     'description': '声音类别：配乐、环境底声、后配对白、旁白、后配音效、画内同步事件声'},
        'source': {'type': 'string', 'description': '声音来源，如 generated、video_original'},
        'story_function': {'type': 'string', 'description': '声音服务哪一处剧情'},
        'start_ms': {'type': 'number', 'description': '片段开始毫秒；与 end_ms 或 duration/duration_ms 配套'},
        'end_ms': {'type': 'number', 'description': '片段结束毫秒'},
        'start': {'type': 'number', 'description': '片段开始秒数，start_ms 的别名'},
        'end': {'type': 'number', 'description': '片段结束秒数，end_ms 的别名'},
        'duration_ms': {'type': 'number', 'description': '片段时长毫秒；未给 end_ms 时按 start_ms + duration_ms 计算'},
        'anchor': {'type': 'object', 'description': '开始锚点，如 {"segment_id":"...","offset_ms":0}'},
        'end_anchor': {'type': 'object', 'description': '结束锚点，如 {"segment_id":"...","offset_ms":1200}'},
        'target_duration_ms': {'type': 'number', 'description': '生成目标时长毫秒'},
        'loop': {'type': 'boolean', 'description': '是否允许循环'},
        'trim': {'type': 'string', 'description': '裁切要求'},
        'fade_in_ms': {'type': 'number'}, 'fade_out_ms': {'type': 'number'},
        'volume': {'type': 'number'}, 'speaker': {'type': 'string'},
        'performance': {'type': 'string'}, 'voice_ref': {'type': 'string'},
        'video_asset_id': {'type': 'string'},
        'to_index': {'type': 'integer', 'minimum': 1,
                     'description': 'move_segment 的目标位置，从 1 开始'},
        'refs': {'type': 'array', 'items': {'type': 'string'},
                 'description': '素材编号数组；分镜段是段级引用，提示词是提示词引用'},
        'ref_images': {'type': 'array', 'items': {'type': 'string'}},
        'tags': {'type': 'array', 'items': {'type': 'string'}},
        'appearance': {'type': 'string'},
        'costume': {'type': 'string'},
        'voice_id': {'type': 'string'},
        'kind': {'type': 'string'},
        'linked_avatar_id': {'type': 'string'},
        'slot': {'type': 'string', 'description': '素材槽位，如 Picture 1 / Audio 1，也可写 ref_image_1 / ref_audio_1'},
        'need': {'type': 'string', 'description': '缺什么素材'},
        'desc': {'type': 'string', 'description': '素材本身的文字说明'},
        'name': {'type': 'string', 'description': '素材名称，不传时用 need'},
        'cat1': {'type': 'string', 'description': '素材一级分类。声音需求中，可复用的声线参考填角色声音，作为独立音频文件使用的配音素材填配音；逐句后配时间安排在本集声音设计登记'},
        'owner': {'type': 'string', 'description': '所属角色名；场景不填'},
        'gen_prompt': {'type': 'string', 'description': '生成素材的提示词；图片类必填，声音选填'},
        'image_no': {'type': ['string', 'null'], 'maxLength': 20,
                     'description': '素材编号；每条素材需求必填（含声音类），格式任意；同一分镜段内唯一，不同段可重复；页面手动创建可不传、自动生成默认编号'},
        'depends_on': {'type': 'array', 'items': {
                           'type': 'object',
                           'properties': {'image_no': {'type': 'string', 'maxLength': 20},
                                          'relation': {'type': 'string',
                                                       'description': '依赖关系短说明，如 母版重绘/同机位变体/反向机位；选填'}},
                           'required': ['image_no']},
                       'description': '本图生成依赖的图片编号列表；指向项目内已有或同批提交的图片编号；指向不存在的编号或声音素材编号会被拒绝；声音素材本身不设依赖；选填'},
        'main_image': {'type': ['string', 'null'], 'maxLength': 20,
                       'description': '主参考编号，只认一张；生成这条图片素材时主要对齐的参考；不能是本图编号或声音素材编号；图生图和参考生图必填，文生图可空'},
        'gen_mode': {'type': 'string',
                     'enum': ['text_to_image', 'image_to_image', 'reference_to_image'],
                     'description': '生图形式：文生图/图生图/参考生图；创建图片类需求时必须选择，仅历史存量可空'},
        'negative_prompt': {'type': 'string',
                            'description': '图片素材的负面提示词；文生图、图生图、参考生图三种形式都要填写，先写项目画面风格的风格负面，再接本图排除项'},
        'source_prompt': {'type': 'string',
                          'description': '基准提示词：写提示词阶段形成的原始画面提示词，供生图提示词对齐画面类型、风格和内容'},
        'request_ids': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 100,
                        'description': 'submit_image_generations 指定素材需求编号；支持平台六位短编号，历史长编号继续有效；省略时按项目或集提交全部符合条件的需求'},
        'rerun': {'type': 'boolean',
                  'description': '已有候选图片时是否重跑；regenerate_image 默认重跑'},
        'missing_gen_mode': {'type': 'boolean',
                             'description': '查询素材需求时只返回缺少生图形式的记录'},
        'missing_reference': {'type': 'boolean',
                              'description': '查询素材需求时只返回图生图/参考生图但缺主参考的记录'},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100},
        'requests': {'type': 'array', 'items': {'type': 'object'},
                     'description': 'create_asset_request 批量建需求用；每项为单条需求的字段（slot、type、cat1、need、desc、gen_prompt、gen_mode、image_workflow_id、main_image、negative_prompt、image_no、depends_on、segment_id、segment_ids 等），同批内依赖可前向引用。'
                                    '生图备图交稿时每项还要带「图号绑定表」「路线记录」「生成前检查表」，'
                                    '三项表缺一即预检或登记不通过'},
        'submission': {'type': 'string', 'enum': ['image_prepare'],
                       'description': 'create_asset_request 传 image_prepare 表示走生图备图正式登记：'
                                      '按集只读复检后建需求并签发回执，返回 requests 与 receipt；'
                                      '不传时按普通素材需求登记处理'},
        'submit_request_no': {'type': 'string',
                              'description': '生图备图正式登记的去重请求号；重试同一批时沿用同一个值，'
                                             '已登记过的图号按原需求返回 resumed，不重复新建'},
        'waiting': {'type': 'array', 'items': {'type': 'object'},
                    'description': 'precheck_image_requests / 生图备图登记用等待事项；每项传 segment_id 和 reason，'
                                   '可带 shot、frame；同一镜帧只能出现在 requests、waiting、reused 之一'},
        'reused': {'type': 'array', 'items': {'type': 'object'},
                   'description': 'precheck_image_requests / 生图备图登记用复用事项；每项传 kind（关键帧或空景底图）、'
                                  'segment_id、shot、frame、asset_id、version、reason'},
        'issue_items': {'type': 'array', 'items': {'type': 'object'}, 'maxItems': 100,
                        'description': 'issue_batch_submit 用；每项传 issue_id（或 id）和可选 note，'
                                       '一次最多 100 条，逐条返回结果，已关闭或已合并的跳过'},
        'feedback_id': {'type': 'string',
                        'description': '用户反馈问题编号（FB-000001）或内部编号，feedback_query/update 用；也可用 issue_id、code 或 id'},
        'user_report': {'type': 'string',
                        'description': 'feedback_create 必填：用户原话，逐字保留，不改写成结论'},
        'agent_findings': {'type': 'array', 'items': {'type': 'object'},
                           'description': '核查结论数组，每项含 finding 和 evidence（证据位置）'},
        'snapshots': {'type': 'array', 'items': {'type': 'object'},
                      'description': '版本快照数组，每项含 type、id、title、version、revision，取不到版本写 null 并在 note 说明原因'},
        'affected_segments': {'type': 'array', 'items': {'type': 'string'}},
        'next_actions': {'type': 'array', 'items': {'type': 'string'}},
        'progress': {'type': 'string', 'description': '解决进度文字，如“未开始”“已定位原因”'},
        'unresolved': {'type': 'array', 'items': {'type': 'string'},
                       'description': '未解决项；解决后移到 resolved，不覆盖原描述'},
        'resolved': {'type': 'array', 'items': {'type': 'string'}, 'description': '已解决项'},
        'solution': {'type': 'string', 'description': '解决方案，未定稿时留空'},
        'resolution': {'type': 'string', 'description': '处理结论'},
        'priority': {'type': 'string'},
        'segment_ids': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 100,
                        'description': 'delete_segments 批量删除用；submit_prompt_reviews / submit_generations 未传 prompt_ids 时按这些段当前选中的提示词批量提交'},
        'prompt_ids': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 100,
                       'description': '批量删除提示词/视频，或 submit_prompt_reviews / submit_generations 批量审核、生成用'},
        'save': {'type': 'boolean'},
        'force': {'type': 'boolean'},
        'wait': {'type': 'boolean',
                 'description': '单条提交或四阶段写入触发的审核是否等待结论，默认 true；批量 submit_prompt_reviews / submit_generations 默认 false，传 true 时按 wait_seconds 总预算依次等待'},
        'wait_seconds': {'type': 'integer', 'minimum': 1, 'maximum': 1800,
                         'description': '等待审核结论的最长秒数，默认 900，上限 1800；批量调用或四阶段写入等待共用该预算'},
        'allow_error': {'type': 'boolean',
                        'description': '仅在上一次审核为 error（接口报错、未产出结论、未消耗次数）时使用：submit_generation 传 true 可跳过该错误直接生成；不传则返回 error，可重新提交审核。不会把真正的审核失败当成通过。'},
        'mode': {'type': 'string', 'enum': ['IDLE', 'LIVE', 'DRAMA', 'MAINTENANCE']},
        'model': {'type': 'string'},
        'stages': {'type': 'array', 'items': {'type': 'object'}},
        'shared_params': {'type': 'object'},
        'notes': {'type': 'string'},
        'v': {'type': 'integer'},
        'reason': {'type': 'string'},
        'paused': {'type': 'boolean'},
        'type': {'type': 'string'},
        'title': {'type': 'string'},
        'body': {'type': 'string'},
        'source_refs': {'type': 'array', 'items': {'type': 'string'}},
        'target': {'type': 'string'},
        'cookie': {'type': 'string'},
        'count': {'type': 'integer', 'minimum': 0},
        'start': {'type': 'integer', 'minimum': 1},
        'order': {'type': 'string'},
        'list_only': {'type': 'boolean'},
        'version': {'type': 'integer'},
        'expected_version': {'type': 'integer'},
        'revision': {'type': 'integer'},
        'expected_revision': {'type': 'integer'},
        'credential': {'type': 'string',
                       'description': '开工凭证；上传四阶段正文和提交阶段审核时放在请求顶层，读取资料不需要'},
        'rules_token': {'type': 'string'},
        'rule_token': {'type': 'string'},
        'rule_tokens': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 30,
                        'description': '已停用；旧字段保留但不校验，改由 credential 校验阶段授权'},
        'idempotency_key': {'type': 'string'},
        'dry_run': {'type': 'boolean',
                    'description': '只检查不落库。upload_document 用它只核对文件、版本、分镜稿段落清单和正式稿结构；'
                                   'submit_stage_review 用它只检查送审阶段、稿件、采用版本和范围，'
                                   '不登记审核交接、不签发回执、不占审核次数、不推进流程；'
                                   '即使已有回执也按本次输入重新检查，返回里 state 区分检查通过/已收稿/已放行/已写入项目。'
                                   '正式提交仍走同一解析和校验路径。'},
        'check_only': {'type': 'boolean', 'description': '同 dry_run：交稿前只检查格式和完整性，不保存交付、不推进流程；'
                                                         '只检查也要交本次完整正文，已收稿不能凭旧回执通过'},
        'change_reason': {'type': 'string',
                          'description': '正式稿整篇替换时说明修改范围。删改原稿单元或大幅缩短又没说明时，'
                                         '上传先返回 DELIVERY_DIFF_CONFIRM 和差异清单，不直接写入'},
        'confirm_replace': {'type': 'boolean',
                            'description': '确认已核对整篇替换的删改差异，允许按本次正文写入；缺必交结构仍会退回'},
        'final': {'type': 'boolean',
                  'description': '声明本次上传的是正式稿：启用必交章节、场段/单元编号和关联资料完整性检查'},
        'operator': {'type': 'string', 'description': '本次修改的操作者，随正式稿修订记录留痕'},
        'stop': {'type': 'boolean',
                'description': '多集连写：true 停掉当前连写计划，已完成的集不受影响'},
        'review': {'type': 'boolean',
                   'description': '本次写入是否提交阶段审核；所有写入省略时默认只保存、不提交，需要审核时传 true（或不传 review 改用 submit_stage_review 显式提交本阶段审核）；false 只保存不审核'},
        'operation': {'type': 'string', 'enum': [
            'replace_line', 'replace_text', 'insert_lines', 'delete_lines',
            'append_lines', 'replace_all']},
        'line_no': {'type': 'integer'},
        'line_count': {'type': 'integer'},
        'expected_line': {'type': 'string'},
        'expected_anchor': {'type': 'string'},
        'expected_lines': {'type': 'array', 'items': {'type': 'string'}},
        'anchor_line': {'type': ['integer', 'null']},
        'position': {
            'description': '文档行插入用 before/after；create_segment 插入位置用对象 {after|before|index}',
            'oneOf': [
                {'type': 'string', 'enum': ['before', 'after']},
                {'type': 'object', 'additionalProperties': False,
                 'properties': {'after': {'type': 'string'},
                                'before': {'type': 'string'},
                                'index': {'type': 'integer', 'minimum': 1}}},
            ]},
        'lines': {'type': 'array', 'items': {'type': 'string'}},
        'old_text': {'type': 'string'},
        'new_text': {'type': 'string'},
        'occurrence': {'type': 'integer'},
        'content': {'type': 'string'},
        'text': {'type': 'string',
                 'description': 'replace_line 的兼容写法，等价于 content'},
        'file_path': {'type': 'string',
                      'description': '本机 .md 或 .txt 文件路径，仅 upload_document 使用；只读、最大 1MB / 200000 字'},
        'confirm_full_replace': {'type': 'boolean'},
        'payload': {'type': 'object'},
    },
}

SUGGESTION_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['action'],
    'properties': {
        'action': {'type': 'string',
                   'enum': ['query', 'respond', 'batch_respond', 'confirm']},
        'code': {'type': 'string',
                 'description': '建议编号 SUG-000001；query 传编号时返回详情与事件'},
        'responses': {'type': 'array', 'items': {'type': 'object'}, 'maxItems': 100,
                      'description': 'batch_respond 用；每项传 code、decision（adopt/reject）、'
                                     'note，可带 change_note；拒绝必须写 note；一次最多 100 条，'
                                     '编号不得重复，逐条返回结果，已结束的建议跳过'},
        'project_id': {'type': 'string'},
        'episode_id': {'type': 'string'},
        'stage': {'type': 'string', 'enum': ['写剧本', '导演设计', '转分镜'],
                  'description': '建议线只覆盖前三个阶段，写提示词不建建议'},
        'status': {'type': ['string', 'array'], 'items': {'type': 'string'},
                   'description': '待响应、已采纳待修改、已修改待比较、已确认、保留原案、'
                                  '已响应不采纳、目标已变更'},
        'severity': {'type': 'string', 'enum': ['P0', 'P1', 'P2']},
        'target_type': {'type': 'string', 'enum': ['document', 'prompt']},
        'target_id': {'type': 'string'},
        'round': {'type': 'integer', 'minimum': 1},
        'decision': {'type': 'string', 'enum': ['adopt', 'reject'],
                     'description': 'respond 用：采纳或不采纳；不采纳必须写 note'},
        'note': {'type': 'string', 'description': '响应理由或确认说明'},
        'change_note': {'type': 'string', 'description': '采纳后的改动说明'},
        'result': {'type': 'string', 'enum': ['confirmed', 'rejected'],
                   'description': 'confirm 用：确认通过或退回修改'},
        'operator': {'type': 'string', 'description': '操作者标记，用于事件追溯'},
    },
}

ADMIN_SCHEMA = {
    'type': 'object',
    'additionalProperties': True,
    'required': ['action', 'password'],
    'properties': {
        'action': {'type': 'string',
                   'enum': ['list', 'detail', 'create', 'edit', 'delete', 'restore',
                            'bind', 'unbind', 'skill_upload', 'restore_scheduler',
                            'acceptance_start', 'acceptance_finish', 'acceptance_list', 'acceptance_detail'],
                   'description': 'list 查看条目（含停用）；detail 读条目全文（含停用）；'
                                  'create/edit/delete/restore/bind/unbind 维护规则条目，skill_upload 维护技能及附属文件；'
                                  'acceptance_start 登记研发验收（推进人、验收人、范围），acceptance_finish 收尾并显式给通过/未通过/无法验证，'
                                  'acceptance_list/acceptance_detail 查看验收记录；验收记录与生产审核回执分开保存'},
        'dispatcher': {'type': 'string', 'description': 'restore_scheduler 为指定会话登记恢复授权，须提供项目、轮次、新调度会话与原因；目标本人用 takeover 和返回的 handover_id 确认后才接管'},
        'run_id': {'type': 'string'},
        'reason': {'type': 'string'},
        'password': {'type': 'string', 'description': '管理员口令；不对时拒绝执行'},
        'kind': {'type': 'string', 'description': 'list 过滤：rule 或 reference'},
        'project_id': {'type': 'string', 'description': 'list 过滤或 bind/unbind 的项目编号'},
        'knowledge_id': {'type': 'string',
                         'description': 'detail/edit/delete/restore/bind/unbind 的条目编号'},
        'title': {'type': 'string'},
        'body': {'type': 'string'},
        'type': {'type': 'string'},
        'tasks': {'type': 'array', 'items': {'type': 'string'}},
        'timing': {'type': 'string'},
        'line': {'type': 'string'},
        'stage_scope': {'type': 'array', 'items': {'type': 'string'}},
        'review_stages': {'type': 'array', 'items': {'type': 'string'}},
        'skill_status': {'type': 'string'},
        'enabled': {'type': 'boolean'},
        'version': {'type': 'integer'},
        'revision': {'type': 'integer'},
    },
}

IMAGE_QUERY_HINT = ('生图工作流清单：action=list、resource=image_workflow，按已确认的生图路线、生成形式'
                    '及参考图张数选择启用且未停用的模板。'
                    '读原需求的工作流编号用 action=image_requests 或 detail/asset_request。'
                    '图片需求回读与汇总：action=image_requests 在原有 items 外同时返回 summary'
                    '（按集只读汇总规划占位、正式需求、复用与等待及 unmatched）以及 plan_items、'
                    'waiting_items、unmatched、counts；正式需求 items 与规划占位 summary 分开统计，'
                    '不能相加。传 verify=true 时把本次过滤命中的需求按集回读核对，返回 verified'
                    '（ok、checked、mismatches）与 read_back（count、missing、missing_detail）；'
                    '回读只核对当前修订，不写库。正式登记后按回执里的需求编号用 verify=true 回读确认。')
IMAGE_HANDOFF_HINT = ('先查 query_drama 的 list/image_workflow，按本图路线、生成形式和参考张数选择启用且未停用'
                      '的工作流，将 image_workflow_id 随需求登记；没有适用模板就说明缺项，不回退旧 Flux。'
                      '已登记且待响应的旧需求，只有原路线能唯一对应模板时，才用 update_asset_request '
                      '传当前 version 和工作流编号原位补齐，保留提示词和参考图；补编号不等于提交生图。'
                      '生图备图交稿：先调用 action=precheck_image_requests（episode_id 必填，'
                      '可带 run_id/task_id 绑定本集进行中的备图轮次作为冻结上下文）取空白模板与'
                      '逐项检查清单；按模板交 requests（逐图带「图号绑定表」「路线记录」'
                      '「生成前检查表」）再预检一次，返回全部问题（valid、errors、preview），'
                      '预检不写入、不签发回执、不发起推理；修正后用 create_asset_request 且 '
                      'submission=image_prepare 正式登记，可带 submit_request_no 便于重试去重，'
                      '返回 requests 与 receipt（registered、resumed、reused、waiting、'
                      'new_generation_tasks=0）；取得回执后按需求编号用 query_drama '
                      'action=image_requests verify=true 回读核对。已有插件备图任务且图位重叠时返回 '
                      'ENTRY_CONFLICT，按提示走原任务续作（RESUME_TASK）或正式移交（TAKEOVER），'
                      '不要另起普通登记；同图位已有同内容需求时登记返回 resumed，内容不同须按原需求'
                      '显式修订。submit_image_requests 提交前必须逐条给 request_id（支持六位短编号），'
                      '缺号或无法解析整单拒绝（IMAGE_REQUEST_REQUIRED/IMAGE_REQUEST_NOT_FOUND），'
                      '不会创建任何推理任务。')

TOOLS = [
    {'name': 'skill',
     'description': '读取规则库里的 skill 类型条目。建议流程：先用 action=list 按阶段筛选，只看 name、description、适用阶段与关键词；选中后再用 action=detail 读全文，并把 skill_id、revision、group_iteration 记入文档或提示词的 used_skills。action 不传时：不带 skill_id 返回技能清单（默认只含 enabled），带 skill_id 返回主体、子技能和历史版本；读取技能不签发凭证，开工时已给出技能清单。action=list 可按阶段、题材分类、关键词过滤；detail 读详情；versions 列出条目修订与组合迭代快照。',
     'inputSchema': SKILL_SCHEMA, 'annotations': {'readOnlyHint': True}},
    {'name': 'query_drama',
     'description': IMAGE_QUERY_HINT + '查询短剧项目、集、文档、分镜、提示词、素材需求、角色、素材、知识库、参考库、生成队列和剪辑映射；支持文档、提示词和知识条目的历史版本。分镜列表可用 episode_id 读一集，或只用 project_id 跨该项目全部集读取；提示词列表可用 segment_id、episode_id 或 project_id 过滤；摘要会带上项目、集和分镜段归属。文档列表可用 scope（episode 集内 / project 项目全局 / all）按归属过滤，文档摘要和详情带 scope 与 scope_label；停用的文档不出现在列表，按编号详情仍可读并带启用状态；停用的规则不出现在列表，按编号详情也不可读，维护请用管理员工具。提示词摘要和详情带 review（最后检查状态、次数、原因、审核记录编号）；resource=prompt_review 按 prompt_id 列出审核历史，或按 review_id/id 读取单条；批量提交后按 review_id 读单条状态，谁失败先修谁，不必等整批，同一轮意见先查全量再统一处理；resource=stage_review 读单条时直接返回本轮问题、建议、未确认建议清单与统计，不需要再查建议库。`resource=asset_request` 可查已有素材需求，按项目、分镜段和 status（pending/applied/resolved/ignored/deleted）过滤，详情返回占位或已关联素材。action=prepare 是开工：传 project_id、stage 和 purpose（新增写多集剧本传 purpose=create，只改某一集传 purpose=edit 或缺省，编辑用途还要传 episode_id），一次返回阶段凭证、本阶段必读规则全文与阅读口径（必读规则必须全文读完）、适用技能清单、本集与项目全局文档清单（带序号、版本号、修订号和本阶段目标标记）、可参考清单（只含本项目里真正读过的技能和文档，带序号、已读行数和是否读完）、新增用途可补写的集、其他集同阶段文档编号、本集结构摘要和标准工作流步骤（每一步的工具、动作和参数）；读技能和文档都不需要凭证，读过的资料会自动进入可参考清单，上传四阶段正文和提交阶段审核时带返回的 credential；新增用途的凭证覆盖本项目还没有导演设计稿的集，可以逐集建稿、上传和提审。resource=workflow_status 按 project_id 返回原文、剧本、导演设计、分镜、提示词、素材和审核状态及 next_actions；resource=required_credentials 已停用，改用 action=prepare。action=grep 可按关键词和多个条件按行搜索正文；返回命中行号和原文。模型与生成：action=models 读取平台保存的可核实模型清单（名称、思考等级、是否支持关闭或自动、可用性与能力是否已知），无法确认完整性时说明范围，run_id 可读取该轮保存的清单；action=run_settings 按 run_id 读取任务发起设置、实际设置、用户授权来源与范围。图片：action=image_requests 按 episode_id 查看图片需求的状态、实际引用、缺项、复用来源、可选原因与历史入口；action=image_dependencies 查看引用层级、循环引用与受阻图位；action=repair_opinions 按项目、集、意见编号、目标类型、关键帧、图片需求、图位、参考素材、规划条目和处理状态查返修意见；合并已存意见、关键帧/参考图备注和需求打回记录，同一条只计一次，附带意见编号、提交内容、用户看到版本、实际采用版本、当前目标是否变化及精确关联位置；不传状态时含刚提交的待处理意见，可按 opinion_id/opinion_code 或旧记录的 repair_id 回读单条；action=repair_impact 返回确定重做、需人工判断、可沿用及理由；action=repair_handoff 返回交回原作者的可执行信息；action=model_preview 按 asset_id 读取模型预览清单与受权文件地址。派工恢复：action=dispatch_binding 按任务短码或当前对话查询可恢复的派工任务，返回轮次、任务短码、原作者、领取记录、调度会话、接管代次、交付方式、恢复状态和下一步；省略任务且唯一匹配时自动关联，多项匹配时列出该作者可查看的任务短码，不返回无权限会话与资料。',
     'inputSchema': QUERY_SCHEMA, 'annotations': {'readOnlyHint': True}},
    {'name': 'write_drama',
     'description': IMAGE_HANDOFF_HINT + '知识中心用 kb_ 动作，先按项目查目录和知识中心使用 Skill。多集连写用 set_serial_plan 明确剧本和下游目标，只写剧本时下游填 0。叫停和重跑先预览影响。写入短剧项目、文档、分镜、提示词、角色、素材和素材需求；可保存文档和提示词版本。规则库条目的新建、修改、删除、恢复和绑定不在本工具，请用管理员工具。上传四阶段正文和提交阶段审核前须先开工（query_drama action=prepare）取得阶段凭证，放在请求顶层 credential；修改用途的凭证锁一集一阶段，新增用途的凭证覆盖本项目还没有导演设计稿的集（只限写剧本），12 小时有效，读取资料不需要凭证。上传正文前平台会核对阅读：本阶段全部创作前必读规则必须全文读完，项目必读文档至少读一部分，否则返回 READING_REQUIRED 并列出缺读清单。上传正文时 used_documents 填本次借鉴的资料，每项可以是开工返回可参考清单里的序号、资料编号，或 {"id": 序号或编号, "note": "这份资料借鉴了什么"}；资料编号也支持平台六位短编号，历史长编号继续有效；清单只列真正读过的技能和文档，同项目可以引用其他集的文档，跨项目不允许；显式空数组表示没有借鉴，省略时会被要求先声明。分镜段顺序用 order 表示，从 1 连续编号；no 是 order 的展示名，始终同步为同一数字，不再单独维护：create_segment 可用 position={after|before|index} 插到指定位置，插入后后方段的 order 和 no 一起顺延；reorder_segments 用 ordered_ids 全量重排，move_segment 用 to_index 单段移动，两者都返回 order_changed 和 no_changed；删除段后自动压缩 order 和 no。create_segment 不要传 no 作为定位手段，传 position；update_segment 不接受单独修改 no。create_segments / create_prompts 可一次提交 segments / prompts 数组批量新建，任一条失败整批回滚。批量最小形态：create_segments 顶层传 episode_id、segments；每项传 duration（整数秒，最高取开工返回的当前上限，默认 10 秒）、intro、storyboard、dialogue、refs、position；no 可省略，refs 是段级素材编号，参考槽位属于提示词。create_segments 只建结构，不校验凭证；上传正文时才校验。create_prompts 顶层传 segment_id 和 prompts；每项传 pid、intro、refs、slots，prompt 留空，正文随后用 upload_document 覆盖；slots 写 {"Picture 1": "素材编号"} 或 {"Audio 1": "素材编号"}，槽位素材自动补进 refs；建提示词空壳不校验凭证，上传正文时才校验。最小示例：create_segments={"action":"create_segments","episode_id":"<episode_id>","segments":[{"duration":5,"intro":"S01","storyboard":"正文","refs":[]}]}；create_prompts={"action":"create_prompts","segment_id":"<segment_id>","prompts":[{"pid":"A","slots":{"Picture 1":"<asset_id>"}}]}。delete_segment 不带 force 且仍有提示词或视频时返回 REFERENCED；带 force 会软删除该段全部提示词、解除素材需求和时间线关联，再软删除分镜段，生成的视频素材和对象存储文件不删除；删除分镜段和提示词不需要凭证。批量删除用 delete_segments（segment_ids）、delete_prompts（prompt_ids）和 delete_prompt_videos（prompt_ids），一次最多 100 条，force 统一作用于整批；逐条执行，返回 deleted、skipped、failed 和 count，单条失败不影响其他项；批量能力覆盖新建、删除、审核和生成；单条修改仍逐条调用。select_prompt 用 segment_id 加 prompt_id 或 pid 选择当前提示词，二者同时传时必须一致。问题库：issues_query 按项目、集、阶段、类型和等级过滤未关闭问题，返回编号、状态、位置和描述，修复前先用它核对要改什么；issue_submit 传 issue_id 和 note 声明已提交修改，只是主张不关闭，是否关闭由回归确认裁决；issue_batch_submit 用 issue_items 数组一次最多声明 100 条（每项 issue_id 和可选 note），逐条返回 updated、skipped、failed，已关闭或已合并的跳过；issue_merge_request 传 issue_id、into 和 reason 提出合并申请，状态不变，由回归确认在下一轮裁决，批准后原编号保留并指向被并入的问题；以上动作都不能直接关闭问题。用户反馈问题库与审核问题库分开：feedback_query 按 feedback_id（FB-000001 或内部编号）读一条，不传则按 project_id、episode_id、status、category、severity 列列表；feedback_create 登记一条用户反馈，title 和 user_report（用户原话，逐字保留）必填，可带 stage、category、severity、agent_findings（每项 finding 和 evidence）、snapshots（每项 type、id、title、version、revision，取不到写 null 并在 note 说明原因）、affected_segments、next_actions、progress、unresolved、resolved、solution、resolution；feedback_update 按 feedback_id 更新状态、处理结论、解决进度、未解决项、已解决项、解决方案和快照，编号不变，解决状态用 status，解决进度用 progress 文字。submit_generation / generate_prompt 传单条 prompt_id 即可，segment_id 可省略并由提示词归属自动定位；只传 segment_id 时使用该段当前选中提示词；默认等待审核结论（wait_seconds 默认 900 秒、上限 1800 秒），审核不通过直接返回问题项，超时或 wait=false 时返回 reviewing 和 review_id，用 query_drama 的 prompt_review 资源或提示词 review 字段查询结果。批量用 submit_generations（生成）或 submit_prompt_reviews（只审不生成）：顶层传 prompt_ids 数组（最多 100 条，建议优先用它），或传 segment_ids 数组按各段当前选中提示词提交；默认 wait=false，只提交到审核队列并立即返回 count、queued、reviewing、passed、failed、error、skipped 和 items 汇总；审核队列由多个线程并行处理不同提示词；传 wait=true 时按 wait_seconds 总预算依次等待，单条失败或已有视频只记入对应 items，不影响整批。批量提交不改变单条的两次审核额度、第三次跳过审核和同内容复用规则。审核通过自动入队；不通过返回原因，修改后重提；同一提示词累计审核两次，第三次不同内容直接生成；同一内容重复提交复用上次结果。审核接口报错记为 error、不消耗次数；同一内容再提交可重试，或传 allow_error=true 直接生成。submit_prompt_review 单独提交审核，只审不生成：传 prompt_id（或 segment_id + 提示词），语义和等待参数与 submit_generation 相同；已通过且内容未变则直接复用通过结果，审核通过只返回通过状态和第几轮，不进生成队列，不通过返回问题项。submit_generation 提交生成前会先核对审核状态，未审核过的内容自动先提交一次审核，审核通过才入队；单独审核通过且内容未变的提示词直接入队生成。返回里带 prompt_version，修改提示词时用最新 version。提素材需求用 create_asset_request。新建前先按项目查询已有素材和待响应的素材需求。声音按所属角色、用途、文本及镜头覆盖核对，已有素材就复用，已有需求就引用。逐句后配心声或旁白在本集声音设计建或更新旁白片段，后配对白登记后配对白片段，保留角色、逐字文本、演法、音色引用、起止和镜头锚点。已有片段原位更新，缺声线时才补提角色声音。现有配音素材可以复用，逐句时间安排不走素材需求列表。配乐、环境底声和后配音效也在本集声音设计登记，后配对白与旁白不提交该音频生成工作流。写剧本、导演设计、转分镜都可先登记需求，可传 segment_id 挂到分镜段，也可只传 project_id 建项目级需求；早期阶段 slot 可暂不填，到写提示词时再链接。写提示词时可传 segment_id + prompt_ids + slot 新建需求，占位素材会直接写入目标提示词槽位；也可用 link_asset_request 把未响应需求链接到 prompt_id 并指定 slot。slot 用 Picture 1～4 或 Audio 1～9，另需 type、cat1、need、desc；type 只能是人物参考、场景、道具、声音；cat1 随 type 固定：人物参考=角色定妆，道具=角色道具/剧情道具/场景道具，声音=角色声音/配音，场景不限定固定值（常用“场景”）；写错会返回 INVALID_ARGUMENT 并带 allowed_values；name 选填（默认 need），owner 按素材类型填角色名（人物参考、道具、角色声音及配音必须有；场景不填）；图片类创建时填 gen_prompt 和 gen_mode（text_to_image/image_to_image/reference_to_image）；图生图或参考生图填写 references，旧单参考流程可继续用 main_image，文生图留空。按所选工作流填写 negative_prompt；在提示词填图号不能代替挂图；声音可选。需求创建后会先生成一条无文件占位素材，等用户上传文件或关联已有素材；未响应时提示词引用的是占位素材，生成前会提示素材没有文件，不要编造参考图。待响应的已有需求可用 update_asset_request 原位改分类和说明，确认重复或已有素材覆盖时用 cancel_asset_request 取消。delete_asset_request 用于明确授权的硬删除；写提示词前可先按 project_id 和 status=pending 查询未响应需求。每条素材需求（含声音类）必须带 image_no（不超过 20 字符，格式任意；同一分镜段内唯一，不同段可重复）；图片类生成该图依赖其他图时填 depends_on=[{"image_no":"<编号>","relation":"<母版重绘/同机位变体/反向机位等短说明>"}]——依赖指向项目内不存在的编号、命中多个分段重复编号、指向声音素材或自依赖都会被拒绝，同一批提交（requests 数组）内的相互依赖允许前向引用；依赖链供后续自动生图按序生成；声音素材不设依赖。编号会随素材入库：需求响应后素材实体也带 image_no 和 depends_on。生图 references 的每项填实际素材 asset_id 或前一步 request_id，并写用途 purpose。实际图号按送入次序写在提示词里。正式帧填 shot、frame，并用 document_id 指定采用分镜；格图填 frame=1，shot 留空。先生成中间图时留空正式镜号和帧序，后续生成引用中间图的请求编号；提交正式帧时按制作交接核对已有编号的图和白模截图记录。缺图的需求先补齐，已具备条件的需求可以分批提交。upload_document 按本机 .md 或 .txt 文件路径整篇替换文档、提示词或参考资料（覆盖，不是追加），旧内容自动存成历史版本；只支持 .md 或 .txt，文件不超过 1MB、正文不超过 200000 字，自动识别 UTF-8/GB18030；四阶段（剧本、导演设计、分镜稿、提示词）的正文只能这样整篇上传：新建文档或提示词只登记空壳，带正文会被拒绝；原有局部编辑、分镜稿同步和历史回滚动作已停用并返回 ACTION_DISABLED；参数检查会一次列出本次可独立确定的目标、文件、版本和修订问题，错误列表在 error.errors，逐项给出字段、原因和填写要求，补齐后重新上传。四阶段内容写入（整篇上传正文、保存版本）默认只保存、不提交审核；需要审核时显式传 review=true，或改用 submit_stage_review 提交。提交后默认立即返回审核编号和 queued/reviewing，不挂起等待；确需结论时显式传 wait=true，按 wait_seconds 等待，返回 stage_review；建议线结果直接带本轮建议、未确认建议清单和统计，不需要再查建议库。每个阶段的矩阵与回归额度用完后，返回里 rounds_exhausted=true、can_submit_review=false，next_action 会写明下一步：此时不再调用审核模型，剩余问题只作记录、不再要求继续修改，问题库中保持未关闭、不会被自动关闭；正文仍可整篇上传，但重新上传不会触发审核，再次提交审核只会返回同一结论；已放行的阶段直接进入下一步，仍有 P0 的转人工处理。批量作业建议：一轮意见先按根因聚类，再批量修改、一次重提，不要修一条提一条；同一素材事实在两段以上重复出现时先改素材或相位，不要逐段改文字；等待审核期间可以继续写后续段、上传分镜稿和登记素材需求，不要空等；审核结果未出前不要预防性修改。分镜稿正文同样只能整篇上传：先按分镜段结构调整内容，再用 upload_document 覆盖；分镜稿上传会核对结构化分镜段的段号、顺序和时长，不一致返回 STORYBOARD_SYNC_CONFLICT，带当前修订、原段数、当前段数、首处差异和完整清单入口。核对后随正文传 storyboard_segments（每项 no、order、duration），平台在同一事务内重读版本和段清单，一致才同时保存正文与段落清单；建段、改段、删除和重排后返回 storyboard_check，提示分镜稿需要重新核对。正式稿整篇替换缺必交章节或场段/单元编号直接退回 DELIVERY_INCOMPLETE；删除原稿单元或大幅缩短又没说明修改范围时先返回 DELIVERY_DIFF_CONFIRM 和差异清单，说明 change_reason 或确认后方可写入，原文、修订关系、原因和操作者留痕。replace_asset_file 按本机 png/jpg/wav/mp3 路径替换素材文件，素材编号和现有引用不变。edit_document、sync_storyboard、restore_document_revision、edit_prompt、restore_prompt_revision 已停用，调用会返回 ACTION_DISABLED 并提示改用整篇上传。文档归属用 set_document_scope（document_id、scope、集内再传 episode_id、expected_version、expected_revision）修改：不要求规则凭证，四阶段文档也可用，归属变更不触发新审核。停用规则及技能仅通过管理员工具维护，运行时不可读取。文档写操作只返回成功摘要，保存版本时可能附带交付前检查文档。生成与返修：submit_image_requests 批量提交图片（items 每项传 request_id 和目标 revision，可带 engine、rerun、dedupe_key），图片固定走 ComfyUI，逐项返回新任务、复用、跳过与延后原因；submit_videos 提交视频，默认 tela、可切 comfyui，引擎、engine_params（只允许 seed）和 source=mcp 随任务保存；replace_image_request 替换图位并保留旧图；restore_image_request 恢复旧图，restore_mode=simple 直接切回、complex 交用户确认；change_image_positions 调整图位。派工任务：claim_director_task 领取当前对话的就绪任务，check_director_task 只预检不收稿（返回已预检或新差异，不写库、不占回执；世界放行走与正式发布同一校验器），submit_director_task 正式收稿（身份、任务归属、领取记录、调度会话和接管代次核对通过后交给平台同一校验器）。交稿和预检只需任务短编号与正文：所属轮次、调度会话、原作者、当前版本和领取记录由平台按任务归属解析，不必手抄轮次或对话号。交稿权限按本轮授权范围判定：原作者、主 Agent、当前调度者、本轮登记的其他责任人都可提交和修改，不要求先改派；与本轮无关的会话拒绝且不泄露资料；本轮独立审核员不能提交创作或返修稿，作者与调度者不能代审。分镜核对本批场段和单元以及已收各批的组号、镜号。若平台指出已收批次互相冲突，停止改当前批编号，先请负责人预览本阶段重跑影响，不得纠正创作回执。收稿回执带 submitted_by（实际提交人）、original_author（原作者）和 takeover（自动登记的接手关系：原责任人、实际提交人、原因、时间、代次），原作者会话不存在时其他授权 Agent 可直接续交。任务编号支持六位短码并可定位所属轮次；轮次查无记录、任务不属于该轮、调度会话错误、授权范围外、审核员越权提交、未领取、缺档案快照、档案版本变化和旧字段残留分别返回稳定原因码、中文原因与下一步动作。',
     'inputSchema': WRITE_SCHEMA, 'annotations': {'readOnlyHint': False}},
    {'name': 'suggestion',
     'description': '审核建议线的建议库，与缺陷问题库分开。query 按项目、集、阶段、状态、等级、目标对象与轮次查询，返回按阶段和状态分组的建议及放行统计；respond 由修改方响应，decision=adopt 进入已采纳待修改，decision=reject 必须写 note，进入已响应不采纳；batch_respond 一次最多响应 100 条建议，responses 每项传 code、decision、note，逐条返回 updated、skipped、failed 和原因，拒绝仍必须写 note，已结束的建议跳过；confirm 由回归审核确认，result=confirmed 时进入已确认（不采纳的确认进入保留原案），result=rejected 退回修改。P0 建议未确认前不得放行；建议不进入问题库统计。',
     'inputSchema': SUGGESTION_SCHEMA, 'annotations': {'readOnlyHint': False}},
    {'name': 'admin',
     'description': '规则库维护工具（开发维护专用，必须带管理员口令）。restore_scheduler 仅供管理员在调度会话丢失时恢复调度权。可维护平台知识条目：查看含停用的条目、读取停用全文、新建、修改、删除、恢复历史版本、绑定或解除绑定项目。执行创作、审核、分镜、生图等实际任务时禁止调用；干活请用 query_drama、skill、write_drama。规则正文由开工动作按阶段装配下发，不要自己到规则库里翻。',
     'inputSchema': ADMIN_SCHEMA, 'annotations': {'readOnlyHint': False}},
]


class Bridge:
    def __init__(self, config):
        self.base = 'http://%s:%s' % (
            '127.0.0.1' if config['app']['host'] == 'localhost' else config['app']['host'],
            config['app']['port'])
        self.token = None
        # 提交审核默认等待结论；桥接超时覆盖 1800 秒等待上限，避免等待中被误判为后端不可用。
        self.http = httpx.Client(base_url=self.base, timeout=max(30.0, 1830.0))

    def control_token(self):
        if self.token:
            return self.token
        response = self.http.get('/api/bootstrap')
        response.raise_for_status()
        self.token = response.json()['token']
        return self.token

    def call_backend(self, path, payload, queue_wait_ms=None):
        headers = {'x-control-token': self.control_token()}
        if queue_wait_ms is not None:
            # 桥内排队毫秒数只走内部请求头，不进业务载荷和工具参数。
            headers['x-mcp-queue-wait-ms'] = str(queue_wait_ms)
        try:
            response = self.http.post(path, json=payload, headers=headers)
        except httpx.HTTPError:
            return {'isError': True, 'error': {'code': 'BACKEND_UNAVAILABLE',
                                               'message': '本机控制服务未运行或读取超时', 'retryable': True}}
        if response.status_code == 403:
            self.token = None
            headers['x-control-token'] = self.control_token()
            try:
                response = self.http.post(path, json=payload, headers=headers)
            except httpx.HTTPError:
                return {'isError': True, 'error': {'code': 'BACKEND_UNAVAILABLE',
                                                   'message': '本机控制服务未运行或读取超时',
                                                   'retryable': True}}
        if response.status_code != 200:
            return {'isError': True, 'error': {'code': 'INTERNAL_ERROR',
                                               'message': '控制服务返回错误状态 ' + str(response.status_code),
                                               'retryable': True}}
        return response.json()

    def tool_call(self, name, arguments, queue_wait_ms=None):
        if name == 'skill':
            return self.call_backend('/api/drama-mcp/skill', arguments, queue_wait_ms)
        if name == 'query_drama':
            return self.call_backend('/api/drama-mcp/query', arguments, queue_wait_ms)
        if name == 'write_drama':
            return self.call_backend('/api/drama-mcp/write', arguments, queue_wait_ms)
        if name == 'suggestion':
            return self.call_backend('/api/drama-mcp/suggestion', arguments, queue_wait_ms)
        if name == 'admin':
            return self.call_backend('/api/drama-mcp/admin', arguments, queue_wait_ms)
        return {'isError': True, 'error': {'code': 'INVALID_ARGUMENT', 'message': '未知工具',
                                           'retryable': False}}


def reply(message_id, result):
    return {'jsonrpc': '2.0', 'id': message_id, 'result': result}


def failure(message_id, code, message):
    return {'jsonrpc': '2.0', 'id': message_id, 'error': {'code': code, 'message': message}}


def handle(bridge, message, queue_wait_ms=None):
    method = message.get('method')
    message_id = message.get('id')
    if method == 'initialize':
        return reply(message_id, {'protocolVersion': PROTOCOL_VERSION,
                                  'capabilities': {'tools': {'listChanged': False}},
                                  'serverInfo': {'name': 'woai-drama-mcp', 'version': '1.1'}})
    if method in ('notifications/initialized', 'notifications/cancelled'):
        return None
    if method == 'ping':
        return reply(message_id, {})
    if method == 'tools/list':
        return reply(message_id, {'tools': TOOLS})
    if method == 'tools/call':
        params = message.get('params') or {}
        result = bridge.tool_call(params.get('name'), params.get('arguments') or {}, queue_wait_ms)
        return reply(message_id, {'content': [{'type': 'text', 'text': json.dumps(result, ensure_ascii=False)}],
                                  'isError': bool(result.get('isError'))})
    if message_id is None:
        return None
    return failure(message_id, -32601, '不支持的 MCP 方法：' + str(method))


def main(argv=None):
    _ensure_utf8_stdio()
    parser = argparse.ArgumentParser()
    parser.add_argument('--config')
    args = parser.parse_args(argv)
    bridge = Bridge(load(args.config, False))
    out_lock = threading.Lock()
    # MCP 只负责及时受理；同一阶段/目标的串行由业务队列（work_key、目标锁、
    # 审核与生成队列）控制。这里用并发池接收所有工具调用，不在桥内做业务排队。
    tool_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix='mcp-tool')

    def write(response):
        if response is None:
            return
        # 多个工作线程都会写 stdout，协议响应必须整行原子写出。
        with out_lock:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + '\n')
            sys.stdout.flush()

    def run_call(message, arrival):
        try:
            queue_wait_ms = max(0, int((time.monotonic() - arrival) * 1000))
            write(handle(bridge, message, queue_wait_ms))
        except Exception:
            write(failure(message.get('id'), -32603, '内部错误'))

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            write(failure(None, -32700, 'JSON 解析失败'))
            continue
        if message.get('method') == 'tools/call':
            # 到达即登记单调时钟，出队执行时差值即桥内排队时间。
            tool_pool.submit(run_call, message, time.monotonic())
            continue
        try:
            write(handle(bridge, message))
        except Exception:
            write(failure(message.get('id'), -32603, '内部错误'))
    tool_pool.shutdown(wait=False)
    return 0


if __name__ == '__main__':
    os.environ.setdefault('PYTHONIOENCODING', 'utf-8')
    raise SystemExit(main())
