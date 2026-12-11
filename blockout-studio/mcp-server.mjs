#!/usr/bin/env node
// MCP 服务（文件优先）：五个工具。
//   studio_download  把场景下载成一个本地 JSON 文件（带版本号）
//   studio_upload    用本地文件路径整份上传（校验 + 版本冲突检查）
//   studio_render    渲染出图，返回图片路径 + 标签 + 画面描述
//   studio_describe  只返回文字画面描述（便宜，用来先确认机位对不对）
import readline from 'node:readline';
import fs from 'node:fs/promises';
import path from 'node:path';
import crypto from 'node:crypto';
import { readDoc, writeDoc, listDocs, mergeSceneLayout, shotsDir, assertId } from './lib/store.mjs';
import { seedIfEmpty } from './lib/seed.mjs';
import { describeImage, labelSummary } from './shared/describe.mjs';
import { ensureHeights } from './lib/terrain.mjs';
import { listModels, loadModel, modelRefs, updateModel, snapshotPath, autoSummaryOf } from './lib/models.mjs';

const VERSION = '0.3.0';
const SCENE_SELF_REVIEW_PROMPT = new URL(
  '../doc/版本/v1.6.2/生图流程/正式提示词/白模建模审核.md',
  import.meta.url,
);
const SHAPES = new Set(['box', 'billboard', 'terrain', 'patch', 'mesh']);
const PROJECTIONS = new Set(['perspective', 'equirect', 'fisheye']);

