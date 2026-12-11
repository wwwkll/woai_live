// 空教室全景白模：去掉所有人物（老师+学生），只留房间+桌椅，供母版用
import { readDoc, mergeSceneLayout, shotsDir } from './lib/store.mjs';
import { renderCameras } from './lib/renderer.mjs';

const scene = await readDoc('scene', 'classroom');
const kept = scene.objects.filter(o => o.label !== '人物' && o.id !== 'door-w');
scene.objects = kept;
const merged = mergeSceneLayout(scene, null);
console.log('objects left:', merged.objects.length);
const cam = { id: 'pano-empty', name: '空教室360全景', projection: 'equirect',
  position: [-1.275, 1.6, 0.1], width: 2048, height: 1024, cubeSize: 1024, yaw: Math.PI };
const out = await renderCameras({ merged: merged, cameras: [cam], outDir: shotsDir() });
console.log('pano:', out.shots[0].path, out.shots[0].ms + 'ms');
