import { renderControls, renderCameras } from "../../lib/renderer.mjs";
import { readDoc } from "../../lib/store.mjs";
const doc = await readDoc("scene", "outdoor");
const cam = { id: "n1", position: [8, 6, 16], target: [0, 1.5, 0], fov: 55, width: 900, height: 600 };
const c = await renderControls({ merged: doc, camera: cam, outDir: "data/shots", controls: ["depth", "lineart", "normal"] });
console.log(JSON.stringify(c.files));
