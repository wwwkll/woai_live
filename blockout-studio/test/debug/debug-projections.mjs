import { renderCameras } from "../lib/renderer.mjs";
import { readDoc } from "../lib/store.mjs";
import { seedIfEmpty } from "../lib/seed.mjs";
await seedIfEmpty();
const scene = await readDoc("scene","classroom");
const layout = await readDoc("layout","classroom-a");
const merged = { id:"pano-test", objects: scene.objects, cameras: [] };
const cams = [
  { id:"p-persp", name:"透视参考", projection:"perspective", position:[0,1.7,-3.2], target:[0,1.1,3.0], lens: 24, width:960, height:540 },
  { id:"p-pano", name:"360全景", projection:"equirect", position:[0,1.6,1.0], width:2048, height:1024, cubeSize:512 },
  { id:"p-fish", name:"鱼眼", projection:"fisheye", position:[0,1.6,-3.2], target:[0,1.1,3.0], width:800, height:800, cubeSize:512, fisheyeFov:180 },
];
const r = await renderCameras({ merged, cameras: cams, outDir: "data/shots" });
for (const s of r.shots) console.log(s.name, s.bytes, s.ms+"ms", s.stats.labels.slice(0,4).map(l=>`${l.name}:${(l.coverage*100).toFixed(1)}`).join(" "));
