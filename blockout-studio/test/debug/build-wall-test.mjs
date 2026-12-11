import fs from "node:fs";
import { wallWithOpenings, meshObject } from "../../lib/shapes.mjs";
const doc = { id:"wall-test", name:"墙测试", unit:"meter", lighting:{ sunDirection:[6,10,8] }, objects:[
  { id:"terrain", label:"地面", shape:"terrain", position:[0,0,0], size:[40,1,40], resolution:12, color:"#b9c4a8", heights:new Array(169).fill(0) },
  meshObject({ id:"w-rect", label:"墙", color:"#e2e5ea", positions: wallWithOpenings({ from:[0,0], to:[8,0], height:6, thickness:0.3, openings:[{u:2,v:1.6,width:1.4,height:2.2},{u:6,v:1.6,width:1.4,height:2.2}] }) }),
  meshObject({ id:"w-arch", label:"墙", color:"#e2e5ea", positions: wallWithOpenings({ from:[0,0], to:[8,0], height:6, thickness:0.3, openings:[{u:2,v:1.4,width:1.6,height:2.8,shape:"arch"},{u:6,v:1.4,width:1.6,height:2.8,shape:"arch"}] }) }),
  meshObject({ id:"w-point", label:"墙", color:"#e2e5ea", positions: wallWithOpenings({ from:[0,0], to:[8,0], height:6, thickness:0.3, openings:[{u:2,v:2.6,width:1.4,height:3.4,shape:"pointed"},{u:6,v:2.6,width:1.4,height:3.4,shape:"pointed"}] }) }),
], cameras:[ { id:"c1", name:"正面", position:[4,3,14], target:[4,2.8,0], fov:45, width:1000, height:600 } ] };
// 三面墙前后排开，便于对比
for (const [i,id] of ["w-rect","w-arch","w-point"].entries()) {
  const o = doc.objects.find(x=>x.id===id); o.position[2] = -i*1.2; o.position[1] = 0;
}
fs.writeFileSync("data/scenes/wall-test.json", JSON.stringify(doc));


