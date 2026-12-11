// 画面描述测试场景：搭 4 个一眼能认出来的场景，每个配 2 台机位。
// 只写 data/scenes 下的测试场景，不动其它文件。
import fs from 'node:fs/promises';
import path from 'node:path';
import { extrudeProfile, cylinderSolid, meshObject, hollowPrism } from '../../lib/shapes.mjs';
import { ensureHeights, editTerrain, heightAt } from '../../shared/terrain-ops.mjs';

const OUT = path.resolve(process.cwd(), 'data/scenes');

// ---------- 小工具 ----------
const box = (id, name, label, position, size, color, extra = {}) => ({
  id, name, label, shape: 'box', position, size, color, rotation: [0, 0, 0], ...extra,
});
const person = (id, name, label, position, color, facing = 0, extra = {}) => ({
  id, name, label, shape: 'billboard', position, size: [0.55, 1.72], color, facing, rotation: [0, (facing * Math.PI) / 180, 0], type: '人', ...extra,
});
// 坐着的人：比站着矮一截，脚踩在地上，头到坐姿高度。
// 不能把底座往下挪——那样脚会穿到地板下面，人只剩一截露在画面底边，被拍成方块。
const seated = (id, name, label, position, color, facing = 0, extra = {}) => ({
  ...person(id, name, label, position, color, facing, extra),
  size: [0.52, 1.15],
});

// 圆柱树干 + 圆锥树冠的树：用网格拼，一眼就能认成树
const SHAPES = new Map();
function treeObject(id, name, x, z, scale = 1, color = '#4f8f45', y = 0) {
  const key = `tree-${scale.toFixed(2)}-${color}`;
  let all = SHAPES.get(key);
  if (!all) {
    const trunk = cylinderSolid({ center: [0, 0], y0: 0, radius: 0.22 * scale, height: 2.2 * scale, segments: 10 });
    const cone = (() => {
      const segs = 12;
      const r = 1.5 * scale;
      const h = 3.4 * scale;
      const y0 = 1.6 * scale;
      const out = [];
      for (let i = 0; i < segs; i++) {
        const a0 = (i / segs) * Math.PI * 2;
        const a1 = ((i + 1) / segs) * Math.PI * 2;
        const p0 = [Math.cos(a0) * r, y0, Math.sin(a0) * r];
        const p1 = [Math.cos(a1) * r, y0, Math.sin(a1) * r];
        const top = [0, y0 + h, 0];
        out.push(...p0, ...p1, ...top);
        out.push(...p0, ...top, ...p1);
      }
      return out;
    })();
    all = [...trunk, ...cone];
    SHAPES.set(key, all);
  }
  return meshObject({ id, name, label: '树', color, positions: all, meta: { position: [x, y, z], type: '植物' } });
}

// 六角亭：柱子 + 台基 + 六边形攒尖顶
function pavilionObject(id, name, x, z, rotY = 0) {
  const R = 2.2;
  const parts = [];
  // 台基
  const hex = (r, y) => Array.from({ length: 6 }, (_, i) => {
    const a = (i / 6) * Math.PI * 2;
    return [Math.cos(a) * r, y, Math.sin(a) * r];
  });
  const base = hex(R + 0.5, 0);
  const base2 = hex(R + 0.5, 0.35);
  for (let i = 0; i < 6; i++) {
    const j = (i + 1) % 6;
    parts.push(...base[i], ...base2[i], ...base2[j], ...base[i], ...base2[j], ...base[j]);
    parts.push(...base[i], ...base[j], ...base2[j]);
    parts.push(...base2[i], ...base2[j], ...base[i]);
  }
  // 六根柱子
  for (let i = 0; i < 6; i++) {
    const a = (i / 6) * Math.PI * 2;
    parts.push(...cylinderSolid({ center: [Math.cos(a) * R, Math.sin(a) * R], y0: 0.35, radius: 0.16, height: 2.8, segments: 6 }));
  }
  // 檐口 + 攒尖顶
  const eaveOuter = hex(R + 0.9, 3.15);
  const eaveInner = hex(0.25, 5.6);
  const eaveTop = hex(R + 0.9, 3.55);
  for (let i = 0; i < 6; i++) {
    const j = (i + 1) % 6;
    parts.push(...eaveOuter[i], ...eaveTop[i], ...eaveTop[j], ...eaveOuter[i], ...eaveTop[j], ...eaveOuter[j]);
    parts.push(...eaveTop[i], ...eaveInner[0], ...eaveInner[j]);
    parts.push(...eaveTop[i], ...eaveInner[j], ...eaveTop[j]);
    parts.push(...eaveOuter[i], ...eaveInner[j], ...eaveInner[0]);
  }
  return meshObject({
    id, name, label: '亭子', color: '#b89b6a', positions: parts,
    meta: { position: [x, 0, z], rotation: [0, rotY, 0], type: '建筑' },
  });
}

// 楼房：主体 + 窗户贴片
function buildingMansion(id, x, z, { w = 7, d = 5, h = 7, floors = 3, color = '#c8b9a6' } = {}) {
  const objs = [];
  objs.push(box(`${id}-body`, id, '楼', [x, 0, z], [w, h, d], color));
  objs.push(box(`${id}-roof`, id, '屋顶', [x, h, z], [w + 0.8, 0.6, d + 0.8], '#8a6f5c'));
  // 楼顶的闺女墙，让轮廓不至于是一块方糕
  objs.push(box(`${id}-parapet`, id, '屋顶', [x, h + 0.6, z], [w + 0.4, 0.5, d + 0.4], '#a5876f'));
  for (let f = 0; f < floors; f++) {
    const y = 1.1 + f * (h / floors);
    for (let i = 0; i < 3; i++) {
      const wx = x - w / 2 + (w / 4) * (i + 1) - w / 8;
      objs.push(box(`${id}-win-${f}-${i}`, id, '窗', [wx, y, z + d / 2 + 0.02], [1.0, 1.3, 0.06], '#6f8fa8'));
    }
  }
  // 底层门洞
  objs.push(box(`${id}-door`, id, '门', [x, 0, z + d / 2 + 0.02], [1.4, 2.2, 0.08], '#5a4a3a'));
  return objs;
}

