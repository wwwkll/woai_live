// 独立HTML原型的隔离状态检查；不访问浏览器、网络、数据库或模型服务。
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');

const htmlPath = process.argv[2];
if (!htmlPath) throw new Error('用法：node tests/manual/check_planning_prototype.cjs <HTML绝对路径> [报告目录]');
const output = path.resolve(process.argv[3] || 'tests/.artifacts/planning-prototype-v3');
const html = fs.readFileSync(htmlPath, 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)?.[1];
assert.ok(script, 'HTML应包含内联脚本');
new Function(script);

const nodes = new Map();
const storage = new Map();
const downloads = [];
const timers = [];
function element(id) {
  if (!nodes.has(id)) nodes.set(id, {
    innerHTML: '', textContent: '', value: '', checked: false, disabled: false,
    scrollTop: 0, hidden: false, style: {}, classList: { add() {}, remove() {}, toggle() {} },
    showModal() { this.open = true; }, close() { this.open = false; },
    select() {}, focus() {}, append() {}, scrollIntoView() {}, remove() {},
    click() { downloads.push(this.download); },
    insertAdjacentHTML(_position, text) { this.innerHTML = text + this.innerHTML; },
  });
  return nodes.get(id);
}
const context = {
  console, Date, Math, Set, Map, Number, String, JSON, Blob, innerWidth: 1440,
  document: {
    getElementById: element,
    querySelectorAll: () => [],
    querySelector: (selector) => selector === '.batch-strip' ? element('batch-strip') : null,
    createElement: () => element('temporary'), body: element('document-body'),
  },
  localStorage: { getItem: (key) => storage.get(key), setItem: (key, value) => storage.set(key, value) },
  navigator: { clipboard: { writeText: async () => {} } },
  window: { addEventListener() {} },
  setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
  clearTimeout() {}, setInterval() {},
  URL: { createObjectURL: () => 'blob:prototype-test', revokeObjectURL() {} },
};
vm.createContext(context);
vm.runInContext(script, context, { timeout: 5000 });
const run = (source) => vm.runInContext(source, context, { timeout: 5000 });
const results = [];
function check(name, fn) { fn(); results.push({ name, result: 'passed' }); }

