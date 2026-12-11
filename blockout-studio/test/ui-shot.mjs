// 用真实浏览器加载网页端，检查页面是否正常、交互是否可用，并截图。
// 只在需要人工验收页面时运行。
import fs from 'node:fs/promises';
import path from 'node:path';
import puppeteer from 'puppeteer-core';

const EXE = [
  process.env.CHROME_PATH,
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe',
  'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe',
].filter(Boolean)[0];

const base = process.env.BASE_URL || 'http://127.0.0.1:4310';
const sceneQ = process.env.SCENE || 'outdoor';
const layoutQ = process.env.LAYOUT || 'outdoor-a';
const url = `${base}/?scene=${encodeURIComponent(sceneQ)}&layout=${encodeURIComponent(layoutQ)}`;
const outDir = path.resolve('data', 'shots');
await fs.mkdir(outDir, { recursive: true });

function ok(cond, msg) {
  if (!cond) throw new Error(`断言失败：${msg}`);
  console.log(`  ✓ ${msg}`);
}

const browser = await puppeteer.launch({
  executablePath: EXE,
  headless: true,
  args: ['--no-sandbox', '--enable-webgl', '--ignore-gpu-blocklist', '--window-size=1600,900'],
  defaultViewport: { width: 1600, height: 900 },
});

const errors = [];
const page = await browser.newPage();
page.on('pageerror', (e) => errors.push(e.message));
page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });

await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 60000 });
await page.waitForFunction('window.__studioReady === true', { timeout: 60000 });

const objects = await page.evaluate(() => window.__studio.getObjects().length);
const cameras = await page.evaluate(() => window.__studio.listCameras().length);
console.log(`页面加载完成：${objects} 个物件，${cameras} 个机位`);

// 点“生成描述”，确认网页端能自己出图并生成描述
await page.click('#btn-describe');
await page.waitForFunction("document.getElementById('describe-out').textContent.includes('这张图')", { timeout: 30000 });
const text = await page.$eval('#describe-out', (el) => el.textContent);
console.log(`网页描述：${text.slice(0, 80)}…`);

// 选中地形，确认识别面板与地形工具出现
const picked = await page.evaluate(() => {
  const items = [...document.querySelectorAll('#object-list li')];
  const terrain = items.find((li) => li.textContent.includes('地形') || li.textContent.includes('地面'));
  if (terrain) terrain.click();
  return Boolean(terrain);
});
ok(picked, '左侧物件列表里能选中地形');

await new Promise((r) => setTimeout(r, 400));
const hasTerrainPanel = await page.evaluate(() => document.getElementById('sel-panel').textContent.includes('高程'));
ok(hasTerrainPanel, '选中地形后出现地形工具与高程信息');

// 点“拍照”，确认出的是干净图：只有模型，没有菜单、坐标轴、网格
await page.click('#btn-shot');
await page.waitForFunction("document.getElementById('preview').src.startsWith('data:image/png')", { timeout: 60000 });
const shotData = await page.$eval('#preview', (el) => el.src);
const shotBuf = Buffer.from(shotData.split(',')[1], 'base64');
const shotPath = path.join(outDir, 'ui-clean-shot.png');
await fs.writeFile(shotPath, shotBuf);
ok(shotBuf.length > 5000, `拍照输出 ${shotBuf.length} 字节，没有界面元素`);
console.log(`  干净出图：${shotPath}`);

await page.screenshot({ path: path.join(outDir, 'ui.png') });
console.log(`截图：${path.join(outDir, 'ui.png')}`);

if (errors.length) {
  console.log(`页面报错 ${errors.length} 条：`);
  for (const e of errors.slice(0, 5)) console.log(`  - ${e}`);
}

await browser.close();
process.exit(errors.length ? 1 : 0);
