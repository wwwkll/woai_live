import { renderCameras } from "../../lib/renderer.mjs";
import { readDoc, mergeSceneLayout } from "../../lib/store.mjs";
const merged = mergeSceneLayout(await readDoc("scene","outdoor"), await readDoc("layout","outdoor-a"));
merged.id = "outdoor";
const cam = merged.cameras.find(c=>c.id==="o-360");
const r = await renderCameras({ merged, cameras: [cam], outDir: "data/shots" });
console.log(r.shots[0].path, r.shots[0].bytes, r.shots[0].ms+"ms", r.shots[0].camera.width+"x"+r.shots[0].camera.height);
