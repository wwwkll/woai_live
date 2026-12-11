// 首次启动时写入演示场景：一间教室、一处户外。
import { ensureDirs, readDoc, writeDoc } from './store.mjs';
import { editTerrain, ensureHeights } from './terrain.mjs';

/** 户外地形：平地起步，抬一座山、挖一个湖，再在表面染出湖与瀑布 */
function buildOutdoorTerrain() {
  const terrain = {
    id: 'terrain',
    name: '地形',
    label: '地形',
    shape: 'terrain',
    position: [0, 0, 0],
    size: [40, 1, 40],
    resolution: 48,
    color: '#b9c4a8',
  };
  ensureHeights(terrain);
  editTerrain(terrain, { op: 'raise', center: [0.5, 0.22], radius: 0.3, strength: 3.2 });
  editTerrain(terrain, { op: 'raise', center: [0.28, 0.28], radius: 0.16, strength: 1.4 });
  editTerrain(terrain, { op: 'lower', center: [0.32, 0.52], radius: 0.17, strength: 0.5 });
  editTerrain(terrain, { op: 'smooth', center: [0.5, 0.3], radius: 0.45, strength: 1 });
  return terrain;
}

/** 平地地形：默认高程全 0，需要时可在网页上继续塑形 */
function flatTerrain({ id, name, label, position, size, resolution = 24, color }) {
  const t = { id, name, label, shape: 'terrain', position, size, resolution, color };
  ensureHeights(t);
  return t;
}

/** 地形上的独立染色区：各自是一个对象，可单独选、单独改属性 */
function buildOutdoorPatches() {
  return [
    { id: 'patch-hill', name: '山', label: '山', shape: 'patch', terrainId: 'terrain', type: 'ellipse', center: [0.5, 0.22], radii: [0.3, 0.2], color: '#93a08a' },
    { id: 'patch-lake', name: '湖', label: '湖', shape: 'patch', terrainId: 'terrain', type: 'ellipse', center: [0.32, 0.52], radii: [0.16, 0.12], color: '#7fb6d9' },
    { id: 'patch-fall', name: '瀑布', label: '瀑布', shape: 'patch', terrainId: 'terrain', type: 'ellipse', center: [0.48, 0.34], radii: [0.028, 0.085], color: '#a9d8ef' },
  ];
}

