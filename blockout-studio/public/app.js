import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { TransformControls } from 'three/addons/controls/TransformControls.js';
import { describeImage, labelSummary } from '/shared/describe.mjs';
import { ensureHeights, terrainRes, editTerrain, setRegion, removeRegion, regionAt, patchAt, terrainBounds } from '/shared/terrain-ops.mjs';
import { placed } from '/shared/placement.mjs';
import { surfaceYAt } from '/shared/terrain-ops.mjs';

// ---------- 视图 ----------
const canvas = document.getElementById('view');
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));

const viewScene = new THREE.Scene();
viewScene.background = new THREE.Color(0x1a1d22);

const editorCam = new THREE.PerspectiveCamera(55, 1, 0.05, 500);
editorCam.position.set(8, 6, 10);

const orbit = new OrbitControls(editorCam, canvas);
orbit.target.set(0, 1, 0);
orbit.enableDamping = true;

const hemi = new THREE.HemisphereLight(0xffffff, 0x444455, 1.1);
const sun = new THREE.DirectionalLight(0xffffff, 1.6);
sun.position.set(6, 10, 4);
viewScene.add(hemi, sun);

const grid = new THREE.GridHelper(40, 40, 0x3a4150, 0x2a2f38);
grid.position.y = 0.001;
viewScene.add(grid);

const root = new THREE.Group();
viewScene.add(root);

const transform = new TransformControls(editorCam, canvas);
const transformHelper = transform.getHelper();
viewScene.add(transformHelper);
transform.addEventListener('dragging-changed', (e) => { gizmoDragging = e.value; orbit.enabled = !e.value; });
transform.addEventListener('objectChange', onTransformChanged);

const raycaster = new THREE.Raycaster();
const pointer = new THREE.Vector2();

// 选中：优先选离得最近的非地形物件，避免一点点就选到铺满画面的地形
function pickObjectId() {
  const hits = raycastHits();
  if (!hits.length) return null;
  const solid = hits.find((h) => h.object.userData.shape !== 'terrain');
  return (solid || hits[0]).object.userData.objectId;
}

function raycastHits() {
  return raycaster.intersectObjects(root.children, false);
}

let gizmoDragging = false;
let pointerStart = null;
let suppressSelect = false;

// ---------- 状态 ----------
const state = {
  sceneDoc: null,
  layoutDoc: null,
  objects: [],
  cameras: [],
  selectedId: null,
  selectedCamId: null,
  meshes: new Map(),
};

const isHeadless = new URLSearchParams(location.search).has('headless');
if (isHeadless) document.body.classList.add('headless');

// ---------- 造物体 ----------
function makeMaterial(color) {
  return new THREE.MeshLambertMaterial({ color: new THREE.Color(color || '#cfd3d8') });
}

function buildTerrainGeo(obj) {
  ensureHeights(obj);
  const res = terrainRes(obj);
  const [w, , d] = obj.size || [20, 1, 20];
  const geo = new THREE.PlaneGeometry(w, d, res, res);
  geo.rotateX(-Math.PI / 2);
  const pos = geo.getAttribute('position');
  const colors = new Float32Array(pos.count * 3);
  const base = new THREE.Color(obj.color || '#b9c4a8');
  const patches = state.objects.filter((o) => o.shape === 'patch' && (!o.terrainId || o.terrainId === obj.id));
  for (let i = 0; i < pos.count; i++) {
    const ix = i % (res + 1);
    const iz = Math.floor(i / (res + 1));
    pos.setY(i, obj.heights[iz * (res + 1) + ix] || 0);
    const rg = patchAt(patches, ix / res, iz / res) || regionAt(obj, ix / res, iz / res);
    const c = rg ? new THREE.Color(rg.color) : base;
    colors[i * 3] = c.r;
    colors[i * 3 + 1] = c.g;
    colors[i * 3 + 2] = c.b;
  }
  geo.setAttribute('color', new THREE.BufferAttribute(colors, 3));
  geo.computeVertexNormals();
  return geo;
}

