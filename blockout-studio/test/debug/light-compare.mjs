import { renderCameras } from "../../lib/renderer.mjs";
import { readDoc, mergeSceneLayout } from "../../lib/store.mjs";
const base = mergeSceneLayout(await readDoc("scene","classroom"), await readDoc("layout","classroom-a"));
for (const model of ["simple","standard"]) {
  const merged = { ...base, id: "classroom-"+model, lighting: { ...(base.lighting||{}), model, sunDirection: [-0.45, 0.8, -0.35] } };
  const cams = [base.cameras.find(c=>c.id==="a-1")];
  const r = await renderCameras({ merged, cameras: cams, outDir: "data/shots" });
  console.log(model, r.shots[0].path, r.shots[0].ms+"ms", r.shots[0].bytes);
}
