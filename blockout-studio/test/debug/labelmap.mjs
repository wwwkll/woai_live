import { renderLabelColors } from "../../lib/renderer.mjs";
import { readDoc, mergeSceneLayout } from "../../lib/store.mjs";
const scene = await readDoc("scene","outdoor");
const merged = mergeSceneLayout(scene, await readDoc("layout","outdoor-a")); merged.id="outdoor";
const cam = merged.cameras.find(c=>c.id==="o-1");
const r1 = await renderLabelColors({ merged, camera: cam, width: 1280, height: 720, outDir: "data/shots", mode: "category" });
console.log(r1.path); console.log(r1.legend.slice(0,4).map(l=>`${l.name}:${l.color}:${l.coverage}%`).join(" | "));
const r2 = await renderLabelColors({ merged, camera: cam, width: 1280, height: 720, outDir: "data/shots", mode: "object" });
console.log(r2.path); console.log(r2.legend.length, "个元素");