function makeMesh(obj) {
  let geo;
  let material;
  if (obj.shape === 'terrain') {
    geo = buildTerrainGeo(obj);
    material = new THREE.MeshLambertMaterial({ vertexColors: true });
  } else if (obj.shape === 'billboard') {
    const [w, h] = [obj.size?.[0] ?? 0.6, obj.size?.[1] ?? 1.7];
    geo = new THREE.PlaneGeometry(w, h);
    material = makeMaterial(obj.color);
  } else if (obj.shape === 'mesh') {
    geo = new THREE.BufferGeometry();
    geo.setAttribute('position', new THREE.Float32BufferAttribute(obj.positions || [], 3));
    const hasNormals = Array.isArray(obj.normals) && obj.normals.length === (obj.positions || []).length / 3;
    if (hasNormals) {
      const verts = obj.positions.length / 3;
      const per = new Float32Array(verts * 3);
      for (let t = 0; t < obj.normals.length / 3; t++) {
        for (let k = 0; k < 3; k++) {
          per[(t * 3 + k) * 3] = obj.normals[t * 3];
          per[(t * 3 + k) * 3 + 1] = obj.normals[t * 3 + 1];
          per[(t * 3 + k) * 3 + 2] = obj.normals[t * 3 + 2];
        }
      }
      geo.setAttribute('normal', new THREE.BufferAttribute(per, 3));
    } else geo.computeVertexNormals();
    material = new THREE.MeshLambertMaterial({ color: new THREE.Color(obj.color || '#d9d9d9'), side: THREE.DoubleSide, flatShading: !hasNormals });
  } else {
    const [w, h, d] = obj.size || [1, 1, 1];
    geo = new THREE.BoxGeometry(w, h, d);
    material = makeMaterial(obj.color);
  }
  const mesh = new THREE.Mesh(geo, material);
  const terrains = state.objects.filter((o) => o.shape === 'terrain');
  const fixed = placed(obj, terrains);
  mesh.position.set(fixed.position[0], fixed.position[1], fixed.position[2]);
  if (obj.shape === 'billboard') {
    const h = obj.size?.[1] ?? 1.7;
    mesh.position.y += h / 2;
    mesh.onBeforeRender = (r, s, camera) => { mesh.quaternion.copy(camera.quaternion); };
  } else if (obj.shape !== 'terrain' && obj.shape !== 'mesh') {
    const h = (obj.size || [1, 1, 1])[1];
    mesh.position.y += h / 2;
  }
  mesh.rotation.fromArray(obj.rotation || [0, 0, 0]);
  mesh.userData.objectId = obj.id;
  mesh.userData.baseSize = [...(obj.size || [1, 1, 1])];
  mesh.userData.shape = obj.shape || 'box';
  return mesh;
}

function rebuild() {
  for (const child of [...root.children]) root.remove(child);
  state.meshes.clear();
  for (const obj of state.objects) {
    if (obj.shape === 'patch') continue;
    const mesh = makeMesh(obj);
    root.add(mesh);
    state.meshes.set(obj.id, mesh);
  }
  select(state.selectedId);
}

// ---------- 选中与编辑 ----------
function findObject(id) { return state.objects.find((o) => o.id === id); }

function select(id) {
  state.selectedId = id;
  const mesh = id ? state.meshes.get(id) : null;
  if (mesh) transform.attach(mesh); else transform.detach();
  renderObjectList();
  renderSelPanel();
}

function onTransformChanged() {
  const mesh = transform.object;
  if (!mesh) return;
  const obj = findObject(mesh.userData.objectId);
  if (!obj) return;
  if (transform.getMode() === 'scale') {
    const base = mesh.userData.baseSize;
    const size = [base[0] * mesh.scale.x, base[1] * mesh.scale.y, base[2] * mesh.scale.z].map((v) => Number(v.toFixed(3)));
    obj.size = size;
    mesh.scale.set(1, 1, 1);
    const tmp = makeMesh(obj);
    mesh.geometry.dispose();
    mesh.geometry = tmp.geometry;
  }
  const yOffset = obj.shape === 'billboard' ? (obj.size?.[1] ?? 1.7) / 2 : obj.shape === 'terrain' ? 0 : (obj.size?.[1] ?? 1) / 2;
  const terrains = state.objects.filter((o) => o.shape === 'terrain');
  const ground = obj.snapToTerrain === false ? 0 : surfaceYAt(terrains, mesh.position.x, mesh.position.z);
  obj.position = [
    Number(mesh.position.x.toFixed(3)),
    Number((mesh.position.y - yOffset - ground).toFixed(3)),
    Number(mesh.position.z.toFixed(3)),
  ];
  obj.rotation = [mesh.rotation.x, mesh.rotation.y, mesh.rotation.z].map((v) => Number(v.toFixed(4)));
  renderSelPanel();
}

function updatePointer(e) {
  const rect = canvas.getBoundingClientRect();
  pointer.x = ((e.clientX - rect.left) / rect.width) * 2 - 1;
  pointer.y = -((e.clientY - rect.top) / rect.height) * 2 + 1;
  raycaster.setFromCamera(pointer, editorCam);
}

canvas.addEventListener('pointerdown', (e) => {
  // 正在拖动手柄、或点在手柄上时，不重新选物件，避免“拖 A 结果选中 B”。
  // 手柄里有一块不可见的大平面用于拖拽计算，必须排除，否则整屏都会被当成手柄。
  updatePointer(e);
  const gizmoHits = raycaster.intersectObject(transformHelper, true);
  const onGizmo = gizmoHits.some((h) => h.object.visible !== false && h.object.material?.visible !== false);
  if (gizmoDragging || onGizmo || transform.axis) {
    pointerStart = null;
    suppressSelect = true;
    return;
  }
  suppressSelect = false;
  pointerStart = { x: e.clientX, y: e.clientY };

  if (!brush.mode) return;

  const terrainObj = state.objects.find((o) => o.id === state.selectedId && o.shape === 'terrain');
  const mesh = terrainObj ? state.meshes.get(terrainObj.id) : null;
  if (!mesh) return;
  const hit = raycaster.intersectObject(mesh, false)[0];
  if (!hit) return;

  const [u, v] = terrainUv(terrainObj, hit.point);
  if (brush.mode === 'region') {
    const id = `patch-${Date.now().toString(36)}`;
    state.objects.push({
      id,
      name: brush.regionLabel || '区域',
      label: brush.regionLabel || '区域',
      shape: 'patch',
      terrainId: terrainObj.id,
      type: 'ellipse',
      center: [Number(u.toFixed(3)), Number(v.toFixed(3))],
      radii: [brush.radius, brush.radius],
      color: brush.regionColor || '#7fb6d9',
    });
    rebuild();
    select(id);
    return;
  }
  editTerrain(terrainObj, { op: brush.mode, center: [u, v], radius: brush.radius, strength: brush.strength });
  rebuild();
});

