// 编译真实Vue组件，以内存宿主执行交互，不访问正式后台或浏览器。
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const req=require('node:module').createRequire(path.resolve('frontend-admin/package.json'));
const vue=req('vue'),compiler=req('@vue/compiler-sfc'),ts=req('typescript');
global.document={activeElement:null};
const {descriptor}=compiler.parse(fs.readFileSync('frontend-admin/src/VideoChains.vue','utf8'));
const source=compiler.compileScript(descriptor,{id:'VideoChains',inlineTemplate:true}).content;
const code=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
const mod={exports:{}};
vm.runInNewContext(code,{module:mod,exports:mod.exports,require:req,console,window:{addEventListener(){},removeEventListener(){}},confirm:()=>true});
const host=vue.createRenderer({
 createElement:tag=>({tag,tagName:tag.toUpperCase(),children:[],props:{},addEventListener(){},removeEventListener(){},setAttribute(){}}),createText:text=>({text}),createComment:text=>({text}),
 setText:(n,text)=>n.text=text,setElementText:(n,text)=>{n.text=text;n.children=[]},
 patchProp:(n,key,_old,value)=>n.props[key]=value,
 insert(n,p,anchor){if(n.parent){const i=n.parent.children.indexOf(n);if(i>=0)n.parent.children.splice(i,1)}n.parent=p;const i=p.children.indexOf(anchor);p.children.splice(i<0?p.children.length:i,0,n)},
 remove(n){const i=n.parent?.children.indexOf(n);if(i>=0)n.parent.children.splice(i,1)},
 parentNode:n=>n.parent,nextSibling:n=>n.parent?.children[n.parent.children.indexOf(n)+1],
});
function all(n){return [n,...(n.children||[]).flatMap(all)]}
function text(n){return (n.text||'')+(n.children||[]).map(text).join('')}
async function flush(){await new Promise(r=>setImmediate(r));await vue.nextTick()}
async function mount(active=false){
 const calls=[];let rows=[{id:'c',version:1,name:'拿杯聊天',description:'适合闲聊',nodes:[{name:'拿杯',group_ids:['g1']},{name:'说话',group_ids:['g2']}],check:{ok:true}}];
 const groups=[{id:'g1',name:'自然拿杯',start:'A',end:'B',allow_speech:false,chain_only:true,member_count:2},{id:'g2',name:'持杯说话',start:'B',end:'B',allow_speech:true,chain_only:true,member_count:3}];
 const api=async(url,method='GET',data)=>{calls.push({url,method,data});if(url.startsWith('/video-groups'))return groups;if(url.startsWith('/pose-states'))return [{id:'A',name:'空手'},{id:'B',name:'持杯'}];if(url.endsWith('/check'))return {ok:true,errors:[],loopable_nodes:[1]};if(method==='PUT'){const row={...data,id:'c',version:2,check:{ok:true}};rows=[row];return row}return JSON.parse(JSON.stringify(rows))};
 const root={children:[]},app=host.createApp(mod.exports.default,{api,avatarId:'avatar',active});app.mount(root);await flush();
 const button=label=>all(root).find(n=>n.tag==='button'&&text(n).includes(label));
 return {root,app,calls,button};
}
test('真实组件列表与侧栏支持多个组，不提供成员选择或重复对口型开关',async()=>{
 const p=await mount();assert.match(text(p.root),/拿杯聊天/);await p.button('编辑 →').props.onClick();await flush();
 const node=all(p.root).find(n=>n.tag==='button'&&n.props.class==='chain-node-button');node.props.onClick();await flush();
 const checkboxes=all(p.root).filter(n=>n.tag==='input'&&n.props.type==='checkbox');assert.equal(checkboxes.length,2);
 assert.match(text(p.root),/具体视频由系统选取/);assert.doesNotMatch(text(p.root),/选择具体视频/);
 checkboxes[1].props['onUpdate:modelValue'](['g1','g2']);p.button('完成').props.onClick();await flush();
 await p.button('保存').props.onClick();await flush();assert.equal(p.calls.find(c=>c.method==='PUT').data.nodes[0].group_ids.length,2);
 p.app.unmount();
});
test('修改说明再保存发送真实PUT契约及乐观版本',async()=>{
 const p=await mount();p.button('编辑 →').props.onClick();await flush();
 const desc=all(p.root).find(n=>n.tag==='textarea');desc.props['onUpdate:modelValue']('新的模型调用说明');await flush();
 await p.button('保存').props.onClick();await flush();const save=p.calls.find(c=>c.method==='PUT');
 assert.equal(save.data.description,'新的模型调用说明');assert.equal(save.data.version,1);assert.equal(save.data.nodes[0].group_ids[0],'g1');p.app.unmount();
});
test('活动会话禁用新建和保存，保留只读查看',async()=>{
 const p=await mount(true);assert.equal(p.button('新建视频链').props.disabled,true);p.button('编辑 →').props.onClick();await flush();assert.equal(p.button('保存').props.disabled,true);p.app.unmount();
});
test('拖动节点更新保存顺序，不改变组引用',async()=>{
 const p=await mount();p.button('编辑 →').props.onClick();await flush();
 const nodes=all(p.root).filter(n=>n.tag==='article'&&n.props.class==='chain-node');
 nodes[0].props.onDragstart();nodes[1].props.onDrop({preventDefault(){},stopPropagation(){}});await flush();
 await p.button('保存').props.onClick();await flush();const data=p.calls.find(c=>c.method==='PUT').data;
 assert.equal(data.nodes[0].name,'说话');assert.equal(data.nodes[0].group_ids[0],'g2');p.app.unmount();
});
