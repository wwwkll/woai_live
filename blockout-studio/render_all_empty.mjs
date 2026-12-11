// 批量渲染全部机位的空景白模与深度图：按 layout 名 + 机位 id 逐个出。
// 用法：node render_all_empty.mjs
import { findDoc, mergeSceneLayout } from './lib/store.mjs';
import { renderCameras, renderControls } from './lib/renderer.mjs';

const OUT = 'C:\\woai_live\\temp\\实测结果素材\\2026-12-05_爽剧2_全链仿真第六轮\\空景';

// 18 个不重复机位：layout 名、机位 id、输出短名
const TARGETS = [
  ['ep01-r6-s01-k1', 'S01-起幅', 'S01'],
  ['ep01-r6-s01-k2', 'S01-末端', 'S01K2'],
  ['ep01-r6-s02-k1', 'S02', 'S02'],
  ['ep01-r6-s03-k1', 'S03', 'S03'],
  ['ep01-r6-s03-k2', 'S03-落点', 'S03K2'],
  ['ep01-r6-s04-k1', 'S04', 'S04'],
  ['ep01-r6-s04-k1', 'S04-落点', 'S04K2'],
  ['ep01-r6-s05-k1', 'S05', 'S05'],
  ['ep01-r6-s09-k1', 'S09', 'S09'],
  ['ep01-r6-s10-k1', 'S10-起幅', 'S10'],
  ['ep01-r6-s10-k1', 'S10-落点', 'S10K2'],
  ['ep01-r6-s12-k1', 'S12', 'S12'],
  ['ep01-r6-s13-k1', 'S13', 'S13'],
  ['ep01-r6-s14-k1', 'S14', 'S14'],
  ['ep01-r6-s15-k1', 'S15', 'S15'],
  ['ep01-r6-s16-k1', 'S16-起幅', 'S16'],
  ['ep01-r6-s16-k1', 'S16-落点', 'S16K2'],
  ['ep01-r6-s17-k1', 'S17', 'S17'],
];

const scene = await findDoc('scene', 'EP01-LOC01');
if (!scene) throw new Error('读不到场景 EP01-LOC01');

const W = 2560, H = 1440;
const ok = [], bad = [];

for (const [layoutName, camId, short] of TARGETS) {
  try {
    const layout = await findDoc('layout', layoutName);
    if (!layout) { bad.push([short, 'layout 缺失']); continue; }
    const merged = mergeSceneLayout(scene, layout);
    const before = merged.objects.length;
    merged.objects = merged.objects.filter((o) => o.label !== '人物');
    const cam = (merged.cameras || []).find((c) => c.id === camId);
    if (!cam) { bad.push([short, '机位缺失 ' + camId]); continue; }

    const r = await renderCameras({
      merged, cameras: [{ ...cam, id: short, width: W, height: H }],
      width: W, height: H, outDir: OUT,
    });
    const c = await renderControls({
      merged, camera: { ...cam, id: short, width: W, height: H }, width: W, height: H,
      outDir: OUT, controls: ['depth'], depthMode: 'inverse',
    });
    console.log('%s  OK  人物 %d->%d  %s  %s', short, before, merged.objects.length,
      r.shots[0].path.split('\\').pop(), JSON.stringify(c.files).split('\\').pop());
    ok.push(short);
  } catch (e) {
    console.log('%s  FAIL  %s', short, e.message);
    bad.push([short, e.message]);
  }
}

console.log('\n完成 %d 个，失败 %d 个', ok.length, bad.length);
if (bad.length) console.log('失败明细：', JSON.stringify(bad));