canvas.addEventListener('pointerup', (e) => {
  if (suppressSelect) { suppressSelect = false; pointerStart = null; return; }
  if (gizmoDragging || !pointerStart) { pointerStart = null; return; }
  const moved = Math.hypot(e.clientX - pointerStart.x, e.clientY - pointerStart.y);
  pointerStart = null;
  if (moved > 4) return; // 拖动视角或物件，不当作点选
  if (brush.mode) return;
  updatePointer(e);
  const id = pickObjectId();
  select(id);
});

window.addEventListener('keydown', (e) => {
  if (e.target instanceof HTMLInputElement || e.target instanceof HTMLSelectElement) return;
  if ((e.ctrlKey || e.metaKey) && (e.key === 'z' || e.key === 'Z')) {
    e.preventDefault();
    document.getElementById('btn-undo')?.click();
    return;
  }
  if (e.key === 'w' || e.key === 'W') transform.setMode('translate');
  if (e.key === 'e' || e.key === 'E') transform.setMode('rotate');
  if (e.key === 'r' || e.key === 'R') transform.setMode('scale');
  if ((e.key === 'Delete' || e.key === 'Backspace') && state.selectedId) {
    state.objects = state.objects.filter((o) => o.id !== state.selectedId);
    state.selectedId = null;
    rebuild();
  }
});

// ---------- 面板 ----------
const el = (id) => document.getElementById(id);

function renderObjectList() {
  const ul = el('object-list');
  ul.innerHTML = '';
  for (const obj of state.objects) {
    const li = document.createElement('li');
    li.className = obj.id === state.selectedId ? 'active' : '';
    li.innerHTML = `<span>${obj.name || obj.id}</span><span class="tag">${obj.label || ''}</span>`;
    li.onclick = () => select(obj.id);
    ul.appendChild(li);
  }
}

function numInput(value, onchange) {
  const i = document.createElement('input');
  i.type = 'number';
  i.step = '0.1';
  i.value = value;
  i.onchange = () => onchange(Number(i.value));
  return i;
}

function renderSelPanel() {
  const box = el('sel-panel');
  const obj = state.selectedId ? findObject(state.selectedId) : null;
  if (!obj) { box.className = 'muted'; box.textContent = '未选中'; return; }
  box.className = '';
  box.innerHTML = '';
  const mk = (labelText, input) => {
    const l = document.createElement('label');
    const s = document.createElement('span');
    s.textContent = labelText;
    l.append(s, input);
    box.appendChild(l);
  };
  const nameIn = document.createElement('input');
  nameIn.value = obj.name || '';
  nameIn.onchange = () => { obj.name = nameIn.value; renderObjectList(); };
  mk('名称', nameIn);

  const labelIn = document.createElement('input');
  labelIn.value = obj.label || '';
  labelIn.onchange = () => { obj.label = labelIn.value; renderObjectList(); };
  mk('标签', labelIn);

  [0, 1, 2].forEach((i) => {
    const inp = numInput(obj.position?.[i] ?? 0, (v) => {
      obj.position[i] = v;
      rebuild();
    });
    mk(i === 1 ? '高度' : ['位置X', '高度', '位置Z'][i], inp);
  });

  const snapRow = document.createElement('label');
  const snap = document.createElement('input');
  snap.type = 'checkbox';
  snap.checked = obj.snapToTerrain !== false;
  snap.onchange = () => {
    obj.snapToTerrain = snap.checked;
    rebuild();
  };
  const snapText = document.createElement('span');
  snapText.textContent = '吸附地形';
  snapRow.append(snapText, snap);
  box.appendChild(snapRow);
  if (obj.shape !== 'billboard') {
    [0, 1, 2].forEach((i) => {
      const inp = numInput(obj.size?.[i] ?? 1, (v) => {
        obj.size[i] = v;
        rebuild();
      });
      mk(['尺寸X', '尺寸Y', '尺寸Z'][i], inp);
    });
  }
  if (obj.shape === 'terrain') renderTerrainControls(box, obj);
  if (obj.shape === 'patch') renderPatchControls(box, obj);
}

function renderPatchControls(box, obj) {
  const hint = document.createElement('div');
  hint.className = 'muted';
  hint.textContent = '这是一块独立染色区：只改地表颜色，不新增面，可与地形分开选中和修改。';
  box.appendChild(hint);

  const color = document.createElement('input');
  color.type = 'color';
  color.value = obj.color || '#7fb6d9';
  color.onchange = () => {
    obj.color = color.value;
    rebuild();
  };
  const row = document.createElement('label');
  row.innerHTML = '<span>颜色</span>';
  row.appendChild(color);
  box.appendChild(row);

  const mkPair = (labelText, values, onChange) => {
    const l = document.createElement('label');
    l.innerHTML = `<span>${labelText}</span>`;
    values.forEach((v, i) => {
      const inp = numInput(v, (nv) => {
        onChange(i, nv);
        rebuild();
        renderSelPanel();
      });
      inp.step = '0.01';
      l.appendChild(inp);
    });
    box.appendChild(l);
  };
  mkPair('中心', obj.center || [0.5, 0.5], (i, v) => { obj.center[i] = v; });
  mkPair('半径', obj.radii || [0.1, 0.1], (i, v) => { obj.radii[i] = v; });

  const del = document.createElement('button');
  del.textContent = '删除这块';
  del.onclick = () => {
    state.objects = state.objects.filter((o) => o.id !== obj.id);
    state.selectedId = null;
    rebuild();
  };
  box.appendChild(del);
}

