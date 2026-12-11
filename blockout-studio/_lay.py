import json
p = r"C:\woai_live\blockout-studio\data\layouts\ep01-r6-s04-k1.json"
d = json.load(open(p, encoding="utf-8"))
print("id", d.get("id"), "sceneId", d.get("sceneId"))
print("物件数", len(d.get("objects", [])))
for o in d.get("objects", []):
    print("  ", o.get("id"), "| label:", o.get("label"), "| shape:", o.get("shape"), "| pos:", o.get("position"))
print("机位数", len(d.get("cameras", [])))
for c in d.get("cameras", []):
    print("  ", c.get("id"), c.get("name"), "proj:", c.get("projection"), "pos:", c.get("position"), c.get("width"), "x", c.get("height"))
