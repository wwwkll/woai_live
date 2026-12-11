// MCP 冒烟测试（文件优先版）：下载 → 本地改 → 上传 → 描述 → 出图，外加版本冲突检查。
// 用文件重定向走 stdio（本机沙箱禁止 Node 用管道收子进程输出）。
import { spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const tempRoot = fs.realpathSync(os.tmpdir());
const tmp = fs.mkdtempSync(path.join(tempRoot, 'woai-blockout-mcp-'));
process.on('exit', () => {
  const target = fs.realpathSync(tmp);
  if (path.dirname(target) === tempRoot && path.basename(target).startsWith('woai-blockout-mcp-')) {
    fs.rmSync(target, { recursive: true, force: true });
  }
});
const reqPath = path.join(tmp, 'mcp-requests.jsonl');
const outPath = path.join(tmp, 'mcp-responses.jsonl');
const localCopy = path.join(tmp, 'outdoor-copy.json');

function runMCP(requests) {
  fs.writeFileSync(reqPath, `${requests.map((r) => JSON.stringify(r)).join('\n')}\n`, 'utf8');
  return new Promise((resolve, reject) => {
    const inFd = fs.openSync(reqPath, 'r');
    const outFd = fs.openSync(outPath, 'w');
    const child = spawn(process.execPath, [path.join(root, 'mcp-server.mjs')], { cwd: tmp, stdio: [inFd, outFd, 'ignore'] });
    fs.closeSync(inFd);
    fs.closeSync(outFd);
    child.on('error', reject);
    child.on('exit', (code) => resolve(code));
  });
}

function readResponses() {
  const lines = fs.readFileSync(outPath, 'utf8').trim().split('\n').filter(Boolean).map((l) => JSON.parse(l));
  return new Map(lines.filter((l) => l.id !== undefined).map((l) => [l.id, l]));
}

function ok(cond, msg) {
  if (!cond) throw new Error(`断言失败：${msg}`);
  console.log(`  ✓ ${msg}`);
}

const call = (id, name, args) => ({ jsonrpc: '2.0', id, method: 'tools/call', params: { name, arguments: args } });
const { execFileSync } = await import('node:child_process');
const sceneFile = path.join(tmp, 'data', 'scenes', 'outdoor.json');
const init = { jsonrpc: '2.0', id: 1, method: 'initialize', params: { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'smoke', version: '0' } } };
const initialized = { jsonrpc: '2.0', method: 'notifications/initialized' };
const text = (m, id) => {
  const entry = m.get(id);
  if (!entry) throw new Error(`没有返回：id=${id}`);
  if (entry.result?.isError) throw new Error(entry.result.content[0].text);
  return JSON.parse(entry.result.content[0].text);
};

// 第一轮：列工具、下载、描述
await runMCP([
  init,
  initialized,
  { jsonrpc: '2.0', id: 2, method: 'tools/list' },
  call(3, 'studio_download', { sceneId: 'outdoor', path: localCopy }),
  call(4, 'studio_describe', { sceneId: 'outdoor', layoutId: 'outdoor-a', cameraId: 'o-1' }),
  call(10, 'studio_models', {}),
]);
let res = readResponses();
const tools = res.get(2).result.tools;
ok(tools.length === 6, `tools/list 返回 ${tools.length} 个工具：${tools.map((t) => t.name).join(', ')}`);
const dl = text(res, 3);
ok(dl.ok && fs.existsSync(dl.path) && dl.bytes > 10000, `下载到本地 ${dl.bytes} 字节，版本 ${dl.version}`);
ok(dl.summary.terrain?.resolution === 48, `摘要里地形分辨率 ${dl.summary.terrain?.resolution}`);
const desc = text(res, 4);
ok(desc.items[0].description.length > 20, '只取文字描述可用（不出图）');
const models = text(res, 10);
ok(models.count >= 1 && models.library.some((m) => m.triangles >= 12), `模型库可列：${models.count} 个模型`);
ok(models.library.every((m) => typeof m.autoSummary === 'string' && m.autoSummary.length > 0), '模型清单都带尺寸面数摘要');
ok(models.library.every((m) => 'snapshot' in m), '模型清单都带快照字段');