// ---------- 地形 ----------
const brush = { mode: null, radius: 0.15, strength: 1.2 };

function rebuildTerrain(obj) {
  const mesh = state.meshes.get(obj.id);
  if (!mesh) return;
  const geo = buildTerrainGeo(obj);
  mesh.geometry.dispose();
  mesh.geometry = geo;
}

function terrainUv(obj, point) {
  const [w, , d] = obj.size || [20, 1, 20];
  const p = obj.position || [0, 0, 0];
  return [(point.x - p[0] + w / 2) / w, (point.z - p[2] + d / 2) / d];
}

function renderTerrainControls(box, obj) {
  ensureHeights(obj);
  const bounds = terrainBounds(obj);
  const info = document.createElement('div');
  info.className = 'muted';
  info.textContent = `地形：${obj.resolution}×${obj.resolution} 格，高程 ${bounds.min.toFixed(1)} 到 ${bounds.max.toFixed(1)} 米`;
  box.appendChild(info);

  const hint = document.createElement('div');
  hint.className = 'muted';
  hint.textContent = brush.mode ? '在地形上点一下生效' : '选一个地形工具，然后在地形上点';
  box.appendChild(hint);

  const ops = [['raise', '抬高'], ['lower', '挖低'], ['flatten', '抹平'], ['smooth', '平滑']];
  const row = document.createElement('div');
  row.className = 'row';
  for (const [op, text] of ops) {
    const b = document.createElement('button');
    b.textContent = text;
    b.style.textDecoration = brush.mode === op ? 'underline' : 'none';
    b.onclick = () => {
      brush.mode = brush.mode === op ? null : op;
      renderSelPanel();
    };
    row.appendChild(b);
  }
  box.appendChild(row);

  const radius = numInput(brush.radius, (v) => { brush.radius = v; });
  const strength = numInput(brush.strength, (v) => { brush.strength = v; });
  const r1 = document.createElement('label');
  r1.innerHTML = '<span>半径</span>';
  r1.appendChild(radius);
  const r2 = document.createElement('label');
  r2.innerHTML = '<span>强度</span>';
  r2.appendChild(strength);
  box.append(r1, r2);

  const sep = document.createElement('div');
  sep.className = 'muted';
  sep.textContent = '染色区（只改颜色，不加面）';
  box.appendChild(sep);

  const list = document.createElement('div');
  for (const rg of obj.regions || []) {
    const line = document.createElement('div');
    line.className = 'row';
    const name = document.createElement('span');
    name.textContent = `● ${rg.label || '未命名'}`;
    name.style.color = rg.color || '#fff';
    const del = document.createElement('button');
    del.textContent = '删';
    del.onclick = () => { removeRegion(obj, rg.id); rebuildTerrain(obj); renderSelPanel(); };
    line.append(name, del);
    list.appendChild(line);
  }
  box.appendChild(list);

  const labelIn = document.createElement('input');
  labelIn.value = '湖';
  labelIn.placeholder = '标签，如 湖 / 瀑布';
  const colorIn = document.createElement('input');
  colorIn.value = '#7fb6d9';
  colorIn.placeholder = '#7fb6d9';
  const add = document.createElement('button');
  add.textContent = '在地形上点一块';
  add.onclick = () => {
    brush.mode = 'region';
    brush.regionLabel = labelIn.value || '湖';
    brush.regionColor = colorIn.value || '#7fb6d9';
    renderSelPanel();
  };
  box.append(labelIn, colorIn, add);
}

function renderCameraList() {
  const ul = el('camera-list');
  ul.innerHTML = '';
  for (const cam of state.cameras) {
    const proj = cam.projection || 'perspective';
    const tag = proj === 'equirect' ? '360' : proj === 'fisheye' ? '鱼眼' : cam.lens ? `${cam.lens}mm` : `${cam.fov ?? 55}°`;
    const li = document.createElement('li');
    li.className = cam.id === state.selectedCamId ? 'active' : '';
    li.innerHTML = `<span>${cam.name || cam.id}</span><span class="tag">${tag}</span>`;
    li.onclick = () => { state.selectedCamId = cam.id; renderCameraList(); renderCamPanel(); };
    ul.appendChild(li);
  }
}

