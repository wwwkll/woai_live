"""盛夏明亮现代教室新底:一次并行提交3任务(2K全景+黑板面+门面正反打)."""
import json, os, threading, time, urllib.request, urllib.parse, uuid
COMFY='http://127.0.0.1:8190'
OUT_DIR=os.path.dirname(os.path.abspath(__file__))
BASE=('Bright modern Chinese high-school classroom in midsummer morning, '
 'floor-to-ceiling windows with clear blue sky and green trees outside, '
 'pale off-white walls, clean light wooden desks and chairs in neat rows, '
 'fresh bright daylight filling the room, tidy, airy, photorealistic. No people.')
NEG='text, worst quality, blurry, ugly, dark, gloomy, dusty, yellow plaster, people, deformed chairs, broken desks, two blackboards, multiple doors'
def get(url,timeout=120):
    with urllib.request.urlopen(url,timeout=timeout) as r: return json.loads(r.read().decode('utf-8'))
def post(url,payload,timeout=120):
    d=json.dumps(payload).encode('utf-8')
    req=urllib.request.Request(url,data=d,headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=timeout) as r: return json.loads(r.read().decode('utf-8'))
def pick(info,node,key,needle):
    v=info[node]['input']['required'][key][0]
    if isinstance(v,str): v=[v]
    for x in v:
        if needle.lower() in str(x).lower(): return x
    raise SystemExit('missing %s %s'%(node,needle))
def build(info,w,h,prompt,tag,steps=28):
    unet=pick(info,'UNETLoader','unet_name','flux-2-klein-base-4b')
    clip=pick(info,'CLIPLoader','clip_name','qwen_3_4b')
    vae=pick(info,'VAELoader','vae_name','flux2-vae')
    g={'1':{'class_type':'UNETLoader','inputs':{'unet_name':unet,'weight_dtype':'default'}},
     '3':{'class_type':'CLIPLoader','inputs':{'clip_name':clip,'type':'flux2','device':'default'}},
     '4':{'class_type':'VAELoader','inputs':{'vae_name':vae}},
     '5':{'class_type':'EmptyLatentImage','inputs':{'width':w,'height':h,'batch_size':1}},
     '7':{'class_type':'CLIPTextEncode','inputs':{'text':prompt,'clip':['3',0]}},
     '8':{'class_type':'CLIPTextEncode','inputs':{'text':NEG,'clip':['3',0]}},
     '11':{'class_type':'KSampler','inputs':{'model':['1',0],'seed':20260701,'steps':steps,'cfg':5.0,
        'sampler_name':'euler','scheduler':'simple','positive':['7',0],'negative':['8',0],
        'latent_image':['5',0],'denoise':1.0}},
     '12':{'class_type':'VAEDecodeTiled','inputs':{'samples':['11',0],'vae':['4',0],'tile_size':512,'overlap':64,'temporal_size':64,'temporal_overlap':8}},
     '13':{'class_type':'SaveImage','inputs':{'images':['12',0],'filename_prefix':'summer_'+tag}}}
    return g
if __name__=='__main__':
    info=get(COMFY+'/object_info',timeout=60)
    jobs=[
      ('classroom_pano_2k',2048,1024,
       'Seamless 360 equirectangular panorama (2:1), horizon level, left-right edges matching. '+BASE+
       ' Wide panoramic classroom interior, green blackboard on front wall, classroom door on back wall visible in panorama sweep.',28),
      ('shot_blackboard',1920,1080,
       'Eye-level shot from back of classroom looking at front: large clean green blackboard centered on front wall, wooden podium below, '+BASE,28),
      ('shot_door',1920,1080,
       'Reverse eye-level shot from front looking at back: classroom rear door with small window, back wall with bulletin board, rows of desks leading toward camera, '+BASE,28),
    ]
    t0=time.time(); pids={}
    for tag,w,h,pr,steps in jobs:
        pid=post(COMFY+'/prompt',{'prompt':build(info,w,h,pr,tag,steps),'client_id':uuid.uuid4().hex})['prompt_id']
        pids[pid]=(tag,w,h,time.time()); print('submitted',tag,pid,flush=True)
    print('ALL_SUBMITTED %d'%len(pids),flush=True)
    done={}
    while len(done)<len(pids) and time.time()-t0<5400:
        for pid in list(pids):
            if pid in done: continue
            try: h=get(COMFY+'/history/'+pid)
            except Exception: continue
            if pid in h:
                tag,_,_,st=pids[pid]; el=time.time()-st
                done[pid]=(tag,el,h)
                print('finished',tag,(h.get('status') or {}).get('status_str'),'elapsed=%.1fs'%el,flush=True)
        time.sleep(5)
    for pid,(tag,el,h) in done.items():
        st=(h.get('status') or {}).get('status_str')
        print('%s status=%s elapsed=%.1fs'%(tag,st,el),flush=True)
        if st=='success':
            for _n,o in (h.get('outputs') or {}).items():
                for img in o.get('images') or []:
                    q=urllib.parse.urlencode({'filename':img['filename'],'subfolder':img.get('subfolder',''),'type':img.get('type','output')})
                    b=urllib.request.urlopen(COMFY+'/view?'+q,timeout=180).read()
                    p=os.path.join(OUT_DIR,'summer_%s.png'%tag)
                    open(p,'wb').write(b); print('saved',p,len(b),flush=True); break
                break
    if len(done)<len(pids): print('TIMEOUT pending=%d'%(len(pids)-len(done)),flush=True)
