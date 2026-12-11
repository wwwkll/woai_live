import json, glob, os
for f in sorted(glob.glob(r"C:\woai_live\blockout-studio\data\layouts\ep01-r6-*.json")):
    d = json.load(open(f, encoding="utf-8"))
    cams = d.get("cameras", [])
    from collections import Counter
    cnt = Counter(o.get("label") for o in d.get("objects", []))
    name = os.path.basename(f).replace("ep01-r6-","").replace(".json","")
    for c in cams:
        print("%-14s %-12s %-40s cam=%-10s pos=%s 人物%d" % (
            name, c.get("id"), (c.get("name") or "")[:38], c.get("projection"), c.get("position"), cnt.get("人物",0)))
