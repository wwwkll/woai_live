// 把示范场景的出图与描述做成一份可直接打开的对照页面。
// 左边白模图，右边系统写的描述，下面附彩色标注图核对元素位置。
import fs from 'node:fs/promises';
import path from 'node:path';

const SHOT_DIR = path.resolve(process.cwd(), 'data/shots/demo');
const OUT = path.resolve(process.cwd(), '../temp/描述效果对照.html');
const results = JSON.parse(await fs.readFile(path.join(SHOT_DIR, 'describe-results.json'), 'utf8'));

const esc = (s) => String(s).replace(/[&<>]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[c]));

// 每个场景一句说明，讲清这一组要验证什么
const SCENE_NOTES = {
  'demo-plaza': '一片广场：树、六角亭、一栋楼、主角和配角站在前面，后面还有一群群演排成两排。',
  'demo-classroom': '一间教室：12 张课桌排成 3 行 4 列，老师站在讲台前，一个学生是主角，另外三个学生的朝向各不相同。',
  'demo-street': '一条街道：路边 5 根路灯列成一排，行道树 6 棵成一条线，两辆车一正一反停在路上，主角站在人行道边。',
  'demo-living': '一间客厅：沙发对着一扇窗，两人面对面说话，四把椅子散在周围。',
  'demo-nature': '一处自然山水：两座山头，山顶压着雪，山谷里流过一条河，河边放宽成一潭湖，山坡上长着成片的树，两个人站在岸边看山。',
  'demo-bedroom': '一间卧室：床靠着墙，床上有被子和两个枕头，床头柜上有台灯，墙上有窗，还有衣柜和书桌，一个人坐在床边。',
  'demo-office': '一间办公室：两排工位，每个工位有桌面、显示器和椅子，左手边一组会议桌椅，两个人站着说话，一个人坐着。',
  'demo-restaurant': '一间餐厅：4 张方桌各配四把椅子，桌上摆着餐盘和杯子，后墙挂着三幅画，两个人对坐吃饭，一名服务员站在旁边。',
  'demo-hospital': '一段医院走廊：右侧一排病房门和门牌，左侧是窗和一排长椅，顶上一排灯，医生和护士迎面走来。',
  'demo-warehouse': '一间仓库车间：三列两排的货架，地上堆着货箱，还有一辆叉车，三个人在现场干活。',
};

const scenes = [...new Map(results.map((r) => [r.sceneId, r])).keys()];

function sectionOf(id) {
  const shots = results.filter((r) => r.sceneId === id);
  const name = shots[0].sceneName;
  const cards = shots.map((s) => {
    const imgRel = path.relative(path.dirname(OUT), s.path).replace(/\\/g, '/');
    const labelRel = s.labelPath ? path.relative(path.dirname(OUT), s.labelPath).replace(/\\/g, '/') : null;
    return `
    <article class="shot">
      <header>
        <h3>${esc(s.camera.name)}</h3>
        <span class="meta">${s.camera.width}×${s.camera.height} · ${s.camera.lens} 毫米 · 机位 ${esc(s.camera.id)}</span>
      </header>
      <div class="pair">
        <figure>
          <a href="${imgRel}" target="_blank"><img src="${imgRel}" alt="${esc(s.camera.name)}"></a>
          <figcaption>白模出图（点开看原图）</figcaption>
        </figure>
        <div class="desc">
          <div class="desc-title">系统自动生成的描述</div>
          <pre>${esc(s.text)}</pre>
        </div>
      </div>
      ${labelRel ? `<figure class="labels">
        <a href="${labelRel}" target="_blank"><img src="${labelRel}" alt="彩色标注图"></a>
        <figcaption>按类型染色的标注图：同一个颜色就是一种元素，用来看描述有没有指错位置</figcaption>
      </figure>` : ''}
    </article>`;
  }).join('');
  return `
  <section class="scene">
    <h2>${esc(name)}</h2>
    <p class="note">${esc(SCENE_NOTES[id] || '')}</p>
    ${cards}
  </section>`;
}

