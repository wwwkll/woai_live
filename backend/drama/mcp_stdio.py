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
        'action': {'type': 'string', 'enum': ['list', 'detail', 'upload', 'versions'],
                   'description': '不传时，带 skill_id 返回详情，不带返回清单'},
        'skill_id': {'type': 'string',
                     'description': '技能编号；不传时列出清单，传技能编号可读取主体和附属文件'},
        'knowledge_id': {'type': 'string', 'description': '技能条目实体编号；上传更新时可用'},
        'parent_skill_id': {'type': 'string',
                            'description': '父级 Skill 编号；新建子技能时使用，只支持一层'},
        'name': {'type': 'string', 'description': '技能名称；上传时使用'},
        'description': {'type': 'string', 'description': '技能说明；正文为空时作为正文'},
        'body': {'type': 'string', 'description': '技能主文档正文'},
        'files': {'type': 'array', 'items': {'type': 'object'},
                  'description': '技能附属文件；每项 name + content'},
        'keywords': {'type': 'array', 'items': {'type': 'string'},
                     'description': '技能关键词，用于清单过滤'},
        'stage_scope': {'type': 'array', 'items': {'type': 'string'},
                        'description': '适用阶段：写剧本、导演设计、物理世界整理、转分镜、生图、写提示词；空列表表示各阶段适用'},
        'line': {'type': 'string', 'enum': ['rule', 'suggestion', 'both'],
                 'description': '技能可用于哪条审核线'},
        'skill_status': {'type': 'string', 'enum': ['draft', 'enabled', 'disabled'],
                         'description': '技能状态；任务清单默认只显示已启用的技能'},
        'status': {'type': 'string',
                   'description': '清单过滤状态；可为 enabled、draft、disabled 或 all'},
        'stage': {'type': 'string', 'enum': ['写剧本', '导演设计', '物理世界整理', '转分镜', '生图', '写提示词'],
                  'description': '当前业务阶段；清单包含各阶段通用和适用本阶段的技能。携带创作任务编号时以该任务阶段为准'},
        'category': {'type': 'string', 'description': '按题材分类筛选技能'},
        'tasks': {'type': 'array', 'items': {'type': 'string'}},
        'scope_mode': {'type': 'string', 'enum': ['general', 'categories']},
        'categories': {'type': 'array', 'items': {'type': 'string'}},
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
                                              'directory', 'state', 'relations'],
                   'description': 'get_workflow 读取整条短剧工作流。prepare_workflow 按项目及所选原文、采用剧本或导演稿'
                                  '核对开工资料，返回实际起点或缺项。知识库（resource=kb）查询用 directory（知识库目录，需 project_id）、'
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
            'workflow_status', 'required_credentials', 'kb']},
        'project_id': {'type': 'string'},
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
        'request_id': {'type': 'string'},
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
        'mode': {'type': 'string', 'enum': ['all', 'any']},
        'regex': {'type': 'boolean'},
        'case_sensitive': {'type': 'boolean'},
        'context_lines': {'type': 'integer', 'minimum': 0, 'maximum': 3},
        'resources': {'type': 'array', 'items': {'type': 'string'}},
        'title_contains': {'type': 'string'},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 500},
        'offset': {'type': 'integer', 'minimum': 0},
        'v': {'type': 'integer'},
        'status': {'type': ['string', 'array'], 'items': {'type': 'string'},
                   'description': '素材需求查询可按 pending/applied/resolved/ignored/deleted 过滤'},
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
            'create_role', 'create_asset', 'create_knowledge_item', 'bind_knowledge_item',
            'edit_knowledge_item', 'restore_knowledge_revision', 'delete_knowledge_item',
            'unbind_knowledge_item',
            'edit_role', 'edit_asset', 'replace_asset_file',
            'create_workflow_profile', 'update_workflow_profile', 'delete_workflow_profile',
            'create_image_workflow', 'update_image_workflow', 'delete_image_workflow',
            'create_audio_workflow', 'update_audio_workflow', 'delete_audio_workflow',
            'set_run_mode',
            'create_asset_request', 'link_asset_request', 'update_asset_request',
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
            'kb_delete', 'kb_delete_preview', 'kb_batch',
            'set_serial_plan', 'abandon_run', 'rerun_stage']},
        'project_id': {'type': 'string'},
        'episode_id': {'type': 'string',
                       'description': '集内文档的所属集；scope=project 时不传'},
        'scope': {'type': 'string', 'enum': ['episode', 'project'],
                  'description': '文档归属：episode 归到某一集（必须带 episode_id）、'
                                 'project 项目全局（不能带 episode_id）；新建不传时按 episode_id 推断，'
                                 '编辑只改归属用 set_document_scope'},
        'enabled': {'type': 'boolean',
                    'description': '启停用：false 停用后不再进入 MCP 列表、流程状态和审核资料包，'
                                   '详情仍可读并标注已停用；阶段文档（改编剧本、导演设计、分镜稿）不可停用；'
                                   '技能条目停用请用 skill_status，规则条目用本字段'},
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
                       'description': '实际引用的图片，每项填 asset_id 或 request_id 和 purpose，可附 white_model_capture_id；提交成品的手工声明用 asset_id'},
        'image_workflow_id': {'type': 'string', 'description': '素材需求采用的生图工作流编号'},
        'image_width': {'type': 'integer', 'minimum': 1, 'description': 'H3-Image 输出宽度，须与 image_height 一起填写'},
        'image_height': {'type': 'integer', 'minimum': 1, 'description': 'H3-Image 输出高度，须与 image_width 一起填写'},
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
                             'description': 'save_document 可选：传入当前段号和时长快照；与实际分镜段不一致时拒绝保存'},
        'request_id': {'type': 'string'},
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
                      'description': '已停用：四阶段正文只接受整篇上传；edit_knowledge_item 仍可用行级编辑'},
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
        'run_id': {'type': 'string', 'description': '运行主控台：被叫停轮次的编号'},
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
        'stage': {'type': 'string', 'enum': ['写剧本', '导演设计', '转分镜', '写提示词']},
        'ranges': {'type': 'array', 'items': {'type': 'object'},
                   'description': '原文来源范围；每项 start、end，均为 1 基闭区间'},
        'purpose': {'type': 'string', 'enum': ['main', 'context']},
        'body': {'type': 'string', 'description': '原文正文；apply_source_document 用'},
        'mode': {'type': 'string', 'enum': ['append', 'insert', 'replace']},
        'at_line': {'type': 'integer', 'minimum': 1},
        'review_stages': {'type': 'array', 'items': {'type': 'string'},
                          'description': '最后检查规则适用的阶段，可多选；最后检查没有独立 type，写入时仍须同时提交 tasks=["最后检查"]，页面把最后检查显示为类型不改变存储口径'},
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
                        'description': 'submit_image_generations 指定素材需求编号；省略时按项目或集提交全部符合条件的需求'},
        'rerun': {'type': 'boolean',
                  'description': '已有候选图片时是否重跑；regenerate_image 默认重跑'},
        'missing_gen_mode': {'type': 'boolean',
                             'description': '查询素材需求时只返回缺少生图形式的记录'},
        'missing_reference': {'type': 'boolean',
                              'description': '查询素材需求时只返回图生图/参考生图但缺主参考的记录'},
        'limit': {'type': 'integer', 'minimum': 1, 'maximum': 100},
        'requests': {'type': 'array', 'items': {'type': 'object'},
                     'description': 'create_asset_request 批量建需求用；每项为单条需求的字段（slot、type、cat1、need、desc、gen_prompt、gen_mode、main_image、negative_prompt、image_no、depends_on、segment_id、segment_ids 等），同批内依赖可前向引用'},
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
        'dry_run': {'type': 'boolean'},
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

