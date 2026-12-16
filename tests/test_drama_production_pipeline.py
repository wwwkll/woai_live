from io import BytesIO
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import RLock
from types import SimpleNamespace
import wave

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.database import Base, Database, Entity
from backend.drama.mcp_api import create_router
from backend.drama.pipeline_camera import attach_camera_image, save_camera_plan
from backend.drama.pipeline_production import IMAGE_CHECKS, document_body, enforce_image_preflight, structured
from backend.drama.pipeline_runs import DirectorRuns, repaired_design
from backend.drama.queue import DramaQueue
from backend.drama.service import DramaError, DramaService
from backend.drama.stage_review import StageReviewService, create_router as create_stage_review_router


def review_result(task, *, issue=None, reason='经过样本核对'):
    """按任务的条款编号清单逐条给结论；issue 指定要报问题的条款号。

    每条款带自己的依据编号，避免同一句依据重复出现在全部条款里。
    """
    numbers = task['clause'].get('numbers') or []
    clauses, issues = [], []
    for number in numbers:
        flagged = issue is not None and number == issue
        clauses.append({'number': number, 'verdict': 'issues' if flagged else 'pass',
                        'reason': f'{reason}（条款 {number}）'})
        if flagged:
            issues.append({'clause': number, 'location': 'S01 1帧', 'evidence': '截图描述漏台阶',
                           'change': '核实后补记'})
    return {'clause': task['clause']['number'], 'verdict': 'issues' if issues else 'pass',
            'reason': reason, 'issues': issues, 'clauses': clauses}


def test_storyboard_revisions_keep_original_review_and_split_only_the_failed_scope():
    runs = DirectorRuns(SimpleNamespace(db=None), {})
    failed = {'state': 'running', 'phase': 'production_revision', 'scope': {'start': 4, 'end': 12},
              'error': '格式退回', 'agent': 'original'}
    previous_review = {'state': 'received', 'phase': 'production_review', 'receipt': {'id': 'review-1'}}
    next_batch = {'state': 'ready', 'phase': 'production_revision', 'scope': {'start': 12, 'end': 16}}
    run = {'production_stage': 'storyboard', 'tasks': [previous_review, failed, next_batch],
           'steps': {'production': {'name': '转分镜', 'outputs': ['分镜稿']}}, 'agents': {'production': 'original'}}
    runs._split_failed_revision(run)
    assert run['tasks'][0] == previous_review and run['tasks'][1]['state'] == 'unused'
    posted = run['tasks'][2:4]
    assert [task['scope'] for task in posted] == [{'start': 4, 'end': 8}, {'start': 8, 'end': 12}]
    assert all(task['agent'] == 'original' for task in posted)
    assert run['tasks'][4] == next_batch

    rows = [{'制作交接': [{'类别': '声音', '事项': '风声', '状态': '旧'}, {'类别': '制作', '事项': '风声', '状态': '旧'}]}]
    final = repaired_design({'changes': [{'batch': 1, 'path': ['制作交接', {'类别': '声音', '事项': '风声'}, '状态'],
                                         'value': '已核对'}]}, rows)
    assert [row['状态'] for row in final[0]['制作交接']] == ['已核对', '旧']


