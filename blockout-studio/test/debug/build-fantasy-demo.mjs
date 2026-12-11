// 幻想建筑演示：哥特高塔、中式楼阁（曲面屋顶 + 月亮门）、未来扭转塔（中庭）
import fs from 'node:fs';
import {
  extrudeProfile, wallWithOpenings, cylinderSolid, meshObject, arrayCopies,
  loftProfiles, curvedRoof, hollowPrism, panelSolid, revolveProfile,
} from '../../lib/shapes.mjs';

const doc = {
  id: 'arch-fantasy',
  name: '幻想建筑演示',
  unit: 'meter',
  lighting: { sunDirection: [10, 16, 8], sunIntensity: 1.75, ambient: 0.42 },
  objects: [],
  cameras: [
    { id: 'f-1', name: '全景', position: [8, 22, 64], target: [0, 15, 0], fov: 42, width: 1280, height: 720 },
    { id: 'f-2', name: '哥特', position: [-34, 18, 26], target: [-20, 22, 0], fov: 45, width: 1280, height: 720 },
    { id: 'f-3', name: '中式', position: [16, 8, 22], target: [2, 6, 2], fov: 48, width: 1280, height: 720 },
    { id: 'f-360', name: '全景', projection: 'equirect', position: [0, 12, 26], yaw: 3.14159265, width: 2048, height: 1024 },
    { id: 'f-4', name: '未来', position: [40, 14, 32], target: [22, 18, 0], fov: 45, width: 1280, height: 720 },
  ],
};

const res = 40;
doc.objects.push({
  id: 'terrain', name: '地面', label: '地面', shape: 'terrain',
  position: [0, 0, 0], size: [120, 1, 120], resolution: res,
  color: '#b9c4a8', heights: new Array((res + 1) ** 2).fill(0),
});
const add = (o) => { doc.objects.push(o); return o; };
const shift = (positions, dx, dz) => {
  for (let i = 0; i < positions.length; i += 3) { positions[i] += dx; positions[i + 2] += dz; }
  return positions;
};

// ---------------- 哥特高塔 ----------------
const GX = -20, GZ = 0, GW = 7, GH = 30;
const levels = [4.5, 11.5, 18.5, 25.5];
const gothicOpenings = levels.map((v) => ({ u: GW / 2, v, width: 1.7, height: 4.2, shape: 'pointed' }));
for (const [i, [a, b]] of [
  [[GX, GZ], [GX + GW, GZ]],
  [[GX + GW, GZ], [GX + GW, GZ + GW]],
  [[GX + GW, GZ + GW], [GX, GZ + GW]],
  [[GX, GZ + GW], [GX, GZ]],
].entries()) {
  add(meshObject({
    id: `gothic-wall-${i + 1}`, name: `哥特塔墙 ${i + 1}`, label: '墙', color: '#dcd7cc',
    positions: wallWithOpenings({ from: a, to: b, height: GH, thickness: 0.6, openings: gothicOpenings }),
  }));
}
// 塔顶收成尖
add(meshObject({
  id: 'gothic-spire', name: '哥特尖顶', label: '尖顶', color: '#c9c2b4',
  positions: loftProfiles(
    [[0, 0], [GW, 0], [GW, GW], [0, GW]],
    [[GW / 2 - 0.15, GW / 2 - 0.15], [GW / 2 + 0.15, GW / 2 - 0.15], [GW / 2 + 0.15, GW / 2 + 0.15], [GW / 2 - 0.15, GW / 2 + 0.15]],
    { y0: GH, y1: GH + 18, rings: 12 },
  ).map((v, i) => (i % 3 === 0 ? v + GX : i % 3 === 2 ? v + GZ : v)),
}));
// 四角小尖塔
for (const [dx, dz] of [[0, 0], [GW, 0], [GW, GW], [0, GW]]) {
  add(meshObject({
    id: `pinnacle-${dx}-${dz}`, name: '角尖塔', label: '尖顶', color: '#c9c2b4',
    positions: shift(loftProfiles(
      [[-0.7, -0.7], [0.7, -0.7], [0.7, 0.7], [-0.7, 0.7]],
      [[-0.05, -0.05], [0.05, -0.05], [0.05, 0.05], [-0.05, 0.05]],
      { y0: GH, y1: GH + 6, rings: 6 },
    ), GX + dx, GZ + dz),
  }));
}

