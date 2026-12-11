// 端到端：出图 + 标签统计 + 画面描述 + 改场景后再出图。
import fs from 'node:fs/promises';
import path from 'node:path';
import { readDoc, applyOps, mergeSceneLayout, shotsDir } from '../lib/store.mjs';
import { seedIfEmpty } from '../lib/seed.mjs';
import { renderCameras } from '../lib/renderer.mjs';
import { describeImage } from '../shared/describe.mjs';

function ok(cond, msg) {
  if (!cond) throw new Error(`断言失败：${msg}`);
  console.log(`  ✓ ${msg}`);
}

await seedIfEmpty();
const scene = await readDoc('scene', 'classroom');
ok(scene && scene.objects.length > 10, '教室场景已就绪');

// 先把两个人放回教室中排，保证起点固定
await applyOps('layout', 'classroom-a', [
  { op: 'update_object', id: 'student-1', patch: { position: [-0.9, 0, 1.0] } },
  { op: 'update_object', id: 'student-2', patch: { position: [0.9, 0, 1.0] } },
]);

const layout1 = await readDoc('layout', 'classroom-a');
const merged1 = mergeSceneLayout(scene, layout1);
ok(merged1.cameras.length >= 2, `摆位A有 ${merged1.cameras.length} 个机位`);

console.log('· 第一次出图（纯 CPU，不占显卡）');
const perspCams = merged1.cameras.filter((c) => (c.projection || 'perspective') === 'perspective');
const r1 = await renderCameras({ merged: merged1, cameras: perspCams, outDir: shotsDir() });
ok(r1.shots.length === perspCams.length, `出 ${r1.shots.length} 张透视图`);
for (const s of r1.shots) {
  const st = await fs.stat(s.path);
  ok(st.size > 5000, `${path.basename(s.path)} 落盘 ${st.size} 字节（${s.ms}ms）`);
  ok(s.stats.labels.length >= 3, `${path.basename(s.path)} 识别到 ${s.stats.labels.length} 类标签`);
  console.log(`    标签：${s.stats.labels.map((l) => `${l.name}${(l.coverage * 100).toFixed(1)}%`).join(' ')}`);
  console.log(`    描述：${describeImage(s.stats, { title: s.camera.name })}`);
}

console.log('· 用补丁把两个人挪到窗边，再拍同一机位');
await applyOps('layout', 'classroom-a', [
  { op: 'update_object', id: 'student-1', patch: { position: [2.6, 0, 1.4] } },
  { op: 'update_object', id: 'student-2', patch: { position: [2.6, 0, 0.2] } },
]);
const layout2 = await readDoc('layout', 'classroom-a');
const merged2 = mergeSceneLayout(scene, layout2);
const r2 = await renderCameras({ merged: merged2, cameras: [merged2.cameras[0]], outDir: shotsDir() });
ok(r2.shots.length === 1, '改完再出一张');
const d1 = describeImage(r1.shots[0].stats, { title: 'A1' });
const d2 = describeImage(r2.shots[0].stats, { title: 'A1' });
ok(d1 !== d2, '两个人的位置变化反映在画面描述里');
const people2 = r2.shots[0].stats.labels.find((l) => l.name === '人物');
ok(people2 && people2.coverage > 0.01, `改动后人物占画面 ${((people2?.coverage || 0) * 100).toFixed(1)}%，被认出来了`);
console.log(`    改动后：${d2}`);

// 恢复起点，方便反复跑
await applyOps('layout', 'classroom-a', [
  { op: 'update_object', id: 'student-1', patch: { position: [-0.9, 0, 1.0] } },
  { op: 'update_object', id: 'student-2', patch: { position: [0.9, 0, 1.0] } },
]);

console.log('\n完成。图片在 data/shots/');