// 汽车：车身 + 车厢 + 四个轮子，一眼能认出是车
const CAR_PARTS = [];
function carObjects(id, name, x, z, color, facing) {
  const rot = (facing * Math.PI) / 180;
  const fwd = [Math.sin(rot), Math.cos(rot)];
  const side = [Math.cos(rot), -Math.sin(rot)];
  const at = (f, s) => [x + fwd[0] * f + side[0] * s, z + fwd[1] * f + side[1] * s];
  const objs = [];
  const body = at(0, 0);
  objs.push(box(`${id}-body`, name, '汽车', [body[0], 0.35, body[1]], [1.9, 0.75, 4.3], color, { type: '交通', facing, rotation: [0, rot, 0] }));
  const cab = at(-0.25, 0);
  objs.push(box(`${id}-cab`, name, '汽车', [cab[0], 1.1, cab[1]], [1.75, 0.75, 2.2], color, { type: '交通', facing, rotation: [0, rot, 0] }));
  // 前后风挡：深色贴片，分出车头车尾
  const fw = at(0.9, 0);
  objs.push(box(`${id}-windshield`, name, '车窗', [fw[0], 1.3, fw[1]], [1.6, 0.55, 0.08], '#2a3742', { type: '交通', facing, rotation: [0, rot, 0] }));
  for (const [f, s] of [[1.35, 0.82], [1.35, -0.82], [-1.35, 0.82], [-1.35, -0.82]]) {
    const p = at(f, s);
    objs.push(box(`${id}-wheel-${f}-${s}`, name, '车轮', [p[0], 0.02, p[1]], [0.28, 0.62, 0.62], '#2b2b2b', { type: '交通', facing, rotation: [0, rot, 0] }));
  }
  // 车灯
  for (const s of [0.6, -0.6]) {
    const p = at(2.16, s);
    objs.push(box(`${id}-light-${s}`, name, '车灯', [p[0], 0.55, p[1]], [0.35, 0.2, 0.06], '#f0e6b8', { type: '交通', facing, rotation: [0, rot, 0] }));
  }
  return objs;
}

// ---------- 场景 1：小广场（树、人、亭子、楼）----------
function scenePlaza() {
  const objects = [];
  objects.push(box('ground', '地面', '地面', [0, -0.05, 0], [60, 0.1, 60], '#9aa58c', { type: '地形' }));

  // 一片树林：左右各一组，左边 3×3 整齐阵列，右边散种
  for (let r = 0; r < 3; r++) {
    for (let c = 0; c < 3; c++) {
      objects.push(treeObject(`tree-l-${r}${c}`, `左林${r + 1}${c + 1}`, -13 + c * 3, -2 + r * 3, 1.0));
    }
  }
  objects.push(treeObject('tree-r1', '右树一', 9, 6, 1.2));
  objects.push(treeObject('tree-r2', '右树二', 13, -1, 1.0));
  objects.push(treeObject('tree-r3', '右树三', 8, -9, 1.3));

  // 亭子
  objects.push(pavilionObject('pavilion', '六角亭', 0, -9));

  // 楼（背景，偏后偏右，避免挡住亭子）
  objects.push(...buildingMansion('mansion', 6, -26, { w: 10, d: 6, h: 9, floors: 3 }));

  // 人：主角正对，配角侧身；群演两排、后排贴着前排站，后排只露出头和肩（给遮挡举例用）
  objects.push(person('lead', '主角', '主角', [-3.5, 0, 4.5], '#d94f8a', 0, { role: '主角' }));
  objects.push(person('support', '配角', '配角', [4.5, 0, 3.5], '#3f7fd9', 90, { role: '配角' }));
  for (let r = 0; r < 2; r++) {
    for (let c = 0; c < 4; c++) {
      objects.push(person(`extra-${r}${c}`, `群演${r + 1}${c + 1}`, '群演', [-3 + c * 2, 0, -4 - r * 0.35], '#8f7d63', 180));
    }
  }

  return {
    id: 'demo-plaza', name: '示范场景一 · 小广场', unit: 'meter', objects,
    palette: { 地面: '#8f9c82', 树: '#3f8f4f', 亭子: '#b89b6a', 楼: '#c8b9a6', 屋顶: '#8a6f5c', 窗: '#6f8fa8', 主角: '#d94f8a', 配角: '#3f7fd9', 群演: '#8f7d63' },
    lighting: { sunDirection: [6, 12, 4], sunIntensity: 1.7, ambient: 0.5 },
    cameras: [
      { id: 'p1', name: '广场全景 35mm', position: [0, 2.2, 16], target: [0, 2.2, -6], lens: 35, width: 1280, height: 720 },
      { id: 'p2', name: '人群侧视 50mm', position: [-6, 1.5, 2], target: [-1.5, 1.4, -4.6], lens: 50, width: 1280, height: 720 },
    ],
  };
}

// ---------- 场景 2：教室（课桌阵列 + 人物散乱）----------
function sceneClassroom() {
  const objects = [];
  objects.push(box('wall-back', '后墙', '墙', [0, 0, -7], [14, 3.4, 0.2], '#d8d2c4', { type: '室内' }));
  objects.push(box('wall-front', '前墙', '墙', [0, 0, 7], [14, 3.4, 0.2], '#cfc7b8', { type: '室内' }));
  objects.push(box('wall-left', '左墙', '墙', [-7, 0, 0], [0.2, 3.4, 14], '#ddd6c6', { type: '室内' }));
  objects.push(box('wall-right', '右墙', '墙', [7, 0, 0], [0.2, 3.4, 14], '#ddd6c6', { type: '室内' }));
  objects.push(box('floor', '地板', '地板', [0, -0.05, 0], [14, 0.1, 14], '#b9a48a', { type: '地形' }));
  objects.push(box('ceiling', '天花板', '天花板', [0, 3.4, 0], [14, 0.1, 14], '#ffffff', { type: '室内' }));
  objects.push(box('blackboard', '黑板', '黑板', [0, 1.6, -6.85], [6, 1.6, 0.1], '#1f3a30', { type: '室内' }));
  objects.push(box('desk-teacher', '讲桌', '讲桌', [0.1, 0, -4.0], [1.8, 0.95, 0.9], '#8f7d63', { type: '家具' }));

  // 课桌 3 行 × 4 列，全部朝向镜头（+Z）；前排不摆椅子，椅子全被课桌挡住就拍不到
  for (let r = 0; r < 3; r++) {
    for (let c = 0; c < 4; c++) {
      const x = -3.6 + c * 2.4;
      const z = -2.2 + r * 2.2;
      objects.push(box(`desk-${r}-${c}`, `课桌${r + 1}-${c + 1}`, '课桌', [x, 0, z], [1.5, 0.75, 0.7], '#a58c6f', { type: '家具', facing: 0 }));
      if (r > 0) objects.push(box(`chair-${r}-${c}`, `椅${r + 1}-${c + 1}`, '椅', [x, 0, z - 0.7], [0.5, 0.45, 0.5], '#7a6350', { type: '家具', facing: 0 }));
    }
  }
  // 人：老师站在讲桌后面，讲桌挡住他下半身
  objects.push(person('teacher', '老师', '老师', [0.1, 0, -4.5], '#e0a030', 180));
  objects.push(seated('stu-lead', '韩小雨', '学生', [-1.2, 0, 2.62], '#d94f8a', 180, { role: '主角' }));
  objects.push(seated('stu-1', '学生甲', '学生', [1.2, 0, 2.62], '#7fb0d9', 200));
  objects.push(seated('stu-2', '学生乙', '学生', [3.6, 0, 0.48], '#7fb0d9', 40));
  objects.push(seated('stu-3', '学生丙', '学生', [-3.6, 0, 0.48], '#7fb0d9', 160));

  return {
    id: 'demo-classroom', name: '示范场景二 · 教室', unit: 'meter', objects,
    palette: { 墙: '#d8d2c4', 地板: '#b9a48a', 天花板: '#f2efe8', 黑板: '#2d4a3e', 课桌: '#a58c6f', 椅: '#7a6350', 讲桌: '#8f7d63', 老师: '#e0a030', 学生: '#7fb0d9' },
    lighting: { sunDirection: [8, 14, 6], sunIntensity: 1.6, ambient: 0.55, interior: true },
    cameras: [
      { id: 'c1', name: '教室正面 28mm', position: [0, 1.75, 6.6], target: [0, 1.15, -5], lens: 28, width: 1280, height: 720 },
      { id: 'c2', name: '教室后侧 45mm', position: [5.5, 2.4, 5.5], target: [-1, 1.2, -4], lens: 45, width: 1280, height: 720 },
    ],
  };
}

