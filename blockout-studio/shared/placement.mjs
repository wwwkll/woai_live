// 摆放规则：物件的基准点是包围盒底面的中心。
// 默认吸附到地形表面；显式设了 elevation 才相对地面抬高；天空物（云、太阳）关掉吸附用绝对高度。
import { surfaceYAt } from './terrain-ops.mjs';

/** 计算物件实际的摆放高度 */
export function effectiveY(obj, terrains) {
  const pos = obj.position || [0, 0, 0];
  // 导入的网格顶点已经是世界坐标，不再吸附
  if (obj.shape === 'mesh') return pos[1] || 0;
  if (obj.snapToTerrain === false) return pos[1] || 0;
  const ground = surfaceYAt(terrains, pos[0], pos[2]);
  return ground + (pos[1] || 0);
}

/** 返回一个新物件：位置已按地形吸附算好，不修改原数据 */
export function placed(obj, terrains) {
  const pos = obj.position || [0, 0, 0];
  const y = effectiveY(obj, terrains);
  return { ...obj, position: [pos[0], y, pos[2]] };
}

export function splitTerrains(objects) {
  return (objects || []).filter((o) => o.shape === 'terrain');
}

/** 批量套用吸附，地形自身不处理 */
export function placeAll(objects) {
  const terrains = splitTerrains(objects);
  return (objects || []).map((o) => (o.shape === 'terrain' ? o : placed(o, terrains)));
}
