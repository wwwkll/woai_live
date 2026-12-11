// 给 4 个示范场景各拍 2 台机位，出白模图与彩色标注图，并生成一段描述。
import fs from 'node:fs/promises';
import path from 'node:path';
import { readDoc } from '../../lib/store.mjs';
import { renderCameras, renderLabelColors } from '../../lib/renderer.mjs';
import { describeImage } from '../../shared/describe.mjs';

const SCENES = [
  'demo-plaza', 'demo-classroom', 'demo-street', 'demo-living',
  'demo-nature', 'demo-bedroom', 'demo-office', 'demo-restaurant', 'demo-hospital', 'demo-warehouse',
];
const OUTDIR = path.resolve(process.cwd(), 'data/shots/demo');
const W = 1280;
const H = 720;

const results = [];
for (const id of SCENES) {
  const doc = await readDoc('scene', id);
  if (!doc) { console.error('没有场景', id); continue; }
  const merged = { ...doc, objects: doc.objects, cameras: doc.cameras };
  const { shots } = await renderCameras({ merged, cameras: doc.cameras, width: W, height: H, outDir: OUTDIR });
  for (const shot of shots) {
    const cam = { ...shot.camera, width: W, height: H };
    const colors = { ...(doc.palette || {}) };
    const text = describeImage(shot.stats, { camera: cam, colors });
    // 彩色标注图：同一台机位、按分类上色
    let labelPath = null;
    try {
      const lm = await renderLabelColors({ merged, camera: cam, width: W, height: H, outDir: OUTDIR, mode: 'category', palette: doc.palette || null });
      labelPath = lm.path;
    } catch (e) { console.error('标注图失败', e.message); }
    results.push({
      sceneId: id, sceneName: doc.name, camera: shot.camera, path: shot.path, labelPath,
      ms: shot.ms, text, legend: null,
    });
    console.log(`${id}/${shot.camera.id} ${shot.ms}ms -> ${path.basename(shot.path)}`);
  }
}

await fs.writeFile(path.resolve(process.cwd(), 'data/shots/demo/describe-results.json'), JSON.stringify(results, null, 2), 'utf8');
console.log('共', results.length, '张');