// ---------- 场景 3：街道（汽车、路灯、行道树阵列）----------
function sceneStreet() {
  const objects = [];
  objects.push(box('road', '路面', '路面', [0, -0.05, 0], [10, 0.1, 80], '#5c5f63', { type: '地形' }));
  objects.push(box('side-l', '人行道', '路面', [-7, -0.02, 0], [4, 0.12, 80], '#a9a49c', { type: '地形' }));
  objects.push(box('side-r', '人行道', '路面', [7, -0.02, 0], [4, 0.12, 80], '#a9a49c', { type: '地形' }));
  // 两侧行道树 6 棵一排，朝向一致
  for (let i = 0; i < 6; i++) {
    objects.push(treeObject(`street-tree-${i}`, `行道树${i + 1}`, -8, -20 + i * 8, 0.9));
  }
  // 路灯 5 根一排：立杆 + 伸向路面的灯臂
  for (let i = 0; i < 5; i++) {
    const z = -16 + i * 8;
    objects.push(box(`lamp-${i}`, `路灯${i + 1}`, '路灯', [-4.6, 0, z], [0.25, 4.5, 0.25], '#4a4f55', { type: '道具', facing: 0 }));
    objects.push(box(`lamp-arm-${i}`, `灯杆${i + 1}`, '路灯', [-4.2, 4.35, z], [1.0, 0.14, 0.14], '#4a4f55', { type: '道具', facing: 0 }));
    objects.push(box(`lamp-head-${i}`, `灯头${i + 1}`, '路灯', [-3.8, 4.18, z], [0.55, 0.22, 0.4], '#e8d9a0', { type: '道具', facing: 0 }));
  }
  // 汽车两辆：一辆朝向镜头，一辆背对
  objects.push(...carObjects('car-1', '汽车一', -1.8, -2, '#a33b3b', 0));
  objects.push(...carObjects('car-2', '汽车二', 2.0, -24, '#2f6fa8', 180));
  // 主角站在人行道边
  objects.push(person('walk-lead', '林可', '主角', [-4.0, 0, 2.5], '#d94f8a', 0, { role: '主角' }));

  return {
    id: 'demo-street', name: '示范场景三 · 街道', unit: 'meter', objects,
    palette: { 路面: '#5c5f63', 树: '#3f8f4f', 路灯: '#4a4f55', 汽车: '#a33b3b', 主角: '#d94f8a' },
    lighting: { sunDirection: [4, 10, 8], sunIntensity: 1.7, ambient: 0.45 },
    cameras: [
      { id: 's1', name: '街口视角 40mm', position: [-1.2, 1.7, 12], target: [-4.2, 1.3, -16], lens: 40, width: 1280, height: 720 },
      { id: 's2', name: '高处俯拍 24mm', position: [9, 9, 14], target: [-2, 1, -12], lens: 24, width: 1280, height: 720 },
    ],
  };
}

// ---------- 场景 4：室内客厅（家具散乱 + 两人对话）----------
function sceneLiving() {
  const objects = [];
  objects.push(box('fl', '地板', '地板', [0, -0.05, 0], [9, 0.1, 8], '#b08d63', { type: '地形' }));
  objects.push(box('wall-b', '墙', '墙', [0, 0, -4], [9, 3, 0.2], '#e2dccc', { type: '室内' }));
  objects.push(box('wall-l', '墙', '墙', [-4.4, 0, 0], [0.2, 3, 8], '#e2dccc', { type: '室内' }));
  objects.push(box('wall-r', '墙', '墙', [4.4, 0, 0], [0.2, 3, 8], '#e2dccc', { type: '室内' }));
  objects.push(box('ceiling', '天花板', '天花板', [0, 3, 0], [9, 0.1, 8], '#f5f2ec', { type: '室内' }));
  objects.push(box('window', '窗', '窗', [0, 1.7, -3.85], [3, 1.4, 0.08], '#9fc4d8', { type: '室内' }));
  objects.push(box('sofa', '沙发', '沙发', [0, 0, -3.2], [3.2, 0.9, 1.1], '#7a8f6b', { type: '家具', facing: 0 }));
  objects.push(box('coffee', '茶几', '茶几', [0, 0, -1.2], [1.6, 0.45, 0.9], '#8f7d63', { type: '家具' }));
  objects.push(box('tv', '电视柜', '电视柜', [0, 0, 2.8], [2.4, 0.6, 0.6], '#6b5a4a', { type: '家具', facing: 180 }));
  // 四把椅子散乱摆放、朝向各不相同
  objects.push(box('ch-1', '椅子一', '椅', [-2.2, 0, 1.0], [0.5, 0.45, 0.5], '#7a6350', { type: '家具', facing: 30 }));
  objects.push(box('ch-2', '椅子二', '椅', [1.9, 0, 0.6], [0.5, 0.45, 0.5], '#7a6350', { type: '家具', facing: 120 }));
  objects.push(box('ch-3', '椅子三', '椅', [-1.4, 0, 2.6], [0.5, 0.45, 0.5], '#7a6350', { type: '家具', facing: 250 }));
  objects.push(box('ch-4', '椅子四', '椅', [2.6, 0, 2.2], [0.5, 0.45, 0.5], '#7a6350', { type: '家具', facing: 310 }));
  // 两人对视
  objects.push(person('chen', '陈默', '主角', [-1.4, 0, -2.2], '#d94f8a', 90, { role: '主角' }));
  objects.push(person('li', '李晚', '配角', [1.4, 0, -2.2], '#3f7fd9', 270, { role: '配角' }));

  return {
    id: 'demo-living', name: '示范场景四 · 客厅', unit: 'meter', objects,
    palette: { 墙: '#e2dccc', 地板: '#b08d63', 天花板: '#f5f2ec', 窗: '#9fc4d8', 沙发: '#7a8f6b', 茶几: '#8f7d63', 沙发柜: '#6b5a4a', 椅: '#7a6350', 主角: '#d94f8a', 配角: '#3f7fd9' },
    lighting: { sunDirection: [-3, 9, 6], sunIntensity: 1.5, ambient: 0.6, interior: true },
    cameras: [
      { id: 'l1', name: '客厅正面 30mm', position: [0, 1.6, 3.6], target: [0, 1.2, -3], lens: 30, width: 1280, height: 720 },
      { id: 'l2', name: '侧向过肩 55mm', position: [-3.2, 1.55, 2.4], target: [1.2, 1.15, -1.6], lens: 55, width: 1280, height: 720 },
    ],
  };
}

