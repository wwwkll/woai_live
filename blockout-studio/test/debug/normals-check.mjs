import { renderBuffers, normalImage, renderPanoBuffers, depthImage, lineartImage } from "../../lib/raster.mjs";
import { readDoc } from "../../lib/store.mjs";
const doc = await readDoc("scene", "outdoor");
const cam = { id: "t", position: [8, 6, 16], target: [0, 1.5, 0], fov: 55 };
const b = renderBuffers({ merged: doc, camera: cam, width: 320, height: 200 });
let ok = 0, nan = 0;
for (let i = 0; i < b.W * b.H; i++) {
  if (!Number.isFinite(b.zbuf[i])) continue;
  ok++;
  if (!Number.isFinite(b.nbuf[i * 3])) nan++;
}
console.log("有几何的像素", ok, "缺法线", nan);
const n = normalImage({ buffers: { ...b } });
console.log("透视法线图", n.png.length, "字节");
const pb = renderPanoBuffers({ merged: doc, eye: [0, 2, 0], width: 512, height: 256, cubeSize: 256 });
let pnan = 0, pok = 0;
for (let i = 0; i < pb.W * pb.H; i++) { if (!Number.isFinite(pb.zbuf[i])) continue; pok++; if (!Number.isFinite(pb.nbuf[i * 3])) pnan++; }
console.log("全景有几何像素", pok, "缺法线", pnan);
console.log("全景天空像素", (()=>{let s=0;for(let i=0;i<pb.W*pb.H;i++) if(!Number.isFinite(pb.zbuf[i])) s++; return s;})());console.log("全景深度", depthImage({ buffers: pb }).png.length, "全景线稿", lineartImage({ buffers: pb, wrapX: true }).png.length);


