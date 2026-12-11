import { renderCameras } from "../../lib/renderer.mjs";
import { readDoc, mergeSceneLayout } from "../../lib/store.mjs";
const merged = mergeSceneLayout(await readDoc("scene","classroom"), await readDoc("layout","classroom-a"));
merged.id = "classroom";
const cams = merged.cameras.filter(c=>!c.projection);
const r = await renderCameras({ merged, cameras: cams, outDir: "data/shots" });
for (const s of r.shots) console.log(s.path, s.bytes, s.ms+"ms");
