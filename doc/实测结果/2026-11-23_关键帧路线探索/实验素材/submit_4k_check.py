import json,urllib.request,uuid
COMFY='http://127.0.0.1:8190'
info=json.load(urllib.request.urlopen(COMFY+'/object_info',timeout=60))
def pick(node,key,needle):
    v=info[node]['input']['required'][key][0]
    for x in v:
        if needle.lower() in str(x).lower(): return x
unet=pick('UNETLoader','unet_name','flux-2-klein-base-4b')
lora=pick('LoraLoaderModelOnly','lora_name','360-erp-outpaint')
clip=pick('CLIPLoader','clip_name','qwen_3_4b')
vae=pick('VAELoader','vae_name','flux2-vae')
TR='Fill the green spaces according to the image. Outpaint as a seamless 360 equirectangular panorama (2:1). Keep the horizon level. Match left and right edges. '
SC='A Chinese senior-high classroom in late afternoon, ONE single green blackboard ONLY on the front wall, a low wooden podium, worn wooden desks in rows, tall windows with hard golden sunlight on one side wall, ONE single green door ONLY on the back wall, dusty yellow plaster walls, chalk dust. No people.'
NG='text, worst quality, blurry, ugly, people, overexposed, blown highlights, haze, fog, washed out, two blackboards, multiple blackboards, two doors, multiple doors'
g={'1':{'class_type':'UNETLoader','inputs':{'unet_name':unet,'weight_dtype':'default'}},
'2':{'class_type':'LoraLoaderModelOnly','inputs':{'model':['1',0],'lora_name':lora,'strength_model':0.9}},
'3':{'class_type':'CLIPLoader','inputs':{'clip_name':clip,'type':'flux2','device':'default'}},
'4':{'class_type':'VAELoader','inputs':{'vae_name':vae}},
'5':{'class_type':'EmptyLatentImage','inputs':{'width':4096,'height':2048,'batch_size':1}},
'7':{'class_type':'CLIPTextEncode','inputs':{'text':TR+SC,'clip':['3',0]}},
'8':{'class_type':'CLIPTextEncode','inputs':{'text':NG,'clip':['3',0]}},
'11':{'class_type':'KSampler','inputs':{'model':['2',0],'seed':60601,'steps':16,'cfg':4.5,'sampler_name':'euler','scheduler':'simple','positive':['7',0],'negative':['8',0],'latent_image':['5',0],'denoise':1.0}},
'12':{'class_type':'VAEDecodeTiled','inputs':{'samples':['11',0],'vae':['4',0],'tile_size':512,'overlap':64,'temporal_size':64,'temporal_overlap':8}},
'13':{'class_type':'SaveImage','inputs':{'images':['12',0],'filename_prefix':'panobench_E_4k'}}}
d=json.dumps({'prompt':g,'client_id':uuid.uuid4().hex}).encode()
req=urllib.request.Request(COMFY+'/prompt',data=d,headers={'Content-Type':'application/json'})
print(json.load(urllib.request.urlopen(req,timeout=60)),flush=True)
