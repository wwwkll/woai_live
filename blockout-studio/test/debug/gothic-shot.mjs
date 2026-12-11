import { renderCameras } from "../../lib/renderer.mjs";
import { readDoc } from "../../lib/store.mjs";
const doc = await readDoc("scene","arch-fantasy");
const cams = [
  { id:"g1", name:"哥特正面", position:[-18, 12, 26], target:[-18, 16, 0], fov:40, width:900, height:700 },
];
const r = await renderCameras({ merged: doc, cameras: cams, outDir:"data/shots" });
console.log(r.shots[0].path);
