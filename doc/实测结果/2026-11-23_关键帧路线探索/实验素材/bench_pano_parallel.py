"""全景提速并行基准:一次并行提交4个prompt,不串行等待。
A=2048x1024基准(steps24+普通VAE) B=1080P档1920x960(steps24+普通VAE)
C=2048x1024+tiled VAE D=2048x1024少步数steps12+tiled VAE
T2I空latent代理:与全景任务同模型/LoRA/CLIP/VAE/sampler,计时sampler+decode主成本。"""
import json, os, subprocess, threading, time, urllib.request, urllib.parse, uuid
COMFY='http://127.0.0.1:8190'
OUT_DIR=os.path.dirname(os.path.abspath(__file__))
TRIGGER=('Fill the green spaces according to the image. Outpaint as a seamless 360 equirectangular panorama (2:1). '
 'Keep the horizon level. Match left and right edges. ')
SCENE=('A Chinese senior-high classroom in late afternoon, ONE single green blackboard ONLY on the front wall, '
 'a low wooden podium, worn wooden desks in rows, tall windows with hard golden sunlight on one side wall, '
 'ONE single green door ONLY on the back wall, dusty yellow plaster walls, chalk dust. No people.')
NEG=('text, worst quality, blurry, ugly, people, overexposed, blown highlights, haze, fog, washed out, '
 'two blackboards, multiple blackboards, two doors, multiple doors')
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
    raise SystemExit('找不到 %s %s'%(node,needle))
peak={'miB':0}
stop=False
def vram_watch():
    while not stop:
        try:
            o=subprocess.check_output(['nvidia-smi','--query-gpu=memory.used','--format=csv,noheader,nounits'],timeout=15).decode()
            u=int(o.strip().split()[0])
            if u>peak['miB']: peak['miB']=u
        except Exception: pass
        time.sleep(2)
def build(info,w,h,steps,tiled,tag):
    unet=pick(info,'UNETLoader','unet_name','flux-2-klein-base-4b')
    lora=pick(info,'LoraLoaderModelOnly','lora_name','360-erp-outpaint')
    clip=pick(info,'CLIPLoader','clip_name','qwen_3_4b')
    vae=pick(info,'VAELoader','vae_name','flux2-vae')
    g={'1':{'class_type':'UNETLoader','inputs':{'unet_name':unet,'weight_dtype':'default'}},
     '2':{'class_type':'LoraLoaderModelOnly','inputs':{'model':['1',0],'lora_name':lora,'strength_model':0.9}},
     '3':{'class_type':'CLIPLoader','inputs':{'clip_name':clip,'type':'flux2','device':'default'}},
     '4':{'class_type':'VAELoader','inputs':{'vae_name':vae}},
     '5':{'class_type':'EmptyLatentImage','inputs':{'width':w,'height':h,'batch_size':1}},
     '7':{'class_type':'CLIPTextEncode','inputs':{'text':TRIGGER+SCENE,'clip':['3',0]}},
     '8':{'class_type':'CLIPTextEncode','inputs':{'text':NEG,'clip':['3',0]}},
     '11':{'class_type':'KSampler','inputs':{'model':['2',0],'seed':60601,'steps':steps,'cfg':4.5,
        'sampler_name':'euler','scheduler':'simple','positive':['7',0],'negative':['8',0],
        'latent_image':['5',0],'denoise':1.0}}}
    if tiled:
        g['12']={'class_type':'VAEDecodeTiled','inputs':{'samples':['11',0],'vae':['4',0],'tile_size':512,'overlap':64,'temporal_size':64,'temporal_overlap':8}}
    else:
        g['12']={'class_type':'VAEDecode','inputs':{'samples':['11',0],'vae':['4',0]}}
    g['13']={'class_type':'SaveImage','inputs':{'images':['12',0],'filename_prefix':'panobench_'+tag}}
    return g
if __name__=='__main__':
    info=get(COMFY+'/object_info',timeout=60)
    jobs=[('A_2048',2048,1024,24,False),('B_1080p',1920,960,24,False),
          ('C_tiled',2048,1024,24,True),('D_fast12',2048,1024,12,True)]
    t=threading.Thread(target=vram_watch,daemon=True); t.start()
    t0=time.time(); pids={}
    for tag,w,h,steps,tiled in jobs:  # 一次并行提交
        pid=post(COMFY+'/prompt',{'prompt':build(info,w,h,steps,tiled,tag),'client_id':uuid.uuid4().hex})['prompt_id']
        pids[pid]=(tag,w,h,steps,tiled,time.time()); print('submitted',tag,pid,flush=True)
    print('ALL_SUBMITTED %d'%len(pids),flush=True)
    done={}
    while len(done)<len(pids) and time.time()-t0<5400:
        for pid in list(pids):
            if pid in done: continue
            try: h=get(COMFY+'/history/'+pid)
            except Exception: continue
            if pid in h:
                tag,_,_,_,_,st=pids[pid]; el=time.time()-st
                done[pid]=(tag,el,h)
                print('finished',tag,(h.get('status') or {}).get('status_str'),'elapsed=%.1fs'%el,flush=True)
        time.sleep(5)
    stop=True
    print('===RESULTS queue-wall=%.1fs vram_peak=%dMiB==='%(time.time()-t0,peak['miB']),flush=True)
    for pid,(tag,el,h) in done.items():
        st=(h.get('status') or {}).get('status_str')
        print('%s status=%s elapsed=%.1fs'%(tag,st,el),flush=True)
        if st=='success':
            for _n,o in (h.get('outputs') or {}).items():
                for img in o.get('images') or []:
                    q=urllib.parse.urlencode({'filename':img['filename'],'subfolder':img.get('subfolder',''),'type':img.get('type','output')})
                    b=urllib.request.urlopen(COMFY+'/view?'+q,timeout=180).read()
                    p=os.path.join(OUT_DIR,'panobench_%s.png'%tag)
                    open(p,'wb').write(b); print('saved',p,len(b),flush=True); break
                break
    if len(done)<len(pids): print('TIMEOUT pending=%d'% (len(pids)-len(done)),flush=True)
