// 按分镜稿场级空间重建 classroom 场景：老式大教室
// 坐标：北=-Z（黑板/讲台），南=+Z，东=+X（四扇窗），西=-X，上=+Y。单位米。
// 物件基准点=包围盒底面中心。写文件后用 node 校验 + 渲染。
import fs from 'node:fs';

const RES = 24;
const heights = new Array((RES + 1) ** 2).fill(0);

const objects = [];
const add = (o) => objects.push({ rotation: [0, 0, 0], ...o });

// 地面：灰水泥
add({ id: 'terrain', name: '地面', label: '地面', shape: 'terrain',
  position: [0, 0, 0], size: [8, 1, 8.6], resolution: RES, color: '#a9a6a0', heights, regions: [] });

// 四墙 + 天花板
add({ id: 'wall-n', name: '北墙', label: '墙', shape: 'box', position: [0, 0, -4.3], size: [8, 3.4, 0.1], color: '#e2e5ea' });
add({ id: 'wall-s', name: '南墙', label: '墙', shape: 'box', position: [0, 0, 4.3], size: [8, 3.4, 0.1], color: '#d8dce3' });
add({ id: 'wall-w', name: '西墙', label: '墙', shape: 'box', position: [-4, 0, 0], size: [0.1, 3.4, 8.6], color: '#d8dce3' });
add({ id: 'wall-e', name: '东墙', label: '墙', shape: 'box', position: [4, 0, 0], size: [0.1, 3.4, 8.6], color: '#e2e5ea' });
add({ id: 'ceiling', name: '天花板', label: '天花板', shape: 'box', position: [0, 3.4, 0], size: [8, 0.1, 8.6], color: '#eef0f3' });

// 黑板：北墙整面，底1.0上2.2，东端到东墙边
add({ id: 'board', name: '黑板', label: '黑板', shape: 'box', position: [0, 1.0, -4.2], size: [7.6, 1.2, 0.06], color: '#5b6570' });

// 东墙四扇窗：第i扇对第i排（z与排对齐）
const ROW_Z = [-2.05, -0.6, 0.85, 2.3];
ROW_Z.forEach((z, i) => {
  add({ id: `window-${i + 1}`, name: `窗${['一', '二', '三', '四'][i]}`, label: '窗',
    shape: 'box', position: [3.88, 0.95, z], size: [0.08, 1.5, 1.2], color: '#a9c7e8' });
});

// 门：西墙前端一道（通走廊），南墙最东端后门
add({ id: 'door-w', name: '西门', label: '门', shape: 'box', position: [-3.94, 0, -2.9], size: [0.1, 2.1, 1.0], color: '#7a5c3e' });
add({ id: 'door-s', name: '后门', label: '门', shape: 'box', position: [2.9, 0, 4.24], size: [1.0, 2.1, 0.1], color: '#7a5c3e' });

// 讲台：高出地面一级（0.18），讲台桌在南侧，老师站北侧桌后
add({ id: 'podium', name: '讲台', label: '讲台', shape: 'box', position: [0, 0, -3.4], size: [6.0, 0.18, 1.4], color: '#c9c2b4' });
add({ id: 'podium-desk', name: '讲台桌', label: '讲桌', shape: 'box', position: [-0.6, 0.18, -3.85], size: [1.2, 0.95, 0.6], color: '#8a6f4d' });
// 讲台东侧台阶：东端与东墙之间一步宽，顶面0.36
add({ id: 'steps-e', name: '讲台东台阶', label: '台阶', shape: 'box', position: [3.4, 0, -3.4], size: [0.9, 0.36, 1.4], color: '#b5ad9e' });

// 课桌：四排七列。桌0.6宽0.42深0.76高；椅在桌南0.45
const COL_X = [-2.55, -1.7, -0.85, 0, 0.85, 1.7, 2.55];
const DESK = [0.6, 0.76, 0.42];
for (let r = 0; r < 4; r++) {
  for (let c = 0; c < 7; c++) {
    const x = COL_X[c], z = ROW_Z[r];
    add({ id: `desk-r${r + 1}c${c + 1}`, name: `课桌${r + 1}-${c + 1}`, label: '课桌',
      shape: 'box', position: [x, 0, z], size: [...DESK], color: '#b8a98f' });
    add({ id: `chair-r${r + 1}c${c + 1}`, name: `椅${r + 1}-${c + 1}`, label: '椅',
      shape: 'box', position: [x, 0, +(z + 0.45).toFixed(2)], size: [0.4, 0.44, 0.4], color: '#8f8a80' });
  }
}

