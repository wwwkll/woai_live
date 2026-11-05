"""短剧 MCP stdio 桥：把标准 MCP 工具调用转发到本机控制服务。

业务实现位于 backend/drama/mcp_api.py；本文件只负责 JSON-RPC 协议、工具描述和
stdio 传输。控制服务未运行时返回 BACKEND_UNAVAILABLE，不缓存旧结果。

启动：python -m backend.drama.mcp_stdio [--config 配置路径]
"""
import argparse
import json
import os
import sys

import httpx

from ..config import load

PROTOCOL_VERSION = '2024-11-05'

SKILL_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'skill_id': {'type': 'string',
                     'description': '不传返回规则库中的短剧技能清单；传技能编号返回主体和子文件，并签发 40 分钟 rules_token'},
        'creation_task_id': {'type': 'string',
                             'description': '携带时记录本次实际返回的技能全文与版本'},
        'project_id': {'type': 'string',
                       'description': '题材分类适用时用于校验技能是否适用于当前项目'},
    },
}

QUERY_SCHEMA = {
    'type': 'object',
    'additionalProperties': False,
    'required': ['action'],
    'properties': {
        'action': {'type': 'string', 'enum': ['scopes', 'context', 'list', 'detail', 'revision',
                                              'search', 'grep', 'tree']},
        'resource': {'type': 'string', 'enum': [
            'project', 'episode', 'document', 'document_revision', 'segment', 'prompt',
            'prompt_revision', 'asset_request', 'role', 'asset', 'knowledge_item',
            'knowledge_revision', 'reference_source', 'reference_episode', 'reference_doc',
            'queue_job', 'edit_clip', 'generation_queue', 'reference_task', 'workflow_profile',
            'prompt_review', 'source_document', 'source_range', 'source_ref',
            'adaptation_progress', 'creation_task', 'review_package', 'stage_review',
            'sound_plan', 'sound_plan_versions', 'category_catalog',
            'workflow_status', 'required_credentials']},
        'project_id': {'type': 'string'},
        'episode_id': {'type': 'string'},
        'segment_id': {'type': 'string'},
        'prompt_id': {'type': 'string'},
        'document_id': {'type': 'string'},
        'request_id': {'type': 'string'},
        'role_id': {'type': 'string'},
        'asset_id': {'type': 'string'},
        'knowledge_id': {'type': 'string'},
        'job_id': {'type': 'string'},
        'bvid': {'type': 'string'},
        'id': {'type': 'string'},
        'review_id': {'type': 'string', 'description': '审核记录编号；也可用 id'},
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
        'revision': {'type': 'integer', 'minimum': 1},
        'purpose': {'type': 'string', 'enum': ['read', 'main', 'context']},
        'stage': {'type': 'string', 'enum': ['写剧本', '导演设计', '转分镜', '写提示词']},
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
            'create_document', 'edit_document', 'save_document', 'upload_document',
            'sync_storyboard',
            'archive_document',
            'restore_document_revision', 'create_segment', 'create_segments',
            'reorder_segments', 'move_segment',
            'update_segment', 'delete_segment', 'delete_segments',
            'set_segment_refs', 'set_segment_review_state', 'create_prompt', 'create_prompts',
            'edit_prompt',
            'set_prompt_slots', 'save_prompt_version', 'restore_prompt_revision', 'delete_prompt',
            'delete_prompts', 'delete_prompt_videos',
            'select_prompt',
            'create_role', 'create_asset', 'create_knowledge_item', 'bind_knowledge_item',
            'edit_knowledge_item', 'restore_knowledge_revision', 'delete_knowledge_item',
            'unbind_knowledge_item',
            'edit_role', 'edit_asset', 'replace_asset_file',
            'create_workflow_profile', 'update_workflow_profile', 'delete_workflow_profile',
            'set_run_mode',
            'create_asset_request', 'link_asset_request', 'update_asset_request',
            'cancel_asset_request',
            'delete_asset_request',
            'bind_asset_to_request', 'apply_asset_request', 'replace_asset_request',
            'submit_generation', 'generate_prompt', 'cancel_generation', 'pause_generation',
            'submit_refine', 'submit_workflow', 'compile_workflow',
            'validate_workflow', 'export_episode', 'fetch_reference',
            'create_reference_summary', 'edit_reference_summary', 'edit_reference_episode',
            'replace_timeline_clip',
            'create_source_document', 'update_source_document', 'apply_source_document',
            'delete_source_document', 'save_source_ref', 'delete_source_ref',
            'begin_creation_task', 'resume_creation_task', 'close_creation_task',
            'attach_task_material', 'prepare_stage_review', 'submit_stage_review',
            'save_sound_plan', 'create_sound_clip', 'update_sound_clip',
            'delete_sound_clip', 'commit_sound_plan', 'preview_sound_generation']},
        'project_id': {'type': 'string'},
        'episode_id': {'type': 'string'},
        'segment_id': {'type': 'string'},
        'prompt_id': {'type': 'string'},
        'pid': {'type': 'string',
                'description': '提示词编号，如 A；select_prompt 可用 prompt_id 或 pid 选择，二者同时传时必须一致'},
        'document_id': {'type': 'string'},
        'id': {'type': 'string',
               'description': '对象编号；编辑、保存、同步分镜稿、归档或恢复文档时可直接用它代替 document_id'},
        'segment_snapshot': {'type': 'array', 'items': {
                                 'type': 'object',
                                 'properties': {'no': {'type': ['integer', 'null']},
                                                'duration': {'type': ['integer', 'null']}}},
                             'description': 'sync_storyboard 可选：传入当前段号和时长快照；与实际分镜段不一致时拒绝同步'},
        'request_id': {'type': 'string'},
        'role_id': {'type': 'string'},
        'asset_id': {'type': 'string'},
        'knowledge_id': {'type': 'string'},
        'job_id': {'type': 'string'},
        'profile_id': {'type': 'string'},
        'slots': {'type': 'object', 'additionalProperties': {'type': 'string'},
                  'description': '提示词槽位，如 {"Picture 1": "素材编号", "Audio 1": "素材编号"}'},
        'segments': {'type': 'array', 'items': {'type': 'object'},
                     'description': 'create_segments 用；每项可传 no、duration、intro、storyboard、dialogue、refs、position'},
        'prompts': {'type': 'array', 'items': {'type': 'object'},
                    'description': 'create_prompts 用；每项可传 pid、intro、prompt、refs、slots'},
        'no': {'type': 'integer', 'description': '集、场或分镜段编号；省略时自动取当前最大值加一'},
        'duration': {'type': ['integer', 'string'],
                     'description': '分镜段时长，1～10 整数秒；集时长可写字符串'},
        'intro': {'type': 'string', 'description': '简介、画面概述或素材用途'},
        'storyboard': {'type': 'string'},
        'dialogue': {'type': 'string', 'description': '台词，必须逐句出现在本集剧本正文中'},
        'prompt': {'type': 'string', 'description': '提示词正文；create_prompt、edit_prompt 用'},
        'draft': {'type': 'string', 'description': '文档正文；create_document、sync_storyboard 用'},
        'files': {'type': 'array', 'items': {'type': 'object'},
                  'description': '技能条目的附属文件；每项 name + content'},
        'format': {'type': 'string', 'description': '项目画幅，如 横屏、竖屏'},
        'location': {'type': 'string'},
        'time': {'type': 'string'},
        'ordered_ids': {'type': 'array', 'items': {'type': 'string'},
                        'description': 'reorder_segments 用：本集全部分镜段编号的新顺序'},
        'creation_task_id': {'type': 'string'},
        'stage': {'type': 'string', 'enum': ['写剧本', '导演设计', '转分镜', '写提示词']},
        'ranges': {'type': 'array', 'items': {'type': 'object'},
                   'description': '原文来源范围；每项 start、end，均为 1 基闭区间'},
        'purpose': {'type': 'string', 'enum': ['main', 'context']},
        'body': {'type': 'string', 'description': '原文正文；apply_source_document 用'},
        'mode': {'type': 'string', 'enum': ['append', 'insert', 'replace']},
        'at_line': {'type': 'integer', 'minimum': 1},
        'review_stages': {'type': 'array', 'items': {'type': 'string'},
                          'description': '最后检查规则适用的阶段，可多选'},
        'scope_mode': {'type': 'string', 'enum': ['general', 'categories'],
                       'description': '规则适用模式；旧 scope 项目范围写入会提示升级'},
        'categories': {'type': 'array', 'items': {'type': 'string'},
                       'description': '规则适用的题材分类，按项目风格与题材去重'},
        'allow_legacy_upstream': {'type': 'boolean',
                                  'description': '转分镜旧项目可显式沿用既有制作稿'},
        'time_basis': {'type': 'string', 'enum': ['estimate', 'timeline']},
        'tracks': {'type': 'array', 'items': {'type': 'object'}},
        'clip_ids': {'type': 'array', 'items': {'type': 'string'}},
        'clip': {'type': 'object', 'description': '声音片段；创建或更新时使用'},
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
        'cat1': {'type': 'string', 'description': '素材一级分类，如角色定妆、剧情道具、角色声音'},
        'owner': {'type': 'string', 'description': '所属角色名；场景不填'},
        'gen_prompt': {'type': 'string', 'description': '生成素材的提示词；图片类必填，声音选填'},
        'priority': {'type': 'string'},
        'segment_ids': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 100,
                        'description': 'delete_segments 批量删除用：要删除的分镜段编号数组；也可用于按段提交生成'},
        'prompt_ids': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 100,
                       'description': 'delete_prompts 批量删除提示词、delete_prompt_videos 批量删除提示词视频用'},
        'save': {'type': 'boolean'},
        'force': {'type': 'boolean'},
        'wait': {'type': 'boolean',
                 'description': 'submit_generation/generate_prompt 是否等待审核结论；默认 true，超时返回 reviewing 和 review_id'},
        'wait_seconds': {'type': 'integer', 'minimum': 1, 'maximum': 600,
                         'description': '等待审核结论的最长秒数，默认 300'},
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
        'rules_token': {'type': 'string'},
        'rule_token': {'type': 'string'},
        'rule_tokens': {'type': 'array', 'items': {'type': 'string'}, 'maxItems': 30,
                        'description': '各规则详情返回的 rule_token，放请求顶层，不放进数组项；仅新增和修改动作需要，删除分镜段和提示词不需要'},
        'idempotency_key': {'type': 'string'},
        'dry_run': {'type': 'boolean'},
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
        'file_path': {'type': 'string',
                      'description': '本机 .md 文件路径，仅 upload_document 使用；只读、最大 200KB / 50000 字'},
        'confirm_full_replace': {'type': 'boolean'},
        'payload': {'type': 'object'},
    },
}

