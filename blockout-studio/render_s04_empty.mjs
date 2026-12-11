// 用引擎重新渲染 S04 机位的空景白模与深度图：去掉所有人物对象（躯干、头、脸），
// 房间、课桌、窗、投影盒保持原样。输出到 空景/ 目录。
import fs from 'node:fs/promises';
import path from 'node:path';
import { readDoc, findDoc, mergeSceneLayout } from './lib/store.mjs';
import { renderCameras, renderControls } from './lib/renderer.mjs';

const OUT = 'C:\\woai_live\\temp\\实测结果素材\\2026-12-05_爽剧2_全链仿真第六轮\\空景';

const scene = await findDoc('scene', 'EP01-LOC01');
if (!scene) throw new Error('读不到场景 EP01-LOC01');

const layout = await findDoc('layout', 'ep01-r6-s04-k1');
if (!layout) throw new Error('读不到摆位 ep01-r6-s04-k1');

const merged = mergeSceneLayout(scene, layout);

// 去掉所有人物对象：躯干、头、脸都归在同一 label 下
const before = merged.objects.length;
merged.objects = merged.objects.filter((o) => o.label !== '人物');
console.log('物件数', before, '->', merged.objects.length, '（去掉人物）');

const cam = merged.cameras.find((c) => c.id === 'S04');
if (!cam) throw new Error('摆位里没有 S04 机位');

const W = 2560, H = 1440;
const r = await renderCameras({ merged, cameras: [{ ...cam, width: W, height: H }], width: W, height: H, outDir: OUT });
console.log('空景白模:', r.shots[0].path, r.shots[0].ms + 'ms');

const c = await renderControls({
  merged, camera: { ...cam, width: W, height: H }, width: W, height: H,
  outDir: OUT, controls: ['depth'], depthMode: 'inverse',
});
console.log('空景深度:', JSON.stringify(c.files));