@pytest.mark.parametrize('with_white_model', [False, True])
def test_production_writes_storyboard_and_generation_plan_and_waits_for_confirmed_images(with_white_model, monkeypatch):
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    service = SimpleNamespace(db=database, config={}, store=SimpleNamespace(get=lambda key: BytesIO(b'actual-image-bytes')))
    drama = DramaService(service)
    monkeypatch.setattr(DramaService, 'asset_media_info', lambda self, row: {'width': 16, 'height': 9})
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '隔离试验'}, id='p')
        database.add(db, 'drama_episode', {'no': 1}, id='e', parent='p')
        database.add(db, 'drama_source_document', {'revision': 1, 'line_count': 5,
                                                   'body': '开场\n登山\n遇见\n致意\n结束'}, id='source', parent='p')
        director = [{'正式导演设计': {'一_逐段连续拍法': [{'设计单元': [{'单元编号': '单元01'}]}]}}]
        for doc_id, kind, body in [('director', 'director_design', document_body('正式导演设计', director)),
                                   ('world', 'world', '已整理山顶记录')]:
            database.add(db, 'drama_document', {'project_id': 'p', 'episode_id': 'e', 'type': kind,
                                                'revision': 1, 'draft': body}, id=doc_id, parent='e')
        drama.save_physical_world_check(db, 'e', {'director_id': 'director', 'world_id': 'world',
                                                 'checks': {key: {'result': 'passed', 'evidence': '隔离样本'}
                                                            for key in drama.PHYSICAL_CHECKS}})
        site = drama.save_asset_profile(db, 'p', {'name': '山顶', 'type': '场地', 'description': '草坡'})
        site_state = drama.save_asset_state(db, 'p', {'profile_id': site['id'], 'description': '草坡开放'})
        titles = ('小说正文转剧本', '小说正文转剧本审核', '导演设计转分镜', '分镜稿最后检查',
                  '生图规划判定', '场景分档', '短剧 H3 提示词与工作流', '视频提示词最后检查',
                  '主提示词', '白模建模', '生图提示词审核', '生图成品审核')
        for title in titles:
            database.add(db, 'drama_knowledge_item', {'kind': 'rule', 'title': title,
                                                     'body': '# 规则\n\n## 2.1 样本核对\n对照采用稿。'})
        rules_dir = Path(__file__).resolve().parents[1] / 'doc/版本/v1.6.2/生图流程/正式提示词'
        for title in ('白模建模审核', '生图白模与摆位审核'):
            database.add(db, 'drama_knowledge_item', {'kind': 'rule', 'title': title,
                                                     'body': (rules_dir / f'{title}.md').read_text(encoding='utf-8')})
        database.add(db, 'drama_knowledge_item', {'kind': 'rule', 'type': 'skill', 'title': '编剧样本 Skill',
                                                  'body': '编剧用正文', 'stage_scope': ['写剧本'],
                                                  'files': [{'name': 'examples.md', 'content': '具体样例'}]}, id='script-skill')
    def queue_images(*, request_ids):
        with database.transaction() as db:
            for request_id in request_ids:
                row = db.get(Entity, request_id)
                database.change(row, {**row.data, 'generation_status': 'queued'})
        return {'submitted': request_ids, 'accepted': len(request_ids), 'skipped': []}

    queue = SimpleNamespace(config={'enabled': True}, image_result_hooks=set(), submit_images=queue_images)
    app = FastAPI()
    app.include_router(create_router(service, queue=queue))
    base = '/api/drama-mcp/director-run/'
    common = {'project_id': 'p', 'episode_id': 'e', 'conversation': 'native-chat'}
    storyboard_result = {'首部': {'采用导演': '导演稿 1'}, '场': [{'场号': '场01', '组': [{'组号': 'G01',
        '镜': [{'镜号': 'S01', '采用秒数': '14秒（估算）', '画面摄影': '远景', '镜内过程': '沿山路登顶',
               '导演场段或单元原编号': '单元01'}]}]}], '二_制作交接': []}
    camera = {'profile_id': site['id'], 'state_id': site_state['id'], 'camera_id': 'top-east'}

    with TestClient(app) as client:
        def start(stage, **args):
            return client.post(base + 'start', json={**common, 'stage': stage, 'request_id': stage, **args}).json()['data']

        def run(stage, *, missing_materials=False, **args):
            nonlocal white_capture
            run_id = start(stage, **args)['run_id']

            def call(action, **fields):
                reply = client.post(f'{base}{run_id}/{action}', json={**common, **fields}).json()
                assert reply.get('ok'), reply
                return reply['data']

            def reject(action, code, **fields):
                reply = client.post(f'{base}{run_id}/{action}', json={**common, **fields}).json()
                assert reply.get('isError') and reply['error']['code'] == code, reply

            authors, reviewers = set(), set()
            reported_issue = False
            while (view := call('snapshot'))['status'] == 'running':
                task = call('claim', task_id=view['active'][0]['task_id'])
                material_scope = {'task_id': task['task_id'], 'agent': task['agent']}
                if task['phase'] == 'production_evidence_review':
                    reviewers.add(task['agent'])
                    assert task['scope']['capture_ids'] == [white_capture['id']]
                    assert task['media_count'] == 1
                    assert call('evidence', task_id=task['task_id'])[0]['name'] == 'white-reference'
                    received = call('material', material_id='asset:white-reference', **material_scope)
                    assert received['media'][0]['data'] == 'YWN0dWFsLWltYWdlLWJ5dGVz'
                    reject('material', 'NOT_FOUND', material_id='asset:added-reference', **material_scope)
                    model = call('material', material_id=f"model:{primary['id']}", **material_scope)
                    assert '室外台阶' in model['content']
                    chain = call('material', material_id=f"model:{layout['id']}", view_model=True, **material_scope)
                    assert len(chain['model_chain']) == 2 and chain['model_chain'][0]['objects'][0]['name'] == '室外台阶'
                    issue = None
                    if not reported_issue and task['scope']['kind'] == 'capture':
                        reported_issue = True
                        issue = (task['clause'].get('numbers') or [task['clause']['number']])[0]
                    result = review_result(task, issue=issue, reason='版本和截图均已核对')
                elif task['phase'] == 'production_evidence_release':
                    assert task['agent'] in authors and len(task['issues']) == 1
                    candidate = task['candidate']
                    candidate['requests'][0]['生成前检查表']['可见面与机位高度']['evidence'] = '台阶可见，机位在坡下'
                    result = {'candidate': candidate, 'resolutions': {task['issues'][0]['id']: '已打开实际截图，补记台阶'},
                              'self_checked': True}
                    reject('submit', 'SCOPE_MISMATCH', task_id=task['task_id'], agent=next(iter(reviewers)), result=result)
                    reject('submit', 'INVALID_ARGUMENT', **material_scope, result={**result, 'self_checked': False})
                    with database.transaction() as db:
                        white_capture = drama.register_white_model_capture(db, scene_id, {**white_capture,
                            'description': '草坡及台阶，机位在坡下', 'asset_id': 'white-reference'})
                    candidate['requests'][0]['references'][0]['white_model_capture_id'] = white_capture['id']
                elif task['phase'] == 'production_review':
                    reviewers.add(task['agent'])
                    if stage == 'image_prepare':
                        assert task['candidate']['requests'] and task.get('rules')
                    if stage == 'image_review' and task.get('media_count'):
                        blocks = call('evidence', task_id=task['task_id'])
                        names = [frame_asset_id, 'white-reference'] if with_white_model else [frame_asset_id]
                        assert blocks == [{'type': 'image', 'name': name, 'mediaType': 'image/png',
                                           'data': 'YWN0dWFsLWltYWdlLWJ5dGVz'} for name in names]
                    result = review_result(task, reason='经过样本核对')
                elif task['phase'] == 'production_release':
                    authors.add(task['agent'])
                    candidate = {'approved': [image_request_id], 'waiting': []} if stage == 'image_review' else task['candidate']
                    result = {'candidate': candidate, 'resolutions': {}, 'self_checked': True}
                elif stage == 'script':
                    authors.add(task['agent'])
                    scope = task['scope']
                    assert task['inputs']['source']['start'] == scope['start']
                    if scope['start'] == 1:
                        assert call('material', material_id='source', start=2, end=3, **material_scope)['content'] == '登山\n遇见'
                        assert call('material', material_id='skill:script-skill', file='examples.md', **material_scope)['content'] == '具体样例'
                        reject('material', 'INVALID_ARGUMENT', material_id='source', start=5, end=6, **material_scope)
                        reject('material', 'SCOPE_MISMATCH', material_id='source', task_id=task['task_id'], agent='other-agent')
                    result = {'script': task['inputs']['source']['content'], 'start': scope['start'], 'end': scope['end'],
                              'episode_complete': scope['end'] >= 3, 'handoff': {'本集末态': '到达山顶'}}
                elif stage == 'storyboard':
                    authors.add(task['agent'])
                    assert task['scope']['units'] == ['单元01']
                    result = storyboard_result
                elif stage == 'video_prompt':
                    authors.add(task['agent'])
                    assert task['inputs']['first_picture'] == frame_asset_id
                    result = {'prompt': 'Start from Picture 1.', 'slots': {'ref_image_1': frame_asset_id}, 'refs': []}
                elif stage == 'image_prepare':
                    authors.add(task['agent'])
                    result = ({'requests': [], 'waiting': [{'segment_id': segments[1],
                                                           'scope': 'S01',
                                                           'shot': 'S01',
                                                           'reason': '缺白模截图'}]}
                              if missing_materials else {
                              'requests': [{'segment_id': segments[0], 'type': '场景', 'cat1': '场景',
                                            'need': '峰顶远景', 'desc': '峰顶远景', 'gen_prompt': '峰顶远景',
                                            'gen_mode': 'text_to_image', 'image_no': 'peak-1', 'shot': 'S01', 'camera': camera,
                                            '图号绑定表': [], '生成前检查表': {
                                                key: {'result': 'passed', 'evidence': '样本实际核对'} for key in IMAGE_CHECKS},
                                            '路线记录': {'category': 'G', 'world_tier': '短暂场景',
                                                         'skill': '独立生图', 'reason': '无跨镜视角约束'}}],
                              'waiting': []})
                    if not missing_materials:
                        if with_white_model:
                            request = result['requests'][0]
                            request.update(gen_prompt='按图1的构造制作峰顶远景', gen_mode='reference_to_image', frame=1,
                                           references=[{'asset_id': 'white-reference', 'purpose': '白模截图',
                                                        'white_model_capture_id': white_capture['id']}])
                            request['图号绑定表'] = [{'number': 1, 'order': 1, 'asset_id': 'white-reference',
                                                   'purpose': '白模截图', 'version': white_capture['image']['asset_version']}]
                            request['路线记录']['category'] = 'A'
                            with monkeypatch.context() as missing_file:
                                def unavailable(key):
                                    raise FileNotFoundError(key)
                                missing_file.setattr(service.store, 'get', unavailable)
                                reject('submit', 'REFERENCE_FILE_MISSING', **material_scope, result=result)
                            wrong_version = {**request, '图号绑定表': [{**request['图号绑定表'][0], 'version': 999}]}
                            reject('submit', 'BINDING_VERSION_STALE', **material_scope,
                                   result={**result, 'requests': [wrong_version]})
                            wrong_order = {**request, '图号绑定表': [{**request['图号绑定表'][0], 'order': 2}]}
                            reject('submit', 'BINDING_ORDER', **material_scope,
                                   result={**result, 'requests': [wrong_order]})
                        for key, code in (('图号绑定表', 'BINDING_TABLE_MISSING'),
                                          ('生成前检查表', 'CHECKLIST_MISSING'),
                                          ('路线记录', 'ROUTE_MISSING')):
                            incomplete = {**result, 'requests': [{name: value for name, value in result['requests'][0].items()
                                                                 if name != key}]}
                            reject('submit', code, **material_scope, result=incomplete)
                        assert call('snapshot')['receipts'] == []
                else:
                    authors.add(task['agent'])
                    assert task['inputs']['shot_manifest'] == [{'scene': '场01', 'shot': 'S01', 'source_duration': 14}]
                    profile = task['inputs']['scene_profiles'][0]
                    assert profile['profile_id'] == site['id']
                    assert any(state['id'] == site_state['id'] for state in profile['states'].values())
                    result = {'本集素材规划表': [{'镜号': 'S01', '机位': '峰顶远景'}], '复用关系': [], '待生成素材': [],
                              '机位档案': [{**camera, 'position': '坡下', 'view': '远景', 'direction': '朝山顶', 'angle_group': '峰顶远景'}],
                              '生成段': [{'scene': '场01', 'duration': end - start,
                                         'shot_coverage': [{'shot': 'S01', 'start': start, 'end': end}]}
                                        for start, end in [(0, 8), (8, 14)]]}
                call('submit', task_id=task['task_id'], agent=task['agent'], result=result)

            assert view['status'] == 'released'
            assert len(authors) == 1 and not authors & reviewers
            return view

        white_capture = None
        script = run('script', source_document_id='source', start=1, end=5)
        assert 'script' in script['documents']
        storyboard = run('storyboard')['documents']['storyboard']['id']
        plan = run('image_plan', storyboard_document_id=storyboard)['documents']['image_plan']
        segments = plan['segments']
        assert len(segments) == 2
        with database.transaction() as db:
            assert drama.production_handoff(db.get(Entity, storyboard))['empty']
            assert db.get(Entity, segments[1]).data['shot_coverage'] == [
                {'shot': 'S01', 'start': 8, 'end': 14, 'source_duration': 14}]
            segment = db.get(Entity, segments[1])
            database.change(segment, {**segment.data, 'shot_routes': [{'shot': 'S01', 'category': 'A'}]})
            with pytest.raises(DramaError) as missing_capture:
                drama.check_image_handoff(db, {'project_id': 'p', 'segment_ids': [segment.id], 'shot': '',
                                               'frame': 1, 'document_id': storyboard}, segment, [], [])
            assert missing_capture.value.code == 'WHITE_MODEL_CHECK_REQUIRED'
            if with_white_model:
                scene_id = segment.data['scene_id']
                model_fields = {'model_version': 'v1', 'scene_state': '草坡开放', 'model': {'objects': [{'name': '室外台阶'}]}}
                primary = drama.register_white_model(db, scene_id, {**model_fields, 'model_id': '峰顶主白模',
                                                'evidence': '俯斜与侧视', 'approved_scope': ['峰顶远景']})
                layout = drama.register_white_model(db, scene_id, {**model_fields, 'model_id': '峰顶机位摆位', 'source_id': primary['id']})
                database.add(db, 'drama_asset', {'type': '场景', 'name': '摆位图', 'media_key': 'white.png',
                                                 'mime': 'image/png'}, status='active', parent='p', id='white-reference')
                white_capture = drama.register_white_model_capture(db, scene_id, {'segment_id': segments[0],
                    'white_model_id': layout['id'], 'approved_use': '峰顶远景', 'storyboard_id': storyboard,
                    'shot': 'S01', 'frame': 1, 'camera': '峰顶远景', 'description': '草坡及台阶', 'dimensions': [16, 9],
                    'checks': {'people': '空景', 'background': '坡面及台阶', 'props': '无道具'}, 'asset_id': 'white-reference'})
        waiting = start('video_prompt', storyboard_document_id=storyboard, segment_id=segments[0])
        # 取消关键帧人工确认后，仍未交付图片时才提示补图，不再要求先确认。
        assert waiting['status'] == 'waiting' and '段首关键帧' in waiting['missing'][0]
        pending = run('image_prepare', missing_materials=True, request_id='missing-materials', segment_id=segments[1],
                      storyboard_document_id=storyboard, image_plan_document_id=plan['id'])
        assert [item['phase'] for item in pending['receipts']] == ['production']
        generation = client.post('/api/drama-mcp/director-image-jobs', json={**common,
                                 'image_preparation_run_id': pending['run_id']}).json()['data']
        assert generation['status'] == 'waiting' and generation['missing'] == ['S01：缺白模截图']
        resume_url = f"{base}{pending['run_id']}/resume"
        assert client.post(resume_url, json=common).json()['data']['run_id'] == pending['run_id']
        with database.transaction() as db:
            database.add(db, 'drama_asset', {'type': '场景', 'name': '已补参考图', 'media_key': 'reference.png',
                                             'mime': 'image/png'}, parent='p', id='added-reference')
        resumed = client.post(resume_url, json=common).json()['data']
        assert resumed['status'] == 'running' and resumed['run_id'] != pending['run_id']
        assert resumed['active'][0]['agent'] == pending['receipts'][0]['agent']
        assert client.post(resume_url, json=common).json()['data']['run_id'] == resumed['run_id']
        prepared = run('image_prepare', storyboard_document_id=storyboard, image_plan_document_id=plan['id'])
        assert start('image_prepare', storyboard_document_id=storyboard,
                     image_plan_document_id=plan['id'])['receipts'] == prepared['receipts']
        image_request_id = prepared['documents']['image_requests'][0]
        phases = list(dict.fromkeys(item['phase'] for item in prepared['receipts']))
        evidence_phases = ['production_evidence_review', 'production_evidence_release'] if with_white_model else []
        assert phases == ['production', *evidence_phases, 'production_review', 'production_release']
        if with_white_model:
            with database.transaction() as db:
                image_request = db.get(Entity, image_request_id)
                preflight = enforce_image_preflight(db, image_request.data)
                assert preflight['white_model_captures'] == [white_capture['id']]
                assert preflight['生成前检查表']['可见面与机位高度']['evidence'] == '台阶可见，机位在坡下'
                actual = preflight['图号绑定表']
                with pytest.raises(DramaError, match='不一致'):
                    enforce_image_preflight(db, image_request.data, [{**actual[0], 'purpose': '替换'}])
        generation_scope = {**common, 'image_preparation_run_id': prepared['run_id']}
        jobs = client.post('/api/drama-mcp/director-image-jobs', json=generation_scope).json()['data']
        assert jobs['status'] == 'generating' and jobs['pending'] == [image_request_id]
        waiting = start('image_review', storyboard_document_id=storyboard, image_preparation_run_id=prepared['run_id'])
        assert waiting['status'] == 'waiting' and '实际生成成品' in waiting['missing'][0]
        with database.transaction() as db:
            image_request = db.get(Entity, image_request_id)
            frame_asset_id = image_request.data['asset_id']
            asset = db.get(Entity, frame_asset_id)
            database.change(asset, {**asset.data, 'media_key': 'test-frame.png', 'mime': 'image/png',
                                    'generation_job_id': 'image-job'}, 'active')
            references = ([{'asset_id': 'white-reference', 'media_key': 'white.png', 'mime': 'image/png', 'purpose': '白模截图',
                            'white_model_capture_id': white_capture['id']}]
                          if with_white_model else [])
            database.add(db, 'drama_job', {'request_id': image_request_id, 'references': references,
                                           'storyboard_id': storyboard,
                                           'results': [{'asset_id': frame_asset_id, 'media_key': 'test-frame.png'}]},
                         status='completed', id='image-job', parent='p')
            database.change(image_request, {**image_request.data, 'generation_job_id': 'image-job',
                                            'candidate_asset_id': frame_asset_id,
                                            'candidate_media_key': 'test-frame.png'}, 'uploaded')
        reviewed = run('image_review', storyboard_document_id=storyboard, image_preparation_run_id=prepared['run_id'])
        ready = client.post('/api/drama-mcp/director-image-events', json=generation_scope)
        assert 'text/event-stream' in ready.headers['content-type'] and '"status": "ready"' in ready.text
        repeat = start('image_review', request_id='same-image-new-call', storyboard_document_id=storyboard,
                       image_preparation_run_id=prepared['run_id'])
        assert repeat['run_id'] == reviewed['run_id'] and repeat['receipts'] == reviewed['receipts']
        frame = reviewed['documents']['keyframes'][0]
        assert frame['status'] == 'pending'
        assert frame['adopted_storyboard'] == {'document_id': storyboard, 'revision': 1}
        # 关键帧待确认也按已生效处理：开工预览不再因“未确认”拦视频提示词。
        preview = client.post(base + 'start', json={**common, 'stage': 'video_prompt', 'preview_only': True,
                                                   'request_id': 'video-pending-frame',
                                                   'storyboard_document_id': storyboard,
                                                   'segment_id': segments[0]}).json()['data']
        assert preview['missing'] == []
        with database.transaction() as db:
            drama.review_keyframe(db, segments[0], {'keyframe_id': frame['id'], 'status': 'confirmed'}, user_review=True)
            archive = db.get(Entity, site['id']).data['cameras'][camera['camera_id']]
            assert archive['images'][0]['asset_id'] == frame_asset_id
            assert archive['images'][0]['used_by'][0]['shot'] == 'S01'
        final = run('video_prompt', storyboard_document_id=storyboard, segment_id=segments[0])
        if with_white_model:
            with database.transaction() as db:
                drama.register_white_model(db, scene_id, {**model_fields, 'model_id': '峰顶主白模', 'model_version': 'v2',
                                             'evidence': '新侧视图', 'approved_scope': ['峰顶远景']})
                original = db.get(Entity, image_request_id).data
            failures = []
            local_queue = DramaQueue.__new__(DramaQueue)
            local_queue.service = service
            service.lock = RLock()
            local_queue.live_active = lambda: False
            local_queue.fail = lambda job_id, reason: failures.append((job_id, reason))
            local_queue.prepare_image({'id': 'isolated-job', 'request_id': image_request_id, 'project_id': 'p',
                                       'segment_id': segments[0], 'prompt_text': original['gen_prompt'],
                                       'references': references})
            assert failures == [('isolated-job', '准备失败：白模或摆位已改版，请重新拍照核对')]
        with database.transaction() as db:
            prompt = db.get(Entity, final['documents']['video_prompt']['id'])
            assert prompt.data['slots']['ref_image_1'] == frame_asset_id
            adopted = db.get(Entity, storyboard)
            database.change(adopted, {**adopted.data, 'revision': 2})
        waiting = start('video_prompt', request_id='video-after-storyboard-edit', storyboard_document_id=storyboard,
                        segment_id=segments[0])
        assert waiting['status'] == 'waiting' and waiting['missing']
    engine.dispose()


