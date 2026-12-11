// 造形工具测试：轮廓拉伸、带洞的墙、圆柱、阵列，以及出图。
import fs from 'node:fs/promises';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { extrudeProfile, wallWithOpenings, cylinderSolid, meshObject, arrayCopies, boundsOfPositions, smoothProfile, loftProfiles, revolveProfile, panelSolid, openingPolygon, pointInPolygon, hollowPrism, curvedRoof } from '../lib/shapes.mjs';

const ok = (c, m) => { if (!c) throw new Error(`断言失败：${m}`); console.log(`  ✓ ${m}`); };
const here = path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, '$1'));

// 1. 轮廓拉伸：4 点矩形，2 个三角面封顶 + 8 个侧面
const box = extrudeProfile([[0, 0], [4, 0], [4, 3], [0, 3]], { height: 3 });
ok(box.length / 9 === 12, `矩形拉伸 12 个三角面（实际 ${box.length / 9}）`);
const bb = boundsOfPositions(box);
ok(Math.abs(bb.size[0] - 4) < 1e-6 && Math.abs(bb.size[1] - 3) < 1e-6 && Math.abs(bb.size[2] - 3) < 1e-6, '拉伸体尺寸 4×3×3');

// 2. 凹多边形也能拉伸（L 形）
const lshape = extrudeProfile([[0, 0], [6, 0], [6, 2], [2, 2], [2, 6], [0, 6]], { height: 4 });
ok(lshape.length / 9 > 12, `L 形轮廓拉伸 ${lshape.length / 9} 个三角面`);

// 3. 开洞：洞心不能被三角面盖住，墙的外形尺寸不变
const plain = wallWithOpenings({ from: [0, 0], to: [6, 0], height: 3, thickness: 0.2 });
const holed = wallWithOpenings({
  from: [0, 0], to: [6, 0], height: 3, thickness: 0.2,
  openings: [{ u: 1.5, v: 1.6, width: 1.2, height: 1.2 }, { u: 4.2, v: 1.5, width: 1, height: 2 }],
});
ok(plain.length / 9 === 10, `无洞墙 10 个三角面（前后两片 + 两端 + 顶面）`);
ok(holed.length / 9 > plain.length / 9, `开两个洞后三角面增加到 ${holed.length / 9}`);
const covered = (positions, u, v) => {
  for (let i = 0; i + 8 < positions.length; i += 9) {
    const t = [[positions[i], positions[i + 1]], [positions[i + 3], positions[i + 4]], [positions[i + 6], positions[i + 7]]];
    if (pointInPolygon([u, v], t)) return true;
  }
  return false;
};
ok(!covered(holed, 1.5, 1.6) && !covered(holed, 4.2, 1.5), '两个洞的中心是空的');
ok(covered(holed, 3, 1.5) && covered(holed, 0.5, 0.5), '洞口之间的墙还在');
const hb = boundsOfPositions(holed);
ok(Math.abs(hb.size[0] - 6) < 1e-6 && Math.abs(hb.size[2] - 0.2) < 1e-6, '墙的外形尺寸没变');

// 墙面面积要等于「墙面 - 洞口」，能查出洞口边缘漏缝或重面
const faceArea = (positions, half) => {
  let s = 0;
  for (let i = 0; i + 8 < positions.length; i += 9) {
    const z = [positions[i + 2], positions[i + 5], positions[i + 8]];
    if (!z.every((v) => Math.abs(v - half) < 1e-6)) continue;
    const ax = positions[i], ay = positions[i + 1];
    const bx = positions[i + 3], by = positions[i + 4];
    const cx = positions[i + 6], cy = positions[i + 7];
    s += Math.abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay)) / 2;
  }
  return s;
};
const rectWall = wallWithOpenings({
  from: [0, 0], to: [6, 0], height: 3, thickness: 0.2,
  openings: [{ u: 3, v: 2, width: 1, height: 2 }],
});
ok(Math.abs(faceArea(rectWall, 0.1) - 16) < 1e-3, `矩形窗墙面 16 平方米（实际 ${faceArea(rectWall, 0.1).toFixed(3)}）`);
const doorWall = wallWithOpenings({
  from: [0, 0], to: [6, 0], height: 3, thickness: 0.2,
  openings: [{ u: 3, v: 1.5, width: 1.6, height: 3 }],
});
ok(Math.abs(faceArea(doorWall, 0.1) - 13.2) < 1e-3, `落地门墙面 13.2 平方米（实际 ${faceArea(doorWall, 0.1).toFixed(3)}）`);

// 4. 拱形与圆窗：曲线边也要是空的
const arch = wallWithOpenings({ from: [0, 0], to: [6, 0], height: 4, thickness: 0.2, openings: [{ u: 3, v: 1.4, width: 2, height: 2.8, shape: 'arch' }] });
ok(!covered(arch, 3, 1.0) && !covered(arch, 3, 2.5), '圆拱洞中间是空的');
ok(covered(arch, 3, 3.9), '拱顶上方还有墙');
const circle = openingPolygon({ u: 3, v: 2, width: 2, height: 2, shape: 'circle' }, 6, 4);
ok(circle.length === 20, `圆窗轮廓 ${circle.length} 个点`);

// 5. 圆柱
const cyl = cylinderSolid({ radius: 1, height: 2, segments: 8 });
ok(cyl.length / 9 === 32, `八边形柱 32 个三角面（实际 ${cyl.length / 9}）`);