TOOLS = [
    {'name': 'skill',
     'description': '读取规则库里的 skill 类型条目。不传 skill_id 返回技能清单；传 skill_id 返回主体和子文件，并签发 40 分钟 rules_token，有效期内可重复使用。',
     'inputSchema': SKILL_SCHEMA, 'annotations': {'readOnlyHint': True}},
    {'name': 'query_drama',
     'description': '查询短剧项目、集、文档、分镜、提示词、素材需求、角色、素材、知识库、参考库、生成队列和剪辑映射；支持文档、提示词和知识条目的历史版本。分镜列表可用 episode_id 读一集，或只用 project_id 跨该项目全部集读取；提示词列表可用 segment_id、episode_id 或 project_id 过滤；摘要会带上项目、集和分镜段归属。提示词摘要和详情带 review（最后检查状态、次数、原因、审核记录编号）；resource=prompt_review 按 prompt_id 列出审核历史，或按 review_id/id 读取单条。`resource=asset_request` 可查已有素材需求，按项目、分镜段和 status（pending/applied/resolved/ignored/deleted）过滤，详情返回占位或已关联素材。读取普通规则详情会额外返回只对该规则当前修订有效的 rule_token，写剧本、转分镜或写提示词时要提交这些规则的凭证。resource=workflow_status 按 project_id 返回原文、剧本、导演设计、分镜、提示词、素材和审核状态及 next_actions；resource=required_credentials 按 project_id 和 stage 返回该阶段需读取的规则清单、凭证获取方式和放置位置，不签发凭证。action=grep 可按关键词和多个条件按行搜索正文；返回命中行号和原文。',
     'inputSchema': QUERY_SCHEMA, 'annotations': {'readOnlyHint': True}},
    {'name': 'write_drama',
     'description': '写入短剧项目、文档、分镜、提示词、角色、素材、知识库和素材需求；可保存和恢复文档、提示词、知识条目的历史版本。写剧本、分镜稿、提示词或规则前须先读取 skill 获取 rules_token；写剧本、转分镜、写提示词还须提交该任务全部创作前必读规则的 rule_tokens，缺一条会被拒绝。分镜段顺序用 order 表示，从 1 连续编号：create_segment 可用 position={after|before|index} 插到指定位置，reorder_segments 用 ordered_ids 全量重排，move_segment 用 to_index 单段移动；删除段后自动压缩 order。create_segments / create_prompts 可一次提交 segments / prompts 数组批量新建，任一条失败整批回滚。批量最小形态：create_segments 顶层传 episode_id、segments、可选 rule_tokens；每项传 duration（1～10 整数秒）、intro、storyboard、dialogue、refs、position；no 可省略，refs 是段级素材编号，参考槽位属于提示词。create_segments 不要求 rules_token，rule_tokens 只在项目有转分镜创作前必读规则时必填。create_prompts 顶层传 segment_id、rules_token、可选 rule_tokens 和 prompts；每项传 pid、intro、prompt、refs、slots；slots 写 {"Picture 1": "素材编号"} 或 {"Audio 1": "素材编号"}，槽位素材自动补进 refs；rules_token 必有，rule_tokens 按写提示词创作前必读规则是否必填。create_segments / create_prompts 都把凭证放顶层，不放进数组项。最小示例：create_segments={"action":"create_segments","episode_id":"<episode_id>","rule_tokens":["<rule_token>"],"segments":[{"duration":5,"intro":"S01","storyboard":"正文","refs":[]}]}；create_prompts={"action":"create_prompts","rules_token":"<rules_token>","rule_tokens":["<rule_token>"],"segment_id":"<segment_id>","prompts":[{"pid":"A","prompt":"正文","slots":{"Picture 1":"<asset_id>"}}]}。delete_segment 不带 force 且仍有提示词或视频时返回 REFERENCED；带 force 会软删除该段全部提示词、解除素材需求和时间线关联，再软删除分镜段，生成的视频素材和对象存储文件不删除；删除分镜段和提示词不需要 rules_token 或 rule_tokens。批量删除用 delete_segments（segment_ids）、delete_prompts（prompt_ids）和 delete_prompt_videos（prompt_ids），一次最多 100 条，force 统一作用于整批；逐条执行，返回 deleted、skipped、failed 和 count，单条失败不影响其他项；本轮新增的批量能力只覆盖删除，已有的批量新建 create_segments / create_prompts 保留，单条修改仍逐条调用。select_prompt 用 segment_id 加 prompt_id 或 pid 选择当前提示词，二者同时传时必须一致。submit_generation / generate_prompt 只接受单条提示词，传 prompt_id 即可，segment_id 可省略并由提示词归属自动定位；只传 segment_id 时使用该段当前选中提示词；MCP 不提供批量生成；默认等待审核结论（wait_seconds 默认 300 秒），审核不通过直接返回问题项，超时或 wait=false 时返回 reviewing 和 review_id，用 query_drama 的 prompt_review 资源或提示词 review 字段查询结果。审核通过自动入队；不通过返回原因，修改后重提；同一提示词累计审核两次，第三次不同内容直接生成；同一内容重复提交复用上次结果。返回里带 prompt_version，修改提示词时用最新 version。提素材需求用 create_asset_request：写剧本、导演设计、转分镜都可先登记需求，可传 segment_id 挂到分镜段，也可只传 project_id 建项目级需求；早期阶段 slot 可暂不填，到写提示词时再链接。写提示词时可传 segment_id + prompt_ids + slot 新建需求，占位素材会直接写入目标提示词槽位；也可用 link_asset_request 把未响应需求链接到 prompt_id 并指定 slot。slot 用 Picture 1～4 或 Audio 1～9，另需 type、cat1、need、desc；name 选填（默认 need），owner 按素材类型填角色名；图片类必须填 gen_prompt，声音可选。需求创建后会先生成一条无文件占位素材，等用户上传文件或关联已有素材；未响应时提示词引用的是占位素材，生成前会提示素材没有文件，不要编造参考图。已有需求可用 update_asset_request 改说明、cancel_asset_request 取消、delete_asset_request 硬删除；写提示词前可先按 project_id 和 status=pending 查询未响应需求。upload_document 按本机 .md 文件路径整篇替换文档、提示词或知识条目，旧内容自动存成历史版本；只支持 .md，文件不超过 200KB、正文不超过 50000 字，自动识别 UTF-8/GB18030。分镜段改动后要同步分镜稿正文时用 sync_storyboard，传 document_id、content、version、revision，整篇替换正文并把文档快照对齐当前分镜段；传入 segment_snapshot 会先核对，不一致返回 STORYBOARD_SYNC_CONFLICT。replace_asset_file 按本机 png/jpg/wav/mp3 路径替换素材文件，素材编号和现有引用不变。文档写操作只返回成功摘要，保存版本时可能附带交付前检查文档。',
     'inputSchema': WRITE_SCHEMA, 'annotations': {'readOnlyHint': False}},
]