const html = `<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>白模出图与自动描述对照</title>
<style>
  :root { color-scheme: light; }
  body { margin: 0; font-family: "Microsoft YaHei", "PingFang SC", system-ui, sans-serif; background: #f3f4f6; color: #1f2328; }
  .wrap { max-width: 1560px; margin: 0 auto; padding: 28px 32px 64px; }
  h1 { font-size: 26px; margin: 0 0 8px; }
  .lead { color: #57606a; font-size: 14px; line-height: 1.8; margin: 0 0 6px; }
  .lead code { background: #e7e9ec; border-radius: 4px; padding: 1px 5px; font-size: 13px; }
  nav { display: flex; flex-wrap: wrap; gap: 8px; margin: 18px 0 8px; }
  nav a { background: #fff; border: 1px solid #d0d7de; border-radius: 999px; padding: 5px 14px; font-size: 13px; color: #1f2328; text-decoration: none; }
  nav a:hover { border-color: #7a8aa0; }
  .scene { margin-top: 40px; }
  .scene h2 { font-size: 20px; margin: 0 0 4px; padding-bottom: 8px; border-bottom: 2px solid #d0d7de; }
  .note { color: #57606a; font-size: 13.5px; margin: 8px 0 18px; }
  .shot { background: #fff; border: 1px solid #d8dee4; border-radius: 10px; padding: 16px 18px 18px; margin-bottom: 20px; box-shadow: 0 1px 2px rgba(0,0,0,.04); }
  .shot header { display: flex; align-items: baseline; gap: 12px; margin-bottom: 12px; }
  .shot h3 { font-size: 16px; margin: 0; }
  .meta { color: #6b7785; font-size: 12.5px; }
  .pair { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr); gap: 20px; align-items: start; }
  @media (max-width: 1180px) { .pair { grid-template-columns: 1fr; } }
  figure { margin: 0; }
  figure img { width: 100%; display: block; border-radius: 6px; border: 1px solid #e2e5e9; background: #111; }
  figcaption { color: #6b7785; font-size: 12px; margin-top: 6px; }
  .labels { margin-top: 16px; }
  .labels img { max-width: 640px; }
  .desc { background: #fbfcfd; border: 1px solid #e2e5e9; border-radius: 8px; padding: 12px 14px; }
  .desc-title { font-size: 12.5px; color: #6b7785; margin-bottom: 8px; letter-spacing: .04em; }
  pre { margin: 0; white-space: pre-wrap; word-break: break-word; font-family: "Microsoft YaHei", "PingFang SC", system-ui, sans-serif; font-size: 14px; line-height: 1.95; color: #1f2328; }
  .check { background: #fff; border: 1px solid #d8dee4; border-radius: 10px; padding: 18px 22px; margin-top: 28px; }
  .check h2 { font-size: 17px; margin: 0 0 10px; }
  .check ul { margin: 0; padding-left: 20px; line-height: 2; font-size: 14px; color: #30363d; }
</style>
</head>
<body>
<div class="wrap">
  <h1>白模出图与自动描述对照</h1>
  <p class="lead">左边是白模出图，右边是系统自动写的画面描述。每个场景两台机位，同一批元素换个角度看，描述应当跟着变。</p>
  <p class="lead">下面每组还附一张按类型染色的标注图，颜色和描述里的“什么颜色”对得上，用它可以核对描述有没有把位置、数量、排列方式说错。</p>
  <nav>${scenes.map((id) => `<a href="#${id}">${esc(results.find((r) => r.sceneId === id).sceneName)}</a>`).join('')}</nav>

  <div class="check">
    <h2>这次重点看这几处</h2>
    <ul>
      <li>人群和成排的东西有没有说清<b>几个</b>、是<b>阵列排列还是散乱排列</b>、<b>朝哪边</b>。</li>
      <li>主角、配角有没有单独点出来，说清在哪个格子、什么颜色、朝哪边。</li>
      <li>染了色的场景有没有把每个类型的颜色讲清楚。</li>
      <li>换了机位之后，描述里的方位、远近、朝向有没有跟着变。</li>
    </ul>
  </div>

  ${scenes.map((id) => `<div id="${id}">${sectionOf(id)}</div>`).join('')}
</div>
</body>
</html>
`;

await fs.mkdir(path.dirname(OUT), { recursive: true });
await fs.writeFile(OUT, html, 'utf8');
console.log('页面:', OUT);
console.log('大小:', (Buffer.byteLength(html) / 1024).toFixed(1), 'KB，共', results.length, '张图');
