// 俯拍机位（S02）空景：去掉所有人物对象，只留教室与桌椅。
import { findDoc, mergeSceneLayout } from './lib/store.mjs';
import { renderCameras, renderControls } from './lib/renderer.mjs';

const OUT = 'C:\\woai_live\\temp\\实测结果素材\\2026-12-05_爽剧2_全链仿真第六轮\\空景';
const LAYOUT = process.argv[2] || 'ep01-r6-s02-k1';
const CAM = process.argv[3] || 'S02';
const label = process.argv[4] || 'S02';

const scene = await findDoc('scene', 'EP01-LOC01');
const layout = await findDoc('layout', LAYOUT);
if (!scene) throw new Error('读不到场景');
if (!layout) throw new Error('读不到摆位 ' + LAYOUT);

const merged = mergeSceneLayout(scene, layout);
const before = merged.objects.length;
merged.objects = merged.objects.filter((o) => o.label !== '人物');
console.log('物件数', before, '->', merged.objects.length, '（去掉人物）');

const cam = merged.cameras.find((c) => c.id === CAM) || merged.cameras[0];
if (!cam) throw new Error('摆位里没有机位');
console.log('机位:', cam.id, cam.name, cam.position);

const W = 2560, H = 1440;
const r = await renderCameras({ merged, cameras: [{ ...cam, width: W, height: H }], width: W, height: H, outDir: OUT });
console.log('空景白模:', r.shots[0].path, r.shots[0].ms + 'ms');

const c = await renderControls({
  merged, camera: { ...cam, width: W, height: H }, width: W, height: H,
  outDir: OUT, controls: ['depth'], depthMode: 'inverse',
});
console.log('空景深度:', JSON.stringify(c.files));
