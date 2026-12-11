// 画面描述验证：镜头分档、九宫格、由近到远、成排元素、朝向、只描述出现的元素。
import { describeImage, lensInfo, facingText, cellOf, detectArrays } from '../shared/describe.mjs';
import { typeOfElement, TYPES, colorName } from '../shared/taxonomy.mjs';

let pass = 0;
let failed = 0;
function ok(cond, msg) {
  if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { failed++; console.log(`  ✗ ${msg}`); }
}

// ---- 类型推断 ----
ok(typeOfElement({ label: '主角' }) === '人', '主角归到人');
ok(typeOfElement({ label: '课桌' }) === '家具', '课桌归到家具');
ok(typeOfElement({ label: '树' }) === '植物', '树归到植物');
ok(typeOfElement({ label: '湖' }) === '水', '湖归到水');
ok(typeOfElement({ label: '云' }) === '天空', '云归到天空');
ok(typeOfElement({ label: '某种没见过的东西' }) === '道具', '认不出来时归道具');
ok(typeOfElement({ label: '湖', shape: 'patch', type: 'ellipse' }) === '水', '染色区的 shape.type 不当成类型');

// ---- 镜头分档 ----
ok(lensInfo({ lens: 18 }).kind === '超广角', '18 毫米是超广角');
ok(lensInfo({ lens: 35 }).kind === '广角', '35 毫米是广角');
ok(lensInfo({ lens: 50 }).kind === '标准', '50 毫米是标准');
ok(lensInfo({ lens: 85 }).kind === '中长焦', '85 毫米是中长焦');
ok(lensInfo({ lens: 200 }).kind === '长焦', '200 毫米是长焦');
ok(lensInfo({ fov: 55 }).focal > 20 && lensInfo({ fov: 55 }).focal < 30, '55 度视角反算出约 23 毫米');

// ---- 朝向 ----
const cam = { position: [0, 1.5, 5], target: [0, 1.2, 0] };
ok(facingText(0, cam) === '正对镜头', '朝 +Z 的物体正对镜头');
ok(facingText(180, cam) === '背对镜头', '朝 -Z 的物体背对镜头');
ok(facingText(90, cam) === '朝向画面右侧', '朝 +X 的物体朝画面右侧');
ok(facingText(-90, cam) === '朝向画面左侧', '朝 -X 的物体朝画面左侧');

// ---- 九宫格 ----
ok(cellOf(10, 10, 300, 300) === 0, '左上角是左上格');
ok(cellOf(150, 150, 300, 300) === 4, '正中间是正中格');
ok(cellOf(290, 290, 300, 300) === 8, '右下角是右下格');

// ---- 成排检测 ----
const desks = Array.from({ length: 5 }, (_, i) => ({
  id: `d${i}`, label: '课桌', facing: 0, coverage: 0.03, centerX: 100 + i * 20, centerY: 200, depth: 5,
}));
const arrays = detectArrays(desks, cam);
ok(arrays.length === 1 && arrays[0].count === 5, '五张同朝向的课桌识别成一组');
ok(arrays[0].layout.kind === 'line', '一排课桌说成成排，不说成阵列');
ok(detectArrays(desks.slice(0, 2), cam).length === 0, '只有两张不算成排');

// 3 行 4 列的课桌：点阵要报出几行几列
const gridded = [];
for (let r = 0; r < 3; r++) {
  for (let c = 0; c < 4; c++) {
    gridded.push({
      id: `grid-${r}-${c}`, label: '课桌', facing: 0, coverage: 0.02,
      centerX: 80 + c * 40, centerY: 120 + r * 40, depth: 5, worldX: c * 2, worldZ: r * 2,
    });
  }
}
const g = detectArrays(gridded, cam)[0];
ok(g.count === 12 && g.layout.kind === 'grid' && g.layout.rows === 3 && g.layout.cols === 4,
  '三行四列的课桌报成阵列，3 行 × 4 列');

// 朝向统计：一致、两拨、各不相同
const facingSame = Array.from({ length: 5 }, (_, i) => ({
  id: `p${i}`, label: '学生', facing: 0, coverage: 0.02, centerX: 60 + i * 30, centerY: 150, depth: 5,
}));
ok(detectArrays(facingSame, cam)[0].facing.mode === 'same', '五个都朝镜头的学生判成朝向一致');

