// 场景数据：默认场景、读写、补丁合并。
import fs from 'node:fs/promises';
import path from 'node:path';

export const DATA_DIR = path.resolve(process.cwd(), 'data');
const SCENE_DIR = path.join(DATA_DIR, 'scenes');
const LAYOUT_DIR = path.join(DATA_DIR, 'layouts');
const SHOT_DIR = path.join(DATA_DIR, 'shots');
const HISTORY_DIR = path.join(DATA_DIR, 'history');
const HISTORY_LIMIT = 20;

export async function ensureDirs() {
  for (const d of [SCENE_DIR, LAYOUT_DIR, SHOT_DIR, HISTORY_DIR]) await fs.mkdir(d, { recursive: true });
}

const ID_RE = /^[a-zA-Z0-9_-]{1,64}$/;
export function assertId(id) {
  if (!ID_RE.test(String(id || ''))) throw new Error(`非法 id：${id}`);
  return String(id);
}

function fileOf(kind, id) {
  const dir = kind === 'scene' ? SCENE_DIR : LAYOUT_DIR;
  return path.join(dir, `${assertId(id)}.json`);
}

export async function readDoc(kind, id) {
  try {
    const raw = await fs.readFile(fileOf(kind, id), 'utf8');
    if (!raw.trim()) throw new Error(`文件为空：${fileOf(kind, id)}`);
    return JSON.parse(raw);
  } catch (err) {
    if (err.code === 'ENOENT') return null;
    throw err;
  }
}

/** 按文档里写的 id 取文档：文件名不一定等于 id，直接读不到就扫目录逐个比对。 */
export async function findDoc(kind, id) {
  const direct = await readDoc(kind, id);
  if (direct) return direct;
  const dir = kind === 'scene' ? SCENE_DIR : LAYOUT_DIR;
  let names;
  try {
    names = (await fs.readdir(dir)).filter((f) => f.endsWith('.json'));
  } catch {
    return null;
  }
  for (const name of names) {
    try {
      const doc = JSON.parse(await fs.readFile(path.join(dir, name), 'utf8'));
      if (doc && doc.id === id) return doc;
    } catch { /* 跳过坏文件与临时文件 */ }
  }
  return null;
}

export async function writeDoc(kind, id, doc) {
  await ensureDirs();
  const target = fileOf(kind, id);
  // 写前留一份快照，供撤销使用；保留最近若干份
  try {
    const prev = await fs.readFile(target, 'utf8');
    if (prev.trim()) {
      if (kind === 'scene') {
        const audit = JSON.parse(prev).whiteModelAudit;
        if (audit?.roundId) doc = {...doc, whiteModelAudit: audit};
      }
      await pushSnapshot(kind, id, prev);
    }
  } catch { /* 首次写入没有旧内容 */ }
  const tmp = `${target}.tmp-${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
  await fs.writeFile(tmp, JSON.stringify(doc, null, 2), 'utf8');
  await fs.rename(tmp, target);
  return doc;
}

function historyDir(kind, id) {
  return path.join(HISTORY_DIR, kind, assertId(id));
}

async function pushSnapshot(kind, id, raw) {
  const dir = historyDir(kind, id);
  await fs.mkdir(dir, { recursive: true });
  const name = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}.json`;
  await fs.writeFile(path.join(dir, name), raw, 'utf8');
  const files = (await fs.readdir(dir)).filter((f) => f.endsWith('.json')).sort();
  for (const old of files.slice(0, Math.max(0, files.length - HISTORY_LIMIT))) {
    await fs.rm(path.join(dir, old), { force: true });
  }
}

export async function listHistory(kind, id) {
  await ensureDirs();
  try {
    const files = (await fs.readdir(historyDir(kind, id))).filter((f) => f.endsWith('.json')).sort();
    return files.map((f) => ({ file: f, at: Number(f.split('-')[0]) || 0 }));
  } catch {
    return [];
  }
}

/** 撤销上一次写入：把最近一份快照恢复成当前内容 */
export async function undoDoc(kind, id) {
  const dir = historyDir(kind, id);
  let files;
  try {
    files = (await fs.readdir(dir)).filter((f) => f.endsWith('.json')).sort();
  } catch {
    return { ok: false, reason: '没有可撤销的记录' };
  }
  if (!files.length) return { ok: false, reason: '没有可撤销的记录' };
  const last = files[files.length - 1];
  const raw = await fs.readFile(path.join(dir, last), 'utf8');
  const doc = JSON.parse(raw);
  const target = fileOf(kind, id);
  const audit = kind === 'scene' ? (await readDoc(kind, id))?.whiteModelAudit : null;
  if (audit?.roundId) doc.whiteModelAudit = audit;
  const tmp = `${target}.tmp-${process.pid}-${Date.now()}`;
  await fs.writeFile(tmp, audit?.roundId ? JSON.stringify(doc, null, 2) : raw, 'utf8');
  await fs.rename(tmp, target);
  await fs.rm(path.join(dir, last), { force: true });
  return { ok: true, doc, remaining: files.length - 1 };
}