@pytest.fixture
def image_pipeline():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    service = SimpleNamespace(db=database, config={}, store=SimpleNamespace(get=lambda key: BytesIO(b'offline-image')))
    drama = DramaService(service)
    adopted = {'document_id': 'storyboard', 'revision': 1}
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '隔离样本'}, id='p')
        database.add(db, 'drama_episode', {'no': 1}, id='e', parent='p')
        for doc_id, kind, body, fields in [
            ('director', 'director_design', '导演稿', {}), ('world', 'world', '物理世界', {}),
            ('storyboard', 'storyboard', document_body('分镜稿', {'二_制作交接': []}), {}),
            ('plan', 'handover', document_body('本集素材规划表', {'本集素材规划表': [
                {'镜号': shot, '已有实图': '无'} for shot in ('S01', 'S02')], '复用关系': [], '待生成素材': []}),
             {'pipeline_stage': 'image_plan', 'adopted_storyboard': adopted}),
        ]:
            database.add(db, 'drama_document', {'project_id': 'p', 'episode_id': 'e', 'type': kind,
                                                'revision': 1, 'draft': body, **fields}, id=doc_id, parent='e')
        drama.save_physical_world_check(db, 'e', {'director_id': 'director', 'world_id': 'world',
            'checks': {key: {'result': 'passed', 'evidence': '样本'} for key in drama.PHYSICAL_CHECKS}})
        scene = drama.create_scene(db, 'e', {'no': 1, 'title': '样本场景'})
        segments = {shot: drama.create_segment(db, 'e', {'scene_id': scene['id'], 'duration': 5,
                            'shot_coverage': [{'shot': shot, 'start': 0, 'end': 5}]})['id'] for shot in ('S01', 'S02')}
        profile = drama.save_asset_profile(db, 'p', {'name': '山顶', 'type': '场地', 'description': '草坡'})
        site_state = drama.save_asset_state(db, 'p', {'profile_id': profile['id'], 'description': '草坡开放'})
        camera = {'profile_id': profile['id'], 'state_id': site_state['id'], 'camera_id': 'top-east'}
        save_camera_plan(drama, db, 'p', [{**camera, 'position': '坡下', 'view': '远景', 'direction': '朝山顶', 'angle_group': '东侧'}])
        plan = db.get(Entity, 'plan')
        database.change(plan, {**plan.data, 'cameras': [camera]})
        for title in ('主提示词', '白模建模', '生图提示词审核', '生图成品审核'):
            database.add(db, 'drama_knowledge_item', {'kind': 'rule', 'title': title,
                                                     'body': '# 规则\n\n## 2.1 样本核对\n对照采用稿。'})

    enqueued = []

    def queue_images(*, request_ids):
        enqueued.extend(request_ids)
        with database.transaction() as db:
            for request_id in request_ids:
                row = db.get(Entity, request_id)
                database.change(row, {**row.data, 'generation_status': 'queued'})
        return {'submitted': request_ids, 'skipped': []}

    def complete_image(request_id, name):
        with database.transaction() as db:
            request = db.get(Entity, request_id)
            asset_id = request.data['asset_id']
            key, job_id = f'{name}.png', f'job-{name}'
            asset = db.get(Entity, asset_id)
            database.change(asset, {**asset.data, 'media_key': key, 'mime': 'image/png', 'generation_job_id': job_id}, 'active')
            database.add(db, 'drama_job', {'request_id': request_id, 'storyboard_id': 'storyboard',
                                           'references': request.data['pipeline_preflight']['图号绑定表'],
                                           'results': [{'asset_id': asset_id, 'media_key': key}]},
                         status='completed', id=job_id, parent='p')
            database.change(request, {**request.data, 'generation_job_id': job_id, 'generation_status': 'collected',
                                      'candidate_asset_id': asset_id, 'candidate_media_key': key}, 'uploaded')

    queue = SimpleNamespace(config={'enabled': True}, image_result_hooks=set(), submit_images=queue_images)
    app = FastAPI()
    stage_reviews = StageReviewService(service)
    app.include_router(create_stage_review_router(service, stage_reviews))
    app.include_router(create_router(service, queue=queue, stage_reviews=stage_reviews))
    common = {'project_id': 'p', 'episode_id': 'e', 'conversation': 'native-chat', 'storyboard_document_id': 'storyboard'}
    base = '/api/drama-mcp'
    with TestClient(app) as client:
        def call(path, *, error=None, **fields):
            reply = client.post(f'{base}/{path}', json={**common, **fields}).json()
            if error:
                assert reply['error']['code'] == error, reply
                return
            assert reply.get('ok'), reply
            return reply['data']

        def start(stage, request_id, **fields):
            return call('director-run/start', stage=stage, request_id=request_id, **fields)

        def action(run, name, **fields):
            return call(f"director-run/{run['run_id']}/{name}", **fields)

        def claim(run):
            active = action(run, 'snapshot')['active'][0]
            return action(run, 'claim', task_id=active['task_id'])

        def submit(run, task, result, **fields):
            return action(run, 'submit', task_id=task['task_id'], **{'agent': task['agent'], 'result': result, **fields})

        def verdict(run, *, issue=False):
            task = claim(run)
            assert task['phase'] == 'production_review'
            numbers = task['clause'].get('numbers') or []
            receipt = submit(run, task, review_result(task, issue=(numbers or [None])[0] if issue else None,
                                                      reason='已核对'))
            return task, receipt

        def prepare(shots, *, waiting=None, run=None, reference=None):
            run = run or start('image_prepare', 'prepare', image_plan_document_id='plan')
            task = claim(run)
            original = task['agent']
            result = {'requests': [{'segment_id': segments[shot], 'shot': shot, 'frame': 1, 'image_no': shot,
                'type': '场景', 'cat1': '场景', 'need': '正式画面', 'desc': '山顶', 'gen_mode': 'text_to_image', 'gen_prompt': '山顶',
                'camera': camera,
                '图号绑定表': [], '生成前检查表': {name: {'result': 'passed', 'evidence': '已核对'} for name in IMAGE_CHECKS},
                '路线记录': {'category': 'G', 'world_tier': '四档', 'skill': '文生图', 'reason': '空场'}} for shot in shots],
                'waiting': waiting or []}
            if reference:
                asset_id, version = reference
                assert asset_id in {asset['id'] for asset in task['inputs']['available_assets']}
                result['requests'][0].update(gen_mode='reference_to_image', gen_prompt='按图1参考山顶',
                    references=[{'asset_id': asset_id, 'purpose': '场景参考'}],
                    图号绑定表=[{'number': 1, 'order': 1, 'asset_id': asset_id, 'version': version, 'purpose': '场景参考'}])
            submit(run, task, result)
            if shots:
                verdict(run)
                task = claim(run)
                submit(run, task, {'candidate': task['candidate'], 'self_checked': True, 'resolutions': {}})
            return action(run, 'snapshot'), original

        yield SimpleNamespace(db=database, start=start, action=action, claim=claim, submit=submit, prepare=prepare,
                              verdict=verdict, complete_image=complete_image, enqueued=enqueued, call=call,
                              segments=segments, camera=camera, drama=drama, queue=queue,
                              runs=stage_reviews.harness_reviews, client=client, stage_reviews=stage_reviews)
    engine.dispose()


