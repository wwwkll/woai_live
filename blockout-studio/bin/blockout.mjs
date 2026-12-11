#!/usr/bin/env node
// 源码编辑小工具包：直接对场景 JSON 文件做地形、染色区、物件、机位的修改，
// 不需要跑服务，也不需要 MCP。适合在本地改源码的 Agent 和手工调参用。
//
// 用法示例：
//   node bin/blockout.mjs terrain info  --file data/scenes/outdoor.json
//   node bin/blockout.mjs terrain raise --file data/scenes/outdoor.json --center 0.5,0.2 --radius 0.25 --strength 2
//   node bin/blockout.mjs terrain probe --file data/scenes/outdoor.json --points 0.5,0.2;0.3,0.5
//   node bin/blockout.mjs patch add     --file data/scenes/outdoor.json --label 湖 --color "#7fb6d9" --center 0.3,0.5 --radii 0.15,0.1
//   node bin/blockout.mjs object add    --file data/scenes/outdoor.json --json '{"label":"树","shape":"box","position":[2,0,3],"size":[1,4,1],"color":"#6f8a5b"}'
//   node bin/blockout.mjs camera add    --file data/scenes/classroom.json --json '{"name":"新机位","position":[0,1.6,3],"target":[0,1.2,-3],"fov":55}'
//   node bin/blockout.mjs color set     --file data/scenes/outdoor.json --id patch-lake --color "#4aa3d8"
//   node bin/blockout.mjs validate      --file data/scenes/outdoor.json
import fs from 'node:fs/promises';
import path from 'node:path';
import { editTerrain, ensureHeights, heightAt, setRegion, removeRegion, terrainBounds } from '../lib/terrain.mjs';
import { extrudeProfile, wallWithOpenings, cylinderSolid, meshObject, arrayCopies, boundsOfPositions, smoothProfile, loftProfiles, revolveProfile, panelSolid, hollowPrism, curvedRoof } from '../lib/shapes.mjs';

function parseArgs(argv) {
  const args = { _: [] };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith('--')) {
      const key = a.slice(2);
      const next = argv[i + 1];
      if (next === undefined || next.startsWith('--')) args[key] = true;
      else { args[key] = next; i++; }
    } else args._.push(a);
  }
  return args;
}

function nums(str, n, name) {
  const parts = String(str).split(',').map(Number);
  if (parts.length !== n || parts.some((v) => !Number.isFinite(v))) {
    throw new Error(`${name} 需要 ${n} 个用逗号分开的数字，收到：${str}`);
  }
  return parts;
}

async function load(file) {
  if (!file || file === true) throw new Error('缺少 --file 参数（场景 JSON 路径）');
  const full = path.resolve(process.cwd(), file);
  const text = await fs.readFile(full, 'utf8');
  return { full, doc: JSON.parse(text) };
}

// 摆位文件只放人物与家具，墙、窗、天花板在它引用的场景文件里。
// 出图前按 sceneId 把场景并进来，和网页、MCP 用同一套合并口径。
async function mergeForRender(doc) {
  const { resolveMeshObjects } = await import('../lib/models.mjs');
  let base = doc;
  if (doc.sceneId) {
    const { findDoc, mergeSceneLayout } = await import('../lib/store.mjs');
    const scene = await findDoc('scene', doc.sceneId);
    if (scene) base = mergeSceneLayout(scene, doc);
  }
  base.id = doc.id || base.id;
  return { ...base, objects: resolveMeshObjects(base.objects) };
}

// 改文件前留一份快照，改错了能退回来。和网页的撤销是同一套思路。
const HISTORY_LIMIT = 20;

function historyDirFor(full) {
  const rel = path.relative(process.cwd(), full).replace(/[\\/]+/g, '_').replace(/\.json$/i, '');
  return path.join('data', 'history', 'cli', rel);
}

async function snapshotFile(full) {
  try {
    const text = await fs.readFile(full, 'utf8');
    const dir = path.resolve(process.cwd(), historyDirFor(full));
    await fs.mkdir(dir, { recursive: true });
    const stamp = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    await fs.writeFile(path.join(dir, `${stamp}.json`), text, 'utf8');
    const files = (await fs.readdir(dir)).filter((f) => f.endsWith('.json')).sort();
    for (const old of files.slice(0, Math.max(0, files.length - HISTORY_LIMIT))) {
      await fs.rm(path.join(dir, old), { force: true });
    }
  } catch { /* 文件还不存在（新建）时没有可留的快照 */ }
}

async function save(full, doc, { snapshot = true } = {}) {
  if (snapshot) await snapshotFile(full);
  await fs.writeFile(full, `${JSON.stringify(doc, null, 2)}\n`, 'utf8');
  return full;
}

function findTerrain(doc, id) {
  const list = (doc.objects || []).filter((o) => o.shape === 'terrain');
  if (!list.length) throw new Error('这个文件里没有地形（shape=terrain）');
  if (!id || id === true) return list[0];
  const found = list.find((o) => o.id === id);
  if (!found) throw new Error(`找不到地形 ${id}，可用：${list.map((o) => o.id).join(', ')}`);
  return found;
}

