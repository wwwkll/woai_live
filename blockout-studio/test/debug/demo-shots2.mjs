import { renderCameras } from "../../lib/renderer.mjs";
import { readDoc, mergeSceneLayout } from "../../lib/store.mjs";
const scene = await readDoc("scene","outdoor");
const layout = await readDoc("layout","outdoor-a");
const merged = mergeSceneLayout(scene, layout);
const cams = [
  { id:"pano-center", name:"360全景（地形中心）", projection:"equirect", position:[0,2.5,0], width:2048, height:1024, cubeSize:640 },
  { id:"fish", name:"鱼眼", projection:"fisheye", position:[0,2.2,12], target:[0,1.5,-2], width:900, height:900, cubeSize:640, fisheyeFov:180 },
];
const r = await renderCameras({ merged, cameras: cams, outDir: "data/shots" });
for (const s of r.shots) console.log(s.name, s.bytes+"B", s.ms+"ms");