@pytest.mark.parametrize('single_first', [False, True])
def test_overlapping_image_reviews_reuse_the_original_round_and_author(image_pipeline, single_first):
    pipe = image_pipeline
    prepared, author = pipe.prepare(['S01', 'S02'])
    first, second = prepared['documents']['image_requests']
    generation = {'image_preparation_run_id': prepared['run_id']}
    pipe.complete_image(first, 'first')
    pipe.complete_image(second, 'second')
    initial = pipe.start('image_review', 'initial', **generation, **({'image_request_id': first} if single_first else {}))
    overlap = pipe.start('image_review', 'overlap', **generation, **({} if single_first else {'image_request_id': first}))
    if single_first:
        assert [item['run_id'] for item in overlap['review_runs']] == [overlap['run_id'], initial['run_id']]
        task, _ = pipe.verdict(overlap)
        assert [item['request_id'] for item in task['candidate']['images']] == [second]
        assert [item['request_id'] for item in task['inputs']['comparison_images']] == [first]
    else:
        assert overlap['run_id'] == initial['run_id'] and overlap['active'] == initial['active']

    reviewer, audit_receipt = pipe.verdict(initial, issue=True)
    repair = pipe.claim(initial)
    assert repair['agent'] == author != reviewer['agent']
    checked = {'candidate': {'approved': [] if single_first else [second], 'waiting': [{'scope': 'S01', 'reason': '返修'}]},
               'resolutions': {repair['issues'][0]['id']: '重出后自检'}, 'self_checked': True}
    pipe.submit(initial, repair, checked, agent=reviewer['agent'], error='SCOPE_MISMATCH')
    pipe.submit(initial, repair, checked)
    assert pipe.action(initial, 'snapshot')['status'] == 'paused'
    pipe.complete_image(first, 'first-repaired')
    pipe.action(initial, 'resume')
    repair = pipe.claim(initial)
    assert repair['phase'] == 'production_release' and repair['agent'] == author
    assert [item['image']['media_key'] for item in repair['inputs']['replacement_images']] == ['first-repaired.png']
    result = {'candidate': {'approved': [first], 'waiting': []}, 'self_checked': True,
              'resolutions': {repair['issues'][0]['id']: '已复核修正后的实际成品'}}
    pipe.submit(initial, repair, {**result, 'self_checked': False}, error='INVALID_ARGUMENT')
    pipe.submit(initial, repair, result)
    finished = pipe.start('image_review', 'repeat-first', image_request_id=first, **generation)
    assert finished['run_id'] == initial['run_id'] and finished['status'] == 'released'
    assert [receipt for receipt in finished['receipts'] if receipt['phase'] == 'production_review'] == [audit_receipt]