// ---------- 场景 5：自然景观（山、湖、河、瀑布）----------
// 地形抬成一座山、挖出一条河，水和草坡都是画在地形表面的染色区。
function terrainObject({ size = [60, 1, 60], resolution = 64, color = '#9cb87e' } = {}) {
  const t = { id: 'terrain', name: '地形', label: '地形', shape: 'terrain', position: [0, 0, 0], size, resolution, color, type: '地形' };
  ensureHeights(t);
  return t;
}
function patchObject(id, name, label, terrainId, { type = 'ellipse', center, radii, points, color }) {
  const o = { id, name, label, shape: 'patch', terrainId, type, color, center, radii };
  if (type === 'polygon') { o.points = points; delete o.center; delete o.radii; }
  return o;
}

function sceneNature() {
  const objects = [];
  const terrain = terrainObject({ size: [80, 1, 80], resolution: 72 });
  // 两座山：主峰在左后，次峰在右，中间留出河谷。
  // 山要陡：半径压小、力度加大，否则在广角里只是一道缓坡，看不出是山
  editTerrain(terrain, { op: 'raise', center: [0.26, 0.3], radius: 0.22, strength: 22 });
  editTerrain(terrain, { op: 'raise', center: [0.26, 0.3], radius: 0.1, strength: 10 });
  editTerrain(terrain, { op: 'raise', center: [0.74, 0.32], radius: 0.18, strength: 15 });
  editTerrain(terrain, { op: 'raise', center: [0.74, 0.32], radius: 0.08, strength: 6 });
  // 河谷：从远处山脚一路挖到近景，变成一条河
  for (let i = 0; i < 9; i++) {
    const v = 0.2 + i * 0.08;
    editTerrain(terrain, { op: 'lower', center: [0.5 + Math.sin(i * 0.6) * 0.04, v], radius: 0.06, strength: 1.4 });
  }
  editTerrain(terrain, { op: 'smooth', center: [0.5, 0.55], radius: 0.9, strength: 0.6 });
  objects.push(terrain);

  // 湖：河在近景放宽成一潭水
  objects.push(patchObject('patch-lake', '湖', '湖', 'terrain', {
    center: [0.5, 0.8], radii: [0.14, 0.08], color: '#5fa8d9',
  }));
  // 河：沿河谷铺一串水面，宽度渐次收窄
  for (let i = 0; i < 7; i++) {
    const v = 0.22 + i * 0.075;
    const r = 0.05 - i * 0.004;
    objects.push(patchObject(`patch-river-${i}`, '河', '河', 'terrain', {
      center: [0.5 + Math.sin(i * 0.6) * 0.04, v], radii: [r, 0.048], color: '#6fb4dd',
    }));
  }
  // 山顶积雪、山坡岩石：同样的染色区，只是换颜色
  objects.push(patchObject('patch-snow', '雪顶', '雪', 'terrain', { center: [0.26, 0.28], radii: [0.075, 0.055], color: '#eef2f5' }));
  objects.push(patchObject('patch-rock', '岩壁', '岩', 'terrain', { center: [0.74, 0.3], radii: [0.075, 0.06], color: '#9a9186' }));
  // 河岸草坡
  objects.push(patchObject('patch-meadow', '草地', '草地', 'terrain', { center: [0.5, 0.66], radii: [0.32, 0.13], color: '#4a8f33' }));

  // 山脚成片的树林：地形 80 米见方，归一化坐标要换算成世界坐标，
  // y 也要取到那一处的地表高度，否则树会埋进山坡里
  const T = 80;
  const wx = (u) => (u - 0.5) * T;
  const wz = (v) => (v - 0.5) * T;
  const gy = (u, v) => Number(heightAt(terrain, u, v).toFixed(2));
  // 山坡上的林子：顺着主峰的下坡铺开
  for (let i = 0; i < 9; i++) {
    const u = 0.14 + (i % 3) * 0.075;
    const v = 0.34 + Math.floor(i / 3) * 0.075;
    objects.push(treeObject(`nt-tree-${i}`, `山树${i + 1}`,
      wx(u), wz(v), 0.85 + (i % 3) * 0.15, '#2f5e34', gy(u, v)));
  }
  // 近岸几棵大树
  objects.push(treeObject('nt-big-1', '岸边大树一', wx(0.3), wz(0.82), 1.5, '#4f8f45', gy(0.3, 0.82)));
  objects.push(treeObject('nt-big-2', '岸边大树二', wx(0.72), wz(0.84), 1.35, '#4f8f45', gy(0.72, 0.84)));
  // 人物：站在河岸边看山
  // 人物：站在河岸草坡上，背对镜头看山
  objects.push(person('nature-lead', '阿岩', '主角', [wx(0.36), gy(0.36, 0.72), wz(0.72)], '#d94f8a', 0, { role: '主角' }));
  objects.push(person('nature-supp', '同行者', '配角', [wx(0.40), gy(0.40, 0.70), wz(0.70)], '#3f7fd9', 20, { role: '配角' }));

  return {
    id: 'demo-nature', name: '示范场景五 · 自然景观', unit: 'meter', objects,
    palette: { 地形: '#9cb87e', 山: '#7f8f78', 湖: '#5fa8d9', 河: '#6fb4dd', 雪: '#eef2f5', 岩: '#9a9186', 草地: '#5fa83f', 树: '#2f5e34', 主角: '#d94f8a', 配角: '#3f7fd9' },
    lighting: { sunDirection: [10, 18, 8], sunIntensity: 1.8, ambient: 0.5 },
    cameras: [
      // 全景：从河下游高处看两座山和中间的河谷
      { id: 'n1', name: '河谷全景 24mm', position: [0, 9, 30], target: [-2, 8, -10], lens: 24, width: 1280, height: 720 },
      // 人景：镜头在水边低机位朝山拍，人在前景、两座山和河在身后
      { id: 'n2', name: '岸边人景 35mm', position: [-6.0, 1.9, 26.0], target: [-11.2, 6.0, 2.0], lens: 35, width: 1280, height: 720 },
    ],
  };
}

