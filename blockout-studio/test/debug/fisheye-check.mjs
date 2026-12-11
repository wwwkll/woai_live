import { renderFisheye } from "../../lib/raster.mjs";
import { readDoc } from "../../lib/store.mjs";
import fs from "node:fs/promises";
const doc = await readDoc("scene", "arch-fantasy");
const r = renderFisheye({ merged: doc, camera: { position: [0, 12, 26], target: [0, 6, 0] }, width: 900, height: 900, cubeSize: 512, fovDeg: 180 });
await fs.writeFile("data/shots/fisheye-test.png", r.png);
console.log(r.png.length);
