// 画面描述生成：把一帧的像素统计翻译成中文画面描述。
// 浏览器与 Node 共用同一份实现。
//
// 描述顺序：镜头 → 配色（染了色才说）→ 主要人物 → 成组元素（阵列还是散乱、朝向是否一致）
// → 九宫格逐格 → 地面与天空 → 画面最大的元素。
// 只描述真正出现在画面里的元素：一个像素都没有的不写。
import { typeOfElement, TYPES, colorName } from './taxonomy.mjs';

const CELLS = ['左上', '上中', '右上', '左中', '正中', '右中', '左下', '中下', '右下'];

const GROUND_RE = /地面|地板|土地|沙地|草地|路面/;
const CEILING_RE = /天花板|顶棚|天空/;

// 可重复布置的物件，包括成排的窗、护栏和柱子。
const ARRAY_TYPES = new Set(['人', '动物', '植物', '家具', '道具', '交通', '建筑', '室内']);
// 一定要有朝向描述的类型：人和动物是活的，椅子课桌也会"面朝"某边。
const FACING_GROUPS = new Set(['人', '动物']);

function pct(v) {
  const p = v * 100;
  if (p < 0.5) return '不到 1%';
  if (p >= 99.5) return '整幅';
  return `${Math.round(p)}%`;
}

/** 九宫格：0—2 顶行，3—5 中行，6—8 底行 */
export function cellOf(x, y, W, H) {
  const col = Math.min(2, Math.floor((x / Math.max(W, 1)) * 3));
  const row = Math.min(2, Math.floor((y / Math.max(H, 1)) * 3));
  return row * 3 + col;
}

/** 画面比例 */
function ratioText(W, H) {
  const g = (a, b) => (b ? g(b, a % b) : a);
  const d = g(W, H) || 1;
  return `${W}×${H}（${Math.round(W / d)}:${Math.round(H / d)}）`;
}

/**
 * 镜头信息：优先用毫米焦距，没有就用视角反算 35 毫米等效焦距。
 * 分类按 35 毫米全画幅习惯：24 以下超广角、35 以下广角、70 以下标准、135 以下中长焦，再往上长焦。
 */
export function lensInfo(cam = {}) {
  const W = cam.width || 1280;
  const H = cam.height || 720;
  let focal = null;
  if (cam.lens) focal = cam.lens;
  else if (cam.fov) focal = 12 / Math.tan(((cam.fov || 55) * Math.PI) / 360);
  if (!focal) return { width: W, height: H, focal: null, kind: null };
  let kind;
  if (focal < 24) kind = '超广角';
  else if (focal < 36) kind = '广角';
  else if (focal < 70) kind = '标准';
  else if (focal < 135) kind = '中长焦';
  else kind = '长焦';
  return { width: W, height: H, focal: Math.round(focal), kind };
}

/** 一个元素相对镜头的朝向：面向镜头、背对镜头、面向画面左侧 / 右侧 */
export function facingText(facingDeg, camera = {}) {
  if (!Number.isFinite(facingDeg)) return '';
  const camPos = camera.position || null;
  const target = camera.target || null;
  if (!camPos || !target) return '';
  const fx = target[0] - camPos[0];
  const fz = target[2] - camPos[2];
  const fl = Math.hypot(fx, fz);
  if (fl < 1e-6) return '';
  const fwd = [fx / fl, fz / fl];
  const right = [-fwd[1], fwd[0]];
  const rad = (facingDeg * Math.PI) / 180;
  const dir = [Math.sin(rad), Math.cos(rad)];
  const toward = dir[0] * -fwd[0] + dir[1] * -fwd[1]; // 1 表示正对镜头
  const side = dir[0] * right[0] + dir[1] * right[1]; // 正数朝画面右
  if (toward > 0.75) return '正对镜头';
  if (toward < -0.75) return '背对镜头';
  if (side > 0.6) return '朝向画面右侧';
  if (side < -0.6) return '朝向画面左侧';
  if (toward > 0.2 && side > 0.2) return '朝向右前方';
  if (toward > 0.2 && side < -0.2) return '朝向左前方';
  if (toward < -0.2 && side > 0.2) return '朝向右后方';
  if (toward < -0.2 && side < -0.2) return '朝向左后方';
  return '朝向与视线接近垂直';
}

/** 远近分档：按在本帧里的相对距离 */
function bandSplit(items) {
  const known = items.filter((i) => Number.isFinite(i.depth));
  if (!known.length) return (i) => i;
  const ds = known.map((i) => i.depth).sort((a, b) => a - b);
  const lo = ds[Math.floor(ds.length * 0.15)];
  const hi = ds[Math.floor(ds.length * 0.85)];
  const span = Math.max(hi - lo, 1e-6);
  return (i) => {
    if (!Number.isFinite(i.depth)) return { ...i, band: '中景' };
    const t = (i.depth - lo) / span;
    return { ...i, band: t < 0.34 ? '近景' : t < 0.67 ? '中景' : '远景' };
  };
}

