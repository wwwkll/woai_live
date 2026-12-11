import { renderCameras } from "../lib/renderer.mjs";
import { readDoc } from "../lib/store.mjs";
const scene = await readDoc("scene","outdoor");
const merged = { id:"terrain-demo", objects: scene.objects, lighting:{sunDirection:[6,8,4]} };
const cams = [
  { id:"t-persp", projection:"perspective", position:[10,9,22], target:[0,0,-2], lens:28, width:960, height:540 },
  { id:"t-pano", projection:"equirect", position:[0,4,14], width:2048, height:1024, cubeSize:512 },
];
const r = await renderCameras({ merged, cameras: cams, outDir: "data/shots" });
for (const s of r.shots) console.log(s.name, s.ms+"ms", s.stats.labels.map(l=>`${l.name}:${(l.coverage*100).toFixed(1)}`).join(" "));
