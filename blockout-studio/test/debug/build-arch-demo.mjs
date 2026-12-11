// 造形工具演示：三层办公楼 + 圆塔 + 柱廊 + 雨篷
// 只用 lib/shapes.mjs 的四个造形函数，产出普通场景 JSON。
import fs from 'node:fs';
import { extrudeProfile, wallWithOpenings, cylinderSolid, meshObject, arrayCopies } from '../../lib/shapes.mjs';

const doc = {
  id: 'arch-demo',
  name: '造形演示',
  unit: 'meter',
  lighting: { sunDirection: [8, 12, 6], sunIntensity: 1.7, ambient: 0.42 },
  objects: [],
  cameras: [
    { id: 'd-1', name: '西南 3/4', position: [26, 13, 34], target: [7, 5, 4], fov: 42, width: 1280, height: 720 },
    { id: 'd-2', name: '街景低角', position: [14, 1.8, 26], target: [6, 6, 2], fov: 55, width: 1280, height: 720 },
  ],
};

const res = 32;
const side = res + 1;
doc.objects.push({
  id: 'terrain', name: '地面', label: '地面', shape: 'terrain',
  position: [0, 0, 0], size: [80, 1, 80], resolution: res,
  color: '#b9c4a8', heights: new Array(side * side).fill(0),
});

function add(obj) {
  doc.objects.push(obj);
  return obj;
}

const W = 16;
const D = 10;
const FLOORS = 3;
const H = 3.4;

// 四面外墙：每层 5 扇窗
const floors = [0, 1, 2];
const windowU = [2, 5, 8, 11, 14];
function openings(skip) {
  const list = [];
  for (const f of floors) {
    for (const u of windowU) {
      if (skip?.(u, f)) continue;
      list.push({ u, v: f * H + 1.9, width: 1.8, height: 1.7 });
    }
  }
  return list;
}

add(meshObject({
  id: 'wall-front', name: '前墙', label: '墙', color: '#e2e5ea',
  positions: wallWithOpenings({ from: [0, 0], to: [W, 0], height: FLOORS * H, thickness: 0.3, openings: openings() }),
}));
// 大门：底层中间留一个 2.4 宽 2.6 高的洞
add(meshObject({
  id: 'wall-entrance', name: '入口墙', label: '墙', color: '#e2e5ea',
  positions: wallWithOpenings({
    from: [0, 0], to: [W, 0], height: FLOORS * H, thickness: 0.06,
    openings: [{ u: 8, v: 1.3, width: 2.6, height: 2.6 }],
  }),
}));
add(meshObject({
  id: 'wall-back', name: '正立面', label: '墙', color: '#d8dce3',
  positions: wallWithOpenings({
    from: [W, D], to: [0, D], height: FLOORS * H, thickness: 0.3,
    openings: [...openings((u, f) => f === 0 && (u === 5 || u === 11)), { u: 8, v: 1.35, width: 2.8, height: 2.7 }],
  }),
}));
add(meshObject({
  id: 'wall-left', name: '左墙', label: '墙', color: '#d8dce3',
  positions: wallWithOpenings({ from: [0, D], to: [0, 0], height: FLOORS * H, thickness: 0.3, openings: [] }),
}));
add(meshObject({
  id: 'wall-right', name: '右墙', label: '墙', color: '#d8dce3',
  positions: wallWithOpenings({ from: [W, 0], to: [W, D], height: FLOORS * H, thickness: 0.3, openings: [] }),
}));

// 楼板与屋面
for (const f of [1, 2]) {
  add(meshObject({
    id: `slab-${f}`, name: `楼板 ${f}`, label: '楼板', color: '#cfcac2',
    positions: extrudeProfile([[0, 0], [W, 0], [W, D], [0, D]], { y0: f * H, height: 0.25 }),
  }));
}
add(meshObject({
  id: 'roof', name: '屋面', label: '屋面', color: '#c9c2b4',
  positions: extrudeProfile([[-0.6, -0.6], [W + 0.6, -0.6], [W + 0.6, D + 0.6], [-0.6, D + 0.6]], { y0: FLOORS * H, height: 0.35 }),
}));

// 圆塔：八边形近似，跟主楼咬合
add(meshObject({
  id: 'tower', name: '圆塔', label: '建筑', color: '#d5d0c8',
  positions: (() => {
    const r = 2.6;
    const pts = [];
    for (let i = 0; i < 16; i++) {
      const a = (i / 16) * Math.PI * 2;
      pts.push([W + 2 - r + Math.cos(a) * r, 5 + Math.sin(a) * r]);
    }
    return extrudeProfile(pts, { y0: 0, height: 13.5 });
  })(),
}));

// 雨篷：入口上方一块薄板
add(meshObject({
  id: 'canopy', name: '雨篷', label: '雨篷', color: '#c9c2b4',
  positions: extrudeProfile([[5.6, 9.6], [10.4, 9.6], [10.4, 12.4], [5.6, 12.4]], { y0: 3.1, height: 0.22 }),
}));

// 柱廊：一根柱子阵列成五根
const col = add(meshObject({
  id: 'col-1', name: '柱一', label: '柱', color: '#d8d5cf',
  positions: cylinderSolid({ center: [6.1, 11.8], radius: 0.28, height: 3.1, segments: 16 }),
}));
for (const c of arrayCopies(col, { count: 5, offset: [1.0, 0, 0], prefix: 'col' })) doc.objects.push(c);

fs.writeFileSync('data/scenes/arch-demo.json', `${JSON.stringify(doc, null, 2)}\n`, 'utf8');
const meshes = doc.objects.filter((o) => o.shape === 'mesh');
console.log('物件', doc.objects.length, '网格', meshes.length, '三角面', meshes.reduce((s, o) => s + o.positions.length / 9, 0));
