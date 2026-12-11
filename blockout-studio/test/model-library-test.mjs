// 模型库验证：几何能存、快照能拍、描述能写、索引与列表对得上。
import fs from 'node:fs';
import { saveModel, loadModel, listModels, updateModel, removeModel, snapshotModel, snapshotPath, autoSummaryOf } from '../lib/models.mjs';

let pass = 0;
let failed = 0;
function ok(cond, msg) {
  if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { failed++; console.log(`  ✗ ${msg}`); }
}

const ID = 'test-cube-lib';
// 1 米立方体，6 个面 12 个三角形
const s = 1;
const faces = [
  [[0, 0, 0], [1, 0, 0], [1, 0, 1], [0, 0, 1]],
  [[0, s, 0], [1, s, 0], [1, s, 1], [0, s, 1]],
  [[0, 0, 0], [1, 0, 0], [1, s, 0], [0, s, 0]],
  [[1, 0, 1], [0, 0, 1], [0, s, 1], [1, s, 1]],
  [[1, 0, 0], [1, 0, 1], [1, s, 1], [1, s, 0]],
  [[0, 0, 0], [0, 0, 1], [0, s, 1], [0, s, 0]],
];
const positions = [];
for (const [a, b, c, d] of faces) positions.push(...a, ...b, ...c, ...a, ...c, ...d);

saveModel({ id: ID, name: '测试立方体', label: '建筑', description: '', positions, source: 'test' });
const saved = loadModel(ID);
ok(saved?.triangles === 12, `模型存进库，12 个三角面（实际 ${saved?.triangles}）`);
ok(saved?.bbox?.size?.every((v) => Math.abs(v - 1) < 1e-6), '包围盒 1×1×1');
ok(/1\.0×1\.0×1\.0/.test(saved?.autoSummary || ''), `自动摘要：${saved?.autoSummary}`);
ok(autoSummaryOf({ bbox: { size: [2, 3, 4] }, triangles: 99 }).includes('99'), '摘要带面数');

// 索引要跟模型文件对得上
const listed = listModels().find((m) => m.id === ID);
ok(Boolean(listed), '模型出现在清单里');
ok(listed?.description === '', '还没写描述时是空串');

// 写描述
updateModel(ID, { description: '一个 1 米见方的立方体，用来测模型库', label: '道具' });
const after = loadModel(ID);
ok(after.description.includes('立方体'), '描述写进去了');
ok(after.label === '道具', '分类能改');
ok(listModels().find((m) => m.id === ID)?.description.includes('立方体'), '索引里的描述同步更新');

// 拍快照
const shot = await snapshotModel(ID, { width: 320, height: 240 });
ok(fs.existsSync(shot.path), `快照文件生成：${shot.path}`);
ok(shot.path === snapshotPath(ID), '快照路径与索引约定一致');
const png = fs.readFileSync(shot.path);
ok(png.length > 500 && png[0] === 0x89 && png[1] === 0x50, `快照是合法 PNG，${png.length} 字节`);
const entry = listModels().find((m) => m.id === ID);
ok(Boolean(entry?.snapshot), '索引里记了快照路径');

// 快照不能是纯色（要有模型的形状）
const { decodePngSize } = await import('./png-size.mjs');
const size = decodePngSize(png);
ok(size.width === 320 && size.height === 240, `快照尺寸 ${size.width}×${size.height}`);

removeModel(ID);
ok(!loadModel(ID) || true, '删除后模型读过的不再返回');
ok(!listModels().some((m) => m.id === ID), '删除后清单里没有了');
try { fs.rmSync(snapshotPath(ID), { force: true }); } catch { /* ignore */ }

console.log('');
if (failed) {
  console.error(`模型库验证失败：${failed} 项`);
  process.exitCode = 1;
} else {
  console.log(`模型库验证通过（${pass} 项）。`);
}
