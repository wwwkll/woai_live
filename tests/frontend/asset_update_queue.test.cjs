// 挂载实际Vue更新队列；内存渲染器、存储和API替身，不连接真实服务。
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createRequire } = require('node:module');
const req = createRequire(path.resolve('frontend-admin/package.json'));
const vue = req('vue'), ts = req('typescript'), compiler = req('@vue/compiler-sfc');
const empty = () => ({counts:{queued:0,running:0,completed:0,failed:0,skipped:0},items:[],batches:[]});
const flush = async () => { await new Promise(setImmediate); await vue.nextTick(); };

function mount(api, values = new Map()) {
  const timers = [], modules = new Map();
  const globals = { console, JSON, crypto:require('node:crypto').webcrypto,
    localStorage:{getItem:k=>values.get(k)||null,setItem:(k,v)=>values.set(k,v),removeItem:k=>values.delete(k)},
    setTimeout:fn=>{timers.push(fn);return timers.length;},clearTimeout(){} };
  const code = source => ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
  function load(name) {
    if(modules.has(name))return modules.get(name);
    const module={exports:{}};
    vm.runInNewContext(code(fs.readFileSync(path.resolve('frontend-admin/src',name+'.ts'),'utf8')),
      {...globals,module,exports:module.exports,require:req});
    modules.set(name,module.exports);return module.exports;
  }
  const file='frontend-admin/src/AssetUpdateQueue.vue';
  const parsed=compiler.parse(fs.readFileSync(file,'utf8'));
  const module={exports:{}};
  vm.runInNewContext(code(compiler.compileScript(parsed.descriptor,{id:'AssetUpdateQueue',inlineTemplate:true}).content),
    {...globals,module,exports:module.exports,require:n=>n.startsWith('./')?load(n.slice(2)):req(n)});
  function node(type,text=''){return {type,text,props:{},children:[],parent:null};}
  const renderer=vue.createRenderer({
    createElement:type=>node(type),createText:text=>node('text',text),createComment:()=>node('comment'),
    setText:(n,text)=>n.text=text,setElementText:(n,text)=>{n.text=text;n.children=[];},
    patchProp:(n,key,old,value)=>n.props[key]=value,
    insert(n,parent,anchor){if(n.parent){const i=n.parent.children.indexOf(n);if(i>=0)n.parent.children.splice(i,1);}n.parent=parent;const i=parent.children.indexOf(anchor);parent.children.splice(i<0?parent.children.length:i,0,n);},
    remove(n){if(n.parent){const i=n.parent.children.indexOf(n);if(i>=0)n.parent.children.splice(i,1);n.parent=null;}},
    parentNode:n=>n.parent,nextSibling:n=>n.parent?.children[n.parent.children.indexOf(n)+1]||null,
  });
  const root=node('root'), app=renderer.createApp(module.exports.default,{api});
  const instance=app.mount(root);
  const text=n=>[n.text,...n.children.map(text)].join(' ');
  const find=(n,predicate)=>predicate(n)?n:n.children.map(c=>find(c,predicate)).find(Boolean);
  return {instance,app,timers,values,text:()=>text(root),click:label=>{
    const button=find(root,n=>n.type==='button'&&text(n).includes(label));assert.ok(button,'找不到按钮 '+label);return button.props.onClick();
  },ApiError:load('api').ApiError};
}

test('挂载只读取；真实队列显示当前步骤、批次进度及失败原因', async () => {
  const calls=[];
  const data={...empty(),counts:{queued:1,running:1,completed:1,failed:1,skipped:0},
    items:[{id:'a',name:'点头视频',force:true,status:'running',stage:'lip_cache'},
           {id:'b',name:'失败视频',force:false,status:'failed',error:'白平衡需要复查'}],
    batches:[{id:'batch',force:true,total:4,done:2,counts:{completed:1,failed:1,queued:1}}]};
  const rt=mount(async (url,method='GET')=>{calls.push({url,method});return data;});
  await flush();rt.click('更新队列');await flush();
  assert.match(rt.text(),/点头视频/);assert.match(rt.text(),/口型缓存准备/);
  assert.match(rt.text(),/白平衡需要复查/);assert.match(rt.text(),/已结束 2 \/ 4/);
  assert.ok(calls.every(c=>c.method==='GET'));
  rt.app.unmount();
  const count=calls.length;for(const timer of rt.timers)timer();await flush();assert.equal(calls.length,count);
});

test('网络未知提交刷新后不会自动重发，显式重试沿用同一提交编号', async () => {
  const values=new Map(), posts=[];let rt;
  const api=async (url,method='GET',body,key)=>{
    if(method==='GET')return empty();
    posts.push({body,key});
    if(posts.length===1)throw new rt.ApiError('网络断开，结果未知');
    return {batch_id:'accepted',queued:true,processed:['a'],skipped:[],total:1};
  };
  rt=mount(api,values);await flush();
  await assert.rejects(rt.instance.submit({asset_ids:['a'],force:true}),/结果未知/);
  assert.equal(posts.length,1);assert.ok(values.size);
  rt.app.unmount();
  rt=mount(api,values);await flush();assert.equal(posts.length,1);
  rt.click('更新队列');await flush();assert.match(rt.text(),/上一笔提交结果尚未确认/);
  await rt.click('重试原提交');await flush();
  assert.equal(posts.length,2);assert.equal(posts[0].key,posts[1].key);
  assert.equal(JSON.stringify(posts[0].body),JSON.stringify(posts[1].body));assert.equal(values.size,0);
  rt.app.unmount();
});

test('查询能核对已经接收但回执丢失的提交，不必再写入', async () => {
  const values=new Map([['woai-asset-update-intent',JSON.stringify({key:'known-key',body:{queue:true}})]]);
  const calls=[];
  const rt=mount(async (url,method='GET')=>{calls.push(method);return {...empty(),batches:[{id:'batch',request_key:'known-key',total:0,done:0,counts:{}}]};},values);
  await flush();assert.equal(values.size,0);assert.deepEqual(calls,['GET']);rt.app.unmount();
});

test('队列查询损坏时保留上次状态及任务，不误报全部完成', async () => {
  let reads=0;
  const rt=mount(async()=>++reads===1?{...empty(),counts:{...empty().counts,queued:1},
    items:[{id:'a',name:'等待视频',status:'queued',stage:'queued'}]}:{broken:true});
  await flush();rt.click('更新队列');await flush();
  assert.match(rt.text(),/响应格式异常/);assert.match(rt.text(),/等待视频/);assert.match(rt.text(),/等待 1/);
  rt.app.unmount();
});

test('旧接口忽略queue或回执损坏时不能冒充统一队列已接收', async () => {
  const rt=mount(async(url,method='GET')=>method==='GET'?empty():{processed:['a'],total:1});
  await flush();await assert.rejects(rt.instance.submit({asset_ids:['a']}),/未返回有效的统一队列回执/);
  assert.ok(rt.values.size);assert.match(rt.text(),/尚未确认/);rt.app.unmount();
});
