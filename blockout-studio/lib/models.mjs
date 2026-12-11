// 模型库：导入的 SKP 白模单独存成文件，场景里只留引用（modelId）。
// 这样场景 JSON 始终很小，下载/上传/手动改都不会搬动几万个三角面。
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const DIR = path.join(ROOT, 'data', 'models');
const SHOTS = path.join(DIR, 'shots');
const INDEX = path.join(DIR, 'index.json');
const cache = new Map();

function ensureDir() {
  fs.mkdirSync(DIR, { recursive: true });
}

function ensureShots() {
  fs.mkdirSync(SHOTS, { recursive: true });
}

export function listModels() {
  try {
    const raw = JSON.parse(fs.readFileSync(INDEX, 'utf8'));
    const list = Array.isArray(raw.models) ? raw.models : [];
    // 早期条目没有摘要，按包围盒现算一份，不用改文件
    return list.map((m) => ({
      ...m,
      autoSummary: m.autoSummary || autoSummaryOf({ bbox: m.bbox, triangles: m.triangles }),
    }));
  } catch {
    return [];
  }
}

function writeIndex(models) {
  ensureDir();
  const tmp = `${INDEX}.tmp-${process.pid}-${Date.now()}`;
  fs.writeFileSync(tmp, `${JSON.stringify({ models }, null, 2)}\n`, 'utf8');
  fs.renameSync(tmp, INDEX);
}

export function modelPath(id) {
  return path.join(DIR, `${id}.json`);
}

export function loadModel(id) {
  if (!id) return null;
  if (cache.has(id)) return cache.get(id);
  try {
    const doc = JSON.parse(fs.readFileSync(modelPath(id), 'utf8'));
    cache.set(id, doc);
    return doc;
  } catch {
    return null;
  }
}

function bboxOf(positions) {
  let minX = Infinity, minY = Infinity, minZ = Infinity;
  let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
  for (let i = 0; i + 2 < positions.length; i += 3) {
    const x = positions[i], y = positions[i + 1], z = positions[i + 2];
    if (x < minX) minX = x;
    if (y < minY) minY = y;
    if (z < minZ) minZ = z;
    if (x > maxX) maxX = x;
    if (y > maxY) maxY = y;
    if (z > maxZ) maxZ = z;
  }
  const round = (v) => Math.round(v * 1000) / 1000;
  return {
    size: [round(maxX - minX), round(maxY - minY), round(maxZ - minZ)],
    min: [round(minX), round(minY), round(minZ)],
    max: [round(maxX), round(maxY), round(maxZ)],
  };
}

/** 存一个模型；positions 是扁平三角面坐标（每 9 个数一个三角形） */
export function saveModel({ id, name, label = '模型', type = '', facing = 0, description = '', positions, source = null }) {
  if (!id) throw new Error('模型 id 不能为空');
  if (!Array.isArray(positions) || positions.length < 9 || positions.length % 9 !== 0) {
    throw new Error('positions 必须是 9 的倍数（每 9 个数一个三角形）');
  }
  ensureDir();
  const box = bboxOf(positions);
  const doc = {
    id,
    name: name || id,
    label,
    type,
    facing,
    description,
    triangles: positions.length / 9,
    bbox: box,
    autoSummary: autoSummaryOf({ bbox: box, triangles: positions.length / 9 }),
    source,
    importedAt: new Date().toISOString(),
    positions,
  };
  const file = modelPath(id);
  const tmp = `${file}.tmp-${process.pid}-${Date.now()}`;
  fs.writeFileSync(tmp, `${JSON.stringify(doc)}\n`, 'utf8');
  fs.renameSync(tmp, file);
  cache.set(id, doc);

  const models = listModels().filter((m) => m.id !== id);
  models.push(indexEntry(doc));
  models.sort((a, b) => String(a.id).localeCompare(String(b.id)));
  writeIndex(models);
  return doc;
}

/**
 * 把相机退到正好装下包围盒八个角的位置：先按单位距离投影，看超出画面多少倍，再按比例退。
 * 比用外接球估算更贴合长条形模型。
 */
