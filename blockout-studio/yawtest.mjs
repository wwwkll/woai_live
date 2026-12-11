import { readDoc, mergeSceneLayout } from './lib/store.mjs';
import { renderCameras } from './lib/renderer.mjs';
import fs from 'node:fs';

const scene = await readDoc('scene', 'classroom');
scene.objects = scene.objects.filter(o => o.label !== '人物');
const merged = mergeSceneLayout(scene, null);
for (const [tag, yaw] of [['y0', 0], ['yPI', Math.PI]]) {
  const cam = { id: tag, projection: 'equirect', position: [-1.275, 1.6, 0.1], width: 256, height: 128, cubeSize: 128, yaw };
  const r = await renderCameras({ merged: merged, cameras: [cam], outDir: null });
  fs.writeFileSync('data/shots/yaw-' + tag + '.png', r.shots[0].png);
  console.log(tag, 'bytes=' + r.shots[0].png.length);
}
