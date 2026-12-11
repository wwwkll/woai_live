import { readDoc, mergeSceneLayout } from './lib/store.mjs';
import { renderBuffers } from './lib/raster.mjs';
import fs from 'node:fs';

const scene = await readDoc('scene', 'classroom');
scene.objects = scene.objects.filter(o => o.label !== '人物');
const merged = mergeSceneLayout(scene, null);
const basis = { f: [0, 1, 0], right: [-1, 0, 0], up: [0, 0, -1] };
for (const s of [128, 1024]) {
  const b = renderBuffers({ merged: merged, camera: { position: [-1.275, 1.6, 0.1], fov: 90 }, width: s, height: s, basis: basis });
  // crude PPM dump
  let ppm = 'P6\n' + s + ' ' + s + '\n255\n';
  ppm = Buffer.concat([Buffer.from(ppm), Buffer.from(b.rgb)]);
  fs.writeFileSync('data/shots/upface-' + s + '.ppm', ppm);
  let finite = 0;
  for (let i = 0; i < b.zbuf.length; i++) if (Number.isFinite(b.zbuf[i])) finite++;
  console.log('size=' + s, 'finite=' + finite + '/' + b.zbuf.length);
}