function renderCamPanel() {
  const box = el('cam-panel');
  const cam = state.cameras.find((c) => c.id === state.selectedCamId);
  if (!cam) { box.className = 'muted'; box.textContent = '未选机位'; return; }
  box.className = '';
  box.innerHTML = '';

  const projRow = document.createElement('label');
  projRow.innerHTML = '<span>投影</span>';
  const proj = document.createElement('select');
  proj.innerHTML = [
    ['perspective', '透视'],
    ['equirect', '360 全景'],
    ['fisheye', '鱼眼'],
  ].map(([v, t]) => `<option value="${v}">${t}</option>`).join('');
  proj.value = cam.projection || 'perspective';
  proj.onchange = () => {
    cam.projection = proj.value;
    if (cam.projection === 'equirect' && !cam.width) { cam.width = 4096; cam.height = 2048; }
    if (cam.projection === 'fisheye' && !cam.width) { cam.width = 1024; cam.height = 1024; }
    renderCamPanel();
    renderCameraList();
  };
  projRow.appendChild(proj);
  box.appendChild(projRow);

  if ((cam.projection || 'perspective') === 'perspective') {
    const lens = document.createElement('input');
    lens.type = 'number';
    lens.value = cam.lens ?? '';
    lens.placeholder = '毫米焦距（可选）';
    lens.onchange = () => {
      if (lens.value) { cam.lens = Number(lens.value); delete cam.fov; }
      else { delete cam.lens; cam.fov = cam.fov ?? 55; }
      renderCameraList();
    };
    const fov = document.createElement('input');
    fov.type = 'number';
    fov.value = cam.fov ?? 55;
    fov.onchange = () => {
      cam.fov = Number(fov.value);
      delete cam.lens;
      renderCameraList();
    };
    const row = document.createElement('div');
    row.className = 'row';
    const l1 = document.createElement('label');
    l1.innerHTML = '<span>焦距</span>';
    l1.appendChild(lens);
    const l2 = document.createElement('label');
    l2.innerHTML = '<span>视角</span>';
    l2.appendChild(fov);
    row.append(l1, l2);
    box.appendChild(row);
  }

  if ((cam.projection || 'perspective') === 'fisheye') {
    const fis = document.createElement('input');
    fis.type = 'number';
    fis.value = cam.fisheyeFov ?? 180;
    fis.onchange = () => { cam.fisheyeFov = Number(fis.value); };
    const l = document.createElement('label');
    l.innerHTML = '<span>鱼眼视角</span>';
    l.appendChild(fis);
    box.appendChild(l);
  }

  const wIn = document.createElement('input');
  wIn.type = 'number';
  wIn.value = cam.width || 1280;
  wIn.onchange = () => { cam.width = Number(wIn.value); };
  const hIn = document.createElement('input');
  hIn.type = 'number';
  hIn.value = cam.height || 720;
  hIn.onchange = () => { cam.height = Number(hIn.value); };
  const sizeRow = document.createElement('div');
  sizeRow.className = 'row';
  const wl = document.createElement('label');
  wl.innerHTML = '<span>宽</span>';
  wl.appendChild(wIn);
  const hl = document.createElement('label');
  hl.innerHTML = '<span>高</span>';
  hl.appendChild(hIn);
  sizeRow.append(wl, hl);
  box.appendChild(sizeRow);

  const del = document.createElement('button');
  del.textContent = '删除机位';
  del.onclick = () => {
    state.cameras = state.cameras.filter((c) => c.id !== cam.id);
    state.selectedCamId = null;
    renderCameraList();
    renderCamPanel();
  };
  box.appendChild(del);
}

// ---------- 出图 ----------
const MAX_DEPTH = 120;
const PALETTE_N = 5;

function paletteBytes(i) {
  return [40 + 50 * (i % PALETTE_N), 40 + 50 * (Math.floor(i / PALETTE_N) % PALETTE_N), 40 + 50 * (Math.floor(i / (PALETTE_N * PALETTE_N)) % PALETTE_N)];
}

function makeCamera(spec, w, h) {
  const cam = new THREE.PerspectiveCamera(spec.fov ?? 55, w / h, 0.05, 500);
  cam.position.fromArray(spec.position || [8, 6, 10]);
  cam.lookAt(new THREE.Vector3().fromArray(spec.target || [0, 1, 0]));
  cam.updateMatrixWorld(true);
  return cam;
}

function flipToCanvas(buf, w, h) {
  const cv = document.createElement('canvas');
  cv.width = w; cv.height = h;
  const ctx = cv.getContext('2d');
  const img = ctx.createImageData(w, h);
  for (let y = 0; y < h; y++) {
    const src = (h - 1 - y) * w * 4;
    img.data.set(buf.subarray(src, src + w * 4), y * w * 4);
  }
  ctx.putImageData(img, 0, 0);
  return cv;
}

function captureColor(cam, w, h) {
  const rt = new THREE.WebGLRenderTarget(w, h, { depthBuffer: true });
  renderer.setRenderTarget(rt);
  renderer.setClearAlpha(1);
  viewScene.background = null;
  viewScene.background = new THREE.Color(0x1a1d22);
  grid.visible = false;
  transformHelper.visible = false;
  renderer.render(viewScene, cam);
  const buf = new Uint8Array(w * h * 4);
  renderer.readRenderTargetPixels(rt, 0, 0, w, h, buf);
  renderer.setRenderTarget(null);
  grid.visible = true;
  transformHelper.visible = true;
  rt.dispose();
  const cv = flipToCanvas(buf, w, h);
  return cv.toDataURL('image/png');
}

