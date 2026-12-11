// 验证网页端：彩色标注图勾选、颜色对照、分类颜色面板。
import fs from 'node:fs/promises';
import path from 'node:path';
import puppeteer from 'puppeteer-core';

const EXE = process.env.CHROME_PATH || 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const base = process.env.BASE_URL || 'http://127.0.0.1:4310';
const ok = (c, m) => { if (!c) throw new Error(`断言失败：${m}`); console.log(`  ✓ ${m}`); };

const browser = await puppeteer.launch({
  executablePath: EXE, headless: true,
  args: ['--no-sandbox', '--enable-webgl', '--ignore-gpu-blocklist'],
  defaultViewport: { width: 1500, height: 900 },
});
const page = await browser.newPage();
await page.goto(`${base}/?scene=outdoor&layout=outdoor-a`, { waitUntil: 'domcontentloaded', timeout: 60000 });
await page.waitForFunction('window.__studioReady === true', { timeout: 60000 });

const paletteCount = await page.$$eval('#palette-panel input[type=color]', (els) => els.length);
ok(paletteCount >= 5, `分类颜色面板有 ${paletteCount} 个分类`);

await page.evaluate(() => document.getElementById('chk-labels').click());
await page.select('#label-mode', 'category');
await page.click('#btn-shot');
await page.waitForFunction("document.getElementById('preview-labels').src.startsWith('data:image/png')", { timeout: 60000 });

const src = await page.$eval('#preview-labels', (el) => el.src);
const buf = Buffer.from(src.split(',')[1], 'base64');
const out = path.resolve('data/shots/web-labels-shot.png');
await fs.writeFile(out, buf);
ok(buf.length > 3000, `彩色标注图已生成 ${buf.length} 字节`);

const legend = await page.$eval('#describe-out', (el) => el.textContent);
ok(legend.includes('颜色对照') && legend.includes('地形'), '页面显示了颜色对照表');
console.log(`  图片：${out}`);

await browser.close();
console.log('\n网页彩色标注验证通过。');
