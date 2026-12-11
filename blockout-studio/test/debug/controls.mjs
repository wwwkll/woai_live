import { renderCameras, renderControls } from "../../lib/renderer.mjs";
import { readDoc, mergeSceneLayout } from "../../lib/store.mjs";
const scene = await readDoc("scene","outdoor");
const layout = await readDoc("layout","outdoor-a");
const merged = mergeSceneLayout(scene, layout); merged.id = "outdoor";
const cam = merged.cameras.find(c=>c.id==="o-1");
console.log(JSON.stringify(await renderControls({ merged, camera: cam, width: 1280, height: 720, outDir: "data/shots", controls: ["depth","lineart","normal"] }), null, 1));