TOOLS = [
    {'name': 'skill',
     'description': '读取和维护规则库里的 skill 类型条目。建议流程：先用 action=list 按阶段筛选，只看 name、description、适用阶段与关键词；选中后再用 action=detail 读全文，并把 skill_id、revision、group_iteration 记入文档或提示词的 used_skills。action 不传时：不带 skill_id 返回技能清单（默认只含 enabled），带 skill_id 返回主体、子技能和历史版本；读取技能不签发凭证，开工时已给出技能清单。action=list 可按阶段、题材分类、关键词和状态过滤；detail 读详情；upload 新建或更新技能，子技能用 parent_skill_id 指定父级，主或子任意编辑都会让组合迭代 +1 并保存快照；versions 列出条目修订与组合迭代快照。',
     'inputSchema': SKILL_SCHEMA, 'annotations': {'readOnlyHint': False}},
    {'name': 'query_drama',
     'description': '查询短剧项目、集、文档、分镜、提示词、素材需求、角色、素材、知识库、参考库、生成队列和剪辑映射；支持文档、提示词和知识条目的历史版本。分镜列表可用 episode_id 读一集，或只用 project_id 跨该项目全部集读取；提示词列表可用 segment_id、episode_id 或 project_id 过滤；摘要会带上项目、集和分镜段归属。文档列表可用 scope（episode 集内 / project 项目全局 / all）按归属过滤，文档摘要和详情带 scope 与 scope_label；停用的文档和规则不出现在列表，按编号详情仍可读并带 enabled/enabled_label。提示词摘要和详情带 review（最后检查状态、次数、原因、审核记录编号）；resource=prompt_review 按 prompt_id 列出审核历史，或按 review_id/id 读取单条；批量提交后按 review_id 读单条状态，谁失败先修谁，不必等整批，同一轮意见先查全量再统一处理；resource=stage_review 读单条时直接返回本轮问题、建议、未确认建议清单与统计，不需要再查建议库。`resource=asset_request` 可查已有素材需求，按项目、分镜段和 status（pending/applied/resolved/ignored/deleted）过滤，详情返回占位或已关联素材。action=prepare 是开工：传 project_id、stage 和 purpose（新增写多集剧本传 purpose=create，只改某一集传 purpose=edit 或缺省，编辑用途还要传 episode_id），一次返回阶段凭证、本阶段必读规则全文与阅读口径（必读规则必须全文读完）、适用技能清单、本集与项目全局文档清单（带序号、版本号、修订号和本阶段目标标记）、可参考清单（只含本项目里真正读过的技能和文档，带序号、已读行数和是否读完）、新增用途可补写的集、其他集同阶段文档编号、本集结构摘要和标准工作流步骤（每一步的工具、动作和参数）；读技能和文档都不需要凭证，读过的资料会自动进入可参考清单，上传四阶段正文和提交阶段审核时带返回的 credential；新增用途的凭证覆盖本项目还没有导演设计稿的集，可以逐集建稿、上传和提审。resource=workflow_status 按 project_id 返回原文、剧本、导演设计、分镜、提示词、素材和审核状态及 next_actions；resource=required_credentials 已停用，改用 action=prepare。action=grep 可按关键词和多个条件按行搜索正文；返回命中行号和原文。',
     'inputSchema': QUERY_SCHEMA, 'annotations': {'readOnlyHint': True}},
    {'name': 'write_drama',
     'description': '写入短剧项目、文档、分镜、提示词、角色、素材、知识库和素材需求；可保存文档和提示词版本，知识条目可保存和恢复历史版本。上传四阶段正文和提交阶段审核前须先开工（query_drama action=prepare）取得阶段凭证，放在请求顶层 credential；修改用途的凭证锁一集一阶段，新增用途的凭证覆盖本项目还没有导演设计稿的集（只限写剧本），12 小时有效，读取资料不需要凭证。上传正文前平台会核对阅读：本阶段全部创作前必读规则必须全文读完，项目必读文档至少读一部分，否则返回 READING_REQUIRED 并列出缺读清单。上传正文时 used_documents 填本次借鉴的资料，每项可以是开工返回可参考清单里的序号、资料编号，或 {"id": 序号或编号, "note": "这份资料借鉴了什么"}；清单只列真正读过的技能和文档，同项目可以引用其他集的文档，跨项目不允许；显式空数组表示没有借鉴，省略时会被要求先声明。分镜段顺序用 order 表示，从 1 连续编号；no 是 order 的展示名，始终同步为同一数字，不再单独维护：create_segment 可用 position={after|before|index} 插到指定位置，插入后后方段的 order 和 no 一起顺延；reorder_segments 用 ordered_ids 全量重排，move_segment 用 to_index 单段移动，两者都返回 order_changed 和 no_changed；删除段后自动压缩 order 和 no。create_segment 不要传 no 作为定位手段，传 position；update_segment 不接受单独修改 no。create_segments / create_prompts 可一次提交 segments / prompts 数组批量新建，任一条失败整批回滚。批量最小形态：create_segments 顶层传 episode_id、segments；每项传 duration（整数秒，最高取开工返回的当前上限，默认 10 秒）、intro、storyboard、dialogue、refs、position；no 可省略，refs 是段级素材编号，参考槽位属于提示词。create_segments 只建结构，不校验凭证；上传正文时才校验。create_prompts 顶层传 segment_id 和 prompts；每项传 pid、intro、refs、slots，prompt 留空，正文随后用 upload_document 覆盖；slots 写 {"Picture 1": "素材编号"} 或 {"Audio 1": "素材编号"}，槽位素材自动补进 refs；建提示词空壳不校验凭证，上传正文时才校验。最小示例：create_segments={"action":"create_segments","episode_id":"<episode_id>","segments":[{"duration":5,"intro":"S01","storyboard":"正文","refs":[]}]}；create_prompts={"action":"create_prompts","segment_id":"<segment_id>","prompts":[{"pid":"A","slots":{"Picture 1":"<asset_id>"}}]}。delete_segment 不带 force 且仍有提示词或视频时返回 REFERENCED；带 force 会软删除该段全部提示词、解除素材需求和时间线关联，再软删除分镜段，生成的视频素材和对象存储文件不删除；删除分镜段和提示词不需要凭证。批量删除用 delete_segments（segment_ids）、delete_prompts（prompt_ids）和 delete_prompt_videos（prompt_ids），一次最多 100 条，force 统一作用于整批；逐条执行，返回 deleted、skipped、failed 和 count，单条失败不影响其他项；批量能力覆盖新建、删除、审核和生成；单条修改仍逐条调用。select_prompt 用 segment_id 加 prompt_id 或 pid 选择当前提示词，二者同时传时必须一致。问题库：issues_query 按项目、集、阶段、类型和等级过滤未关闭问题，返回编号、状态、位置和描述，修复前先用它核对要改什么；issue_submit 传 issue_id 和 note 声明已提交修改，只是主张不关闭，是否关闭由回归确认裁决；issue_batch_submit 用 issue_items 数组一次最多声明 100 条（每项 issue_id 和可选 note），逐条返回 updated、skipped、failed，已关闭或已合并的跳过；issue_merge_request 传 issue_id、into 和 reason 提出合并申请，状态不变，由回归确认在下一轮裁决，批准后原编号保留并指向被并入的问题；以上动作都不能直接关闭问题。用户反馈问题库与审核问题库分开：feedback_query 按 feedback_id（FB-000001 或内部编号）读一条，不传则按 project_id、episode_id、status、category、severity 列列表；feedback_create 登记一条用户反馈，title 和 user_report（用户原话，逐字保留）必填，可带 stage、category、severity、agent_findings（每项 finding 和 evidence）、snapshots（每项 type、id、title、version、revision，取不到写 null 并在 note 说明原因）、affected_segments、next_actions、progress、unresolved、resolved、solution、resolution；feedback_update 按 feedback_id 更新状态、处理结论、解决进度、未解决项、已解决项、解决方案和快照，编号不变，解决状态用 status，解决进度用 progress 文字。submit_generation / generate_prompt 传单条 prompt_id 即可，segment_id 可省略并由提示词归属自动定位；只传 segment_id 时使用该段当前选中提示词；默认等待审核结论（wait_seconds 默认 900 秒、上限 1800 秒），审核不通过直接返回问题项，超时或 wait=false 时返回 reviewing 和 review_id，用 query_drama 的 prompt_review 资源或提示词 review 字段查询结果。批量用 submit_generations（生成）或 submit_prompt_reviews（只审不生成）：顶层传 prompt_ids 数组（最多 100 条，建议优先用它），或传 segment_ids 数组按各段当前选中提示词提交；默认 wait=false，只提交到审核队列并立即返回 count、queued、reviewing、passed、failed、error、skipped 和 items 汇总；审核队列由多个线程并行处理不同提示词；传 wait=true 时按 wait_seconds 总预算依次等待，单条失败或已有视频只记入对应 items，不影响整批。批量提交不改变单条的两次审核额度、第三次跳过审核和同内容复用规则。审核通过自动入队；不通过返回原因，修改后重提；同一提示词累计审核两次，第三次不同内容直接生成；同一内容重复提交复用上次结果。审核接口报错记为 error、不消耗次数；同一内容再提交可重试，或传 allow_error=true 直接生成。submit_prompt_review 单独提交审核，只审不生成：传 prompt_id（或 segment_id + 提示词），语义和等待参数与 submit_generation 相同；已通过且内容未变则直接复用通过结果，审核通过只返回通过状态和第几轮，不进生成队列，不通过返回问题项。submit_generation 提交生成前会先核对审核状态，未审核过的内容自动先提交一次审核，审核通过才入队；单独审核通过且内容未变的提示词直接入队生成。返回里带 prompt_version，修改提示词时用最新 version。提素材需求用 create_asset_request。新建前先按项目查询已有素材和待响应的素材需求。声音按所属角色、用途、文本及镜头覆盖核对，已有素材就复用，已有需求就引用。逐句后配心声或旁白在本集声音设计建或更新旁白片段，后配对白登记后配对白片段，保留角色、逐字文本、演法、音色引用、起止和镜头锚点。已有片段原位更新，缺声线时才补提角色声音。现有配音素材可以复用，逐句时间安排不走素材需求列表。配乐、环境底声和后配音效也在本集声音设计登记，后配对白与旁白不提交该音频生成工作流。写剧本、导演设计、转分镜都可先登记需求，可传 segment_id 挂到分镜段，也可只传 project_id 建项目级需求；早期阶段 slot 可暂不填，到写提示词时再链接。写提示词时可传 segment_id + prompt_ids + slot 新建需求，占位素材会直接写入目标提示词槽位；也可用 link_asset_request 把未响应需求链接到 prompt_id 并指定 slot。slot 用 Picture 1～4 或 Audio 1～9，另需 type、cat1、need、desc；type 只能是人物参考、场景、道具、声音；cat1 随 type 固定：人物参考=角色定妆，道具=角色道具/剧情道具/场景道具，声音=角色声音/配音，场景不限定固定值（常用“场景”）；写错会返回 INVALID_ARGUMENT 并带 allowed_values；name 选填（默认 need），owner 按素材类型填角色名（人物参考、道具、角色声音及配音必须有；场景不填）；图片类创建时填 gen_prompt 和 gen_mode（text_to_image/image_to_image/reference_to_image）；图生图或参考生图填写 references，旧单参考流程可继续用 main_image，文生图留空。按所选工作流填写 negative_prompt；在提示词填图号不能代替挂图；声音可选。需求创建后会先生成一条无文件占位素材，等用户上传文件或关联已有素材；未响应时提示词引用的是占位素材，生成前会提示素材没有文件，不要编造参考图。待响应的已有需求可用 update_asset_request 原位改分类和说明，确认重复或已有素材覆盖时用 cancel_asset_request 取消。delete_asset_request 用于明确授权的硬删除；写提示词前可先按 project_id 和 status=pending 查询未响应需求。每条素材需求（含声音类）必须带 image_no（不超过 20 字符，格式任意；同一分镜段内唯一，不同段可重复）；图片类生成该图依赖其他图时填 depends_on=[{"image_no":"<编号>","relation":"<母版重绘/同机位变体/反向机位等短说明>"}]——依赖指向项目内不存在的编号、命中多个分段重复编号、指向声音素材或自依赖都会被拒绝，同一批提交（requests 数组）内的相互依赖允许前向引用；依赖链供后续自动生图按序生成；声音素材不设依赖。编号会随素材入库：需求响应后素材实体也带 image_no 和 depends_on。生图 references 的每项填实际素材 asset_id 或前一步 request_id，并写用途 purpose。实际图号按送入次序写在提示词里。正式帧填 shot、frame，并用 document_id 指定采用分镜；格图填 frame=1，shot 留空。先生成中间图时留空正式镜号和帧序，后续生成引用中间图的请求编号；提交正式帧时按制作交接核对已有编号的图和白模截图记录。缺图的需求先补齐，已具备条件的需求可以分批提交。upload_document 按本机 .md 或 .txt 文件路径整篇替换文档、提示词或知识条目（覆盖，不是追加），旧内容自动存成历史版本；只支持 .md 或 .txt，文件不超过 1MB、正文不超过 200000 字，自动识别 UTF-8/GB18030；四阶段（剧本、导演设计、分镜稿、提示词）的正文只能这样整篇上传：新建文档或提示词只登记空壳，带正文会被拒绝；原有局部编辑、分镜稿同步和历史回滚动作已停用并返回 ACTION_DISABLED；参数检查会一次列出本次可独立确定的目标、文件、版本和修订问题，错误列表在 error.errors，逐项给出字段、原因和填写要求，补齐后重新上传。四阶段内容写入（整篇上传正文、保存版本）默认只保存、不提交审核；需要审核时显式传 review=true，或改用 submit_stage_review 提交。提交后默认立即返回审核编号和 queued/reviewing，不挂起等待；确需结论时显式传 wait=true，按 wait_seconds 等待，返回 stage_review；建议线结果直接带本轮建议、未确认建议清单和统计，不需要再查建议库。每个阶段的矩阵与回归额度用完后，返回里 rounds_exhausted=true、can_submit_review=false，next_action 会写明下一步：此时不再调用审核模型，剩余问题只作记录、不再要求继续修改，问题库中保持未关闭、不会被自动关闭；正文仍可整篇上传，但重新上传不会触发审核，再次提交审核只会返回同一结论；已放行的阶段直接进入下一步，仍有 P0 的转人工处理。批量作业建议：一轮意见先按根因聚类，再批量修改、一次重提，不要修一条提一条；同一素材事实在两段以上重复出现时先改素材或相位，不要逐段改文字；等待审核期间可以继续写后续段、上传分镜稿和登记素材需求，不要空等；审核结果未出前不要预防性修改。分镜稿正文同样只能整篇上传：先按分镜段结构调整内容，再用 upload_document 覆盖；分镜稿上传会核对结构化分镜段的段号和时长，不一致返回 STORYBOARD_SYNC_CONFLICT。replace_asset_file 按本机 png/jpg/wav/mp3 路径替换素材文件，素材编号和现有引用不变。edit_document、sync_storyboard、restore_document_revision、edit_prompt、restore_prompt_revision 已停用，调用会返回 ACTION_DISABLED 并提示改用整篇上传。文档归属用 set_document_scope（document_id、scope、集内再传 episode_id、expected_version、expected_revision）修改：不要求规则凭证，四阶段文档也可用，归属变更不触发新审核。文档和规则可启停用：edit_document / edit_knowledge_item 传 enabled=false 停用、true 启用，停用后不出现在列表与审核资料包，详情仍可读并标注已停用；阶段文档（改编剧本、导演设计、分镜稿）不可停用，技能条目停用用 skill_status。文档写操作只返回成功摘要，保存版本时可能附带交付前检查文档。',
     'inputSchema': WRITE_SCHEMA, 'annotations': {'readOnlyHint': False}},
    {'name': 'suggestion',
     'description': '审核建议线的建议库，与缺陷问题库分开。query 按项目、集、阶段、状态、等级、目标对象与轮次查询，返回按阶段和状态分组的建议及放行统计；respond 由修改方响应，decision=adopt 进入已采纳待修改，decision=reject 必须写 note，进入已响应不采纳；batch_respond 一次最多响应 100 条建议，responses 每项传 code、decision、note，逐条返回 updated、skipped、failed 和原因，拒绝仍必须写 note，已结束的建议跳过；confirm 由回归审核确认，result=confirmed 时进入已确认（不采纳的确认进入保留原案），result=rejected 退回修改。P0 建议未确认前不得放行；建议不进入问题库统计。',
     'inputSchema': SUGGESTION_SCHEMA, 'annotations': {'readOnlyHint': False}},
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
