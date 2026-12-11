import json, glob, math
rows={}
for f in sorted(glob.glob(r"C:\woai_live\blockout-studio\data\layouts\ep01-r6-*.json")):
    d = json.load(open(f, encoding="utf-8"))
    for c in d.get("cameras", []):
        rows[c.get("id")] = (tuple(c.get("position") or []), c.get("fov") or 55)
SHORT = {"S01-起幅":"S01","S01-末端":"S01K2","S02":"S02","S03":"S03","S03-落点":"S03K2",
         "S04":"S04","S04-落点":"S04K2","S05":"S05","S09":"S09","S10-起幅":"S10",
         "S10-落点":"S10K2","S12":"S12","S13":"S13","S14":"S14","S15":"S15",
         "S16-起幅":"S16","S16-落点":"S16K2","S17":"S17"}
keys={v:k for k,v in SHORT.items()}
names=sorted(keys)
print("机位之间位置距离（米）与视角差；距离<0.5 且视角差<8 视为肉眼难分：\n")
groups=[]
used=set()
for i,a in enumerate(names):
    if a in used: continue
    g=[a]; used.add(a)
    pa,fa=rows[keys[a]]
    for b in names[i+1:]:
        if b in used: continue
        pb,fb=rows[keys[b]]
        dist=math.dist(pa,pb)
        if dist<0.5 and abs(fa-fb)<8:
            g.append(b); used.add(b)
    groups.append(g)
print("归并后共 %d 组：" % len(groups))
for g in groups:
    print("  " + " = ".join(g))
