import puppeteer from "puppeteer-core";
const b = await puppeteer.launch({ executablePath: "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe", headless: true, args:["--no-sandbox","--enable-webgl","--ignore-gpu-blocklist"] });
const p = await b.newPage();
const errs = [];
p.on("pageerror", e => errs.push(e.message));
await p.goto("http://127.0.0.1:4310/?scene=arch-fantasy", { waitUntil: "domcontentloaded", timeout: 60000 });
await p.waitForFunction("window.__studioReady === true", { timeout: 60000 });
await new Promise(r=>setTimeout(r,1800));
const info = await p.evaluate(() => ({
  objects: window.__studio.getObjects().length,
  meshes: window.__studio.getObjects().filter(o => o.shape === 'mesh').length,
  tris: window.__studio.getObjects().filter(o => o.shape === 'mesh').reduce((s,o)=> s + (o.positions?.length || 0)/9, 0),
}));
console.log(JSON.stringify(info), "errors:", errs.length ? errs.slice(0,2) : "none");
await b.close();