def test_resume_partial_preparation_keeps_completed_generation_and_review(image_pipeline):
    pipe = image_pipeline
    missing = {'segment_id': pipe.segments['S02'], 'scope': 'S02', 'shot': 'S02', 'frame': 1, 'reason': '缺参考'}
    prepared, author = pipe.prepare(['S01'], waiting=[missing])
    first = prepared['documents']['image_requests'][0]
    generation = {'image_preparation_run_id': prepared['run_id']}
    assert pipe.action(prepared, 'resume')['run_id'] == prepared['run_id']
    assert pipe.call('director-image-jobs', **generation)['pending'] == [first]
    pipe.complete_image(first, 'first-ready')
    partial = pipe.call('director-image-jobs', **generation)
    assert partial['status'] == 'waiting' and partial['missing'] == ['S02：缺参考'] and partial['reviewable'] == [first]
    reviewed = pipe.start('image_review', 'first-review', **generation)
    _, receipt = pipe.verdict(reviewed)
    release = pipe.claim(reviewed)
    pipe.submit(reviewed, release, {'candidate': {'approved': [first], 'waiting': []}, 'resolutions': {}, 'self_checked': True})
    with pipe.db.transaction() as db:
        asset = pipe.db.add(db, 'drama_asset', {'type': '场景', 'name': '补齐的场景参考', 'mime': 'image/png',
                                               'media_key': 'supplied-reference.png'}, status='active', parent='p')
        reference = (asset.id, asset.version)
    resumed = pipe.action(prepared, 'resume')
    assert resumed['status'] == 'running' and resumed['run_id'] != prepared['run_id']
    assert pipe.action(prepared, 'resume')['run_id'] == resumed['run_id']
    task = pipe.claim(resumed)
    assert task['agent'] == author and task['inputs']['pending_preparation'] == [missing]
    assert [item['id'] for item in task['inputs']['segments']] == [pipe.segments['S02']]
    repeated = {'segment_id': pipe.segments['S02'], 'image_no': 'S01', 'shot': 'S02', 'frame': 1,
                'type': '场景', 'cat1': '场景', 'need': '画面', 'desc': '画面',
                'gen_mode': 'text_to_image', 'gen_prompt': '山顶', '图号绑定表': [],
                '生成前检查表': {name: {'result': 'passed', 'evidence': '已核对'} for name in IMAGE_CHECKS},
                '路线记录': {'category': 'G', 'world_tier': '四档', 'skill': '文生图', 'reason': '样本'}}
    pipe.submit(resumed, task, {'requests': [repeated], 'waiting': []},
                error='REQUEST_EXISTS')
    pipe.submit(resumed, task, {'requests': [{**repeated, 'image_no': '另一帧', 'frame': 2}],
                                'waiting': []}, error='FRAME_OUT_OF_RANGE')
    resumed, same_author = pipe.prepare(['S02'], run=resumed, reference=reference)
    assert same_author == author
    assert pipe.action(prepared, 'resume')['run_id'] == resumed['run_id']
    original, second = resumed['documents']['image_requests']
    assert original == first and not resumed['documents']['waiting']
    new_generation = {'image_preparation_run_id': resumed['run_id']}
    assert pipe.call('director-image-jobs', **new_generation)['pending'] == [second]
    assert pipe.enqueued == [first, second]
    pipe.complete_image(second, 'second-ready')
    both = pipe.start('image_review', 'both-review', **new_generation)
    assert both['review_runs'][1]['run_id'] == reviewed['run_id']
    assert receipt in both['review_runs'][1]['receipts']
    task, _ = pipe.verdict(both)
    assert [item['request_id'] for item in task['candidate']['images']] == [second]


@pytest.mark.parametrize('after_reference_change', [False, True])
def test_history_reuses_confirmed_frame_and_base_without_generation(image_pipeline, after_reference_change):
    pipe = image_pipeline
    with pipe.db.transaction() as db:
        pipe.db.add(db, 'drama_episode', {'no': 0}, id='prior', parent='p')
        pipe.db.add(db, 'drama_document', {'project_id': 'p', 'episode_id': 'prior', 'type': 'storyboard',
                     'revision': 1, 'draft': document_body('旧分镜', {'二_制作交接': []})}, id='old-storyboard', parent='prior')
        old_segment = pipe.db.add(db, 'drama_segment', {'shot_coverage': [{'shot': 'S09'}]}, id='old-segment', parent='prior')
        for key in ('historical', 'background'):
            pipe.db.add(db, 'drama_asset', {'type': '场景', 'name': key, 'mime': 'image/png', 'media_key': f'{key}.png'},
                        status='active', id=key, parent='p')
        frame = pipe.drama.publish_keyframe(db, old_segment.id, {'shot': 'S09', 'frame': 1, 'asset_id': 'historical',
                                                                 'document_id': 'old-storyboard'})
        pipe.drama.review_keyframe(db, old_segment.id, {'keyframe_id': frame['id'], 'status': 'confirmed'}, user_review=True)
        attach_camera_image(pipe.drama, db, 'p', pipe.camera, {'image': frame['image'], 'job_id': 'old-job', 'prompt': '旧成品'}, frame)
        background = pipe.drama._keyframe_asset(db, 'background', 'p')
        attach_camera_image(pipe.drama, db, 'p', pipe.camera, {'image': background, 'job_id': 'old-bg', 'prompt': '空景', 'purpose': '空景底图'})
        plate = pipe.db.add(db, 'drama_asset', {'type': '场景', 'name': '备选底图', 'mime': 'image/png', 'media_key': 'plate.png'},
                           status='active', id='plate', parent='p')
        original_reference = (plate.id, plate.version)

    if after_reference_change:
        initial, author = pipe.prepare(['S01'], reference=original_reference)
        with pipe.db.transaction() as db:
            pipe.drama.replace_asset_file(db, 'plate', {'key': 'new.png', 'checksum': 'new'}, 'image/png', 'new.png')
        prepared = pipe.action(initial, 'resume')
        assert prepared['active'][0]['agent'] == author
    else:
        prepared = pipe.start('image_prepare', 'reuse', image_plan_document_id='plan')
    task = pipe.claim(prepared)
    history = {item['kind']: item for item in task['inputs']['historical_images']}
    assert history['关键帧']['source_frame']['id'] == frame['id']
    adopted = [{**{key: entry[key] for key in ('asset_id', 'version', 'kind')},
                'camera': pipe.camera, 'segment_id': pipe.segments['S01'], 'shot': 'S01', 'frame': 1,
                'reason': '逐图核对机位与状态相符'} for entry in history.values()]
    if after_reference_change:
        wrong_purpose = [{**item, 'image_no': 'S01'} for item in adopted if item['kind'] == '空景底图']
        pipe.submit(prepared, task, {'requests': [], 'waiting': [], 'reused': wrong_purpose}, error='INVALID_ARGUMENT')
        adopted = [{**item, 'image_no': 'S01'} for item in adopted if item['kind'] == '关键帧']
    invalid = [{**adopted[0], 'version': 999}, *adopted[1:]]
    pipe.submit(prepared, task, {'requests': [], 'waiting': [], 'reused': invalid},
                error='REUSED_VERSION_STALE')
    pipe.submit(prepared, task, {'requests': [], 'waiting': [], 'reused': adopted})
    finished = pipe.action(prepared, 'snapshot')
    assert finished['documents']['image_requests'] == (initial['documents']['image_requests'] if after_reference_change else [])
    reused = finished['documents']['reused_keyframes'][0]
    assert reused['image']['asset_id'] == 'historical' and reused['reused_from']['id'] == frame['id']
    assert reused['status'] == 'pending' and reused['adopted_storyboard']['document_id'] == 'storyboard'
    generation = {'image_preparation_run_id': finished['run_id']}
    pipe.queue.config['enabled'] = False
    assert pipe.call('director-image-jobs', **generation)['status'] == 'ready'
    assert pipe.start('image_review', 'reuse-already-reviewed', **generation)['documents']['keyframes'] == [reused]
    assert pipe.enqueued == []
    with pipe.db.transaction() as db:
        plan = db.get(Entity, 'plan')
        rows = structured(plan.data['draft'])['本集素材规划表']
        assert rows[0]['是否生成'] == '复用' and rows[1]['已有实图'] == '无'
        if after_reference_change:
            assert '路线状态' not in rows[0] and rows[0]['图片记录']['S01']['最近回判时间']
            assert rows[0]['已有实图'] == ['historical']
        else:
            assert rows[0]['空机位'] == '已有可复用' and set(rows[0]['已有实图']) == {'historical', 'background'}
        assert plan.data['revision'] == 1


