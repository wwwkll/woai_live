// 描述演示场景：有主角、配角、群演、成排的椅子、树、水，朝向各不相同。
// 用来检查画面描述会不会说清「谁在哪个格子、多远、朝哪」。
import fs from 'node:fs';

const doc = {
  id: 'describe-demo',
  name: '描述演示',
  unit: 'meter',
  lighting: { sunDirection: [8, 12, 6], sunIntensity: 1.6, ambient: 0.5 },
  objects: [
    {
      id: 'terrain', name: '地面', label: '地面', type: '地形', shape: 'terrain',
      position: [0, 0, 0], size: [40, 1, 40], resolution: 32, color: '#b9c4a8',
      heights: new Array(33 * 33).fill(0),
    },
    {
      id: 'lake', name: '湖', label: '湖', shape: 'patch', terrainId: 'terrain',
      type: 'ellipse', center: [0.68, 0.42], radii: [0.1, 0.08], color: '#3f7fd9',
    },
    // 三个主要人物：主角正对镜头，配角侧身，群演背对
    { id: 'lead', name: '主角', label: '主角', type: '人', role: '主角', shape: 'billboard',
      position: [-1.2, 0, 2.5], size: [0.5, 1.75], facing: 0, color: '#d94f8a' },
    { id: 'support', name: '配角', label: '配角', type: '人', role: '配角', shape: 'billboard',
      position: [1.4, 0, 1.2], size: [0.5, 1.7], facing: 90, color: '#c9834a' },
    { id: 'extra', name: '群演', label: '群演', type: '人', role: '群演', shape: 'billboard',
      position: [3.2, 0, -1.5], size: [0.5, 1.7], facing: 180, color: '#8f7d63' },
    // 五把椅子排成一排，统一朝向镜头
    ...Array.from({ length: 5 }, (_, i) => ({
      id: `chair-${i + 1}`, name: `椅子 ${i + 1}`, label: '椅子', type: '家具', shape: 'box',
      position: [-3.2 + i * 1.1, 0, -2.2], size: [0.5, 0.9, 0.5], facing: 0, color: '#8f7d63',
    })),
    // 两棵树
    { id: 'tree-1', name: '树一', label: '树', type: '植物', shape: 'box', position: [-6, 0, -4], size: [1.2, 5, 1.2], color: '#3f8f4f' },
    { id: 'tree-2', name: '树二', label: '树', type: '植物', shape: 'box', position: [6.5, 0, -5], size: [1.1, 4.4, 1.1], color: '#3f8f4f' },
    // 远处的房子
    { id: 'house', name: '房子', label: '房子', type: '建筑', shape: 'box', position: [0, 0, -9], size: [6, 3.2, 5], color: '#d8cfc0' },
  ],
  cameras: [
    { id: 'd-1', name: '正面中景', position: [0, 1.6, 8], target: [-0.6, 1.2, 0], lens: 35, width: 1280, height: 720 },
    { id: 'd-2', name: '侧面长焦', position: [7, 2.2, 5], target: [-2, 1.2, 0], lens: 85, width: 1280, height: 720 },
  ],
};

fs.writeFileSync('data/scenes/describe-demo.json', `${JSON.stringify(doc, null, 2)}\n`, 'utf8');
console.log('物件', doc.objects.length);
