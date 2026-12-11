p = r"C:\woai_live\blockout-studio\render_s04_empty.mjs"
s = open(p, encoding="utf-8").read()
s = s.replace("import { readDoc, mergeSceneLayout } from './lib/store.mjs';",
              "import { readDoc, findDoc, mergeSceneLayout } from './lib/store.mjs';")
s = s.replace("const scene = await readDoc('scene', 'EP01-LOC01');",
              "const scene = await findDoc('scene', 'EP01-LOC01');")
s = s.replace("const layout = await readDoc('layout', 'ep01-r6-s04-k1');",
              "const layout = await findDoc('layout', 'ep01-r6-s04-k1');")
open(p, "w", encoding="utf-8").write(s)
print("已改为 findDoc")