// ---------------- 中式楼阁 ----------------
const CX = 0, CZ = 2, CW = 11, CD = 8, CH = 4.4;
add(meshObject({
  id: 'pavilion-base', name: '台基', label: '台基', color: '#cfc7b8',
  positions: extrudeProfile([[CX - 1, CZ - 1], [CX + CW + 1, CZ - 1], [CX + CW + 1, CZ + CD + 1], [CX - 1, CZ + CD + 1]], { y0: 0, height: 0.9 }),
}));
// 檐柱
const colBase = add(meshObject({
  id: 'pillar-1', name: '檐柱一', label: '柱', color: '#8f2f2a',
  positions: cylinderSolid({ center: [CX + 0.9, CZ + 0.9], radius: 0.24, height: CH, y0: 0.9, segments: 16 }),
}));
for (const c of arrayCopies(colBase, { count: 4, offset: [3.1, 0, 0], prefix: 'pillar' })) doc.objects.push(c);
// 月亮门墙（拱形洞）
add(meshObject({
  id: 'pavilion-wall', name: '影壁', label: '墙', color: '#e6e0d4',
  positions: wallWithOpenings({
    from: [CX - 1, CZ + CD + 2.4], to: [CX + CW + 1, CZ + CD + 2.4],
    height: 3.6, thickness: 0.3,
    openings: [{ u: (CW + 2) / 2, v: 1.4, width: 3, height: 2.9, shape: 'arch' }],
  }),
}));
// 曲面屋顶
add(meshObject({
  id: 'pavilion-roof', name: '曲面屋顶', label: '屋顶', color: '#5d6b6f',
  positions: curvedRoof({
    from: [CX - 1.4, CZ + CD / 2], to: [CX + CW + 1.4, CZ + CD / 2],
    width: CD + 3.2, y0: 0.9 + CH, rise: 2.6, lift: 1.1, thickness: 0.3, segU: 20, segV: 14,
  }),
}));
// 栏板：台基三面矮墙，让楼阁有落地感
for (const [i, [a, b]] of [
  [[CX - 1, CZ - 1], [CX + CW + 1, CZ - 1]],
  [[CX - 1, CZ + CD + 1], [CX + CW + 1, CZ + CD + 1]],
  [[CX - 1, CZ - 1], [CX - 1, CZ + CD + 1]],
  [[CX + CW + 1, CZ - 1], [CX + CW + 1, CZ + CD + 1]],
].entries()) {
  add(meshObject({
    id: `railing-${i + 1}`, name: `栏板 ${i + 1}`, label: '栏板', color: '#ded7c8',
    positions: wallWithOpenings({ from: a, to: b, y0: 0.9, height: 0.95, thickness: 0.14 }),
  }));
}

// 楼阁里的彩窗
for (let k = 0; k < 4; k++) {
  add(meshObject({
    id: `lattice-${k + 1}`, name: `花窗 ${k + 1}`, label: '花窗', color: ['#c96a5a', '#c9a45a', '#6a92c9', '#7fc9a4'][k],
    positions: panelSolid({
      center: [CX + 2.6 + k * 2.1, 3.2, CZ + 0.15], normal: [0, 0, -1],
      width: 1.1, height: 1.5, thickness: 0.08, shape: k % 2 ? 'disc' : 'rect', segments: 20,
    }),
  }));
}

// ---------------- 未来扭转塔（中庭） ----------------
const FX = 22, FZ = 0;
const hex = Array.from({ length: 8 }, (_, k) => {
  const a = (k / 8) * Math.PI * 2;
  return [Math.cos(a) * 6, Math.sin(a) * 6];
});
add(meshObject({
  id: 'future-tower', name: '扭转塔', label: '建筑', color: '#dfe4ea',
  positions: shift(loftProfiles(hex, hex, { y0: 5, y1: 46, rings: 26, twist: 110 }), FX, FZ),
}));
// 中庭裙房：空心体量
add(meshObject({
  id: 'future-atrium', name: '中庭裙房', label: '建筑', color: '#d5d0c8',
  positions: shift(hollowPrism({
    outer: [[-8, -8], [8, -8], [8, 8], [-8, 8]],
    inner: [[-5, -5], [5, -5], [5, 5], [-5, 5]],
    height: 5, top: true, bottom: false,
  }), FX, FZ),
}));
// 舷窗
for (let k = 0; k < 8; k++) {
  const t = k / 8;
  const a = t * Math.PI * 2 * 1.4;
  const r = 6.2 - t * 1.2;
  add(meshObject({
    id: `port-${k + 1}`, name: `舷窗 ${k + 1}`, label: '舷窗', color: '#9fd0e8',
    positions: panelSolid({
      center: [FX + Math.cos(a) * r, 9 + k * 4.2, FZ + Math.sin(a) * r],
      normal: [Math.cos(a), 0, Math.sin(a)],
      width: 1.3, height: 1.3, thickness: 0.06, shape: 'disc', segments: 24,
    }),
  }));
}
// 塔顶光环
add(meshObject({
  id: 'future-ring', name: '光环', label: '装饰', color: '#b9d7e8',
  positions: (() => {
    const profile = [];
    const n = 24;
    for (let i = 0; i < n; i++) {
      const a = (i / n) * Math.PI * 2;
      profile.push([7.2 + Math.cos(a) * 0.35, Math.sin(a) * 0.35]);
    }
    return shift(revolveProfile(profile.map(([r, y]) => [r, y]), { at: [0, 0], segments: 32, closed: true })
      .map((v, i) => (i % 3 === 1 ? v + 44 : v)), FX, FZ);
  })(),
}));

fs.writeFileSync('data/scenes/arch-fantasy.json', `${JSON.stringify(doc, null, 2)}\n`, 'utf8');
const meshes = doc.objects.filter((o) => o.shape === 'mesh');
console.log('物件', doc.objects.length, '网格', meshes.length, '三角面', meshes.reduce((s, o) => s + o.positions.length / 9, 0));