def test_reference_replacement_rechecks_only_affected_request_and_updates_original_plan(image_pipeline):
    pipe = image_pipeline
    with pipe.db.transaction() as db:
        asset = pipe.db.add(db, 'drama_asset', {'type': '场景', 'name': '底图', 'mime': 'image/png', 'media_key': 'old-plate.png'},
                            status='active', id='plate', parent='p')
        adopted = (asset.id, asset.version)
        attach_camera_image(pipe.drama, db, 'p', pipe.camera, {'image': pipe.drama._keyframe_asset(db, asset.id, 'p'),
                             'job_id': 'old-plate', 'prompt': '旧底图', 'purpose': '空景底图'})
    prepared, author = pipe.prepare(['S01', 'S02'], reference=adopted)
    first, second = prepared['documents']['image_requests']
    with pipe.db.transaction() as db:
        updated = pipe.drama.replace_asset_file(db, 'plate', {'key': 'new-plate.png', 'checksum': 'digest'}, 'image/png', 'new.png')
        profile = db.get(Entity, pipe.camera['profile_id'])
        archived = profile.data['cameras'][pipe.camera['camera_id']]['images'][0]
        assert archived['status'] == '已失效' and archived['media_key'] == 'old-plate.png'
        plan = structured(db.get(Entity, 'plan').data['draft'])
        assert plan['本集素材规划表'][0]['路线状态'] == '待回判'
        assert '路线状态' not in plan['本集素材规划表'][1]
    generation = {'image_preparation_run_id': prepared['run_id']}
    status = pipe.call('director-image-jobs', **generation)
    assert status['pending'] == [second] and pipe.enqueued == [second]
    assert status['missing'] == ['S01：参考资料已更新，待回判路线']
    resumed = pipe.action(prepared, 'resume')
    assert resumed['status'] == 'running' and resumed['active'][0]['agent'] == author
    task = pipe.claim(resumed)
    assert [item['id'] for item in task['inputs']['segments']] == [pipe.segments['S01']]
    revised, _ = pipe.prepare(['S01'], run=resumed, reference=('plate', updated['version']))
    assert revised['documents']['image_requests'] == [first, second]
    with pipe.db.transaction() as db:
        row = db.get(Entity, first)
        preflight = enforce_image_preflight(db, row.data)
        assert preflight['图号绑定表'][0]['media_key'] == 'new-plate.png'
        plan = structured(db.get(Entity, 'plan').data['draft'])
        assert '路线状态' not in plan['本集素材规划表'][0]
        assert plan['本集素材规划表'][0]['图片记录']['S01']['最近回判时间']
        assert plan['本集素材规划表'][0]['档位'] == '四档' and plan['本集素材规划表'][0]['是否生成'] == '参考生图'
    pipe.complete_image(second, 'unaffected-frame')
    generation = {'image_preparation_run_id': revised['run_id']}
    assert pipe.call('director-image-jobs', **generation)['pending'] == [first]
    assert pipe.enqueued == [second, first]
    pipe.complete_image(first, 'rechecked-frame')
    review = pipe.start('image_review', 'review-after-recheck', **generation)
    pipe.verdict(review)
    release = pipe.claim(review)
    pipe.submit(review, release, {'candidate': {'approved': [first, second], 'waiting': []}, 'resolutions': {}, 'self_checked': True})
    with pipe.db.transaction() as db:
        plan = structured(db.get(Entity, 'plan').data['draft'])
        assert plan['本集素材规划表'][0]['图片记录']['S01']['状态'] == '已完成'
        assert plan['本集素材规划表'][1]['图片记录']['S02']['状态'] == '已完成'


def test_stage_requires_opening_frame_when_confirmed_later_frame_is_present(image_pipeline):
    pipe = image_pipeline
    segment_id = pipe.segments['S01']
    with pipe.db.transaction() as db:
        segment = db.get(Entity, segment_id)
        pipe.db.change(segment, {**segment.data, 'shot_coverage': [{'shot': 'S01'}, {'shot': 'S02'}]})
        for title in ('短剧 H3 提示词与工作流', '视频提示词最后检查'):
            pipe.db.add(db, 'drama_knowledge_item', {'kind': 'rule', 'title': title, 'body': '# 规则\n\n## 2.1 核对\n采用版本。'})
        for asset in ('later', 'opening'):
            pipe.db.add(db, 'drama_asset', {'type': '场景', 'name': asset, 'media_key': f'{asset}.png',
                                            'mime': 'image/png'}, id=asset, status='active', parent='p')
        frame = pipe.drama.publish_keyframe(db, segment_id, {'shot': 'S02', 'asset_id': 'later', 'document_id': 'storyboard'})
        pipe.drama.review_keyframe(db, segment_id, {'keyframe_id': frame['id'], 'status': 'confirmed'}, user_review=True)
    waiting = pipe.start('video_prompt', 'missing-opening', segment_id=segment_id)
    assert waiting['status'] == 'waiting' and '段首' in waiting['missing'][0]
    with pipe.db.transaction() as db:
        frame = pipe.drama.publish_keyframe(db, segment_id, {'shot': 'S01', 'asset_id': 'opening', 'document_id': 'storyboard'})
        pipe.drama.review_keyframe(db, segment_id, {'keyframe_id': frame['id'], 'status': 'confirmed'}, user_review=True)
    opened = pipe.start('video_prompt', 'missing-opening', segment_id=segment_id)
    assert pipe.claim(opened)['inputs']['first_picture'] == 'opening'


def test_segments_advance_independently_and_finished_prompts_are_reused_after_materials_arrive(image_pipeline):
    pipe = image_pipeline
    first_segment, second_segment = pipe.segments['S01'], pipe.segments['S02']
    pipe.segments.update(S02=first_segment, S03=second_segment)
    with pipe.db.transaction() as db:
        for segment_id, shots in ((first_segment, ['S01', 'S02']), (second_segment, ['S03'])):
            segment = db.get(Entity, segment_id)
            pipe.db.change(segment, {**segment.data, 'shot_coverage': [{'shot': shot} for shot in shots]})
        for title in ('短剧 H3 提示词与工作流', '视频提示词最后检查'):
            pipe.db.add(db, 'drama_knowledge_item', {'kind': 'rule', 'title': title,
                                                    'body': '# 规则\n\n## 2.1 核对\n实际成品。'})
    pending = [{'segment_id': first_segment, 'shot': 'S02', 'frame': 1, 'scope': 'S02', 'reason': '缺尾镜参考'}]
    prepared, author = pipe.prepare(['S01', 'S03'], waiting=pending)
    opening, other = prepared['documents']['image_requests']
    delivery = prepared['documents']['batch_delivery']
    with TemporaryDirectory(prefix='woai-batch-test-') as folder:
        script = Path(folder) / f"{delivery['name']}.ps1"
        script.write_text(delivery['script'], encoding='ascii')
        preview = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                                  '-File', str(script)], check=True, capture_output=True, text=True, timeout=20)
    manifest = json.loads(preview.stdout)
    assert manifest['expected_request_ids'] == [opening, other] and manifest['image_preparation_run_id'] == prepared['run_id']
    assert str(opening) in delivery['instructions'] and '1 项等待' in delivery['instructions']
    pipe.call('director-image-jobs', image_preparation_run_id=prepared['run_id'], expected_request_ids=[other], error='CONFLICT')
    assert pipe.enqueued == []

    def finish_images(batch, entries, selected=None):
        for request_id, asset in entries:
            pipe.complete_image(request_id, asset)
        review = pipe.start('image_review', f"review-{entries[0][0]}", image_preparation_run_id=batch['run_id'],
                            **({'image_request_id': selected} if selected else {}))
        pipe.verdict(review)
        task = pipe.claim(review)
        pipe.submit(review, task, {'candidate': {'approved': [key for key, _ in entries], 'waiting': []},
                                  'resolutions': {}, 'self_checked': True})
        frames = pipe.action(review, 'snapshot')['documents']['keyframes']
        with pipe.db.transaction() as db:
            for frame in frames:
                pipe.drama.review_keyframe(db, frame['segment_id'], {'keyframe_id': frame['id'], 'status': 'confirmed'}, user_review=True)

    finish_images(prepared, [(opening, 'opening'), (other, 'other-segment')])
    waiting = pipe.start('video_prompt', 'first-before-tail', segment_id=first_segment)
    assert waiting['status'] == 'waiting' and waiting['missing'] == ['S02：缺尾镜参考']
    ready = pipe.start('video_prompt', 'second-before-tail', segment_id=second_segment)
    task = pipe.claim(ready)
    second_picture = task['inputs']['first_picture']
    pipe.submit(ready, task, {'prompt': '按本段确认画面起步', 'slots': {'ref_image_1': second_picture}, 'refs': [second_picture]})
    pipe.verdict(ready)
    task = pipe.claim(ready)
    pipe.submit(ready, task, {'candidate': task['candidate'], 'self_checked': True, 'resolutions': {}})
    finished = pipe.action(ready, 'snapshot')
    with pipe.db.transaction() as db:
        pipe.db.add(db, 'drama_asset', {'type': '场景', 'name': '尾镜参考', 'mime': 'image/png', 'media_key': 'tail-ref.png'},
                    id='tail-ref', parent='p', status='active')
    resumed = pipe.action(prepared, 'resume')
    assert resumed['active'][0]['agent'] == author
    supplemented, _ = pipe.prepare(['S02'], run=resumed, reference=('tail-ref', 1))
    tail = supplemented['documents']['image_requests'][-1]
    pipe.call('director-image-jobs', image_preparation_run_id=prepared['run_id'], expected_request_ids=[opening, other], error='CONFLICT')
    waiting = pipe.start('video_prompt', 'first-generated-request-only', segment_id=first_segment)
    assert waiting['status'] == 'waiting' and waiting['missing'] == ['S02第 1 帧尚未交付并确认']
    finish_images(supplemented, [(tail, 'tail')], selected=tail)
    first = pipe.start('video_prompt', 'first-after-tail', segment_id=first_segment)
    assert [item['shot'] for item in pipe.claim(first)['inputs']['confirmed_keyframes']] == ['S01', 'S02']
    reused = pipe.start('video_prompt', 'second-after-tail', segment_id=second_segment)
    assert reused['run_id'] == finished['run_id'] and reused['receipts'] == finished['receipts']