export const SCENES = {
  classroom: {
    id: 'classroom',
    name: '教室基础场景',
    unit: 'meter',
    view: { position: [0, 1.7, -3.4], target: [0, 1.1, 3.0] },
    objects: [
      flatTerrain({ id: 'terrain', name: '地面', label: '地面', position: [0, 0, 0], size: [8, 1, 8.6], resolution: 24, color: '#cfd3d8' }),
      { id: 'wall-n', name: '北墙', label: '墙', shape: 'box', position: [0, 0, -4.3], size: [8, 3.4, 0.1], rotation: [0, 0, 0], color: '#e2e5ea' },
      { id: 'wall-s', name: '南墙', label: '墙', shape: 'box', position: [0, 0, 4.3], size: [8, 3.4, 0.1], rotation: [0, 0, 0], color: '#d8dce3' },
      { id: 'wall-w', name: '西墙', label: '墙', shape: 'box', position: [-4, 0, 0], size: [0.1, 3.4, 8.6], rotation: [0, 0, 0], color: '#d8dce3' },
      { id: 'wall-e', name: '东墙', label: '墙', shape: 'box', position: [4, 0, 0], size: [0.1, 3.4, 8.6], rotation: [0, 0, 0], color: '#e2e5ea' },
      { id: 'ceiling', name: '天花板', label: '天花板', shape: 'box', position: [0, 3.4, 0], size: [8, 0.1, 8.6], rotation: [0, 0, 0], color: '#eef0f3' },
      { id: 'board', name: '黑板', label: '黑板', shape: 'box', position: [0, 1.0, -4.2], size: [4.2, 1.2, 0.06], rotation: [0, 0, 0], color: '#5b6570' },
      { id: 'window-1', name: '窗一', label: '窗', shape: 'box', position: [3.9, 1.0, -2.4], size: [0.06, 1.4, 1.2], rotation: [0, 0, 0], color: '#a9c7e8' },
      { id: 'window-2', name: '窗二', label: '窗', shape: 'box', position: [3.9, 1.0, 0], size: [0.06, 1.4, 1.2], rotation: [0, 0, 0], color: '#a9c7e8' },
      { id: 'window-3', name: '窗三', label: '窗', shape: 'box', position: [3.9, 1.0, 2.4], size: [0.06, 1.4, 1.2], rotation: [0, 0, 0], color: '#a9c7e8' },
      { id: 'desk-1', name: '课桌一', label: '课桌', shape: 'box', position: [-2.2, 0, 1.4], size: [1.2, 0.75, 0.6], rotation: [0, 0, 0], color: '#b8a98f' },
      { id: 'desk-2', name: '课桌二', label: '课桌', shape: 'box', position: [0, 0, 1.4], size: [1.2, 0.75, 0.6], rotation: [0, 0, 0], color: '#b8a98f' },
      { id: 'desk-3', name: '课桌三', label: '课桌', shape: 'box', position: [2.2, 0, 1.4], size: [1.2, 0.75, 0.6], rotation: [0, 0, 0], color: '#b8a98f' },
      { id: 'desk-4', name: '课桌四', label: '课桌', shape: 'box', position: [-2.2, 0, 3.0], size: [1.2, 0.75, 0.6], rotation: [0, 0, 0], color: '#b8a98f' },
      { id: 'desk-5', name: '课桌五', label: '课桌', shape: 'box', position: [0, 0, 3.0], size: [1.2, 0.75, 0.6], rotation: [0, 0, 0], color: '#b8a98f' },
      { id: 'desk-6', name: '课桌六', label: '课桌', shape: 'box', position: [2.2, 0, 3.0], size: [1.2, 0.75, 0.6], rotation: [0, 0, 0], color: '#b8a98f' },
      { id: 'student-1', name: '主角', label: '人物', shape: 'billboard', position: [-0.9, 0, 1.0], size: [0.6, 1.7], rotation: [0, 0, 0], color: '#e05a5a' },
      { id: 'student-2', name: '配角', label: '人物', shape: 'billboard', position: [0.9, 0, 1.0], size: [0.6, 1.7], rotation: [0, 0, 0], color: '#5a7fe0' },
    ],
    cameras: [
      { id: 'cam-front', name: '讲台南望', position: [0, 1.7, -3.2], target: [0, 1.1, 3.0], fov: 60, width: 1280, height: 720 },
      { id: 'cam-back', name: '后排北望', position: [1.2, 1.65, 3.6], target: [-0.6, 1.3, -4.0], fov: 55, width: 1280, height: 720 },
      { id: 'cam-eye', name: '靠窗侧看', position: [3.2, 1.7, 1.0], target: [-1.0, 1.2, 1.6], fov: 50, width: 1280, height: 720 },
    ],
  },
  outdoor: {
    id: 'outdoor',
    name: '户外基础场景',
    unit: 'meter',
    view: { position: [6, 7, 18], target: [0, 1.5, -2] },
    objects: [
      buildOutdoorTerrain(),
      ...buildOutdoorPatches(),
      { id: 'house', name: '房子', label: '房子', shape: 'box', position: [7, 0, 3], size: [4, 3, 4], rotation: [0, 0, 0], color: '#d8cfc0' },
      { id: 'tree-1', name: '树一', label: '树林', shape: 'box', position: [-8, 0, 6], size: [1.4, 4.5, 1.4], rotation: [0, 0, 0], color: '#6f8a5b' },
      { id: 'tree-2', name: '树二', label: '树林', shape: 'box', position: [-6.5, 0, 8], size: [1.6, 5, 1.6], rotation: [0, 0, 0], color: '#6f8a5b' },
      { id: 'tree-3', name: '树三', label: '树林', shape: 'box', position: [-9.5, 0, 8.5], size: [1.5, 4.2, 1.5], rotation: [0, 0, 0], color: '#6f8a5b' },
      { id: 'tree-4', name: '树四', label: '树林', shape: 'box', position: [8.5, 0, -6], size: [1.5, 4.6, 1.5], rotation: [0, 0, 0], color: '#6f8a5b' },
      { id: 'hero', name: '主角', label: '人物', shape: 'billboard', position: [0, 0, 4], size: [0.6, 1.7], rotation: [0, 0, 0], color: '#e05a5a' },
      { id: 'cloud-1', name: '云', label: '云', shape: 'billboard', position: [-4, 18, -20], size: [8, 3], rotation: [0, 0, 0], color: '#eef2f6', snapToTerrain: false },
      { id: 'sun-1', name: '太阳', label: '太阳', shape: 'billboard', position: [12, 22, -26], size: [4, 4], rotation: [0, 0, 0], color: '#f7f1d8', snapToTerrain: false },
    ],
    cameras: [
      { id: 'cam-wide', name: '全景', position: [4, 6, 16], target: [0, 1.5, -2], fov: 55, width: 1280, height: 720 },
      { id: 'cam-hero', name: '人物中景', position: [1.2, 1.6, 9], target: [0, 1.2, 4], fov: 45, width: 1280, height: 720 },
      { id: 'cam-house', name: '朝房子', position: [-2, 2.2, 10], target: [7, 1.6, 3], fov: 50, width: 1280, height: 720 },
    ],
  },
};