function findObject(doc, id) {  const o = (doc.objects || []).find((x) => x.id === id);
  if (!o) throw new Error(`找不到物件 ${id}`);
  return o;
}

// ---- 造形辅助 ----

function numArg(v, fallback) {
  if (v === undefined || v === true) return fallback;
  const n = Number(v);
  if (!Number.isFinite(n)) throw new Error(`参数不是数字：${v}`);
  return n;
}

/** "x,z;x,z" 或 "x,y,z" → [[..],[..]] */
function parsePoints(str, dim, name) {
  if (!str || str === true) throw new Error(`缺少 --${name}，格式 "x,y;x,y"`);
  return String(str).split(';').filter((s) => s.trim()).map((p) => nums(p, dim, name));
}

/** "u,v,宽,高;类型,u,v,宽,高" → 洞口列表。类型可写 rect / arch / circle / pointed */
function parseOpenings(str) {
  if (!str || str === true) return [];
  const kinds = new Set(['rect', 'arch', 'circle', 'pointed']);
  return String(str).split(';').filter((s) => s.trim()).map((item, i) => {
    const parts = item.split(',').map((s) => s.trim());
    let shape = 'rect';
    if (!Number.isFinite(Number(parts[0]))) {
      shape = parts.shift().toLowerCase();
      if (!kinds.has(shape)) throw new Error(`第 ${i + 1} 个洞口的类型不认识：${shape}`);
    }
    const numsPart = parts.map(Number);
    if (numsPart.length < 4 || numsPart.some((v) => !Number.isFinite(v))) {
      throw new Error(`第 ${i + 1} 个洞口格式应为 u,v,宽,高，收到：${item}`);
    }
    return { u: numsPart[0], v: numsPart[1], width: numsPart[2], height: numsPart[3], shape };
  });
}

/** 造一个 mesh 物件并写进场景 */
function buildMesh(doc, args, { positions, kind, extra = {} }) {
  const id = args.id && args.id !== true ? String(args.id) : `${kind}-${Date.now().toString(36)}`;
  if ((doc.objects || []).some((o) => o.id === id)) throw new Error(`物件 id 已存在：${id}`);
  const obj = meshObject({
    id,
    name: args.name && args.name !== true ? String(args.name) : id,
    label: args.label && args.label !== true ? String(args.label) : `${kind}`,
    color: args.color && args.color !== true ? String(args.color) : '#d8d5cf',
    positions,
    meta: { kind, ...extra },
  });
  doc.objects = doc.objects || [];
  doc.objects.push(obj);
  return obj;
}

function summary(obj) {
  const b = boundsOfPositions(obj.positions);
  return {
    id: obj.id,
    label: obj.label,
    triangles: obj.positions.length / 9,
    position: obj.position,
    size: b.size.map((v) => Number(v.toFixed(3))),
  };
}

/** 出图/看描述要拍哪些机位：--camera 指定一台，写 all 或不写就全拍。
 * 命令行给了 --width/--height 就以命令行为准，覆盖机位里存的分辨率。 */
function pickCameras(merged, args) {
  const list = Array.isArray(merged.cameras) ? merged.cameras : [];
  const want = args.camera && args.camera !== true ? String(args.camera) : 'all';
  let picked;
  if (want !== 'all') {
    const one = list.find((c) => c.id === want);
    if (!one) throw new Error(`找不到机位 ${want}，可用：${list.map((c) => c.id).join(', ') || '（这个文件没有机位）'}`);
    picked = [one];
  } else {
    picked = list.length ? list : [{ id: 'default', name: '默认机位', projection: 'perspective', position: [8, 6, 14], target: [0, 1.5, 0], fov: 55 }];
  }
  const w = args.width && args.width !== true ? numArg(args.width, 1280) : null;
  const h = args.height && args.height !== true ? numArg(args.height, 720) : null;
  if (w || h) picked = picked.map((c) => ({ ...c, width: w || c.width, height: h || c.height }));
  return picked;
}