const facingSplit = facingSame.map((o, i) => ({ ...o, facing: i % 2 ? 90 : -90 }));
const splitFacing = detectArrays(facingSplit, cam)[0].facing;
ok(splitFacing.mode === 'split' && splitFacing.text.includes('朝向画面'), '一半朝左一半朝右判成两拨，并说明各几个');

// 部件拆分的物件不能被数成好几个：一辆车有车身和车窗
const carParts = [
  { id: 'car-1-body', label: '汽车', facing: 0, coverage: 0.02, centerX: 100, centerY: 150, depth: 5 },
  { id: 'car-1-window', label: '汽车', facing: 0, coverage: 0.01, centerX: 100, centerY: 140, depth: 5 },
  { id: 'car-1-light', label: '汽车', facing: 0, coverage: 0.01, centerX: 100, centerY: 160, depth: 5 },
  { id: 'car-2-body', label: '汽车', facing: 0, coverage: 0.02, centerX: 160, centerY: 150, depth: 7 },
  { id: 'car-2-window', label: '汽车', facing: 0, coverage: 0.01, centerX: 160, centerY: 140, depth: 7 },
  { id: 'car-2-light', label: '汽车', facing: 0, coverage: 0.01, centerX: 160, centerY: 160, depth: 7 },
];
ok(detectArrays(carParts, cam)[0].count === 2, '两辆车的六个部件算成两辆车');

// ---- 完整描述：只描述出现在画面里的元素 ----
const stats = {
  width: 300,
  height: 300,
  labels: [
    { name: '地面', coverage: 0.4, centerX: 150, centerY: 260, bbox: [0, 200, 300, 300], pixels: 36000, depthMedian: 8, depthMin: 3, depthMax: 20 },
    { name: '主角', coverage: 0.12, centerX: 150, centerY: 150, bbox: [110, 80, 190, 260], pixels: 10800, depthMedian: 4, depthMin: 3.8, depthMax: 4.2 },
    { name: '树', coverage: 0.04, centerX: 40, centerY: 110, bbox: [20, 60, 60, 180], pixels: 3600, depthMedian: 12, depthMin: 11, depthMax: 13 },
    { name: '背景山', coverage: 0, centerX: 0, centerY: 0, bbox: [0, 0, 0, 0], pixels: 0, depthMedian: 0, depthMin: 0, depthMax: 0 },
  ],
  objects: [
    { id: 'lead', name: '主角', label: '主角', facing: 0, coverage: 0.12, centerX: 150, centerY: 150, depth: 4 },
    { id: 'tree', name: '树一', label: '树', facing: 0, coverage: 0.04, centerX: 40, centerY: 110, depth: 12 },
  ],
};
const text = describeImage(stats, { camera: { ...cam, lens: 50, width: 300, height: 300 } });
ok(text.includes('50 毫米') && text.includes('标准'), '先说镜头参数');
ok(text.includes('正中'), '按九宫格定位');
ok(text.includes('主角'), '画面里有的元素会写进去');
ok(text.includes('正对镜头'), '人物带朝向');
ok(!text.includes('背景山'), '一个像素都没有的元素不写');
ok(!text.includes('undefined'), '没有残留的占位词');

// 同一个分类下的不同物件仍要点名，可见部件只算成一件。
const fixtures = [
  { id: '指示牌', name: '指示牌', label: '固定装置', centerX: 230, centerY: 60 },
  { id: '指示牌-边框上', name: '指示牌-边框上', label: '固定装置', centerX: 229, centerY: 50 },
  { id: '栏杆', name: '栏杆', label: '固定装置', centerX: 60, centerY: 180 },
  { id: '挡车柱1', name: '挡车柱1', label: '固定装置', centerX: 70, centerY: 240 },
  { id: '挡车柱2', name: '挡车柱2', label: '固定装置', centerX: 95, centerY: 240 },
  { id: '挡车柱3', name: '挡车柱3', label: '固定装置', centerX: 120, centerY: 240 },
].map((o) => ({ ...o, coverage: 0.02, pixels: 1800, depth: 5 }));
const fixtureText = describeImage({
  width: 300, height: 300,
  labels: [{ name: '固定装置', coverage: 0.12 }],
  objects: fixtures,
});
ok(/右上：.*指示牌（约占 4%/.test(fixtureText) && fixtureText.includes('栏杆'), '不同物件按具体名称和画面位置描述');
ok(!fixtureText.includes('边框上') && !fixtureText.includes('固定装置'), '边框跟随整件，分类不替代可见物件名');
ok(/3 件 挡车柱，成横排/.test(fixtureText), '编号不同的同种物件合成一组');