export const LAYOUTS = {
  'classroom-a': {
    id: 'classroom-a',
    name: '教室 · 机位A（两人中排）',
    sceneId: 'classroom',
    objects: [
      { id: 'student-1', position: [-0.9, 0, 1.0] },
      { id: 'student-2', position: [0.9, 0, 1.0] },
    ],
    cameras: [
      { id: 'a-1', name: 'A1 讲台看后排', position: [0, 1.7, -3.2], target: [0, 1.1, 3.0], fov: 60, width: 1280, height: 720 },
      { id: 'a-2', name: 'A2 后排看讲台', position: [1.2, 1.65, 3.6], target: [-0.6, 1.3, -4.0], fov: 55, width: 1280, height: 720 },
      { id: 'a-360', name: 'A3 360 全景', projection: 'equirect', position: [0, 1.6, 1.0], width: 4096, height: 2048, cubeSize: 1024 },
    ],
  },
  'classroom-b': {
    id: 'classroom-b',
    name: '教室 · 机位B（两人靠窗）',
    sceneId: 'classroom',
    objects: [
      { id: 'student-1', position: [2.6, 0, 1.4] },
      { id: 'student-2', position: [2.6, 0, 0.2] },
    ],
    cameras: [
      { id: 'b-1', name: 'B1 靠窗侧看', position: [3.2, 1.7, 1.0], target: [-1.0, 1.2, 1.6], fov: 50, width: 1280, height: 720 },
      { id: 'b-2', name: 'B2 门口望进', position: [-3.4, 1.7, 3.6], target: [2.0, 1.1, 1.0], fov: 55, width: 1280, height: 720 },
    ],
  },
  'outdoor-a': {
    id: 'outdoor-a',
    name: '户外 · 全景与人物',
    sceneId: 'outdoor',
    objects: [{ id: 'hero', position: [0, 0, 4] }],
    cameras: [
      { id: 'o-1', name: 'O1 全景', position: [4, 6, 16], target: [0, 1.5, -2], fov: 55, width: 1280, height: 720 },
      { id: 'o-2', name: 'O2 人物中景', position: [1.2, 1.6, 9], target: [0, 1.2, 4], fov: 45, width: 1280, height: 720 },
      { id: 'o-360', name: 'O3 360 全景', projection: 'equirect', position: [0, 2.5, 0], width: 4096, height: 2048, cubeSize: 1024 },
      { id: 'o-fish', name: 'O4 鱼眼', projection: 'fisheye', position: [0, 2.2, 12], target: [0, 1.5, -2], width: 1200, height: 1200, cubeSize: 1024, fisheyeFov: 180 },
    ],
  },
};

export async function seedIfEmpty() {
  await ensureDirs();
  if (!(await readDoc('scene', 'classroom'))) await writeDoc('scene', 'classroom', SCENES.classroom);
  if (!(await readDoc('scene', 'outdoor'))) await writeDoc('scene', 'outdoor', SCENES.outdoor);
  for (const [id, doc] of Object.entries(LAYOUTS)) {
    if (!(await readDoc('layout', id))) await writeDoc('layout', id, doc);
  }
}