/** 相邻坐标的间距，太小的（同一个位置上的重复）不算。tol 用来容差，世界坐标是米，画面坐标是像素 */
function spacing(values, tol = 1) {
  const arr = [...values].sort((a, b) => a - b);
  const g = [];
  for (let i = 1; i < arr.length; i++) if (arr[i] - arr[i - 1] > tol) g.push(arr[i] - arr[i - 1]);
  return g;
}

/**
 * 判断是否真的排成"几行几列"的阵列。
 * 只看间距稳定不够：一排灯杆、一排行道树纵向间距也很稳，但那是一条线。
 * 这里按坐标把元素归到行和列上，要求格子上基本都有东西，
 * 有整行整列的重复才算阵列，否则最多是成排。返回 { rows, cols } 或 null。
 */
function hasRowsAndCols(list) {
  if (list.length < 4) return null;
  const axisLines = (key, tol) => {
    const vals = [...new Set(list.map((o) => Math.round(o[key] / tol)))].sort((a, b) => a - b);
    const lines = [];
    for (const v of vals) if (!lines.length || v - lines[lines.length - 1] > 1) lines.push(v);
    return lines;
  };
  const lineIndex = (lines, key, tol) => (o) => {
    const v = Math.round(o[key] / tol);
    let idx = 0;
    for (let i = 0; i < lines.length; i++) if (v >= lines[i]) idx = i;
    return idx;
  };
  let bestGrid = null;
  for (const sys of [
    { u: 'centerX', v: 'centerY', tol: 1 },
    { u: 'sceneX', v: 'sceneZ', tol: 0.05 },
  ]) {
    if (!list.every((o) => Number.isFinite(o[sys.u]) && Number.isFinite(o[sys.v]))) continue;
    for (const [k1, k2] of [[sys.u, sys.v], [sys.v, sys.u]]) {
      const lines1 = axisLines(k1, sys.tol);
      const lines2 = axisLines(k2, sys.tol);
      if (lines1.length < 2 || lines2.length < 2) continue;
      const i1 = lineIndex(lines1, k1, sys.tol);
      const i2 = lineIndex(lines2, k2, sys.tol);
      const cells = new Set();
      for (const o of list) cells.add(`${i1(o)}:${i2(o)}`);
      // 格子上要基本排满，斜着一条线不算阵列
      const filled = cells.size / (lines1.length * lines2.length);
      if (filled < 0.7 || cells.size !== list.length) continue;
      if (!bestGrid || lines1.length * lines2.length > bestGrid.rows * bestGrid.cols) {
        bestGrid = { rows: lines1.length, cols: lines2.length };
      }
    }
  }
  return bestGrid;
}

/**
 * 一组元素的排列方式：阵列（几行几列）、成排（一条线）、散乱
 */
function layoutOf(list) {
  // 投影到画面后，斜着排的一列课桌横向坐标会挤在一起，
  // 所以画面坐标与场景坐标都算一遍，哪个更像整齐排布就用哪个。
  const spreadOf = (key) => {
    const v = list.map((o) => o[key]);
    return Math.max(...v) - Math.min(...v);
  };

  const systems = [
    { u: 'centerX', v: 'centerY', tol: 1 },
    { u: 'sceneX', v: 'sceneZ', tol: 0.05 },
  ].filter((s) => list.every((o) => Number.isFinite(o[s.u]) && Number.isFinite(o[s.v])));
  if (!systems.length) systems.push({ u: 'centerX', v: 'centerY', tol: 1 });

  let best = null;
  for (const sys of systems) {
    const us = list.map((o) => o[sys.u]);
    const vs = list.map((o) => o[sys.v]);
    const gu = spacing(us, sys.tol);
    const gv = spacing(vs, sys.tol);
    const mean = (g) => g.reduce((s, v) => s + v, 0) / g.length;
    const dev = (g) => (g.length < 2 ? 1 : g.reduce((s, v) => s + Math.abs(v - mean(g)), 0) / g.length / mean(g));
    // 一维排列时另一维几乎不动（间距接近 0，被容差滤掉，剩不到两段），
    // 这时只按有间距的那个方向判断整齐程度
    const usable = gu.length >= 2 && gv.length >= 2;
    const stable = usable ? Math.max(dev(gu), dev(gv)) : 0;
    const score = (usable ? 2 : 1) - Math.min(stable, 1);
    if (!best || score > best.score) {
      best = {
        score, stable,
        spreadU: spreadOf(sys.u), spreadV: spreadOf(sys.v),
      };
    }
  }

  const n = list.length;
  const count = countOf(list);
  // 阵列只在"真实的几行几列"里才算：两个方向都得排得开、排得满。
  // 灯杆、行道树这种一路排开的只有一条线，按成排说。
  const grid = hasRowsAndCols(list);
  if (grid && count >= 4) {
    // 行列数按场景里的真实尺寸报：一行课桌是横着排的，行数永远小于列数
    const rows = Math.min(grid.rows, grid.cols);
    const cols = Math.max(grid.rows, grid.cols);
    return { kind: 'grid', rows, cols };
  }
  if (n >= 3 && best.stable < 0.3) {
    return { kind: 'line', along: best.spreadU >= best.spreadV ? '横排' : '竖排' };
  }
  if (best.spreadU > 1e-6 && best.spreadV > 1e-6
    && Math.min(best.spreadU, best.spreadV) / Math.max(best.spreadU, best.spreadV) > 0.45) {
    return { kind: 'scatter', spread: '散布在整片画面' };
  }
  return { kind: 'scatter', spread: best.spreadU >= best.spreadV ? '散落在横向一带' : '散落在纵向一带' };
}