// 遮挡：被挡掉小半的人要说出来，并指明被谁挡
const occluded = describeImage({
  width: 300,
  height: 300,
  labels: [
    { name: '地面', coverage: 0.5, centerX: 150, centerY: 250, bbox: [0, 200, 300, 300], pixels: 45000, depthMedian: 8, depthMin: 3, depthMax: 20 },
    { name: '学生', coverage: 0.05, centerX: 150, centerY: 150, bbox: [120, 100, 180, 220], pixels: 4500, depthMedian: 5, depthMin: 4, depthMax: 6 },
    { name: '课桌', coverage: 0.08, centerX: 150, centerY: 200, bbox: [100, 180, 200, 230], pixels: 7200, depthMedian: 4, depthMin: 3.5, depthMax: 4.5 },
  ],
  objects: [
    { id: 'stu', name: '学生甲', label: '学生', facing: 0, coverage: 0.05, centerX: 150, centerY: 150, depth: 5, hidden: 0.45, blockedBy: [{ name: '课桌3', label: '课桌', pixels: 1200 }] },
    { id: 'desk', name: '课桌3', label: '课桌', facing: 0, coverage: 0.08, centerX: 150, centerY: 200, depth: 4, hidden: 0, blockedBy: [] },
  ],
}, { camera: { ...cam, lens: 50, width: 300, height: 300 } });
ok(occluded.includes('约有一半被挡住'), '挡掉大半的人要说清楚');
ok(occluded.includes('课桌'), '要说出被什么挡住');

// 被挡得看不出来的东西不写
const hiddenAway = describeImage({
  width: 300,
  height: 300,
  labels: [
    { name: '地面', coverage: 0.9, centerX: 150, centerY: 250, bbox: [0, 200, 300, 300], pixels: 81000, depthMedian: 8, depthMin: 3, depthMax: 20 },
  ],
  objects: [
    { id: 'ghost', name: '路人乙', label: '路人', facing: 0, coverage: 0, centerX: 150, centerY: 150, depth: 5, hidden: 0.99, ownCoverage: 0.05, blockedBy: [] },
  ],
}, { camera: { ...cam, lens: 50, width: 300, height: 300 } });
ok(!hiddenAway.includes('路人乙'), '被挡得看不见的人不写进描述');

// 一类里好几件被挡：整类说一句相互遮挡，不逐件点名
const crowd = [];
for (let i = 1; i <= 4; i++) {
  crowd.push({ id: `c${i}`, name: `群演${i}`, label: '群演', facing: 0, coverage: 0.02, centerX: 70 + i * 50, centerY: 150, depth: 5, pixels: 20000, ownPixels: 20000, ownCoverage: 0.02, hidden: 0, blockedBy: [] });
}
for (let i = 1; i <= 4; i++) {
  crowd.push({ id: `h${i}`, name: `群演2${i}`, label: '群演', facing: 0, coverage: 0.012, centerX: 80 + i * 45, centerY: 170, depth: 5, pixels: 9000, ownPixels: 30000, ownCoverage: 0.03, hidden: 0.7, blockedBy: [{ name: '群演1', label: '群演', pixels: 18000 }] });
}
const crowdText = describeImage({
  width: 300, height: 300, labels: [{ name: '地面', coverage: 0.9, centerX: 150, centerY: 250, bbox: [0, 200, 300, 300], pixels: 81000, depthMedian: 8 }], objects: crowd,
}, { camera: { ...cam, lens: 50, width: 300, height: 300 } });
const crowdLine = crowdText.split('\n').find((l) => l.startsWith('画面有遮挡')) || '';
ok(crowdLine.includes('相互挡着'), '同类多件被挡时说相互遮挡');
ok(!/群演2[1-4]/.test(crowdLine), '同类多件被挡时不逐件点名');
ok(crowdText.includes('8 个'), '报的是画面里看得见的件数，不是场景里摆的件数');

// 只露出一线的不算看得见，不进数量
const ghostly = crowd.map((o) => (o.id === 'c1'
  ? { ...o, pixels: 120, hidden: 0.99 }
  : o));
const ghostText = describeImage({
  width: 300, height: 300, labels: [{ name: '地面', coverage: 0.9, centerX: 150, centerY: 250, bbox: [0, 200, 300, 300], pixels: 81000, depthMedian: 8 }], objects: ghostly,
}, { camera: { ...cam, lens: 50, width: 300, height: 300 } });
ok(!ghostText.includes('8 个 群演相互') && !ghostText.includes('8 个'), '挡到只剩一线的件数不计入');
ok(!ghostText.includes('只露出上半身') || !ghostText.includes('树'), '树不说露出上半身');