// 5. 阵列
const src = meshObject({ id: 'col', label: '柱', positions: cyl });
const copies = arrayCopies(src, { count: 3, offset: [2, 0, 0], rows: 2, rowOffset: [0, 0, 3] });
ok(copies.length === 5, `阵列 3 列 × 2 行，除掉源物件生成 ${copies.length} 份`);
ok(copies[0].position[0] === src.position[0] + 2, '阵列第一份按列偏移');

// 6. 曲面：平滑轮廓 / 放样 / 旋转体 / 贴片
const smooth = smoothProfile([[0, 0], [4, 0], [4, 4], [0, 4]], { segments: 6 });
ok(smooth.length === 24, `4 个控制点细分 6 段得 24 个点（实际 ${smooth.length}）`);

const loft = loftProfiles([[0, 0], [4, 0], [4, 4], [0, 4]], [[1, 1], [3, 1], [3, 3], [1, 3]], { y0: 0, y1: 3, rings: 6, twist: 30 });
const lb = boundsOfPositions(loft);
ok(Math.abs(lb.size[1] - 3) < 1e-6, '放样高度 3 米');
ok(loft.length / 9 === 6 * 4 * 2 + 4, `放样 ${loft.length / 9} 个三角面（6 环 × 4 边 × 2 + 顶底各 2）`);

const rev = revolveProfile([[2, 0], [2, 3], [0, 4]], { segments: 12 });
ok(rev.length / 9 === 12 * 3 + 12, `旋转体 ${rev.length / 9} 个三角面（一段柱面 + 一段锥面 + 底面）`);

const panel = panelSolid({ center: [0, 1, 0], normal: [0, 0, 1], width: 1, height: 1 });
ok(panel.length / 9 === 12, '矩形贴片 12 个三角面');
const disc = panelSolid({ shape: 'disc', segments: 12 });
ok(disc.length / 9 === 12 * 4, `圆盘贴片 ${disc.length / 9} 个三角面（12 段，每段侧壁 2 + 两面各 1）`);

// 曲面物件要带上每个三角面的法线，否则出图会是条纹
const loftObj = meshObject({ id: 'twist', label: '建筑', positions: loft });
ok(Array.isArray(loftObj.normals) && loftObj.normals.length === loftObj.positions.length / 3, '曲面物件保存了三角形法线');
ok(Array.isArray(loftObj.vertexNormals) && loftObj.vertexNormals.length === loftObj.positions.length, '曲面物件保存了顶点法线');

// 空心体量与曲面屋顶
const hollow = hollowPrism({ outer: [[0, 0], [8, 0], [8, 6], [0, 6]], inner: [[2, 2], [6, 2], [6, 4], [2, 4]], height: 4 });
const hb2 = boundsOfPositions(hollow);
ok(Math.abs(hb2.size[0] - 8) < 1e-6 && Math.abs(hb2.size[1] - 4) < 1e-6, '空心体量尺寸 8×4×6');
const roof = curvedRoof({ from: [0, 0], to: [10, 0], width: 8, rise: 2.5, lift: 1 });
const rb = boundsOfPositions(roof);
ok(rb.size[1] > 2.5 && rb.size[1] < 4.2, `曲面屋顶高度 ${rb.size[1].toFixed(2)} 米（脊高 + 起翘）`);

// 7. 落地写文件、校验、出图
const file = path.join(here, '..', 'data', 'scenes', '_shapes-test.json');
const scene = {
  id: '_shapes-test', name: '造形测试', unit: 'meter',
  lighting: { sunDirection: [6, 10, 4] },
  objects: [
    { id: 'terrain', label: '地面', shape: 'terrain', position: [0, 0, 0], size: [40, 1, 40], resolution: 12, color: '#b9c4a8', heights: new Array(13 * 13).fill(0) },
    meshObject({ id: 'tower', label: '建筑', positions: extrudeProfile([[0, 0], [6, 0], [6, 4], [3, 7], [0, 4]], { height: 9 }) }),
    meshObject({ id: 'wall', label: '墙', positions: wallWithOpenings({ from: [0, 0], to: [6, 0], height: 9, thickness: 0.2, openings: [{ u: 1.5, v: 3, width: 1.4, height: 1.6 }] }) }),
    meshObject({ id: 'tower-cyl', label: '圆塔', positions: cylinderSolid({ center: [9, 3], radius: 1.6, height: 11, segments: 12 }) }),
  ],
  cameras: [{ id: 'c1', name: '测试机位', position: [12, 8, 16], target: [4, 4, 3], fov: 45, width: 640, height: 360 }],
};
await fs.writeFile(file, `${JSON.stringify(scene, null, 2)}\n`, 'utf8');
const out = execFileSync(process.execPath, ['bin/blockout.mjs', 'validate', '--file', file], { cwd: path.join(here, '..'), encoding: 'utf8' });
ok(JSON.parse(out).ok === true, '校验通过');

const { readDoc } = await import('../lib/store.mjs');
const { renderCameras } = await import('../lib/renderer.mjs');
const doc = await readDoc('scene', '_shapes-test');
doc.id = '_shapes-test';
const r = await renderCameras({ merged: doc, cameras: doc.cameras, outDir: 'data/shots' });
ok(r.shots[0] && r.shots[0].bytes > 2000, `出图成功 ${r.shots[0].bytes} 字节`);

await fs.unlink(file);
console.log('\n造形工具测试通过。');