const TOOLS = [
  {
    name: 'studio_download',
    description:
      '把一个场景（或摆位方案）导出成本地 JSON 文件，返回文件绝对路径、字节数和版本号。之后用本地编辑器改这个文件，再用 studio_upload 传回。',
    inputSchema: {
      type: 'object',
      properties: {
        sceneId: { type: 'string', description: '场景 id；省略取第一个' },
        kind: { type: 'string', enum: ['scene', 'layout'], description: 'scene=基础场景，layout=摆位方案' },
        path: { type: 'string', description: '保存到哪个本地路径；省略则存到当前目录下的 <id>.json' },
      },
      additionalProperties: false,
    },
  },
  {
    name: 'studio_upload',
    description:
      '用本地 JSON 文件上传场景或摆位。上传先校验结构，传 expectedVersion 核对保存版本。基础场景首次交独立审核一轮，之后由原建模子代理按审核意见返修、复拍并自检。按保存回执交付证据。',
    inputSchema: {
      type: 'object',
      properties: {
        path: { type: 'string', description: '本地 JSON 文件绝对路径或相对当前目录的路径' },
        kind: { type: 'string', enum: ['scene', 'layout'], description: '省略则按内容判断：有 sceneId 字段视为摆位方案' },
        expectedVersion: { type: 'string', description: 'download 时拿到的版本号；不一致则拒绝上传' },
      },
      required: ['path'],
      additionalProperties: false,
    },
  },
  {
    name: 'studio_models',
    description:
      '看模型库里有哪些导入的模型，不用一个个读。不给 modelId：返回清单（名字、分类、用途描述、尺寸、面数、快照图片路径）以及某个场景引用了哪些模型。给 modelId：返回该模型详情，withGeometry=true 才带三角面坐标（一般不必，渲染时服务端会自动加载）。每个模型都有 autoSummary（尺寸与面数）和 snapshot（快照图片绝对路径）：先看图片，再用 studio_model_update 写用途描述。',
    inputSchema: {
      type: 'object',
      properties: {
        sceneId: { type: 'string', description: '可选：同时列出这个场景用到的模型' },
        layoutId: { type: 'string', description: '可选：连摆位一起看引用' },
        modelId: { type: 'string', description: '给就返回单个模型详情' },
        withGeometry: { type: 'boolean', description: '是否返回三角面坐标，默认 false' },
      },
      additionalProperties: false,
    },
  },
  {
    name: 'studio_model_update',
    description:
      '改模型库里某个模型的元信息：名称、分类、用途描述，也可以让它重新拍一张快照。几何不会变。典型用法：先 studio_models 拿到 snapshot 图片路径，看图后写 description，再回给场景用。',
    inputSchema: {
      type: 'object',
      properties: {
        modelId: { type: 'string', description: '模型 id' },
        name: { type: 'string', description: '可选：模型名称' },
        label: { type: 'string', description: '可选：分类标签，出图与标注按它上色' },
        type: { type: 'string', description: '可选：类型，例如 人 / 动物 / 植物 / 建筑 / 室内 / 家具 / 道具 / 交通 / 水 / 天空 / 地形' },
        facing: { type: 'number', description: '可选：正面朝向角度，0 表示朝 +Z，顺时针为正（0 朝南、90 朝东）' },
        description: { type: 'string', description: '可选：用途描述，给后续调用方看，例如“两层民房，白墙坡屋顶，带一楼门廊”' },
        snapshot: { type: 'boolean', description: 'true 表示重新拍一张快照' },
        width: { type: 'number', description: '快照宽度，默认 640' },
        height: { type: 'number', description: '快照高度，默认 480' },
      },
      required: ['modelId'],
      additionalProperties: false,
    },
  },
  {
    name: 'studio_render',
    description:
      '渲染当前场景并保存图片，返回图片绝对路径、标签统计和中文画面描述。cameraId 指定机位；camera 可给一台临时相机（position/target/fov 或 lens(毫米)/projection；投影可选 perspective、equirect(360 全景)、fisheye(鱼眼)）。',
    inputSchema: {
      type: 'object',
      properties: {
        sceneId: { type: 'string' },
        layoutId: { type: 'string', description: '摆位方案 id；省略用基础场景的机位' },
        cameraId: { type: 'string', description: '机位 id，或 all' },
        camera: { type: 'object', description: '临时相机，优先于 cameraId' },
        width: { type: 'number' },
        height: { type: 'number' },
        controls: {
          type: 'array',
          items: { type: 'string' },
          description: '同时出控制图，可选 depth（深度）、lineart（线稿）、normal（法线）。给空数组或不传就只出白模图。',
        },
        depthMode: {
          type: 'string',
          enum: ['linear', 'inverse'],
          description: '深度图口径：linear=线性距离（近亮远暗，默认）；inverse=视差深度 1/z，更接近 MiDaS 那类深度图，接 Depth ControlNet 时更稳。',
        },
        labelColors: {
          type: 'string',
          enum: ['off', 'category', 'object'],
          description: '彩色标注图：category=按分类上色（房子、树、人物…），object=按单个元素上色。颜色取场景 palette，缺省自动配色。会额外返回颜色对照表。',
        },
      },
      required: ['sceneId'],
      additionalProperties: false,
    },
  },
  {
    name: 'studio_describe',
    description:
      '只返回文字版画面描述（不出图、不落盘），用来快速判断机位是否摆错，比如想拍室内却把相机放到了墙外。比 studio_render 便宜、快。',
    inputSchema: {
      type: 'object',
      properties: {
        sceneId: { type: 'string' },
        layoutId: { type: 'string' },
        cameraId: { type: 'string' },
        camera: { type: 'object' },
      },
      required: ['sceneId'],
      additionalProperties: false,
    },
  },
];

function fail(msg) {
  throw new Error(msg);
}
function num(v, where) {
  if (typeof v !== 'number' || !Number.isFinite(v)) fail(`${where} 必须是数字，收到：${JSON.stringify(v)}`);
  return v;
}
function vec3(v, where, fallback) {
  if (v === undefined && fallback) return fallback;
  if (!Array.isArray(v) || v.length !== 3) fail(`${where} 必须是三个数字的数组`);
  v.forEach((n, i) => num(n, `${where}[${i}]`));
  return v.map(Number);
}