function captureLabels(cam, w, h) {
  const labels = [...new Set(state.objects.map((o) => o.label || '未分类'))];
  const labelIndex = new Map(labels.map((name, i) => [name, i]));
  const originalMat = new Map();
  const mats = labels.map((_, i) => {
    const [r, g, b] = paletteBytes(i);
    return new THREE.ShaderMaterial({
      uniforms: { uColor: { value: new THREE.Vector3(r / 255, g / 255, b / 255) }, uMaxDepth: { value: MAX_DEPTH } },
      vertexShader: `varying float vDepth; void main(){ vec4 mv = modelViewMatrix * vec4(position,1.0); vDepth = -mv.z; gl_Position = projectionMatrix * mv; }`,
      fragmentShader: `uniform vec3 uColor; uniform float uMaxDepth; varying float vDepth;
        void main(){ float t = clamp(vDepth / uMaxDepth, 0.0, 1.0); gl_FragColor = vec4(uColor, 0.012 + 0.988 * t); }`,
      toneMapped: false,
    });
  });

  for (const obj of state.objects) {
    const mesh = state.meshes.get(obj.id);
    const i = labelIndex.get(obj.label || '未分类');
    originalMat.set(obj.id, mesh.material);
    mesh.material = mats[i];
  }

  const rt = new THREE.WebGLRenderTarget(w, h, { depthBuffer: true, format: THREE.RGBAFormat });
  rt.texture.colorSpace = THREE.NoColorSpace;
  const prevAlpha = renderer.getClearAlpha();
  renderer.setRenderTarget(rt);
  renderer.setClearAlpha(0);
  const prevBg = viewScene.background;
  viewScene.background = null;
  grid.visible = false;
  transformHelper.visible = false;
  renderer.render(viewScene, cam);
  const buf = new Uint8Array(w * h * 4);
  renderer.readRenderTargetPixels(rt, 0, 0, w, h, buf);
  renderer.setRenderTarget(null);
  renderer.setClearAlpha(prevAlpha);
  viewScene.background = prevBg;
  grid.visible = true;
  transformHelper.visible = true;

  for (const obj of state.objects) {
    const mesh = state.meshes.get(obj.id);
    mesh.material = originalMat.get(obj.id);
  }
  mats.forEach((m) => m.dispose());
  rt.dispose();

  // 统计
  const pal = labels.map((_, i) => paletteBytes(i));
  const acc = new Map();
  let total = 0;
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const p = (y * w + x) * 4;
      const a = buf[p + 3];
      if (a < 3) continue;
      total++;
      const r = buf[p], g = buf[p + 1], b = buf[p + 2];
      let best = 0, bestD = Infinity;
      for (let i = 0; i < pal.length; i++) {
        const dr = r - pal[i][0], dg = g - pal[i][1], db = b - pal[i][2];
        const d = dr * dr + dg * dg + db * db;
        if (d < bestD) { bestD = d; best = i; }
      }
      const sy = h - 1 - y;
      const depth = ((a / 255) - 0.012) / 0.988 * MAX_DEPTH;
      let e = acc.get(best);
      if (!e) { e = { pixels: 0, x0: 1e9, y0: 1e9, x1: -1, y1: -1, sx: 0, sy: 0, sd: 0 }; acc.set(best, e); }
      e.pixels++;
      e.x0 = Math.min(e.x0, x); e.x1 = Math.max(e.x1, x);
      e.y0 = Math.min(e.y0, sy); e.y1 = Math.max(e.y1, sy);
      e.sx += x; e.sy += sy; e.sd += depth;
    }
  }

  const out = [...acc.entries()].map(([i, e]) => ({
    name: labels[i],
    pixels: e.pixels,
    coverage: e.pixels / (w * h),
    bbox: [e.x0, e.y0, e.x1, e.y1],
    centerX: e.sx / e.pixels,
    centerY: e.sy / e.pixels,
    meanDepth: e.sd / e.pixels,
  })).sort((a, b) => b.coverage - a.coverage);

  return { width: w, height: h, covered: total / (w * h), labels: out };
}

async function shoot(camSpec, opts = {}) {
  const w = camSpec.width || 1280;
  const h = camSpec.height || 720;
  const cam = makeCamera(camSpec, w, h);
  const dataUrl = captureColor(cam, w, h);
  const stats = opts.withLabels === false ? null : captureLabels(cam, w, h);
  return { dataUrl, stats, camera: { ...camSpec, width: w, height: h } };
}

// ---------- 数据接续 ----------
async function fetchJSON(url, opts) {
  const res = await fetch(url, opts);
  if (!res.ok) throw new Error(`${url} ${res.status}`);
  return res.json();
}

async function loadScene(sceneId, layoutId) {
  state.sceneDoc = sceneId ? await fetchJSON(`/api/scenes/${sceneId}`) : null;
  state.layoutDoc = layoutId ? await fetchJSON(`/api/layouts/${layoutId}`) : null;
  const merged = mergeDocs(state.sceneDoc, state.layoutDoc);
  await resolveModelGeometry(merged.objects);
  state.objects = merged.objects;
  state.cameras = merged.cameras;
  state.selectedId = null;
  state.selectedCamId = state.cameras[0]?.id || null;
  if (state.sceneDoc?.view) {
    const v = state.sceneDoc.view;
    editorCam.position.fromArray(v.position || [0, 1.7, 0]);
    orbit.target.fromArray(v.target || [0, 1, 0]);
    orbit.update();
  }
  rebuild();
  renderCameraList();
  renderCamPanel();
  renderPalettePanel();
}

// 场景里只存模型引用，几何在模型库里，打开时按需取一次
async function resolveModelGeometry(objects) {
  const need = objects.filter((o) => o.shape === 'mesh' && o.modelId && !Array.isArray(o.positions));
  await Promise.all(need.map(async (o) => {
    try {
      const m = await fetchJSON(`/api/models/${encodeURIComponent(o.modelId)}?geometry=1`);
      o.positions = m.positions;
      o.name = o.name || m.name;
    } catch {
      console.warn('模型加载失败', o.modelId);
    }
  }));
}