class Bridge:
    def __init__(self, config):
        self.base = 'http://%s:%s' % (
            '127.0.0.1' if config['app']['host'] == 'localhost' else config['app']['host'],
            config['app']['port'])
        self.token = None
        # 提交审核默认等待结论；桥接超时覆盖 600 秒等待上限，避免等待中被误判为后端不可用。
        self.http = httpx.Client(base_url=self.base, timeout=max(30.0, 630.0))

    def control_token(self):
        if self.token:
            return self.token
        response = self.http.get('/api/bootstrap')
        response.raise_for_status()
        self.token = response.json()['token']
        return self.token

    def call_backend(self, path, payload):
        try:
            response = self.http.post(path, json=payload,
                                      headers={'x-control-token': self.control_token()})
        except httpx.HTTPError:
            return {'isError': True, 'error': {'code': 'BACKEND_UNAVAILABLE',
                                               'message': '本机控制服务未运行或读取超时', 'retryable': True}}
        if response.status_code == 403:
            self.token = None
            try:
                response = self.http.post(path, json=payload,
                                          headers={'x-control-token': self.control_token()})
            except httpx.HTTPError:
                return {'isError': True, 'error': {'code': 'BACKEND_UNAVAILABLE',
                                                   'message': '本机控制服务未运行或读取超时',
                                                   'retryable': True}}
        if response.status_code != 200:
            return {'isError': True, 'error': {'code': 'INTERNAL_ERROR',
                                               'message': '控制服务返回错误状态 ' + str(response.status_code),
                                               'retryable': True}}
        return response.json()

    def tool_call(self, name, arguments):
        if name == 'skill':
            return self.call_backend('/api/drama-mcp/skill', arguments)
        if name == 'query_drama':
            return self.call_backend('/api/drama-mcp/query', arguments)
        if name == 'write_drama':
            return self.call_backend('/api/drama-mcp/write', arguments)
        return {'isError': True, 'error': {'code': 'INVALID_ARGUMENT', 'message': '未知工具',
                                           'retryable': False}}


def reply(message_id, result):
    return {'jsonrpc': '2.0', 'id': message_id, 'result': result}


def failure(message_id, code, message):
    return {'jsonrpc': '2.0', 'id': message_id, 'error': {'code': code, 'message': message}}


def handle(bridge, message):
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
        result = bridge.tool_call(params.get('name'), params.get('arguments') or {})
        return reply(message_id, {'content': [{'type': 'text', 'text': json.dumps(result, ensure_ascii=False)}],
                                  'isError': bool(result.get('isError'))})
    if message_id is None:
        return None
    return failure(message_id, -32601, '不支持的 MCP 方法：' + str(method))


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument('--config')
    args = parser.parse_args(argv)
    bridge = Bridge(load(args.config, False))
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            sys.stdout.write(json.dumps(failure(None, -32700, 'JSON 解析失败')) + '\n')
            sys.stdout.flush()
            continue
        try:
            response = handle(bridge, message)
        except Exception:
            response = failure(message.get('id'), -32603, '内部错误')
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + '\n')
            sys.stdout.flush()
    return 0


if __name__ == '__main__':
    os.environ.setdefault('PYTHONIOENCODING', 'utf-8')
    raise SystemExit(main())
