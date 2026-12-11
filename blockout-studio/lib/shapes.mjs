// 常见三维造形：轮廓拉伸、带门窗洞的墙、圆柱、阵列。
// 产出是普通三角面（positions，每 9 个数一个三角形），存成 shape=mesh 的物件，
// 渲染、网页、导出、出图都不用改。
//
// 坐标约定与场景一致：y 向上，单位米；物件 position 是包围盒底面中心，
// 三角面坐标相对这个点，因此物件还能整体拖动。

const EPS = 1e-9;

function sub(a, b) { return [a[0] - b[0], a[1] - b[1], a[2] - b[2]]; }
function cross(a, b) {
  return [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ];
}
function dot(a, b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; }
function triNormal(a, b, c) { return cross(sub(b, a), sub(c, a)); }

/** 三角形写入器：纠正绕序，记录每个三角形的法线，曲面还能记每个顶点的法线 */
class Mesh {
  constructor() { this.p = []; this.tn = []; this.vn = []; }
  tri(a, b, c, want = null) {
    let gn = triNormal(a, b, c);
    if (want && dot(gn, want) < 0) { const t = b; b = c; c = t; gn = triNormal(a, b, c); }
    this.p.push(a[0], a[1], a[2], b[0], b[1], b[2], c[0], c[1], c[2]);
    const n = want ? norm3(want) : norm3(gn);
    this.tn.push(n[0], n[1], n[2]);
    this.vn.push(n[0], n[1], n[2], n[0], n[1], n[2], n[0], n[1], n[2]);
  }
  /** 顶点法线版本：曲面用，三个顶点各给一个法线 */
  triS(a, b, c, na, nb, nc) {
    let gn = triNormal(a, b, c);
    const avg = norm3([na[0] + nb[0] + nc[0], na[1] + nb[1] + nc[1], na[2] + nb[2] + nc[2]]);
    if (dot(gn, avg) < 0) { const t = b; b = c; c = t; const tn = nb; nb = nc; nc = tn; gn = triNormal(a, b, c); }
    this.p.push(a[0], a[1], a[2], b[0], b[1], b[2], c[0], c[1], c[2]);
    const n = norm3(gn);
    this.tn.push(n[0], n[1], n[2]);
    this.vn.push(na[0], na[1], na[2], nb[0], nb[1], nb[2], nc[0], nc[1], nc[2]);
  }
  quad(a, b, c, d, want = null) {
    this.tri(a, b, c, want);
    this.tri(a, c, d, want);
  }
  quadS(a, b, c, d, na, nb, nc, nd) {
    this.triS(a, b, c, na, nb, nc);
    this.triS(a, c, d, na, nc, nd);
  }
  /** 供造物件用的三个数组：顶点、面法线、顶点法线 */
  get result() {
    return { positions: this.p, normals: this.tn, vertexNormals: this.vn };
  }
  get positions() {
    const p = this.p;
    p.normals = this.tn;
    p.vertexNormals = this.vn;
    return p;
  }
  get triangles() { return this.p.length / 9; }
}

function norm3(v) {
  const len = Math.hypot(v[0], v[1], v[2]) || 1;
  return [v[0] / len, v[1] / len, v[2] / len];
}

/** 多边形三角化（耳切法），返回顶点下标三元组；points 为 [[x,z],...] */
export function triangulatePolygon(points) {
  const n = points.length;
  if (n < 3) return [];
  let area = 0;
  for (let i = 0; i < n; i++) {
    const a = points[i];
    const b = points[(i + 1) % n];
    area += a[0] * b[1] - b[0] * a[1];
  }
  const idx = [...Array(n).keys()];
  if (area < 0) idx.reverse(); // 统一成逆时针

  const out = [];
  let guard = 0;
  while (idx.length > 3 && guard++ < n * n + 10) {
    let clipped = false;
    for (let i = 0; i < idx.length; i++) {
      const i0 = idx[(i - 1 + idx.length) % idx.length];
      const i1 = idx[i];
      const i2 = idx[(i + 1) % idx.length];
      const a = points[i0], b = points[i1], c = points[i2];
      const crossZ = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
      if (crossZ <= 0) continue; // 凹角
      let inside = false;
      for (const j of idx) {
        if (j === i0 || j === i1 || j === i2) continue;
        if (pointInTriangle(points[j], a, b, c)) { inside = true; break; }
      }
      if (inside) continue;
      out.push([i0, i1, i2]);
      idx.splice(i, 1);
      clipped = true;
      break;
    }
    if (!clipped) break; // 自交等异常多边形，剩下的直接扇形兜底
  }
  if (idx.length === 3) out.push([idx[0], idx[1], idx[2]]);
  else if (idx.length > 3) {
    for (let i = 1; i < idx.length - 1; i++) out.push([idx[0], idx[i], idx[i + 1]]);
  }
  return out;
}

