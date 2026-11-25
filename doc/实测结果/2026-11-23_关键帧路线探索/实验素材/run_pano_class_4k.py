"""agent-5修复: 教室全景4K 4096x2048, 门钉yaw=180, denoise 0.55-0.65, 负面过曝雾化, 单黑板单门."""
import json, os, time, urllib.request, urllib.parse, uuid
import numpy as np
from PIL import Image
COMFY='http://127.0.0.1:8190'
OUT_DIR=os.path.dirname(os.path.abspath(__file__))
INPUT_DIR=r'D:\ComfyUI-aki-v1.5\input'
PW,PH=4096,2048
TRIGGER=('Fill the green spaces according to the image. Outpaint as a seamless 360 equirectangular panorama (2:1). '
 'Keep the horizon level. Match left and right edges. ')
SCENE=('A Chinese senior-high classroom in late afternoon, ONE single green blackboard ONLY on the front wall (yaw=0), '
 'a low wooden podium in front of it, worn wooden desks in straight rows facing the blackboard, a row of tall windows with '
 'hard golden sunlight on one side wall, ONE single green door ONLY on the back wall (yaw=180) with rear plaster wall, '
 'dusty yellow plaster walls, chalk dust in the air. Continue the same room all around, no people. '
 'Layout pinned: classv_0 shows the blackboard front wall, classv_180 shows the door and back wall. Exactly one blackboard, exactly one door.')
NEG=('text, worst quality, blurry, ugly, people, overexposed, blown highlights, haze, fog, washed out, '
 'two blackboards, multiple blackboards, two doors, multiple doors, extra door, extra blackboard')
def get(url,timeout=120):
    with urllib.request.urlopen(url,timeout=timeout) as r: return json.loads(r.read().decode('utf-8'))
def post(url,payload,timeout=120):
    d=json.dumps(payload).encode('utf-8')
    req=urllib.request.Request(url,data=d,headers={'Content-Type':'application/json'})
    with urllib.request.urlopen(req,timeout=timeout) as r: return json.loads(r.read().decode('utf-8'))
def wait_ready(d=300):
    s=time.time()
    while time.time()-s<d:
        try: return get(COMFY+'/object_info',timeout=30)
        except Exception: time.sleep(3)
    raise SystemExit('ComfyUI 未就绪')
def pick(info,node,key,needle):
    v=info[node]['input']['required'][key][0]
    if isinstance(v,str): v=[v]
    for x in v:
        if needle.lower() in str(x).lower(): return x
    raise SystemExit('找不到 %s %s'%(node,needle))
def erp_control(src,yaw_deg=0.0,pitch_deg=2.0,hfov_deg=70.0):
    im=Image.open(src).convert('RGB'); sw,sh=im.size; arr=np.asarray(im)
    canvas=np.zeros((PH,PW,3),dtype=np.uint8); canvas[:,:]=(0,255,0)
    f=(sw/2)/np.tan(np.radians(hfov_deg)/2)
    yaw,pitch=np.radians(yaw_deg),np.radians(pitch_deg)
    lon=(np.arange(PW)/PW*2*np.pi)-np.pi; lat=(0.5-np.arange(PH)/PH)*np.pi
    lg,lag=np.meshgrid(lon,lat)
    dx=np.cos(lag)*np.sin(lg); dy=np.sin(lag); dz=np.cos(lag)*np.cos(lg)
    cy,sy=np.cos(-yaw),np.sin(-yaw); x=dx*cy+dz*sy; z=-dx*sy+dz*cy
    cp,sp=np.cos(-pitch),np.sin(-pitch); y2=dy*cp-z*sp; z2=dy*sp+z*cp
    ok=z2>0.05
    u=f*x/np.where(np.abs(z2)<1e-6,1e-6,z2)+sw/2; v=-f*y2/np.where(np.abs(z2)<1e-6,1e-6,z2)+sh/2
    inside=ok&(u>=0)&(u<sw-1)&(v>=0)&(v<sh-1)
    ui=np.clip(u,0,sw-2).astype(np.int32); vi=np.clip(v,0,sh-2).astype(np.int32)
    sm=arr[vi,ui]; canvas[inside]=sm[inside]
    p=os.path.join(INPUT_DIR,'erp_control_class4k.png'); Image.fromarray(canvas).save(p); return p
