// 渲染 E01 教室：白模 + depth(inv)/lineart 控制图
import { readDoc, mergeSceneLayout, shotsDir } from './lib/store.mjs';
import { renderCameras, renderControls } from './lib/renderer.mjs';

const scene = await readDoc('scene', 'classroom');
const merged = mergeSceneLayout(scene, null);
for (const camId of ['s01', 's02', 's10', 'overview']) {
  const cam = merged.cameras.find(c => c.id === camId);
  const r = await renderCameras({ merged, cameras: [cam], width: 1280, height: 720, outDir: shotsDir() });
  console.log(camId, 'white:', r.shots[0].path, r.shots[0].ms + 'ms');
  const c = await renderControls({ merged, camera: cam, width: 1280, height: 720,
    outDir: shotsDir(), controls: ['depth', 'lineart'], depthMode: 'inverse' });
  console.log(camId, 'controls:', JSON.stringify(c.files));
}
