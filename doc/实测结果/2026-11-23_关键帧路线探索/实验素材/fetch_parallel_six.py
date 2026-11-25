import urllib.request, urllib.parse, json, os, shutil
from PIL import Image, ImageDraw, ImageFont
COMFY='http://127.0.0.1:8190'
D=r'C:\woai_live\temp\探索_2026-11-23\实验素材'
INP=r'D:\ComfyUI-aki-v1.5\input'
pids={'S01':'36e42a6b-e71f-4ed9-841a-47a54804ebac','S02':'ce0f7b79-3408-40ce-9947-2f6bc53f209a','S03':'75d9103b-7c49-426e-9b1e-6ea1b6851313','S04':'1eacc702-044a-40bc-a467-10e4c508174f','S06':'8987e254-41fa-4fc6-8b67-16d8a426c572','S08':'fdd43ecf-64fc-4585-97fd-99d3213aa9b7'}
for n,pid in pids.items():
    h=json.loads(urllib.request.urlopen(COMFY+'/history/'+pid, timeout=60).read().decode())
    hist=h.get(pid,{})
    print(n, (hist.get('status') or {}).get('status_str'), list((hist.get('outputs') or {}).keys()), flush=True)
    for _nd,out in (hist.get('outputs') or {}).items():
        for im in out.get('images') or []:
            q=urllib.parse.urlencode({'filename':im['filename'],'subfolder':im.get('subfolder',''),'type':im.get('type','output')})
            blob=urllib.request.urlopen(COMFY+'/view?'+q, timeout=120).read()
            on='final_audit_parallel_%s.png'%n.lower()
            p=os.path.join(D,on)
            open(p,'wb').write(blob); shutil.copyfile(p, os.path.join(INP,on))
            print('saved',p,len(blob), flush=True)
            break
        break
p=os.path.join(D,'final_audit_parallel_s06.png')
img=Image.open(p).convert('RGB'); d=ImageDraw.Draw(img)
for f in [r'C:\Windows\Fonts\msyhbd.ttc',r'C:\Windows\Fonts\msyh.ttc',r'C:\Windows\Fonts\simhei.ttf']:
    try: f1=ImageFont.truetype(f,110); f2=ImageFont.truetype(f,64); break
    except Exception: continue
s1,s2='决战高考50天！','好好学习 天天向上 扬我球威 称雄异界！'
w1=sum(f1.getlength(c) for c in s1); w2=sum(f2.getlength(c) for c in s2)
d.text(((1920-w1)/2,120),s1,font=f1,fill=(170,38,42)); d.text(((1920-w2)/2,260),s2,font=f2,fill=(170,38,42))
img.save(p); shutil.copyfile(p, os.path.join(INP,'final_audit_parallel_s06.png'))
print('S06 PIL applied', flush=True)
import glob
from PIL import Image as P
for f in sorted(glob.glob(os.path.join(D,'final_audit_parallel_*.png'))):
    print(f, P.open(f).size, os.path.getsize(f), flush=True)
