import json
p = r"C:\woai_live\blockout-studio\data\scenes\ep01-loc01-classroom-r5.json"
d = json.load(open(p, encoding="utf-8"))
print("id:", d.get("id"), "| name:", d.get("name"), "| 物件数:", len(d.get("objects", [])))
from collections import Counter
print("label 分布:", Counter(o.get("label") for o in d.get("objects", [])).most_common(12))
