// 地形编辑的纯函数：浏览器与 Node 共用。
// 只改高程与表面颜色，不切割网格、不做布尔运算，因此不会产生重叠面与闪面。

export const TERRAIN_DEFAULT_RES = 32;

export function terrainRes(obj) {
  return Math.min(Math.max(obj.resolution || TERRAIN_DEFAULT_RES, 4), 96);
}

export function ensureHeights(obj) {
  const res = terrainRes(obj);
  const n = (res + 1) * (res + 1);
  if (!Array.isArray(obj.heights) || obj.heights.length !== n) {
    obj.heights = new Array(n).fill(0);
  }
  obj.resolution = res;
  obj.regions = obj.regions || [];
  return obj;
}

function smoothFalloff(t) {
  if (t >= 1) return 0;
  const x = 1 - t;
  return 0.5 - 0.5 * Math.cos(Math.PI * x);
}

export function pointInPoly(u, v, pts) {
  let inside = false;
  for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) {
    const [ui, vi] = pts[i];
    const [uj, vj] = pts[j];
    if ((vi > v) !== (vj > v) && u < ((uj - ui) * (v - vi)) / (vj - vi) + ui) inside = !inside;
  }
  return inside;
}

export function regionAt(obj, u, v) {
  let hit = null;
  for (const rg of obj.regions || []) {
    if (!rg.type || rg.type === 'ellipse') {
      const [cu, cv] = rg.center || [0.5, 0.5];
      const [ru, rv] = rg.radii || [0.2, 0.2];
      const du = (u - cu) / (ru || 1e-6);
      const dv = (v - cv) / (rv || 1e-6);
      if (du * du + dv * dv <= 1) hit = rg;
    } else if (rg.type === 'polygon') {
      if (pointInPoly(u, v, rg.points || [])) hit = rg;
    }
  }
  return hit;
}

/** 染色区现在是一等对象（shape=patch），按地形 id 挂在地形上 */
export function patchAt(patches, u, v) {
  let hit = null;
  for (const p of patches || []) {
    if (!p.type || p.type === 'ellipse') {
      const [cu, cv] = p.center || [0.5, 0.5];
      const [ru, rv] = p.radii || [0.2, 0.2];
      const du = (u - cu) / (ru || 1e-6);
      const dv = (v - cv) / (rv || 1e-6);
      if (du * du + dv * dv <= 1) hit = p;
    } else if (p.type === 'polygon') {
      if (pointInPoly(u, v, p.points || [])) hit = p;
    }
  }
  return hit;
}

/**
 * 圆形区域编辑高程。
 * @param {object} obj 地形物件
 * @param {object} opt { center:[u,v], radius, strength, op:'raise'|'lower'|'flatten'|'smooth' }
 */
export function editTerrain(obj, opt) {
  ensureHeights(obj);
  const res = obj.resolution;
  const [cu, cv] = opt.center || [0.5, 0.5];
  const radius = Math.max(0.01, opt.radius ?? 0.2);
  const strength = opt.strength ?? 1;
  const op = opt.op || 'raise';
  const src = obj.heights.slice();
  const idx = (ix, iz) => iz * (res + 1) + ix;
  let touched = 0;

  for (let iz = 0; iz <= res; iz++) {
    for (let ix = 0; ix <= res; ix++) {
      const dist = Math.hypot(ix / res - cu, iz / res - cv) / radius;
      if (dist >= 1) continue;
      const w = smoothFalloff(dist);
      const i = idx(ix, iz);
      if (op === 'raise') obj.heights[i] = src[i] + strength * w;
      else if (op === 'lower') obj.heights[i] = src[i] - strength * w;
      else if (op === 'flatten') obj.heights[i] = src[i] * (1 - w) + strength * w;
      else if (op === 'smooth') {
        let sum = 0;
        let count = 0;
        for (let dz = -1; dz <= 1; dz++) {
          for (let dx = -1; dx <= 1; dx++) {
            const nx = ix + dx;
            const nz = iz + dz;
            if (nx < 0 || nz < 0 || nx > res || nz > res) continue;
            sum += src[idx(nx, nz)];
            count++;
          }
        }
        obj.heights[i] = src[i] * (1 - w) + (sum / count) * w;
      }
      touched++;
    }
  }
  obj.heights = obj.heights.map((h) => Number(h.toFixed(4)));
  return { touched, vertices: obj.heights.length };
}

export function setRegion(obj, region) {
  ensureHeights(obj);
  const rg = { type: 'ellipse', ...region };
  if (!rg.id) rg.id = `region-${Date.now().toString(36)}`;
  const i = obj.regions.findIndex((r) => r.id === rg.id);
  if (i >= 0) obj.regions[i] = { ...obj.regions[i], ...rg };
  else obj.regions.push(rg);
  return rg;
}

export function removeRegion(obj, id) {
  obj.regions = (obj.regions || []).filter((r) => r.id !== id);
  return { removed: id };
}

export function terrainBounds(obj) {
  ensureHeights(obj);
  let min = Infinity;
  let max = -Infinity;
  for (const h of obj.heights) {
    if (h < min) min = h;
    if (h > max) max = h;
  }
  return { min: Number.isFinite(min) ? min : 0, max: Number.isFinite(max) ? max : 0 };
}

/** 双线性取地形在 (u,v) 处的高程（米） */
export function heightAt(obj, u, v) {
  ensureHeights(obj);
  const res = obj.resolution;
  const cu = Math.min(1, Math.max(0, u));
  const cv = Math.min(1, Math.max(0, v));
  const fx = cu * res;
  const fz = cv * res;
  const ix = Math.min(res - 1, Math.floor(fx));
  const iz = Math.min(res - 1, Math.floor(fz));
  const tx = fx - ix;
  const tz = fz - iz;
  const h = (x, z) => obj.heights[z * (res + 1) + x] || 0;
  const h00 = h(ix, iz);
  const h10 = h(ix + 1, iz);
  const h01 = h(ix, iz + 1);
  const h11 = h(ix + 1, iz + 1);
  return (h00 * (1 - tx) + h10 * tx) * (1 - tz) + (h01 * (1 - tx) + h11 * tx) * tz;
}

/** 某世界坐标点落在哪块地形上；返回该处地表高度（没有地形则为 0） */
export function surfaceYAt(terrains, x, z) {
  let y = 0;
  for (const t of terrains) {
    const [w, , d] = t.size || [20, 1, 20];
    const p = t.position || [0, 0, 0];
    const u = (x - p[0] + w / 2) / w;
    const v = (z - p[2] + d / 2) / d;
    if (u < 0 || u > 1 || v < 0 || v > 1) continue;
    y = Math.max(y, (p[1] || 0) + heightAt(t, u, v));
  }
  return y;
}
