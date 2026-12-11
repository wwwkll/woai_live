// 纯 CPU 光栅化：不依赖浏览器与显卡，按机位渲出 PNG，并给出标签统计。
// 支持三种出图：普通透视、360 全景（等距柱状）、鱼眼（等距投影）。
import zlib from 'node:zlib';
import { regionAt, patchAt } from '../shared/terrain-ops.mjs';
import { placeAll } from '../shared/placement.mjs';
import { resolveMeshObjects } from './models.mjs';

const NEAR = 0.05;
const SKY = [26, 29, 34];
const DEFAULT_SUN = [6, 10, 4];

function normalize3(v) {
  const l = Math.hypot(v[0], v[1], v[2]) || 1;
  return [v[0] / l, v[1] / l, v[2] / l];
}
function cross(a, b) {
  return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
}
function sub(a, b) { return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]; }
function dot(a, b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }

function hexToRgb(hex, fallback = [207, 211, 216]) {
  if (typeof hex !== 'string') return fallback;
  const m = hex.trim().match(/^#?([0-9a-f]{6})$/i);
  if (!m) return fallback;
  const n = parseInt(m[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

// three.js Euler XYZ 次序的旋转矩阵（行主序）
function eulerMatrix(x, y, z) {
  const c1 = Math.cos(x), s1 = Math.sin(x);
  const c2 = Math.cos(y), s2 = Math.sin(y);
  const c3 = Math.cos(z), s3 = Math.sin(z);
  return [
    c2 * c3, -c2 * s3, s2,
    c1 * s3 + s1 * s2 * c3, c1 * c3 - s1 * s2 * s3, -s1 * c2,
    s1 * s3 - c1 * s2 * c3, s1 * c3 + c1 * s2 * s3, c1 * c2,
  ];
}
function applyMat(m, v) {
  return [
    m[0] * v[0] + m[1] * v[1] + m[2] * v[2],
    m[3] * v[0] + m[4] * v[1] + m[5] * v[2],
    m[6] * v[0] + m[7] * v[1] + m[8] * v[2],
  ];
}

function boxTriangles(obj, color, labelIndex) {
  const [w, h, d] = obj.size || [1, 1, 1];
  const pos = obj.position || [0, 0, 0];
  const rot = obj.rotation || [0, 0, 0];
  const m = eulerMatrix(rot[0] || 0, rot[1] || 0, rot[2] || 0);
  const hx = w / 2, hy = h / 2, hz = d / 2;
  const corner = (key) => {
    const [sx, sy, sz] = key;
    const local = [(sx === '+' ? 1 : -1) * hx, (sy === '+' ? 1 : -1) * hy, (sz === '+' ? 1 : -1) * hz];
    const r = applyMat(m, local);
    return [pos[0] + r[0], pos[1] + hy + r[1], pos[2] + r[2]];
  };
  const faces = [
    ['--+', '+-+', '+++', '-++'],
    ['+--', '---', '-+-', '++-'],
    ['+--', '+-+', '+++', '++-'],
    ['--+', '---', '-+-', '-++'],
    ['-++', '+++', '++-', '-+-'],
    ['---', '+--', '+-+', '--+'],
  ];
  const tris = [];
  for (const f of faces) {
    const p = f.map(corner);
    tris.push([p[0], p[1], p[2]], [p[0], p[2], p[3]]);
  }
  return tris.map((t) => ({ v: t, color, labelIndex }));
}

function billboardTriangles(obj, color, labelIndex, cam) {
  const w = obj.size?.[0] ?? 0.6;
  const h = obj.size?.[1] ?? 1.7;
  const pos = obj.position || [0, 0, 0];
  const center = [pos[0], pos[1] + h / 2, pos[2]];
  // 人的竖轴永远是竖直的：只跟着镜头左右转。机器的"上"方向会随俯仰偏斜，
  // 直接拿它当立牌的竖轴，俯拍时人会被压成矮方块。所以竖轴固定用世界向上。
  const u = [0, 1, 0];
  let r = cam.right;
  // 只剩左右：把镜头的右向压到水平面上，俯拍仰拍都还是同一个横向
  const flat = Math.hypot(r[0], r[2]) > 1e-6 ? [r[0], 0, r[2]] : [1, 0, 0];
  const rl = Math.hypot(...flat) || 1;
  r = [flat[0] / rl, 0, flat[2] / rl];
  const p = (sx, sy) => [
    center[0] + r[0] * sx * w / 2 + u[0] * sy * h / 2,
    center[1] + r[1] * sx * w / 2 + u[1] * sy * h / 2,
    center[2] + r[2] * sx * w / 2 + u[2] * sy * h / 2,
  ];
  const a = p(-1, -1), b = p(1, -1), c = p(1, 1), d = p(-1, 1);
  return [{ v: [a, b, c], color, labelIndex }, { v: [a, c, d], color, labelIndex }];
}

/** 地形：高程网格。heights 为 (resolution+1)^2 个以米为单位的高程，缺省全 0 表示平地。
 * regions 是画在地形表面的染色区（湖、瀑布等），只改颜色不改几何，所以不会出现闪面。
 */
function terrainTriangles(obj, color, labelIndex, labelIndexMap, patches = []) {
  const [w, , d] = obj.size || [20, 1, 20];
  const res = Math.min(Math.max(obj.resolution || 32, 4), 96);
  const pos = obj.position || [0, 0, 0];
  const heights = obj.heights || [];
  const heightAt = (ix, iz) => heights[iz * (res + 1) + ix] || 0;
  const stepX = w / res, stepZ = d / res;
  const point = (ix, iz) => [pos[0] - w / 2 + ix * stepX, pos[1] + heightAt(ix, iz), pos[2] - d / 2 + iz * stepZ];

  // 顶点法线：用相邻高程差算，得到平滑明暗，避免一格一格的条带
  const normalAt = (ix, iz) => {
    const hx0 = heightAt(Math.max(0, ix - 1), iz);
    const hx1 = heightAt(Math.min(res, ix + 1), iz);
    const hz0 = heightAt(ix, Math.max(0, iz - 1));
    const hz1 = heightAt(ix, Math.min(res, iz + 1));
    const sx = (ix === 0 || ix === res) ? stepX : 2 * stepX;
    const sz = (iz === 0 || iz === res) ? stepZ : 2 * stepZ;
    return normalize3([-(hx1 - hx0) / sx, 1, -(hz1 - hz0) / sz]);
  };

  const colorFn = (p) => {
    const u = (p[0] - pos[0] + w / 2) / w;
    const v = (p[2] - pos[2] + d / 2) / d;
    // 先看独立染色区（湖、瀑布等），再看旧的 regions
    const patch = patchAt(patches, u, v);
    const rg = patch || regionAt(obj, u, v);
    if (!rg) return { rgb: color, li: labelIndex };
    const li = labelIndexMap.get(rg.label || obj.label || '地形');
    return { rgb: hexToRgb(rg.color, color), li: li === undefined ? labelIndex : li };
  };

  const tris = [];
  for (let iz = 0; iz < res; iz++) {
    for (let ix = 0; ix < res; ix++) {
      const a = point(ix, iz), b = point(ix + 1, iz), c = point(ix + 1, iz + 1), dd = point(ix, iz + 1);
      const na = normalAt(ix, iz), nb = normalAt(ix + 1, iz), nc = normalAt(ix + 1, iz + 1), nd = normalAt(ix, iz + 1);
      tris.push(
        { v: [a, b, c], color, labelIndex, colorFn, vertexNormals: [na, nb, nc] },
        { v: [a, c, dd], color, labelIndex, colorFn, vertexNormals: [na, nc, nd] },
      );
    }
  }
  return tris;
}

// ---- 相机 ----

/** 焦距（毫米）换算竖向视场角（度） */
export function lensToFov(lensMm, sensorHeightMm = 24) {
  return (2 * Math.atan(sensorHeightMm / (2 * lensMm)) * 180) / Math.PI;
}

export function buildCamera(spec, width, height, basis) {
  const eye = spec.position || [8, 6, 10];
  let f;
  let rightVec;
  let upVec;
  if (basis) {
    ({ f, right: rightVec, up: upVec } = basis);
  } else {
    const target = spec.target || [0, 1, 0];
    const up0 = [0, 1, 0];
    f = normalize3(sub(target, eye));
    let right = cross(f, up0);
    if (Math.hypot(...right) < 1e-6) right = [1, 0, 0];
    rightVec = normalize3(right);
    upVec = normalize3(cross(rightVec, f));
  }
  const fovDeg = spec.lens ? lensToFov(spec.lens, spec.sensorHeight || 24) : (spec.fov ?? 55);
  const focal = 1 / Math.tan(((fovDeg * Math.PI) / 180) / 2);
  return { eye, f, right: rightVec, up: upVec, focal, width, height, aspect: width / height };
}

function project(cam, p) {
  const v = sub(p, cam.eye);
  return { x: dot(v, cam.right), y: dot(v, cam.up), z: dot(v, cam.f) };
}
function toScreen(cam, pv) {
  const ndcX = (pv.x * cam.focal) / (pv.z * cam.aspect);
  const ndcY = (pv.y * cam.focal) / pv.z;
  return { sx: (ndcX * 0.5 + 0.5) * cam.width, sy: (0.5 - ndcY * 0.5) * cam.height, z: pv.z };
}

function clipNear(tri) {
  const out = [];
  const inside = (p) => p.z >= NEAR;
  const interp = (a, b) => {
    const t = (NEAR - a.z) / (b.z - a.z);
    return { x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t, z: NEAR };
  };
  for (let i = 0; i < tri.length; i++) {
    const cur = tri[i];
    const nxt = tri[(i + 1) % tri.length];
    const ci = inside(cur), ni = inside(nxt);
    if (ci) out.push(cur);
    if (ci !== ni) out.push(interp(cur, nxt));
  }
  return out;
}

function meshTriangles(obj, color, labelIndex) {
  const p = obj.positions || [];
  const ns = Array.isArray(obj.normals) && obj.normals.length === p.length / 3 ? obj.normals : null;
  const vns = Array.isArray(obj.vertexNormals) && obj.vertexNormals.length === p.length ? obj.vertexNormals : null;
  const offset = obj.position || [0, 0, 0];
  const tris = [];
  let t = 0;
  for (let i = 0; i + 8 < p.length; i += 9, t += 1) {
    const a = [p[i] + offset[0], p[i + 1] + offset[1], p[i + 2] + offset[2]];
    const b = [p[i + 3] + offset[0], p[i + 4] + offset[1], p[i + 5] + offset[2]];
    const c = [p[i + 6] + offset[0], p[i + 7] + offset[1], p[i + 8] + offset[2]];
    const normal = ns
      ? normalize3([ns[t * 3], ns[t * 3 + 1], ns[t * 3 + 2]])
      : normalize3(cross(sub(b, a), sub(c, a)));
    const tri = { v: [a, b, c], color, labelIndex, normal };
    if (vns) {
      tri.vertexNormals = [
        normalize3([vns[i], vns[i + 1], vns[i + 2]]),
        normalize3([vns[i + 3], vns[i + 4], vns[i + 5]]),
        normalize3([vns[i + 6], vns[i + 7], vns[i + 8]]),
      ];
    }
    tris.push(tri);
  }
  return tris;
}

/** 物件是否参与某种控制图。物件没写 controls 时默认参与；
 * 写 controls: false 表示三种控制图都不算；写对象时按通道单独关（没写的通道仍参与）。 */
export function objectInControl(obj, channel) {
  const c = obj?.controls;
  if (c === false) return false;
  if (!c || typeof c !== 'object') return true;
  return c[channel] !== false;
}

/** 控制图专用的场景：去掉不参与该通道的物件。白模彩图仍用完整场景。 */
export function mergedForControl(merged, channel) {
  const objects = merged.objects || [];
  if (!objects.some((o) => o && (o.controls === false || (o.controls && typeof o.controls === 'object')))) return merged;
  return { ...merged, objects: objects.filter((o) => objectInControl(o, channel)) };
}

/** 深度图：按机位看过去的距离，近亮远暗（可反转），用于 Depth ControlNet */
export function depthImage({ buffers, near = null, far = null, invert = false, mode = 'linear' }) {
  const { zbuf, W, H } = buffers;
  let min = Infinity;
  let max = -Infinity;
  for (let i = 0; i < zbuf.length; i++) {
    const d = zbuf[i];
    if (!Number.isFinite(d)) continue;
    if (d < min) min = d;
    if (d > max) max = d;
  }
  if (!Number.isFinite(min)) { min = 0; max = 1; }
  const lo = near ?? min;
  const hi = far ?? max;
  const span = Math.max(hi - lo, 1e-6);
  const gray = new Uint8Array(W * H * 3).fill(255);
  for (let i = 0; i < W * H; i++) {
    const d = zbuf[i];
    let t;
    // 背景（没有打到任何东西）按最远处理，避免和近处一样是白色
    if (!Number.isFinite(d)) t = 0;
    else if (mode === 'inverse') {
      // 视差深度（1/z），和 MiDaS 那类深度图的分布更接近
      const invD = 1 / Math.max(d, 1e-3);
      const invLo = 1 / Math.max(hi, 1e-3);
      const invHi = 1 / Math.max(lo, 1e-3);
      t = (invD - invLo) / Math.max(invHi - invLo, 1e-6);
    } else {
      t = 1 - (d - lo) / span;
    }
    t = Math.max(0, Math.min(1, invert ? 1 - t : t));
    const v = Math.round(t * 255);
    gray[i * 3] = v;
    gray[i * 3 + 1] = v;
    gray[i * 3 + 2] = v;
  }
  return { png: encodePng(gray, W, H), near: lo, far: hi };
}

/** 线稿：用标签边界和深度跳变提取轮廓。
 * 比在白模截图上跑 Canny 干净——没有材质噪点，边界来自几何本身。
 * wrapX：全景图左右是接起来的，最后一列要跟第一列比，否则接缝处会断线。 */
export function lineartImage({ buffers, depthJump = 0.08, width = 1, wrapX = false }) {
  const { zbuf, lab, W, H } = buffers;
  const gray = new Uint8Array(W * H * 3).fill(255);
  const isEdge = (x, y) => {
    const i = y * W + x;
    const d = zbuf[i];
    for (const [dx, dy] of [[1, 0], [0, 1]]) {
      let nx = x + dx;
      const ny = y + dy;
      if (ny >= H) continue;
      if (nx >= W) {
        if (!wrapX || dx === 0) continue;
        nx = 0;
      }
      const j = ny * W + nx;
      const nd = zbuf[j];
      if (lab[i] !== lab[j]) return true;
      if (Number.isFinite(d) && Number.isFinite(nd)) {
        const denom = Math.max(d, nd, 1e-3);
        if (Math.abs(d - nd) / denom > depthJump) return true;
      } else if (Number.isFinite(d) !== Number.isFinite(nd)) {
        return true;
      }
    }
    return false;
  };
  for (let y = 0; y < H; y++) {
    for (let x = 0; x < W; x++) {
      if (!isEdge(x, y)) continue;
      for (let t = 0; t < width; t++) {
        const xx = Math.min(W - 1, x + t);
        const i3 = (y * W + xx) * 3;
        gray[i3] = 0; gray[i3 + 1] = 0; gray[i3 + 2] = 0;
      }
    }
  }
  return { png: encodePng(gray, W, H) };
}

/** 法线图：直接用几何法线（相机视角空间），给 Normal ControlNet 用。
 * 没有法线缓冲时退回按深度梯度近似。 */
export function normalImage({ buffers }) {
  const { zbuf, W, H, nbuf } = buffers;
  const gray = new Uint8Array(W * H * 3).fill(128);
  if (nbuf && nbuf.length === W * H * 3) {
    for (let i = 0; i < W * H; i++) {
      if (!Number.isFinite(zbuf[i])) continue;
      const nx = nbuf[i * 3];
      const ny = nbuf[i * 3 + 1];
      const nz = nbuf[i * 3 + 2];
      if (!Number.isFinite(nx)) continue;
      gray[i * 3] = Math.round((nx * 0.5 + 0.5) * 255);
      gray[i * 3 + 1] = Math.round((ny * 0.5 + 0.5) * 255);
      gray[i * 3 + 2] = Math.round((-nz * 0.5 + 0.5) * 255);
    }
    return { png: encodePng(gray, W, H) };
  }
  const at = (x, y) => {
    const d = zbuf[Math.min(H - 1, Math.max(0, y)) * W + Math.min(W - 1, Math.max(0, x))];
    return Number.isFinite(d) ? d : 0;
  };
  for (let y = 0; y < H; y++) {
    for (let x = 0; x < W; x++) {
      const d = zbuf[y * W + x];
      if (!Number.isFinite(d)) continue;
      const dx = at(x + 1, y) - at(x - 1, y);
      const dy = at(x, y + 1) - at(x, y - 1);
      const n = normalize3([-dx * 2, -dy * 2, 1]);
      const i = y * W + x;
      gray[i * 3] = Math.round((n[0] * 0.5 + 0.5) * 255);
      gray[i * 3 + 1] = Math.round((n[1] * 0.5 + 0.5) * 255);
      gray[i * 3 + 2] = Math.round((n[2] * 0.5 + 0.5) * 255);
    }
  }
  return { png: encodePng(gray, W, H) };
}

function hslToRgb(h, s, l) {
  const f = (n) => {
    const k = (n + h / 30) % 12;
    const a = s * Math.min(l, 1 - l);
    return l - a * Math.max(-1, Math.min(k - 3, 9 - k, 1));
  };
  return [Math.round(f(0) * 255), Math.round(f(8) * 255), Math.round(f(4) * 255)];
}

/** 默认调色板：按黄金角散开，保证相邻元素颜色差异大 */
export function defaultColorAt(i) {
  return hslToRgb((i * 137.508) % 360, 0.62, 0.58);
}

/**
 * 彩色标注图：把每个元素（或每个分类）涂成不同颜色。
 * mode='category' 按分类（房子、树、人物……）；mode='object' 按单个元素。
 */
export function renderLabelMap({ merged, camera, width, height, mode = 'category', background = '#161616', palette = null }) {
  const buffers = renderBuffers({ merged, camera, width, height });
  const { lab, idbuf, labels, objects, W, H } = buffers;
  const pal = palette || merged.palette || {};
  const rgb = new Uint8Array(W * H * 3);
  const bg = hexToRgb(background);
  const colorCache = new Map();
  const colorFor = (key) => {
    if (colorCache.has(key)) return colorCache.get(key);
    const list = mode === 'object' ? objects : labels;
    const idx = Math.max(0, list.findIndex((x) => (mode === 'object' ? (x.id === key || x.name === key) : x === key)));
    const c = pal[key] ? hexToRgb(pal[key]) : defaultColorAt(idx);
    colorCache.set(key, c);
    return c;
  };
  const counts = new Map();
  for (let i = 0; i < W * H; i++) {
    let key = null;
    if (mode === 'object') {
      const oi = idbuf[i];
      if (oi > 0) key = objects[oi - 1]?.id || null;
    } else {
      const li = lab[i];
      if (li >= 0) key = labels[li] || null;
    }
    if (!key) {
      rgb[i * 3] = bg[0]; rgb[i * 3 + 1] = bg[1]; rgb[i * 3 + 2] = bg[2];
      continue;
    }
    const c = colorFor(key);
    rgb[i * 3] = c[0]; rgb[i * 3 + 1] = c[1]; rgb[i * 3 + 2] = c[2];
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  const total = W * H;
  const legend = [...counts.entries()].map(([key, n]) => {
    const c = colorFor(key);
    const obj = mode === 'object' ? objects.find((o) => o.id === key) : null;
    return {
      key,
      name: obj ? (obj.name || obj.id) : key,
      label: obj ? (obj.label || '未分类') : key,
      color: `#${c.map((v) => v.toString(16).padStart(2, '0')).join('')}`,
      pixels: n,
      coverage: Number(((n / total) * 100).toFixed(1)),
    };
  }).sort((a, b) => b.pixels - a.pixels);
  return { png: encodePng(rgb, W, H), legend, W, H };
}

function buildTriangles(merged, cam) {
  const objects = placeAll(resolveMeshObjects(merged.objects || []));
  const patches = objects.filter((o) => o.shape === 'patch');
  const names = new Set();
  for (const o of objects) {
    names.add(o.label || '未分类');
    if (o.shape === 'terrain') for (const rg of o.regions || []) names.add(rg.label || o.label || '地形');
  }
  const labels = [...names];
  const labelIndex = new Map(labels.map((n, i) => [n, i]));
  const tri = [];
  const tris = tri;
  let objIndex = 0;
  for (const obj of objects) {
    objIndex += 1;
    if (obj.shape === 'patch') continue;
    const color = hexToRgb(obj.color);
    const li = labelIndex.get(obj.label || '未分类');
    let list;
    if (obj.shape === 'billboard') list = billboardTriangles(obj, color, li, cam);
    else if (obj.shape === 'mesh') list = meshTriangles(obj, color, li);
    else if (obj.shape === 'terrain') {
      const mine = patches.filter((p) => !p.terrainId || p.terrainId === obj.id);
      list = terrainTriangles(obj, color, li, labelIndex, mine);
    } else list = boxTriangles(obj, color, li);
    for (const t of list) {
      t.objIndex = objIndex;
      t.objId = obj.id;
      t.objName = obj.name || obj.id;
    }
    tris.push(...list);
  }
  return { labels, tris, objects };
}

/**
 * 渲染到内存缓冲：返回 RGB、深度、标签三张图。
 */
export function renderBuffers({ merged, camera, width, height, basis = null }) {
  const cam = buildCamera(camera, width, height, basis);
  const { labels, tris, objects } = buildTriangles(merged, cam);
  const W = width, H = height;
  const rgb = new Uint8Array(W * H * 3);
  const zbuf = new Float32Array(W * H).fill(Infinity);
  const lab = new Int16Array(W * H).fill(-1);
  const idbuf = new Int32Array(W * H).fill(0);
  // 遮挡探针：每个物件"如果画面里只有它，会占多少像素"。
  // 不能全场共用一张归属图：别人的面若在亚像素上与它交错，边界像素会被判给别人，
  // 量出来的遮挡就是假的。所以按物件分组，各算各自的轮廓。
  const corePixels = new Int32Array(objects.length + 1);
  const coreBlocked = new Map();
  const coreFrame = new Map();
  const probeMasks = new Map();
  const trisByObject = new Map();
  for (const tri of tris) {
    if (!trisByObject.has(tri.objIndex)) trisByObject.set(tri.objIndex, []);
    trisByObject.get(tri.objIndex).push(tri);
  }
  for (const [objIndex, group] of trisByObject) {
    const probeZbuf = new Float32Array(W * H).fill(Infinity);
    const baseY = objects[objIndex - 1]?.position?.[1] ?? 0;
    for (const tri of group) {
      // 背面不算它自己看得见的那一遍：和主渲染一样按朝向剔除
      const faceN = tri.normal || normalize3(cross(sub(tri.v[1], tri.v[0]), sub(tri.v[2], tri.v[0])));
      const basisN = Array.isArray(tri.vertexNormals)
        ? normalize3([
          tri.vertexNormals[0][0] + tri.vertexNormals[1][0] + tri.vertexNormals[2][0],
          tri.vertexNormals[0][1] + tri.vertexNormals[1][1] + tri.vertexNormals[2][1],
          tri.vertexNormals[0][2] + tri.vertexNormals[1][2] + tri.vertexNormals[2][2],
        ])
        : faceN;
      const facing = dot(basisN, sub(cam.eye, tri.v[0])) >= 0;
      const clipped = clipNear(tri.v.map((p) => project(cam, p)));
      for (let k = 1; k < clipped.length - 1; k++) {
        rasterizeCore({
          W, H,
          a: toScreen(cam, clipped[0]),
          b: toScreen(cam, clipped[k]),
          c: toScreen(cam, clipped[k + 1]),
          coreIdx: probeZbuf,
          facing,
        });
      }
    }
    let n = 0;
    for (let i = 0; i < probeZbuf.length; i++) if (probeZbuf[i] !== Infinity) n++;
    corePixels[objIndex] = n;
    probeMasks.set(objIndex, probeZbuf);
    // 出镜：这件东西在画面框外伸出去多少。用没裁过的屏幕坐标量，
    // 出画和被人挡住不是一回事——挡住是前面有东西，出画是框子把它切掉了。
    // 只看世界坐标 y ≥ 地面 的部分：模型埋在地下的底座不算它伸出去的体积。
    let sy0 = Infinity;
    let sy1 = -Infinity;
    for (const tri of group) {
      const vs = [];
      for (const p of tri.v) {
        const s = project(cam, p);
        if (!(s.z > NEAR)) continue;
        vs.push([p, s]);
      }
      if (vs.length < 2) continue;
      const groundY = baseY;
      // 与地面平面求交，得到"露在地面之上"的轮廓
      const above = [];
      for (let k = 0; k < 3; k++) {
        const [pa, sa] = vs[k] ? vs[k] : [null, null];
        const [pb, sb] = vs[(k + 1) % 3] ? vs[(k + 1) % 3] : [null, null];
        if (!pa || !pb) continue;
        if (pa[1] >= groundY) above.push(sa);
        if ((pa[1] - groundY) * (pb[1] - groundY) < 0) {
          const t = (groundY - pa[1]) / (pb[1] - pa[1]);
          above.push([sa[0] + (sb[0] - sa[0]) * t, sa[1] + (sb[1] - sa[1]) * t, sa[2] + (sb[2] - sa[2]) * t]);
        }
      }
      const pts = above.length >= 2 ? above : vs.map(([, s]) => s);
      for (const s of pts) {
        const y = ((1 - (s.y / s.z) * cam.focal) / 2) * H;
        if (y < sy0) sy0 = y;
        if (y > sy1) sy1 = y;
      }
    }
    if (Number.isFinite(sy0) && sy1 > sy0) {
      const total = sy1 - sy0;
      coreFrame.set(objIndex, {
        top: Math.max(0, Math.min(1, -sy0 / total)),
        bottom: Math.max(0, Math.min(1, (sy1 - H) / total)),
      });
    }
  }
  // 法线缓冲存相机空间法线（右、上、朝里），法线图直接用它，不再靠深度猜
  const nbuf = new Float32Array(W * H * 3).fill(NaN);

  for (let i = 0; i < W * H; i++) {
    rgb[i * 3] = SKY[0]; rgb[i * 3 + 1] = SKY[1]; rgb[i * 3 + 2] = SKY[2];
  }

  const sun = normalize3(merged.lighting?.sunDirection || DEFAULT_SUN);
  const intensity = merged.lighting?.sunIntensity ?? 1.6;
  const ambient = merged.lighting?.ambient ?? 0.45;
  // 补光来自太阳的反方向，让朝向不同的面有明暗差
  const fillDir = normalize3([-sun[0], 0.35, -sun[2]]);
  const simple = merged.lighting?.model === 'simple';
  // 室内场景可选"环境光抬升"：关灯式的室内没有天光，墙会一路压黑
  const lift = merged.lighting?.interior === true;

  for (const tri of tris) {
    const view = tri.v.map((p) => project(cam, p));
    const clipped = clipNear(view);
    if (clipped.length < 3) continue;
    const n0 = tri.normal || normalize3(cross(sub(tri.v[1], tri.v[0]), sub(tri.v[2], tri.v[0])));
    // 导入模型的绕序不一定统一：看不到的那面才按反方向算，正确绕序的场景不受影响。
    // 有顶点法线时以顶点法线为准，地形、曲面靠它判定朝向。
    const toEye = sub(cam.eye, tri.v[0]);
    const faceN = tri.normal || normalize3(cross(sub(tri.v[1], tri.v[0]), sub(tri.v[2], tri.v[0])));
    const basisN = Array.isArray(tri.vertexNormals)
      ? normalize3([
        tri.vertexNormals[0][0] + tri.vertexNormals[1][0] + tri.vertexNormals[2][0],
        tri.vertexNormals[0][1] + tri.vertexNormals[1][1] + tri.vertexNormals[2][1],
        tri.vertexNormals[0][2] + tri.vertexNormals[1][2] + tri.vertexNormals[2][2],
      ])
      : faceN;
    const flip = dot(basisN, toEye) < 0;
    const n = flip ? [-faceN[0], -faceN[1], -faceN[2]] : faceN;
    // 曲面用顶点法线逐像素着色，低面数也能过渡平滑
    const gouraud = clipped.length === 3 && Array.isArray(tri.vertexNormals);
    const shade = gouraud
      ? 1
      : (simple
        ? Math.min(1.35, ambient + intensity * 0.55 * Math.max(0, dot(n, sun)))
        : shadeOf(n, sun, fillDir, ambient, intensity));
    const col = gouraud ? tri.color : tri.color.map((c) => Math.max(0, Math.min(255, Math.round(c * shade))));
    const perPixel = tri.colorFn && clipped.length === 3;
    const triNormals = gouraud && flip
      ? tri.vertexNormals.map((v) => [-v[0], -v[1], -v[2]])
      : tri.vertexNormals;
    // 法线转到相机空间，并翻到朝向眼睛一侧（墙从屋里看也能得到正的面朝向）
    const toView = (v) => {
      const r = [dot(v, cam.right), dot(v, cam.up), dot(v, cam.f)];
      return r[2] > 0 ? [-r[0], -r[1], -r[2]] : r;
    };
    const nrmView = toView(n);
    const vnView = Array.isArray(triNormals) ? triNormals.map(toView) : null;
    for (let k = 1; k < clipped.length - 1; k++) {
      const sa = toScreen(cam, clipped[0]);
      const sb = toScreen(cam, clipped[k]);
      const sc = toScreen(cam, clipped[k + 1]);
      rasterizeTriangle({
        W, H,
        a: sa,
        b: sb,
        c: sc,
        col, lab: tri.labelIndex, rgb, zbuf, labBuf: lab,
        idBuf: idbuf, objIndex: tri.objIndex,
        colorFn: perPixel ? tri.colorFn : null,
        world: perPixel ? tri.v : null,
        shade,
        sun, fillDir, ambient, intensity,
        vertexNormals: (perPixel || gouraud) && triNormals ? triNormals : null,
        nbuf, nrmView,
        vnView: clipped.length === 3 ? vnView : null,
        cam, lift,
      });
    }
  }

  // 角落与接触处压暗：让六面墙、家具落地这些关系看得出来
  if (!simple && merged.lighting?.ao !== false) {
    applyContactAO(rgb, zbuf, W, H, merged.lighting?.aoStrength ?? 0.5);
  }
  // 远处轻雾：把近景和远景拉开
  const fog = merged.lighting?.fog;
  if (!simple && fog !== false) {
    applyFog(rgb, zbuf, W, H, merged.lighting?.fogDensity ?? 1 / 160, merged.lighting?.fogMax ?? 0.45);
  }

  // 主渲染结束后才知道每个像素画的是谁，这时再回看探针：
  // 探针显示"这件本该画在这里"、主渲染却画了别人，那个别人就是挡它的东西。
  for (const [objIndex, mask] of probeMasks) {
    const m = new Map();
    for (let i = 0; i < mask.length; i++) {
      if (mask[i] === Infinity) continue;
      const v = idbuf[i];
      if (v > 0 && v !== objIndex) m.set(v, (m.get(v) || 0) + 1);
    }
    if (m.size) coreBlocked.set(objIndex, m);
  }

  return { rgb, zbuf, lab, idbuf, nbuf, labels, objects, W, H, corePixels, coreBlocked, coreFrame };
}

/** 半球环境光 + 主光 + 反向补光；朝上的面更亮，朝下的面更暗 */
function shadeOf(n, sun, fillDir, ambient, intensity) {
  const ndl = Math.max(0, dot(n, sun));
  const sky = 0.5 + 0.5 * n[1];
  const fill = Math.max(0, dot(n, fillDir));
  return Math.min(1.45, ambient * (0.5 + 0.5 * sky) + intensity * 0.6 * ndl + 0.18 * fill);
}

/**
 * 室内调色：室内场景没有天空照进来的光，朝向背离灯光的墙会一路压暗，
 * 白模图里连墙和天花板都分不出来。这里把暗处抬起来，只保一点明暗关系。
 */
function liftShade(sh, cam, sun) {
  const toward = -(cam.f[0] * sun[0] + cam.f[1] * sun[1] + cam.f[2] * sun[2]);
  const k = 0.62 + 0.18 * Math.max(-1, Math.min(1, toward));
  return Math.min(1, 1 - (1 - Math.max(0, sh)) * k);
}

/** 屏幕空间接触阴影：邻域内有更近的像素就压暗，成本很低 */
function applyContactAO(rgb, zbuf, W, H, strength = 0.5) {
  const offsets = [
    [-1, -1], [0, -1], [1, -1], [-1, 0], [1, 0], [-1, 1], [0, 1], [1, 1],
  ];
  const radii = [2, 4, 7];
  const src = zbuf.slice();
  for (let y = 0; y < H; y++) {
    for (let x = 0; x < W; x++) {
      const i = y * W + x;
      const z = src[i];
      if (!Number.isFinite(z)) continue;
      let occ = 0;
      let n = 0;
      for (const r of radii) {
        for (const [dx, dy] of offsets) {
          const nx = x + dx * r;
          const ny = y + dy * r;
          if (nx < 0 || ny < 0 || nx >= W || ny >= H) continue;
          const d2 = src[ny * W + nx];
          if (!Number.isFinite(d2)) continue;
          n++;
          if (d2 < z * 0.985 - 0.01) occ++;
        }
      }
      if (!n) continue;
      const f = 1 - strength * (occ / n);
      rgb[i * 3] = Math.max(0, Math.round(rgb[i * 3] * f));
      rgb[i * 3 + 1] = Math.max(0, Math.round(rgb[i * 3 + 1] * f));
      rgb[i * 3 + 2] = Math.max(0, Math.round(rgb[i * 3 + 2] * f));
    }
  }
}

/** 远景轻雾，强度随距离增加，最多到 fogMax */
function applyFog(rgb, zbuf, W, H, density, max) {
  for (let i = 0; i < W * H; i++) {
    const z = zbuf[i];
    if (!Number.isFinite(z)) continue;
    const t = Math.min(max, 1 - Math.exp(-z * density));
    rgb[i * 3] = Math.round(rgb[i * 3] * (1 - t) + SKY[0] * t);
    rgb[i * 3 + 1] = Math.round(rgb[i * 3 + 1] * (1 - t) + SKY[1] * t);
    rgb[i * 3 + 2] = Math.round(rgb[i * 3 + 2] * (1 - t) + SKY[2] * t);
  }
}

/**
 * 遮挡探针的第二步：在这件物件自己的像素上，看主渲染画的是谁。
 * 探针有面、主渲染却是别人，说明那个像素被前面的东西盖住了，记到那个东西头上。
 */
/**
 * 遮挡探针：只为一件物件画它的轮廓，得到"如果画面里只有它，它占多少像素"。
 * 只更新深度，不记归属，所以不用管别人的面在不在旁边。
 * 和主渲染一样跳过背面：从屋里看天花板应该是向上那面，不是人头从下往上看到的那面。
 */
function rasterizeCore({ W, H, a, b, c, coreIdx, facing }) {
  if (!facing) return;
  const minX = Math.max(0, Math.floor(Math.min(a.sx, b.sx, c.sx)));
  const maxX = Math.min(W - 1, Math.ceil(Math.max(a.sx, b.sx, c.sx)));
  const minY = Math.max(0, Math.floor(Math.min(a.sy, b.sy, c.sy)));
  const maxY = Math.min(H - 1, Math.ceil(Math.max(a.sy, b.sy, c.sy)));
  if (minX > maxX || minY > maxY) return;
  const area = (b.sx - a.sx) * (c.sy - a.sy) - (c.sx - a.sx) * (b.sy - a.sy);
  if (Math.abs(area) < 1e-9) return;
  const inv = 1 / area;
  for (let y = minY; y <= maxY; y++) {
    for (let x = minX; x <= maxX; x++) {
      const px = x + 0.5, py = y + 0.5;
      const w0 = ((b.sx - px) * (c.sy - py) - (c.sx - px) * (b.sy - py)) * inv;
      const w1 = ((c.sx - px) * (a.sy - py) - (a.sx - px) * (c.sy - py)) * inv;
      if (w0 < 0 || w1 < 0 || w0 + w1 > 1) continue;
      const w2 = 1 - w0 - w1;
      const z = 1 / (w0 / a.z + w1 / b.z + w2 / c.z);
      const i = y * W + x;
      if (z < coreIdx[i]) coreIdx[i] = z;
    }
  }
}

function rasterizeTriangle({ W, H, a, b, c, col, lab, rgb, zbuf, labBuf, idBuf = null, objIndex = 0, colorFn = null, world = null, shade = 1, sun = null, fillDir = null, ambient = 0.45, intensity = 1.6, vertexNormals = null, nbuf = null, nrmView = null, vnView = null, cam = null, lift = false }) {
  const minX = Math.max(0, Math.floor(Math.min(a.sx, b.sx, c.sx)));
  const maxX = Math.min(W - 1, Math.ceil(Math.max(a.sx, b.sx, c.sx)));
  const minY = Math.max(0, Math.floor(Math.min(a.sy, b.sy, c.sy)));
  const maxY = Math.min(H - 1, Math.ceil(Math.max(a.sy, b.sy, c.sy)));
  if (minX > maxX || minY > maxY) return;
  const area = (b.sx - a.sx) * (c.sy - a.sy) - (c.sx - a.sx) * (b.sy - a.sy);
  if (Math.abs(area) < 1e-9) return;
  const inv = 1 / area;
  for (let y = minY; y <= maxY; y++) {
    for (let x = minX; x <= maxX; x++) {
      const px = x + 0.5, py = y + 0.5;
      const w0 = ((b.sx - px) * (c.sy - py) - (c.sx - px) * (b.sy - py)) * inv;
      const w1 = ((c.sx - px) * (a.sy - py) - (a.sx - px) * (c.sy - py)) * inv;
      const w2 = 1 - w0 - w1;
      if (w0 < 0 || w1 < 0 || w2 < 0) continue;
      const z = 1 / (w0 / a.z + w1 / b.z + w2 / c.z);
      const i = y * W + x;
      if (z >= zbuf[i]) continue;
      zbuf[i] = z;
      if (idBuf) idBuf[i] = objIndex;
      if (nbuf) {
        let nv = nrmView;
        if (vnView) {
          nv = normalize3([
            w0 * vnView[0][0] + w1 * vnView[1][0] + w2 * vnView[2][0],
            w0 * vnView[0][1] + w1 * vnView[1][1] + w2 * vnView[2][1],
            w0 * vnView[0][2] + w1 * vnView[1][2] + w2 * vnView[2][2],
          ]);
        }
        if (nv) {
          nbuf[i * 3] = nv[0]; nbuf[i * 3 + 1] = nv[1]; nbuf[i * 3 + 2] = nv[2];
        }
      }

      if (colorFn) {
        const p = [
          w0 * world[0][0] + w1 * world[1][0] + w2 * world[2][0],
          w0 * world[0][1] + w1 * world[1][1] + w2 * world[2][1],
          w0 * world[0][2] + w1 * world[1][2] + w2 * world[2][2],
        ];
        const hit = colorFn(p);
        let sh = shade;
        if (vertexNormals && sun) {
          const n = normalize3([
            w0 * vertexNormals[0][0] + w1 * vertexNormals[1][0] + w2 * vertexNormals[2][0],
            w0 * vertexNormals[0][1] + w1 * vertexNormals[1][1] + w2 * vertexNormals[2][1],
            w0 * vertexNormals[0][2] + w1 * vertexNormals[1][2] + w2 * vertexNormals[2][2],
          ]);
          sh = shadeOf(n, sun, fillDir || [-sun[0], 0.35, -sun[2]], ambient, intensity);
        }
        if (lift) sh = liftShade(sh, cam, sun);
        labBuf[i] = hit.li;
        rgb[i * 3] = Math.max(0, Math.min(255, Math.round(hit.rgb[0] * sh)));
        rgb[i * 3 + 1] = Math.max(0, Math.min(255, Math.round(hit.rgb[1] * sh)));
        rgb[i * 3 + 2] = Math.max(0, Math.min(255, Math.round(hit.rgb[2] * sh)));
        continue;
      }

      labBuf[i] = lab;
      if (vertexNormals && sun) {
        const vn = normalize3([
          w0 * vertexNormals[0][0] + w1 * vertexNormals[1][0] + w2 * vertexNormals[2][0],
          w0 * vertexNormals[0][1] + w1 * vertexNormals[1][1] + w2 * vertexNormals[2][1],
          w0 * vertexNormals[0][2] + w1 * vertexNormals[1][2] + w2 * vertexNormals[2][2],
        ]);
        let sh = shadeOf(vn, sun, fillDir || [-sun[0], 0.35, -sun[2]], ambient, intensity);
        if (lift) sh = liftShade(sh, cam, sun);
        rgb[i * 3] = Math.max(0, Math.min(255, Math.round(col[0] * sh)));
        rgb[i * 3 + 1] = Math.max(0, Math.min(255, Math.round(col[1] * sh)));
        rgb[i * 3 + 2] = Math.max(0, Math.min(255, Math.round(col[2] * sh)));
        continue;
      }
      if (lift) {
        const sh = liftShade(shade, cam, sun);
        rgb[i * 3] = Math.max(0, Math.min(255, Math.round(col[0] * sh)));
        rgb[i * 3 + 1] = Math.max(0, Math.min(255, Math.round(col[1] * sh)));
        rgb[i * 3 + 2] = Math.max(0, Math.min(255, Math.round(col[2] * sh)));
        continue;
      }
      rgb[i * 3] = col[0]; rgb[i * 3 + 1] = col[1]; rgb[i * 3 + 2] = col[2];
    }
  }
}

/** 由缓冲统计每个标签的覆盖、位置、远近；给了 idbuf 与物件表时，再逐物件统计一份 */
export function statsFromBuffers({ rgb, zbuf, lab, idbuf, labels, objects, W, H, corePixels = null, coreBlocked = null, coreHidden = null, coreFrame = null }) {
  const acc = new Map();
  const objAcc = new Map();
  // 遮挡探针的结果：每个物件自己本该占多少像素，以及被谁挡住了
  const blockedBy = new Map();
  for (let y = 0; y < H; y++) {
    for (let x = 0; x < W; x++) {
      const i = y * W + x;
      const visible = idbuf ? idbuf[i] : 0;
      const li = lab[i];
      if (li < 0) continue;
      let e = acc.get(li);
      if (!e) { e = { pixels: 0, x0: 1e9, y0: 1e9, x1: -1, y1: -1, sx: 0, sy: 0, depths: [] }; acc.set(li, e); }
      const d = zbuf[i];
      e.pixels++;
      if (x < e.x0) e.x0 = x; if (x > e.x1) e.x1 = x;
      if (y < e.y0) e.y0 = y; if (y > e.y1) e.y1 = y;
      e.sx += x; e.sy += y;
      if (e.depths.length < 12000) e.depths.push(d);

      if (visible > 0) {
        let oe = objAcc.get(visible);
        if (!oe) { oe = { pixels: 0, sx: 0, sy: 0, depths: [], x0: 1e9, y0: 1e9, x1: -1, y1: -1 }; objAcc.set(visible, oe); }
        oe.pixels++; oe.sx += x; oe.sy += y;
        if (x < oe.x0) oe.x0 = x; if (x > oe.x1) oe.x1 = x;
        if (y < oe.y0) oe.y0 = y; if (y > oe.y1) oe.y1 = y;
        if (oe.depths.length < 4000) oe.depths.push(d);
      }
    }
  }
  const out = [...acc.entries()].map(([li, e]) => {
    e.depths.sort((p, q) => p - q);
    const q = (p) => e.depths[Math.min(e.depths.length - 1, Math.floor(e.depths.length * p))];
    return {
      name: labels[li],
      pixels: e.pixels,
      coverage: e.pixels / (W * H),
      bbox: [e.x0, e.y0, e.x1, e.y1],
      centerX: e.sx / e.pixels,
      centerY: e.sy / e.pixels,
      meanDepth: e.depths.reduce((s, d) => s + d, 0) / e.depths.length,
      depthMin: q(0.05),
      depthMax: q(0.95),
      depthMedian: q(0.5),
    };
  }).sort((a, b) => b.coverage - a.coverage);

  // 逐物件统计：描述里要按物件说朝向、判断成排成组，标签级统计不够
  // 遮挡：ownPixels 是自己本来该占多少，hidden 是被挡掉的比例，blockedBy 是被谁挡的。
  // 降采样会改变可见像素数，所以比例优先用全分辨率算好的那份
  const ownFor = (oi, vis) => {
    if (!corePixels) return vis;
    return corePixels[oi] || vis;
  };
  const hiddenFor = (oi, vis) => {
    if (coreHidden && coreHidden.has(oi)) return coreHidden.get(oi);
    const own = ownFor(oi, vis);
    return own > 0 ? Math.max(0, 1 - vis / own) : 0;
  };
  let objStats;
  if (idbuf && Array.isArray(objects)) {
    const objBox = new Map();
    for (const [oi, e] of objAcc) objBox.set(oi, e);
    // 每个物件由哪些对象挡住：直接查探针记录下来的"它的像素被谁盖住了"
    const blockersOf = (oi) => {
      const m = coreBlocked ? coreBlocked.get(oi) : null;
      if (!m) return [];
      return [...m.entries()]
        .map(([bid, n]) => ({ name: objects[bid - 1]?.name || objects[bid - 1]?.id || '', label: objects[bid - 1]?.label || '未分类', pixels: n }))
        .filter((b) => b.pixels >= 8)
        .sort((a, b) => b.pixels - a.pixels)
        .slice(0, 2);
    };
    objStats = [...objAcc.entries()].map(([oi, e]) => {
      const src = objects[oi - 1] || {};
      e.depths.sort((p, q) => p - q);
      const median = e.depths[Math.floor(e.depths.length / 2)];
      const rad = (src.facing ?? ((src.rotation?.[1] || 0) * 180) / Math.PI);
      const pos = src.position || [0, 0, 0];
      // 自身本来的轮廓与现在实际占的像素：差值就是被别的物件挡掉的部分
      const own = corePixels ? (corePixels[oi] || e.pixels) : e.pixels;
      return {
        id: src.id,
        name: src.name || src.id,
        label: src.label || '未分类',
        type: src.type,
        role: src.role,
        facing: Math.round(rad * 10) / 10,
        pixels: e.pixels,
        coverage: e.pixels / (W * H),
        centerX: e.sx / e.pixels,
        centerY: e.sy / e.pixels,
        // 世界坐标也带上：判断"几行几列"时，斜着排的一列在画面上会挤成一团，用世界坐标才准
        worldX: pos[0],
        worldY: pos[1],
        worldZ: pos[2],
        depth: median,
        // 遮挡：ownPixels 是自己本来该占多少，hidden 是被挡掉的比例，blockedBy 是被谁挡的
        ownPixels: own,
        ownCoverage: own / (W * H),
        hidden: Math.max(0, Math.min(1, hiddenFor(oi, e.pixels))),
        blockedBy: blockersOf(oi, e),
        // 出镜：被画面上边、下边切掉的比例，画面里没伸出去时是 0
        frameTop: coreFrame?.get(oi)?.top || 0,
        frameBottom: coreFrame?.get(oi)?.bottom || 0,
      };
    }).filter((o) => o.pixels > 0).sort((a, b) => b.coverage - a.coverage);
  }

  return { width: W, height: H, labels: out, ...(objStats ? { objects: objStats } : {}) };
}

export function renderScene({ merged, camera, width = 1280, height = 720, supersample = 2 }) {
  const ss = Math.min(Math.max(supersample || 1, 1), 4);
  const W = width * ss;
  const H = height * ss;
  const buffers = renderBuffers({ merged, camera, width: W, height: H });
  if (ss === 1) return { png: encodePng(buffers.rgb, W, H), stats: statsFromBuffers(buffers) };
  const small = downsample(buffers, width, height, ss);
  // 遮挡比例在全分辨率上算好再带给降采样后的统计，否则可见像素数变了、比例会失真
  const fullHidden = new Map();
  const fullOwn = new Int32Array(buffers.objects.length + 1);
  {
    const probe = statsFromBuffers(buffers);
    for (const o of probe.objects || []) {
      fullHidden.set(buffers.objects.findIndex((x) => x.id === o.id) + 1, o.hidden);
      fullOwn[buffers.objects.findIndex((x) => x.id === o.id) + 1] = o.ownPixels;
    }
  }
  return {
    png: encodePng(small.rgb, width, height),
    stats: statsFromBuffers({
      ...small,
      objects: buffers.objects,
      corePixels: fullOwn,
      coreHidden: fullHidden,
      coreBlocked: buffers.coreBlocked,
      coreFrame: buffers.coreFrame,
    }),
  };
}

/** 超采样降采样：颜色取平均，标签取块内出现最多的那个，减少锯齿 */
function downsample({ rgb, lab, zbuf, idbuf, coreIdx, labels, W, H }, outW, outH, ss) {
  const outRgb = new Uint8Array(outW * outH * 3);
  const outLab = new Int16Array(outW * outH).fill(-1);
  const outZ = new Float32Array(outW * outH);
  const outId = new Int32Array(outW * outH);
  // 遮挡探针也要跟着带下去：一个输出像素里，自己本该占多少、被谁占了多少
  const outCore = coreIdx ? new Int32Array(outW * outH) : null;
  const coreOf = new Map();
  const counts = new Map();
  const idOf = new Map();
  for (let y = 0; y < outH; y++) {
    for (let x = 0; x < outW; x++) {
      let r = 0, g = 0, b = 0, n = 0, bestLab = -1, bestZ = Infinity;
      counts.clear();
      idOf.clear();
      coreOf.clear();
      for (let dy = 0; dy < ss; dy++) {
        for (let dx = 0; dx < ss; dx++) {
          const sx = x * ss + dx;
          const sy = y * ss + dy;
          const si = sy * W + sx;
          r += rgb[si * 3]; g += rgb[si * 3 + 1]; b += rgb[si * 3 + 2];
          n++;
          if (coreIdx && idbuf) {
            const ci = coreIdx[si];
            if (ci > 0) {
              let c = coreOf.get(ci);
              if (!c) { c = new Map(); coreOf.set(ci, c); }
              const vid = idbuf[si];
              c.set(vid, (c.get(vid) || 0) + 1);
            }
          }
          const l = lab[si];
          if (l >= 0) {
            counts.set(l, (counts.get(l) || 0) + 1);
            // 同一块里同一个标签可能来自多个物件，取最近那个物件的 id
            if (!idOf.has(l) || zbuf[si] < idOf.get(l).z) idOf.set(l, { z: zbuf[si], id: idbuf ? idbuf[si] : 0 });
            if (zbuf[si] < bestZ) { bestZ = zbuf[si]; }
          }
        }
      }
      for (const [l, c] of counts) {
        if (bestLab < 0 || c > (counts.get(bestLab) || 0)) bestLab = l;
      }
      const oi = y * outW + x;
      outRgb[oi * 3] = Math.round(r / n);
      outRgb[oi * 3 + 1] = Math.round(g / n);
      outRgb[oi * 3 + 2] = Math.round(b / n);
      outLab[oi] = bestLab;
      outZ[oi] = bestLab >= 0 ? bestZ : Infinity;
      outId[oi] = bestLab >= 0 && idOf.has(bestLab) ? idOf.get(bestLab).id : 0;
      if (outCore) outCore[oi] = pickCore(coreOf);
    }
  }
  return {
    rgb: outRgb, lab: outLab, zbuf: outZ, idbuf: outId,
    ...(outCore ? { coreIdx: outCore } : {}),
    labels, W: outW, H: outH,
  };
}

/** 一个输出像素里出现过的"自身可见者"，取占比最大的那个当它的归属 */
function pickCore(coreOf) {
  let bestId = 0;
  let bestN = -1;
  for (const [cid, m] of coreOf) {
    let total = 0;
    for (const c of m.values()) total += c;
    if (total > bestN) { bestN = total; bestId = cid; }
  }
  return bestId;
}

// ---- 全景与鱼眼 ----

const CUBE_FACES = [
  { dir: [1, 0, 0], up: [0, 1, 0] },
  { dir: [-1, 0, 0], up: [0, 1, 0] },
  { dir: [0, 1, 0], up: [0, 0, -1] },
  { dir: [0, -1, 0], up: [0, 0, 1] },
  { dir: [0, 0, 1], up: [0, 1, 0] },
  { dir: [0, 0, -1], up: [0, 1, 0] },
];

function cubeBasis(eye, face) {
  const f = normalize3(face.dir);
  const right = normalize3(cross(f, face.up));
  const up = normalize3(cross(right, f));
  return { f, right, up };
}

function renderCube(merged, eye, size) {
  return CUBE_FACES.map((face) => {
    const basis = cubeBasis(eye, face);
    // 立方体每个面必须正好 90 度，否则拼全景/鱼眼时超出视野的部分会被当成空白
    const buf = renderBuffers({ merged, camera: { position: eye, fov: 90 }, width: size, height: size, basis });
    return { ...buf, basis };
  });
}

/** 按方向从立方体面采样（双线性），返回 {rgb:[r,g,b], label, depth} */
function sampleCube(faces, size, dir) {
  let best = 0, bestDot = -Infinity;
  for (let i = 0; i < 6; i++) {
    const d = dot(dir, faces[i].basis.f);
    if (d > bestDot) { bestDot = d; best = i; }
  }
  const f = faces[best];
  const { basis } = f;
  const x = dot(dir, basis.right);
  const y = dot(dir, basis.up);
  const z = dot(dir, basis.f);
  const ndcX = x / z;
  const ndcY = y / z;
  const fx = (ndcX * 0.5 + 0.5) * size - 0.5;
  const fy = (0.5 - ndcY * 0.5) * size - 0.5;
  const x0 = Math.max(0, Math.min(size - 2, Math.floor(fx)));
  const y0 = Math.max(0, Math.min(size - 2, Math.floor(fy)));
  const tx = Math.max(0, Math.min(1, fx - x0));
  const ty = Math.max(0, Math.min(1, fy - y0));
  const at = (px, py) => py * size + px;
  const i00 = at(x0, y0), i10 = at(x0 + 1, y0), i01 = at(x0, y0 + 1), i11 = at(x0 + 1, y0 + 1);
  const mix = (a, b) => a * (1 - tx) + b * tx;
  const rgb = [0, 1, 2].map((c) => Math.round(
    mix(mix(f.rgb[i00 * 3 + c], f.rgb[i10 * 3 + c]), mix(f.rgb[i01 * 3 + c], f.rgb[i11 * 3 + c])) * 1,
  ));
  // 标签用最近邻，避免跨物体混标签
  const nx = Math.max(0, Math.min(size - 1, Math.round(fx)));
  const ny = Math.max(0, Math.min(size - 1, Math.round(fy)));
  const ni = at(nx, ny);
  const depths = [i00, i10, i01, i11].map((i) => f.zbuf[i]).filter((d) => Number.isFinite(d));
  // 天空四个角都没有几何时给 Infinity，深度图才会把天空按最远压黑
  const depth = depths.length ? depths.reduce((s, d) => s + d, 0) / depths.length : Infinity;
  let normal = null;
  if (f.nbuf) {
    // 法线按最近邻取，避免把两个面的朝向混成一个不存在的方向
    const j = ni * 3;
    if (Number.isFinite(f.nbuf[j])) normal = [f.nbuf[j], f.nbuf[j + 1], f.nbuf[j + 2]];
  }
  return { rgb, label: f.lab[ni], depth: depths.reduce((s, d) => s + d, 0) / depths.length, normal };
}

/**
 * 360 全景的像素缓冲：和透视出图给一样的四件（颜色、深度、标签、法线），
 * 控制图才能用同一套算法做。
 */
export function renderPanoBuffers({ merged, eye, width = 4096, height = 2048, cubeSize = 1024, yaw = 0 }) {
  const faces = renderCube(merged, eye, cubeSize);
  const W = width, H = height;
  const rgb = new Uint8Array(W * H * 3);
  const zbuf = new Float32Array(W * H);
  const lab = new Int16Array(W * H);
  const nbuf = new Float32Array(W * H * 3).fill(NaN);
  for (let y = 0; y < H; y++) {
    const lat = Math.PI / 2 - ((y + 0.5) / H) * Math.PI;
    const cl = Math.cos(lat), sl = Math.sin(lat);
    for (let x = 0; x < W; x++) {
      const lon = (((x + 0.5) / W) - 0.5) * 2 * Math.PI + yaw;
      const dir = [-cl * Math.sin(lon), sl, cl * Math.cos(lon)];
      const s = sampleCube(faces, cubeSize, dir);
      const i = y * W + x;
      rgb[i * 3] = s.rgb[0]; rgb[i * 3 + 1] = s.rgb[1]; rgb[i * 3 + 2] = s.rgb[2];
      lab[i] = s.label;
      zbuf[i] = s.depth;
      if (s.normal) {
        nbuf[i * 3] = s.normal[0]; nbuf[i * 3 + 1] = s.normal[1]; nbuf[i * 3 + 2] = s.normal[2];
      }
    }
  }
  return { rgb, zbuf, lab, nbuf, labels: faces[0].labels, W, H };
}

/**
 * 360 全景（等距柱状）：横向 360 度、纵向 180 度摊平。
 * 用六个 90 度面拼，再逐像素按方向重采样。
 * 方向约定：u=0.5 朝 +Z；向右（u 增大）对应观察者的右手边，即 -X，否则会左右镜像。
 */
export function renderPano({ merged, eye, width = 4096, height = 2048, cubeSize = 1024, yaw = 0 }) {
  const buffers = renderPanoBuffers({ merged, eye, width, height, cubeSize, yaw });
  return {
    png: encodePng(buffers.rgb, width, height),
    stats: statsFromBuffers({ ...buffers, W: width, H: height }),
  };
}

/**
 * 鱼眼：等距投影（常见于广角/鱼眼预演），默认 180 度视角。
 */
export function renderFisheye({ merged, camera, width = 1280, height = 1280, cubeSize = 1024, fovDeg = 180 }) {
  const eye = camera.position || [0, 1.6, 0];
  const faces = renderCube(merged, eye, cubeSize);
  const forward = normalize3(sub(camera.target || [0, 1, 0], eye));
  let right = cross(forward, [0, 1, 0]);
  if (Math.hypot(...right) < 1e-6) right = [1, 0, 0];
  right = normalize3(right);
  const up = normalize3(cross(right, forward));

  const W = width, H = height;
  const cx = W / 2, cy = H / 2;
  const radius = Math.min(W, H) / 2;
  const rgb = new Uint8Array(W * H * 3);
  const zbuf = new Float32Array(W * H).fill(1000);
  const lab = new Int16Array(W * H).fill(-1);
  const halfAngle = (fovDeg * Math.PI) / 360;

  for (let y = 0; y < H; y++) {
    for (let x = 0; x < W; x++) {
      const dx = (x + 0.5 - cx) / radius;
      const dy = (cy - (y + 0.5)) / radius;
      const r = Math.hypot(dx, dy);
      const i = y * W + x;
      if (r > 1) { rgb[i * 3] = SKY[0]; rgb[i * 3 + 1] = SKY[1]; rgb[i * 3 + 2] = SKY[2]; continue; }
      const theta = r * halfAngle;
      const phi = Math.atan2(dy, dx);
      const cosT = Math.cos(theta), sinT = Math.sin(theta);
      const dir = normalize3([
        forward[0] * cosT + (right[0] * Math.cos(phi) + up[0] * Math.sin(phi)) * sinT,
        forward[1] * cosT + (right[1] * Math.cos(phi) + up[1] * Math.sin(phi)) * sinT,
        forward[2] * cosT + (right[2] * Math.cos(phi) + up[2] * Math.sin(phi)) * sinT,
      ]);
      const s = sampleCube(faces, cubeSize, dir);
      rgb[i * 3] = s.rgb[0]; rgb[i * 3 + 1] = s.rgb[1]; rgb[i * 3 + 2] = s.rgb[2];
      lab[i] = s.label;
      zbuf[i] = s.depth;
    }
  }
  return {
    png: encodePng(rgb, W, H),
    stats: statsFromBuffers({ rgb, zbuf, lab, labels: faces[0].labels, W, H }),
  };
}

// ---- 最小 PNG 编码（8 位 RGB，无交错） ----
const CRC_TABLE = (() => {
  const t = new Uint32Array(256);
  for (let n = 0; n < 256; n++) {
    let c = n;
    for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1;
    t[n] = c >>> 0;
  }
  return t;
})();
function crc32(buf) {
  let c = 0xffffffff;
  for (let i = 0; i < buf.length; i++) c = CRC_TABLE[(c ^ buf[i]) & 0xff] ^ (c >>> 8);
  return (c ^ 0xffffffff) >>> 0;
}
function chunk(type, data) {
  const len = Buffer.alloc(4);
  len.writeUInt32BE(data.length, 0);
  const typeBuf = Buffer.from(type, 'ascii');
  const crcBuf = Buffer.alloc(4);
  crcBuf.writeUInt32BE(crc32(Buffer.concat([typeBuf, data])), 0);
  return Buffer.concat([len, typeBuf, data, crcBuf]);
}
export function encodePng(rgb, W, H) {
  const raw = Buffer.alloc((W * 3 + 1) * H);
  for (let y = 0; y < H; y++) {
    raw[y * (W * 3 + 1)] = 0;
    const src = y * W * 3;
    raw.set(rgb.subarray ? rgb.subarray(src, src + W * 3) : rgb.slice(src, src + W * 3), y * (W * 3 + 1) + 1);
  }
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(W, 0);
  ihdr.writeUInt32BE(H, 4);
  ihdr[8] = 8; ihdr[9] = 2; ihdr[10] = 0; ihdr[11] = 0; ihdr[12] = 0;
  return Buffer.concat([
    Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]),
    chunk('IHDR', ihdr),
    chunk('IDAT', zlib.deflateSync(raw, { level: 6 })),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}
