// 真实前端请求层和队列控制器 + 内存HTTP替身；绝不访问本机生成服务。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createRequire } = require('node:module');
const req = createRequire(path.resolve('frontend-admin/package.json'));
const ts = req('typescript');

function runtime(fetcher = async () => { throw Error('Unexpected network request'); }) {
  const values = new Map(), modules = new Map(), timers = [];
  const globals = {
    console, Headers, Response, FormData, JSON, Error, Set, Map, Number, String, Promise,
    crypto: require('node:crypto').webcrypto, document: { hidden: false }, fetch: fetcher,
    sessionStorage: { getItem: k => values.get(k), setItem: (k, v) => values.set(k, v) },
    setTimeout: fn => { timers.push(fn); return timers.length; }, clearTimeout() {},
  };
  function load(name) {
    if (modules.has(name)) return modules.get(name);
    const file = path.resolve('frontend-admin/src', name + '.ts');
    const code = ts.transpileModule(fs.readFileSync(file, 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
    const module = { exports: {} };
    const context = vm.createContext({ ...globals, module, exports: module.exports, require: n => n.startsWith('./') ? load(n.slice(2)) : req(n) });
    vm.runInContext(code, context, { filename: file }); modules.set(name, module.exports); return module.exports;
  }
  function component(name) {
    const file = path.resolve('frontend-admin/src', name + '.vue');
    const compiler = req('@vue/compiler-sfc');
    const parsed = compiler.parse(fs.readFileSync(file, 'utf8'));
    const source = compiler.compileScript(parsed.descriptor, { id: name, inlineTemplate: true }).content;
    const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
    const module = { exports: {} };
    vm.runInContext(code, vm.createContext({ ...globals, module, exports: module.exports,
      require: n => n.endsWith('.vue') ? component(n.slice(2, -4)) : n.startsWith('./') ? load(n.slice(2)) : req(n) }), { filename: file });
    return module.exports;
  }
  return { load, component, values, timers };
}
const snapshot = (extra = {}) => ({ enabled: true, version: 1, paused: false, current: null, queued: [], history: [], health: {}, ...extra });
const card = { id: 'card-a', version: 8 };

test('旧后台缺少队列接口时明确提示，阻止生成写请求', async () => {
  const rt = runtime();
  const calls = [];
  const { ApiError } = rt.load('api');
  const queue = rt.load('generationQueue').createGenerationQueue(async (url, method = 'GET') => {
    calls.push({ url, method });
    throw new ApiError('Not Found', 404);
  });
  await assert.rejects(queue.generate(card, 2), /后台缺少视频生成队列接口/);
  assert.match(queue.error.value, /重新加载项目控制后台/);
  assert.equal(queue.loaded.value, false);
  assert.deepEqual(calls, [{ url: '/comfyui/queue', method: 'GET' }]);
});

test('请求层恢复过期控制令牌，保留原幂等键和请求体', async () => {
  const calls = [];
  const rt = runtime(async (url, init = {}) => {
    calls.push({ url, init });
    if (url === '/api/bootstrap') return Response.json({ token: 'fresh' });
    if (calls.length === 1) return Response.json({ detail: 'expired' }, { status: 403 });
    return Response.json({ job_id: 'job-a' });
  });
  const api = rt.load('api').createApiClient().api;
  await api('/comfyui/cards/card-a/generate', 'POST', { version: 8, batch_size: 2 }, 'fixed-key');
  assert.equal(calls.length, 3);
  assert.equal(new Headers(calls[2].init.headers).get('x-control-token'), 'fresh');
  assert.equal(new Headers(calls[0].init.headers).get('Idempotency-Key'), new Headers(calls[2].init.headers).get('Idempotency-Key'));
  assert.equal(calls[0].init.body, calls[2].init.body);
});

test('字段错误可读；网络中断和非JSON响应不盲目重写', async () => {
  let count = 0;
  const rt = runtime(async () => { count++; return Response.json({ detail: [{ loc: ['body', 'batch_size'], msg: '整数' }] }, { status: 422 }); });
  await assert.rejects(rt.load('api').createApiClient().api('/x', 'POST', {}), /batch_size 整数/);
  assert.equal(count, 1);
  const disconnected = runtime(async () => { throw Error('offline'); });
  await assert.rejects(disconnected.load('api').createApiClient().api('/x', 'POST', {}), /结果尚未确认/);
  const invalid = runtime(async () => new Response('<html>bad</html>'));
  await assert.rejects(invalid.load('api').createApiClient().api('/x', 'POST', {}), /非JSON/);
});

test('开发代理只改写明确本机来源，第三方来源仍交由后端拒绝', () => {
  const source = fs.readFileSync('frontend-admin/vite.config.ts', 'utf8');
  const code = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText;
  const module = { exports: {} };
  vm.runInNewContext(code, { module, exports: module.exports, Set,
    require: n => n === 'vite' ? { defineConfig: x => x } : { default: () => ({}) } });
  const config = module.exports.default; let handler;
  config.server.proxy['/api'].configure({ on: (_event, fn) => { handler = fn; } });
  const rewritten = [];
  for (const origin of ['http://127.0.0.1:5173', 'http://localhost:5173', 'https://external.invalid']) {
    handler({ setHeader: (_key, value) => rewritten.push([origin, value]) }, { headers: { origin } });
  }
  assert.equal(config.server.host, '127.0.0.1'); assert.equal(config.server.strictPort, true);
  assert.equal(rewritten.length, 2); assert.ok(rewritten.every(([, to]) => to === 'http://127.0.0.1:8765'));
});

test('挂载、轮询和刷新仅GET，不自动入队', async () => {
  const rt = runtime(), calls = [];
  const q = rt.load('generationQueue').createGenerationQueue(async (...args) => { calls.push(args); return snapshot(); });
  q.start(); await new Promise(resolve => setImmediate(resolve)); q.stop();
  assert.equal(calls.length, 1); assert.equal(calls[0][0], '/comfyui/queue'); assert.equal(calls[0][1], undefined);
});

test('快速停止再启动不让旧轮询安排第二个计时器', async () => {
  const rt = runtime(); let release, reads = 0;
  const pending = new Promise(resolve => { release = resolve; });
  const q = rt.load('generationQueue').createGenerationQueue(async () => ++reads === 1 ? pending : snapshot());
  q.start(); q.stop(); q.start(); release(snapshot());
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(rt.timers.length, 1);
  await rt.timers[0](); q.stop();
  assert.equal(reads, 2);
});

test('结果未知时刷新恢复后只由显式重试复用同一幂等键', async () => {
  const rt = runtime(), calls = []; let failed = true;
  const api = async (url, method, body, key) => {
    if (!method) return snapshot();
    calls.push({ url, body, key });
    if (failed) throw Error('response lost');
    return { job_id: 'job-a', batch_size: 2 };
  };
  const create = rt.load('generationQueue').createGenerationQueue;
  const first = create(api); await first.refresh();
  await assert.rejects(first.generate(card, 2));
  const second = create(api); await second.refresh();
  assert.equal(calls.length, 1);
  failed = false; await second.generate(card, 2);
  assert.equal(calls.length, 2); assert.equal(calls[0].key, calls[1].key); assert.equal(JSON.stringify(calls[0].body), JSON.stringify(calls[1].body));
});

test('入队成功但查询失败保留已接收凭据，不重新提交', async () => {
  const rt = runtime(); let writes = 0, reads = 0;
  const q = rt.load('generationQueue').createGenerationQueue(async (_url, method) => {
    if (method) { writes++; return { job_id: 'received' }; }
    if (++reads > 1) throw Error('query offline');
    return snapshot();
  });
  await q.refresh(); await q.generate(card, 2);
  assert.equal(q.intents.value[card.id].jobId, 'received');
  await assert.rejects(q.generate(card, 2)); assert.equal(writes, 1);
});

test('查询恢复后按准确jobId清理已接收意图，不提交新任务', async () => {
  const rt = runtime(); let writes = 0, stage = 0;
  const q = rt.load('generationQueue').createGenerationQueue(async (_url, method) => {
    if (method) { writes++; stage = 1; return { job_id: 'known-job' }; }
    if (stage === 1) throw Error('query offline');
    return snapshot(stage === 2 ? { history: [{ id: 'known-job', parent: card.id, status: 'completed' }] } : {});
  });
  await q.refresh(); await q.generate(card, 2); assert.ok(q.intents.value[card.id]);
  stage = 2; await q.refresh(); assert.equal(q.intents.value[card.id], undefined); assert.equal(writes, 1);
});

test('未核对的旧提交意图不能改参数重发', async () => {
  const rt = runtime(); let writes = 0;
  const q = rt.load('generationQueue').createGenerationQueue(async (_url, method) => { if (!method) return snapshot(); writes++; throw Error('unknown'); });
  await q.refresh(); await assert.rejects(q.generate(card, 2));
  await assert.rejects(q.generate({ ...card, version: 9 }, 3), /先在队列核对/); assert.equal(writes, 1);
});

test('已排队去重，当前活动和恢复状态均锁定编辑', async () => {
  const rt = runtime(), create = rt.load('generationQueue').createGenerationQueue;
  for (const state of ['preparing', 'submitting', 'running', 'collecting', 'unknown', 'download_failed', 'recovering']) {
    const q = create(async () => snapshot({ current: { id: 'job-a', parent: card.id, status: state } })); await q.refresh();
    assert.equal(q.locked(card.id), true); await assert.rejects(q.generate(card, 2), /已在队列/);
  }
  const q = create(async () => snapshot({ queued: [{ id: 'job-a', parent: card.id, status: 'queued' }] })); await q.refresh();
  assert.equal(q.locked(card.id), false); await assert.rejects(q.generate(card, 2), /已在队列/);
});

test('未启用和非法次数在前端拒绝，队列编辑完整保留全局ID', async () => {
  const rt = runtime(), calls = [], create = rt.load('generationQueue').createGenerationQueue;
  const off = create(async () => snapshot({ enabled: false })); await off.refresh(); await assert.rejects(off.generate(card, 2), /未启用/);
  const q = create(async (...args) => { calls.push(args); return snapshot(); }); await q.refresh();
  await assert.rejects(q.generate(card, 1.5), /整数/);
  const body = { version: 4, updates: [{ id: 'other-avatar', version: 2, batch_size: 3 }], order: ['other-avatar', 'current-avatar'] };
  await q.edit(body); assert.equal(calls.at(-1)[2], body);
  await q.recover('job-a', 'retry-download'); assert.equal(calls.at(-1)[0], '/comfyui/jobs/job-a/retry-download');
});

test('真实Vue队列、策划和完整反向编辑器可渲染，渲染不发写请求', async () => {
  const rt = runtime(), vue = req('vue'), renderer = req('@vue/server-renderer'), calls = [];
  const api = async (...args) => { calls.push(args); return snapshot({ current: {
    id: 'j', parent: 'c', name: '当前生成策略', avatar_name: '另一人物', scene_name: '夜间场景',
    status: 'running', script_revision: 2, finished: 1, batch_size: 3,
  } }); };
  const q = rt.load('generationQueue').createGenerationQueue(api); await q.refresh();
  const html = await renderer.renderToString(vue.createSSRApp(rt.component('GenerationQueue').default, { queue: q, open: true }));
  assert.ok(html.includes('当前生成策略')); assert.ok(html.includes('另一人物')); assert.ok(html.includes('夜间场景'));
  const planning = await renderer.renderToString(vue.createSSRApp(rt.component('PlanningWorkspace').default,
    { api, avatarId: 'avatar', avatars: [], queue: q, active: false, refreshKey: 0 }));
  assert.ok(planning.includes('新的素材想法')); assert.ok(!planning.includes('确认本版剧本'));
  const editor = await renderer.renderToString(vue.createSSRApp(rt.component('PlanningScriptEditor').default,
    { script: { name: '测试', reversible: true, purpose: 'interaction' }, poses: [], groups: [], disabled: false }));
  assert.ok(editor.includes('反向中文动作说明')); assert.ok(editor.includes('允许后续对口型'));
  assert.equal(calls.length, 1); // 仅显式queue.refresh；SSR没有写入副作用。
});


test('同策划不同提示词独立入队，补足目标交后端计算，达标跳过不留未知意图', async () => {
  const rt = runtime(), calls = [], jobs = [];
  const q = rt.load('generationQueue').createGenerationQueue(async (url, method, body) => {
    if (!method) return snapshot({queued:jobs});
    calls.push({url,body});
    if (body.target_count === 2) return {job_id:null,batch_size:0,skipped:true};
    const job = {id:'job-'+body.prompt_version_id,parent:card.id,prompt_version_id:body.prompt_version_id,status:'queued'};
    jobs.push(job);return {job_id:job.id,batch_size:body.batch_size};
  });
  await q.refresh();
  await q.generate({...card,prompt_version_id:'a'},2);
  await q.generate({...card,prompt_version_id:'b'},2,3);
  assert.equal(jobs.length,2);
  assert.equal(q.pending(card.id,'a').id,'job-a');
  assert.equal(q.pending(card.id,'b').id,'job-b');
  assert.equal(calls[1].body.target_count,3);
  await assert.rejects(q.generate({...card,prompt_version_id:'a'},2),/已在队列/);
  const result=await q.generate({...card,prompt_version_id:'c'},2,2);
  assert.equal(result.skipped,true);
  assert.equal(q.intents.value[card.id+':c'],undefined);
});

function mountQueue(rt, queue) {
  const vue = req('vue');
  global.document = { activeElement: null };
  const node = (type, text = '') => ({ type, tagName:type.toUpperCase(), text, children: [], props: {}, parent: null, addEventListener() {}, getAttribute(key) { return this.props[key]; } });
  const renderer = vue.createRenderer({
    createElement: type => node(type), createText: text => node('#text', text), createComment: text => node('#comment', text),
    setText: (n, text) => { n.text = text; }, setElementText: (n, text) => { n.text = text; n.children = []; },
    patchProp: (n, key, _prev, value) => { n.props[key] = value; },
    insert(n, parent, anchor) { if (n.parent) n.parent.children.splice(n.parent.children.indexOf(n), 1); n.parent = parent; const i = parent.children.indexOf(anchor); parent.children.splice(i < 0 ? parent.children.length : i, 0, n); },
    remove(n) { n.parent.children.splice(n.parent.children.indexOf(n), 1); },
    parentNode: n => n.parent, nextSibling: n => n.parent?.children[n.parent.children.indexOf(n) + 1],
  });
  const component = rt.component('GenerationQueue').default;
  const visible = vue.ref(false), root = node('root'), app = renderer.createApp({ render: () => vue.h(component, { queue, open: visible.value }) });
  app.mount(root);
  visible.value = true;
  const all = (n = root) => [n, ...n.children.flatMap(child => all(child))];
  return { app, all, button: text => all().find(n => n.type === 'button' && n.text === text), flush: async () => { await new Promise(resolve => setImmediate(resolve)); await vue.nextTick(); } };
}

test('真实面板单条/批量移除立即PUT，失败不隐藏条目', async () => {
  for (const bulk of [false, true]) {
    const rt = runtime(), writes = []; let fail = false;
    let state = snapshot({queued: ['a','b','c'].map(id => ({id, name:id, version:1, batch_size:2, status:'queued'}))});
    const q = rt.load('generationQueue').createGenerationQueue(async (_url, method, body) => {
      if (!method) return state;
      writes.push(JSON.parse(JSON.stringify(body)));
      if (fail) throw Error('任务已开始，不能移除');
      const removed = state.queued.filter(j => body.delete_ids.includes(j.id));
      state = snapshot({version:state.version+1, queued:state.queued.filter(j => !body.delete_ids.includes(j.id)), history:[...state.history,...removed.map(j => ({...j,status:'cancelled'}))]});
      return state;
    });
    const view = mountQueue(rt, q); await view.flush();
    const rows = () => view.all().filter(n => n.type === 'article' && n.props.class === 'queue-row');
    if (bulk) {
      const a = view.all(rows()[0]).find(n => n.type === 'input');
      a.props['onUpdate:modelValue'](['a','b']); await view.flush();
      await view.button('移除所选').props.onClick();
    } else {
      await view.all(rows()[0]).find(n => n.type === 'button' && n.text === '移除').props.onClick();
    }
    await view.flush();
    assert.equal(writes.length,1);
    assert.deepEqual(writes[0],{version:1,delete_ids:bulk?['a','b']:['a']});
    assert.equal(q.snapshot.value.queued.length, bulk?1:2);
    assert.ok(view.all().some(n => n.type==='p' && n.text.includes('后续不再调度')));
    const remaining = rows().find(n => view.all(n).some(child => child.type==='strong' && child.text.startsWith('c')));
    fail = true;
    await view.all(remaining).find(n => n.type==='button' && n.text==='移除').props.onClick(); await view.flush();
    assert.equal(writes.length,2);
    assert.ok(q.snapshot.value.queued.some(j=>j.id==='c'));
    assert.ok(view.all().some(n=>n.props.role==='alert' && n.text.includes('不能移除')));
    view.app.unmount();
  }
});

test('移除回执后，先前发出的迟到查询不能把已移除项恢复到等待列表', async () => {
  const rt = runtime(); let release, reads=0;
  const before=snapshot({queued:[{id:'a',status:'queued'}]});
  const after=snapshot({version:2,history:[{id:'a',status:'cancelled'}]});
  const q=rt.load('generationQueue').createGenerationQueue(async (_url,method)=>{
    if(method) return after;
    if(++reads===1) return before;
    return new Promise(resolve=>{release=resolve;});
  });
  await q.refresh(); const read=q.refresh(); await q.remove(['a']); release(before); await read;
  assert.equal(q.snapshot.value.version,2);
  assert.equal(q.snapshot.value.queued.length,0);
});


test('队列排序、单条次数、批量次数立即提交；移除保存入口，冲突和非法输入不重放', async () => {
  const rt = runtime(), writes = []; let reject = false, release;
  let state = snapshot({queued:['a','b','c'].map(id=>({id,name:id,version:1,batch_size:2,status:'queued'}))});
  const q = rt.load('generationQueue').createGenerationQueue(async (_url,method,body)=>{
    if (!method) return state;
    writes.push(JSON.parse(JSON.stringify(body)));
    if (reject) { state = {...state,version:state.version+1,queued:state.queued.filter(j=>j.id!=='a')}; throw Error('队列已变化，请刷新后操作'); }
    if (release === null) await new Promise(resolve=>{release=resolve;});
    assert.equal(body.version,state.version);
    const jobs = state.queued.map(job=>{
      const update=body.updates?.find(u=>u.id===job.id);
      if(update) { assert.equal(update.version,job.version); return {...job,batch_size:update.batch_size,version:job.version+1}; }
      return job;
    });
    state = {...state,version:state.version+1,queued:body.order?body.order.map(id=>jobs.find(j=>j.id===id)):jobs};
    return state;
  });
  const view=mountQueue(rt,q); await view.flush();
  const rows=()=>view.all().filter(n=>n.type==='article'&&n.props.class==='queue-row');
  const button=(index,text)=>view.all(rows()[index]).find(n=>n.type==='button'&&n.text===text);
  const input=index=>view.all(rows()[index]).find(n=>n.type==='input'&&n.props.type==='number');
  assert.equal(view.button('保存队列调整'),undefined);
  await button(0,'下移').props.onClick(); await view.flush();
  assert.deepEqual(writes[0],{version:1,order:['b','a','c']});
  await button(1,'上移').props.onClick(); await view.flush();
  assert.deepEqual(writes[1],{version:2,order:['a','b','c']});
  const countInput=input(0);
  countInput.value='7'; await countInput.props.onChange({target:countInput}); await view.flush();
  assert.deepEqual(writes[2],{version:3,updates:[{id:'a',version:1,batch_size:7}]});
  assert.equal(q.snapshot.value.queued[0].batch_size,7);
  const invalid=input(0); invalid.value='0'; await invalid.props.onChange({target:invalid}); await view.flush();
  assert.equal(writes.length,3); assert.equal(invalid.value,'7');
  assert.ok(view.all().some(n=>n.props.role==='alert'&&n.text.includes('1～100整数')));
  const checkbox=view.all(rows()[0]).find(n=>n.type==='input');
  checkbox.props['onUpdate:modelValue'](['a','c']);
  const bulk=view.all().find(n=>n.type==='input'&&n.props['aria-label']==='批量运行次数');
  bulk.props['onUpdate:modelValue'](5); await view.flush();
  await view.button('应用到所选次数').props.onClick(); await view.flush();
  assert.deepEqual(writes[3],{version:4,updates:[{id:'a',version:2,batch_size:5},{id:'c',version:1,batch_size:5}]});
  // 写入期间禁用并忽略重复点击，避免发出基于旧版本的第二个请求。
  release=null;
  const pending=button(0,'下移').props.onClick(); await view.flush();
  assert.equal(button(0,'下移').props.disabled,true);
  await button(0,'下移').props.onClick(); assert.equal(writes.length,5);
  release(); await pending; await view.flush();
  reject=true;
  await button(0,'下移').props.onClick(); await view.flush();
  assert.equal(writes.length,6);
  assert.equal(q.snapshot.value.queued.some(j=>j.id==='a'),false);
  assert.equal(rows().length,2);
  assert.ok(view.all().some(n=>n.props.role==='alert'&&n.text.includes('队列已变化')));
  view.app.unmount();
});
