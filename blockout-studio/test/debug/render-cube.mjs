import { renderCameras } from "../../lib/renderer.mjs";
import fs from "node:fs/promises";
const scene = JSON.parse(await fs.readFile("data/tmp/cube-scene.json","utf8"));
const r = await renderCameras({ merged: scene, cameras: scene.cameras, outDir: "data/shots" });
console.log("render", r.shots[0].bytes, r.shots[0].stats.labels.map(l=>l.name).join(","));