// 出镜：只拍了上半身要说清楚，不能只报占画面多少
const framed = describeImage({
  width: 300, height: 300,
  labels: [{ name: '地面', coverage: 0.6, centerX: 150, centerY: 250, bbox: [0, 180, 300, 300], pixels: 54000, depthMedian: 8 }],
  objects: [
    { id: 'lead', name: '主角', label: '主角', role: '主角', facing: 0, coverage: 0.1, centerX: 150, centerY: 150, depth: 5, pixels: 9000, ownPixels: 9000, ownCoverage: 0.1, hidden: 0, blockedBy: [], frameTop: 0.45, frameBottom: 0 },
  ],
}, { camera: { ...cam, lens: 50, width: 300, height: 300 } });
ok(framed.includes('上面出画'), '只拍上半身时要说明上面出画');
ok(framed.includes('约占全身'), '出镜要说露到全身的多少');
ok(!framed.includes('上下都出画'), '只切一头时不说成上下都出画');

// 全身都在画面里时也说一句，跟出镜的区分开
const whole = describeImage({
  width: 300, height: 300,
  labels: [{ name: '地面', coverage: 0.6, centerX: 150, centerY: 250, bbox: [0, 180, 300, 300], pixels: 54000, depthMedian: 8 }],
  objects: [
    { id: 'lead', name: '主角', label: '主角', role: '主角', facing: 0, coverage: 0.1, centerX: 150, centerY: 150, depth: 5, pixels: 9000, ownPixels: 9000, ownCoverage: 0.1, hidden: 0, blockedBy: [] },
  ],
}, { camera: { ...cam, lens: 50, width: 300, height: 300 } });
ok(whole.includes('全身都在画面里'), '全身入画时明确说是全身');

// 桌椅这类不说"上半身""膝盖"，只有人才说身体部位
const chairOut = describeImage({
  width: 300, height: 300,
  labels: [
    { name: '地面', coverage: 0.4, centerX: 150, centerY: 250, bbox: [0, 180, 300, 300], pixels: 36000, depthMedian: 8 },
    { name: '椅', coverage: 0.12, centerX: 150, centerY: 200, bbox: [110, 140, 190, 260], pixels: 10800, depthMedian: 4 },
  ],
  objects: [
    { id: 'ch', name: '椅子一', label: '椅', facing: 0, coverage: 0.12, centerX: 150, centerY: 200, depth: 4, pixels: 10800, ownPixels: 10800, ownCoverage: 0.12, hidden: 0, blockedBy: [], frameBottom: 0.6 },
  ],
}, { camera: { ...cam, lens: 50, width: 300, height: 300 } });
ok(!chairOut.includes('上半身') && !chairOut.includes('膝盖'), '桌椅不说身体部位');
ok(chairOut.includes('下面出画'), '桌椅出画同样要说清');

// 空帧
ok(describeImage({ width: 10, height: 10, labels: [] }).includes('没有可辨认'), '空画面有明确说法');

// ---- 颜色名：同图里不同色不能叫成同一个词 ----
// 原来只按「深/浅」三档粗分，一片树林里几种绿全说成「绿」，
// 木色全说成「橙」。这里钉住几个常见色各自的说法。
ok(colorName('#3f7f45') !== colorName('#7fa85f'), '两种不同的绿不能说成同一个词');
ok(colorName('#7fa85f') !== colorName('#a8c48f'), '草绿和浅绿要分开');
ok(colorName('#2f5e34') !== colorName('#3f7f45'), '墨绿和深绿要分开');
ok(/棕/.test(colorName('#8a5f3c')), '木色要说成棕，不能说成橙');
ok(/棕/.test(colorName('#a8703f')), '偏红的木色也要说成棕');
ok(colorName('#8a5f3c') !== colorName('#a8703f'), '两种木色要分开');
ok(/米/.test(colorName('#c9b191')), '米色墙面不能说成橙');
ok(!/绿/.test(colorName('#93a08a')), '发灰的山体不能说成绿');

console.log('');
if (failed) {
  console.error(`画面描述验证失败：${failed} 项`);
  process.exitCode = 1;
} else {
  console.log(`画面描述验证通过（${pass} 项）。`);
}
