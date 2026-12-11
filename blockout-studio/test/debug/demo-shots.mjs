import { renderCameras } from "../../lib/renderer.mjs";
import { readDoc, mergeSceneLayout } from "../../lib/store.mjs";
const scene = await readDoc("scene","outdoor");
const layout = await readDoc("layout","outdoor-a");
const merged = mergeSceneLayout(scene, layout);
merged.id = "outdoor";
const cams = [
  { id:"o-1", name:"O1 全景", position:[4,6,16], target:[0,1.5,-2], fov:55, width:1280, height:720 },
  { id:"o-pano", name:"360全景", projection:"equirect", position:[0,2.2,10], width:2048, height:1024, cubeSize:640 },
];
const r = await renderCameras({ merged, cameras: cams, outDir: "data/shots" });
for (const s of r.shots) console.log(s.name, s.bytes+"B", s.ms+"ms", s.stats.labels.map(l=>`${l.name}:${(l.coverage*100).toFixed(1)}`).join(" "));

