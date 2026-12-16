<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import type { Row, Api } from './api'
import { docSummary } from './structuredDoc'

const props = defineProps<{ error:string, projectId:string, call:Api, projects:Row[], roles:Row[], episodes:Row[], assets:Row[], documents:Row[], sources:Row[] }>()
const emit = defineEmits<{ document:[Row], role:[Row], asset:[string,string,string], jump:[Row], changed:[] }>()
const base = '/projects/' + props.projectId + '/kb'
const categories=ref<Row[]>([]), kb=ref<Row>({})
const catalog = ref<Row[]>([]), compatible = ref(false), loading = ref(true), loadIssue = ref('')
const tab = ref('docs'), page = ref(1), keyword = ref(''), match = ref(''), hits = ref<Record<string,string[]> | null>(null)
const focus = ref<Row>(), snapshot = ref<Row>(), graphNode = ref<Row>(), graph = ref<HTMLDialogElement>()
const episode = ref(''), point = ref('end'), offset = ref(0), trail = ref<string[]>([])
const basics = [{name:'人物',code:'person'},{name:'场地',code:'place'},{name:'道具',code:'prop'},{name:'组织',code:'org'}]
const choices = computed<Row[]>(()=>{
  const defs=categories.value.filter(c=>!c.doc_link)
  const unused=basics.filter(b=>!categories.value.some(c=>c.code===b.code||c.name===b.name))
  return [...defs,...unused.map(b=>({...b,id:'example:'+b.code,example:true,fields:[]})),...categories.value.filter(c=>c.doc_link)]
})
const docs = computed(()=>props.documents.filter(doc=>doc.status!=='deleted'))
const rows = computed<Row[]>(()=>{
  const linkedDocs=new Map<string,Row>(), linkedRoles=new Map<string,Row>()
  const rest:Row[]=[]
  const group=(r:Row)=>r.category_id||choices.value.find(c=>c.name===r.category_name)?.id||'profile:'+r.category_name
  for(const r of catalog.value){
    if(r.doc_id)linkedDocs.set(r.doc_id,r)
    else if(r.project_role_id)linkedRoles.set(r.project_role_id,r)
    else rest.push({...r,group:group(r)})
  }
  const people=choices.value.find(c=>c.code==='person'||c.name==='人物')
  const roles=props.roles.filter(r=>r.status!=='deleted').map(r=>{
    const item=linkedRoles.get(r.id)
    return {...item,id:item?.id||'role:'+r.id,group:item?.category_id||people?.id||'role',
      category_name:item?.category_name||people?.name||'人物',role:r,name:r.name,summary:r.desc||r.appearance||r.costume}
  })
  const papers=docs.value.map(d=>{
    const item=linkedDocs.get(d.id)
    return {...item,id:item?.id||'document:'+d.id,group:'docs',category_name:'文档',document:d,
      name:d.title,summary:d.draft,episode_no:props.episodes.find(e=>e.id===d.episode_id)?.no}
  })
  return [...rest,...roles,...papers]
})
const tabs = computed(()=>{
  const names=new Map([['all','全部资源'],['docs','文档']])
  for(const c of choices.value)if(!c.doc_link)names.set(c.id,c.name)
  const counts=new Map<string,number>()
  for(const r of rows.value){
    if(!names.has(r.group))names.set(r.group,r.category_name)
    counts.set(r.group,(counts.get(r.group)||0)+1)
  }
  return [...names].map(([id,name])=>({id,name,count:id==='all'?rows.value.length:counts.get(id)||0}))
})
const filtered = computed(()=>rows.value.filter(r=>{
  if(tab.value!=='all'&&tab.value!==r.group)return false
  return !match.value||hits.value?.[r.id]||[r.id,r.name,r.summary,r.category_name,...(r.aliases||[])].join(' ').toLowerCase().includes(match.value)
}))
const pages = computed(()=>Math.max(1,Math.ceil(filtered.value.length/12)))
const visible = computed(()=>filtered.value.slice((page.value-1)*12,page.value*12))
const graphItems = computed(()=>rows.value.filter(r=>!r.profile_id||!compatible.value))
const category = computed(()=>choices.value.find(c=>c.id===tab.value)?.id||'')
const registered=(id:string)=>!id.includes(':')
const excerpt=(v?:string)=>v?.slice(0,150).replace(/[#*>_\n]+/g,' ').trim()
const cardSummary=(r:Row)=>r.document?excerpt(docSummary(r.document.draft||r.summary,160)):excerpt(r.summary)
const dialog = ref<HTMLDialogElement>(), panel = ref(''), draft = ref<Row>({}), catsel = ref('')
const targets = ref<Row[]>([]), query = ref(''), saving = ref(false), preview = ref<Row>()
const types:Row = {text:'文本',number:'数字',boolean:'布尔',single:'单选',multi:'多选',tags:'标签列表',image:'图片',audio:'音频',video:'视频',model:'模型',file:'通用附件',ref:'资源引用'}
const media = ['image','audio','video','model','file']
type Media = { asset_id:string; name:string; mime:string; type:string; field:string; field_name:string; purpose:string }
const lightbox=ref<HTMLDialogElement>()
const imagePreview=ref<Media>()
const playingAudio=ref('')
let audioPlayer:HTMLAudioElement|undefined
const cat = computed(()=> choices.value.find(c=>c.id===catsel.value))
const doc = computed(()=>props.documents.find(d=>d.id===focus.value?.doc_id))
const edges = computed(()=> (graphNode.value?.relations || []).slice(offset.value,offset.value+6).map((r:Row,i:number)=>{
  const n=Math.min(6,graphNode.value!.relations.length-offset.value)
  const right=i%2===0, count=Math.ceil((n-(right?0:1))/2)
  const y=180+(Math.floor(i/2)-(count-1)/2)*130
  return {...r, x:right?548:82, y, lx:right?431:199, ly:180+(y-180)*0.61}
}))
const words=(s:string)=>s.split(/[,，\n]/).map(x=>x.trim()).filter(Boolean)
const label=(s:string,n=9)=>s?.length>n?s.slice(0,n-1)+'…':s
const newCode=()=> 'f_'+crypto.randomUUID().slice(0,8)
const related = ref<string[]>([]), otherSources = ref<Row[]>([])
const peers = computed(()=>props.projects.filter(p=>related.value.includes(p.id)))
const availableSources = computed(()=>draft.value.origin?.source_project_id && draft.value.origin.source_project_id!==props.projectId ? otherSources.value : props.sources)
let seq=0, lookupSeq=0, sourceSeq=0
let ready:Promise<void>
async function loadOrigin(reset=false) {
  const ticket=++sourceSeq
  const origin=draft.value.origin
  if(reset) Object.assign(origin,{document_id:'',revision:undefined,start:undefined,end:undefined})
  otherSources.value=[]
  if(!origin.source_project_id || origin.source_project_id===props.projectId || !related.value.includes(origin.source_project_id))return
  const items=await props.call('/projects/'+origin.source_project_id+'/source-documents')
  if(ticket===sourceSeq && items)otherSources.value=items
}
let graphSeq=0, searchSeq=0
async function load(id='') {
  const ticket=++seq
  loading.value=true
  loadIssue.value=''
  try{
    const dir=await props.call(base+'?catalog=1')
    if(ticket!==seq)return
    if(!dir?.categories){loadIssue.value='项目资源未能加载。可继续查看项目文档，或刷新重试。';return}
    kb.value=dir.kb
    related.value=dir.related_project_ids||[]
    categories.value=dir.categories
    compatible.value=!Array.isArray(dir.catalog)
    if(compatible.value){
      const report=await props.call(base+'/migrate-preview')
      const index:Row[]=[]
      if(dir.categories.some((c:Row)=>c.resource_count)){
        for(let n=1;;n++){
          const r=await props.call(base+'/resources?page='+n+'&per_page=100')
          if(ticket!==seq)return
          if(!r?.items){loadIssue.value='部分资源未能加载，请刷新重试。';break}
          index.push(...r.items.map((x:Row)=>({...x,relation_count:x.relations?.length,
            category_name:x.category_name||categories.value.find(c=>c.id===x.category_id)?.name})))
          if(index.length>=r.total||!r.items.length)break
        }
      }
      if(ticket!==seq)return
      catalog.value=[...index,...(report?.profiles||[]).map((r:Row)=>({...r,id:'profile:'+r.profile_id,category_name:r.type,relation_count:r.relations,materials:r.media}))]
    }else catalog.value=dir.catalog
    if(!tabs.value.some(t=>t.id===tab.value))tab.value='all'
    if(match.value)await runSearch(false)
    page.value=Math.min(page.value,pages.value)
    if(id)await select(id)
    else {focus.value=undefined;snapshot.value=undefined}
  }finally{loading.value=false}
}
function switchTab(key:string){
  stopAudio()
  if(!loading.value)seq++
  searchSeq++
  tab.value=key
  page.value=1
  match.value=keyword.value=''
  hits.value=null
  focus.value=undefined
  episode.value=''
  point.value='end'
}
async function runSearch(reset=true){
  const ticket=++searchSeq
  const term=keyword.value.trim()
  if(reset)page.value=1
  match.value=term.toLowerCase()
  hits.value=null
  if(!term||!categories.value.length)return
  const index:Record<string,string[]>={}
  for(let n=1;;n++){
    const data=await props.call(base+'/search','POST',{keyword:term,page:n,per_page:100})
    if(ticket!==searchSeq||!data?.items)return
    for(const item of data.items)index[item.id]=item.hits||[]
    if(!data.items.length||n*100>=data.total)break
  }
  hits.value=index
}
async function readItem(id:string) {
  const item=rows.value.find(r=>r.id===id)
  if(id.startsWith('profile:')&&!compatible.value)return props.call(base+'/profiles/'+id.slice(8))
  if(!registered(id)){
    if(!item)return
    return {...item,category:{name:item.category_name},fields:[],missing:[],nodes:[],relations:[],values:{}}
  }
  const data=await props.call(base+'/resources/'+id)
  if(data&&item?.role)data.role=item.role
  if(data&&item?.document)data.name=item.document.title
  if(data&&item?.role)data.name=item.role.name
  return data
}
async function openItem(r:Row){
  if(r.document){emit('document',r.document);return}
  if(r.role){emit('role',r.role);return}
  await select(r.id)
}
async function select(id:string,at=episode.value,when=point.value) {
  stopAudio()
  const ticket=++seq
  const row=await readItem(id)
  if(!row||ticket!==seq)return
  focus.value=row
  snapshot.value=row
  episode.value=at
  point.value=when
  if(at&&!row.profile_id)await time()
}
async function showGraph(id?:string,remember=false){
  const key=id||focus.value?.id||graphItems.value.find(r=>r.group===tab.value)?.id||graphItems.value[0]?.id
  if(!key)return
  const ticket=++graphSeq
  const row=await readItem(key)
  if(ticket!==graphSeq||!row)return
  if(!graph.value?.open)trail.value=[]
  if(remember&&graphNode.value&&graphNode.value.id!==row.id)trail.value.push(graphNode.value.id)
  graphNode.value=row
  offset.value=0
  if(!graph.value?.open)graph.value?.showModal()
}
function follow(r:Row){
  if(r.other_project_id){graph.value?.close();emit('jump',r);return}
  void showGraph(r.other_id,true)
}
async function graphDetail(){
  const current=graphNode.value
  if(!current)return
  graph.value?.close()
  const item=rows.value.find(r=>r.id===current.id)
  if(item&&!registered(item.id)&&(item.document||item.role)){await openItem(item);return}
  tab.value=item?.document?'all':item?.group||'all'
  await select(current.id)
}
async function refreshLink(id=graphNode.value?.id){
  await load(focus.value?.id)
  if(id&&graph.value?.open)await showGraph(id)
}
async function time() {
  if(!focus.value) return
  const ticket=++seq
  snapshot.value=undefined
  const data=episode.value?await props.call(base+'/resources/'+focus.value.id+'/state?episode_id='+encodeURIComponent(episode.value)+'&point='+point.value):focus.value
  if(ticket===seq && data) snapshot.value=data
}
function showValue(f:Row,entry:Row) {
  if(entry?.state!=='filled') return entry?.state==='unspecified'?'暂无':'未填写'
  const v=entry.value
  if(f.type==='boolean') return v?'是':'否'
  if(typeof v==='object'&&!Array.isArray(v)) return [v.name||v.resource_id||v.asset_id,v.purpose].filter(Boolean).join(' · ')
  return (Array.isArray(v)?v:[v]).map(x=>f.options?.find((o:Row)=>o.code===x)?.label||x).join('、')
}
function mediaUrl(m:Media,thumbnail=false) {
  return '/api/drama/assets/'+m.asset_id+(thumbnail?'/preview':'/file')
}
const cardMedia=(row:Row):Media[]=>Array.isArray(row?.media)?row.media:[]
const cardImages=(row:Row)=>cardMedia(row).filter(m=>m.type==='image')
const cardAudios=(row:Row)=>cardMedia(row).filter(m=>m.type==='audio')
const mediaTitle=(m:Media)=>m.name||m.field_name||m.purpose||'素材'
const mediaKey=(m:Media)=>m.asset_id+':'+m.field
function mediaCounts(items:Media[]) {
  const groups:[string,string][]=[['image','张图'],['audio','段音频'],['video','个视频'],['model','个模型'],['file','个文件']]
  return groups.map(([type,unit])=>{
    const count=items.filter(m=>m.type===type).length
    return count?count+' '+unit:''
  }).filter(Boolean).join(' · ')
}
function mediaFromValues(values:Row,fields:Row[]):Media[] {
  const assets=new Map((props.assets||[]).map((a:Row)=>[a.id,a]))
  const result:Media[]=[]
  for(const f of fields||[]){
    if(!media.includes(f.type))continue
    const entry=values?.[f.code], value=entry?.value
    if(entry?.state!=='filled'||!value?.asset_id)continue
    const asset=assets.get(value.asset_id), mime=asset?.mime||''
    const type=mime.startsWith('image/')?'image':mime.startsWith('audio/')?'audio':mime.startsWith('video/')?'video':f.type
    result.push({asset_id:value.asset_id,name:asset?.name||value.name||f.name,mime,type,
      field:f.code,field_name:f.name,purpose:value.purpose||''})
  }
  return result
}
const detailMedia=computed(()=>{
  const row=focus.value
  if(!row||row.profile_id)return []
  return mediaFromValues((snapshot.value||row).values||{},row.fields||[])
})
const detailImages=computed(()=>detailMedia.value.filter(m=>m.type==='image'))
const detailAudios=computed(()=>detailMedia.value.filter(m=>m.type==='audio'))
const detailOthers=computed(()=>detailMedia.value.filter(m=>m.type!=='image'&&m.type!=='audio'))
const detailFields=computed(()=>(focus.value?.fields||[]).filter((f:Row)=>!media.includes(f.type)||!detailMedia.value.some(m=>m.field===f.code)))
function openImage(m:Media){
  imagePreview.value=m
  if(!lightbox.value?.open)lightbox.value?.showModal()
}
function closeImage(){
  lightbox.value?.close()
  imagePreview.value=undefined
}
function stopAudio(){
  audioPlayer?.pause()
  playingAudio.value=''
}
function toggleAudio(m:Media){
  const key=mediaKey(m)
  if(playingAudio.value===key){stopAudio();return}
  if(!audioPlayer){
    audioPlayer=new Audio()
    audioPlayer.addEventListener('ended',()=>{playingAudio.value=''})
  }
  if(audioPlayer.dataset.key!==key){
    audioPlayer.src=mediaUrl(m)
    audioPlayer.dataset.key=key
  }
  void audioPlayer.play().then(()=>{playingAudio.value=key}).catch(()=>{playingAudio.value=''})
}
function openFile(m:Media){ window.open(mediaUrl(m),'_blank','noopener') }
function footerNote(r:Row){
  if(r.document)return '第 '+(r.document.revision||1)+' 版'
  if(cardMedia(r).length)return ''
  return (r.materials??r.role?.ref_assets?.length??0)+' 个素材'
}
onBeforeUnmount(stopAudio)
async function lookup() {
  if(panel.value==='直接关系'){
    targets.value=rows.value.filter(r=>r.id!==graphNode.value?.id&&!r.profile_id&&(!compatible.value||registered(r.id)))
    return
  }
  const pid=draft.value.other_project_id||props.projectId
  const token=++lookupSeq
  const all:Row[]=[]
  for(let page=1;;page++){
    const r=await props.call('/projects/'+pid+'/kb/search','POST',{keyword:query.value,page,per_page:100})
    if(token!==lookupSeq||!r) return
    all.push(...r.items)
    if(all.length>=r.total||!r.items.length) break
  }
  const current=panel.value==='中英文对应'?graphNode.value:focus.value
  targets.value=all.filter(x=>x.id!==current?.id)
}
function show(title:string,d:Row={}) {
  panel.value=title
  draft.value=d
  preview.value=undefined
  query.value=''
  targets.value=[]
  lookupSeq++
  if(!dialog.value?.open) dialog.value?.showModal()
}
function schema(id='') {
  catsel.value=id||categories.value.find(c=>c.id===tab.value)?.id||categories.value[0]?.id||''
  show('分类管理')
}
function editField(f?:Row) {
  show('字段',{type:'text',allow_unspecified:true,...f,optionsText:f?.options.map((x:Row)=>x.label).join('，')||''})
}
function editResource(row?:Row, state=false) {
  catsel.value=row?.category_id||category.value||choices.value[0]?.id
  const data:Row={resource_id:row?.id,version:row?.version,name:row?.name,summary:row?.summary,
    aliases:(row?.aliases||[]).join('，'),doc_id:row?.doc_id,episode_id:episode.value==='initial'?'':episode.value,
    origin:{mode:'未处理',...row?.origin},values:{},states:{}}
  show(state?'记录状态':'资源',data)
  if(!state)void loadOrigin()
  initValues(row,state)
}
function initValues(row?:Row,state=false) {
  const d=draft.value
  d.states={};d.values={};d.dirty={}
  if(!row) d.doc_id=''
  for(const f of cat.value?.fields||[]){
    const entry=(state?snapshot.value:row)?.values?.[f.code]
    d.states[f.code]=state?'inherit':entry?.state||'empty'
    const v=entry?.value
    d.values[f.code]=f.type==='tags'?(v||[]).join('，'):media.includes(f.type)||f.type==='ref'?{...v}:v??(f.type==='multi'?[]:f.type==='boolean'?false:'')
  }
  if(cat.value?.fields.some((f:Row)=>f.type==='ref')) void lookup()
}
function relation(r?:Row) {
  show('直接关系',{relation_id:r?.id,version:r?.version,other_id:r?.other_id,label:r?.label,description:r?.description,from_version:r?.from_version,to_version:r?.to_version,section:r?.section,direction:r?.direction||'out'})
  void lookup()
}
async function remove(kind:string,item:Row) {
  const data={kind,id:item.id,version:item.version}
  const p=await props.call(base+'/delete-preview','POST',data)
  if(!p||!window.confirm('移除「'+(item.name||item.label)+'」？涉及 '+p.resources+' 条资源、'+p.states+' 个状态、'+p.relations+' 条直接关系。历史记录保留。'+(p.production_refs?.length?'制作引用 '+p.production_refs.map((x:Row)=>x.title).join('、'):'')+(p.references?.length?'请先解除引用 '+p.references.map((x:Row)=>x.name).join('、'):''))) return
  if(await props.call(base+'/delete','POST',data)){
    if(kind==='relation')await refreshLink()
    else await load()
    if(kind==='field'||kind==='category') schema(kind==='field'?catsel.value:'')
    emit('changed')
  }
}
async function migrate() {
  const data=await props.call(base+'/migrate-preview')
  if(data) show('导入已有资料',data)
}
async function pair(r?:Row){
  if(!r){show('中英文对应',{other_project_id:'',other_id:''});return}
  if(window.confirm('解除与 '+r.other_name+' 的对应？') && await props.call(base+'/pair','POST',{
    resource_id:graphNode.value!.id,version:graphNode.value!.version,other_project_id:r.other_project_id,other_id:r.other_id,unlink:true})) await refreshLink()
}
async function save(){
  if(saving.value)return
  const d=draft.value,p=panel.value
  let path='',body:Row={},method='POST',id=focus.value?.id
  if(p==='分类'){
    path='/categories'
    if(d.id){path+='/'+d.id;method='PUT'}
    body={name:d.name,version:d.version,code:d.code||newCode(),media:d.media,doc_link:d.doc_link}
  }else if(p==='字段'){
    path=d.id?'/fields/'+d.id:'/categories/'+catsel.value+'/fields'
    if(d.id)method='PUT'
    body={name:d.name,type:d.type,code:d.code||newCode(),required:!!d.required,allow_unspecified:d.allow_unspecified,version:d.version,
      options:words(d.optionsText).map(label=>({label,code:d.options?.find((o:Row)=>o.label===label)?.code||newCode()}))}
  }else if(p==='资源'||p==='记录状态'){
    const values:Row={}
    for(const [k,v] of Object.entries(d.states)){
      if(v==='inherit'||(p==='资源'&&d.resource_id&&!d.dirty[k]))continue
      const f=cat.value!.fields.find((f:Row)=>f.code===k)
      values[k]=v==='unspecified'?{unspecified:true}:v==='empty'?null:f.type==='tags'?words(d.values[k]):d.values[k]
    }
    if(p==='记录状态'){
      body={values,episode_id:d.episode_id||null,version:d.version}
      path='/resources/'+id
      const no=props.episodes.find(e=>e.id===d.episode_id)?.no||0
      const rewrite=!no||focus.value!.nodes.some((n:Row)=>n.episode_no>=no)
      if(rewrite&&!preview.value){
        preview.value=await props.call(base+path+'/rewrite-preview','POST',body)
        return
      }
      path+=rewrite?'/rewrite-apply':'/states'
    }else{
      path='/resources'
      if(d.resource_id){method='PUT';path+='/'+d.resource_id}
      body={name:d.name,summary:d.summary,aliases:words(d.aliases),category_id:catsel.value,version:d.version,values}
      if(d.doc_id && (!d.resource_id||d.doc_id!==focus.value?.doc_id))body.doc_id=d.doc_id
      if(!compatible.value&&(!d.resource_id||JSON.stringify(d.origin)!==JSON.stringify({mode:'未处理',...focus.value?.origin})))body.origin=d.origin
    }
  }else if(p==='直接关系'){
    path='/relations'
    const center=graphNode.value!.id
    body={...d,from_id:d.direction==='in'?d.other_id:center,to_id:d.direction==='in'?center:d.other_id}
  }else if(p==='中英文对应'){path='/pair';body={...d,resource_id:graphNode.value!.id,version:graphNode.value!.version}}
  else if(p==='导入已有资料'){path='/migrate'}
  else {path='/configure';body=d}
  saving.value=true
  try{
    if(!compatible.value && p==='字段' && d.id){
      const old=cat.value?.fields.find((f:Row)=>f.id===d.id)
      if(old && (old.type!==body.type||old.allow_unspecified!==body.allow_unspecified||JSON.stringify(old.options)!==JSON.stringify(body.options))){
        const check=await props.call(base+path,method,{...body,preview_only:true})
        if(!check||!check.preview||!window.confirm('字段调整涉及 '+check.resources+' 条资源、'+check.states+' 个历史状态。确认转换？'))return
        body.conversion=check.conversion
      }
    }
    if(p==='资源' && cat.value?.example){
      const created=await props.call(base+'/categories','POST',{name:cat.value.name,code:cat.value.code,media:true})
      if(!created)return
      categories.value.push({...created,fields:[],resource_count:0})
      catsel.value=body.category_id=created.id
    }
    const saved=await props.call(base+path,method,body)
    if(!saved)return
    if(p==='直接关系'||p==='中英文对应'){
      const center=p==='直接关系'?(d.direction==='in'?saved.to_id:saved.from_id):graphNode.value?.id
      dialog.value?.close()
      await refreshLink(center)
      return
    }
    if(p==='资源'){id=saved.id;switchTab(saved.doc_id?'all':saved.category_id)}
    if(p==='记录状态'){episode.value=d.episode_id||'initial';point.value='end'}
    if(p==='导入已有资料'){
      id=focus.value?.profile_id?saved.ids[focus.value.profile_id]:undefined
      switchTab('all')
      graph.value?.close()
    }
    await load(id)
    emit('changed')
    if(p==='分类'||p==='字段') schema(p==='分类'?saved.id:catsel.value)
    else dialog.value?.close()
  }finally{saving.value=false}
}
onMounted(()=>{ready=load()})
async function locate(id:string, at='') {
  await ready
  switchTab(rows.value.find(r=>r.id===id)?.group||'all')
  if(tab.value==='docs')tab.value='all'
  await select(id,at,'end')
}
defineExpose({locate})
</script>
<template>
<section id="project-knowledge" class="kb">
  <header class="resource-header">
    <div><h2>项目资源</h2><small>{{rows.length}} 条 · {{docs.length}} 份文档 · {{rows.length-docs.length}} 条其他资源</small></div>
    <div class="tools">
      <button class="quiet" :disabled="loading||!graphItems.length" @click="showGraph()">关系图</button>
      <button v-if="!compatible" class="quiet" @click="show('知识库设置',{...kb})">知识库设置</button>
      <button v-if="!compatible" class="quiet" @click="migrate">导入已有资料</button>
      <button class="quiet" @click="schema()">分类管理</button>
      <button class="primary" @click="editResource()">新建资源</button>
    </div>
  </header>
  <nav class="resource-tabs" aria-label="资源分类">
    <button v-for="t in tabs" :key="t.id" :aria-pressed="tab===t.id" @click="switchTab(t.id)">{{t.name}} <small>{{t.count}}</small></button>
  </nav>
  <p v-if="compatible||loadIssue" class="notice">{{loadIssue||'当前后台仍是旧版。已有文档、角色和资源可查看。手动重启后台后可导入档案、设置知识库和登记文档关系。'}} <button class="quiet" @click="load()">刷新</button></p>
  <div class="resource-body" :key="tab+'/'+(focus?.id||'')">
    <slot v-if="tab==='docs'" name="documents" :showGraph="(id:string)=>showGraph(rows.find(r=>r.document?.id===id)?.id)" />
    <template v-else-if="!focus">
      <form class="tools search" @submit.prevent="runSearch()">
        <input v-model="keyword" type="search" placeholder="搜索名称、别名、正文、字段、关联对象或素材" aria-label="搜索资源" @search="runSearch()">
        <button class="quiet">搜索</button>
        <button type="button" class="quiet" @click="load()">刷新</button>
        <span class="spacer"></span>
        <small>共 {{filtered.length}} 条 · {{page}} / {{pages}}</small>
        <button type="button" class="quiet" :disabled="page<=1" @click="page--">上一页</button>
        <button type="button" class="quiet" :disabled="page>=pages" @click="page++">下一页</button>
      </form>
      <div v-if="visible.length" class="resource-cards">
        <section v-for="r in visible" :key="r.id" class="resource-card" :class="{'has-media':cardMedia(r).length}">
          <button class="card-body" @click="openItem(r)">
            <small>{{r.category_name}}<template v-if="r.document"> · {{r.episode_no?'第 '+r.episode_no+' 集':'项目全局'}}</template><template v-if="r.role"> · 项目角色</template><template v-if="r.profile_id"> · 资产档案</template></small>
            <b>{{r.name}}</b><span>{{cardSummary(r)||'暂无简述'}}</span>
            <small v-if="hits?.[r.id]">{{hits[r.id].join('、')}}</small>
          </button>
          <div v-if="cardMedia(r).length" class="card-media">
            <div v-if="cardImages(r).length" class="card-images">
              <button v-for="m in cardImages(r).slice(0,4)" :key="mediaKey(m)" class="card-thumb"
                      :title="mediaTitle(m)" :aria-label="'预览 '+mediaTitle(m)" @click="openImage(m)">
                <img :src="mediaUrl(m,true)" :alt="mediaTitle(m)" loading="lazy">
              </button>
              <button v-if="cardImages(r).length>4" class="card-thumb card-more" @click="openItem(r)">+{{cardImages(r).length-4}}</button>
            </div>
            <div v-if="cardAudios(r).length" class="card-audio">
              <button v-for="m in cardAudios(r).slice(0,2)" :key="mediaKey(m)" class="audio-chip"
                      :class="{playing:playingAudio===mediaKey(m)}" :title="mediaTitle(m)"
                      :aria-label="(playingAudio===mediaKey(m)?'暂停 ':'播放 ')+mediaTitle(m)" @click="toggleAudio(m)">
                <span aria-hidden="true">{{playingAudio===mediaKey(m)?'❚❚':'▶'}}</span><span>{{mediaTitle(m)}}</span>
              </button>
              <button v-if="cardAudios(r).length>2" class="audio-chip audio-more" @click="openItem(r)">+{{cardAudios(r).length-2}}</button>
            </div>
            <small class="media-count">{{mediaCounts(cardMedia(r))}}</small>
          </div>
          <div class="tools">
            <small v-if="footerNote(r)">{{footerNote(r)}}</small>
            <span v-else class="spacer"></span>
            <button v-if="(r.document||r.role)&&registered(r.id)" class="jump" @click="select(r.id)">查看资源</button>
            <button v-if="!r.profile_id||!compatible" class="jump" @click="showGraph(r.id)">关系图{{r.relation_count?' · '+r.relation_count:''}}</button>
          </div>
        </section>
      </div>
      <div v-else class="empty">{{loading?'正在读取项目资源…':match?'没有匹配的资源':'这个分类还没有资源'}}
        <button v-if="match" class="quiet" @click="keyword='';runSearch()">查看全部</button>
        <button v-else-if="!loading" class="quiet" @click="editResource()">新建资源</button>
      </div>
    </template>
    <article v-else class="resource-detail">
      <header>
        <div><button class="jump" @click="focus=undefined;page=Math.min(page,pages)">← 返回</button> <small>{{focus.category.name}} · {{focus.aliases?.join(' / ')}}</small><h2>{{focus.name}}</h2></div>
        <div class="tools">
          <button v-if="!focus.profile_id||!compatible" class="quiet" @click="showGraph(focus.id)">关系图 · {{focus.relations.length}}</button>
          <button v-if="focus.role" class="quiet" @click="emit('role',focus.role)">查看角色</button>
          <template v-if="!focus.profile_id"><button class="quiet" @click="editResource(focus)">编辑</button><button class="quiet" @click="remove('resource',focus)">移除</button></template>
          <button v-else-if="!compatible" class="quiet" @click="migrate">导入已有资料</button>
        </div>
      </header>
      <template v-if="focus.profile_id">
        <p>{{focus.description||focus.summary}}</p>
        <p v-if="compatible">已有 {{focus.states}} 个状态，{{focus.materials}} 个素材。重启后台后可查看完整档案。</p>
        <div v-else v-for="n in focus.states" :key="n.id" class="field">
          <b>{{n.episode_no?'第 '+n.episode_no+' 集末':'初始状态'}}</b>
          <p>{{n.description}}</p>
          <span v-for="a in [...(n.images||[]),...(n.audio||[])]" :key="a.asset_id">{{a.name||a.purpose}} </span>
        </div>
      </template>
      <template v-else>
      <p>{{focus.summary}}</p>
      <button v-if="doc" class="quiet" @click="emit('document',doc)">查看文档 · {{doc.title}}（登记版本 {{focus.doc_revision}}）</button>
      <small v-else-if="focus.doc_id">关联文档当前不可用</small>
      <div v-if="focus.origin"><small>{{focus.origin.mode}} {{projects.find(p=>p.id===focus?.origin.source_project_id)?.name}} {{focus.origin.document_id ? (sources.find(s=>s.id===focus?.origin.document_id)?.title||focus.origin.document_id)+' 第 '+focus.origin.revision+' 版 · '+focus.origin.start+'–'+focus.origin.end+' 行':''}}</small> {{focus.origin.content}}</div>
      <div class="tools timeline">
        <select v-model="episode" aria-label="剧情时间" @change="time"><option value="">最新状态</option><option value="initial">初始状态</option><option v-for="e in episodes" :key="e.id" :value="e.id">第 {{e.no}} 集{{focus.nodes?.some((n:Row)=>n.episode_id===e.id)?' · 有记录':''}}</option></select>
        <select v-if="episode && episode!=='initial'" v-model="point"  aria-label="开场或集末" @change="time"><option value="start">开场</option><option value="end">集末</option></select>
        <button class="quiet" :disabled="!snapshot" @click="editResource(focus,true)">记录状态</button>
      </div>
      <div v-if="detailMedia.length" class="detail-media">
        <b class="media-title">关联素材</b>
        <div v-if="detailImages.length" class="media-group">
          <b>图片 {{detailImages.length}} 张</b>
          <div class="media-grid">
            <figure v-for="m in detailImages" :key="mediaKey(m)" @click="openImage(m)">
              <img :src="mediaUrl(m,true)" :alt="mediaTitle(m)" loading="lazy">
              <figcaption>{{m.field_name}}<template v-if="m.purpose"> · {{m.purpose}}</template></figcaption>
            </figure>
          </div>
        </div>
        <div v-if="detailAudios.length" class="media-group">
          <b>音频 {{detailAudios.length}} 段</b>
          <div v-for="m in detailAudios" :key="mediaKey(m)" class="media-audio">
            <span>{{mediaTitle(m)}} <small>{{m.field_name}}<template v-if="m.purpose"> · {{m.purpose}}</template></small></span>
            <audio :src="mediaUrl(m)" controls preload="none"></audio>
          </div>
        </div>
        <div v-if="detailOthers.length" class="media-group">
          <b>其他文件 {{detailOthers.length}} 个</b>
          <div v-for="m in detailOthers" :key="mediaKey(m)" class="media-other">
            <button class="jump" @click="openFile(m)">{{mediaTitle(m)}}</button>
            <small>{{m.field_name}}<template v-if="m.purpose"> · {{m.purpose}}</template></small>
          </div>
        </div>
      </div>
      <dl v-if="snapshot">
        <template v-for="f in detailFields" :key="f.id"><dt>{{f.name}} <em v-if="snapshot.missing.includes(f.code)">缺失</em><small v-if="snapshot.changes?.includes(f.code)">变更</small></dt>
          <dd><button v-if="snapshot.values[f.code]?.value?.asset_id" class="quiet" @click="emit('asset',snapshot.values[f.code].value.asset_id,snapshot.state_id,f.code)">{{showValue(f,snapshot.values[f.code])}}</button>
            <button v-else-if="snapshot.values[f.code]?.value?.resource_id" class="quiet" @click="select(snapshot.values[f.code].value.resource_id)">{{showValue(f,snapshot.values[f.code])}}</button>
            <span v-else>{{showValue(f,snapshot.values[f.code])}}</span></dd></template>
      </dl>
      <p v-else>{{error||'正在读取状态…'}}</p>
      </template>
    </article>
  </div>
  <dialog ref="graph" class="graph-dialog" @close="graphSeq++;graphNode=undefined">
    <header><h2>关系图</h2><button class="quiet" @click="graph?.close()">关闭</button></header>
    <template v-if="graphNode">
      <div class="tools">
        <button v-if="trail.length" class="quiet" @click="showGraph(trail.pop())">← 返回</button>
        <select aria-label="定位资源" :value="graphNode.id" @change="showGraph(($event.target as HTMLSelectElement).value,true)">
          <option v-for="r in graphItems" :key="r.id" :value="r.id">{{r.name}} · {{r.category_name}}</option>
        </select>
        <button class="quiet" @click="graphDetail()">查看资源</button>
        <span class="spacer"></span>
        <template v-if="!graphNode.profile_id&&(!compatible||registered(graphNode.id))">
          <button v-if="registered(graphNode.id)&&!compatible" class="quiet" @click="pair()">中英文对应</button>
          <button class="primary" @click="relation()">登记关系</button>
        </template>
      </div>
      <p v-if="compatible&&!registered(graphNode.id)">手动重启后台后可查看及登记这份资料的关系。</p>
      <div v-else class="map">
        <svg viewBox="0 0 630 360" role="group" :aria-label="graphNode.name+'的直接关系'">
          <defs><marker id="kb-arrow" orient="auto-start-reverse" markerWidth="7" markerHeight="7" refX="6" refY="3"><path d="M0 0 L6 3 L0 6Z" fill="#43877c"/></marker></defs>
          <g v-for="r in edges" :key="r.id">
            <path :d="'M'+(r.x>315?377:253)+' 180 L'+(r.x>315?r.x-74:r.x+74)+' '+r.y" stroke="#43877c" stroke-width="1.6" fill="none"
              :marker-start="r.direction!=='out'?'url(#kb-arrow)':undefined" :marker-end="r.direction!=='in'?'url(#kb-arrow)':undefined"/>
            <text :x="r.lx" :y="r.ly-8" class="edge">{{label(r.label,7)}}<title>{{r.label}} {{r.description}}</title></text>
            <g class="node" :transform="'translate('+r.x+','+r.y+')'" role="button" tabindex="0" @click="follow(r)" @keydown.enter.prevent="follow(r)">
              <rect x="-72" y="-25" width="144" height="50" rx="12"/><text y="5">{{label(r.other_name,10)}}</text><title>{{r.other_name}} · {{r.description}}</title>
            </g>
          </g>
          <rect x="253" y="145" width="124" height="70" rx="14" fill="#13685e"/>
          <text x="315" y="173" fill="white">{{label(graphNode.name,8)}}</text>
          <text x="315" y="196" fill="#ccf1e6" font-size="12">{{label(graphNode.category.name,9)}}</text>
          <text v-if="!edges.length" x="315" y="252" fill="#647d7b">还没有直接关系</text>
        </svg>
        <div class="tools"><small>直接关系 {{graphNode.relations.length}} 条 · 点击资源查看它的关系</small>
          <button v-if="offset" class="quiet" @click="offset-=6">上一组</button>
          <button v-if="offset+6<graphNode.relations.length" class="quiet" @click="offset+=6">下一组</button>
        </div>
      </div>
      <div v-for="r in graphNode.relations" :key="r.id" class="link">
        <button class="jump" @click="follow(r)">{{r.direction==='out'?'→':r.direction==='in'?'←':'↔'}} {{r.label}} · {{r.other_name}}</button>
        <button v-if="!graphNode.profile_id&&!r.other_project_id" class="quiet" @click="relation(r)">编辑</button>
        <button v-if="!graphNode.profile_id" class="quiet" @click="r.other_project_id?pair(r):remove('relation',r)">解除</button>
        <small>{{r.description}} {{r.from_version}} {{r.to_version}} {{r.section}}</small>
      </div>
    </template>
    <p v-if="error" role="alert">{{error}}</p>
  </dialog>
  <dialog ref="dialog">
    <header><h2>{{panel}}</h2><button class="quiet" @click="dialog?.close()">关闭</button></header>
    <div v-if="panel==='分类管理'">
      <div class="tools"><select v-model="catsel"><option v-for="c in categories" :key="c.id" :value="c.id">{{c.name}} ({{c.resource_count}})</option></select>
        <button @click="show('分类',{media:true})">新增分类</button>
        <template v-if="cat"><button class="quiet" @click="show('分类',{...cat})">编辑分类</button><button class="quiet" @click="remove('category',cat)">移除分类</button></template>
      </div>
      <template v-if="cat">
        <div v-for="f in cat.fields" :key="f.id" class="link"><b>{{f.name}}</b>{{types[f.type]}} · {{f.required?'必填':'选填'}}
          <button class="quiet" @click="editField(f)">编辑</button><button class="quiet" @click="remove('field',f)">移除</button></div>
        <button @click="editField()">新增字段</button>
      </template>
    </div>
    <form v-else @submit.prevent="save" @input="preview=undefined">
      <label v-if="['分类','字段','资源','知识库设置'].includes(panel)">名称<input v-model.trim="draft.name" required></label>
      <template v-if="panel==='知识库设置'">
        <label>作品<input v-model.trim="draft.work" placeholder="中英文项目填写相同作品名"></label>
        <label>语言<select v-model="draft.language"><option value="">未设置</option><option>中文</option><option>英文</option></select></label>
        <label><input type="checkbox" v-model="draft.examples"> 补充示例分类</label>
      </template>
      <template v-if="panel==='分类'">
        <label><input type="checkbox" v-model="draft.media"> 可配置素材字段</label>
        <label><input type="checkbox" v-model="draft.doc_link"> 关联项目文档</label>
      </template>
      <template v-if="panel==='字段'">
        <label>类型<select v-model="draft.type" :disabled="compatible&&!!draft.id"><option v-for="(name,k) in types" :key="k" :value="k" :disabled="media.includes(String(k))&&!cat?.media">{{name}}</option></select></label>
        <label v-if="['single','multi'].includes(draft.type)">选项<input v-model="draft.optionsText" required placeholder="多个选项以逗号分隔"></label>
        <label><input type="checkbox" v-model="draft.required"> 必填</label>
        <label><input type="checkbox" v-model="draft.allow_unspecified"> 允许明确填写暂无</label>
      </template>
      <template v-if="panel==='资源'">
        <label>分类<select v-model="catsel" :disabled="!!draft.resource_id" @change="initValues()"><option v-for="c in choices" :key="c.id" :value="c.id">{{c.name}}</option></select></label>
        <small v-if="cat?.example">保存时将创建「{{cat.name}}」分类。</small>
        <label>别名<input v-model="draft.aliases" placeholder="多个别名以逗号分隔"></label>
        <label>简述<textarea v-model="draft.summary"></textarea></label>
        <label v-if="cat?.doc_link">项目文档<select required v-model="draft.doc_id"><option v-for="d in documents" :key="d.id" :value="d.id">{{d.title}}</option></select></label>
        <label v-if="!compatible">来源<select v-model="draft.origin.mode"><option v-for="x in ['未处理','采用','改编','独立新增']" :key="x">{{x}}</option></select></label>
        <template v-if="!compatible&&['采用','改编'].includes(draft.origin.mode)">
          <label v-if="peers.length">来源项目<select :value="draft.origin.source_project_id||projectId" @change="draft.origin.source_project_id=($event.target as HTMLSelectElement).value;loadOrigin(true)"><option :value="projectId">当前项目</option><option v-for="p in peers" :key="p.id" :value="p.id">{{p.name}}</option></select></label>
          <label>原文<select required v-model="draft.origin.document_id" @change="draft.origin.revision=availableSources.find(s=>s.id===draft.origin.document_id)?.revision||1"><option v-for="s in availableSources" :key="s.id" :value="s.id">{{s.title}} · 第 {{s.revision||1}} 版</option></select></label>
          <div class="tools">起止行<input type="number" v-model.number="draft.origin.start" min="1" required>至<input type="number" v-model.number="draft.origin.end" min="1" required></div>
          <label v-if="draft.origin.mode==='改编'">实际采用内容<textarea v-model="draft.origin.content" required></textarea></label>
        </template>
      </template>
      <label v-if="panel==='记录状态'">生效时间<select v-model="draft.episode_id"><option value="">初始状态</option><option v-for="e in episodes" :key="e.id" :value="e.id">第 {{e.no}} 集末</option></select></label>
      <template v-if="panel==='记录状态'||panel==='资源'">
        <div v-for="f in cat?.fields" :key="f.id" class="field" @input="draft.dirty[f.code]=true" @change="draft.dirty[f.code]=true">
          <label>{{f.name}} {{f.required?'（必填）':''}}
          <select v-model="draft.states[f.code]">
            <option v-if="panel==='记录状态'" value="inherit">不改动</option><option value="empty">未填写</option>
            <option v-if="f.allow_unspecified" value="unspecified">暂无</option><option value="filled">填写</option>
          </select></label>
          <template v-if="draft.states[f.code]==='filled'">
            <template v-if="media.includes(f.type)">
              <select required v-model="draft.values[f.code].asset_id"><option v-for="a in assets" :key="a.id" :value="a.id">{{a.name}} · {{a.type}}</option></select>
              <input required v-model="draft.values[f.code].purpose" placeholder="素材用途">
            </template>
            <select v-else-if="f.type==='ref'" required v-model="draft.values[f.code].resource_id"><option v-for="r in targets" :key="r.id" :value="r.id">{{r.name}} · {{r.category_name}}</option></select>
            <select v-else-if="['single','multi'].includes(f.type)" :multiple="f.type==='multi'" v-model="draft.values[f.code]" required><option v-for="o in f.options" :key="o.code" :value="o.code">{{o.label}}</option></select>
            <select v-else-if="f.type==='boolean'" v-model="draft.values[f.code]"><option :value="true">是</option><option :value="false">否</option></select>
            <input v-else-if="f.type==='number'" type="number" step="any" required v-model.number="draft.values[f.code]">
            <textarea v-else required v-model="draft.values[f.code]" :placeholder="f.type==='tags'?'标签以逗号分隔':''"></textarea>
          </template>
        </div>
      </template>
      <template v-if="panel==='中英文对应'||panel==='直接关系'">
        <p v-if="panel==='中英文对应'&&!peers.length">请先在知识库设置中为两个项目填写相同作品名，分别选择中文和英文。</p>
        <label v-if="panel==='中英文对应'">另一语言项目<select v-model="draft.other_project_id" required @change="draft.other_id='';lookup()"><option v-for="p in peers" :key="p.id" :value="p.id">{{p.name}}</option></select></label>
        <label>关联资源<select v-model="draft.other_id" required><option v-for="r in targets" :key="r.id" :value="r.id">{{r.name}} · {{r.category_name}}</option></select></label>
        <template v-if="panel==='直接关系'">
          <label>方向<select v-model="draft.direction"><option value="out">从当前资源指向对方</option><option value="in">从对方指向当前资源</option></select></label>
          <label v-if="!compatible">起点版本<input v-model="draft.from_version"></label>
          <label v-if="!compatible">终点版本<input v-model="draft.to_version"></label>
          <label v-if="!compatible">章节<input v-model="draft.section"></label>
          <label>关系名称<input v-model.trim="draft.label" required></label><label>说明<textarea v-model.trim="draft.description" required></textarea></label>
        </template>
      </template>
      <p v-if="panel==='导入已有资料'">项目内有 {{draft.totals.profiles}} 条资产档案、{{draft.totals.documents}} 份项目及分集文档。只导入尚未登记的资料，保留原始档案和素材文件。</p>
      <div v-if="preview"><b>影响范围</b><div v-for="n in preview.affected_states" :key="n.episode_id">{{n.episode_no?'第 '+n.episode_no+' 集末':'初始'}} · {{n.fields.map((c:string)=>cat?.fields.find((f:Row)=>f.code===c)?.name).join('、')||'无字段变化'}}</div>
        <p>制作引用 {{preview.production_refs.length}} 条 {{preview.production_refs.map((x:Row)=>x.title).join('、')}}</p>
      </div>
      <footer><button :disabled="saving">{{preview?'确认改写':panel==='记录状态'?'检查并保存':panel==='导入已有资料'?'确认导入':'保存'}}</button></footer>
    </form>
    <p v-if="error" role="alert">{{error}}</p>
  </dialog>
  <dialog ref="lightbox" class="media-preview" @click.self="closeImage" @close="imagePreview=undefined">
    <button class="media-close" aria-label="关闭" @click="closeImage">✕</button>
    <img v-if="imagePreview" :src="mediaUrl(imagePreview)" :alt="mediaTitle(imagePreview)">
  </dialog>
</section>
</template>

<style scoped>
.kb{margin:16px 0;background:white;border:1px solid #e0e8e8;border-radius:12px;padding:18px;color:#233d40;font-size:14px}
h2{font-size:17px;margin:0 0 5px}
header,.tools,.link,footer{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
header{justify-content:space-between;margin-bottom:12px}
small{color:#627c80;font-size:12px}
.search{margin:16px 0}.search input{flex:1;min-width:190px}
.map,.empty{background-color:#f6faf9;border:1px solid #dbe9e5;border-radius:12px;margin-top:10px;text-align:center}
.map{background-image:radial-gradient(#dbe8e5 1px,transparent 1px);background-size:16px 16px;overflow:auto}
.map svg{display:block;width:100%;min-width:500px;max-height:430px}
.map .tools{padding:12px;justify-content:center;background:#f6faf9}
.empty{padding:35px}
text{text-anchor:middle;font-weight:600}
.edge{fill:#396964;stroke:#f6faf9;stroke-width:6px;paint-order:stroke;font-size:12px}
.node{cursor:pointer}.node rect{stroke:#93beb5;fill:#fff}.node text{fill:#215d55}
.node:hover rect,.node:focus rect{fill:#dcf3eb;stroke:#156557;stroke-width:2}
input,select,textarea{font:inherit;background:white;border:1px solid #cfdddc;border-radius:7px;padding:8px;min-width:0;max-width:100%;box-sizing:border-box}
button{cursor:pointer}
p,dd{white-space:pre-wrap}
.timeline{margin:12px 0}dl{display:grid;grid-template-columns:32% 1fr}
dt,dd,.link,.field{padding:10px 0;margin:0;border-top:1px solid #e6eeee}
dt{color:#597779}.link small{width:100%}.link b,.jump{margin-right:auto}
.jump{background:none;color:#11695c;border:0;text-align:left;padding:0}
dialog{width:min(560px,88vw);max-height:80vh;overflow:auto;border:0;border-radius:14px;padding:24px;color:inherit}
dialog::backdrop{background:#0b25295c}dialog header,footer{position:sticky;background:white;padding:8px 0;top:-24px;z-index:1}
footer{bottom:-24px;justify-content:flex-end}label{display:flex;gap:10px;align-items:center;margin:12px 0}
label select,label input:not([type=checkbox]),textarea{flex:1}textarea{min-height:66px}
.field>select,.field>textarea,.field>input{width:100%;margin:4px 0}
em,[role=alert]{color:#ae402e}

.resource-header{gap:12px}
.resource-tabs{display:flex;overflow-x:auto;gap:6px;margin:15px 0 12px;flex-wrap:nowrap;padding-bottom:6px;border-bottom:1px solid #e2ebea}
.kb button{background:#fff;color:#28504c;border:1px solid #d5e0df;border-radius:7px;padding:7px 11px;font:inherit;cursor:pointer;white-space:nowrap}
.kb button:hover:not(:disabled){background:#f1f8f6}
.kb button:disabled{opacity:.5;cursor:default}
.kb button.primary,.kb .resource-tabs button[aria-pressed=true]{background:#197a70;border-color:#197a70;color:white}
.kb button.primary:hover:not(:disabled),.kb .resource-tabs button[aria-pressed=true]:hover{background:#12665e}
.kb .resource-tabs button{border:0;border-radius:18px}
.resource-tabs small{color:inherit;opacity:.8;margin-left:5px}
.resource-body{max-height:clamp(410px,64vh,770px);overflow:auto;padding:2px 6px 2px 0;scrollbar-gutter:stable}
.resource-cards{--resource-card-height:272px;display:grid;grid-template-columns:repeat(auto-fill,minmax(min(258px,100%),1fr));grid-auto-rows:var(--resource-card-height);gap:12px;align-items:stretch}
.resource-card{display:flex;flex-direction:column;min-width:0;height:var(--resource-card-height);overflow:hidden;border:1px solid #deebe8;border-radius:10px;background:#fbfcfc}
.resource-card:hover{border-color:#8fc6b7}
.kb .card-body{display:flex;flex:0 0 auto;flex-direction:column;align-items:flex-start;gap:7px;text-align:left;white-space:normal;color:inherit;overflow-wrap:anywhere;min-height:0;overflow:hidden;width:100%;padding:15px;border:0;background:none}
.card-body b{font-size:16px;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.card-body span{color:#607471;display:-webkit-box;-webkit-line-clamp:4;-webkit-box-orient:vertical;overflow:hidden;line-height:1.55}
.resource-card.has-media .card-body span{-webkit-line-clamp:2}
.card-media{display:flex;flex-direction:column;gap:5px;min-width:0;padding:0 15px 9px}
.card-images{display:flex;align-items:center;gap:5px;min-height:42px;overflow:hidden}
.kb .card-thumb{display:block;width:42px;height:42px;flex:0 0 42px;padding:0;border:1px solid #d8e8e4;border-radius:6px;overflow:hidden;background:#edf4f2}
.card-thumb img{display:block;width:100%;height:100%;object-fit:cover}
.kb .card-more{flex:0 0 auto;width:auto;min-width:30px;height:42px;padding:0 5px;border-style:dashed;background:#f5faf8;color:#527a74;font-size:12px}
.card-audio{display:flex;align-items:center;gap:5px;min-height:24px;overflow:hidden}
.kb .audio-chip{display:inline-flex;align-items:center;gap:3px;flex:1 1 0;min-width:0;max-width:105px;padding:3px 7px;border-radius:12px;border-color:#d3e7e2;background:#f1f8f6;color:#28504c;font-size:12px;line-height:1.2}
.kb .audio-chip span:first-child{flex:0 0 auto;font-size:10px}
.kb .audio-chip span:last-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.kb .audio-chip.playing{border-color:#8fc6b7;background:#e2f4ed;color:#11695c}
.kb .audio-more{flex:0 0 auto;max-width:none;padding:3px 6px}
.media-count{line-height:1.2;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.resource-card .tools{margin-top:auto;padding:8px 15px;justify-content:space-between;border-top:1px solid #edf2f2}
.kb button.jump{padding:3px 0;border:0;background:none;color:#197a70;white-space:normal}
.spacer{flex:1}
.kb .notice{color:#725417;background:#fff9ec;padding:9px 12px;border-radius:8px}
.kb .graph-dialog{width:min(825px,89vw);max-height:86vh}
.graph-dialog select{max-width:min(350px,70vw)}
.resource-detail header{position:sticky;top:-2px;background:#fff;z-index:1;padding:10px 0;border-bottom:1px solid #e0e8e8}
.resource-detail{overflow-wrap:anywhere;padding:0 10px}
.detail-media{display:grid;gap:12px;margin:12px 0;padding:12px;border:1px solid #e2eeeb;border-radius:9px;background:#f8fbfa}
.media-title{display:block;font-size:14px;color:#2f5c56}
.media-group>b{display:block;margin-bottom:7px;font-size:13px;color:#2f5c56}
.media-grid{display:flex;flex-wrap:wrap;gap:8px}
.media-grid figure{width:112px;margin:0;cursor:zoom-in}
.media-grid img{display:block;width:112px;height:84px;object-fit:cover;border:1px solid #d8e8e4;border-radius:7px;background:#eef5f3}
.media-grid figcaption{margin-top:3px;font-size:11px;line-height:1.4;color:#627c80;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.media-audio{display:grid;gap:4px;margin:6px 0}
.media-audio span{font-size:13px}
.media-audio audio{width:min(100%,420px);height:32px}
.media-other{display:flex;align-items:center;gap:8px;margin:4px 0}
.media-preview{width:auto;max-width:94vw;max-height:92vh;padding:0;border:0;border-radius:8px;background:transparent;overflow:visible}
.media-preview::backdrop{background:#0b2529c4}
.media-preview img{display:block;max-width:min(90vw,1100px);max-height:84vh;border-radius:8px;background:#fff;box-shadow:0 18px 60px #0007}
.media-preview .media-close{position:fixed;top:16px;right:16px;z-index:2;width:36px;height:36px;padding:0;border-radius:50%;border:1px solid #d5e0df;background:#fff;color:#28504c;font-size:18px;line-height:1}
@media(max-width:340px){.kb .card-thumb{width:38px;height:38px;flex-basis:38px}.kb .card-more{height:38px}}
.search{position:sticky;top:-2px;background:#fff;z-index:1;padding:8px 0}
</style>
