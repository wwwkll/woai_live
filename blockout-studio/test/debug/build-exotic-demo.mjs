// 异形建筑演示：中式塔（旋转体+飞檐放样）、科幻扭转塔（放样+扭转）、哥特尖顶、
// 彩窗用贴片表示（不在墙上开洞）。
import fs from 'node:fs';
import { extrudeProfile, loftProfiles, revolveProfile, panelSolid, meshObject } from '../../lib/shapes.mjs';

const doc = {
  id: 'arch-exotic',
  name: '异形建筑演示',
  unit: 'meter',
  lighting: { sunDirection: [8, 14, 6], sunIntensity: 1.7, ambient: 0.42 },
  objects: [],
  cameras: [
    { id: 'e-1', name: '全景', position: [26, 14, 30], target: [2, 9, 0], fov: 45, width: 1280, height: 720 },
    { id: 'e-2', name: '中式塔近景', position: [-9, 6, 16], target: [-2, 9, 0], fov: 50, width: 1280, height: 720 },
  ],
};

const res = 32;
doc.objects.push({
  id: 'terrain', name: '地面', label: '地面', shape: 'terrain',
  position: [0, 0, 0], size: [80, 1, 80], resolution: res,
  color: '#b9c4a8', heights: new Array((res + 1) ** 2).fill(0),
});

const add = (o) => { doc.objects.push(o); return o; };

// 1. 中式塔：旋转体做出收分塔身
const pagodaProfile = [
  [4.6, 0], [4.6, 4.0], [4.0, 4.0],
  [4.0, 7.4], [3.4, 7.4],
  [3.4, 10.6], [2.7, 10.6],
  [2.7, 13.2], [1.9, 13.2],
  [1.9, 15.0], [0, 16.4],
];
add(meshObject({
  id: 'pagoda', name: '中式塔', label: '建筑', color: '#e8e0d2',
  positions: revolveProfile(pagodaProfile, { at: [-4, 0], segments: 32 }),
}));

// 2. 三层飞檐：闭合截面绕塔旋转成一圈檐口，外沿上翘
for (const [i, base] of [[1, 4.0], [2, 7.4], [3, 10.6]]) {
  const r = 6.9 - (i - 1) * 0.8;
  const inner = 4.1 - (i - 1) * 0.7;
  const section = [
    [r, base + 0.42], [r - 0.9, base + 0.62], [inner, base + 0.95],
    [inner, base + 0.75], [r - 1.2, base + 0.35], [r, base + 0.22],
  ];
  add(meshObject({
    id: `eave-${i}`, name: `飞檐 ${i}`, label: '屋檐', color: '#8f7d63',
    positions: (() => {
      const geo = revolveProfile(section, { at: [-4, 0], segments: 40, closed: true });
      return geo;
    })(),
  }));
}

// 3. 科幻扭转塔：六边形渐变到圆，扭转 120 度
const hex = Array.from({ length: 6 }, (_, k) => {
  const a = (k / 6) * Math.PI * 2;
  return [Math.cos(a) * 5.6, Math.sin(a) * 5.6];
});
const circle = Array.from({ length: 6 }, (_, k) => {
  const a = (k / 6) * Math.PI * 2;
  return [Math.cos(a) * 3.2, Math.sin(a) * 3.2];
});
add(meshObject({
  id: 'twist-tower', name: '扭转塔', label: '建筑', color: '#dfe3e8',
  positions: (() => {
    const geo = loftProfiles(hex, circle, { y0: 0, y1: 22, rings: 16, twist: 120 });
    for (let k = 0; k < geo.length; k += 3) { geo[k] += 9; }
    return geo;
  })(),
}));

// 4. 哥特尖顶：方形底面收到一点
add(meshObject({
  id: 'spire', name: '尖顶', label: '建筑', color: '#cfcac2',
  positions: loftProfiles(
    [[-1.6, -1.6], [1.6, -1.6], [1.6, 1.6], [-1.6, 1.6]],
    [[-0.05, -0.05], [0.05, -0.05], [0.05, 0.05], [-0.05, 0.05]],
    { y0: 0, y1: 13, rings: 10, twist: 45 },
  ),
}));

// 5. 塔身彩窗：贴片，不开洞
const colors = ['#7fb6d9', '#d98f7f', '#e8d07f'];
for (const [i, y] of [[0, 2.2], [1, 5.6], [2, 8.9]]) {
  for (let k = 0; k < 4; k++) {
    const a = (k / 4) * Math.PI * 2 + Math.PI / 4;
    const r = 4.62 - i * 0.55;
    add(meshObject({
      id: `window-${i}-${k}`, name: `彩窗 ${i + 1}-${k + 1}`, label: '彩窗',
      color: colors[(i + k) % colors.length],
      positions: panelSolid({
        center: [-4 + Math.cos(a) * r, y, Math.sin(a) * r],
        normal: [Math.cos(a), 0, Math.sin(a)],
        width: 1.1, height: 1.5, thickness: 0.05, shape: 'rect',
      }),
    }));
  }
}

// 6. 科幻塔上的圆形舷窗
for (let k = 0; k < 6; k++) {
  const t = k / 6;
  const a = t * Math.PI * 2 * 1.2;
  const r = 4.8 - t * 1.8;
  add(meshObject({
    id: `porthole-${k}`, name: `舷窗 ${k + 1}`, label: '舷窗', color: '#9fd0e8',
    positions: panelSolid({
      center: [9 + Math.cos(a) * r, 4 + k * 2.6, Math.sin(a) * r],
      normal: [Math.cos(a), 0, Math.sin(a)],
      width: 1.0, height: 1.0, thickness: 0.05, shape: 'disc', segments: 24,
    }),
  }));
}

// 7. 裙楼：不规则轮廓拉伸
add(meshObject({
  id: 'podium', name: '裙楼', label: '建筑', color: '#d5d0c8',
  positions: extrudeProfile([[-9, -8], [16, -8], [18, 2], [12, 9], [-6, 9], [-11, 0]], { y0: 0, height: 4.2 }),
}));

fs.writeFileSync('data/scenes/arch-exotic.json', `${JSON.stringify(doc, null, 2)}\n`, 'utf8');
const meshes = doc.objects.filter((o) => o.shape === 'mesh');
console.log('物件', doc.objects.length, '网格', meshes.length, '三角面', meshes.reduce((s, o) => s + o.positions.length / 9, 0));
