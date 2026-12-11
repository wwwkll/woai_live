import json, glob, os
rows=[]
for f in sorted(glob.glob(r"C:\woai_live\blockout-studio\data\layouts\ep01-r6-*.json")):
    d = json.load(open(f, encoding="utf-8"))
    for c in d.get("cameras", []):
        rows.append((c.get("id"), c.get("name",""), tuple(c.get("position") or []), c.get("fov")))
SHORT = {"S01-起幅":"S01","S01-末端":"S01K2","S02":"S02","S03":"S03","S03-落点":"S03K2",
         "S04":"S04","S04-落点":"S04K2","S05":"S05","S09":"S09","S10-起幅":"S10",
         "S10-落点":"S10K2","S12":"S12","S13":"S13","S14":"S14","S15":"S15",
         "S16-起幅":"S16","S16-落点":"S16K2","S17":"S17"}
seen={}
for cid,name,pos,fov in rows:
    k=(pos, round(fov or 55,1))
    seen.setdefault(k,[]).append(SHORT.get(cid,cid))
print("%-8s %-26s %-6s %s" % ("短名","机位位置","视角","同机位的其他短名"))
for (pos,fov),v in sorted(seen.items(), key=lambda x: x[1][0]):
    print("%-8s %-26s %-6s %s" % (v[0], str(list(pos)), fov, ", ".join(v[1:]) if len(v)>1 else "—"))