// ---------- 场景 6：卧室 ----------
function sceneBedroom() {
  const objects = [];
  objects.push(box('fl', '地板', '地板', [0, -0.05, 0], [8, 0.1, 7], '#a9855c', { type: '地形' }));
  objects.push(box('wall-b', '墙', '墙', [0, 0, -3.5], [8, 3, 0.2], '#e6ded2', { type: '室内' }));
  objects.push(box('wall-l', '墙', '墙', [-3.9, 0, 0], [0.2, 3, 7], '#e6ded2', { type: '室内' }));
  objects.push(box('wall-r', '墙', '墙', [3.9, 0, 0], [0.2, 3, 7], '#e6ded2', { type: '室内' }));
  objects.push(box('ceil', '天花板', '天花板', [0, 3, 0], [8, 0.1, 7], '#f7f4ef', { type: '室内' }));
  objects.push(box('window', '窗', '窗', [0, 1.7, -3.35], [2.4, 1.4, 0.08], '#a8cbe0', { type: '室内' }));
  // 床：床垫 + 床头板 + 被子 + 两个枕头
  objects.push(box('bed-base', '床', '床', [-1.6, 0.2, -1.6], [2.2, 0.4, 2.6], '#8a7050', { type: '家具', facing: 0 }));
  objects.push(box('bed-mat', '床垫', '床', [-1.6, 0.52, -1.6], [2.1, 0.25, 2.5], '#eae3d5', { type: '家具' }));
  objects.push(box('bed-head', '床头板', '床', [-1.6, 0.7, -3.05], [2.2, 0.9, 0.15], '#6f5540', { type: '家具' }));
  objects.push(box('bed-quilt', '被子', '被子', [-1.6, 0.68, -1.15], [2.1, 0.14, 1.5], '#7f96b8', { type: '家具' }));
  objects.push(box('pillow-1', '枕头一', '枕头', [-2.1, 0.7, -2.7], [0.75, 0.18, 0.4], '#f2efe6', { type: '家具' }));
  objects.push(box('pillow-2', '枕头二', '枕头', [-1.1, 0.7, -2.7], [0.75, 0.18, 0.4], '#f2efe6', { type: '家具' }));
  // 床头柜 + 台灯
  objects.push(box('nightstand', '床头柜', '床头柜', [0.1, 0.35, -2.9], [0.7, 0.7, 0.7], '#7a6250', { type: '家具', facing: 0 }));
  objects.push(box('lamp-pole', '台灯', '台灯', [0.1, 0.85, -2.9], [0.1, 0.35, 0.1], '#5a5048', { type: '道具' }));
  objects.push(box('lamp-shade', '灯罩', '台灯', [0.1, 1.12, -2.9], [0.42, 0.35, 0.42], '#e8d9a0', { type: '道具' }));
  // 衣柜
  objects.push(box('wardrobe', '衣柜', '衣柜', [3.1, 1.0, -2.4], [1.4, 2.0, 0.7], '#8d7355', { type: '家具', facing: 0 }));
  // 书桌 + 椅子
  objects.push(box('desk', '书桌', '书桌', [2.6, 0.38, 1.8], [1.8, 0.06, 0.8], '#9c8262', { type: '家具', facing: 0 }));
  objects.push(box('desk-leg-l', '书桌', '书桌', [1.8, 0.18, 1.8], [0.08, 0.36, 0.7], '#7f6a50', { type: '家具' }));
  objects.push(box('desk-leg-r', '书桌', '书桌', [3.4, 0.18, 1.8], [0.08, 0.36, 0.7], '#7f6a50', { type: '家具' }));
  objects.push(box('chair', '椅子', '椅', [2.6, 0.2, 2.7], [0.5, 0.45, 0.5], '#7a6350', { type: '家具', facing: 180 }));
  // 人：坐在床边
  objects.push(person('bed-lead', '苏念', '主角', [0.2, 0, -1.5], '#d94f8a', 270, { role: '主角' }));

  return {
    id: 'demo-bedroom', name: '示范场景六 · 卧室', unit: 'meter', objects,
    palette: { 墙: '#e6ded2', 地板: '#a9855c', 天花板: '#f7f4ef', 窗: '#a8cbe0', 床: '#eae3d5', 被子: '#7f96b8', 枕头: '#f2efe6', 床头柜: '#7a6250', 台灯: '#e8d9a0', 衣柜: '#8d7355', 书桌: '#9c8262', 椅: '#7a6350', 主角: '#d94f8a' },
    lighting: { sunDirection: [3, 8, 6], sunIntensity: 1.2, ambient: 0.65, interior: true },
    cameras: [
      { id: 'b1', name: '卧室正面 30mm', position: [0.4, 1.6, 3.4], target: [-0.8, 1.0, -2.4], lens: 30, width: 1280, height: 720 },
      { id: 'b2', name: '床侧近景 50mm', position: [1.8, 1.45, 1.4], target: [-1.9, 0.95, -1.9], lens: 50, width: 1280, height: 720 },
    ],
  };
}