/**
 * 已有场景用「整件名-部件名」保存拆件，统计时按整件识别。
 */
const PART_RE = /-(?:body|cab|window|windshield|light|wheel|roof|door|边框[上下左右]?|粉笔槽|桌面|桌斗|桌腿|座板|靠背|椅腿|吊杆|扇叶|电机|门扇|门框[上下左右侧]?|窗框[上下左右侧]?|上格|下格|窗台)-?\d*$/i;
const ORDINAL_RE = /(?:第\d+(?:列|排|台|件|张|把|扇|樘|个|座|盏|根|块))+$/u;

function objectName(object) {
  const name = (object.name || '').replace(PART_RE, '');
  if (!name || (name === String(object.id || '').replace(PART_RE, '') && /^[a-z][\w.-]*$/i.test(name))) {
    return object.label || name;
  }
  const prefix = `${object.label}-`;
  const specific = name.startsWith(prefix) ? name.slice(prefix.length) : name;
  return specific.replace(ORDINAL_RE, '').replace(/\d+$/, '').replace(/[-_]+$/, '')
    || object.label || name;
}

function combineParts(objects) {
  const byId = new Map();
  for (const object of objects) {
    const id = object.id || object.name;
    const root = id?.replace(PART_RE, '');
    if (!root) continue;
    const list = byId.get(root) || [];
    list.push(object);
    byId.set(root, list);
  }
  return [...byId.entries()].map(([id, parts]) => {
    const largest = parts.reduce((a, b) => b.coverage > a.coverage ? b : a);
    const anchor = parts.find((o) => o.id === id) || largest;
    const coverage = parts.reduce((sum, o) => sum + o.coverage, 0);
    return {
      ...anchor,
      id,
      displayName: objectName(anchor),
      coverage,
      ownCoverage: parts.reduce((sum, o) => sum + (o.ownCoverage ?? o.coverage), 0),
    };
  });
}

function displayName(object) {
  return object.displayName || objectName(object);
}

export function countOf(list) {
  const seen = new Set();
  for (const o of list) {
    const id = String(o.id || o.name || '');
    const m = id.match(PART_RE);
    if (m) seen.add(id.slice(0, id.length - m[0].length));
    else seen.add(id);
  }
  return Math.max(1, seen.size);
}

/**
 * 遮挡怎么念。
 * 被挡住的部分要给大模型讲清楚，否则它会把"只露半截的人"照着实测像素画成一堆小矮人。
 */
/**
 * 挡到只剩一线的东西等于画面上没有它，不进"看见了几件"的计数，也不写进描述。
 * 按露出的像素数判断：几百个像素在这类画面上只是边缘一条，形不成可辨认的东西。
 */
const GHOST_PIXELS = 400;
/** 露出不到自身轮廓这么多的，也不当成"看见了一件" */
const GHOST_SHARE = 0.05;
/** 至少挡掉这么多成，才值得在描述里提一句 */
const HIDE_TELL = 0.15;
/** 露出这么大一片、又是单件，才值得专门说一句"被挡住多少" */
const SPEAK_SHARE = 0.003;
/** 挡住了这件东西这么大一片，才算"挡它的东西" */
const BLOCKER_SHARE = 0.1;
/** 一类东西同时有这么多件被挡，就说整类相互遮挡，不再逐件点名 */
const GROUP_OVERLAP = 3;
/**
 * 一类元素在画面里可见这么多件，就只说很多，不报具体件数。
 * 门槛要高于"数得清"的规模：教室里 12 张课桌是能数清的，山林那种数不清的才说很多。
 */
const MANY_COUNT = 20;
/**
 * 这几类才值得单说遮挡：人挡了会画成小矮人，大件挡了会画错比例。
 * 地面、天空、墙本来就是被踩被挡的底，小件数量多，说了只是噪音。
 */
const OCCLUDE_TYPES = new Set(['人', '动物', '家具', '交通', '建筑', '植物']);

/** 几件怎么说：人、动物按个，家具按件 */
function measureOf(label) {
  const type = typeOfElement({ label });
  return type === '人' || type === '动物' ? '个' : '件';
}

/** 画面上还剩得下多少：像素太少或露出比例太低的都算出局。没做遮挡测量时按看得见算 */
function visibleEnough(o) {
  // 一个像素都没有，或者挡到只剩一线，等于画面上没有它
  if (o.pixels === 0) return false;
  if (!((o.hidden || 0) <= 1 - GHOST_SHARE)) return false;
  if (!Number.isFinite(o.pixels)) return true;
  if (!(o.pixels >= GHOST_PIXELS)) return false;
  return true;
}

