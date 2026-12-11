// 验证网页能打开“引用模型库”的场景：模型按需取回、能出图。
import fs from 'node:fs/promises';
import path from 'node:path';
import puppeteer from 'puppeteer-core';

const EXE = process.env.CHROME_PATH || 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const base = process.env.BASE_URL || 'http://127.0.0.1:4310';
const ok = (cond, msg) => { if (!cond) throw new Error(`断言失败：${msg}`); console.log(`  ✓ ${msg}`); };

const browser = await puppeteer.launch({
  executablePath: EXE, headless: true,
  args: ['--no-sandbox', '--enable-webgl', '--ignore-gpu-blocklist'],
  defaultViewport: { width: 1400, height: 820 },
});
const page = await browser.newPage();
await page.goto(`${base}/?scene=cube-test&layout=`, { waitUntil: 'domcontentloaded', timeout: 60000 });
await page.waitForFunction('window.__studioReady === true', { timeout: 60000 });
await page.waitForFunction(
  "window.__studio.getObjects().some((o) => o.shape === 'mesh' && Array.isArray(o.positions) && o.positions.length > 0)",
  { timeout: 30000 },
);

const objects = await page.evaluate(() => window.__studio.getObjects());
const mesh = objects.find((o) => o.shape === 'mesh');
ok(mesh && mesh.positions.length >= 27, `模型几何已取回：${mesh.positions.length / 9} 个三角形`);

const listText = await page.$eval('#object-list', (el) => el.textContent);
ok(listText.includes('模型'), '左侧列表出现导入的模型');

await page.click('#btn-shot');
await page.waitForFunction("document.getElementById('preview').src.startsWith('data:image/png')", { timeout: 60000 });
const src = await page.$eval('#preview', (el) => el.src);
const buf = Buffer.from(src.split(',')[1], 'base64');
const out = path.resolve('data/shots/model-scene-shot.png');
await fs.writeFile(out, buf);
ok(buf.length > 2000, `拍照成功 ${buf.length} 字节`);
console.log(`  图片：${out}`);

await browser.close();
console.log('\n模型库场景验证通过。');