// 保存时不要把模型几何写进场景/摆位：只留引用
function sanitizeObjects(objects) {
  return objects.map((o) => {
    if (o.shape === 'mesh' && o.modelId && Array.isArray(o.positions)) {
      const { positions, ...rest } = o;
      return rest;
    }
    return o;
  });
}

function categories() {
  const set = new Set();
  for (const o of state.objects) {
    if (o.shape === 'patch') set.add(o.label || '区域');
    else set.add(o.label || '未分类');
  }
  return [...set];
}

async function saveScenePalette() {
  if (!state.sceneDoc) return;
  const doc = { ...state.sceneDoc, objects: sanitizeObjects(state.sceneDoc.objects || []) };
  await fetchJSON(`/api/scenes/${doc.id}`, {
    method: 'PUT',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(doc),
  });
}

function renderPalettePanel() {
  const box = el('palette-panel');
  if (!box) return;
  box.innerHTML = '';
  const palette = state.sceneDoc?.palette || {};
  const hint = document.createElement('div');
  hint.className = 'muted';
  hint.textContent = '分类颜色：改这里就固定下来，留空自动配色';
  box.appendChild(hint);
  for (const label of categories()) {
    const row = document.createElement('label');
    const span = document.createElement('span');
    span.textContent = label;
    const input = document.createElement('input');
    input.type = 'color';
    input.value = palette[label] || '#808080';
    input.title = palette[label] ? '已固定' : '未固定（当前为自动配色，改一下就固定）';
    input.onchange = async () => {
      state.sceneDoc = state.sceneDoc || { id: 'scene', objects: [], cameras: [] };
      state.sceneDoc.palette = { ...(state.sceneDoc.palette || {}), [label]: input.value };
      await saveScenePalette();
      renderPalettePanel();
    };
    row.append(span, input);
    box.appendChild(row);
  }
  const reset = document.createElement('button');
  reset.textContent = '恢复自动配色';
  reset.onclick = async () => {
    if (state.sceneDoc) state.sceneDoc.palette = {};
    await saveScenePalette();
    renderPalettePanel();
  };
  box.appendChild(reset);
}

function mergeDocs(sceneDoc, layoutDoc) {  const objects = [...(sceneDoc?.objects || [])];
  for (const o of layoutDoc?.objects || []) {
    const i = objects.findIndex((x) => x.id === o.id);
    if (i >= 0) objects[i] = { ...objects[i], ...o };
    else objects.push(o);
  }
  const cameras = [...(layoutDoc?.cameras || [])];
  if (!cameras.length) cameras.push(...(sceneDoc?.cameras || []));
  return { objects, cameras };
}

async function save() {
  if (state.layoutDoc) {
    state.layoutDoc.objects = sanitizeObjects(state.objects);
    state.layoutDoc.cameras = state.cameras;
    await fetchJSON(`/api/layouts/${state.layoutDoc.id}`, {
      method: 'PUT',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(state.layoutDoc),
    });
  }
  if (!state.layoutDoc && state.sceneDoc) {
    state.sceneDoc.objects = sanitizeObjects(state.objects);
    state.sceneDoc.cameras = state.cameras;
    await fetchJSON(`/api/scenes/${state.sceneDoc.id}`, {
      method: 'PUT',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(state.sceneDoc),
    });
  }
}

// ---------- 对外 API（无头渲染与测试用） ----------
window.__studio = {
  ready: false,
  listCameras: () => state.cameras,
  getObjects: () => state.objects,
  setCameras: (cams) => { state.cameras = cams; renderCameraList(); },
  setObjects: (objs) => { state.objects = objs; rebuild(); renderCameraList(); },
  loadScene,
  shoot: (camSpec, opts) => shoot(camSpec, opts),
  // 仅测试用
  debug: () => ({ selectedId: state.selectedId, hasPointerStart: Boolean(pointerStart), suppressSelect, brushMode: brush.mode }),
  setAxis: (axis) => { transform.axis = axis; },
  // 仅测试用：把物件中心投影成画布坐标
  project: (id) => {
    const mesh = state.meshes.get(id);
    if (!mesh) return null;
    const p = mesh.position.clone();
    p.project(editorCam);
    const rect = canvas.getBoundingClientRect();
    return { x: rect.x + ((p.x + 1) / 2) * rect.width, y: rect.y + ((1 - p.y) / 2) * rect.height };
  },
  describe: (stats, camera) => describeImage(stats, { title: '白模', camera }),
  summary: (stats) => labelSummary(stats),
};

// ---------- 启动 ----------
const params = new URLSearchParams(location.search);
const sceneId = params.get('scene');
const layoutId = params.get('layout');