// 学生：除第4排x=1.7（空座）外每桌一人，坐姿体块+前倾的头（趴伏意向：头压向桌沿北侧）
for (let r = 0; r < 4; r++) {
  for (let c = 0; c < 7; c++) {
    const x = COL_X[c], z = ROW_Z[r];
    if (r === 3 && c === 5) continue; // 第4排西数第2个空座（孟超西侧）
    const isMC = (r === 3 && c === 6); // 孟超：第4排东端
    const id = isMC ? 'mengchao' : `stu-r${r + 1}c${c + 1}`;
    const nm = isMC ? '孟超' : `学生${r + 1}-${c + 1}`;
    add({ id: `${id}-body`, name: nm + '身', label: '人物',
      shape: 'box', position: [x, 0.44, +(z + 0.48).toFixed(2)], size: [0.40, 0.60, 0.32], color: isMC ? '#c05050' : '#7f96b8' });
    add({ id: `${id}-head`, name: nm + '头', label: '人物',
      shape: 'box', position: [x, 0.90, +(z + 0.02).toFixed(2)], size: [0.22, 0.22, 0.24], color: isMC ? '#c05050' : '#7f96b8' });
  }
}

// 严东兴：讲台偏东（身体偏向东一侧），面朝南。站台面0.18上，身1.7+头
add({ id: 'teacher-body', name: '严东兴身', label: '人物', shape: 'box',
  position: [2.6, 0.18, -3.05], size: [0.48, 1.7, 0.3], color: '#e05a5a' });
add({ id: 'teacher-head', name: '严东兴头', label: '人物', shape: 'box',
  position: [2.6, 1.88, -3.05], size: [0.24, 0.28, 0.26], color: '#e05a5a' });
// 右臂向前（南）挥刀：从右肩向南伸；左臂向东上举提标本
add({ id: 'teacher-arm-r', name: '严东兴右臂', label: '人物', shape: 'box',
  position: [2.28, 1.50, -2.55], size: [0.14, 0.14, 0.70], color: '#e05a5a' });
add({ id: 'teacher-arm-l', name: '严东兴左臂', label: '人物', shape: 'box',
  position: [2.78, 1.55, -3.05], size: [0.14, 0.75, 0.14], color: '#e05a5a' });

const scene = {
  id: 'classroom',
  name: '教室基础场景',
  unit: 'meter',
  lighting: { sunDirection: [8, 7, 1.5], sunIntensity: 1.6, ambient: 0.45 },
  view: { position: [0, 2.4, 5.5], target: [0, 1.0, -2.0] },
  objects,
  cameras: [
    { id: 's01', name: 'S01讲台东台阶越肩南看', position: [2.0, 1.6, -4.1], target: [-0.9, 0.55, 2.8], fov: 62, width: 1280, height: 720 },
    { id: 's02', name: 'S02靠窗通道南端北看', position: [2.95, 1.6, 3.75], target: [1.8, 1.15, -4.0], fov: 55, width: 1280, height: 720 },
    { id: 's10', name: 'S10靠窗通道北端南看', position: [2.9, 1.78, -2.5], target: [2.3, 0.9, 3.8], fov: 55, width: 1280, height: 720 },
    { id: 'overview', name: '全景南看北', position: [0, 2.2, 4.05], target: [0, 1.0, -2.0], fov: 60, width: 1280, height: 720 },
  ],
};

fs.writeFileSync('C:\\woai_live\\blockout-studio\\data\\scenes\\classroom.json',
  JSON.stringify(scene, null, 2), 'utf8');
console.log('objects:', objects.length,
  '| desks:', objects.filter(o => o.label === '课桌').length,
  '| people-parts:', objects.filter(o => o.label === '人物').length);

// S01/S02 摆位：本场初态人物不动，只定机位（沿用场景机位，摆位只做命名入口）
for (const [lid, lname, camId] of [
  ['e01-s01', 'E01·S01 讲台东台阶越肩', 's01'],
  ['e01-s02', 'E01·S02 窗通道南端北看', 's02'],
  ['e01-s10', 'E01·S10 窗通道北端南看', 's10'],
]) {
  const cam = scene.cameras.find(c => c.id === camId);
  const layout = { id: lid, name: lname, sceneId: 'classroom', objects: [], cameras: [cam] };
  fs.writeFileSync(`C:\\woai_live\\blockout-studio\\data\\layouts\\${lid}.json`,
    JSON.stringify(layout, null, 2), 'utf8');
  console.log('layout:', lid);
}
