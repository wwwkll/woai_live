"""把 SketchUp (.skp) 白模转成我们的场景 JSON。

只取几何：面三角化后写成三角网格，材质、贴图、样式全部丢弃，统一浅灰色。
单位从英寸换成米；整体平移到地面 y=0、平面居中。

用法：
    python tools/skp/import_skp.py 模型.skp --out data/scenes/模型.json --id model-scene

依赖：pip install --target tools/skp/vendor skppy
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import skppy  # noqa: E402

INCH_TO_METER = 0.0254


def mat_from_list(values):
    """skppy 的 13 个数：前 9 个是 3x3（行优先），接着 3 个平移，最后一个忽略。"""
    v = list(values) + [0.0] * 13
    return (
        [[v[0], v[1], v[2]], [v[3], v[4], v[5]], [v[6], v[7], v[8]]],
        [v[9], v[10], v[11]],
    )


IDENTITY = ([[1, 0, 0], [0, 1, 0], [0, 0, 1]], [0, 0, 0])


def compose(a, b):
    """先 b 后 a。"""
    am, at = a
    bm, bt = b
    m = [[sum(am[i][k] * bm[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
    t = [sum(am[i][k] * bt[k] for k in range(3)) + at[i] for i in range(3)]
    return (m, t)


def apply(m, p):
    mm, tt = m
    return [
        mm[0][0] * p[0] + mm[0][1] * p[1] + mm[0][2] * p[2] + tt[0],
        mm[1][0] * p[0] + mm[1][1] * p[1] + mm[1][2] * p[2] + tt[1],
        mm[2][0] * p[0] + mm[2][1] * p[1] + mm[2][2] * p[2] + tt[2],
    ]


def collect(entities, matrix, definitions, triangles, stack):
    verts = {v.id: v.position for v in entities.vertices}
    for face in entities.faces:
        try:
            tris = face.triangulate(entities)
        except Exception:
            continue
        for tri in tris:
            pts = []
            for vid in tri:
                v = verts.get(vid)
                if v is None:
                    pts = []
                    break
                pts.append(apply(matrix, (v.x, v.y, v.z)))
            if len(pts) == 3:
                triangles.extend(pts)

    for group in getattr(entities, "groups", []) or []:
        walk_instance(group, matrix, definitions, triangles, stack)
    for inst in getattr(entities, "component_instances", []) or []:
        walk_instance(inst, matrix, definitions, triangles, stack)


def walk_instance(inst, matrix, definitions, triangles, stack):
    def_id = getattr(inst, "definition_id", None)
    definition = definitions.get(def_id)
    if definition is None:
        return
    # 同一个组件定义出现几次就导出几次，成排的窗、桌椅才不会丢；
    # stack 只用来挡住组件互相引用造成的死循环。
    key = def_id if def_id is not None else id(definition)
    if key in stack:
        return
    child = compose(matrix, mat_from_list(getattr(inst, "transform", [])))
    collect(definition.entities, child, definitions, triangles, stack | {key})


def bbox(triangles):
    xs = [p[0] for p in triangles]
    ys = [p[1] for p in triangles]
    zs = [p[2] for p in triangles]
    return min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("skp")
    parser.add_argument("--out", required=True, help="输出的场景 JSON 路径")
    parser.add_argument("--id", default=None, help="场景 id，默认取文件名")
    parser.add_argument("--name", default=None)
    parser.add_argument("--color", default="#d9d9d9")
    parser.add_argument("--description", default="", help="用途描述，给大模型看的，例如：两层民房带院墙")
    parser.add_argument("--type", default="", help="类型，例如 人 / 建筑 / 家具 / 道具；留空时由分类名推断")
    parser.add_argument("--facing", type=float, default=0.0, help="正面朝向角度，0 表示朝 +Z，顺时针为正")
    parser.add_argument("--models-dir", default=None, help="模型库目录，默认 data/models")
    args = parser.parse_args()

    model = skppy.load(args.skp)
    # skppy 的 definitions 是列表，不是字典；按定义 id 建索引供实例查找
    definitions = {}
    for definition in getattr(model, "definitions", []) or []:
        def_id = getattr(definition, "id", None)
        if def_id is not None:
            definitions[def_id] = definition
    triangles = []
    collect(model.entities, IDENTITY, definitions, triangles, frozenset())

    if not triangles:
        raise SystemExit("这个 SKP 里没有读到任何面（可能是空的，或者版本不受支持）")

    minx, miny, minz, maxx, maxy, maxz = bbox(triangles)
    cx = (minx + maxx) / 2
    cz = (minz + maxz) / 2

    positions = []
    for p in triangles:
        positions.extend([
            round((p[0] - cx) * INCH_TO_METER, 4),
            round((p[1] - miny) * INCH_TO_METER, 4),
            round((p[2] - cz) * INCH_TO_METER, 4),
        ])

    scene_id = args.id or os.path.splitext(os.path.basename(args.skp))[0]
    name = args.name or scene_id
    size_x = (maxx - minx) * INCH_TO_METER
    size_z = (maxz - minz) * INCH_TO_METER
    height = (maxy - miny) * INCH_TO_METER

    # 1) 几何单独存进模型库
    models_dir = os.path.abspath(args.models_dir or os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "data", "models"))
    os.makedirs(models_dir, exist_ok=True)
    model_id = scene_id
    model_doc = {
        "id": model_id,
        "name": name,
        "label": "模型",
        "type": args.type,
        "facing": args.facing,
        "description": args.description,
        "triangles": len(triangles) // 3,
        "bbox": {
            "size": [round(size_x, 3), round(height, 3), round(size_z, 3)],
            "min": [round((minx - cx) * INCH_TO_METER, 3), 0.0, round((minz - cz) * INCH_TO_METER, 3)],
            "max": [round((maxx - cx) * INCH_TO_METER, 3), round(height, 3), round((maxz - cz) * INCH_TO_METER, 3)],
        },
        "source": os.path.basename(args.skp),
        "importedAt": __import__("datetime").datetime.now().isoformat(timespec="seconds"),
        "positions": positions,
    }
    model_path = os.path.join(models_dir, f"{model_id}.json")
    with open(model_path, "w", encoding="utf-8") as f:
        json.dump(model_doc, f, ensure_ascii=False)

    index_path = os.path.join(models_dir, "index.json")
    try:
        with open(index_path, "r", encoding="utf-8") as f:
            index = json.load(f)
    except Exception:
        index = {"models": []}
    entries = [m for m in index.get("models", []) if m.get("id") != model_id]
    entries.append({k: model_doc[k] for k in ("id", "name", "label", "type", "facing", "description", "triangles", "bbox", "source", "importedAt")})
    entries.sort(key=lambda m: str(m.get("id")))
    with open(index_path, "w", encoding="utf-8") as f:
        json.dump({"models": entries}, f, ensure_ascii=False, indent=2)

    # 2) 场景里只留引用，文件很小
    scene = {
        "id": scene_id,
        "name": name,
        "unit": "meter",
        "objects": [
            {
                "id": "model",
                "name": name,
                "label": "模型",
                "shape": "mesh",
                "modelId": model_id,
                "position": [0, 0, 0],
                "rotation": [0, 0, 0],
                "color": args.color,
            }
        ],
        "cameras": [
            {
                "id": "m-1",
                "name": "M1 全景",
                "projection": "perspective",
                "position": [round(max(size_x, size_z) * 1.2 + 2, 2), round(height * 0.8 + 2, 2), round(max(size_x, size_z) * 1.4 + 2, 2)],
                "target": [0, round(height * 0.4, 2), 0],
                "fov": 55,
                "width": 1280,
                "height": 720,
            },
            {
                "id": "m-360",
                "name": "M2 360 全景",
                "projection": "equirect",
                "position": [0, round(height * 0.5 + 1.5, 2), 0],
                "width": 4096,
                "height": 2048,
                "cubeSize": 1024,
            },
        ],
    }

    out = os.path.abspath(args.out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(scene, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print(json.dumps({
        "ok": True,
        "scene": out,
        "modelId": model_id,
        "triangles": len(triangles) // 3,
        "size": [round(size_x, 2), round(height, 2), round(size_z, 2)],
        "next": f"node bin/blockout.mjs model snapshot --id {model_id}",
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