function validateScene(doc, kind) {
  if (!doc || typeof doc !== 'object') fail('文件内容必须是 JSON 对象');
  const out = {
    id: doc.id || (kind === 'scene' ? 'uploaded-scene' : 'uploaded-layout'),
    name: doc.name || doc.id || '未命名',
    unit: doc.unit || 'meter',
  };
  if (doc.view) out.view = { position: vec3(doc.view.position, 'view.position', [0, 1.7, 0]), target: vec3(doc.view.target, 'view.target', [0, 1, 0]) };
  if (kind === 'layout') out.sceneId = doc.sceneId || null;
  if (doc.lighting) {
    const l = doc.lighting;
    out.lighting = {
      sunDirection: vec3(l.sunDirection, 'lighting.sunDirection', [6, 10, 4]),
      sunIntensity: num(l.sunIntensity ?? 1.6, 'lighting.sunIntensity'),
      ambient: num(l.ambient ?? 0.45, 'lighting.ambient'),
    };
    // 光照模式与后处理开关也属于场景数据，上传时不能丢
    if (l.model === 'simple') out.lighting.model = 'simple';
    if (typeof l.ao === 'boolean') out.lighting.ao = l.ao;
    if (l.aoStrength !== undefined) out.lighting.aoStrength = num(l.aoStrength, 'lighting.aoStrength');
    if (typeof l.fog === 'boolean') out.lighting.fog = l.fog;
    if (l.fogDensity !== undefined) out.lighting.fogDensity = num(l.fogDensity, 'lighting.fogDensity');
    if (l.fogMax !== undefined) out.lighting.fogMax = num(l.fogMax, 'lighting.fogMax');
  }
  // 分类配色表：分类名到颜色，出图与网页配色都读它，上传时必须原样带回来
  if (doc.palette && typeof doc.palette === 'object' && !Array.isArray(doc.palette)) {
    const palette = {};
    for (const [label, color] of Object.entries(doc.palette)) {
      if (typeof color !== 'string' || !/^#[0-9a-fA-F]{6}$/.test(color)) {
        fail(`palette["${label}"] 必须是 #rrggbb 形式的颜色，收到：${JSON.stringify(color)}`);
      }
      palette[label] = color;
    }
    out.palette = palette;
  }
  const ids = new Set();
  out.objects = (doc.objects || []).map((o, i) => {
    if (!o || typeof o !== 'object') fail(`objects[${i}] 必须是对象`);
    const shape = o.shape || 'box';
    if (!SHAPES.has(shape)) fail(`objects[${i}].shape 只能是 ${[...SHAPES].join('/')}，收到 ${shape}`);
    const id = String(o.id || `obj-${i + 1}`);
    if (ids.has(id)) fail(`物件 id 重复：${id}`);
    ids.add(id);
    const base = {
      id,
      name: o.name || id,
      label: o.label || '未分类',
      shape,
      position: vec3(o.position, `objects[${i}].position`, [0, 0, 0]),
      rotation: vec3(o.rotation, `objects[${i}].rotation`, [0, 0, 0]),
      color: typeof o.color === 'string' ? o.color : '#cfd3d8',
    };
    // 类型、朝向、戏份：画面描述要用，缺省时按分类推断
    if (typeof o.type === 'string' && o.type) base.type = o.type;
    if (o.facing !== undefined) base.facing = num(o.facing, `objects[${i}].facing`);
    if (typeof o.role === 'string' && o.role) base.role = o.role;
    if (o.snapToTerrain === false) base.snapToTerrain = false;
    if (shape === 'patch') {
      base.type = o.type === 'polygon' ? 'polygon' : 'ellipse';
      base.terrainId = o.terrainId || null;
      if (base.type === 'polygon') {
        base.points = (o.points || []).map((p, j) => {
          if (!Array.isArray(p) || p.length !== 2) fail(`objects[${i}].points[${j}] 必须是 [u,v]`);
          return [num(p[0], 'points.u'), num(p[1], 'points.v')];
        });
        if (base.points.length < 3) fail(`objects[${i}] 多边形至少 3 个点`);
      } else {
        base.center = vec3([...(o.center || [0.5, 0.5]), 0], `objects[${i}].center`).slice(0, 2);
        base.radii = vec3([...(o.radii || [0.1, 0.1]), 0], `objects[${i}].radii`).slice(0, 2);
      }
      return base;
    }
    if (shape === 'mesh') {
      if (Array.isArray(o.positions) && o.positions.length >= 9) {
        base.positions = o.positions.map((n, j) => num(n, `objects[${i}].positions[${j}]`));
        if (base.positions.length % 9 !== 0) fail(`objects[${i}].positions 长度必须是 9 的倍数（每 9 个数一个三角形）`);
      } else if (o.modelId) {
        const model = loadModel(o.modelId);
        if (!model) fail(`objects[${i}] 引用的模型不存在：${o.modelId}。先用工具包导入模型，或改成内嵌 positions。`);
        base.modelId = o.modelId;
      } else {
        fail(`objects[${i}] 是网格，但没有 positions，也没有 modelId`);
      }
      base.autoSnap = o.autoSnap === true;
      return base;
    }
    // 广告牌（云、太阳、人物）历史上用两个数表示宽高，补一个厚度
    if (shape === 'billboard') {
      const s = o.size || [1, 1];
      if (!Array.isArray(s) || (s.length !== 2 && s.length !== 3)) fail(`objects[${i}].size 必须是两个或三个数字的数组`);
      s.forEach((n, j) => num(n, `objects[${i}].size[${j}]`));
      base.size = [Number(s[0]), Number(s[1]), Number(s[2] ?? 0.1)];
      return base;
    }
    base.size = vec3(o.size, `objects[${i}].size`, shape === 'terrain' ? [20, 1, 20] : [1, 1, 1]);
    if (shape === 'terrain') {
      base.resolution = Math.min(Math.max(Number(o.resolution) || 32, 4), 96);
      const n = (base.resolution + 1) ** 2;
      if (Array.isArray(o.heights) && o.heights.length === n) base.heights = o.heights.map((h) => Number(h) || 0);
      ensureHeights(base);
    }
    if (shape === 'mesh') {
      if (!Array.isArray(o.positions) || o.positions.length < 9) fail(`objects[${i}].positions 至少要有 3 个点`);
      base.positions = o.positions.map((n, j) => num(n, `objects[${i}].positions[${j}]`));
      if (base.positions.length % 9 !== 0) fail(`objects[${i}].positions 长度必须是 9 的倍数（每 9 个数一个三角形）`);
      base.autoSnap = o.autoSnap !== false;
    }
    return base;
  });
  out.cameras = (doc.cameras || []).map((c, i) => {
    if (!c || typeof c !== 'object') fail(`cameras[${i}] 必须是对象`);
    const proj = c.projection || 'perspective';
    if (!PROJECTIONS.has(proj)) fail(`cameras[${i}].projection 只能是 ${[...PROJECTIONS].join('/')}`);
    const cam = {
      id: String(c.id || `cam-${i + 1}`),
      name: c.name || `机位 ${i + 1}`,
      projection: proj,
      position: vec3(c.position, `cameras[${i}].position`, [0, 2, 10]),
      width: Math.round(num(c.width ?? 1280, `cameras[${i}].width`)),
      height: Math.round(num(c.height ?? 720, `cameras[${i}].height`)),
    };
    if (proj === 'perspective') {
      cam.target = vec3(c.target, `cameras[${i}].target`, [0, 1, 0]);
      cam.fov = num(c.fov ?? 55, `cameras[${i}].fov`);
    }
    if (c.lens) cam.lens = num(c.lens, `cameras[${i}].lens`);
    if (proj === 'fisheye') cam.fisheyeFov = num(c.fisheyeFov ?? 180, `cameras[${i}].fisheyeFov`);
    if (proj === 'equirect') { cam.width = cam.width > 2048 ? cam.width : 4096; cam.height = Math.round(cam.width / 2); }
    if (c.cubeSize) cam.cubeSize = Math.min(Math.max(Number(c.cubeSize) || 1024, 256), 2048);
    return cam;
  });
  return out;
}

