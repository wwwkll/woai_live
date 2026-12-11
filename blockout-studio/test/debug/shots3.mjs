import { renderCameras } from "../../lib/renderer.mjs";
import { readDoc, mergeSceneLayout } from "../../lib/store.mjs";
const scene = await readDoc("scene","outdoor");
const layout = await readDoc("layout","outdoor-a");
const merged = mergeSceneLayout(scene, layout);
merged.id = "outdoor";
const cams = [
  { id:"o-1", name:"O1 透视", position:[4,6,16], target:[0,1.5,-2], fov:55, width:1280, height:720 },
  { id:"o-360", name:"O3 360全景", projection:"equirect", position:[0,2.5,0], width:4096, height:2048, cubeSize:1024 },
  { id:"o-fish", name:"O4 鱼眼", projection:"fisheye", position:[0,2.2,12], target:[0,1.5,-2], width:1200, height:1200, cubeSize:1024, fisheyeFov:180 },
];
const r = await renderCameras({ merged, cameras: cams, outDir: "data/shots" });
for (const s of r.shots) console.log(s.name, s.bytes+"B", s.ms+"ms");