// ---------- 场景 7：办公室 ----------
function sceneOffice() {
  const objects = [];
  objects.push(box('fl', '地板', '地板', [0, -0.05, 0], [12, 0.1, 9], '#9a9e9f', { type: '地形' }));
  objects.push(box('wall-b', '墙', '墙', [0, 0, -4.5], [12, 3.2, 0.2], '#dfe2e3', { type: '室内' }));
  objects.push(box('wall-l', '墙', '墙', [-5.9, 0, 0], [0.2, 3.2, 9], '#dfe2e3', { type: '室内' }));
  objects.push(box('wall-r', '墙', '墙', [5.9, 0, 0], [0.2, 3.2, 9], '#dfe2e3', { type: '室内' }));
  objects.push(box('ceil', '天花板', '天花板', [0, 3.2, 0], [12, 0.1, 9], '#f2f4f5', { type: '室内' }));
  // 后墙一整排落地窗
  for (let i = 0; i < 4; i++) {
    objects.push(box(`win-${i}`, '窗', '窗', [-4.5 + i * 3, 1.7, -4.35], [2.4, 1.8, 0.08], '#a9c8dd', { type: '室内' }));
  }
  // 两排工位，每排三张：桌面 + 隔板 + 显示器 + 椅
  // 桌面 0.74 米高（成人办公桌标准 0.72—0.76）；原来只到 0.42，看上去像榻榻米
  const DESK_TOP = 0.74;
  for (let row = 0; row < 2; row++) {
    for (let c = 0; c < 3; c++) {
      const x = -3.4 + c * 3.2;
      const z = -1.6 + row * 3.0;
      objects.push(box(`desk-${row}-${c}`, `工位${row + 1}-${c + 1}`, '办公桌', [x, DESK_TOP - 0.02, z], [2.4, 0.04, 1.3], '#c9c2b5', { type: '家具', facing: 0 }));
      // 侧板落地：高度等于桌面高度的一半，中心在半个高度上
      for (const sx of [-1.15, 1.15]) {
        objects.push(box(`leg-${row}-${c}-${sx > 0 ? 'r' : 'l'}`, '办公桌', '办公桌',
          [x + sx, (DESK_TOP - 0.04) / 2, z], [0.07, DESK_TOP - 0.04, 1.2], '#8d8880', { type: '家具' }));
      }
      // 显示器立在桌面上
      objects.push(box(`screen-${row}-${c}`, `显示器${row + 1}-${c + 1}`, '显示器', [x, DESK_TOP + 0.30, z - 0.45], [0.9, 0.55, 0.06], '#2b3238', { type: '道具', facing: 0 }));
      // 椅面 0.45 米高
      objects.push(box(`chair-${row}-${c}`, `椅${row + 1}-${c + 1}`, '椅', [x, 0.225, z + 0.95], [0.55, 0.45, 0.55], '#4a5560', { type: '家具', facing: 180 }));
    }
  }
  // 会议角：一张长桌 + 四把椅
  objects.push(box('meet-table', '会议桌', '会议桌', [-3.6, DESK_TOP - 0.02, 3.2], [3.0, 0.04, 1.4], '#b7a894', { type: '家具', facing: 0 }));
  objects.push(box('meet-leg-l', '会议桌', '会议桌', [-4.9, (DESK_TOP - 0.04) / 2, 3.2], [0.08, DESK_TOP - 0.04, 1.2], '#9a8b78', { type: '家具' }));
  objects.push(box('meet-leg-r', '会议桌', '会议桌', [-2.3, (DESK_TOP - 0.04) / 2, 3.2], [0.08, DESK_TOP - 0.04, 1.2], '#9a8b78', { type: '家具' }));
  for (const [dx, dz] of [[-1.0, 0.95], [1.0, 0.95], [-1.0, -0.95], [1.0, -0.95]]) {
    objects.push(box(`meet-chair-${dx}-${dz}`, '会议椅', '椅', [-3.6 + dx, 0.225, 3.2 + dz], [0.5, 0.45, 0.5], '#4a5560', { type: '家具', facing: dz > 0 ? 180 : 0 }));
  }
  // 绿植
  objects.push(box('plant-pot', '绿植', '盆栽', [4.9, 0.25, -3.6], [0.5, 0.5, 0.5], '#8a6f5c', { type: '道具' }));
  objects.push(box('plant-leaf', '绿植', '盆栽', [4.9, 0.95, -3.6], [0.9, 0.9, 0.9], '#4f8f45', { type: '植物' }));
  // 人：两个人站着讨论，一个人坐着
  objects.push(person('office-lead', '周瑀', '主角', [0.6, 0, 1.4], '#d94f8a', 0, { role: '主角' }));
  objects.push(person('office-supp', '同事', '配角', [1.6, 0, 1.0], '#3f7fd9', 150, { role: '配角' }));
  // 坐着的人：脚落地，只矮一截，不能把底座往下挪
  objects.push(person('office-sit', '坐着的同事', '群演', [-3.4, 0, -0.65], '#7fb0d9', 180, { size: [0.52, 1.25] }));

  return {
    id: 'demo-office', name: '示范场景七 · 办公室', unit: 'meter', objects,
    palette: { 墙: '#dfe2e3', 地板: '#9a9e9f', 天花板: '#f2f4f5', 窗: '#a9c8dd', 办公桌: '#c9c2b5', 显示器: '#2b3238', 椅: '#4a5560', 会议桌: '#b7a894', 盆栽: '#4f8f45', 主角: '#d94f8a', 配角: '#3f7fd9' },
    lighting: { sunDirection: [4, 12, 5], sunIntensity: 1.5, ambient: 0.6, interior: true },
    cameras: [
      { id: 'o1', name: '办公室全景 28mm', position: [0, 1.7, 6.2], target: [0, 1.2, -4], lens: 28, width: 1280, height: 720 },
      { id: 'o2', name: '工位过道 40mm', position: [-1.2, 1.55, 4.6], target: [1.6, 1.25, -2], lens: 40, width: 1280, height: 720 },
    ],
  };
}