check('初始条目、正反组和无人工确认入口', () => {
  assert.ok(element('content').innerHTML.includes('开始生成'));
  assert.ok(!element('content').innerHTML.includes('确认本版'));
  assert.equal(run('state.groups.length'), 3);
  assert.ok(run('card(1).forwardGroupId !== card(1).reverseGroupId'));
  assert.equal(run('card(1).results[2].reverseState'), 'failed');
});
check('复制和导出不提交生成', () => {
  run('prepare(2);exportManifest(2)');
  assert.equal(run('state.jobs.length'), 0);
  assert.equal(downloads.length, 1);
});
check('正反组独立编辑，关闭可反向后继续固定追加', () => {
  run('openGroup(card(1).forwardGroupId)');
  for (const [id, value] of Object.entries({ 'g-name': '独立编辑组名', 'g-desc': '单独维护的说明', 'g-category': '日常动作', 'g-emotion': '平静', 'g-start': '正面待机', 'g-end': '正面待机' })) element(id).value = value;
  element('g-speech').checked = true;
  run('saveGroup();card(1).reversible=false;openUpload(1);demoMixedUpload()');
  assert.equal(run('groupFor(card(1).results.at(-2)).name'), '独立编辑组名');
  assert.equal(run('card(1).name'), '轻轻点头，表示认可');
  assert.equal(run('card(1).results.length'), 7);
  assert.equal(run('state.groups.length'), 3);
  assert.ok(element('upload-report').innerHTML.includes('成功 2 个 / 失败 1 个'));
});
check('正反媒体独立、失败可重试且不重复建组', () => {
  run("retryMedia('seed-reverse');tickMedia();tickMedia();tickMedia()");
  assert.equal(run("findAsset('seed-reverse').r.media"), 'ready');
  assert.equal(run('state.groups.length'), 3);
});
check('已有视频反向另建组并保留源视频', () => {
  run("openReverse('library-existing')");
  for (const [id, value] of Object.entries({ 'rev-name': '独立反向组', 'rev-desc': '倒放后的独立动作', 'rev-category': '日常动作', 'rev-emotion': '平静' })) element(id).value = value;
  element('rev-speech').checked = true;
  run('createReverseDemo()');
  assert.equal(run('state.groups.length'), 4);
  assert.equal(run('state.library.length'), 2);
  assert.equal(run('state.library[0].id'), 'library-existing');
});
check('全局跨人物排队，批量次数、完整排序和冲突草稿', () => {
  run("showSection('planning');state.queuePaused=true;enqueueCard(2);switchContext('night');enqueueCard(1);openQueue()");
  assert.ok(element('queue-list').innerHTML.includes('阿宁'));
  assert.ok(element('queue-list').innerHTML.includes('小禾'));
  run('selectWaiting(true)'); element('bulk-count').value = '3';
  assert.equal(run("applyQueueDraft('counts')"), true);
  assert.equal(run('state.jobs[0].count'), 3);
  run('moveJob(state.jobs[1].id,-1)');
  assert.equal(run("applyQueueDraft('order')"), true);
  assert.equal(run('state.jobs[0].batchId'), 'night');
  run('changeJobCount(state.jobs[0].id,4);simulateConflict()');
  assert.equal(run("applyQueueDraft('single')"), false);
  assert.equal(run('queueDraft.counts[state.jobs[0].id]'), 4);
  run('acknowledgeConflict()');
  assert.equal(run("applyQueueDraft('single')"), true);
});
check('串行生成回收、锁和两阶段处理', () => {
  run("resetDemo();switchContext('daily');card(2).count=1;enqueueCard(2);tickQueue()");
  assert.equal(run('locked(card(2))'), true);
  run('for(let i=0;i<4;i++)tickQueue()');
  assert.equal(run('state.jobs[0].status'), 'completed');
  assert.equal(run('card(2).results.length'), 1);
  assert.equal(run('card(2).results[0].media'), 'queued');
  assert.equal(run('card(2).results[0].enabled'), false);
  run('tickMedia();tickMedia();tickMedia()');
  assert.equal(run('card(2).results[0].media'), 'ready');
});
check('首尾检查、采用与启用分别进行', () => {
  run("openAssetReview('demo-a')");
  element('r-start').value = '正面待机'; element('r-end').value = '正面待机';
  element('r-in').value = '0'; element('r-out').value = '4';
  run('acceptResult()');
  assert.equal(run("findAsset('demo-a').r.status"), 'accepted');
  assert.equal(run("findAsset('demo-a').r.enabled"), false);
  run("toggleEnabled('demo-a')");
  assert.equal(run("findAsset('demo-a').r.enabled"), true);
});
check('回收失败重试不新增生成任务', () => {
  run('resetDemo()'); element('fault-mode').value = 'download_failed';
  run('card(2).count=1;enqueueCard(2);for(let i=0;i<5;i++)tickQueue()');
  assert.equal(run('state.jobs[0].status'), 'download_failed');
  run('retryCollection(state.jobs[0].id);tickQueue()');
  assert.equal(run('state.jobs.length'), 1);
  assert.equal(run('state.jobs[0].finished'), 1);
});
check('疑似OOM暂停、检查后继续且跳过剩余次数', () => {
  run('resetDemo()'); element('fault-mode').value = 'recovering';
  run('enqueueCard(2);for(let i=0;i<4;i++)tickQueue()');
  assert.equal(run('state.jobs[0].status'), 'recovering');
  assert.equal(run('state.queuePaused'), true);
  run('toggleQueuePause()');
  assert.equal(run('state.jobs[0].status'), 'oom');
});
check('刷新恢复只读取已存任务，不重复入队', () => {
  run('resetDemo();state.queuePaused=true');
  element('fault-mode').value = 'normal';
  run('enqueueCard(2)');
  const before = run('state.jobs[0].id');
  vm.runInContext(script, vm.createContext({ ...context }), { timeout: 5000 });
  const restored = JSON.parse(storage.get('woai-planning-prototype-v3'));
  assert.equal(restored.jobs.length, 1);
  assert.equal(restored.jobs[0].id, before);
  assert.equal(restored.queuePaused, true);
});

fs.mkdirSync(output, { recursive: true });
const report = { prototype: true, html: path.resolve(htmlPath), checks: results, limitations: ['隔离DOM替身验证，不是浏览器视觉验收', '未调用任何真实API或模型', '未运行正式前端类型检查/构建：本轮未改正式前端'] };
fs.writeFileSync(path.join(output, 'report.json'), JSON.stringify(report, null, 2));
console.log(`${results.length} prototype checks passed; report: ${path.join(output, 'report.json')}`);
