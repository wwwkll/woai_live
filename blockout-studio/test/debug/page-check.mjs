import puppeteer from "puppeteer-core";
const b = await puppeteer.launch({ executablePath: "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe", headless: true, args:["--no-sandbox","--enable-webgl"] });
const p = await b.newPage();
p.on("console", (m) => console.log("console:", m.type(), m.text()));
p.on("pageerror", (e) => console.log("pageerror:", e.message));
await p.goto("http://127.0.0.1:4310/?scene=outdoor&layout=outdoor-a", { waitUntil: "domcontentloaded" });
await new Promise(r=>setTimeout(r,4000));
console.log("ready:", await p.evaluate(()=>window.__studioReady), "err:", await p.evaluate(()=>window.__studioError||null));
await b.close();
