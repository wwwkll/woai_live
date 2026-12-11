import { renderCameras } from "../../lib/renderer.mjs";
import { readDoc } from "../../lib/store.mjs";
const doc = await readDoc("scene","wall-test"); doc.id="wall-test";
const r = await renderCameras({ merged: doc, cameras: doc.cameras, outDir:"data/shots" });
console.log(r.shots[0].path);