// 本地改：用工具包在源码里加一块染色区，并给它配一个固定颜色
execFileSync(process.execPath, [
  'bin/blockout.mjs', 'patch.add', '--file', localCopy,
  '--id', 'patch-smoke', '--label', '测试塘', '--color', '#66c2e8', '--center', '0.7,0.7', '--radii', '0.08,0.08',
], { cwd: root, stdio: 'ignore' });
execFileSync(process.execPath, [
  'bin/blockout.mjs', 'palette.set', '--file', localCopy, '--label', '测试塘', '--color', '#66c2e8',
], { cwd: root, stdio: 'ignore' });

// 第二轮：上传（带版本）→ 出图
await runMCP([
  init,
  initialized,
  call(5, 'studio_upload', { path: localCopy, expectedVersion: dl.version }),
  call(6, 'studio_render', { sceneId: 'outdoor', layoutId: 'outdoor-a', cameraId: 'o-1', width: 800, height: 450, controls: ['depth', 'lineart'], labelColors: 'category' }),
]);
res = readResponses();
const up = text(res, 5);
ok(up.ok && up.summary.labels.includes('测试塘'), `上传成功，标签含测试塘：${up.summary.labels.join('、')}`);
const reviewPrompt = fs.readFileSync(new URL('../../doc/版本/v1.6.2/生图流程/正式提示词/白模建模审核.md', import.meta.url), 'utf8');
ok(up.selfReview?.sceneId === up.id && up.selfReview.version === up.version
  && up.selfReview.stage === 'independent' && up.selfReview.roundId
  && up.selfReview.prompt === reviewPrompt, '首次回执带本场景当前版本与一轮独立审核正文');
const savedScene = JSON.parse(fs.readFileSync(sceneFile, 'utf8'));
ok(savedScene.palette && savedScene.palette['测试塘'] === '#66c2e8', '上传保留了分类配色表');
const shot = text(res, 6);
ok(shot.ok && fs.existsSync(shot.shots[0].path), `出图落盘 ${path.basename(shot.shots[0].path)}`);
const ctl = shot.shots[0].controls || {};
ok(ctl.depth && fs.existsSync(ctl.depth), '同时出了深度图');
ok(ctl.lineart && fs.existsSync(ctl.lineart), '同时出了线稿图');
const lm = shot.shots[0].labelColors || {};
ok(lm.path && fs.existsSync(lm.path) && lm.legend.length >= 3, `彩色标注图 + ${lm.legend?.length} 条颜色对照`);
console.log(`    描述：${shot.shots[0].description.slice(0, 50)}…`);

// 第三轮：拿旧版本号再上传，应被拒绝
await runMCP([
  init,
  initialized,
  call(7, 'studio_upload', { path: localCopy, expectedVersion: dl.version }),
]);
res = readResponses();
const stale = res.get(7).result;
ok(stale.isError === true && String(stale.content[0].text).includes('版本冲突'), '旧版本号上传被拒绝（防止覆盖别人改动）');

// 收尾：删掉测试染色区
await runMCP([
  init,
  initialized,
  call(8, 'studio_download', { sceneId: 'outdoor', path: localCopy }),
]);
res = readResponses();
const redo = text(res, 8);
execFileSync(process.execPath, ['bin/blockout.mjs', 'patch.remove', '--file', localCopy, '--id', 'patch-smoke'], { cwd: root, stdio: 'ignore' });
await runMCP([init, initialized, call(9, 'studio_upload', { path: localCopy, expectedVersion: redo.version })]);
res = readResponses();
const reupload = text(res, 9);
ok(reupload.ok, '清理测试数据');
ok(reupload.version !== up.version && reupload.selfReview?.version === reupload.version
  && reupload.selfReview.roundId === up.selfReview.roundId && reupload.selfReview.stage === 'self_check'
  && !reupload.selfReview.prompt && reupload.selfReview.instruction.includes('原建模子代理'), '重启并重交后沿用原轮次，按保存版本自检');

console.log('\nMCP 冒烟通过。');
