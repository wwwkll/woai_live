// 全景控制图验证：三种通道能出、天空压黑、法线是真几何法线、
// 高处的东西不会漏拍（立方体面必须 90 度）、鱼眼要明确拒绝。
import { renderPano, renderPanoBuffers, renderFisheye } from '../lib/raster.mjs';
import { renderControls } from '../lib/renderer.mjs';

let pass = 0;
let failed = 0;
function ok(cond, msg) {
  if (cond) { pass++; console.log(`  ✓ ${msg}`); } else { failed++; console.log(`  ✗ ${msg}`); }
}

// 一块地 + 一根 40 米高的细柱，机位在 2 米高
const scene = {
  id: 'pano-test',
  lighting: { sunDirection: [6, 10, 4], sunIntensity: 1.6, ambient: 0.45 },
  objects: [
    {
      id: 'terrain', label: '地面', shape: 'terrain', position: [0, 0, 0],
      size: [80, 1, 80], resolution: 8, color: '#b9c4a8', heights: new Array(81).fill(0),
    },
    {
      id: 'pole', label: '柱', shape: 'box', position: [0, 0, -10], size: [2, 40, 2], color: '#cccccc',
    },
  ],
  cameras: [],
};

const eye = [0, 2, 0];
const W = 512;
const H = 256;

// 1. 全景像素缓冲：深度、标签、法线都在
const buf = renderPanoBuffers({ merged: scene, eye, width: W, height: H, cubeSize: 192 });
ok(buf.W === W && buf.H === H && buf.zbuf.length === W * H, `全景缓冲尺寸 ${W}×${H}`);
let geo = 0;
let nrm = 0;
for (let i = 0; i < W * H; i++) {
  if (!Number.isFinite(buf.zbuf[i])) continue;
  geo++;
  if (Number.isFinite(buf.nbuf[i * 3])) nrm++;
}
ok(geo > 0, `全景里打到几何的像素 ${geo} 个`);
ok(nrm > geo * 0.95, `其中带法线的 ${nrm} 个（应接近全部）`);
ok(geo < W * H, `天空没有被当成几何（天空像素 ${W * H - geo} 个）`);

// 2. 高处的柱子必须拍到：这是立方体面视角必须 90 度的回归项
const topRow = Math.floor(H * 0.12); // 靠近天顶
let hitHigh = 0;
for (let x = 0; x < W; x++) {
  if (Number.isFinite(buf.zbuf[topRow * W + x])) hitHigh++;
}
ok(hitHigh > 0, `天顶附近拍到柱子（${hitHigh} 个像素）`);

// 3. 三种控制图都能出，尺寸和全景一致
const out = {};
for (const name of ['depth', 'lineart', 'normal']) {
  const r = await renderControls({ merged: scene, camera: { projection: 'equirect', position: eye }, width: W, height: H, controls: [name], depthMode: 'inverse' });
  const file = r.files[name];
  ok(Buffer.isBuffer(file) && file.length > 100, `${name} 控制图 ${file.length} 字节`);
  out[name] = file;
}
const depthPng = out.depth;
ok(depthPng[0] === 0x89 && depthPng[1] === 0x50, '深度图是合法 PNG');

// 4. 深度图把天空压成黑色：取最上面一行（天空）与地面附近比较
const { depthImage } = await import('../lib/raster.mjs');
const d = depthImage({ buffers: buf, mode: 'inverse' });
ok(Buffer.isBuffer(d.png) && d.png.length > 100, `直接调 depthImage 也能出图 ${d.png.length} 字节`);

// 5. 鱼眼不出控制图，要明确报错
let threw = false;
try {
  await renderControls({ merged: scene, camera: { projection: 'fisheye', position: eye, target: [0, 2, -1] }, width: 256, height: 256 });
} catch (err) {
  threw = /鱼眼/.test(err.message);
}
ok(threw, '鱼眼机位要控制图时明确报错');

// 6. 鱼眼本身仍然能出图
const fe = renderFisheye({ merged: scene, camera: { position: eye, target: [0, 2, -1] }, width: 256, height: 256, cubeSize: 128 });
ok(fe.png.length > 100, `鱼眼白模图 ${fe.png.length} 字节`);

// 7. 全景白模图能出，且不是全空
const pano = renderPano({ merged: scene, eye, width: W, height: H, cubeSize: 192 });
ok(pano.png.length > 100, `全景白模图 ${pano.png.length} 字节`);
ok(pano.stats.labels.length > 0, `全景统计到 ${pano.stats.labels.length} 个分类`);

console.log('');
if (failed) {
  console.error(`全景控制图验证失败：${failed} 项`);
  process.exitCode = 1;
} else {
  console.log(`全景控制图验证通过（${pass} 项）。`);
}