/**
 * 遮挡怎么念。
 * 被挡住的部分要给大模型讲清楚，否则它会把"只露半截的人"照着实测像素画成一堆小矮人。
 */
const HIDE_WEIGHT = { 0.05: 3, 0.2: 2, 0.4: 1.5, 0.6: 1 }; // 挡住比例下限 → 影响权重
function hidText(h, type = '') {
  // 只有人才说得上"露出上半身"，树、桌椅这类不说身体部位
  if (h >= 0.75) return type === '人' ? '大部分被挡住，只露出上半身' : '大部分被挡住，只露出一点';
  if (h >= 0.6) return '大部分被挡住';
  if (h >= 0.4) return '约有一半被挡住';
  if (h >= 0.25) return '有一部分被挡住';
  return '被挡住一小部分';
}

/**
 * 出镜：这个人在画面里露到哪。出画和被人挡住是两回事——
 * 挡住是前面有东西，出画是画面框子把它切掉了。两者都只露半截，但出图要补的方向不同。
 * frameTop / frameBottom 是这件东西被画面上边、下边切掉的比例。
 * 只有人才说得上"身体部位"（上半身、膝盖以上）；桌椅这类只说露到哪一截。
 */
/** 出画只说立着的东西：地面、天花板、墙铺满镜头，说"出画一点点"没有意义 */
const FRAME_TYPES = new Set(['人', '动物', '植物', '家具', '道具', '交通', '建筑']);

function frameText(o) {
  if (!FRAME_TYPES.has(o.type)) return '';
  const top = o.frameTop || 0;
  const bottom = o.frameBottom || 0;
  const person = o.type === '人' || o.type === '动物';
  // 两头都切掉一大截的，人才有"只露出中段"这种说法；
  // 树冠伸出画面顶上、树身又探到地面以下，说的是"上面出画"，不是露出中段
  if (person && top >= 0.15 && bottom >= 0.15) {
    return `上下都出画，只露出中段，约占全身的 ${pct(Math.max(0, 1 - top - bottom))}`;
  }
  if (top < 0.02 && bottom < 0.02) return '';
  const whole = person ? '全身' : '完整高度';
  const cut = Math.max(top, bottom);
  if (top > bottom) {
    if (cut >= 0.85) return '几乎全部出画，只露出顶端一点';
    if (cut >= 0.55) return `上面出画，只露出下面一截，约占${whole}的 ${pct(1 - top)}`;
    if (cut >= 0.3) return person
      ? `上面出画，这是一个半身像，约占${whole}的 ${pct(1 - top)}`
      : `上面出画，只露出下面大半，约占${whole}的 ${pct(1 - top)}`;
    return `顶端出画一点点，约占${whole}的 ${pct(1 - top)}`;
  }
  if (cut >= 0.85) return '几乎全部出画，只露出底端一点';
  if (cut >= 0.55) return person
    ? `下面出画，只露出上半身，约占全身的 ${pct(1 - bottom)}`
    : `下面出画，只露出上面一截，约占${whole}的 ${pct(1 - bottom)}`;
  if (cut >= 0.3) return person
    ? `下面出画，只露出膝盖以上，约占全身的 ${pct(1 - bottom)}`
    : `下面出画，只露出上面大半，约占${whole}的 ${pct(1 - bottom)}`;
  return `底端出画一点点，约占${whole}的 ${pct(1 - bottom)}`;
}

/**
 * 遮住它的东西怎么说：同一类多件就报数量，不同类各说各的。
 * 只擦到边的东西不算挡：挡它的大件要占到它身上一大片才提，否则远处的一点地面也会被说成"被地面挡"。
 */
function blockerText(blockedBy, ownPixels = 0) {
  if (!blockedBy || !blockedBy.length) return '';
  const byLabel = new Map();
  for (const b of blockedBy) {
    const name = displayName(b);
    byLabel.set(name, (byLabel.get(name) || 0) + b.pixels);
  }
  const ranked = [...byLabel.entries()].sort((a, b) => b[1] - a[1]);
  // 挡住它的东西要占到它身上一大片才算数；都不够格时取最大的那个
  let use = ranked.filter(([, px]) => ownPixels > 0 && px >= ownPixels * BLOCKER_SHARE);
  if (!use.length) use = ranked.slice(0, 1);
  const entries = use.slice(0, 2);
  if (entries.length === 1) {
    const [name] = entries[0];
    return name.endsWith('面') ? `被${name}挡` : `被前面的${name}挡`;
  }
  // 两种以上挡的东西时，按"前置短语"拼，读起来才顺
  const parts = entries.map(([name]) => name);
  return `被前面的${parts[0]}和${parts[1]}挡`;
}

/** 括号里那句"（被前面的讲桌挡）"，没有挡的东西就整段不要 */
function blockerSuffix(blockedBy, ownPixels = 0) {
  const by = blockerText(blockedBy, ownPixels);
  return by ? `（${by}）` : '';
}

