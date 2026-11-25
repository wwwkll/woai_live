"""盛夏扩大批:教室补2张正反打 + 5外景场景(树林/步道/海岸/树荫/雨中山道)各全景+正反打,共17任务一次并行提交."""
import json, os, threading, time, urllib.request, urllib.parse, uuid
COMFY='http://127.0.0.1:8190'
OUT_DIR=os.path.dirname(os.path.abspath(__file__))
NEG='text, worst quality, blurry, ugly, dark, gloomy, people, deformed, extra limbs, watermark, logo'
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
def build(info,w,h,prompt,tag,steps=24,seed=20260701):
    unet=pick(info,'UNETLoader','unet_name','flux-2-klein-base-4b')
    clip=pick(info,'CLIPLoader','clip_name','qwen_3_4b')
    vae=pick(info,'VAELoader','vae_name','flux2-vae')
    return {'1':{'class_type':'UNETLoader','inputs':{'unet_name':unet,'weight_dtype':'default'}},
     '3':{'class_type':'CLIPLoader','inputs':{'clip_name':clip,'type':'flux2','device':'default'}},
     '4':{'class_type':'VAELoader','inputs':{'vae_name':vae}},
     '5':{'class_type':'EmptyLatentImage','inputs':{'width':w,'height':h,'batch_size':1}},
     '7':{'class_type':'CLIPTextEncode','inputs':{'text':prompt,'clip':['3',0]}},
     '8':{'class_type':'CLIPTextEncode','inputs':{'text':NEG,'clip':['3',0]}},
     '11':{'class_type':'KSampler','inputs':{'model':['1',0],'seed':seed,'steps':steps,'cfg':5.0,
        'sampler_name':'euler','scheduler':'simple','positive':['7',0],'negative':['8',0],
        'latent_image':['5',0],'denoise':1.0}},
     '12':{'class_type':'VAEDecodeTiled','inputs':{'samples':['11',0],'vae':['4',0],'tile_size':512,'overlap':64,'temporal_size':64,'temporal_overlap':8}},
     '13':{'class_type':'SaveImage','inputs':{'images':['12',0],'filename_prefix':'summer_'+tag}}}
CLS='Bright modern Chinese high-school classroom in midsummer morning, pale off-white walls, floor-to-ceiling windows with blue sky and green trees outside, clean light wooden desks and chairs in neat rows, bright daylight, tidy, airy, photorealistic. No people.'
SCENES={
 'grove':('Midsummer forest grove at noon, tall trees, cicadas, sun shafts through leaves, boy reading leaning on tree, girl with chestnut curls standing before him, fresh green, bright daylight, photorealistic, no text',
          'eye-level shot of boy leaning on tree reading, girl standing in front of him, sunlit leaves behind',
          'reverse shot of girl with chestnut curly hair smiling, boy looking up from book, forest light between them'),
 'coast_path':('Midsummer coastal walkway in afternoon, steps descending toward a bright blue sea, green slope on one side, sea breeze, vivid saturated colors, photorealistic, no text',
          'wide shot along the steps, girl hopping down ahead, boy following, sea opening on the right',
          'reverse shot up the steps, boy looking down toward the girl, slope and sea swapped in background'),
 'beach':('Midsummer beach afternoon, rolling blue waves, shallow water sparkling, wet sand, bright sun, girl rushing into the surf, photorealistic, no text',
          'shot from shore toward the sea, girl splashing in shallow water, waves around her',
          'reverse shot from the sea toward the shore, boy standing on the beach watching, coastline behind him'),
 'shore_trees':('Midsummer lakeshore shade under big trees, calm water and distant hills behind, soft afternoon sun through branches, peaceful, photorealistic, no text',
          'two-shot under the trees, girl in oversized jacket hugging knees telling a story, boy listening beside her',
          'reverse over-shoulder, boy in profile listening, girl speaking, lake and hills behind them'),
 'rain_trail':('Midsummer mountain path in light rain, wet stone steps, dripping leaves, mist, girl in damp dress running ahead pulling the boy by the wrist, cinematic rain, photorealistic, no text',
          'front shot of girl running uphill pulling the boy, wet dress fluttering, rain streaks',
          'reverse shot behind the boy being pulled, mountain path falling away below, rain and mist'),
}
if __name__=='__main__':
    info=get(COMFY+'/object_info',timeout=60)
    jobs=[]
    jobs.append(('classroom_shot_blackboard',1920,1080,
      'Eye-level shot from back of classroom looking at front: large clean green blackboard centered, wooden podium below, '+CLS,24,20260702))
    jobs.append(('classroom_shot_door',1920,1080,
      'Reverse eye-level shot from front looking at back: classroom rear door with small window, bulletin board, rows of desks leading toward camera, '+CLS,24,20260703))
    seed=20260801
    for name,(base,fwd,revv) in SCENES.items():
        jobs.append((name+'_pano_2k',2048,1024,'Seamless 360 equirectangular panorama (2:1), horizon level, left-right edges matching. '+base,24,seed))
        jobs.append((name+'_shot_a',1920,1080,fwd+', '+base,24,seed+1))
        jobs.append((name+'_shot_b',1920,1080,revers if False else revv+', '+base,24,seed+2))
        seed+=10
    t0=time.time(); pids={}
    for tag,w,h,pr,steps,sd in jobs:
        g=build(info,w,h,pr,tag,steps,sd)
        g['11']['inputs']['seed']=sd
        pid=post(COMFY+'/prompt',{'prompt':g,'client_id':uuid.uuid4().hex})['prompt_id']
        pids[pid]=(tag,w,h,time.time()); print('submitted',tag,pid,flush=True)
    print('ALL_SUBMITTED %d'%len(pids),flush=True)
    done={}
    while len(done)<len(pids) and time.time()-t0<7200:
        for pid in list(pids):
            if pid in done: continue
            try: h=get(COMFY+'/history/'+pid)
            except Exception: continue
            if pid in h:
                tag,_,_,st=pids[pid]; el=time.time()-st
                done[pid]=(tag,el,h[pid])
                print('finished',tag,(h[pid].get('status') or {}).get('status_str'),'elapsed=%.1fs'%el,flush=True)
        time.sleep(10)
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