def test_new_scene_asset_only_rechecks_pending_shots_with_related_camera(image_pipeline):
    pipe = image_pipeline
    prepared, author = pipe.prepare(['S01', 'S02'])
    first, second = prepared['documents']['image_requests']
    with pipe.db.transaction() as db:
        unrelated = db.get(Entity, second)
        pipe.db.change(unrelated, {**unrelated.data, 'pipeline_camera': None})
        pipe.drama.create_asset(db, 'p', {'type': '场景', 'cat1': '场景', 'name': '新场地图', 'desc': '同状态新增参考',
            'mime': 'image/png', 'media_key': 'new-reference.png', 'profile_id': pipe.camera['profile_id'],
            'state_id': pipe.camera['state_id'], 'asset_purpose': '场景参考图'})
    generation = pipe.call('director-image-jobs', image_preparation_run_id=prepared['run_id'])
    assert generation['pending'] == [second] and pipe.enqueued == [second]
    resumed = pipe.action(prepared, 'resume')
    task = pipe.claim(resumed)
    assert task['agent'] == author and task['inputs']['recheck_requests']['S01']['id'] == first


def test_harness_review_handoff_shares_capacity_and_releases_with_original_author(image_pipeline):
    pipe = image_pipeline
    handoffs = []
    for name in ('first', 'second'):
        with pipe.db.transaction() as db:
            pipe.db.add(db, 'drama_document', {'project_id': 'p', 'episode_id': 'e', 'scope': 'episode', 'type': 'script', 'revision': 1,
                        'draft': '采用正文'}, id=name, parent='e')
            if name == 'first':
                pipe.db.add(db, 'drama_knowledge_item', {'kind': 'rule', 'title': '小说正文转剧本审核',
                    'body': '# 规则\n\n' + '\n\n'.join(f'## 2.{index} 检查\n核对稿件。' for index in range(1, 7))})
        target = {'project_id': 'p', 'episode_id': 'e', 'stage': '写剧本', 'document_id': name}
        request = pipe.client.post('/api/drama/stage-reviews/submit', json=target).json()['data']
        assert request['status'] == 'awaiting_harness'
        assert pipe.stage_reviews.jobs.empty()
        handoffs.append(pipe.start('adopted_review', name, review_request_id=request['review_request_id'],
                                  author_session_id=f'{name}-author'))
    first, second = handoffs
    # 无分段标记的规则整份一次审：每份交接各一个任务，两个审核员并行接单。
    assert len(first['active']) == 1 and len(second['active']) == 1
    pipe.verdict(first, issue=True)
    assert pipe.action(second, 'snapshot')['active']
    release = pipe.claim(first)
    assert release['agent'] == 'first-author' and release['phase'] == 'production_release'
    corrected = {'candidate': {'body': '修订后的采用正文'},
                 'resolutions': {issue['id']: '已核对并修正' for issue in release['issues']}, 'self_checked': True}
    pipe.submit(first, release, corrected, agent='another-author', error='SCOPE_MISMATCH')
    pipe.submit(first, release, corrected)
    with pipe.db.transaction() as db:
        duplicate = pipe.runs.handoff_review(db, {'project_id': 'p', 'episode_id': 'e', 'stage': '写剧本',
                                                 'document_id': 'first'}, submit=True)
    assert duplicate['status'] == 'released' and duplicate['run_id'] == first['run_id'] and duplicate['revision'] == 2


def test_standard_mcp_camera_updates_and_local_voice_reverb(image_pipeline):
    pipe = image_pipeline
    camera = {**pipe.camera, 'project_id': 'p'}
    with pipe.db.transaction() as db:
        pipe.db.add(db, 'drama_asset', {'type': '场景', 'name': '空景', 'media_key': 'background.png', 'mime': 'image/png'},
                    id='background', parent='p', status='active')
    pipe.call('write', action='save_camera_image', image_kind='空景底图', asset_id='background', **camera)
    changed = pipe.call('write', action='save_camera', camera_position='坡顶', **camera)
    assert changed['position'] == '坡顶' and changed['images'][0]['status'] == '已失效'
    retired = pipe.call('write', action='invalidate_camera', invalid_reason='取景废止', **camera)
    assert retired['status'] == '已失效'
    new_camera = {**camera, 'camera_id': 'new-camera'}
    pipe.call('write', action='save_camera', camera_position='坡顶', view='中景', direction='朝西', angle_group='西侧', **new_camera)
    pipe.call('write', action='save_camera_image', image_kind='空景底图', asset_id='background', **new_camera)
    inactive = pipe.call('write', action='invalidate_camera_image', image_kind='空景底图', asset_id='background',
                         invalid_reason='光向改变', **new_camera)
    assert inactive['status'] == '待出图' and inactive['images'][0]['invalid_reason'] == '光向改变'

    original = BytesIO()
    with wave.open(original, 'wb') as track:
        track.setparams((1, 2, 8000, 0, 'NONE', 'not compressed'))
        track.writeframes(b'\x00\x01\x00\xff' * 800)
    objects = {'voice.wav': original.getvalue()}
    store = pipe.drama.service.store
    store.get = lambda key: BytesIO(objects[key])

    def put(stream, limit):
        objects['new.wav'] = stream.read(limit)
        return {'key': 'new.wav', 'checksum': 'checksum', 'size': len(objects['new.wav'])}

    store.put = put
    with pipe.db.transaction() as db:
        profile = pipe.drama.save_asset_profile(db, 'p', {'name': '露西', 'type': '人物', 'description': '人物说明'})
        pipe.db.add(db, 'drama_asset', {'type': '声音', 'name': '本人原声', 'media_key': 'voice.wav', 'mime': 'audio/wav'},
                    id='voice', parent='p', status='active')
        pipe.drama.save_asset_state(db, 'p', {'profile_id': profile['id'], 'description': '初始状态',
                         'audio': [{'asset_id': 'voice', 'purpose': '本人原声', 'tone': '低声', 'occasion': '回忆'}]})
    voice = {'profile_id': profile['id'], 'asset_id': 'voice'}
    generated = pipe.call('write', action='render_voice_reverb', preset='light', **voice)
    assert generated['voice_reverb']['asset_id'] == 'voice' and objects['voice.wav'] == original.getvalue()
    with wave.open(BytesIO(objects['new.wav']), 'rb') as track:
        assert track.getnframes() > 1600
    linked = pipe.call('query', resource='voice_audio', profile_id=profile['id'])
    assert linked['originals'][0]['tone'] == '低声' and linked['reverb_tracks'][0]['asset']['id'] == generated['id']
    pipe.call('write', action='render_voice_reverb', profile_id=profile['id'], asset_id=generated['id'], error='NOT_FOUND')