// ---------- 场景 8：餐厅 ----------
function sceneRestaurant() {
  const objects = [];
  objects.push(box('fl', '地板', '地板', [0, -0.05, 0], [14, 0.1, 11], '#a8805a', { type: '地形' }));
  objects.push(box('wall-b', '墙', '墙', [0, 0, -5.5], [14, 3.4, 0.2], '#c9b191', { type: '室内' }));
  objects.push(box('wall-l', '墙', '墙', [-6.9, 0, 0], [0.2, 3.4, 11], '#c9b191', { type: '室内' }));
  objects.push(box('wall-r', '墙', '墙', [6.9, 0, 0], [0.2, 3.4, 11], '#c9b191', { type: '室内' }));
  objects.push(box('ceil', '天花板', '天花板', [0, 3.4, 0], [14, 0.1, 11], '#e8dcc8', { type: '室内' }));
  // 后墙装饰画
  for (let i = 0; i < 3; i++) {
    objects.push(box(`art-${i}`, '挂画', '挂画', [-3.6 + i * 3.6, 2.1, -5.38], [1.6, 1.1, 0.06], '#a8703f', { type: '道具', facing: 0 }));
  }
  // 四张方桌，每张四把椅
  // 桌面 0.74 米高（餐桌标准 0.72—0.76）；原来只到 0.42，看上去像日式矮桌
  const TABLE_TOP = 0.74;
  for (let t = 0; t < 4; t++) {
    const x = -4.2 + (t % 2) * 5.4;
    const z = -2.6 + Math.floor(t / 2) * 4.4;
    objects.push(box(`table-${t}`, `餐桌${t + 1}`, '餐桌', [x, TABLE_TOP - 0.02, z], [1.6, 0.04, 1.6], '#8a5f3c', { type: '家具', facing: 0 }));
    // 桌腿：四角落地，高度撑到桌面下沿
    for (const [lx, lz] of [[-0.7, -0.7], [0.7, -0.7], [-0.7, 0.7], [0.7, 0.7]]) {
      objects.push(box(`table-leg-${t}-${lx}-${lz}`, `餐桌${t + 1}`, '餐桌',
        [x + lx, (TABLE_TOP - 0.04) / 2, z + lz], [0.07, TABLE_TOP - 0.04, 0.07], '#6f4a2e', { type: '家具' }));
    }
    // 桌上餐具：盘子 + 杯子，都摆在桌面上
    objects.push(box(`plate-${t}`, '餐盘', '餐盘', [x, TABLE_TOP + 0.03, z], [0.42, 0.04, 0.42], '#f0ece2', { type: '道具' }));
    objects.push(box(`cup-${t}`, '杯子', '杯子', [x + 0.4, TABLE_TOP + 0.08, z - 0.3], [0.16, 0.16, 0.16], '#d8dde2', { type: '道具' }));
    // 椅面 0.45 米高
    for (const [dx, dz] of [[0, 1.15], [0, -1.15], [1.15, 0], [-1.15, 0]]) {
      objects.push(box(`dchair-${t}-${dx}-${dz}`, '餐椅', '椅', [x + dx, 0.225, z + dz], [0.5, 0.45, 0.5], '#6b5a4a', { type: '家具', facing: dz > 0 ? 0 : dz < 0 ? 180 : dx > 0 ? 270 : 90 }));
    }
  }
  // 人：两人面对面吃饭
  objects.push(person('dine-lead', '许诺', '主角', [-2.0, 0, -1.0], '#d94f8a', 0, { role: '主角' }));
  objects.push(person('dine-supp', '对面的人', '配角', [-1.9, 0, -4.0], '#3f7fd9', 180, { role: '配角' }));
  objects.push(person('dine-waiter', '服务员', '群演', [3.6, 0, 1.6], '#e8e4dc', 200));

  return {
    id: 'demo-restaurant', name: '示范场景八 · 餐厅', unit: 'meter', objects,
    palette: { 墙: '#c9b191', 地板: '#a8805a', 天花板: '#e8dcc8', 挂画: '#a8703f', 餐桌: '#8a5f3c', 椅: '#6b5a4a', 餐盘: '#f0ece2', 杯子: '#d8dde2', 主角: '#d94f8a', 配角: '#3f7fd9' },
    lighting: { sunDirection: [-4, 10, 7], sunIntensity: 1.3, ambient: 0.65, interior: true },
    cameras: [
      { id: 'r1', name: '餐厅全景 26mm', position: [0, 1.65, 5.4], target: [0, 1.2, -4], lens: 26, width: 1280, height: 720 },
      { id: 'r2', name: '对坐双人 45mm', position: [-2.0, 1.35, 2.4], target: [-1.95, 1.15, -2.4], lens: 45, width: 1280, height: 720 },
    ],
  };
}

// ---------- 场景 9：医院走廊 ----------
function sceneHospital() {
  const objects = [];
  objects.push(box('fl', '地板', '地板', [0, -0.05, 0], [3.2, 0.1, 40], '#cfd6d8', { type: '地形' }));
  objects.push(box('ceil', '天花板', '天花板', [0, 3.0, 0], [3.2, 0.1, 40], '#f4f7f8', { type: '室内' }));
  objects.push(box('wall-l', '墙', '墙', [-1.6, 0, 0], [0.2, 3.0, 40], '#dfe7e9', { type: '室内' }));
  objects.push(box('wall-r', '墙', '墙', [1.6, 0, 0], [0.2, 3.0, 40], '#dfe7e9', { type: '室内' }));
  // 右侧一排病房门，每 5 米一扇
  for (let i = 0; i < 7; i++) {
    const z = -15 + i * 5;
    objects.push(box(`door-${i}`, `病房门${i + 1}`, '门', [1.48, 0, z], [0.1, 2.1, 1.1], '#9fb0b6', { type: '室内', facing: 270 }));
    objects.push(box(`sign-${i}`, `门牌${i + 1}`, '门牌', [1.46, 2.25, z], [0.06, 0.25, 0.5], '#6d8f9c', { type: '室内' }));
  }
  // 左侧窗户
  for (let i = 0; i < 6; i++) {
    objects.push(box(`win-${i}`, '窗', '窗', [-1.48, 1.6, -14 + i * 5.6], [0.08, 1.3, 2.2], '#a9c8dd', { type: '室内' }));
  }
  // 靠墙长椅
  for (let i = 0; i < 4; i++) {
    const z = -12 + i * 7;
    objects.push(box(`bench-${i}`, `长椅${i + 1}`, '长椅', [-1.0, 0.42, z], [0.5, 0.08, 1.8], '#6f8f9c', { type: '家具', facing: 90 }));
    objects.push(box(`bench-leg-${i}`, `长椅${i + 1}`, '长椅', [-1.0, 0.2, z], [0.4, 0.4, 0.15], '#4f6b76', { type: '家具' }));
  }
  // 尽头的门和灯
  objects.push(box('end-door', '尽头门', '门', [0, 0, -19.9], [1.6, 2.2, 0.1], '#8fa3aa', { type: '室内', facing: 0 }));
  for (let i = 0; i < 5; i++) {
    objects.push(box(`lamp-${i}`, `顶灯${i + 1}`, '顶灯', [0, 2.92, -16 + i * 8], [0.9, 0.06, 0.4], '#f2f6f7', { type: '道具' }));
  }
  // 人：医生和护士迎面走来，一个人坐在长椅上
  objects.push(person('doc', '医生', '主角', [-0.5, 0, -3.0], '#d94f8a', 0, { role: '主角' }));
  objects.push(person('nurse', '护士', '配角', [0.55, 0, -5.5], '#3f7fd9', 0, { role: '配角' }));
  objects.push(person('patient', '候诊的人', '群演', [-1.0, 0, -12.0], '#7fb0d9', 90, { size: [0.5, 1.2] }));

  return {
    id: 'demo-hospital', name: '示范场景九 · 医院走廊', unit: 'meter', objects,
    palette: { 墙: '#dfe7e9', 地板: '#cfd6d8', 天花板: '#f4f7f8', 窗: '#a9c8dd', 门: '#9fb0b6', 门牌: '#6d8f9c', 长椅: '#6f8f9c', 顶灯: '#f2f6f7', 主角: '#d94f8a', 配角: '#3f7fd9' },
    lighting: { sunDirection: [-6, 10, 4], sunIntensity: 1.1, ambient: 0.75, interior: true },
    cameras: [
      { id: 'h1', name: '走廊纵深 24mm', position: [0, 1.6, 12], target: [0, 1.3, -18], lens: 24, width: 1280, height: 720 },
      { id: 'h2', name: '迎面中景 50mm', position: [0, 1.55, 3.0], target: [-0.4, 1.3, -4.5], lens: 50, width: 1280, height: 720 },
    ],
  };
}

