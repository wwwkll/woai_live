import json, glob, os
rows = []
for f in sorted(glob.glob(r"C:\woai_live\blockout-studio\data\layouts\ep01-r6-*.json")):
    d = json.load(open(f, encoding="utf-8"))
    name = os.path.basename(f).replace("ep01-r6-","").replace(".json","")
    for c in d.get("cameras", []):
        rows.append((name, c.get("id"), c.get("name",""), tuple(c.get("position") or []), c.get("fov")))
seen = {}
for name, cid, cname, pos, fov in rows:
    key = (pos, round(fov or 55, 1))
    seen.setdefault(key, []).append((name, cid, cname))
print("不重复机位 %d 个：\n" % len(seen))
for i, (k, v) in enumerate(sorted(seen.items(), key=lambda x: x[1][0][0]), 1):
    pos, fov = k
    labels = ", ".join("%s(%s)" % (a, b) for a, b, _ in v)
    print("%2d. pos=%s fov=%s  用于: %s" % (i, list(pos), fov, labels))
    print("     %s" % v[0][2][:60])