export async function listDocs(kind) {
  await ensureDirs();
  const dir = kind === 'scene' ? SCENE_DIR : LAYOUT_DIR;
  const names = (await fs.readdir(dir)).filter((f) => f.endsWith('.json'));
  const out = [];
  for (const n of names) {
    const id = n.replace(/\.json$/, '');
    try {
      assertId(id);
    } catch {
      continue; // 跳过备份、临时文件等非法名字，不影响列表
    }
    const doc = await readDoc(kind, id);
    if (doc) out.push({ id: doc.id, name: doc.name || doc.id, sceneId: doc.sceneId || null });
  }
  return out;
}

export function shotsDir() {
  return SHOT_DIR;
}

// ---- 补丁 ----

let counter = 0;
export function newId(prefix) {
  counter += 1;
  return `${prefix}-${Date.now().toString(36)}${counter}`;
}

function applyObjectPatch(objects, op) {
  switch (op.op) {
    case 'add_object': {
      const obj = { ...op.object };
      obj.id = obj.id || newId('obj');
      obj.name = obj.name || obj.id;
      obj.label = obj.label || '未分类';
      obj.shape = obj.shape || 'box';
      obj.position = obj.position || [0, 0, 0];
      obj.size = obj.size || [1, 1, 1];
      obj.rotation = obj.rotation || [0, 0, 0];
      if (obj.shape === 'patch') {
        obj.type = obj.type || 'ellipse';
        obj.center = obj.center || [0.5, 0.5];
        obj.radii = obj.radii || [0.1, 0.1];
        obj.color = obj.color || '#7fb6d9';
      }
      objects.push(obj);
      return { added: obj.id };
    }
    case 'update_object': {
      const target = objects.find((o) => o.id === op.id);
      if (!target) throw new Error(`找不到物件 ${op.id}`);
      Object.assign(target, op.patch || {}, { id: target.id });
      return { updated: target.id };
    }
    case 'remove_object': {
      const i = objects.findIndex((o) => o.id === op.id);
      if (i < 0) throw new Error(`找不到物件 ${op.id}`);
      objects.splice(i, 1);
      return { removed: op.id };
    }
    default:
      throw new Error(`未知物件操作 ${op.op}`);
  }
}

function applyCameraPatch(cameras, op) {
  switch (op.op) {
    case 'add_camera': {
      const cam = { ...op.camera };
      cam.id = cam.id || newId('cam');
      cam.name = cam.name || cam.id;
      cam.fov = cam.fov ?? 55;
      cam.width = cam.width ?? 1280;
      cam.height = cam.height ?? 720;
      cameras.push(cam);
      return { added: cam.id };
    }
    case 'update_camera': {
      const target = cameras.find((c) => c.id === op.id);
      if (!target) throw new Error(`找不到机位 ${op.id}`);
      Object.assign(target, op.patch || {}, { id: target.id });
      return { updated: target.id };
    }
    case 'remove_camera': {
      const i = cameras.findIndex((c) => c.id === op.id);
      if (i < 0) throw new Error(`找不到机位 ${op.id}`);
      cameras.splice(i, 1);
      return { removed: op.id };
    }
    default:
      throw new Error(`未知机位操作 ${op.op}`);
  }
}

/**
 * 对场景或摆位文档执行一组操作。
 * ops: [{op:'add_object'|'update_object'|'remove_object'|'add_camera'|'update_camera'|'remove_camera', ...}]
 */
export async function applyOps(kind, id, ops, { createIfMissing = false } = {}) {
  let doc = await readDoc(kind, id);
  if (!doc) {
    if (!createIfMissing) throw new Error(`找不到${kind === 'scene' ? '场景' : '摆位'} ${id}`);
    doc = kind === 'scene' ? { id, name: id, unit: 'meter', objects: [], cameras: [] } : { id, sceneId: null, name: id, objects: [], cameras: [] };
  }
  doc.objects = doc.objects || [];
  doc.cameras = doc.cameras || [];
  const results = [];
  for (const op of ops) {
    if (op.op.endsWith('_object')) results.push(applyObjectPatch(doc.objects, op));
    else if (op.op.endsWith('_camera')) results.push(applyCameraPatch(doc.cameras, op));
    else throw new Error(`未知操作 ${op.op}`);
  }
  await writeDoc(kind, id, doc);
  return { doc, results };
}

/**
 * 合并基础场景与摆位方案：摆位里的物件按 id 覆盖或追加，机位取合并后的列表。
 */
export function mergeSceneLayout(scene, layout) {
  const objects = [...(scene?.objects || [])];
  for (const o of layout?.objects || []) {
    const i = objects.findIndex((x) => x.id === o.id);
    if (i >= 0) objects[i] = { ...objects[i], ...o };
    else objects.push(o);
  }
  const cameras = [...(layout?.cameras || [])];
  if (!cameras.length) cameras.push(...(scene?.cameras || []));
  return {
    id: scene?.id || layout?.sceneId,
    name: layout?.name || scene?.name || scene?.id || '未命名',
    unit: scene?.unit || 'meter',
    lighting: scene?.lighting,
    palette: scene?.palette || layout?.palette,
    objects,
    cameras,
  };
}
