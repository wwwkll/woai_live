// 用 blockout 命令行工具搭 爽剧2 第01集 场01 高三6班教室
import { execFileSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';

const root = 'C:/woai_live/blockout-studio';
const rel = 'data/scenes/jiu6-classroom-s01.json';
const abs = path.join(root, rel);
const cli = path.join(root, 'bin/blockout.mjs');

const scene = {
  id: 'jiu6-classroom-s01',
  name: '龙城九中高三6班教室（爽剧2 第01集 场01）',
  unit: 'meter',
  lighting: { sunDirection: [8, 3.2, 4.5], sunIntensity: 2.2, ambient: 0.62, aoStrength: 0.35, fog: false },
  objects: [],
  cameras: [],
  palette: {
    墙: '#e3dccb', 窗: '#6fb7d8', 门: '#a8663c', 黑板: '#2f4a3b', 讲台: '#9c6b3f',
    粉笔槽: '#b08a55', 课桌: '#c9a06a', 课桌椅: '#b8925c', 吊扇: '#7d8790',
    灯管: '#eef2c6', 地面: '#8f8578', 教案: '#cbbf9a', 教材: '#e8e2cf', 天花板: '#f2efe7'
  }
};
fs.mkdirSync(path.dirname(abs), { recursive: true });
fs.writeFileSync(abs, JSON.stringify(scene, null, 2), 'utf8');

function run(args) {
  try {
    return execFileSync(process.execPath, [cli, ...args], { cwd: root, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 });
  } catch (e) {
    console.error('FAILED:', args.join(' '));
    console.error(e.stdout || '', e.stderr || '', e.message);
    process.exit(1);
  }
}

function add(o) {
  run(['object', 'add', '--file', rel, '--json', JSON.stringify(o)]);
}

// 1 地面
add({ id: '地面', label: '地面', shape: 'box', position: [4.5, -0.05, 4.75], size: [9, 0.1, 9.5], color: '#8f8578' });

// 2 四面墙
run(['wall', 'add', '--file', rel, '--id', '门墙', '--label', '墙', '--from', '9,0', '--to', '9,9.5',
  '--height', '3.2', '--thickness', '0.2', '--openings', '4.0,1.1,1.0,2.2;4.9,1.35,1.8,1.5']);
run(['color', 'set', '--file', rel, '--id', '门墙', '--color', '#e3dccb']);
run(['wall', 'add', '--file', rel, '--id', '窗墙', '--label', '墙', '--from', '0,9.5', '--to', '0,0',
  '--height', '3.2', '--thickness', '0.2', '--openings',
  '1.375,1.9,1.3,1.6;3.375,1.9,1.3,1.6;5.375,1.9,1.3,1.6;7.375,1.9,1.3,1.6']);
run(['color', 'set', '--file', rel, '--id', '窗墙', '--color', '#e3dccb']);
add({ id: '黑板墙', label: '墙', shape: 'box', position: [4.5, 1.6, -0.1], size: [9, 3.2, 0.2], color: '#dfd7c4' });
add({ id: '后墙', label: '墙', shape: 'box', position: [4.5, 1.6, 9.6], size: [9, 3.2, 0.2], color: '#e6dfcf' });

// 3 天花板
add({ id: '天花板', label: '天花板', shape: 'box', position: [4.5, 3.25, 4.75], size: [9.4, 0.1, 9.9], color: '#f2efe7' });

// 4 黑板、讲台
add({ id: '黑板', label: '黑板', shape: 'box', position: [4.5, 1.9, 0.05], size: [6, 1.2, 0.1], color: '#2f4a3b' });
add({ id: '粉笔槽', label: '粉笔槽', shape: 'box', position: [4.5, 1.27, 0.12], size: [6, 0.06, 0.12], color: '#b08a55' });
add({ id: '讲台', label: '讲台', shape: 'box', position: [6.3, 0.45, 1.0], size: [1.2, 0.9, 0.9], color: '#9c6b3f' });
add({ id: '讲台教案', label: '教案', shape: 'box', position: [6.0, 0.945, 1.0], size: [0.32, 0.05, 0.24], color: '#cbbf9a' });
add({ id: '讲台摊开教材', label: '教材', shape: 'box', position: [6.55, 0.945, 0.98], size: [0.36, 0.04, 0.26], color: '#e8e2cf' });

// 5 课桌与椅子：四列六排
const rowsZ = [3.0, 4.25, 5.5, 6.75, 8.0, 9.25];
const rowNames = ['一排', '二排', '三排', '四排', '五排', '六排'];
const colsX = [0.95, 2.75, 4.55, 6.35];
const colNames = ['一列', '二列', '三列', '四列'];
for (let r = 0; r < 6; r++) {
  for (let c = 0; c < 4; c++) {
    const x = colsX[c], z = rowsZ[r];
    const tag = rowNames[r] + colNames[c];
    add({ id: `课桌-${tag}`, label: '课桌', shape: 'box', position: [x, 0.37, z], size: [0.6, 0.74, 0.9], color: '#c9a06a' });
    add({ id: `桌面-${tag}`, label: '课桌', shape: 'box', position: [x, 0.755, z], size: [0.68, 0.03, 0.98], color: '#d8b07a' });
    add({ id: `椅子座-${tag}`, label: '课桌椅', shape: 'box', position: [x, 0.38, z - 0.68], size: [0.42, 0.26, 0.4], color: '#b8925c' });
    add({ id: `椅背-${tag}`, label: '课桌椅', shape: 'box', position: [x, 0.72, z - 0.86], size: [0.42, 0.38, 0.05], color: '#b8925c' });
  }
}

// 6 门（右手墙，关着，堵住洞口）与四扇窗
add({ id: '教室门', label: '门', shape: 'box', position: [9.0, 1.1, 4.0], size: [0.06, 2.2, 1.0], color: '#a8663c' });
for (let i = 0; i < 4; i++) {
  const z = 1.375 + i * 2.0;
  add({ id: `窗-${i + 1}`, label: '窗', shape: 'box', position: [0, 1.9, z], size: [0.06, 1.6, 1.3], color: '#6fb7d8' });
}

// 7 吊扇 2×3
const fanX = [1.8, 6.6], fanZ = [2.4, 5.3, 8.2];
for (let i = 0; i < 2; i++) {
  for (let j = 0; j < 3; j++) {
    const x = fanX[i], z = fanZ[j], n = `${i + 1}-${j + 1}`;
    add({ id: `吊扇吊杆-${n}`, label: '吊扇', shape: 'box', position: [x, 2.95, z], size: [0.05, 0.6, 0.05], color: '#7d8790' });
    add({ id: `吊扇机身-${n}`, label: '吊扇', shape: 'box', position: [x, 2.62, z], size: [0.28, 0.16, 0.28], color: '#7d8790' });
    add({ id: `吊扇叶片-${n}`, label: '吊扇', shape: 'box', position: [x, 2.57, z], size: [1.2, 0.03, 0.2], color: '#8d97a1' });
  }
}

// 8 日光灯管 4×3
const tubeX = [1.5, 3.6, 5.7, 7.7], tubeZ = [1.6, 4.5, 7.4];
for (const x of tubeX) {
  for (const z of tubeZ) {
    add({ id: `灯管-${x}-${z}`, label: '灯管', shape: 'box', position: [x, 3.12, z], size: [0.16, 0.06, 1.2], color: '#eef2c6' });
  }
}

// 9 门侧墙高处的一排小窗（内面）
add({ id: '门侧高窗', label: '窗', shape: 'box', position: [8.88, 2.6, 7.5], size: [0.04, 0.9, 2.4], color: '#8fc4dd' });

// 10 门外走廊侧的一级台阶
add({ id: '出口台阶', label: '地面', shape: 'box', position: [9.9, 0.08, 4.0], size: [0.6, 0.16, 1.4], color: '#9a9083' });

console.log(run(['validate', '--file', rel]));
