import { renderCameras } from "../../lib/renderer.mjs";
import { readDoc } from "../../lib/store.mjs";
const doc = await readDoc("scene","arch-exotic");
const cams = [
  { id: "p1", name: "塔近", position: [-9, 9, 12], target: [-4, 8, 0], fov: 38, width: 900, height: 700 },
  { id: "p2", name: "塔仰", position: [-8, 2.5, 9], target: [-4, 10, 0], fov: 55, width: 900, height: 700 },
  { id: "p3", name: "塔顶", position: [-7, 18, 9], target: [-4, 13, 0], fov: 40, width: 900, height: 700 },
];
const r = await renderCameras({ merged: doc, cameras: cams, outDir: "data/shots" });
for (const s of r.shots) console.log(s.path, s.bytes);