def build(info,ctrl,seed,denoise,steps=24,cfg=4.5):
    unet=pick(info,'UNETLoader','unet_name','flux-2-klein-base-4b')
    lora=pick(info,'LoraLoaderModelOnly','lora_name','360-erp-outpaint')
    clip=pick(info,'CLIPLoader','clip_name','qwen_3_4b')
    vae=pick(info,'VAELoader','vae_name','flux2-vae')
    return {'1':{'class_type':'UNETLoader','inputs':{'unet_name':unet,'weight_dtype':'default'}},
     '2':{'class_type':'LoraLoaderModelOnly','inputs':{'model':['1',0],'lora_name':lora,'strength_model':0.9}},
     '3':{'class_type':'CLIPLoader','inputs':{'clip_name':clip,'type':'flux2','device':'default'}},
     '4':{'class_type':'VAELoader','inputs':{'vae_name':vae}},
     '5':{'class_type':'LoadImage','inputs':{'image':ctrl}},
     '6':{'class_type':'VAEEncode','inputs':{'pixels':['5',0],'vae':['4',0]}},
     '7':{'class_type':'CLIPTextEncode','inputs':{'text':TRIGGER+SCENE,'clip':['3',0]}},
     '8':{'class_type':'CLIPTextEncode','inputs':{'text':NEG,'clip':['3',0]}},
     '9':{'class_type':'ReferenceLatent','inputs':{'conditioning':['7',0],'latent':['6',0]}},
     '10':{'class_type':'ReferenceLatent','inputs':{'conditioning':['8',0],'latent':['6',0]}},
     '11':{'class_type':'KSampler','inputs':{'model':['2',0],'seed':seed,'steps':steps,'cfg':cfg,'sampler_name':'euler','scheduler':'simple','positive':['9',0],'negative':['10',0],'latent_image':['6',0],'denoise':denoise}},
     '12':{'class_type':'VAEDecode','inputs':{'samples':['11',0],'vae':['4',0]}},
     '13':{'class_type':'ImageScale','inputs':{'image':['12',0],'width':4096,'height':2048,'upscale_method':'bilinear','crop':'disabled'}},
     '14':{'class_type':'SaveImage','inputs':{'images':['13',0],'filename_prefix':'pano4k'}}}
def fetch(pid,wait=3600):
    s=time.time()
    while time.time()-s<wait:
        h=get(COMFY+'/history/'+pid)
        if pid in h: return h[pid]
        time.sleep(4)
    return None
def save_first(hist,out):
    for _n,o in (hist.get('outputs') or {}).items():
        for img in o.get('images') or []:
            q=urllib.parse.urlencode({'filename':img['filename'],'subfolder':img.get('subfolder',''),'type':img.get('type','output')})
            b=urllib.request.urlopen(COMFY+'/view?'+q,timeout=120).read()
            p=os.path.join(OUT_DIR,out+'.png')
            open(p,'wb').write(b); return p
    return None
def project(pp,pfx,fov=68,ow=1920,oh=1080):
    pano=np.asarray(Image.open(pp).convert('RGB')); H,W=pano.shape[:2]
    assert (W,H)==(4096,2048), 'pano size %dx%d'%(W,H)
    outs=[]
    for y in (0,90,180,270):
        yaw=np.radians(y); f=(ow/2)/np.tan(np.radians(fov)/2)
        xx,yy=np.meshgrid(np.arange(ow)-ow/2,np.arange(oh)-oh/2)
        x,y2,z=xx.astype(float),-yy.astype(float),np.full_like(xx,f,dtype=float)
        cy,sy=np.cos(yaw),np.sin(yaw); x3=x*cy+z*sy; z3=-x*sy+z*cy
        lon=np.arctan2(x3,z3); lat=np.arctan2(y2,np.hypot(x3,z3))
        u=((lon/np.pi+1)/2*W).astype(np.int32)%W; v=np.clip(((0.5-lat/np.pi)*H).astype(np.int32),0,H-1)
        p=os.path.join(OUT_DIR,'%s_%d.png'%(pfx,y)); Image.fromarray(pano[v,u]).save(p); outs.append(p); print('view',y,flush=True)
    return outs
if __name__=='__main__':
    info=wait_ready()
    src=os.path.join(INPUT_DIR,'sw2_class_back.png')
    ctrl=os.path.basename(erp_control(src,yaw_deg=0.0,pitch_deg=2.0,hfov_deg=70.0))
    print('control',ctrl,flush=True)
    # 一次并行提交3个prompt(denoise 0.55/0.6/0.65, 不同seed), 不串行等待
    jobs=[(60601,0.55),(60602,0.60),(60603,0.65)]
    pids=[]
    for seed,dn in jobs:
        pid=post(COMFY+'/prompt',{'prompt':build(info,ctrl,seed,dn),'client_id':uuid.uuid4().hex})['prompt_id']
        pids.append((pid,seed,dn)); print('submitted',pid,seed,dn,flush=True)
    # 并行等待全部完成
    done={}
    t0=time.time()
    pending=dict((p,(s,d)) for p,s,d in pids)
    while pending and time.time()-t0<3600:
        for pid in list(pending):
            try: h=get(COMFY+'/history/'+pid)
            except Exception: continue
            if pid in h: done[pid]=(pending.pop(pid),h); print('finished',pid,(h.get('status') or {}).get('status_str'),flush=True)
        time.sleep(5)
    print('done %d/%d'%(len(done),len(pids)),flush=True)
    pano=None
    for pid,(sd,h) in done.items():
        st=(h.get('status') or {}).get('status_str')
        if st=='success':
            p=save_first(h,'pano_class_erp_4k_tmp_%d'%sd[0])
            print('saved tmp',p,sd,flush=True)
            if pano is None and p: pano=p
    if not pano: raise SystemExit('全部失败')
    im=Image.open(pano).convert('RGB')
    if im.size!=(4096,2048): im=im.resize((4096,2048),Image.BILINEAR)
    final=os.path.join(OUT_DIR,'pano_class_erp_4k.png'); im.save(final); print('pano ->',final,final and os.path.getsize(final),flush=True)
    # 门钉yaw=180: classv_0=黑板前墙, classv_180=门+后墙
    for p in project(final,'classv_4k'): print('classv ->',p,os.path.getsize(p),flush=True)
