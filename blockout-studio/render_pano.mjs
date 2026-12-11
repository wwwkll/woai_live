// 渲染教室 360 全景（等距柱状），供 FLUX 全景生成用
import { readDoc, mergeSceneLayout, shotsDir } from './lib/store.mjs';
import { renderCameras } from './lib/renderer.mjs';

const scene = await readDoc('scene', 'classroom');
const merged = mergeSceneLayout(scene, null);
const cam = { id: 'pano', name: '教室360全景', projection: 'equirect',
  position: [0, 1.6, 3.55], width: 2048, height: 1024, cubeSize: 1024 };
const r = await renderCameras({ merged, cameras: [cam], outDir: shotsDir() });
console.log('pano:', r.shots[0].path, r.shots[0].bytes + 'B', r.shots[0].ms + 'ms');