const commands = {
  async 'terrain.info'(args) {
    const { doc } = await load(args.file);
    const t = findTerrain(doc, args.terrain);
    ensureHeights(t);
    const b = terrainBounds(t);
    return {
      id: t.id,
      resolution: t.resolution,
      vertices: t.heights.length,
      triangles: t.resolution * t.resolution * 2,
      heightMin: b.min,
      heightMax: b.max,
      patches: (doc.objects || []).filter((o) => o.shape === 'patch').map((p) => ({ id: p.id, label: p.label, center: p.center, radii: p.radii })),
    };
  },

  async 'terrain.raise'(args) { return terrainEdit(args, 'raise'); },
  async 'terrain.lower'(args) { return terrainEdit(args, 'lower'); },
  async 'terrain.flatten'(args) { return terrainEdit(args, 'flatten'); },
  async 'terrain.smooth'(args) { return terrainEdit(args, 'smooth'); },

  async 'terrain.probe'(args) {
    const { doc } = await load(args.file);
    const t = findTerrain(doc, args.terrain);
    const pts = String(args.points || '').split(';').filter(Boolean).map((p) => nums(p, 2, 'points'));
    if (!pts.length) throw new Error('--points 至少给一个点，例如 0.5,0.2;0.3,0.5');
    return {
      terrainId: t.id,
      points: pts.map(([u, v]) => ({ u, v, height: Number(heightAt(t, u, v).toFixed(3)) })),
    };
  },

  async 'patch.list'(args) {
    const { doc } = await load(args.file);
    return (doc.objects || []).filter((o) => o.shape === 'patch').map((p) => ({ id: p.id, label: p.label, color: p.color, center: p.center, radii: p.radii }));
  },

  async 'patch.add'(args) {
    const { full, doc } = await load(args.file);
    const terrain = findTerrain(doc, args.terrain);
    const id = args.id && args.id !== true ? args.id : `patch-${Date.now().toString(36)}`;
    const region = {
      id,
      name: args.label && args.label !== true ? args.label : '区域',
      label: args.label && args.label !== true ? args.label : '区域',
      shape: 'patch',
      terrainId: terrain.id,
      type: args.type === 'polygon' ? 'polygon' : 'ellipse',
      color: args.color && args.color !== true ? args.color : '#7fb6d9',
    };
    if (region.type === 'polygon') {
      region.points = String(args.points || '').split(';').filter(Boolean).map((p) => nums(p, 2, 'points'));
      if (region.points.length < 3) throw new Error('多边形至少 3 个点');
    } else {
      region.center = nums(args.center || '0.5,0.5', 2, 'center');
      region.radii = nums(args.radii || '0.1,0.1', 2, 'radii');
    }
    const idx = (doc.objects || []).findIndex((o) => o.id === id);
    doc.objects = doc.objects || [];
    if (idx >= 0) doc.objects[idx] = { ...doc.objects[idx], ...region };
    else doc.objects.push(region);
    await save(full, doc);
    return { ok: true, saved: full, patch: region };
  },

  async 'patch.remove'(args) {
    const { full, doc } = await load(args.file);
    const before = doc.objects.length;
    doc.objects = (doc.objects || []).filter((o) => !(o.shape === 'patch' && o.id === args.id));
    if (doc.objects.length === before) throw new Error(`找不到染色区 ${args.id}`);
    await save(full, doc);
    return { ok: true, removed: args.id };
  },

  async 'object.list'(args) {
    const { doc } = await load(args.file);
    return (doc.objects || []).map((o) => ({ id: o.id, label: o.label, shape: o.shape, position: o.position }));
  },

  async 'object.add'(args) {
    const { full, doc } = await load(args.file);
    const obj = JSON.parse(args.json);
    obj.id = obj.id || `obj-${Date.now().toString(36)}`;
    obj.name = obj.name || obj.id;
    obj.label = obj.label || '未分类';
    obj.shape = obj.shape || 'box';
    obj.position = obj.position || [0, 0, 0];
    obj.rotation = obj.rotation || [0, 0, 0];
    if (obj.shape === 'terrain') ensureHeights(obj);
    else obj.size = obj.size || [1, 1, 1];
    doc.objects = doc.objects || [];
    if (doc.objects.some((o) => o.id === obj.id)) throw new Error(`物件 id 已存在：${obj.id}`);
    doc.objects.push(obj);
    await save(full, doc);
    return { ok: true, added: obj.id };
  },

  async 'object.update'(args) {
    const { full, doc } = await load(args.file);
    const o = findObject(doc, args.id);
    Object.assign(o, JSON.parse(args.json), { id: o.id });
    await save(full, doc);
    return { ok: true, updated: o.id, object: o };
  },

  async 'object.remove'(args) {
    const { full, doc } = await load(args.file);
    const before = doc.objects.length;
    doc.objects = (doc.objects || []).filter((o) => o.id !== args.id);
    if (doc.objects.length === before) throw new Error(`找不到物件 ${args.id}`);
    await save(full, doc);
    return { ok: true, removed: args.id };
  },

  async 'camera.add'(args) {
    const { full, doc } = await load(args.file);
    const cam = JSON.parse(args.json);
    cam.id = cam.id || `cam-${Date.now().toString(36)}`;
    cam.name = cam.name || cam.id;
    cam.projection = cam.projection || 'perspective';
    cam.width = cam.width || 1280;
    cam.height = cam.height || 720;
    if (cam.projection === 'perspective' && cam.fov === undefined) cam.fov = 55;
    doc.cameras = doc.cameras || [];
    doc.cameras.push(cam);
    await save(full, doc);
    return { ok: true, added: cam.id, camera: cam };
  },

  async 'camera.remove'(args) {
    const { full, doc } = await load(args.file);
    const before = (doc.cameras || []).length;
    doc.cameras = (doc.cameras || []).filter((c) => c.id !== args.id);
    if (doc.cameras.length === before) throw new Error(`找不到机位 ${args.id}`);
    await save(full, doc);
    return { ok: true, removed: args.id };
  },

  async 'color.set'(args) {
    const { full, doc } = await load(args.file);
    const o = findObject(doc, args.id);
    o.color = args.color;
    await save(full, doc);
    return { ok: true, id: o.id, color: o.color };
  },

  // ---- 造形：轮廓拉伸、带洞的墙、圆柱、阵列 ----

  async 'shape.extrude'(args) {
    const { full, doc } = await load(args.file);
    let profile = parsePoints(args.profile, 2, 'profile');
    if (profile.length < 3) throw new Error('--profile 至少给 3 个点，格式 "x,z;x,z;x,z"');
    const smooth = numArg(args.smooth, 0);
    if (smooth > 1) profile = smoothProfile(profile, { closed: true, segments: Math.round(smooth) });
    const obj = buildMesh(doc, args, {
      positions: extrudeProfile(profile, { y0: numArg(args.y0, 0), height: numArg(args.height, 3) }),
      kind: 'extrude',
    });
    await save(full, doc);
    return { ok: true, saved: full, object: summary(obj), profilePoints: profile.length };
  },

  async 'shape.loft'(args) {
    const { full, doc } = await load(args.file);
    let bottom = parsePoints(args.bottom, 2, 'bottom');
    let top = parsePoints(args.top, 2, 'top');
    const smooth = numArg(args.smooth, 0);
    if (smooth > 1) {
      bottom = smoothProfile(bottom, { closed: true, segments: Math.round(smooth) });
      top = smoothProfile(top, { closed: true, segments: Math.round(smooth) });
    }
    const obj = buildMesh(doc, args, {
      positions: loftProfiles(bottom, top, {
        y0: numArg(args.y0, 0),
        y1: numArg(args.y1, 4),
        rings: numArg(args.rings, 8),
        twist: numArg(args.twist, 0),
      }),
      kind: 'loft',
    });
    await save(full, doc);
    return { ok: true, saved: full, object: summary(obj) };
  },

  async 'shape.revolve'(args) {
    const { full, doc } = await load(args.file);
    const profile = parsePoints(args.profile, 2, 'profile');
    if (profile.length < 2) throw new Error('--profile 格式 "半径,高度;半径,高度"，至少两个点');
    const obj = buildMesh(doc, args, {
      positions: revolveProfile(profile, {
        at: args.at && args.at !== true ? nums(args.at, 2, 'at') : [0, 0],
        segments: numArg(args.segments, 32),
        closed: args.closed === true,
      }),
      kind: 'revolve',
    });
    await save(full, doc);
    return { ok: true, saved: full, object: summary(obj) };
  },

  async 'panel.add'(args) {
    const { full, doc } = await load(args.file);
    const at = args.at && args.at !== true ? nums(args.at, 3, 'at') : [0, 1, 0];
    const normal = args.normal && args.normal !== true ? nums(args.normal, 3, 'normal') : [0, 0, 1];
    const size = nums(args.size || '1.2,1', 2, 'size');
    const obj = buildMesh(doc, args, {
      positions: panelSolid({
        center: at,
        normal,
        width: size[0],
        height: size[1],
        thickness: numArg(args.thickness, 0.06),
        shape: args.shape === 'disc' ? 'disc' : 'rect',
        segments: numArg(args.segments, 20),
      }),
      kind: 'panel',
    });
    await save(full, doc);
    return { ok: true, saved: full, object: summary(obj) };
  },

  async 'shape.hollow'(args) {
    const { full, doc } = await load(args.file);
    let outer = parsePoints(args.outer, 2, 'outer');
    let inner = parsePoints(args.inner, 2, 'inner');
    if (outer.length < 3 || inner.length < 3) throw new Error('--outer 与 --inner 各至少 3 个点');
    const smooth = numArg(args.smooth, 0);
    if (smooth > 1) {
      outer = smoothProfile(outer, { closed: true, segments: Math.round(smooth) });
      inner = smoothProfile(inner, { closed: true, segments: Math.round(smooth) });
    }
    const obj = buildMesh(doc, args, {
      positions: hollowPrism({
        outer, inner,
        y0: numArg(args.y0, 0),
        height: numArg(args.height, 4),
        top: args.top !== false,
        bottom: args.bottom !== false,
      }),
      kind: 'hollow',
    });
    await save(full, doc);
    return { ok: true, saved: full, object: summary(obj) };
  },

  async 'roof.add'(args) {
    const { full, doc } = await load(args.file);
    const from = nums(args.from || '', 2, 'from');
    const to = nums(args.to || '', 2, 'to');
    const obj = buildMesh(doc, args, {
      positions: curvedRoof({
        from, to,
        width: numArg(args.width, 8),
        y0: numArg(args.height, 6),
        rise: numArg(args.rise, 2),
        lift: numArg(args.lift, 0.7),
        thickness: numArg(args.thickness, 0.25),
        segU: numArg(args['seg-u'], 16),
        segV: numArg(args['seg-v'], 12),
      }),
      kind: 'roof',
    });
    await save(full, doc);
    return { ok: true, saved: full, object: summary(obj) };
  },

  async 'wall.add'(args) {
    const { full, doc } = await load(args.file);
    const from = nums(args.from || '', 2, 'from');
    const to = nums(args.to || '', 2, 'to');
    const openings = parseOpenings(args.openings);
    const obj = buildMesh(doc, args, {
      positions: wallWithOpenings({
        from, to,
        y0: numArg(args.y0, 0),
        height: numArg(args.height, 3),
        thickness: numArg(args.thickness, 0.2),
        openings,
      }),
      kind: 'wall',
      extra: { openings },
    });
    await save(full, doc);
    return { ok: true, saved: full, object: summary(obj), openings: openings.length };
  },

  async 'shape.cylinder'(args) {
    const { full, doc } = await load(args.file);
    const at = args.at && args.at !== true ? nums(args.at, 2, 'at') : [0, 0];
    const obj = buildMesh(doc, args, {
      positions: cylinderSolid({
        center: at,
        y0: numArg(args.y0, 0),
        radius: numArg(args.radius, 0.5),
        height: numArg(args.height, 3),
        segments: numArg(args.segments, 24),
      }),
      kind: 'cylinder',
    });
    await save(full, doc);
    return { ok: true, saved: full, object: summary(obj) };
  },

  async 'shape.array'(args) {
    const { full, doc } = await load(args.file);
    const source = findObject(doc, args.source);
    const copies = arrayCopies(source, {
      count: numArg(args.count, 2),
      offset: nums(args.offset || '1,0,0', 3, 'offset'),
      rows: numArg(args.rows, 1),
      rowOffset: nums(args['row-offset'] || '0,0,1', 3, 'row-offset'),
      prefix: args['id-prefix'] && args['id-prefix'] !== true ? String(args['id-prefix']) : null,
    });
    doc.objects = doc.objects || [];
    const taken = new Set(doc.objects.map((o) => o.id));
    const added = [];
    for (const c of copies) {
      let id = c.id;
      let i = 1;
      while (taken.has(id)) { id = `${c.id}-${i++}`; }
      taken.add(id);
      doc.objects.push({ ...c, id });
      added.push(id);
    }
    await save(full, doc);
    return { ok: true, saved: full, source: source.id, added, total: added.length + 1 };
  },

  async 'shape.list'(args) {
    const { doc } = await load(args.file);
    return (doc.objects || [])
      .filter((o) => o.shape === 'mesh' && Array.isArray(o.positions))
      .map((o) => ({ id: o.id, label: o.label, triangles: o.positions.length / 9, position: o.position, size: boundsOfPositions(o.positions).size.map((v) => Number(v.toFixed(3))) }));
  },

  async render(args) {
    const { doc } = await load(args.file);
    const { renderCameras, renderControls, renderLabelColors } = await import('../lib/renderer.mjs');
    const { resolveMeshObjects } = await import('../lib/models.mjs');
    const { describeImage, labelSummary } = await import('../shared/describe.mjs');
    const merged = await mergeForRender(doc);
    const cams = pickCameras(merged, args);
    const width = numArg(args.width, 1280);
    const height = numArg(args.height, 720);
    const outDir = args.out && args.out !== true ? String(args.out) : 'data/shots';
    const controls = args.controls && args.controls !== true
      ? String(args.controls).split(',').map((s) => s.trim()).filter(Boolean)
      : [];
    const labelMode = args.labels === 'object' ? 'object' : (args.labels === 'category' ? 'category' : null);
    const r = await renderCameras({ merged, cameras: cams, width, height, outDir });
    const shots = [];
    for (const s of r.shots) {
      const rec = {
        path: s.path,
        ms: s.ms,
        projection: s.camera.projection || 'perspective',
        size: [s.camera.width, s.camera.height],
        camera: s.camera.name || s.camera.id,
        labels: labelSummary(s.stats),
        description: describeImage(s.stats, { title: s.camera.name || s.camera.id, camera: s.camera }),
      };
      if (controls.length) {
        const c = await renderControls({
          merged,
          camera: s.camera,
          width: s.camera.width || width,
          height: s.camera.height || height,
          outDir,
          controls,
          depthMode: args['depth-mode'] === 'inverse' ? 'inverse' : 'linear',
        });
        rec.controls = c.files;
      }
      if (labelMode) {
        const l = await renderLabelColors({
          merged,
          camera: s.camera,
          width: s.camera.width || width,
          height: s.camera.height || height,
          outDir,
          mode: labelMode,
          palette: merged.palette || null,
        });
        rec.labelColors = { path: l.path, legend: l.legend };
      }
      shots.push(rec);
    }
    return { ok: true, saved: path.resolve(process.cwd(), outDir), shots };
  },

  async describe(args) {
    const { doc } = await load(args.file);
    const { renderCameras } = await import('../lib/renderer.mjs');
    const { describeImage, labelSummary } = await import('../shared/describe.mjs');
    const merged = await mergeForRender(doc);
    const cams = pickCameras(merged, args);
    const r = await renderCameras({ merged, cameras: cams, width: 640, height: 360, outDir: null });
    return {
      ok: true,
      items: r.shots.map((s) => ({
        camera: s.camera.name || s.camera.id,
        description: describeImage(s.stats, { title: s.camera.name || s.camera.id, camera: s.camera }),
        labels: labelSummary(s.stats),
      })),
    };
  },

  async 'palette.list'(args) {
    const { doc } = await load(args.file);
    const palette = doc.palette || {};
    const used = [...new Set((doc.objects || []).map((o) => o.label || '未分类'))];
    return {
      file: args.file,
      palette,
      categories: used.map((label) => ({ label, color: palette[label] || null })),
      hint: '没配色的分类出图时自动配色；palette set 可以指定固定颜色。',
    };
  },

  async 'palette.set'(args) {
    const { full, doc } = await load(args.file);
    const label = args.label && args.label !== true ? String(args.label) : null;
    const color = args.color && args.color !== true ? String(args.color) : null;
    if (!label) throw new Error('缺少 --label（分类名，例如 房子）');
    if (!color || !/^#[0-9a-fA-F]{6}$/.test(color)) throw new Error('--color 要写成 #rrggbb，例如 "#e0603c"');
    doc.palette = { ...(doc.palette || {}), [label]: color };
    await save(full, doc);
    return { ok: true, saved: full, palette: doc.palette };
  },

  async 'palette.remove'(args) {
    const { full, doc } = await load(args.file);
    const label = args.label && args.label !== true ? String(args.label) : null;
    if (!label) throw new Error('缺少 --label');
    if (!doc.palette || !(label in doc.palette)) throw new Error(`配色表里没有 ${label}`);
    delete doc.palette[label];
    await save(full, doc);
    return { ok: true, saved: full, palette: doc.palette };
  },

  async 'model.list'(args) {
    const { listModels } = await import('../lib/models.mjs');
    const list = listModels();
    return {
      count: list.length,
      models: list.map((m) => ({
        id: m.id,
        name: m.name,
        label: m.label,
        description: m.description || '',
        autoSummary: m.autoSummary,
        triangles: m.triangles,
        snapshot: m.snapshot ? path.resolve(process.cwd(), 'data', 'models', m.snapshot) : null,
      })),
      hint: '没有描述的模型先看 snapshot，再 model update --description 补上。',
    };
  },

  async 'model.show'(args) {
    const { loadModel, snapshotPath, autoSummaryOf } = await import('../lib/models.mjs');
    const id = args.id && args.id !== true ? String(args.id) : null;
    if (!id) throw new Error('缺少 --id');
    const doc = loadModel(id);
    if (!doc) throw new Error(`模型库里没有 ${id}`);
    const { positions, ...meta } = doc;
    return {
      model: {
        ...meta,
        autoSummary: meta.autoSummary || autoSummaryOf(meta),
        snapshot: meta.snapshot ? snapshotPath(id) : null,
        hasGeometry: Array.isArray(positions) && positions.length > 0,
      },
    };
  },

  async 'model.update'(args) {
    const { updateModel } = await import('../lib/models.mjs');
    const id = args.id && args.id !== true ? String(args.id) : null;
    if (!id) throw new Error('缺少 --id');
    const fields = {};
    if (args.name && args.name !== true) fields.name = String(args.name);
    if (args.label && args.label !== true) fields.label = String(args.label);
    if (args.type && args.type !== true) fields.type = String(args.type);
    if (args.facing !== undefined && args.facing !== true) fields.facing = numArg(args.facing, 0);
    if (args.description !== undefined && args.description !== true) fields.description = String(args.description);
    if (!Object.keys(fields).length) throw new Error('至少给一个要改的字段：--name / --label / --type / --facing / --description');
    const doc = updateModel(id, fields);
    const { positions, ...meta } = doc;
    return { ok: true, model: meta };
  },

  async 'model.snapshot'(args) {
    const { snapshotModel } = await import('../lib/models.mjs');
    const id = args.id && args.id !== true ? String(args.id) : null;
    if (!id) throw new Error('缺少 --id');
    const r = await snapshotModel(id, {
      width: numArg(args.width, 640),
      height: numArg(args.height, 480),
    });
    return {
      ok: true,
      id: r.id,
      path: r.path,
      bytes: r.bytes,
      size: r.size,
      hint: '下一步：看图，再 model update --description 写用途描述。',
    };
  },

  async 'model.remove'(args) {
    const { removeModel, loadModel } = await import('../lib/models.mjs');
    const id = args.id && args.id !== true ? String(args.id) : null;
    if (!id) throw new Error('缺少 --id');
    if (!loadModel(id)) throw new Error(`模型库里没有 ${id}`);
    removeModel(id);
    return { ok: true, removed: id };
  },

  async history(args) {
    const { full } = await load(args.file);
    const dir = path.resolve(process.cwd(), historyDirFor(full));
    let files = [];
    try {
      files = (await fs.readdir(dir)).filter((f) => f.endsWith('.json')).sort();
    } catch { /* 没有历史 */ }
    return {
      file: full,
      snapshots: files.length,
      latest: files.length ? new Date(Number(files[files.length - 1].split('-')[0])).toISOString() : null,
      limit: HISTORY_LIMIT,
    };
  },

  async undo(args) {
    const { full, doc } = await load(args.file);
    const dir = path.resolve(process.cwd(), historyDirFor(full));
    let files = [];
    try {
      files = (await fs.readdir(dir)).filter((f) => f.endsWith('.json')).sort();
    } catch { /* 没有历史 */ }
    if (!files.length) throw new Error('这个文件没有历史快照，无法撤销');
    const steps = Math.max(1, Math.round(numArg(args.steps, 1)));
    if (steps > files.length) throw new Error(`只有 ${files.length} 份快照，撤不回 ${steps} 步`);
    let restored = null;
    for (let i = 0; i < steps; i++) {
      const name = files.pop();
      restored = await fs.readFile(path.join(dir, name), 'utf8');
      await fs.rm(path.join(dir, name), { force: true });
    }
    const parsed = JSON.parse(restored);
    // 撤销本身不再留快照，否则会把自己刚退掉的状态又存回来
    await save(full, parsed, { snapshot: false });
    return {
      ok: true,
      file: full,
      steps,
      objects: (parsed.objects || []).length,
      cameras: (parsed.cameras || []).length,
      remaining: files.length,
      wasDifferent: JSON.stringify(parsed) !== JSON.stringify(doc),
    };
  },

  async validate(args) {
    const { doc } = await load(args.file);
    const problems = [];
    const ids = new Set();
    for (const [i, o] of (doc.objects || []).entries()) {
      if (!o.id) problems.push(`objects[${i}] 缺 id`);
      if (ids.has(o.id)) problems.push(`物件 id 重复：${o.id}`);
      ids.add(o.id);
      if (!['box', 'billboard', 'terrain', 'patch', 'mesh'].includes(o.shape || 'box')) problems.push(`objects[${i}].shape 不合法：${o.shape}`);
      if (o.shape === 'terrain') {
        const n = ((o.resolution || 32) + 1) ** 2;
        if (!Array.isArray(o.heights) || o.heights.length !== n) problems.push(`地形 ${o.id} 高程数量应为 ${n}，实际 ${o.heights?.length}`);
      }
      if (o.shape === 'patch' && !((o.center && o.radii) || (o.points && o.points.length >= 3))) problems.push(`染色区 ${o.id} 缺 center/radii 或 points`);
      if (o.shape === 'mesh') {
        const hasPositions = Array.isArray(o.positions) && o.positions.length >= 9 && o.positions.length % 9 === 0;
        if (!hasPositions && !o.modelId) problems.push(`网格 ${o.id} 既没有合法 positions，也没有 modelId`);
        if (Array.isArray(o.normals) && o.normals.length !== (o.positions || []).length / 3) {
          problems.push(`网格 ${o.id} 的 normals 数量应为三角面数（positions 的三分之一）`);
        }
      }
    }
    for (const [i, c] of (doc.cameras || []).entries()) {
      if (!c.id) problems.push(`cameras[${i}] 缺 id`);
      if (!Array.isArray(c.position) || c.position.length !== 3) problems.push(`cameras[${i}].position 不合法`);
    }
    return { ok: problems.length === 0, problems, objects: (doc.objects || []).length, cameras: (doc.cameras || []).length };
  },
};

async function terrainEdit(args, op) {
  const { full, doc } = await load(args.file);
  const t = findTerrain(doc, args.terrain);
  const center = nums(args.center || '0.5,0.5', 2, 'center');
  const radius = args.radius !== undefined && args.radius !== true ? Number(args.radius) : 0.2;
  const strength = args.strength !== undefined && args.strength !== true ? Number(args.strength) : 1;
  editTerrain(t, { op, center, radius, strength });
  await save(full, doc);
  const b = terrainBounds(t);
  return { ok: true, saved: full, op, center, radius, strength, heightMin: b.min, heightMax: b.max, heightMaxAtCenter: Number(heightAt(t, center[0], center[1]).toFixed(3)) };
}

async function main() {
  const argv = process.argv.slice(2);
  if (!argv.length || argv[0] === '--help' || argv[0] === '-h') {
    console.log(`白模源码工具包

用法：node bin/blockout.mjs <命令> --file <场景.json> [参数]

地形
  terrain info      --file X [--terrain id]
  terrain raise     --file X --center u,v --radius r --strength 米
  terrain lower     --file X --center u,v --radius r --strength 米
  terrain flatten   --file X --center u,v --radius r --strength 目标高度
  terrain smooth    --file X --center u,v --radius r
  terrain probe     --file X --points "u,v;u,v"

染色区（湖、瀑布、草地）
  patch list        --file X
  patch add         --file X --label 湖 --color "#7fb6d9" --center u,v --radii ru,rv [--id patch-lake]
  patch add         --file X --label 湖 --color "#7fb6d9" --type polygon --points "0.2,0.3;0.4,0.3;0.4,0.5"
  patch remove      --file X --id patch-lake

物件与机位
  object list       --file X
  object add        --file X --json '{"label":"树","shape":"box","position":[2,0,3],"size":[1,4,1],"color":"#6f8a5b"}'
  object update     --file X --id 树一 --json '{"position":[3,0,2]}'
  object remove     --file X --id 树一
  camera add        --file X --json '{"name":"越肩","position":[1,1.5,2.6],"target":[-0.5,1.2,1]}'
  camera remove     --file X --id cam-1
  color set         --file X --id patch-lake --color "#4aa3d8"

造形（做出异形体块、带门窗洞的墙、柱子、成排复制、曲面屋顶）
  shape extrude     --file X --id 主楼 --label 建筑 --profile "0,0;6,0;6,4;3,6;0,4" --height 9 [--y0 0] [--smooth 6]
  shape loft        --file X --id 塔 --label 建筑 --bottom "0,0;5,0;5,5;0,5" --top "1,1;4,1;4,4;1,4" --y1 20 [--rings 12] [--twist 90]
  shape revolve     --file X --id 塔 --label 建筑 --profile "3,0;3,8;0,10" [--at 0,0] [--segments 32] [--closed]
  shape hollow      --file X --id 中庭 --label 建筑 --outer "0,0;12,0;12,9;0,9" --inner "3,2;9,2;9,7;3,7" --height 5
  wall add          --file X --id 外墙 --label 墙 --from 0,0 --to 6,0 --height 3 --thickness 0.2 \\
                    [--openings "1.5,1.5,1.2,1.2;arch,3.2,1.4,1.6,2.6;circle,4.6,2,1.2,1.2;pointed,5.4,1.8,1.2,2.6"]
  roof add          --file X --id 屋顶 --label 屋顶 --from 0,4 --to 10,4 --width 10 --height 5 --rise 2.4 --lift 1
  shape cylinder    --file X --id 圆柱 --label 柱子 --at 3,3 --radius 0.4 --height 3 [--segments 24]
  shape array       --file X --source 窗一 --count 4 --offset 2,0,0 [--rows 3 --row-offset 0,0,2.5]
  panel add         --file X --id 彩窗 --label 彩窗 --at 2,2,3 --normal 0,0,1 --size 1.2,1.6 [--shape disc]
  shape list        --file X

检查
  validate          --file X

出图与画面描述（不依赖服务和 MCP）
  render            --file X [--camera 机位id|all] [--width 1280 --height 720] [--out data/shots]
                    [--controls depth,lineart,normal] [--depth-mode inverse] [--labels category|object]
  describe          --file X [--camera 机位id|all]

分类配色与回退
  palette list      --file X
  palette set       --file X --label 房子 --color "#e0603c"
  palette remove    --file X --label 房子
  history           --file X
  undo              --file X [--steps 1]

模型库（导入的 SKP 几何、描述与快照）
  model list
  model show        --id my-model
  model snapshot    --id my-model [--width 640 --height 480]
  model update      --id my-model [--name 两层民房] [--label 房子] [--type 建筑] [--facing 0]
                    [--description "白墙坡屋顶"]
  model remove      --id my-model

说明：坐标单位米；物件基准点是包围盒底面中心，默认吸附地形；
地形高程是 (resolution+1)² 个数字，u/v 是 0 到 1 的地形内相对坐标（0,0 在西北角）。
洞口写法：u,v,宽,高 —— u 是从 --from 端点沿墙量过去的中心距离，v 是洞中心离地高度；
前面加类型 arc/arch/circle/pointed 就是拱门、圆窗、尖拱，不加是矩形。
墙的厚度方向自动垂直墙面，不用自己算角度。
曲面板：窗、装饰板用 panel add 贴一块有色薄片，不必开洞。`);
    return;
  }

  const cmd = argv[0];
  const sub = argv[1] && !argv[1].startsWith('--') ? argv[1] : null;
  const key = sub ? `${cmd}.${sub}` : cmd;
  const args = parseArgs(argv.slice(sub ? 2 : 1));
  const fn = commands[key];
  if (!fn) {
    console.error(`未知命令：${key}。用 --help 看用法。`);
    process.exitCode = 2;
    return;
  }
  const result = await fn(args);
  console.log(JSON.stringify(result, null, 2));
}

main().catch((err) => {
  console.error(`出错：${err.message}`);
  process.exitCode = 1;
});
