import { renderControls } from "../../lib/renderer.mjs";
import { readDoc, mergeSceneLayout } from "../../lib/store.mjs";
const scene = await readDoc("scene","outdoor");
const merged = mergeSceneLayout(scene, await readDoc("layout","outdoor-a"));
const cam = merged.cameras.find(c=>c.id==="o-1");
await renderControls({ merged, camera: cam, width: 1280, height: 720, outDir: "data/shots", controls:["depth"], depthMode:"inverse" });
console.log("inverse done");