function fitDistance({ center, corners, dir, fovDeg, aspect, margin = 1.25 }) {
  const focal = 1 / Math.tan((fovDeg * Math.PI) / 360);
  // 以 -dir 为视线方向建一组基
  const f = [-dir[0], -dir[1], -dir[2]];
  const upHint = [0, 1, 0];
  let right = cross(f, upHint);
  if (Math.hypot(...right) < 1e-6) right = [1, 0, 0];
  right = normalize(right);
  const up = normalize(cross(right, f));
  let dist = 1;
  for (let iter = 0; iter < 6; iter++) {
    const eye = [center[0] + dir[0] * dist, center[1] + dir[1] * dist, center[2] + dir[2] * dist];
    let extent = 0;
    for (const p of corners) {
      const v = [p[0] - eye[0], p[1] - eye[1], p[2] - eye[2]];
      const z = v[0] * f[0] + v[1] * f[1] + v[2] * f[2];
      if (z <= 0.01) { extent = Math.max(extent, 2); continue; }
      const x = (v[0] * right[0] + v[1] * right[1] + v[2] * right[2]) * focal / (z * aspect);
      const y = (v[0] * up[0] + v[1] * up[1] + v[2] * up[2]) * focal / z;
      extent = Math.max(extent, Math.abs(x), Math.abs(y));
    }
    if (!Number.isFinite(extent) || extent <= 0) break;
    dist *= extent * margin;
  }
  return Math.max(dist, 0.5);
}

function normalize(v) {
  const l = Math.hypot(...v) || 1;
  return [v[0] / l, v[1] / l, v[2] / l];
}

function cross(a, b) {
  return [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ];
}

/** 索引里只放元数据，不放几何 */
function indexEntry(doc) {
  return {
    id: doc.id,
    name: doc.name,
    label: doc.label,
    type: doc.type || '',
    facing: doc.facing ?? 0,
    description: doc.description || '',
    autoSummary: doc.autoSummary || '',
    triangles: doc.triangles,
    bbox: doc.bbox,
    source: doc.source,
    importedAt: doc.importedAt,
    snapshot: doc.snapshot || null,
    snapshotAt: doc.snapshotAt || null,
  };
}

/** 尺寸与面数的一句话摘要，给大模型写描述时打底 */
export function autoSummaryOf({ bbox, triangles }) {
  const size = bbox?.size || [0, 0, 0];
  const dim = (v) => Number(v).toFixed(1);
  return `${dim(size[0])}×${dim(size[1])}×${dim(size[2])} 米（长×高×宽），${triangles} 个三角面`;
}

/** 快照图片放哪：data/models/shots/<id>.png */
export function snapshotPath(id) {
  return path.join(SHOTS, `${id}.png`);
}

/**
 * 给模型拍一张快照：白模、四分之三视角、底面贴地、自动取景。
 * 大模型靠这张图写用途描述，人也能一眼认出是哪个模型。
 */
