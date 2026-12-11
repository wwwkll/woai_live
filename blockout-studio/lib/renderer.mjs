// 按机位出图：纯 CPU 光栅化，不启动浏览器、不占显卡。
// 支持普通透视、360 全景（等距柱状）、鱼眼（等距投影）。
import fs from 'node:fs/promises';
import path from 'node:path';
import { renderScene, renderPano, renderPanoBuffers, renderFisheye, renderBuffers, depthImage, lineartImage, normalImage, renderLabelMap, mergedForControl } from './raster.mjs';

function projectionOf(cam) {
  return cam.projection || 'perspective';
}

function sizeOf(cam, width, height) {
  if (projectionOf(cam) === 'equirect') {
    return { w: cam.width || 4096, h: cam.height || 2048 };
  }
  if (projectionOf(cam) === 'fisheye') {
    const w = cam.width || 1024;
    return { w, h: cam.height || w };
  }
  return { w: cam.width || width, h: cam.height || height };
}

function suffixOf(cam) {
  const p = projectionOf(cam);
  return p === 'perspective' ? '' : `-${p}`;
}

/**
 * @param {object} opts
 * @param {object} opts.merged 合并后的场景（objects + cameras，可选 lighting）
 * @param {Array} opts.cameras 要拍的机位
 * @param {number} [opts.width]
 * @param {number} [opts.height]
 * @param {string} [opts.outDir] 输出目录，给了就落盘
 */
export async function renderCameras({ merged, cameras, width = 1280, height = 720, outDir = null }) {
  const shots = [];
  for (const cam of cameras) {
    const { w, h } = sizeOf(cam, width, height);
    const t0 = Date.now();
    let png;
    let stats;
    if (projectionOf(cam) === 'equirect') {
      ({ png, stats } = renderPano({ merged, eye: cam.position, width: w, height: h, cubeSize: cam.cubeSize || 1024, yaw: cam.yaw || 0 }));
    } else if (projectionOf(cam) === 'fisheye') {
      ({ png, stats } = renderFisheye({ merged, camera: cam, width: w, height: h, cubeSize: cam.cubeSize || 1024, fovDeg: cam.fisheyeFov || 180 }));
    } else {
      ({ png, stats } = renderScene({ merged, camera: cam, width: w, height: h, supersample: cam.supersample ?? 2 }));
    }
    const name = `${merged.id || 'scene'}-${cam.id || 'cam'}${suffixOf(cam)}-${w}x${h}.png`;
    const rec = { camera: { ...cam, width: w, height: h }, name, bytes: png.length, stats, ms: Date.now() - t0 };
    if (outDir) {
      await fs.mkdir(outDir, { recursive: true });
      const file = path.join(outDir, name);
      await fs.writeFile(file, png);
      rec.path = file;
    } else {
      rec.png = png;
    }
    shots.push(rec);
  }
  return { ok: true, shots };
}

/**
 * 彩色标注图：每个元素或每个分类一个颜色，附颜色对照表。
 * 只支持透视机位：标注图要按元素精确上色，全景的立方体拼接会带来重采样误差。
 */
export async function renderLabelColors({ merged, camera, width = 1280, height = 720, outDir = null, mode = 'category', palette = null }) {
  if (projectionOf(camera) !== 'perspective') {
    throw new Error('彩色标注图只支持透视机位，全景和鱼眼机位请改用普通机位出标注');
  }
  const { w, h } = sizeOf(camera, width, height);
  const { png, legend } = renderLabelMap({ merged, camera, width: w, height: h, mode, palette });
  const name = `${merged.id || 'scene'}-${camera.id || 'cam'}-labels${mode === 'object' ? '-obj' : ''}-${w}x${h}.png`;
  const result = { ok: true, width: w, height: h, legend };
  if (outDir) {
    await fs.mkdir(outDir, { recursive: true });
    const file = path.join(outDir, name);
    await fs.writeFile(file, png);
    result.path = file;
  } else {
    result.png = png;
  }
  return result;
}

/**
 * 出控制图：深度 / 线稿 / 法线。给 Depth、Lineart、Normal ControlNet 用，
 * 不是白模截图本身，而是处理过的通道图。
 * 全景机位同样支持：整幅 360 摊平，线稿在接缝处不断线。
 */
export async function renderControls({
  merged,
  camera,
  width = 1280,
  height = 720,
  outDir = null,
  controls = ['depth', 'lineart', 'normal'],
  supersample = 1,
  depthMode = 'linear',
}) {
  const projection = projectionOf(camera);
  if (projection === 'fisheye') throw new Error('鱼眼机位暂不支持控制图，改用透视或全景机位');
  const { w, h } = sizeOf(camera, width, height);
  const W = w * supersample;
  const H = h * supersample;
  const pano = projection === 'equirect';
  // 每个通道可以有自己的物件范围（物件 controls 字段可关掉某类控制图），
  // 没有物件声明关闭时三张图共用同一份缓冲，不重复光栅化。
  const bufferCache = new Map();
  const buffersFor = (channel) => {
    const scene = mergedForControl(merged, channel);
    if (bufferCache.has(scene)) return bufferCache.get(scene);
    const buffers = pano
      ? renderPanoBuffers({
        merged: scene,
        eye: camera.position,
        width: W,
        height: H,
        cubeSize: Math.min(camera.cubeSize || 1024, Math.max(256, Math.round(W / 4))),
        yaw: camera.yaw || 0,
      })
      : renderBuffers({ merged: scene, camera, width: W, height: H });
    bufferCache.set(scene, buffers);
    return buffers;
  };
  const out = {};
  const base = `${merged.id || 'scene'}-${camera.id || 'cam'}${suffixOf(camera)}`;
  const want = new Set(Array.isArray(controls) ? controls : ['depth', 'lineart', 'normal']);
  if (want.has('depth')) {
    const d = depthImage({ buffers: buffersFor('depth'), mode: depthMode });
    out.depth = d;
    out.depth.name = `${base}-depth${depthMode === 'inverse' ? '-inv' : ''}-${w}x${h}.png`;
  }
  if (want.has('lineart')) {
    const l = lineartImage({ buffers: buffersFor('lineart'), wrapX: pano });
    out.lineart = l;
    out.lineart.name = `${base}-lineart-${w}x${h}.png`;
  }
  if (want.has('normal')) {
    const n = normalImage({ buffers: buffersFor('normal') });
    out.normal = n;
    out.normal.name = `${base}-normal-${w}x${h}.png`;
  }
  const result = { ok: true, width: w, height: h, files: {} };
  if (outDir) {
    await fs.mkdir(outDir, { recursive: true });
    for (const key of ['depth', 'lineart', 'normal']) {
      if (!out[key]) continue;
      const file = path.join(outDir, out[key].name);
      await fs.writeFile(file, out[key].png);
      result.files[key] = file;
    }
  } else {
    for (const key of ['depth', 'lineart', 'normal']) {
      if (out[key]) result.files[key] = out[key].png;
    }
  }
  return result;
}
