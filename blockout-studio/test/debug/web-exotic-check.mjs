import puppeteer from "puppeteer-core";
const b = await puppeteer.launch({ executablePath: "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe", headless: true, args:["--no-sandbox","--enable-webgl","--ignore-gpu-blocklist"] });
const p = await b.newPage();
const errs = [];
p.on("pageerror", e => errs.push(e.message));
p.on("console", m => { if (m.type() === "error") errs.push(m.text()); });
await p.goto("http://127.0.0.1:4310/?scene=arch-exotic", { waitUntil: "domcontentloaded", timeout: 60000 });
await p.waitForFunction("window.__studioReady === true", { timeout: 60000 });
await new Promise(r=>setTimeout(r,1800));
const info = await p.evaluate(() => ({
  objects: window.__studio.getObjects().length,
  withNormals: window.__studio.getObjects().filter(o => Array.isArray(o.normals)).length,
}));
console.log(JSON.stringify(info), "errors:", errs.length ? errs.slice(0,3) : "none");
await b.close();