export async function snapshotModel(id, { width = 640, height = 480 } = {}) {
  const doc = loadModel(id);
  if (!doc) throw new Error(`模型库里没有 ${id}`);
  const { renderScene } = await import('./raster.mjs');

  const size = doc.bbox?.size || [1, 1, 1];
  const min = doc.bbox?.min || [0, 0, 0];
  const max = doc.bbox?.max || [1, 1, 1];
  const maxDim = Math.max(size[0], size[1], size[2], 0.5);
  const center = [0, size[1] / 2, 0];
  // 从 (0.6, 0.5, 0.8) 这个四分之三角度看，距离按包围盒八个角实际投影出来算
  const dir = normalize([0.6, 0.5, 0.8]);
  const corners = [];
  for (const x of [min[0], max[0]]) {
    for (const y of [min[1], max[1]]) {
      for (const z of [min[2], max[2]]) corners.push([x, y, z]);
    }
  }
  const dist = fitDistance({ center, corners, dir, fovDeg: 55, aspect: width / height, margin: 1.25 });
  const eye = [center[0] + dir[0] * dist, center[1] + dir[1] * dist, center[2] + dir[2] * dist];

  const merged = {
    id: `model-${id}`,
    // 主光从相机这一侧打过来，快照才看得清正面
    lighting: { sunDirection: [7, 11, 9], sunIntensity: 1.55, ambient: 0.55 },
    objects: [
      // 地面：让模型有落地感，也给一点明暗对比
      {
        id: 'ground', label: '地面', shape: 'terrain', position: [0, 0, 0],
        size: [Math.max(maxDim * 4, 8), 1, Math.max(maxDim * 4, 8)],
        resolution: 8, color: '#a7ac9c', heights: new Array(81).fill(0),
      },
      { id: 'model', label: doc.label || '模型', shape: 'mesh', position: [0, 0, 0], rotation: [0, 0, 0], color: '#dcdcd6', positions: doc.positions },
    ],
    cameras: [],
  };
  const { png } = renderScene({
    merged,
    camera: { id: 'snap', position: eye, target: center, fov: 55 },
    width,
    height,
    supersample: 2,
  });

  ensureShots();
  const file = snapshotPath(id);
  fs.writeFileSync(file, png);
  const saved = updateModel(id, {
    snapshot: `shots/${id}.png`,
    snapshotAt: new Date().toISOString(),
  });
  return { id, path: file, bytes: png.length, size: [width, height], model: saved };
}

/**
 * 改模型的元信息（名字、分类、描述、快照）。几何不动。
 * 大模型看完快照后用这个写描述。
 */
export function updateModel(id, fields = {}) {
  const doc = loadModel(id);
  if (!doc) throw new Error(`模型库里没有 ${id}`);
  const next = { ...doc };
  for (const key of ['name', 'label', 'type', 'facing', 'description', 'snapshot', 'snapshotAt']) {
    if (fields[key] !== undefined) next[key] = fields[key];
  }
  if (fields.triangles !== undefined) next.triangles = fields.triangles;
  const file = modelPath(id);
  const tmp = `${file}.tmp-${process.pid}-${Date.now()}`;
  fs.writeFileSync(tmp, `${JSON.stringify(next)}\n`, 'utf8');
  fs.renameSync(tmp, file);
  cache.set(id, next);
  const models = listModels().filter((m) => m.id !== id);
  models.push(indexEntry(next));
  models.sort((a, b) => String(a.id).localeCompare(String(b.id)));
  writeIndex(models);
  return next;
}

export function removeModel(id) {
  const models = listModels().filter((m) => m.id !== id);
  writeIndex(models);
  cache.delete(id);
  try {
    fs.rmSync(modelPath(id), { force: true });
  } catch { /* ignore */ }
  try {
    fs.rmSync(snapshotPath(id), { force: true });
  } catch { /* 没有快照就不用删 */ }
}

/** 给渲染用：把场景里引用模型的物件补上几何 */
export function resolveMeshObjects(objects) {
  return (objects || []).map((o) => {
    if (o.shape !== 'mesh' || Array.isArray(o.positions)) return o;
    const doc = loadModel(o.modelId);
    if (!doc) return o;
    return { ...o, positions: doc.positions };
  });
}

/** 场景里引用到的模型清单（不读几何） */
export function modelRefs(objects) {
  const refs = new Map();
  for (const o of objects || []) {
    if (o.shape !== 'mesh') continue;
    const id = o.modelId;
    if (!id) continue;
    if (!refs.has(id)) {
      const doc = loadModel(id);
      refs.set(id, {
        modelId: id,
        name: doc?.name || o.name || id,
        label: doc?.label || o.label || '模型',
        description: doc?.description || '',
        triangles: doc?.triangles ?? null,
        bbox: doc?.bbox ?? null,
        snapshot: doc?.snapshot ? snapshotPath(id) : null,
        usedBy: [],
      });
    }
    refs.get(id).usedBy.push(o.id);
  }
  return [...refs.values()];
}
