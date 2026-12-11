import { renderCameras } from "../../lib/renderer.mjs";
import { readDoc } from "../../lib/store.mjs";
const doc = await readDoc("scene","arch-exotic");
doc.id = "arch-exotic";
const r = await renderCameras({ merged: doc, cameras: doc.cameras, outDir: "data/shots" });
for (const s of r.shots) console.log(s.path, s.bytes, s.ms+"ms");
