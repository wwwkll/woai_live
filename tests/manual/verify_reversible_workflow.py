"""在已运行后台以指定测试人物验收真实策划/上传/倒放；不启停服务、不启用素材。"""
import argparse
import json
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from backend.media import ffmpeg, probe


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--avatar-name', default='测试')
    parser.add_argument('--output', required=True)
    parser.add_argument('--base-url', default='http://127.0.0.1:8765')
    parser.add_argument('--with-lip-cache', action='store_true', help='额外测试本轮新建组的真实MuseTalk缓存')
    args = parser.parse_args()
    if args.avatar_name != '测试': raise ValueError('本用例只允许使用明确授权的“测试”数字人')
    out = Path(args.output).resolve()
    root = Path(__file__).resolve().parents[2]
    if not out.is_relative_to(root/'tests'/'.artifacts') or out.exists(): raise ValueError('须使用tests/.artifacts下全新验收目录')
    out.mkdir(parents=True)
    report = {'started': time.time(), 'results': [], 'created': {}, 'scope': '运行后台真实接口，测试人物；不启用视频，不改原有素材'}
    client = httpx.Client(base_url=args.base_url, timeout=60)
    token = client.get('/api/bootstrap').json()['token']
    client.headers['x-control-token'] = token

    def save(): (out/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    def api(path, method='GET', data=None, **kwargs):
        r = client.request(method, '/api'+path, json=data, **kwargs)
        if r.status_code >= 400: raise ValueError(f'{method} {path}: {r.status_code} {r.text[:1500]}')
        return r.json()
    def step(name, callback):
        try:
            value = callback()
            report['results'].append({'name': name, 'passed': True, 'detail': value})
            print(name+': PASS', flush=True)
            return value
        except Exception as exc:
            report['results'].append({'name': name, 'passed': False, 'error': str(exc)[:2000]})
            print(name+': FAIL '+str(exc)[:500], flush=True)
            raise
        finally: save()
    def check(condition, message):
        if not condition: raise ValueError(message)
    def detail(): return api('/planning/batches/'+report['created']['batch_id'])
    def current_card(): return next(c for c in detail()['cards'] if c['id']==report['created']['card_id'])
    def assets(): return api('/assets', params={'avatar_id': owner, 'page': 1})['items']
    def group(id): return next(g for g in api('/video-groups', params={'avatar_id': owner}) if g['id']==id)
    def upload(batch, id=None):
        id = id or uuid.uuid4().hex
        with (out/'upload.mp4').open('rb') as f:
            r = client.post('/api/import-batches/'+batch['batch_id']+'/items/'+id,
                            files={'file': ('功能验收.mp4', f, 'video/mp4')})
        check(r.status_code==200, r.text[:1500])
        row = r.json()
        check(row['status']!='failed', str(row.get('error')))
        report['created'].setdefault('asset_ids', []).append(row['id'])
        save()
        return row
    def import_batch():
        return api('/planning/cards/'+report['created']['card_id']+'/import-batch', 'POST',
                   headers={'Idempotency-Key': uuid.uuid4().hex})
    def wait_assets(ids, timeout=180):
        end = time.monotonic()+timeout
        while time.monotonic()<end:
            rows = [x['asset'] for x in detail()['assets'] if x['asset']['id'] in ids]
            bad = [r for r in rows if r.get('media_state')=='failed']
            if bad: raise ValueError('媒体处理失败：'+json.dumps(bad, ensure_ascii=False)[:1800])
            if len(rows)==len(ids) and all(r.get('media_state')=='ready' for r in rows): return rows
            time.sleep(2)
        raise ValueError('等待媒体处理超时')

    try:
        check(not api('/sessions/current').get('session'), '有活动直播，本次不停止直播')
        avatar = next(a for a in api('/avatars') if a['name']==args.avatar_name)
        owner = avatar['id']
        report['avatar'] = avatar
        baseline = api('/avatar', params={'avatar_id': owner})
        report['baseline_avatar'] = baseline
        poses = api('/pose-states', params={'avatar_id': owner})
        usable = [p for p in poses if p.get('reference')]
        check(len(usable)>=2, '至少需要两个已有参考姿态')
        start, end = usable[0], usable[1]
        source = next(a for a in assets() if a.get('object') and a.get('media_state')=='ready')
        report['source_asset_id'] = source['id']
        response = client.get('/api/objects/'+source['object']['checksum'])
        response.raise_for_status()
        (out/'source.mp4').write_bytes(response.content)
        subprocess.run([ffmpeg(), '-y', '-v', 'error', '-i', str(out/'source.mp4'), '-t', '2',
            '-vf', 'fps=25,scale=320:-2', '-an', '-c:v', 'libx264', str(out/'upload.mp4')], check=True, timeout=60)
        report['upload_metadata'] = probe(out/'upload.mp4')
        prefix = '功能验收-'+time.strftime('%m%d-%H%M%S')
        batch = step('新建独立策划批次', lambda: api('/planning/batches', 'POST', {
            'avatar_id': owner, 'title': prefix, 'requirements': '验证可反向衔接素材、正反独立描述及上传弱关联。',
            'pose_ids': [start['id'], end['id']], 'purposes': ['transition'], 'max_candidates': 1,
            'duration_min': 2, 'duration_max': 2}))
        report['created']['batch_id'] = batch['id']; save()
        text = (f'这是功能验收，请直接新增一条完整可确认的可反向衔接策略。名称以{prefix}开头。'
            f'起点是{start["name"]}（{start["id"]}），终点是{end["name"]}（{end["id"]}）。'
            '人物保持参考图既有外观、衣服、背景和机位，身体与手臂从起点平缓移到终点并停稳，反向平缓回位也成立。'
            '不臆测未说明的衣物道具细节。2秒，无对白、无音乐，purpose=transition、allow_speech=false。'
            'reversible=true，反向组名、中文说明、分类、情绪和reverse_allow_speech=false都要给出；只给正向完整FL2VA提示词。')
        api('/planning/batches/'+batch['id']+'/messages', 'POST', {'text': text, 'mode': 'auto'},
            headers={'Idempotency-Key': uuid.uuid4().hex})
        def model_result():
            deadline = time.monotonic()+180
            while time.monotonic()<deadline:
                result=detail()
                if result['batch']['status']!='working': break
                time.sleep(2)
            (out/'planning-result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
            check(result.get('job',{}).get('status')=='completed', str(result['batch'].get('error')))
            check(len(result['cards'])==1, '模型未生成一条策略')
            card=result['cards'][0]
            check(card['script'].get('reversible') and card['script'].get('reverse_description'), '缺少反向规划')
            report['created']['card_id']=card['id']
            return card
        card=step('真实模型生成可反向策略', model_result)
        card=step('确认策略', lambda: api('/planning/cards/'+card['id']+'/state','POST',{'version':card['version'],'action':'confirm'}))
        first_batch=step('准备双组上传', import_batch)
        report['created'].update(group_id=first_batch['group_id'],reverse_group_id=first_batch['reverse_group_id']);save()
        first=step('首次上传',lambda:upload(first_batch))
        step('同编号重复上传不新增',lambda:check(upload(first_batch,first['id'])['id']==first['id'],'重复创建'))
        def processed():
            rows=wait_assets([first['id'],first['reverse_asset_id']])
            check(all(not r.get('enabled') and not r.get('confirmed') for r in rows),'意外启用或确认')
            reverse=next(r for r in rows if r['id']==first['reverse_asset_id'])
            check(reverse['group_id']==first_batch['reverse_group_id'],'反向归组错误')
            check((reverse['start'],reverse['end'])==(first['end'],first['start']),'首尾未对调')
            check(reverse['object']['checksum']!=first['object']['checksum'],'反向未生成独立文件')
            return [{k:r.get(k) for k in ('id','media_state','lip_cache_state','reverse_state','group_id')} for r in rows]
        step('真实倒放处理及首尾归组',processed)
        def edits():
            for side,key in [('正向','group_id'),('反向','reverse_group_id')]:
                g=group(first_batch[key])
                api('/video-groups/'+g['id'],'PUT',{'avatar_id':owner,'name':prefix+side+'编辑保留',
                    'description':side+'人工编辑后独立保留的说明','category':'验收独立分类'})
            check(current_card()['script']==card['script'],'编辑视频组回写了策略')
        step('独立修改两组资料',edits)
        next_batch=step('编辑组后仍复用原关联',import_batch)
        check(next_batch['group_id']==first_batch['group_id'] and next_batch['reverse_group_id']==first_batch['reverse_group_id'],'另建了组')
        second=step('再次上传并向双组追加',lambda:upload(next_batch))
        rows=wait_assets([second['id'],second['reverse_asset_id']])
        def preserve():
            for side,key in [('正向','group_id'),('反向','reverse_group_id')]:
                g=group(first_batch[key])
                check(g['name']==prefix+side+'编辑保留' and g['description']==side+'人工编辑后独立保留的说明','覆盖了组资料')
                check(g['member_count']==2,'成员数不是两条')
            check(api('/avatar',params={'avatar_id':owner})==baseline,'修改了原人物设置')
        step('重复上传保留两组人工编辑和人物设置',preserve)
        current=next(r for r in rows if r['id']==second['id'])
        manual=step('已有素材手动倒放另建组',lambda:api('/assets/'+current['id']+'/reverse','POST',{
            'version':current['version'],'key':uuid.uuid4().hex,'name':prefix+'手动反向',
            'description':'仅用于验收的手动反向衔接','category':'验收手动反向','emotions':['平静'],'allow_speech':False}))
        report['created']['manual_reverse_id']=manual['id'];save()
        check(manual['group_id'] not in (first_batch['group_id'],first_batch['reverse_group_id']),'手动倒放未独立建组')
        def manual_ready():
            deadline=time.monotonic()+180
            while time.monotonic()<deadline:
                row=next(a for a in api('/assets',params={'avatar_id':owner,'group_id':manual['group_id']})['items'] if a['id']==manual['id'])
                if row.get('media_state')=='failed': raise ValueError(str(row.get('media_error')))
                if row.get('media_state')=='ready': return {k:row.get(k) for k in ('id','reverse_state','media_state','lip_cache_state')}
                time.sleep(2)
            raise ValueError('手动倒放处理超时')
        step('手动倒放完成实际处理',manual_ready)
        def invalid_video():
            source=import_batch()
            response=client.post('/api/import-batches/'+source['batch_id']+'/items/'+uuid.uuid4().hex,
                files={'file':('验收损坏视频.mp4',b'not a video','video/mp4')})
            check(response.status_code==200 and response.json().get('status')=='failed','未正确识别损坏视频')
            check(not response.json().get('reverse_asset_id'),'损坏视频不应派生倒放任务')
            return {'asset_id':response.json()['id'],'status':'failed','http_status':response.status_code}
        step('损坏视频失败状态不等于HTTP成功',invalid_video)
        if args.with_lip_cache:
            def lip_cache():
                api('/video-groups/'+manual['group_id'],'PUT',{'avatar_id':owner,'name':prefix+'真实口型缓存',
                    'purpose':'interaction','allow_speech':True})
                api('/assets/'+manual['id']+'/cache','POST')
                deadline=time.monotonic()+180
                while time.monotonic()<deadline:
                    row=next(a for a in api('/assets',params={'avatar_id':owner,'group_id':manual['group_id']})['items'] if a['id']==manual['id'])
                    if row.get('lip_cache_state')=='ready': return {k:row.get(k) for k in ('lip_cache_key','lip_cache_state')}
                    if row.get('media_state')=='failed' or (row.get('color_analysis') or {}).get('state')=='failed':
                        raise ValueError(str(row.get('lip_cache_error') or row.get('media_error') or row.get('color_analysis',{}).get('warnings')))
                    time.sleep(2)
                raise ValueError('真实口型缓存超时，未验收通过')
            step('真实MuseTalk缓存',lip_cache)
        report['completed']=True
    except Exception:
        report['completed']=False
        raise
    finally:
        report['finished']=time.time();save();client.close()


if __name__=='__main__': main()
