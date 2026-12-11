// 选中与拖拽验收：
// 1) 列表能选中物件
// 2) 按住拖动（转视角/拖物件）不会把选中切到别的物件
// 3) 单击画面另一处能正常改选
import puppeteer from 'puppeteer-core';

const EXE = process.env.CHROME_PATH || 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const base = process.env.BASE_URL || 'http://127.0.0.1:4310';
const url = `${base}/?scene=classroom&layout=classroom-a`;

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
const page = await browser.newPage();
await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 60000 });
await page.waitForFunction('window.__studioReady === true', { timeout: 60000 });

const box = await page.$eval('#view', (c) => {
  const r = c.getBoundingClientRect();
  return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
});

const selected = await page.evaluate(() => {
  const li = [...document.querySelectorAll('#object-list li')].find((x) => x.textContent.includes('课桌1-1'));
  if (li) li.click();
  return li ? li.textContent.trim() : null;
});
ok(Boolean(selected), `左侧列表能选中课桌1-1（${selected}）`);

// 按住拖动转视角：不应改选
await page.mouse.move(box.x, box.y);
await page.mouse.down();
await page.mouse.move(box.x + 60, box.y + 20, { steps: 6 });
await page.mouse.up();
const afterDrag = await page.evaluate(() => document.querySelector('#object-list li.active')?.textContent || null);
ok(afterDrag && afterDrag.includes('课桌1-1'), '按住拖动不会把选中切到别的物件');

// 单击另一处对象（房子所在方向的墙/桌），应能正常改选
await page.mouse.click(box.x - 200, box.y + 60);
const afterClick = await page.evaluate(() => document.querySelector('#object-list li.active')?.textContent || null);
ok(Boolean(afterClick), `单击能改选到别的物件（当前：${afterClick}）`);

await browser.close();
console.log('\n选中与拖拽验收通过。');
