import { renderCameras } from "../../lib/renderer.mjs";
import { readDoc } from "../../lib/store.mjs";
import { describeImage } from "../../shared/describe.mjs";
const d = await readDoc("scene", "describe-demo");
const out = await renderCameras({ merged: d, cameras: d.cameras, width: 640, height: 360, outDir: "data/shots" });
for (const s of out.shots) {
  console.log("=".repeat(24), s.camera.name);
  console.log(describeImage(s.stats, { camera: { ...s.camera, width: 640, height: 360 } }));
}