function sha256(text) {
  return crypto.createHash('sha256').update(text, 'utf8').digest('hex').slice(0, 16);
}

function summarize(doc) {
  const terrain = (doc.objects || []).find((o) => o.shape === 'terrain');
  const refs = modelRefs(doc.objects);
  return {
    id: doc.id,
    name: doc.name,
    objects: (doc.objects || []).length,
    cameras: (doc.cameras || []).length,
    labels: [...new Set((doc.objects || []).map((o) => o.label || '未分类'))],
    models: refs.length ? refs : undefined,
    terrain: terrain
      ? { id: terrain.id, resolution: terrain.resolution, heightMin: Math.min(...terrain.heights), heightMax: Math.max(...terrain.heights) }
      : null,
  };
}

async function rawDoc(kind, id) {
  const dir = path.resolve(process.cwd(), 'data', kind === 'scene' ? 'scenes' : 'layouts');
  const text = await fs.readFile(path.join(dir, `${assertId(id)}.json`), 'utf8');
  return text;
}

async function resolveScene({ sceneId, layoutId }) {
  const scene = await readDoc('scene', assertId(sceneId));
  if (!scene) fail(`找不到场景 ${sceneId}`);
  const layout = layoutId ? await readDoc('layout', assertId(layoutId)) : null;
  return mergeSceneLayout(scene, layout);
}

