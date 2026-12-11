import json
p = r"C:\woai_live\blockout-studio\data\layouts\ep01-r6-s02-k1.json"
d = json.load(open(p, encoding="utf-8"))
cams = d.get("cameras", [])
print("机位:", [(c.get("id"), c.get("name")) for c in cams])
from collections import Counter
print("物件 label:", Counter(o.get("label") for o in d.get("objects", [])).most_common())
