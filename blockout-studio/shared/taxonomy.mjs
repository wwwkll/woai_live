// 白模元素的类型与默认分类：短剧里常见的东西先定好，避免每个场景各起一套名字。
// 浏览器与 Node 共用。

/**
 * 类型是粗类，决定这个元素在画面描述里怎么被提及（要不要说朝向、要不要聚合）。
 * color 是彩色标注图里这类元素的默认颜色，场景的 palette 可以逐条覆盖。
 */
export const TYPES = {
  人: { color: '#d94f8a', subject: true, facing: true, note: '人物' },
  动物: { color: '#c9834a', subject: true, facing: true, note: '动物' },
  植物: { color: '#3f8f4f', subject: false, facing: false, note: '植物' },
  建筑: { color: '#c9a45a', subject: false, facing: true, note: '建筑构件' },
  室内: { color: '#cfc7b8', subject: false, facing: false, note: '室内构件' },
  家具: { color: '#8f7d63', subject: false, facing: true, note: '家具' },
  道具: { color: '#6a92c9', subject: false, facing: true, note: '道具' },
  交通: { color: '#7f8fa6', subject: false, facing: true, note: '交通工具' },
  水: { color: '#3f7fd9', subject: false, facing: false, note: '水面' },
  天空: { color: '#9fd0e8', subject: false, facing: false, note: '天空' },
  地形: { color: '#b9c4a8', subject: false, facing: false, note: '地面' },
  特效: { color: '#c9c9c9', subject: false, facing: false, note: '氛围效果' },
};

/** 短剧常见元素 → 类型。没列到的按名字里的关键字再猜一次。 */
export const DEFAULT_CATEGORIES = {
  主角: '人',
  配角: '人',
  群演: '人',
  路人: '人',
  老师: '人',
  学生: '人',
  医生: '人',
  护士: '人',
  警察: '人',
  保安: '人',
  店员: '人',
  顾客: '人',
  司机: '人',
  老人: '人',
  孩子: '人',
  婴儿: '人',
  人物: '人',

  猫: '动物',
  狗: '动物',
  鸟: '动物',
  动物: '动物',

  树: '植物',
  树林: '植物',
  花: '植物',
  花草: '植物',
  盆栽: '植物',

  房子: '建筑',
  楼房: '建筑',
  围墙: '建筑',
  门楼: '建筑',
  亭子: '建筑',
  桥: '建筑',
  屋顶: '建筑',
  尖顶: '建筑',
  台基: '建筑',
  栏板: '建筑',
  柱: '建筑',
  建筑: '建筑',

  墙: '室内',
  外墙: '室内',
  天花板: '室内',
  门: '室内',
  窗: '室内',
  窗户: '室内',
  花窗: '室内',
  舷窗: '室内',
  楼梯: '室内',
  梁: '室内',
  地面: '地形',
  地板: '地形',
  地形: '地形',
  山: '地形',
  草地: '地形',
  沙地: '地形',
  路面: '地形',
  马路: '地形',

  课桌: '家具',
  办公桌: '家具',
  桌子: '家具',
  餐桌: '家具',
  椅子: '家具',
  沙发: '家具',
  床: '家具',
  柜子: '家具',
  书架: '家具',

  杯子: '道具',
  手机: '道具',
  书本: '道具',
  电脑: '道具',
  餐具: '道具',
  花束: '道具',
  箱子: '道具',
  灯: '道具',
  招牌: '道具',
  电视: '道具',
  模型: '道具',
  彩窗: '道具',

  汽车: '交通',
  轿车: '交通',
  自行车: '交通',
  公交车: '交通',
  电动车: '交通',

  湖: '水',
  河: '水',
  水坑: '水',
  瀑布: '水',
  泳池: '水',
  水: '水',

  天空: '天空',
  云: '天空',
  太阳: '天空',
  月亮: '天空',
  星星: '天空',

  雨: '特效',
  雾: '特效',
  烟: '特效',
  火光: '特效',
};

const TYPE_HINTS = [
  [/人|老师|学生|医生|护士|警|兵|客|员|孩子|娃|婴|老/, '人'],
  [/猫|狗|鸟|马|牛|羊|动物/, '动物'],
  [/树|花|草|叶|藤|盆栽|林/, '植物'],
  [/楼|房|屋|墙|院|桥|塔|亭|殿|寺|门楼|屋顶/, '建筑'],
  [/窗|门|天花|地板|楼梯|梁|柱|台|栏/, '室内'],
  [/桌|椅|床|柜|架|沙发|凳/, '家具'],
  [/车|船|机|轿/, '交通'],
  [/湖|河|海|水|瀑|雨|泳/, '水'],
  [/云|天|日|月|星|阳/, '天空'],
  [/雾|烟|火|光|影/, '特效'],
  [/地|山|草|沙|路|土/, '地形'],
];