def test_storyboard_whole_episode_and_full_review_overrides_are_recorded_and_shown():
    engine = create_engine('sqlite://', poolclass=StaticPool, connect_args={'check_same_thread': False})
    database = Database.__new__(Database)
    database.factory = sessionmaker(engine, expire_on_commit=False)
    database.runtime = None
    Base.metadata.create_all(engine)
    service = SimpleNamespace(db=database, config={}, store=SimpleNamespace(get=lambda key: BytesIO(b'')))
    drama = DramaService(service)
    director = [{'正式导演设计': {'一_逐段连续拍法': [{'设计单元': [{'单元编号': '单元01'}]}]}},
                {'正式导演设计': {'一_逐段连续拍法': [{'设计单元': [{'单元编号': '单元02'}]}]}}]
    marked = ('【全局说明段开始】\n## 1.1 任务\n通用说明。\n【全局说明段结束】\n'
              '【A段开始】\n## 2.1 范围\n审范围。\n【A段结束】\n'
              '【B段开始】\n## 3.1 画面\n审画面。\n【B段结束】')
    with database.transaction() as db:
        database.add(db, 'drama_project', {'name': '粒度试验'}, id='p')
        database.add(db, 'drama_episode', {'no': 1}, id='e', parent='p')
        for doc_id, kind, body in [('director', 'director_design', document_body('正式导演设计', director)),
                                   ('world', 'world', '已整理山顶记录')]:
            database.add(db, 'drama_document', {'project_id': 'p', 'episode_id': 'e', 'type': kind,
                                                'revision': 1, 'draft': body}, id=doc_id, parent='e')
        drama.save_physical_world_check(db, 'e', {'director_id': 'director', 'world_id': 'world',
                                                 'checks': {key: {'result': 'passed', 'evidence': '粒度样本'}
                                                            for key in drama.PHYSICAL_CHECKS}})
        database.add(db, 'drama_knowledge_item', {'kind': 'rule', 'title': '导演设计转分镜',
                                                  'body': '# 规则\n执行本项。'})
        database.add(db, 'drama_knowledge_item', {'kind': 'rule', 'title': '分镜稿最后检查', 'body': marked})
    stage_reviews = StageReviewService(service)
    app = FastAPI()
    app.include_router(create_router(service, stage_reviews=stage_reviews))
    base = '/api/drama-mcp/director-run/'
    common = {'project_id': 'p', 'episode_id': 'e', 'conversation': 'native-chat'}
    board = {'首部': {'采用导演': '导演稿 1'}, '场': [{'场号': '场01', '组': [{'组号': 'G01', '镜': [
        {'镜号': 'S01', '采用秒数': '5秒', '画面摄影': '远景', '镜内过程': '沿山路登顶',
         '导演场段或单元原编号': '单元01'},
        {'镜号': 'S02', '采用秒数': '5秒', '画面摄影': '近景', '镜内过程': '站定回望',
         '导演场段或单元原编号': '单元02'}]}]}], '二_制作交接': []}

    def board_batch(unit, shot):
        return {'首部': {'采用导演': '导演稿 1'}, '场': [{'场号': '场01', '组': [{'组号': f'G{shot[-2:]}', '镜': [
            {'镜号': shot, '采用秒数': '5秒', '画面摄影': '远景', '镜内过程': '按单元拍摄',
             '导演场段或单元原编号': unit}]}]}], '二_制作交接': []}

    with TestClient(app) as client:
        def start(request_id, **fields):
            reply = client.post(base + 'start', json={**common, 'stage': 'storyboard',
                                                      'request_id': request_id, **fields}).json()
            assert reply.get('ok'), reply
            return reply['data']

        def action(run_id, name, **fields):
            reply = client.post(f'{base}{run_id}/{name}', json={**common, **fields}).json()
            assert reply.get('ok'), reply
            return reply['data']

        whole = start('board-whole', write_granularity='whole_episode', review_granularity='full')
        assert whole['dispatch'] == {'write': 'whole_episode', 'review': 'full',
                                     'write_label': '整集', 'review_label': '全量'}
        assert whole['dispatch_text'] == '本次写作：整集；本次审核：全量'
        run_id = whole['run_id']
        task = action(run_id, 'claim', task_id=action(run_id, 'snapshot')['active'][0]['task_id'])
        assert task['phase'] == 'production' and task['scope']['whole_episode'] is True
        assert task['scope']['units'] == ['单元01', '单元02']
        # 整集任务拿到整份导演稿，而不是单场段。
        assert '单元01' in task['inputs']['director'] and '单元02' in task['inputs']['director']
        action(run_id, 'submit', task_id=task['task_id'], agent=task['agent'], result=board)
        reviewed = []
        while (view := action(run_id, 'snapshot'))['status'] == 'running':
            task = action(run_id, 'claim', task_id=view['active'][0]['task_id'])
            if task['phase'] == 'production_review':
                reviewed.append((task['clause']['number'], task['clause']['numbers']))
                action(run_id, 'submit', task_id=task['task_id'], agent=task['agent'],
                       result=review_result(task))
            else:
                action(run_id, 'submit', task_id=task['task_id'], agent=task['agent'],
                       result={'candidate': task['candidate'], 'resolutions': {}, 'self_checked': True})
        assert view['status'] == 'released'
        assert reviewed == [('全篇', ['2.1', '3.1'])]
        with database.transaction() as db:
            overview = stage_reviews.harness_reviews.console_overview(db, 'p', 'native-chat')
        whole_row = next(item for item in overview if item['run_id'] == run_id)
        assert whole_row['dispatch_text'] == '本次写作：整集；本次审核：全量'
        assert whole_row['dispatch'] == {'write': '整集', 'review': '全量'}

        # 不传参数时沿用配置默认：逐场写作、按段审核。
        default = start('board-default')
        run_id = default['run_id']
        assert default['dispatch_text'] == '本次写作：逐场；本次审核：按段'
        for units, result in ((['单元01'], board_batch('单元01', 'S01')),
                              (['单元02'], board_batch('单元02', 'S02'))):
            task = action(run_id, 'claim', task_id=action(run_id, 'snapshot')['active'][0]['task_id'])
            assert task['phase'] == 'production' and task['scope']['units'] == units
            action(run_id, 'submit', task_id=task['task_id'], agent=task['agent'], result=result)
        segments = []
        while len(segments) < 2:
            view = action(run_id, 'snapshot')
            task = action(run_id, 'claim', task_id=view['active'][0]['task_id'])
            assert task['phase'] == 'production_review'
            segments.append((task['clause']['number'], task['clause']['numbers']))
            action(run_id, 'submit', task_id=task['task_id'], agent=task['agent'],
                   result=review_result(task))
        assert segments == [('A', ['2.1']), ('B', ['3.1'])]
    engine.dispose()


def test_image_prepare_check_aggregates_handoff_errors_without_receiving(image_pipeline):
    """备图交稿预检走同一交稿校验：多处可判定错误一次返回，未收稿未写库。"""
    pipe = image_pipeline
    run = pipe.start('image_prepare', 'precheck-errors', image_plan_document_id='plan')

    def one(image_no, shot, frame):
        return {'segment_id': pipe.segments[shot], 'shot': shot, 'frame': frame,
                'image_no': image_no, 'type': '场景', 'cat1': '场景', 'need': '画面',
                'desc': '画面', 'gen_prompt': '画面', 'gen_mode': 'text_to_image',
                '图号绑定表': [],
                '生成前检查表': {name: {'result': 'passed', 'evidence': '已核对'}
                                for name in IMAGE_CHECKS},
                '路线记录': {'category': 'G', 'world_tier': '四档', 'skill': '文生图',
                             'reason': '空场'}}

    task = pipe.claim(run)
    assert task['phase'] == 'production'
    pipe.submit(run, task, {'requests': [one('ok-1', 'S01', 1)], 'waiting': []})
    # 沿生产审核推进到真正执行备图预检的交稿阶段（production_release）。
    target = None
    for _ in range(10):
        active = pipe.action(run, 'snapshot')['active']
        if not active:
            break
        task = pipe.claim(run)
        if task['phase'] in ('production_evidence_release', 'production_revision',
                             'production_release'):
            target = task
            break
        pipe.submit(run, task, review_result(task) if task['phase'] == 'production_review'
                    else {'candidate': task.get('candidate'), 'resolutions': {},
                          'self_checked': True})
    assert target is not None and target['phase'] == 'production_release'
    candidate = {'requests': [one('bad-frame', 'S01', 0)],
                 'waiting': [{'reason': '缺白模'},
                             {'segment_id': pipe.segments['S02'], 'shot': 'S02'}]}
    result = {'candidate': candidate, 'self_checked': True, 'resolutions': {}}
    before = pipe.action(run, 'snapshot')
    with pipe.db.transaction() as db:
        counts_before = (len(pipe.db.list(db, 'drama_asset_request')),
                         len(pipe.db.list(db, 'drama_job')))
    reply = pipe.client.post(
        '/api/drama-mcp/director-run/%s/check' % run['run_id'],
        json={'project_id': 'p', 'episode_id': 'e', 'conversation': 'native-chat',
              'task_id': target['task_id'], 'agent': target['agent'],
              'result': result}).json()
    assert reply.get('isError'), reply
    assert reply['error']['code'] == 'FRAME_INVALID'
    errors = reply['error']['errors']
    assert len(errors) >= 3
    assert {'FRAME_INVALID', 'WAITING_SEGMENT', 'WAITING_REASON'} <= {
        item['code'] for item in errors}
    after = pipe.action(run, 'snapshot')
    assert after['receipts'] == before['receipts']
    assert after['status'] == 'running'
    with pipe.db.transaction() as db:
        counts_after = (len(pipe.db.list(db, 'drama_asset_request')),
                        len(pipe.db.list(db, 'drama_job')))
    assert counts_before == counts_after == (0, 0)