function detectArraysInner(objects, camera = {}) {
  const groups = new Map();
  // 场景坐标是世界坐标，物件表里存的是相对场景中心的局部坐标；
  // 统计几行几列时把两者合起来用，离镜头近的一排才不会被算成散乱。
  const ox = Number.isFinite(camera.originX) ? camera.originX : 0;
  const oz = Number.isFinite(camera.originZ) ? camera.originZ : 0;
  for (const o of objects) {
    const type = typeOfElement(o);
    if (!ARRAY_TYPES.has(type)) continue;
    if (o.coverage < 0.0008) continue;
    const key = displayName(o);
    if (key === '墙' || GROUND_RE.test(key) || CEILING_RE.test(key)) continue;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push({
      ...o,
      type,
      sceneX: Number.isFinite(o.worldX) ? o.worldX + ox : o.centerX,
      sceneZ: Number.isFinite(o.worldZ) ? o.worldZ + oz : o.centerY,
    });
  }
  const arrays = [];
  for (const list of groups.values()) {
    if (list.length < 3) continue;
    const label = displayName(list[0]);
    const total = list.reduce((s, o) => s + o.coverage, 0);
    if (total < 0.003) continue;

    // 朝向分布：先算每个成员相对镜头的朝向说法（正对镜头 / 背对镜头 / 朝左 / 朝右…），
    // 再按实际方向角做圆均值；两者都一致才算"朝向一致"。
    // 只看角度会把"一左一右各站一半、但都朝镜头"错判成一致，所以以画面说法为准。
    const dirOf = (o) => facingText(o.facing, camera);
    const known = list.filter((o) => TYPES[o.type]?.facing && Number.isFinite(o.facing));
    const byWord = new Map();
    for (const o of known) {
      const w = dirOf(o) || '朝向不明';
      byWord.set(w, (byWord.get(w) || 0) + 1);
    }
    let facing = { mode: 'unknown' };
    if (known.length >= 2) {
      const topWord = [...byWord.entries()].sort((a, b) => b[1] - a[1])[0];
      const share = topWord[1] / known.length;
      // 过半一致才算"一致"，不到一半的按"几拨"说，几个、朝哪边都讲清楚
      const parts = [...byWord.entries()].sort((a, b) => b[1] - a[1]);
      if (share >= 0.8) {
        facing = { mode: 'same', text: topWord[0], count: topWord[1] };
      } else if (byWord.size <= 3 && topWord[1] / known.length >= 0.5) {
        const rest = parts.slice(1).map(([w, c]) => `${c} 个${w}`).join('、');
        facing = { mode: 'split', text: `${topWord[1]} 个${topWord[0]}、${rest}` };
      } else if (byWord.size <= 3) {
        facing = { mode: 'split', text: parts.map(([w, c]) => `${c} 个${w}`).join('、') };
      } else {
        facing = { mode: 'mixed' };
      }
    }

    arrays.push({
      label,
      type: list[0].type,
      count: countOf(list),
      parts: list.length,
      coverage: total,
      layout: layoutOf(list),
      facing,
      members: list.map((o) => o.id),
      centerX: list.reduce((s, o) => s + o.centerX, 0) / list.length,
      centerY: list.reduce((s, o) => s + o.centerY, 0) / list.length,
      depth: list.reduce((s, o) => s + (o.depth || 0), 0) / list.length,
    });
  }
  return arrays.sort((a, b) => b.coverage - a.coverage);
}

/** 见 detectArraysInner：对外保留原名字与签名 */
export function detectArrays(objects, camera = {}) {
  return detectArraysInner(objects, camera);
}

/** 人数怎么念：几个、十几个、二十几个 */
function countText(n) {
  if (n < 20) return `${n} 个`;
  if (n < 30) return `二十几个`;
  if (n < 40) return `三十几个`;
  return `${Math.round(n / 10) * 10} 来个`;
}

/**
 * 生成一段中文画面描述。
 * @param {object} stats 一帧的像素统计（labels + 可选 objects）
 * @param {object} opts  { camera, colors: {'分类名': '#rrggbb'} 可选，给了就说明画面配色 }
 */
