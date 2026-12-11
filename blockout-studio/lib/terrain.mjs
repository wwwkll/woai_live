// 地形编辑（Node 侧）：复用共享实现，补充统计信息。
import {
  TERRAIN_DEFAULT_RES, terrainRes, ensureHeights, editTerrain, setRegion, removeRegion,
  regionAt, terrainBounds, pointInPoly, heightAt, surfaceYAt,
} from '../shared/terrain-ops.mjs';

export {
  TERRAIN_DEFAULT_RES, terrainRes, ensureHeights, editTerrain, setRegion, removeRegion,
  regionAt, terrainBounds, pointInPoly, heightAt, surfaceYAt,
};

export function terrainInfo(obj) {
  ensureHeights(obj);
  const bounds = terrainBounds(obj);
  return {
    id: obj.id,
    name: obj.name,
    resolution: obj.resolution,
    size: obj.size,
    vertices: obj.heights.length,
    triangles: obj.resolution * obj.resolution * 2,
    heightMin: bounds.min,
    heightMax: bounds.max,
    regions: (obj.regions || []).map((r) => ({ id: r.id, label: r.label, type: r.type, color: r.color, center: r.center, radii: r.radii })),
  };
}

export function clampHeights(obj, { min = null, max = null } = {}) {
  ensureHeights(obj);
  obj.heights = obj.heights.map((h) => {
    let v = h;
    if (min !== null) v = Math.max(min, v);
    if (max !== null) v = Math.min(max, v);
    return Number(v.toFixed(4));
  });
  return { vertices: obj.heights.length };
}

export function setHeights(obj, heights) {
  const res = terrainRes(obj);
  const n = (res + 1) * (res + 1);
  if (!Array.isArray(heights) || heights.length !== n) {
    throw new Error(`高程数组长度应为 ${n}（resolution=${res} 的 (resolution+1)²）`);
  }
  obj.heights = heights.map((h) => Number(h.toFixed(4)));
  obj.regions = obj.regions || [];
  return { vertices: obj.heights.length };
}
