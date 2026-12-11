import { renderCameras } from "../../lib/renderer.mjs";
import { readDoc } from "../../lib/store.mjs";
import { describeImage, lensInfo, facingText, detectArrays } from "../../shared/describe.mjs";
const d = await readDoc("scene", "classroom");
const cams = [
  { id: "front", name: "教室正面", position: [0, 1.6, 4], target: [0, 1.2, -2], fov: 55 },
  { id: "side", name: "侧面看学生", position: [4.5, 1.4, 0.5], target: [-1, 1.1, -2], lens: 35 },
];
const out = await renderCameras({ merged: d, cameras: cams, width: 640, height: 360 });
for (const s of out.shots) {
  console.log("=".repeat(30), s.camera.name);
  console.log(describeImage(s.stats, { camera: { ...s.camera, width: 640, height: 360 } }));
}
console.log("镜头分档:", JSON.stringify(lensInfo({ lens: 18 })), JSON.stringify(lensInfo({ lens: 85 })));
console.log("朝向:", facingText(0, { position: [0,1,4], target: [0,1,0] }), "/", facingText(180, { position: [0,1,4], target: [0,1,0] }), "/", facingText(90, { position: [0,1,4], target: [0,1,0] }));

