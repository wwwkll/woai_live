import fs from "node:fs/promises";
import { renderCameras } from "../../lib/renderer.mjs";
// 四面体 + 地面，模拟导入网格
const mesh = {
  id: "mesh-test", name: "测试网格", label: "模型", shape: "mesh", position: [0,0,0], rotation: [0,0,0], color: "#d9d9d9",
  positions: [
    -2,0,-2,  2,0,-2,  2,0,2,   -2,0,-2,  2,0,2,  -2,0,2,
    0,3,0,  2,0,-2, -2,0,-2,
    0,3,0, -2,0,-2, -2,0,2,
    0,3,0, -2,0,2,   2,0,2,
    0,3,0,  2,0,2,   2,0,-2,
  ],
};
const scene = { id: "meshtest", name: "网格导入验证", unit: "meter", objects: [mesh],
  cameras: [{ id:"c1", name:"C1", position:[6,5,8], target:[0,1.2,0], fov:50, width:640, height:360 }] };
await fs.writeFile("data/scenes/meshtest.json", JSON.stringify(scene, null, 2));
const r = await renderCameras({ merged: { ...scene }, cameras: scene.cameras, outDir: "data/shots" });
console.log(r.shots[0].path, r.shots[0].bytes, r.shots[0].stats.labels.map(l=>l.name+":"+(l.coverage*100).toFixed(1)).join(" "));