/** 推断一个元素的类型：显式 type 优先，其次按分类名查表，再按关键字猜，最后归道具。 */
export function typeOfElement(element = {}) {
  // 染色区的 type 是几何形状（ellipse/polygon），不是类型，按分类名推断
  const explicit = element.shape === 'patch' ? null : element.type;
  if (explicit && TYPES[explicit]) return explicit;
  for (const key of [element.label, element.name]) {
    if (key && DEFAULT_CATEGORIES[key]) return DEFAULT_CATEGORIES[key];
  }
  for (const key of [element.label, element.name]) {
    if (!key) continue;
    for (const [re, type] of TYPE_HINTS) if (re.test(key)) return type;
  }
  return '道具';
}

/** 按分类给默认颜色：分类表里有就用表里的，没有就按类型颜色。 */
export function defaultColorOf(element = {}) {
  const type = typeOfElement(element);
  return TYPES[type]?.color || '#cfd3d8';
}

/** 中文颜色名：画面描述里不能报十六进制色值，人读不懂。 */
const HUE_NAMES = [
  [0, 15, '红'], [15, 40, '橙'], [40, 65, '黄'], [65, 155, '绿'],
  [155, 190, '青'], [190, 250, '蓝'], [250, 290, '紫'], [290, 335, '紫红'], [335, 361, '红'],
];

function hexToHsl(hex) {
  const m = String(hex || '').trim().match(/^#?([0-9a-f]{6})$/i);
  if (!m) return null;
  const n = parseInt(m[1], 16);
  const r = ((n >> 16) & 255) / 255, g = ((n >> 8) & 255) / 255, b = (n & 255) / 255;
  const max = Math.max(r, g, b), min = Math.min(r, g, b);
  const l = (max + min) / 2;
  const d = max - min;
  const s = d === 0 ? 0 : d / (1 - Math.abs(2 * l - 1));
  let h = 0;
  if (d !== 0) {
    if (max === r) h = ((g - b) / d) % 6;
    else if (max === g) h = (b - r) / d + 2;
    else h = (r - g) / d + 4;
    h *= 60;
    if (h < 0) h += 360;
  }
  return { h, s, l };
}

/** 把 #rrggbb 说成中文颜色名，例如 #3f8f4f → 绿、#16202a → 黑、#cfd3d8 → 浅灰 */
export function colorName(hex) {
  const hsl = hexToHsl(hex);
  if (!hsl) return '';
  const { h, s, l } = hsl;
  if (l >= 0.93) return '白';
  if (s < 0.12) {
    if (l < 0.16) return '黑';
    if (l < 0.4) return '深灰';
    if (l < 0.7) return '灰';
    return '浅灰';
  }
  const base = HUE_NAMES.find(([lo, hi]) => h >= lo && h < hi)?.[2] || '灰';
  // 绿色单独用一套自然色名：树、草、山几种绿常在同一张图里挨着出现，
  // 只靠「深/浅」区分不开。按饱和度和明度落到墨绿、翠绿、草绿、黄绿、灰绿、粉绿这几个词上。
  if (base === '绿') {
    if (l < 0.24) return '墨绿';
    if (s < 0.16) return l > 0.6 ? '灰白绿' : '灰绿';
    if (s < 0.26) return l > 0.6 ? '粉绿' : '灰绿';
    if (h < 95) return l > 0.62 ? '浅绿' : l > 0.5 ? '黄绿' : '草绿';
    if (h < 135) return l > 0.62 ? '浅绿' : l > 0.44 ? '翠绿' : l > 0.34 ? '深绿' : '暗绿';
    return l > 0.55 ? '浅绿' : '深绿';
  }
  // 米色、奶白一类低饱和的暖色是墙和天花板的常见颜色，不能跟橙、棕混成一个词。
  if ((base === '橙' || base === '黄') && s < 0.4 && l > 0.6) return l > 0.8 ? '米白' : '米色';
  // 黄色相里、明度偏低又不算饱和的是棕色，不能说成「橙」。
  // 木头、地板、柜子、纸箱都落在这块，原来说「橙」，一间餐厅几种木头全变成同一个词。
  // 棕也分深浅：暗棕（深木色）、棕（常见木色）、红棕（偏红偏艳的木料和砖）、浅棕（原木、纸箱）。
  const isBrown = (base === '橙' || base === '黄') && l < 0.6 && s < 0.7;
  if (isBrown) {
    // 木材的明度都挤在 0.3—0.5，只按明度分不开，饱和度也要参与：
    // 偏红的实木（红棕）、常见的柜桌木色（棕）、发灰的旧木（灰棕）、原木和纸箱（浅棕）。
    if (s > 0.45 && l > 0.42) return '红棕';
    if (s < 0.26) return '灰棕';
    if (l < 0.33) return '暗棕';
    if (l < 0.42) return '棕';
    if (l < 0.49) return '浅棕';
    return '米棕';
  }
  // 其余色相按明度分档：墨 / 深 / 暗 / 中 / （原色） / 亮 / 浅 / 白。
  // 原来只有三档且边界很远（<0.25、>0.75），中间一大段都落到同一个词，
  // 画面里明明有好几种色阶，描述里却全是同一个词。
  if (l < 0.24) return (l < 0.13 ? '墨' : '深') + base;
  if (l < 0.30) return '暗' + base;
  if (l < 0.38) return '中' + base;
  if (l > 0.86) return '白' + base;
  if (l > 0.72) return '浅' + base;
  if (l > 0.58) return '亮' + base;
  return base;
}