// ---------- 场景 10：仓库 / 车间 ----------
function sceneWarehouse() {
  const objects = [];
  objects.push(box('fl', '地板', '地板', [0, -0.05, 0], [26, 0.1, 20], '#8f9295', { type: '地形' }));
  objects.push(box('wall-b', '墙', '墙', [0, 0, -10], [26, 6, 0.3], '#b9bcbd', { type: '室内' }));
  objects.push(box('wall-l', '墙', '墙', [-13, 0, 0], [0.3, 6, 20], '#b9bcbd', { type: '室内' }));
  objects.push(box('wall-r', '墙', '墙', [13, 0, 0], [0.3, 6, 20], '#b9bcbd', { type: '室内' }));
  // 屋顶：一整块平板盖住，否则两坡之间的缝会漏出天空
  objects.push(box('roof', '屋顶', '屋顶', [0, 6.4, 0], [26.4, 0.2, 20.4], '#9aa0a2', { type: '建筑' }));
  // 天窗：贴在屋顶下表面的亮色板
  for (let i = 0; i < 4; i++) {
    objects.push(box(`skylight-${i}`, '天窗', '天窗', [-8 + i * 5.3, 6.25, 0], [3.0, 0.1, 1.2], '#cfe0ea', { type: '室内' }));
  }
  // 货架：三排长货架，每排四层，柱子贯通到顶。
  // 原来做成 3×2 一堆小货架、每层只靠两端立柱，看上去是零散的木条
  const RACK_LEN = 12;       // 一排长多少
  const RACK_DEPTH = 1.2;    // 搁板进深
  const RACK_LEVELS = 4;
  const RACK_TOP = 4.6;
  const BAY = 3.0;           // 立柱间距
  for (let r = 0; r < 3; r++) {
    const z = -6.5 + r * 4.0;
    const name = `货架${r + 1}`;
    // 每一层一整块搁板，横跨整排
    for (let level = 0; level < RACK_LEVELS; level++) {
      const y = 0.35 + level * 1.15;
      objects.push(box(`shelf-${r}-${level}`, name, '货架',
        [0, y, z], [RACK_LEN, 0.08, RACK_DEPTH], '#c4703a', { type: '家具', facing: 0 }));
    }
    // 立柱：沿排长每 3 米一根，前后各一列，从地面到架顶
    for (let i = 0; i <= RACK_LEN / BAY; i++) {
      const x = -RACK_LEN / 2 + i * BAY;
      for (const dz of [-RACK_DEPTH / 2, RACK_DEPTH / 2]) {
        objects.push(box(`post-${r}-${i}-${dz < 0 ? 'a' : 'b'}`, name, '货架',
          [x, RACK_TOP / 2, z + dz], [0.1, RACK_TOP, 0.1], '#a85f30', { type: '家具' }));
      }
    }
    // 架上码放的货箱：箱底正好落在搁板上表面（搁板中心 + 4 厘米厚的一半）
    for (let level = 0; level < RACK_LEVELS; level++) {
      const shelfTop = 0.35 + level * 1.15 + 0.04;
      const y = shelfTop + 0.275;
      for (let i = 0; i < 4; i++) {
        const x = -RACK_LEN / 2 + 1.6 + i * 3.0;
        objects.push(box(`crate-${r}-${level}-${i}`, `货箱${r + 1}-${level + 1}-${i + 1}`, '货箱',
          [x, y, z], [0.9, 0.55, 0.8], '#b99c74', { type: '道具', facing: 0 }));
      }
    }
  }
  // 地上待发的货箱：靠两侧墙边码放，不挡住中间过道和人物
  for (let i = 0; i < 10; i++) {
    const right = i % 2 === 1;
    const x = right ? 6.5 + (i % 5) * 1.2 : -9.5 + (i % 5) * 1.2;
    const z = 6.0 + Math.floor(i / 5) * 1.4;
    objects.push(box(`carton-${i}`, `货箱${i + 1}`, '货箱', [x, 0.3, z], [0.9, 0.6, 0.9], '#b99c74', { type: '道具', facing: 0 }));
  }
  // 叉车：靠左墙停放
  objects.push(box('fork-body', '叉车', '叉车', [-10.5, 0.6, 2.0], [1.4, 1.0, 2.2], '#d8a13a', { type: '交通', facing: 0 }));
  objects.push(box('fork-mast', '叉车', '叉车', [-10.5, 1.6, 0.9], [1.0, 2.2, 0.15], '#8d8f90', { type: '交通', facing: 0 }));
  objects.push(box('fork-a', '叉车', '叉车', [-10.9, 0.12, 0.0], [0.12, 0.06, 1.8], '#8d8f90', { type: '交通', facing: 0 }));
  objects.push(box('fork-b', '叉车', '叉车', [-10.1, 0.12, 0.0], [0.12, 0.06, 1.8], '#8d8f90', { type: '交通', facing: 0 }));
  // 人：工头站在过道口指挥，两个工人搬箱子
  objects.push(person('w-lead', '老赵', '主角', [-2.4, 0, 5.2], '#d94f8a', 180, { role: '主角' }));
  objects.push(person('w-1', '工人甲', '群演', [-5.6, 0, 4.9], '#7fb0d9', 210));
  objects.push(person('w-2', '工人乙', '群演', [-4.9, 0, 4.5], '#7fb0d9', 200));

  return {
    id: 'demo-warehouse', name: '示范场景十 · 仓库车间', unit: 'meter', objects,
    palette: { 墙: '#b9bcbd', 地板: '#8f9295', 屋顶: '#9aa0a2', 天窗: '#cfe0ea', 货架: '#c4703a', 货箱: '#b99c74', 叉车: '#d8a13a', 主角: '#d94f8a', 群演: '#7fb0d9' },
    lighting: { sunDirection: [2, 4, 8], sunIntensity: 0.9, ambient: 1.15, interior: true },
    cameras: [
      // 纵深机位：顺着两条货架之间的过道往里看
      { id: 'w1', name: '仓库纵深 24mm', position: [0, 1.7, 12.0], target: [0, 2.4, -8], lens: 24, width: 1280, height: 720 },
      // 侧机位：从仓库一角斜看过道和货架
      { id: 'w2', name: '货架过道 35mm', position: [9.5, 1.6, 8.0], target: [-2.0, 2.6, -5.0], lens: 35, width: 1280, height: 720 },
    ],
  };
}

async function main() {
  await fs.mkdir(OUT, { recursive: true });
  for (const scene of [scenePlaza(), sceneClassroom(), sceneStreet(), sceneLiving(),
    sceneNature(), sceneBedroom(), sceneOffice(), sceneRestaurant(), sceneHospital(), sceneWarehouse()]) {
    const p = path.join(OUT, `${scene.id}.json`);
    await fs.writeFile(p, JSON.stringify(scene, null, 2), 'utf8');
    console.log(`${scene.id}: ${scene.objects.length} 个物件，${scene.cameras.length} 台机位`);
  }
}

main().catch((e) => { console.error(e); process.exit(1); });