function pointInTriangle(p, a, b, c) {
  const d1 = (p[0] - b[0]) * (a[1] - b[1]) - (a[0] - b[0]) * (p[1] - b[1]);
  const d2 = (p[0] - c[0]) * (b[1] - c[1]) - (b[0] - c[0]) * (p[1] - c[1]);
  const d3 = (p[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (p[1] - a[1]);
  const neg = d1 < -EPS || d2 < -EPS || d3 < -EPS;
  const pos = d1 > EPS || d2 > EPS || d3 > EPS;
  return !(neg && pos);
}

/**
 * 轮廓拉伸：把一个平面多边形（XZ 平面）从 y0 拉到 y0+height，形成封闭实体。
 * profile: [[x,z],...]，任意凹凸多边形，不必自己排方向。
 */
export function extrudeProfile(profile, { y0 = 0, height = 3 } = {}) {
  const pts = profile.map(([x, z]) => [Number(x), Number(z)]);
  if (pts.length < 3) throw new Error('轮廓至少 3 个点');
  const y1 = y0 + height;
  const cx = pts.reduce((s, p) => s + p[0], 0) / pts.length;
  const cz = pts.reduce((s, p) => s + p[1], 0) / pts.length;
  const m = new Mesh();

  // 侧面
  for (let i = 0; i < pts.length; i++) {
    const a = pts[i];
    const b = pts[(i + 1) % pts.length];
    const out = [b[1] - a[1], 0, -(b[0] - a[0])]; // 外法线（配合逆时针轮廓）
    const mid = [((a[0] + b[0]) / 2) - cx, 0, ((a[1] + b[1]) / 2) - cz];
    const want = dot(out, mid) >= 0 ? out : [-out[0], 0, -out[2]];
    m.quad([a[0], y0, a[1]], [b[0], y0, b[1]], [b[0], y1, b[1]], [a[0], y1, a[1]], want);
  }
  // 顶、底
  for (const [i, j, k] of triangulatePolygon(pts)) {
    m.tri([pts[i][0], y1, pts[i][1]], [pts[j][0], y1, pts[j][1]], [pts[k][0], y1, pts[k][1]], [0, 1, 0]);
    m.tri([pts[i][0], y0, pts[i][1]], [pts[j][0], y0, pts[j][1]], [pts[k][0], y0, pts[k][1]], [0, -1, 0]);
  }
  return m.positions;
}

/**
 * 带门窗洞的直墙。
 * from/to 是墙中心线的两个端点 [x,z]；thickness 墙厚；height 墙高；
 * openings: [{ u, v, width, height }]，u 是沿墙方向中心位置（米，从 from 起算），
 *           v 是洞中心离地高度（米）。门把 v 设成 height/2 且 v-height/2 ≈ 0 即可。
 */
export function wallWithOpenings({ from, to, y0 = 0, height = 3, thickness = 0.2, openings = [] }) {
  const [ax, az] = from;
  const [bx, bz] = to;
  const dx = bx - ax;
  const dz = bz - az;
  const L = Math.hypot(dx, dz);
  if (!(L > 1e-6)) throw new Error('墙的两个端点重合了');
  const dir = [dx / L, dz / L];
  const nrm = [dir[1], -dir[0]]; // 水平法线
  const half = thickness / 2;

  const point = (u, v, side) => [
    ax + dir[0] * u + nrm[0] * side,
    y0 + v,
    az + dir[1] * u + nrm[1] * side,
  ];

  const holes = openings
    .map((o) => openingPolygon(o, L, height))
    .filter((poly) => poly && poly.length >= 3);

  // 横向网格线：洞口多边形的顶点，加上每 0.1 米的加密点，圆弧边才不会变成大台阶
  const key = (v) => Math.round(v * 1e4) / 1e4;
  const us = new Set([0, L]);
  const vsBands = new Set([0, height]);
  for (const poly of holes) {
    let u0 = Infinity, u1 = -Infinity;
    for (const [u, v] of poly) {
      us.add(key(Math.min(L, Math.max(0, u))));
      if (v > 1e-6 && v < height - 1e-6) vsBands.add(key(v));
      u0 = Math.min(u0, u); u1 = Math.max(u1, u);
    }
    for (let u = u0; u <= u1; u += 0.1) us.add(key(Math.min(L, Math.max(0, u))));
  }
  // 大墙面按 0.6 米分段，免得一条长墙只有两个三角形
  const span = L / Math.max(1, Math.ceil(L / 0.6));
  for (let u = span; u < L - 1e-6; u += span) us.add(key(u));
  const uList = [...us].sort((a, b) => a - b);
  const vList = [...vsBands].sort((a, b) => a - b);

  /** 某点是否落在墙的实心部分（不在任何洞口里） */
  const isSolid = (u, v) => !holes.some((poly) => pointInPolygon([u, v], poly));

  const m = new Mesh();
  const front = [nrm[0], 0, nrm[1]];
  const back = [-nrm[0], 0, -nrm[1]];

  // 每一竖条按竖向分段裁掉洞口：取条带中点判断，洞口边是竖直的所以不会有缝
  const solidBands = (um) => {
    const bands = [];
    for (let j = 0; j < vList.length - 1; j++) {
      const v0 = vList[j], v1 = vList[j + 1];
      if (v1 - v0 < 1e-6) continue;
      if (isSolid(um, (v0 + v1) / 2)) bands.push([v0, v1]);
    }
    return bands;
  };
  const sameBands = (a, b) => a.length === b.length
    && a.every((band, k) => Math.abs(band[0] - b[k][0]) < 1e-9 && Math.abs(band[1] - b[k][1]) < 1e-9);

  // 相邻竖条如果实心分段完全一样就并成一条，免得整面墙都是碎三角面
  const runs = [];
  for (let i = 0; i < uList.length - 1; i++) {
    const u0 = uList[i], u1 = uList[i + 1];
    if (u1 - u0 < 1e-6) continue;
    const bands = solidBands((u0 + u1) / 2);
    const last = runs[runs.length - 1];
    if (last && sameBands(last.bands, bands) && Math.abs(last.u1 - u0) < 1e-9) {
      last.u1 = u1;
    } else {
      runs.push({ u0, u1, bands });
    }
  }
  for (const run of runs) {
    for (const [v0, v1] of run.bands) {
      m.quad(point(run.u0, v0, half), point(run.u1, v0, half), point(run.u1, v1, half), point(run.u0, v1, half), front);
      m.quad(point(run.u0, v0, -half), point(run.u1, v0, -half), point(run.u1, v1, -half), point(run.u0, v1, -half), back);
    }
  }

  // 洞口侧壁：沿多边形每条边连前后两面，法线朝洞内
  for (const poly of holes) {
    let cu = 0, cv = 0;
    for (const [u, v] of poly) { cu += u; cv += v; }
    cu /= poly.length; cv /= poly.length;
    for (let i = 0; i < poly.length; i++) {
      const [u0, v0] = poly[i];
      const [u1, v1] = poly[(i + 1) % poly.length];
      if (Math.hypot(u1 - u0, v1 - v0) < 1e-6) continue;
      let nu = -(v1 - v0), nv = u1 - u0;
      const nl = Math.hypot(nu, nv) || 1;
      nu /= nl; nv /= nl;
      const eu = (u0 + u1) / 2, ev = (v0 + v1) / 2;
      if (nu * (cu - eu) + nv * (cv - ev) < 0) { nu = -nu; nv = -nv; }
      const want = [dir[0] * nu, nv, dir[1] * nu];
      m.quad(point(u0, v0, -half), point(u1, v0, -half), point(u1, v1, -half), point(u0, v1, -half), want);
    }
  }

  // 墙两端与顶面
  m.quad(point(0, 0, -half), point(0, 0, half), point(0, height, half), point(0, height, -half), [-dir[0], 0, -dir[1]]);
  m.quad(point(L, 0, -half), point(L, 0, half), point(L, height, half), point(L, height, -half), [dir[0], 0, dir[1]]);
  m.quad(point(0, height, -half), point(L, height, -half), point(L, height, half), point(0, height, half), [0, 1, 0]);

  return m.positions;
}

/**
 * 洞口轮廓（u 沿墙，v 离地）：矩形、半圆拱、圆窗、尖拱。
 * 圆弧用折线近似，段数固定，够白模用。
 */
export function openingPolygon(o, L, H) {
  const w = Math.max(0.01, Number(o.width));
  const h = Math.max(0.01, Number(o.height));
  const u = Number(o.u);
  const v = Number(o.v);
  const shape = o.shape || 'rect';
  const u0 = u - w / 2;
  const u1 = u + w / 2;
  const v0 = v - h / 2;
  const v1 = v + h / 2;
  const pts = [];
  if (shape === 'circle') {
    const n = 20;
    for (let i = 0; i < n; i++) {
      const a = (i / n) * Math.PI * 2;
      pts.push([u + Math.cos(a) * w / 2, v + Math.sin(a) * h / 2]);
    }
  } else if (shape === 'arch' || shape === 'pointed') {
    if (h < w / 2 - 1e-6) throw new Error(`拱形洞口的高度不能小于宽度的一半：宽 ${w}，高 ${h}`);
    // 下部矩形，上部半圆（尖拱换成两段圆弧在顶点相交）
    const base = v0;
    const spring = v1 - w / 2; // 起拱线
    const segs = 10;
    pts.push([u0, base], [u0, spring]);
    if (shape === 'arch') {
      for (let i = 0; i <= segs; i++) {
        const a = Math.PI - (i / segs) * Math.PI;
        pts.push([u + Math.cos(a) * w / 2, spring + Math.sin(a) * w / 2]);
      }
    } else {
      const rise = Math.max(w / 2, h - (spring - base));
      for (let i = 0; i <= segs; i++) {
        const t = i / segs;
        pts.push([u - w / 2 + t * w / 2, spring + rise * Math.sin(t * Math.PI / 2) ** 0.9]);
      }
      for (let i = 0; i <= segs; i++) {
        const t = i / segs;
        pts.push([u + t * w / 2, spring + rise * Math.cos(t * Math.PI / 2) ** 0.9]);
      }
    }
    pts.push([u1, base]);
  } else {
    pts.push([u0, v0], [u1, v0], [u1, v1], [u0, v1]);
  }
  return pts;
}

export function pointInPolygon(p, poly) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i];
    const [xj, yj] = poly[j];
    if ((yi > p[1]) !== (yj > p[1]) && p[0] < ((xj - xi) * (p[1] - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

/**
 * 空心体量：外轮廓与内轮廓一圈墙，上下各封一圈环面。
 * 用来做中庭、天井、筒体，不需要布尔运算。
 */
export function hollowPrism({ outer, inner, y0 = 0, height = 4, top = true, bottom = true, segments = null }) {
  if (outer.length < 3 || inner.length < 3) throw new Error('空心体量需要内外两个至少 3 点的轮廓');
  const N = Math.max(3, segments || outer.length);
  const o = resampleClosed(outer.map(([x, z]) => [Number(x), Number(z)]), N);
  const i2 = resampleClosed(inner.map(([x, z]) => [Number(x), Number(z)]), N);
  const y1 = y0 + height;
  const m = new Mesh();

  const oc = [o.reduce((s, p) => s + p[0], 0) / N, o.reduce((s, p) => s + p[1], 0) / N];
  const ic = [i2.reduce((s, p) => s + p[0], 0) / N, i2.reduce((s, p) => s + p[1], 0) / N];
  const P = (p, y) => [p[0], y, p[1]];

  for (let i = 0; i < N; i++) {
    const j = (i + 1) % N;
    const ao = o[i], bo = o[j], ai = i2[i], bi = i2[j];
    const outMid = [((ao[0] + bo[0]) / 2) - oc[0], 0, ((ao[1] + bo[1]) / 2) - oc[1]];
    const inMid = [((ai[0] + bi[0]) / 2) - ic[0], 0, ((ai[1] + bi[1]) / 2) - ic[1]];
    m.quad(P(ao, y0), P(bo, y0), P(bo, y1), P(ao, y1), outMid);
    m.quad(P(ai, y0), P(bi, y0), P(bi, y1), P(ai, y1), [-inMid[0], 0, -inMid[2]]);
    if (top) m.quad(P(ao, y1), P(bo, y1), P(bi, y1), P(ai, y1), [0, 1, 0]);
    if (bottom) m.quad(P(ao, y0), P(bo, y0), P(bi, y0), P(ai, y0), [0, -1, 0]);
  }
  return m.positions;
}

/**
 * 中式曲面屋顶：屋脊一条线，两侧下坡，凹曲面（举折）加四角起翘。
 * from/to 是屋脊两端 [x,z]，width 是总宽（垂直屋脊），rise 是脊高，lift 是角部起翘高度。
 */
export function curvedRoof({ from, to, width = 8, y0 = 6, rise = 2, lift = 0.7, thickness = 0.25, segU = 16, segV = 12 } = {}) {
  const [ax, az] = from;
  const [bx, bz] = to;
  const len = Math.hypot(bx - ax, bz - az);
  if (!(len > 1e-6)) throw new Error('屋脊两端重合了');
  const dir = [(bx - ax) / len, (bz - az) / len];
  const nrm = [dir[1], -dir[0]];
  const halfW = width / 2;

  const surf = (t, s) => {
    // t 沿屋脊 0..1，s 横向 -1..1
    const u = t * len;
    const w = s * halfW;
    const slope = Math.pow(1 - Math.abs(s), 1.35);
    const corner = Math.pow(Math.abs(2 * t - 1), 4);
    const cornerLift = lift * corner * Math.pow(Math.abs(s), 1.6);
    const y = y0 + rise * slope + cornerLift;
    return [ax + dir[0] * u + nrm[0] * w, y, az + dir[1] * u + nrm[1] * w];
  };

  const m = new Mesh();
  const grid = [];
  for (let i = 0; i <= segU; i++) {
    const row = [];
    for (let j = 0; j <= segV; j++) row.push(surf(i / segU, (j / segV) * 2 - 1));
    grid.push(row);
  }

  const normalAt = (i, j) => {
    const i0 = Math.max(0, i - 1), i1 = Math.min(segU, i + 1);
    const j0 = Math.max(0, j - 1), j1 = Math.min(segV, j + 1);
    const du = sub(grid[i1][j], grid[i0][j]);
    const dv = sub(grid[i][j1], grid[i][j0]);
    let n = norm3(cross(dv, du));
    if (n[1] < 0) n = [-n[0], -n[1], -n[2]];
    return n;
  };

  for (let i = 0; i < segU; i++) {
    for (let j = 0; j < segV; j++) {
      const a = grid[i][j], b = grid[i + 1][j], c = grid[i + 1][j + 1], d = grid[i][j + 1];
      m.quadS(a, b, c, d, normalAt(i, j), normalAt(i + 1, j), normalAt(i + 1, j + 1), normalAt(i, j + 1));
    }
  }

  // 屋面厚度：整体往下偏移一层，四周封边
  const drop = (p) => [p[0], p[1] - thickness, p[2]];
  for (let i = 0; i < segU; i++) {
    for (let j = 0; j < segV; j++) {
      const a = drop(grid[i][j]), b = drop(grid[i + 1][j]), c = drop(grid[i + 1][j + 1]), d = drop(grid[i][j + 1]);
      m.quadS(a, b, c, d, [0, -1, 0], [0, -1, 0], [0, -1, 0], [0, -1, 0]);
    }
  }
  const rim = (pts) => {
    for (let i = 0; i < pts.length - 1; i++) {
      const p0 = pts[i], p1 = pts[i + 1];
      const mid = [p0[0] - p1[0], 0, p0[2] - p1[2]];
      m.quad(p0, p1, drop(p1), drop(p0), [mid[0], 0, mid[2]]);
    }
  };
  rim(grid[0]);
  rim(grid[segU].slice().reverse());
  rim(grid.map((row) => row[0]));
  rim(grid.map((row) => row[segV]).reverse());

  return m.positions;
}

/** 圆柱：柱子、圆塔、树干 */
export function cylinderSolid({ center = [0, 0], y0 = 0, radius = 0.5, height = 3, segments = 24 } = {}) {
  const [cx, cz] = center;
  const n = Math.max(3, Math.round(segments));
  const m = new Mesh();
  const y1 = y0 + height;
  const pt = (a, y) => [cx + Math.cos(a) * radius, y, cz + Math.sin(a) * radius];
  const nr = (a) => [Math.cos(a), 0, Math.sin(a)];
  for (let i = 0; i < n; i++) {
    const a0 = (i / n) * Math.PI * 2;
    const a1 = ((i + 1) / n) * Math.PI * 2;
    m.quadS(pt(a0, y0), pt(a1, y0), pt(a1, y1), pt(a0, y1), nr(a0), nr(a1), nr(a1), nr(a0));
    m.tri([cx, y1, cz], pt(a0, y1), pt(a1, y1), [0, 1, 0]);
    m.tri([cx, y0, cz], pt(a0, y0), pt(a1, y0), [0, -1, 0]);
  }
  return m.positions;
}

/** 统计包围盒（底面中心、长宽高），给物件 position 用 */
export function boundsOfPositions(positions) {
  const min = [Infinity, Infinity, Infinity];
  const max = [-Infinity, -Infinity, -Infinity];
  for (let i = 0; i + 2 < positions.length; i += 3) {
    for (let k = 0; k < 3; k++) {
      const v = positions[i + k];
      if (v < min[k]) min[k] = v;
      if (v > max[k]) max[k] = v;
    }
  }
  if (!Number.isFinite(min[0])) return { min: [0, 0, 0], max: [0, 0, 0], size: [0, 0, 0], center: [0, 0, 0] };
  return {
    min, max,
    size: [max[0] - min[0], max[1] - min[1], max[2] - min[2]],
    center: [(min[0] + max[0]) / 2, min[1], (min[2] + max[2]) / 2],
  };
}

/**
 * 把世界坐标的三角面转成场景物件：物件的 position 取包围盒底面中心，
 * 三角面改成相对坐标，这样网页里还能整体拖动。
 */
export function meshObject({ id, name, label = '模型', color = '#d8d5cf', positions, meta = {} }) {
  if (!Array.isArray(positions) || positions.length < 9 || positions.length % 9 !== 0) {
    throw new Error('三角面数据格式不对：长度应为 9 的倍数');
  }
  const b = boundsOfPositions(positions);
  const p = new Array(positions.length);
  for (let i = 0; i + 2 < positions.length; i += 3) {
    p[i] = round(positions[i] - b.center[0]);
    p[i + 1] = round(positions[i + 1] - b.center[1]);
    p[i + 2] = round(positions[i + 2] - b.center[2]);
  }
  const obj = {
    id,
    name: name || id,
    label,
    shape: 'mesh',
    position: b.center.map(round),
    rotation: [0, 0, 0],
    color,
    positions: p,
    ...meta,
  };
  // 曲面需要保留朝向：面法线让平面面片正常，顶点法线让曲面过渡平滑
  const normals = positions.normals;
  if (Array.isArray(normals) && normals.length === positions.length / 3) {
    obj.normals = normals.map(round);
  }
  const vertexNormals = positions.vertexNormals;
  if (Array.isArray(vertexNormals) && vertexNormals.length === positions.length) {
    obj.vertexNormals = vertexNormals.map(round);
  }
  return obj;
}

function round(v) { return Math.round(v * 1e4) / 1e4; }

// ---- 曲面与异形：平滑轮廓、放样、旋转体、贴片 ----

function catmull(p0, p1, p2, p3, t) {
  const t2 = t * t;
  const t3 = t2 * t;
  const f = (a, b, c, d) => 0.5 * ((2 * b) + (-a + c) * t + (2 * a - 5 * b + 4 * c - d) * t2 + (-a + 3 * b - 3 * c + d) * t3);
  return [f(p0[0], p1[0], p2[0], p3[0]), f(p0[1], p1[1], p2[1], p3[1])];
}

/**
 * 控制点插值成平滑轮廓（Catmull-Rom），给轮廓拉伸和放样做曲面用。
 * segments 是每两个控制点之间的细分段数，越大越圆滑。
 */
export function smoothProfile(points, { closed = true, segments = 8 } = {}) {
  const pts = points.map((p) => [Number(p[0]), Number(p[1])]);
  if (pts.length < 3) return pts;
  const n = pts.length;
  const get = (i) => (closed ? pts[((i % n) + n) % n] : pts[Math.max(0, Math.min(n - 1, i))]);
  const count = closed ? n : n - 1;
  const out = [];
  for (let i = 0; i < count; i++) {
    const p0 = get(i - 1), p1 = get(i), p2 = get(i + 1), p3 = get(i + 2);
    for (let s = 0; s < segments; s++) out.push(catmull(p0, p1, p2, p3, s / segments));
  }
  if (!closed) out.push(pts[n - 1]);
  return out;
}

/** 按弧长把闭合轮廓重采样成 N 个点，方便两个不同点数的轮廓放样 */
function resampleClosed(points, N) {
  const pts = points.slice();
  const lens = [];
  let total = 0;
  for (let i = 0; i < pts.length; i++) {
    const a = pts[i];
    const b = pts[(i + 1) % pts.length];
    const d = Math.hypot(b[0] - a[0], b[1] - a[1]);
    lens.push(d);
    total += d;
  }
  if (!(total > 1e-9)) return pts;
  const out = [];
  const step = total / N;
  let seg = 0;
  let acc = 0;
  for (let k = 0; k < N; k++) {
    const target = k * step;
    while (acc + lens[seg] < target && seg < pts.length - 1) { acc += lens[seg]; seg++; }
    const a = pts[seg];
    const b = pts[(seg + 1) % pts.length];
    const t = lens[seg] > 1e-9 ? (target - acc) / lens[seg] : 0;
    out.push([a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]);
  }
  return out;
}

/**
 * 放样：两个平面轮廓之间生成过渡体，可加中间层与逐层扭转。
 * 这是做异形塔、扭曲建筑、科幻壳体、渐变截面构件的主力。
 */
export function loftProfiles(bottom, top, { y0 = 0, y1 = 4, rings = 8, twist = 0, segments = null } = {}) {
  if (bottom.length < 3 || top.length < 3) throw new Error('放样需要两个至少 3 点的轮廓');
  const N = Math.max(3, segments || Math.max(bottom.length, top.length));
  const a = resampleClosed(bottom, N);
  const b = resampleClosed(top, N);
  const levels = Math.max(1, Math.round(rings));
  const m = new Mesh();

  const ringAt = (k) => {
    const t = k / levels;
    const y = y0 + (y1 - y0) * t;
    const ang = (twist * Math.PI / 180) * t;
    const cs = Math.cos(ang), sn = Math.sin(ang);
    return a.map((p, i) => {
      const x = p[0] + (b[i][0] - p[0]) * t;
      const z = p[1] + (b[i][1] - p[1]) * t;
      return [x * cs - z * sn, y, x * sn + z * cs];
    });
  };

  const ringList = [];
  for (let k = 0; k <= levels; k++) ringList.push(ringAt(k));
  const centerOf = (pts) => {
    let cx = 0, cy = 0, cz = 0;
    for (const p of pts) { cx += p[0]; cy += p[1]; cz += p[2]; }
    return [cx / pts.length, cy / pts.length, cz / pts.length];
  };
  const centers = ringList.map(centerOf);

  // 每个顶点的法线：沿环的方向与沿高度的方向叉乘，再统一朝外
  const vn = (k, i) => {
    const cur = ringList[k];
    const prev = ringList[Math.max(0, k - 1)];
    const next = ringList[Math.min(levels, k + 1)];
    const du = [cur[(i + 1) % N][0] - cur[(i - 1 + N) % N][0], 0, cur[(i + 1) % N][2] - cur[(i - 1 + N) % N][2]];
    const dv = [next[i][0] - prev[i][0], next[i][1] - prev[i][1], next[i][2] - prev[i][2]];
    let n = cross(du, dv);
    if (Math.hypot(n[0], n[1], n[2]) < 1e-9) n = [cur[i][0] - centers[k][0], 0, cur[i][2] - centers[k][2]];
    n = norm3(n);
    const outward = [cur[i][0] - centers[k][0], 0, cur[i][2] - centers[k][2]];
    if (dot(n, outward) < 0) n = [-n[0], -n[1], -n[2]];
    return n;
  };

  for (let k = 0; k < levels; k++) {
    for (let i = 0; i < N; i++) {
      const j = (i + 1) % N;
      m.quadS(ringList[k][i], ringList[k][j], ringList[k + 1][j], ringList[k + 1][i],
        vn(k, i), vn(k, j), vn(k + 1, j), vn(k + 1, i));
    }
  }

  // 顶底封口
  const cap = (pts, want) => {
    const flat = pts.map((p) => [p[0], p[2]]);
    for (const [i, j, k] of triangulatePolygon(flat)) m.tri(pts[i], pts[j], pts[k], want);
  };
  cap(ringList[0], [0, -1, 0]);
  cap(ringList[levels], [0, 1, 0]);
  return m.positions;
}

/**
 * 旋转体：截面绕竖轴转一圈，做塔、穹顶、瓶形柱、科幻壳体。
 * profile 是 [半径, 高度] 的序列，半径 0 表示收到轴心（尖顶）。
 */
export function revolveProfile(profile, { at = [0, 0], segments = 32, closed = false } = {}) {
  const pts = profile.map(([r, y]) => [Math.max(0, Number(r)), Number(y)]);
  if (pts.length < 2) throw new Error('旋转体截面至少 2 个点');
  const n = Math.max(3, Math.round(segments));
  const [cx, cz] = at;
  const m = new Mesh();
  const p = (r, y, a) => [cx + Math.cos(a) * r, y, cz + Math.sin(a) * r];

  const last = closed ? pts.length : pts.length - 1;
  for (let i = 0; i < last; i++) {
    const [r0, y0] = pts[i];
    const [r1, y1] = pts[(i + 1) % pts.length];
    // 截面切线的外法线：竖直墙向外，收分处同时向上
    const dr = r1 - r0;
    const dy = y1 - y0;
    const len = Math.hypot(dr, dy) || 1;
    const nr = dy / len;
    const ny = -dr / len;
    const nrmAt = (a) => [Math.cos(a) * nr, ny, Math.sin(a) * nr];
    for (let k = 0; k < n; k++) {
      const a0 = (k / n) * Math.PI * 2;
      const a1 = ((k + 1) / n) * Math.PI * 2;
      const A = p(r0, y0, a0), B = p(r0, y0, a1), C = p(r1, y1, a1), D = p(r1, y1, a0);
      if (r0 < 1e-9 && r1 < 1e-9) continue;
      if (r0 < 1e-9) { m.triS(A, C, D, nrmAt(a0), nrmAt(a1), nrmAt(a0)); continue; }
      if (r1 < 1e-9) { m.triS(A, B, C, nrmAt(a0), nrmAt(a1), nrmAt(a1)); continue; }
      m.quadS(A, B, C, D, nrmAt(a0), nrmAt(a1), nrmAt(a1), nrmAt(a0));
    }
  }

  const capDisc = (r, y, want) => {
    if (r < 1e-9) return;
    for (let k = 0; k < n; k++) {
      const a0 = (k / n) * Math.PI * 2;
      const a1 = ((k + 1) / n) * Math.PI * 2;
      m.tri(p(0, y, 0), p(r, y, a0), p(r, y, a1), want);
    }
  };
  if (!closed) {
    capDisc(pts[0][0], pts[0][1], [0, -1, 0]);
    capDisc(pts[pts.length - 1][0], pts[pts.length - 1][1], [0, 1, 0]);
  }
  return m.positions;
}

/**
 * 贴片：贴在任意朝向的薄片，用来做窗户、彩窗、招牌、装饰线脚。
 * 不用在墙上开洞，贴上去就是一块有色块，正好配合白模带色块的做法。
 */
export function panelSolid({ center = [0, 1, 0], normal = [0, 0, 1], width = 1.2, height = 1, thickness = 0.06, shape = 'rect', segments = 20 } = {}) {
  const n = normalize3(normal);
  const up = Math.abs(n[1]) > 0.9 ? [1, 0, 0] : [0, 1, 0];
  const u = normalize3(cross(up, n));
  const v = normalize3(cross(n, u));
  const c = center;
  const m = new Mesh();
  const off = (a, b, d) => [
    c[0] + u[0] * a + v[0] * b + n[0] * d,
    c[1] + u[1] * a + v[1] * b + n[1] * d,
    c[2] + u[2] * a + v[2] * b + n[2] * d,
  ];
  const hw = width / 2;
  const hh = height / 2;
  const ht = thickness / 2;

  if (shape === 'disc') {
    const nSeg = Math.max(6, Math.round(segments));
    for (let k = 0; k < nSeg; k++) {
      const a0 = (k / nSeg) * Math.PI * 2;
      const a1 = ((k + 1) / nSeg) * Math.PI * 2;
      const p0 = [Math.cos(a0) * hw, Math.sin(a0) * hw];
      const p1 = [Math.cos(a1) * hw, Math.sin(a1) * hw];
      m.quad(off(p0[0], p0[1], ht), off(p1[0], p1[1], ht), off(p1[0], p1[1], -ht), off(p0[0], p0[1], -ht), n);
      m.tri(off(0, 0, ht), off(p0[0], p0[1], ht), off(p1[0], p1[1], ht), n);
      m.tri(off(0, 0, -ht), off(p0[0], p0[1], -ht), off(p1[0], p1[1], -ht), [-n[0], -n[1], -n[2]]);
    }
    return m.positions;
  }

  const corners = [[-hw, -hh], [hw, -hh], [hw, hh], [-hw, hh]];
  const front = corners.map(([a, b]) => off(a, b, ht));
  const back = corners.map(([a, b]) => off(a, b, -ht));
  m.quad(front[0], front[1], front[2], front[3], n);
  m.quad(back[0], back[1], back[2], back[3], [-n[0], -n[1], -n[2]]);
  for (let i = 0; i < 4; i++) {
    const j = (i + 1) % 4;
    const dir = normalize3(cross(sub(front[j], front[i]), n));
    m.quad(back[i], back[j], front[j], front[i], dir);
  }
  return m.positions;
}

function normalize3(v) {
  const len = Math.hypot(v[0], v[1], v[2]) || 1;
  return [v[0] / len, v[1] / len, v[2] / len];
}


/** 阵列：把源物件复制若干份，按行与列偏移排开 */
export function arrayCopies(source, { count = 2, offset = [1, 0, 0], rows = 1, rowOffset = [0, 0, 1], prefix = null } = {}) {
  const out = [];
  const base = prefix || `${source.id}-copy`;
  let n = 0;
  for (let r = 0; r < Math.max(1, rows); r++) {
    for (let c = 0; c < Math.max(1, count); c++) {
      n++;
      if (r === 0 && c === 0) continue; // 源物件本身算第一份
      const pos = [
        source.position[0] + offset[0] * c + rowOffset[0] * r,
        source.position[1] + offset[1] * c + rowOffset[1] * r,
        source.position[2] + offset[2] * c + rowOffset[2] * r,
      ];
      out.push({
        ...JSON.parse(JSON.stringify(source)),
        id: `${base}-${n}`,
        name: `${source.name || source.id} ${n}`,
        position: pos.map(round),
      });
    }
  }
  return out;
}
