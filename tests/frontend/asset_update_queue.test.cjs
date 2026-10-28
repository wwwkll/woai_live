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
  const rt=mount(async (url,method='GET')=>{calls.push({url,method});return {...data};});
  await flush();rt.click('更新队列');await flush();
  assert.match(rt.text(),/点头视频/);assert.match(rt.text(),/口型缓存准备/);
  assert.doesNotMatch(rt.text(),/失败视频/);
  data.items=[{...data.items[0],status:'failed',error:'白平衡需要复查'},data.items[1]];
  await rt.click('刷新');await flush();rt.click('失败');await flush();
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

test('重复提交只提示本次未新增，不新增重复结果行', async () => {
  const data={...empty(),control_supported:true,items:[{id:'a',name:'已有视频',status:'queued'}]};
  const rt=mount(async(url,method='GET')=>method==='GET'?data:{queued:true,batch_id:'old',processed:[],
    skipped:[{id:'asset',job_id:'a'}],total:0});
  await flush();await rt.instance.submit({asset_ids:['asset'],force:true});await flush();
  assert.match(rt.text(),/本次没有新增任务或重复记录/);
  assert.equal(rt.text().split('已有视频').length-1,1);rt.app.unmount();
});

test('已接收的纯重复回执可通过request_key核对，不重复写入', async () => {
  const values=new Map([['woai-asset-update-intent',JSON.stringify({key:'duplicate-key',body:{queue:true}})]]);
  const calls=[];
  const rt=mount(async(url,method='GET')=>{calls.push({url,method});return {...empty(),receipt:{queued:true,processed:[],skipped:[{id:'a'}]}};},values);
  await flush();assert.equal(values.size,0);assert.equal(calls.length,1);
  assert.match(calls[0].url,/request_key=duplicate-key/);assert.equal(calls[0].method,'GET');rt.app.unmount();
});

test('暂停、继续和停止全部调用明确的控制接口', async () => {
  const data={...empty(),control_supported:true,paused:false,counts:{...empty().counts,queued:1},
    items:[{id:'job',name:'等待视频',status:'queued'}]};
  const writes=[];
  const rt=mount(async(url,method='GET',body)=>{
    if(method==='GET')return data;
    writes.push({url,body});data.paused=body.action!=='resume';return {ok:true};
  });
  await flush();rt.click('更新队列');await flush();
  await rt.click('暂停派发');await flush();assert.equal(writes[0].body.action,'pause');
  await rt.click('继续队列');await flush();assert.equal(writes[1].body.action,'resume');
  await rt.click('停止全部');await flush();assert.equal(writes[2].body.action,'stop');assert.equal(writes[2].body.all,true);
  assert.ok(writes.every(w=>w.url==='/assets/update-queue/control'));rt.app.unmount();
});

test('批量停止只提交选中的活动任务，完成历史可单独查看', async () => {
  const data={...empty(),control_supported:true,items:[{id:'job',name:'等待视频',status:'queued'},
    {id:'done',name:'完成视频',status:'completed'}]};
  const writes=[];
  const rt=mount(async(url,method='GET',body)=>{if(method==='GET')return {...data};writes.push(body);return {ok:true};});
  await flush();rt.click('更新队列');await flush();assert.doesNotMatch(rt.text(),/完成视频/);
  rt.click('选择当前列表');await flush();await rt.click('停止选中任务');await flush();
  assert.deepEqual(Array.from(writes[0].job_ids),['job']);assert.equal(writes[0].all,false);
  data.items=[{...data.items[0],status:'completed'},data.items[1]];
  await rt.click('刷新');await flush();rt.click('已完成');await flush();
  assert.match(rt.text(),/等待视频/);assert.doesNotMatch(rt.text(),/完成视频/);rt.app.unmount();
});

test('旧终态和旧批次不展示，本次结束暂留，关闭重开及组件重建后清空', async () => {
  let data={...empty(),control_supported:true,counts:{...empty().counts,queued:1,completed:37},
    items:[{id:'active',parent:'batch-active',name:'本次视频',status:'queued'},
           {id:'old',parent:'batch-old',name:'以前视频',status:'completed'}],
    batches:[{id:'batch-active',status:'queued',force:true,total:1,done:0,counts:{queued:1}},
             {id:'batch-old',status:'completed',force:false,total:18,done:18,counts:{completed:18}}]};
  const api=async()=>structuredClone(data);
  let rt=mount(api);await flush();rt.click('更新队列');await flush();
  assert.match(rt.text(),/本次视频/);assert.doesNotMatch(rt.text(),/已结束 18 \/ 18|以前视频|完成 37/);
  data={...data,counts:{...data.counts,queued:0,completed:38},
    items:[{...data.items[0],status:'completed'},data.items[1]],
    batches:[{...data.batches[0],status:'completed',done:1,counts:{completed:1}},data.batches[1]]};
  await rt.click('刷新');await flush();rt.click('已完成');await flush();
  assert.match(rt.text(),/本次视频/);assert.match(rt.text(),/已结束 1 \/ 1/);assert.doesNotMatch(rt.text(),/以前视频/);
  rt.click('关闭');await flush();rt.click('更新队列');await flush();rt.click('已完成');await flush();
  assert.doesNotMatch(rt.text(),/本次视频|以前视频|已结束 1 \/ 1|已结束 18 \/ 18/);
  rt.app.unmount();rt=mount(api);await flush();rt.click('更新队列');await flush();
  assert.doesNotMatch(rt.text(),/本次视频|以前视频|已结束 \d+ \/ \d+/);rt.app.unmount();
});

test('停止中单独显示且旧后端控制能力缺失时不写请求', async () => {
  let posts=0;
  const rt=mount(async(url,method='GET')=>{if(method!=='GET')posts++;return {...empty(),
    items:[{id:'a',name:'正在停止视频',status:'cancelling',stage:'lip_cache'}]};});
  await flush();rt.click('更新队列');await flush();assert.match(rt.text(),/等待当前步骤返回/);
  await rt.click('停止全部');await flush();assert.equal(posts,0);assert.match(rt.text(),/尚未加载队列控制功能/);rt.app.unmount();
});
