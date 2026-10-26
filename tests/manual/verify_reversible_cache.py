"""仅经HTTP验证测试人物新建正反视频的真实口型prepare缓存，不启停服务。"""
import argparse
import json
import sys
import time
import uuid
from pathlib import Path

import httpx


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--video', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--base-url', default='http://127.0.0.1:8765')
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    output = Path(args.output).resolve()
    if not output.is_relative_to(root/'tests'/'.artifacts') or output.exists():
        raise ValueError('输出必须是tests/.artifacts下全新目录')
    output.mkdir(parents=True)
    report = {'scope': '真实运行HTTP接口；测试人物；不启停服务、不启用视频、不修改原素材',
              'started': time.time(), 'results': [], 'created': {}}
    client = httpx.Client(base_url=args.base_url, timeout=60, trust_env=False)
    client.headers['x-control-token'] = client.get('/api/bootstrap').json()['token']

    def save(): (output/'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    def api(path, method='GET', data=None, **kwargs):
        response=client.request(method,'/api'+path,json=data,**kwargs)
        if response.status_code>=400: raise ValueError(str(response.status_code)+' '+response.text[:500])
        return response.json()
    def check(value, reason):
        if not value: raise ValueError(reason)
    def step(name, action):
        try:
            data=action()
            report['results'].append({'name':name,'passed':True,'detail':data})
            print(name+': PASS',flush=True)
            return data
        except Exception as exc:
            report['results'].append({'name':name,'passed':False,'error':str(exc)[:1000]})
            raise
        finally: save()
    def wait_asset(group_id, asset_id):
        deadline=time.monotonic()+240
        state=None
        while time.monotonic()<deadline:
            row=next(a for a in api('/assets',params={'avatar_id':owner,'group_id':group_id})['items'] if a['id']==asset_id)
            now=(row.get('media_state'),row.get('lip_cache_state'),row.get('color_building'))
            if now!=state: print('处理状态 '+str(now),flush=True);state=now
            if row.get('media_state')=='failed' or (row.get('color_analysis') or {}).get('state')=='failed':
                raise ValueError(str(row.get('lip_cache_error') or row.get('media_error') or row.get('color_analysis',{}).get('warnings')))
            if row.get('media_state')=='ready' and row.get('lip_cache_state')=='ready' and not row.get('color_building'):
                check(bool(row.get('lip_cache_key')),'服务未返回实际缓存key')
                check(not row.get('enabled'),'验收视频意外启用')
                return row
            time.sleep(2)
        raise ValueError('等待真实口型缓存超时，不作为通过')
    try:
        check(not api('/sessions/current').get('session'),'正在直播，停止本用例')
        avatar=next(a for a in api('/avatars') if a['name']=='测试')
        owner=avatar['id']
        baseline=api('/avatar',params={'avatar_id':owner})
        report['avatar_id']=owner
        poses=api('/pose-states',params={'avatar_id':owner})
        check(len(poses)>=2,'测试人物缺少两种姿态')
        lip=next(s for s in api('/model-services') if s['id']=='lip_sync')
        check(lip.get('provider')=='musetalk','未配置真实MuseTalk')
        health=client.get(lip['endpoint'].rstrip('/')+'/health',timeout=5)
        check(health.status_code==200,'口型服务不可用，HTTP '+str(health.status_code))
        print('真实口型服务健康检查: PASS',flush=True)
        name='接口验收-口型缓存-'+time.strftime('%m%d-%H%M%S')
        group=step('建立独立正向测试组',lambda:api('/video-groups','POST',{
            'avatar_id':owner,'name':name,'purpose':'interaction','category':'接口验收动作',
            'description':'本轮API缓存验收专用，禁止直接启用。','start':poses[0]['id'],'end':poses[1]['id'],
            'allow_speech':True,'emotions':['平静']}))
        report['created']['group_id']=group['id'];save()
        batch=api('/import-batches','POST',{'avatar_id':owner,'purpose':'interaction','group_id':group['id']})
        def upload():
            with Path(args.video).open('rb') as handle:
                response=client.post('/api/import-batches/'+batch['id']+'/items/'+uuid.uuid4().hex,
                    files={'file':('接口验收.mp4',handle,'video/mp4')})
            response.raise_for_status()
            row=response.json();check(row['status']!='failed','视频上传失败')
            report['created']['forward_id']=row['id']
            return {'id':row['id']}
        first=step('上传正向视频',upload)
        forward=step('正向真实MuseTalk缓存完成',lambda:wait_asset(group['id'],first['id']))
        reverse=step('请求独立反向视频组',lambda:api('/assets/'+forward['id']+'/reverse','POST',{
            'version':forward['version'],'key':uuid.uuid4().hex,'name':name+'反向','description':'反向API缓存验收，未确认实际端点。',
            'category':'接口验收反向','emotions':['平静'],'allow_speech':True}))
        report['created'].update(reverse_id=reverse['id'],reverse_group_id=reverse['group_id']);save()
        backward=step('反向真实MuseTalk缓存完成',lambda:wait_asset(reverse['group_id'],reverse['id']))
        def independent():
            check(backward['reverse_state']=='ready','未实际完成倒放')
            check(backward['group_id']!=forward['group_id'],'正反组未分开')
            check((backward['start'],backward['end'])==(forward['end'],forward['start']),'反向端点错误')
            check(backward['object']['checksum']!=forward['object']['checksum'],'倒放未产生独立文件')
            check(backward['proxy']['checksum']!=forward['proxy']['checksum'],'正反代理意外相同')
            check(backward['lip_cache_key']!=forward['lip_cache_key'],'正反口型缓存未独立')
            check(api('/avatar',params={'avatar_id':owner})==baseline,'原人物设置被修改')
            return {'forward_cache_key':forward['lip_cache_key'],'reverse_cache_key':backward['lip_cache_key'],
                    'forward_frames':forward.get('lip_cache_frames'),'reverse_frames':backward.get('lip_cache_frames')}
        step('正反文件与缓存独立且原设置不变',independent)
        report['completed']=True
    except Exception:
        report['completed']=False
        raise
    finally:
        report['finished']=time.time();save();client.close()


if __name__=='__main__': main()