async function boot() {
  const [scenes, layouts] = await Promise.all([fetchJSON('/api/scenes'), fetchJSON('/api/layouts')]);
  const sceneSel = el('scene-select');
  const layoutSel = el('layout-select');
  sceneSel.innerHTML = scenes.map((s) => `<option value="${s.id}">${s.name}</option>`).join('');
  layoutSel.innerHTML = '<option value="">（不套摆位）</option>' + layouts.map((l) => `<option value="${l.id}">${l.name}</option>`).join('');
  if (sceneId) sceneSel.value = sceneId;
  if (layoutId) layoutSel.value = layoutId;
  await loadScene(sceneSel.value, layoutSel.value || null);

  sceneSel.onchange = () => loadScene(sceneSel.value, layoutSel.value || null);
  layoutSel.onchange = () => loadScene(sceneSel.value, layoutSel.value || null);

  el('btn-reload').onclick = () => loadScene(sceneSel.value, layoutSel.value || null);
  el('btn-undo').onclick = async () => {
    const target = state.layoutDoc ? 'layout' : 'scene';
    const id = state.layoutDoc?.id || state.sceneDoc?.id;
    if (!id) return;
    try {
      await fetchJSON('/api/undo', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ target, id }),
      });
      await loadScene(sceneSel.value, layoutSel.value || null);
      el('shot-info').textContent = '已撤销上一步';
    } catch (err) {
      el('shot-info').textContent = '没有可撤销的修改';
    }
  };
  el('btn-save').onclick = async () => { await save(); el('shot-info').textContent = '已保存'; };

  el('btn-add').onclick = () => {
    const shape = el('add-shape').value;
    const defaults = {
      box: { size: [1, 1, 1], label: '盒子' },
      billboard: { size: [0.6, 1.7], label: '人物' },
      terrain: { size: [20, 1.5, 20], label: '地面' },
    }[shape];
    const id = `obj-${Date.now().toString(36)}`;
    state.objects.push({
      id, name: `${defaults.label}-${state.objects.length + 1}`, label: defaults.label,
      shape, position: [0, 0, 0], size: defaults.size, rotation: [0, 0, 0], color: '#cfd3d8',
    });
    rebuild();
    select(id);
  };

  el('btn-addcam').onclick = () => {
    const spec = {
      id: `cam-${Date.now().toString(36)}`,
      name: `机位 ${state.cameras.length + 1}`,
      position: editorCam.position.toArray().map((v) => Number(v.toFixed(2))),
      target: orbit.target.toArray().map((v) => Number(v.toFixed(2))),
      fov: Math.round(editorCam.fov),
      width: 1280,
      height: 720,
    };
    state.cameras.push(spec);
    state.selectedCamId = spec.id;
    renderCameraList();
    renderCamPanel();
  };

  // 出图走服务端的纯 CPU 渲染：没有界面、没有坐标轴、没有网格，只有模型本身，
  // 并且与 MCP 出图完全一致（支持全景、鱼眼、标签）。
  async function serverShot(cam, opts = {}) {
    const res = await fetchJSON('/api/render', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({
        merged: { id: state.sceneDoc?.id || 'scene', objects: state.objects, cameras: state.cameras, lighting: state.sceneDoc?.lighting, palette: state.sceneDoc?.palette },
        cameras: [cam],
        inline: true,
        labelColors: opts.labelColors || undefined,
      }),
    });
    return res.shots[0];
  }

  el('btn-shot').onclick = async () => {
    const cam = state.cameras.find((c) => c.id === state.selectedCamId) || {
      position: editorCam.position.toArray(), target: orbit.target.toArray(), fov: editorCam.fov, width: 1280, height: 720,
    };
    const wantLabels = el('chk-labels').checked;
    const mode = el('label-mode').value;
    el('shot-info').textContent = '出图中…';
    const r = await serverShot(cam, { labelColors: wantLabels ? mode : null });
    const img = el('preview');
    img.src = r.dataUrl;
    img.style.display = 'block';
    const li = el('preview-labels');
    if (wantLabels && r.labelColors?.dataUrl) {
      li.src = r.labelColors.dataUrl;
      li.style.display = 'block';
      const legend = r.labelColors.legend.map((l) => `${l.color} ${l.name}（${l.label}）${l.coverage}%`).join('\n');
      el('describe-out').textContent = `颜色对照：\n${legend}`;
    } else {
      li.style.display = 'none';
    }
    el('shot-info').textContent = `${r.camera.width}×${r.camera.height}，只有模型，可右键另存`;
    const a = document.createElement('a');
    a.href = r.dataUrl;
    a.download = r.name || `shot-${Date.now()}.png`;
    a.click();
  };

  el('btn-describe').onclick = async () => {
    const cam = state.cameras.find((c) => c.id === state.selectedCamId) || {
      position: editorCam.position.toArray(), target: orbit.target.toArray(), fov: editorCam.fov, width: 1280, height: 720,
    };
    el('describe-out').textContent = '计算标签中…';
    const r = await serverShot(cam);
    el('describe-out').textContent = describeImage(r.stats, { title: cam.name || '当前视角', camera: { ...cam, width: r.stats.width, height: r.stats.height } });
  };

  resize();
  window.__studio.ready = true;
  window.__studioReady = true;
}

function resize() {
  const w = canvas.clientWidth || window.innerWidth;
  const h = canvas.clientHeight || window.innerHeight;
  renderer.setSize(w, h, false);
  editorCam.aspect = w / h;
  editorCam.updateProjectionMatrix();
}

window.addEventListener('resize', resize);

function animate() {
  requestAnimationFrame(animate);
  orbit.update();
  renderer.setRenderTarget(null);
  renderer.render(viewScene, editorCam);
}

resize();
animate();
boot().catch((err) => {
  console.error(err);
  window.__studioError = String(err);
});