export function describeImage(stats, opts = {}) {
  const W = stats.width || 1;
  const H = stats.height || 1;
  const camera = opts.camera || {};
  const labels = (stats.labels || []).filter((l) => l.coverage > 0 && l.name);
  const rawObjects = stats.objects || [];
  const objects = combineParts(rawObjects.filter(visibleEnough)).map((o) => ({
    ...o,
    type: typeOfElement(o),
    cell: cellOf(o.centerX, o.centerY, W, H),
  }));
  const measuredLabels = new Set(rawObjects.map((o) => o.label || o.name));
  const labelFallbacks = labels.filter((l) => !measuredLabels.has(l.name));
  if (!objects.length && !labelFallbacks.length) return '这张图里没有可辨认的元素。';

  // 具体名称相同的整件按画面格子合并；没有逐件统计的表面仍用标签定位。
  const facets = [];
  for (const l of labelFallbacks) {
    const [x0, y0, x1, y1] = l.bbox;
    facets.push({
      name: l.name,
      label: l.name,
      type: typeOfElement(l),
      cell: cellOf(l.centerX, l.centerY, W, H),
      coverage: l.coverage,
      depth: l.depthMedian ?? l.meanDepth,
      count: 1,
      occluded: l.pixels / (Math.max(1, x1 - x0) * Math.max(1, y1 - y0)) < 0.45,
    });
  }
  const byCell = new Map();
  for (const o of objects) {
    const key = JSON.stringify([o.displayName, o.cell]);
    const list = byCell.get(key) || [];
    list.push(o);
    byCell.set(key, list);
  }
  for (const list of byCell.values()) {
    const anchor = list.reduce((a, b) => b.coverage > a.coverage ? b : a);
    const depths = list.map((o) => o.depth).filter(Number.isFinite).sort((a, b) => a - b);
    const worst = list.reduce((a, b) => (b.hidden || 0) > (a.hidden || 0) ? b : a);
    const hidden = worst.hidden || 0;
    facets.push({
      name: anchor.displayName,
      label: anchor.label,
      type: anchor.type,
      cell: anchor.cell,
      object: anchor,
      coverage: list.reduce((sum, o) => sum + o.coverage, 0),
      depth: depths[Math.floor(depths.length / 2)],
      count: list.length,
      manyHidden: list.filter((o) => (o.hidden || 0) >= HIDE_TELL).length >= 2,
      hidden: hidden >= HIDE_TELL ? hidden : 0,
    });
  }

  const band = bandSplit(facets);
  const items = facets
    .map((f) => ({ ...band(f), name: f.name }))
    .filter((i) => i.coverage >= 0.002 || TYPES[i.type]?.subject);

  const arrays = detectArrays(objects, camera);
  const groupedLabels = new Set(arrays.map((a) => a.label));

  // 每类元素数几件：只数画面里真看得见的，不是场景里摆了多少。
  // 大片山林那种数不清的，不报具体件数，只说很多。
  const visCount = new Map();
  for (const o of objects) {
    const k = o.displayName;
    visCount.set(k, (visCount.get(k) || 0) + 1);
  }
  const sayingOf = (label, n) => {
    if (n >= MANY_COUNT) return { text: '很多', vague: true };
    if (n >= 3) return { text: `${n} ${measureOf(label)}`, vague: false };
    return null;
  };

  // 每类里画面占比最大的那个物件：用来给单件元素补朝向与戏份
  const biggestObj = new Map();
  for (const o of objects) {
    const key = o.displayName;
    if (!biggestObj.has(key) || o.coverage > biggestObj.get(key).coverage) biggestObj.set(key, o);
  }
  const roleOf = (label) => biggestObj.get(label)?.role || '';

  const lines = [];

  // 1. 镜头
  const lens = lensInfo({ ...camera, width: W, height: H });
  if (lens.focal) lines.push(`画面 ${ratioText(W, H)}，${lens.focal} 毫米焦距，属于${lens.kind}。`);
  else lines.push(`画面 ${ratioText(W, H)}。`);

  // 2. 概览（同一类只报一次）
  const coverageByName = new Map();
  for (const i of items) coverageByName.set(i.name, (coverageByName.get(i.name) || 0) + i.coverage);
  const kinds = [...coverageByName].sort((a, b) => b[1] - a[1]);
  lines.push(`能辨认出 ${kinds.length} 类元素：${kinds.slice(0, 7).map(([name]) => name).join('、')}。`);

  // 3. 配色：场景给分类染了色才说，白模出图不说
  const colors = opts.colors || {};
  const order = ['人', '动物', '植物', '建筑', '室内', '家具', '道具', '交通', '水', '天空', '地形', '特效'];
  const colorEntries = Object.entries(colors)
    .filter(([name]) => items.some((i) => i.label === name))
    .map(([name, hex]) => ({ name, cn: colorName(hex) }))
    .filter((e) => e.cn);
  if (colorEntries.length) {
    colorEntries.sort((a, b) => {
      const ta = order.indexOf(TYPES[typeOfElement({ label: a.name })] || '');
      const tb = order.indexOf(TYPES[typeOfElement({ label: b.name })] || '');
      return (ta < 0 ? 99 : ta) - (tb < 0 ? 99 : tb);
    });
    lines.push(`画面按类型染色：${colorEntries.map((e) => `${e.name}是${e.cn}`).join('，')}。`);
  }

  // 4. 主要人物：主角、配角单独点出来，说清在哪、什么颜色、朝哪、在干什么位置
  const characterLine = (o) => {
    const banded = band(o);
    const parts = [`在${CELLS[o.cell]}，${banded.band}`];
    if (colors[o.label]) parts.push(`颜色${colorName(colors[o.label])}`);
    const dir = facingText(o.facing, camera);
    if (dir) parts.push(dir);
    // 先说出镜：只拍了上半身还是全身，这决定了出图画成什么样
    const framed = frameText(o);
    if (framed) parts.push(framed);
    else parts.push('全身都在画面里');
    parts.push(`约占画面 ${pct(o.coverage)}`);
    if (o.hidden >= HIDE_TELL) parts.push(`${hidText(o.hidden, o.type)}，${blockerText(o.blockedBy, o.ownPixels || o.pixels)}`);
    return `${o.role}：${o.name === o.role ? o.role : `${o.name}（${o.role}）`}，${parts.join('，')}。`;
  };
  const spokes = objects
    .filter((o) => o.type === '人' && (o.role === '主角' || o.role === '配角'))
    .sort((a, b) => (a.role === '主角' ? -1 : 1) - (b.role === '主角' ? -1 : 1) || b.coverage - a.coverage);
  const seenRole = new Set();
  for (const o of spokes) {
    const key = `${o.role}:${o.id}`;
    if (seenRole.has(key)) continue;
    seenRole.add(key);
    lines.push(characterLine(o));
  }

  // 出镜：被人挡住和出画要分开说。挡住是前面有东西，出画是画面框子切掉了，
  // 两者都只剩半截，但出图要往哪个方向补完全不同。这里只说出画的人。
  const framedOut = objects
    .filter((o) => o.type === '人'
      && !(o.role === '主角' || o.role === '配角')
      && Math.max(o.frameTop || 0, o.frameBottom || 0) >= 0.3)
    .sort((a, b) => Math.max(b.frameTop || 0, b.frameBottom || 0) - Math.max(a.frameTop || 0, a.frameBottom || 0))
    .slice(0, 2);
  const framedOutIds = new Set(framedOut.map((o) => o.id));
  for (const o of framedOut) {
    const who = o.name && o.name !== o.label && !/^[a-z]/i.test(o.name) ? o.name : o.label;
    lines.push(`${who}出镜：在${CELLS[o.cell]}，${frameText(o)}。`);
  }

  // 6. 遮挡：如果不说，大模型会照着实测像素把半截的人画成小矮人。
  // 一类东西同时有好几件被挡、又是成片出现的，就整类说一句相互遮挡，不逐件点名；
  // 只挡掉边角的不提；单件、又只剩小半露在外面的，才点名说挡掉多少。
  const occlusionLines = () => {
    const spoken = new Set(spokes.map((o) => o.id));
    const pool = objects.filter((o) => !spoken.has(o.id)
      && OCCLUDE_TYPES.has(o.type)
      && (o.hidden || 0) >= HIDE_TELL);

    const byLabel = new Map();
    for (const o of pool) {
      const k = o.displayName;
      if (!byLabel.has(k)) byLabel.set(k, []);
      byLabel.get(k).push(o);
    }

    const hit = [];
    for (const [label, list] of byLabel) {
      list.sort((a, b) => b.hidden - a.hidden);
      // 大面积露出、又是单件：点名说，挡掉多少、被谁挡都写清楚
      if (list.length === 1 && (list[0].ownCoverage || list[0].coverage) >= SPEAK_SHARE) {
        const o = list[0];
        hit.push({
          weight: o.hidden,
          text: `${label}在${CELLS[o.cell]}，${hidText(o.hidden, o.type)}${blockerSuffix(o.blockedBy, o.ownPixels || o.pixels)}`,
        });
        continue;
      }
      // 一类里有好几件被挡：整类说一句，讲清几件、在哪、挡掉多少
      if (list.length >= GROUP_OVERLAP) {
        const worst = list[0];
        const cells = [...new Set(list.map((o) => CELLS[o.cell]))];
        const where = cells.length === 1
          ? cells[0]
          : cells.length === 2 ? `${cells[0]}和${cells[1]}` : `${cells[0]}到${cells[cells.length - 1]}`;
        const n = visCount.get(label) || list.length;
        const saying = sayingOf(label, n);
        const howMany = saying ? saying.text : `${list.length} ${measureOf(label)}`;
        const least = Math.min(...list.map((o) => o.hidden));
        const spread = worst.hidden - least >= 0.2 ? '，其余挡得少一些' : '';
        hit.push({
          weight: worst.hidden,
          text: `${where}的 ${howMany} ${label}相互挡着，${hidText(worst.hidden, worst.type)}${spread}`,
        });
      }
    }
    if (!hit.length) return [];
    hit.sort((a, b) => b.weight - a.weight);
    return [
      `画面有遮挡：${hit.slice(0, 4).map((h) => h.text).join('；')}。`,
      '被挡住的部分仍在画面里，出图时要按原尺寸和理解补出来。',
    ];
  };

  // 5. 成组元素：说清几个、阵列还是散乱、朝向是否一致
  for (const a of arrays) {
    const measure = measureOf(a.label);
    // 件数用画面里看得见的，不是场景里摆的：成排的课桌被前排挡住，说出来的件数要和眼睛看到的一致
    const seen = visCount.get(a.label) || a.count;
    const saying = sayingOf(a.label, seen);
    const head = a.type === '人' && seen >= 4
      ? `画面里有 ${countText(seen)} 人物（${a.label}）`
      : `画面里有 ${saying ? saying.text : `${seen} ${measure}`} ${a.label}`;
    const lay = a.layout;
    let layoutText;
    if (lay.kind === 'grid') layoutText = `阵列排列，${lay.rows} 行 × ${lay.cols} 列`;
    else if (lay.kind === 'line') layoutText = `成${lay.along}排成一排`;
    else layoutText = `散乱排列，${lay.spread}`;
    const face = a.facing;
    let faceText = '';
    if (face.mode === 'same') faceText = `朝向一致，全部${face.text}`;
    else if (face.mode === 'mostly') faceText = `朝向大体一致，其中 ${face.count} 个${face.text}`;
    else if (face.mode === 'split') faceText = `朝向分成两拨，${face.text}`;
    else if (face.mode === 'mixed') faceText = '朝向各不相同';
    const role = roleOf(a.label);
    const roleText = role && role !== a.label ? `，戏份是${role}` : '';
    const parts = [head, layoutText];
    if (faceText) parts.push(faceText);
    lines.push(`${parts.join('，')}${roleText}（合计约占 ${pct(a.coverage)}）。`);
  }

  // 6. 遮挡：被挡到影响判断的，单独说清挡掉多少、被谁挡
  lines.push(...occlusionLines());

  // 7. 九宫格逐格
  const describeItem = (i) => {
    const name = i.count > 1 ? `${i.count} ${measureOf(i.name)} ${i.name}` : i.name;
    let s = `${name}（约占 ${pct(i.coverage)}，${i.band}`;
    // 人物、家具这类有正反面的元素，补一句朝向
    const obj = i.object;
    if (obj && TYPES[i.type]?.facing) {
      const dir = facingText(obj.facing, camera);
      if (dir) s += `，${dir}`;
    }
    const role = roleOf(i.name);
    if (role && role !== i.name) s += `，${role}`;
    if (colors[i.label]) s += `，颜色${colorName(colors[i.label])}`;
    // 出镜：这格里的人露到哪，一句话说清；前面已经单独说过出镜的类别，这里不再重复
    if (obj && !framedOutIds.has(obj.id)) {
      const framed = frameText(obj);
      if (framed) s += `，${framed}`;
    }
    // 一格里有好几件同类被挡时，只说"有些相互挡着"，不逐件重复同一句话
    if (i.hidden) s += `，${i.manyHidden ? '有些相互挡着' : hidText(i.hidden, i.type)}`;
    else if (i.occluded) s += '，被前方挡住一部分';
    return `${s}）`;
  };
  lines.push('画面按九宫格（从上到下、从左到右）看：');
  for (let cell = 0; cell < 9; cell++) {
    const inCell = items.filter((i) => i.cell === cell
      && !groupedLabels.has(i.name)
      && i.type !== '地形' && i.type !== '天空');
    const cellArrays = arrays.filter((a) => cellOf(a.centerX, a.centerY, W, H) === cell);
    if (!inCell.length && !cellArrays.length) continue;
    // 组的件数、排布和朝向已在总述中交代，这里只补位置。
    const parts = cellArrays.map((a) => a.label);
    // 同一格里按由近到远排
    const ordered = inCell.sort((a, b) => (a.depth ?? 0) - (b.depth ?? 0));
    for (const i of ordered) parts.push(describeItem(i));
    lines.push(`${CELLS[cell]}：${parts.join('；')}。`);
  }

  // 7. 兜底：地面与天空（这两类常常铺满整个下部或上部，按上中下说更准）
  const ground = items.filter((i) => GROUND_RE.test(i.name));
  const sky = items.filter((i) => CEILING_RE.test(i.name));
  const vertList = (list) => [...new Set(list.map((i) => ['上部', '中部', '下部'][Math.floor(i.cell / 3)]))].join('、');
  if (ground.length) {
    lines.push(`地面铺在画面${vertList(ground)}，合计约占 ${pct(ground.reduce((s, i) => s + i.coverage, 0))}。`);
  }
  if (sky.length) {
    lines.push(`天空或顶面在画面${vertList(sky)}，约占 ${pct(sky.reduce((s, i) => s + i.coverage, 0))}。`);
  }

  // 8. 最占画面的那个（成组的已经单独说过，不重复）
  const biggest = items.filter((i) => !groupedLabels.has(i.name)
    && !GROUND_RE.test(i.name) && !CEILING_RE.test(i.name))
    .sort((a, b) => b.coverage - a.coverage)[0];
  if (biggest && biggest.coverage > 0.15) {
    lines.push(`画面占比最大的是${biggest.name}，在${CELLS[biggest.cell]}，约占 ${pct(biggest.coverage)}。`);
  }

  return lines.join('\n');
}

/**
 * 给大模型看的结构化清单，比自然语言更省 token。
 */
export function labelSummary(stats) {
  const W = stats.width || 1;
  const H = stats.height || 1;
  const raw = (stats.labels || []).filter((l) => l.coverage > 0.001);
  if (!raw.length) return [];
  const band = bandSplit(raw);
  return raw
    .map((l) => band(l))
    .sort((a, b) => b.coverage - a.coverage)
    .map((l) => ({
      label: l.name,
      type: typeOfElement(l),
      coverage: Number((l.coverage * 100).toFixed(1)),
      cell: CELLS[cellOf(l.centerX, l.centerY, W, H)],
      depth: l.band,
      depthMin: Number((l.depthMin ?? 0).toFixed(2)),
      depthMax: Number((l.depthMax ?? 0).toFixed(2)),
      bbox: l.bbox,
    }));
}