async function pickCameras(merged, { cameraId, camera }) {
  if (camera) {
    const temp = validateScene({ objects: [], cameras: [{ ...camera, id: camera.id || 'temp' }] }, 'scene').cameras[0];
    return [temp];
  }
  if (!cameraId || cameraId === 'all') {
    if (merged.cameras.length) return merged.cameras;
    return [{ id: 'default', name: '默认机位', projection: 'perspective', position: [8, 6, 14], target: [0, 1.5, 0], fov: 55 }];
  }
  const one = merged.cameras.find((c) => c.id === cameraId);
  if (!one) fail(`找不到机位 ${cameraId}，可用：${merged.cameras.map((c) => c.id).join(', ')}`);
  return [one];
}

const handlers = {
  async studio_download({ sceneId, kind = 'scene', path: outPath }) {
    let id = sceneId;
    if (!id) {
      const list = await listDocs(kind);
      if (!list.length) fail('还没有任何场景');
      id = list[0].id;
    }
    const text = await rawDoc(kind, id);
    const version = sha256(text);
    const target = path.resolve(process.cwd(), outPath || `${id}.json`);
    await fs.mkdir(path.dirname(target), { recursive: true });
    await fs.writeFile(target, text, 'utf8');
    const doc = JSON.parse(text);
    return { ok: true, kind, id, path: target, bytes: Buffer.byteLength(text), version, summary: summarize(doc) };
  },

  async studio_upload({ path: filePath, kind, expectedVersion }) {
    const target = path.resolve(process.cwd(), filePath);
    let text;
    try {
      text = await fs.readFile(target, 'utf8');
    } catch {
      fail(`读不到文件：${target}`);
    }
    let doc;
    try {
      doc = JSON.parse(text);
    } catch (err) {
      fail(`JSON 解析失败：${err.message}`);
    }
    const guessedKind = kind || (doc.sceneId ? 'layout' : 'scene');
    const id = doc.id || path.basename(target, '.json');
    const current = await readDoc(guessedKind, assertId(id));
    const currentVersion = current ? sha256(await rawDoc(guessedKind, id)) : null;
    if (expectedVersion && currentVersion && expectedVersion !== currentVersion) {
      fail(`版本冲突：你下载的是 ${expectedVersion}，服务器现在是 ${currentVersion}。请重新 download 再改。`);
    }
    const validated = validateScene(doc, guessedKind);
    validated.id = assertId(id);
    const priorRound = current?.whiteModelAudit?.roundId;
    if (guessedKind === 'scene') validated.whiteModelAudit = {roundId: priorRound || crypto.randomUUID()};
    await writeDoc(guessedKind, validated.id, validated);
    const savedText = await rawDoc(guessedKind, validated.id);
    const version = sha256(savedText);
    const result = {
      ok: true,
      kind: guessedKind,
      id: validated.id,
      version,
      summary: summarize(validated),
    };
    if (guessedKind !== 'scene') return result;

    if (priorRound) {
      return {...result, selfReview: {sceneId: validated.id, version, roundId: priorRound, stage: 'self_check',
        instruction: '由原建模子代理回读该保存版本，按原审核意见逐条复拍核对，检查受影响的相邻区域和机位，提交最终版本、复拍证据、逐条自检及通过范围。发现缺项时保留待确认条件和影响范围。'}};
    }
    const instruction = [
      '请由本次建模子代理创建一个孙代理独立检查一轮，将回执中的场景编号、版本、《白模建模审核》正文、场地档案和建模范围交给它。',
      '请孙代理核对版本，自选互补机位用白模 MCP 拍照并打开截图，按审核提示词检查，回报场景编号、版本、结论、截图和问题依据。它只检查并报告。',
      '原建模子代理按意见修正、重交并复拍自检。涉及改动采用事实时，由物理世界责任人取得新依据或用户确认。按实际版本登记通过范围、待确认项、受影响用途和对应截图。',
      '无法创建孙代理或缺少必要资料时，记录待检查及原因。此回执确认文件保存成功。',
    ].join('\n');
    const prompt = await fs.readFile(SCENE_SELF_REVIEW_PROMPT, 'utf8').catch(() => null);
    return {
      ...result,
      selfReview: {
        sceneId: validated.id,
        version,
        roundId: validated.whiteModelAudit.roundId,
        stage: 'independent',
        instruction,
        ...(prompt?.trim()
          ? { prompt }
          : { promptUnavailable: '未读到正式提示词，请由建模子代理从项目文档读取《白模建模审核》正文，再与本次版本资料一并交给孙代理。' }),
      },
    };
  },

  async studio_models({ sceneId, layoutId, modelId, withGeometry }) {
    if (modelId) {
      const doc = loadModel(modelId);
      if (!doc) fail(`模型库里没有 ${modelId}`);
      const { positions, ...meta } = doc;
      const snapshot = meta.snapshot ? snapshotPath(modelId) : null;
      return {
        model: {
          ...meta,
          autoSummary: meta.autoSummary || autoSummaryOf(meta),
          snapshot,
        },
        ...(withGeometry ? { positions } : {}),
      };
    }
    const library = listModels();
    let refs = null;
    if (sceneId) {
      const merged = await resolveScene({ sceneId, layoutId });
      refs = modelRefs(merged.objects);
    }
    return {
      count: library.length,
      library: library.map((m) => ({
        ...m,
        snapshot: m.snapshot ? snapshotPath(m.id) : null,
      })),
      sceneRefs: refs,
      hint: '先看 snapshot 图片，再用 studio_model_update 写 description；没有快照的模型让它拍一张。',
    };
  },

  async studio_model_update({ modelId, name, label, type, facing, description, snapshot, width, height }) {
    const doc = loadModel(modelId);
    if (!doc) fail(`模型库里没有 ${modelId}`);
    const fields = {};
    if (name !== undefined) fields.name = String(name);
    if (label !== undefined) fields.label = String(label);
    if (type !== undefined) fields.type = String(type);
    if (facing !== undefined) fields.facing = Number(facing);
    if (description !== undefined) fields.description = String(description);
    const updated = updateModel(modelId, fields);
    let shot = null;
    if (snapshot) {
      const { snapshotModel } = await import('./lib/models.mjs');
      const r = await snapshotModel(modelId, {
        width: Number(width) || 640,
        height: Number(height) || 480,
      });
      shot = { path: r.path, bytes: r.bytes };
    }
    const final = loadModel(modelId);
    return {
      ok: true,
      model: {
        ...updated,
        positions: undefined,
        autoSummary: final.autoSummary || autoSummaryOf(final),
        snapshot: final.snapshot ? snapshotPath(modelId) : null,
      },
      ...(shot ? { snapshot: shot } : {}),
    };
  },

  async studio_render({ sceneId, layoutId, cameraId, camera, width, height, controls, depthMode, labelColors }) {
    const merged = await resolveScene({ sceneId, layoutId });
    const cams = await pickCameras(merged, { cameraId, camera });
    const { renderCameras, renderControls, renderLabelColors } = await import('./lib/renderer.mjs');
    const r = await renderCameras({ merged, cameras: cams, width: width || 1280, height: height || 720, outDir: shotsDir() });
    const wantControls = Array.isArray(controls) && controls.length > 0;
    const wantLabels = labelColors === 'category' || labelColors === 'object';
    const controlResults = {};
    const labelResults = {};
    if (wantControls) {
      for (const cam of cams) {
        controlResults[cam.id] = await renderControls({
          merged,
          camera: cam,
          width: width || cam.width || 1280,
          height: height || cam.height || 720,
          outDir: shotsDir(),
          controls,
          depthMode: depthMode || 'linear',
        });
      }
    }
    if (wantLabels) {
      for (const cam of cams) {
        labelResults[cam.id] = await renderLabelColors({
          merged,
          camera: cam,
          width: width || cam.width || 1280,
          height: height || cam.height || 720,
          outDir: shotsDir(),
          mode: labelColors,
          palette: merged.palette || null,
        });
      }
    }
    return {
      ok: true,
      shots: r.shots.map((s) => ({
        path: s.path,
        ms: s.ms,
        camera: { id: s.camera.id, name: s.camera.name, projection: s.camera.projection || 'perspective', width: s.camera.width, height: s.camera.height },
        labels: labelSummary(s.stats),
        description: describeImage(s.stats, { title: s.camera.name || s.camera.id, camera: s.camera }),
        controls: wantControls ? controlResults[s.camera.id]?.files : undefined,
        labelColors: wantLabels
          ? { path: labelResults[s.camera.id]?.path, legend: labelResults[s.camera.id]?.legend }
          : undefined,
      })),
    };
  },

  async studio_describe({ sceneId, layoutId, cameraId, camera }) {
    const merged = await resolveScene({ sceneId, layoutId });
    const cams = await pickCameras(merged, { cameraId, camera });
    const { renderCameras } = await import('./lib/renderer.mjs');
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
};

function send(msg) {
  process.stdout.write(`${JSON.stringify(msg)}\n`);
}

async function handle(msg) {
  const { id, method, params } = msg;
  if (method === 'initialize') {
    return send({
      jsonrpc: '2.0',
      id,
      result: {
        protocolVersion: params?.protocolVersion || '2025-06-18',
        capabilities: { tools: { listChanged: false } },
        serverInfo: { name: 'blockout-studio', version: VERSION },
      },
    });
  }
  if (method === 'notifications/initialized' || method === 'initialized') return;
  if (method === 'ping') return send({ jsonrpc: '2.0', id, result: {} });
  if (method === 'tools/list') return send({ jsonrpc: '2.0', id, result: { tools: TOOLS } });
  if (method === 'tools/call') {
    const name = params?.name;
    const args = params?.arguments || {};
    const fn = handlers[name];
    if (!fn) return send({ jsonrpc: '2.0', id, result: { content: [{ type: 'text', text: `未知工具 ${name}` }], isError: true } });
    try {
      const data = await fn(args);
      return send({ jsonrpc: '2.0', id, result: { content: [{ type: 'text', text: JSON.stringify(data, null, 2) }], isError: false } });
    } catch (err) {
      const detail = process.env.DEBUG ? `${err.message || err}\n${err.stack || ''}` : `出错：${err.message || err}`;
      return send({ jsonrpc: '2.0', id, result: { content: [{ type: 'text', text: detail }], isError: true } });
    }
  }
  if (id !== undefined) send({ jsonrpc: '2.0', id, error: { code: -32601, message: `不支持的方法 ${method}` } });
}

await seedIfEmpty();
const rl = readline.createInterface({ input: process.stdin });
let queue = Promise.resolve();
function enqueue(msg) {
  queue = queue.then(() => handle(msg).catch((err) => {
    if (msg?.id !== undefined) send({ jsonrpc: '2.0', id: msg.id, error: { code: -32603, message: String(err.message || err) } });
  }));
  return queue;
}
rl.on('line', (line) => {
  const text = line.trim();
  if (!text) return;
  let msg;
  try { msg = JSON.parse(text); } catch { return; }
  enqueue(msg);
});
