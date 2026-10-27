<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { ApiError, type Api, type Row } from './api'
const props=defineProps<{api:Api}>()
const emit=defineEmits<{changed:[]}>()
const visible=ref(false), error=ref(''), sending=ref(false)
const controlling=ref(false), notice=ref(''), view=ref('active'), batchId=ref(''), selected=ref<string[]>([])
const state=ref<Row>({counts:{},items:[],batches:[]})
const storageKey='woai-asset-update-intent'
const intent=ref<{key:string,body:Row}|null>(null)
const labels:Row={queued:'等待中',running:'处理中',cancelling:'停止中',completed:'已完成',failed:'失败',cancelled:'已停止'}
const stages:Row={queued:'等待媒体线程',dispatching:'准备更新',white_balance:'白平衡分析/复检',transcode:'视频转码',
  lip_cache:'口型缓存准备（含GPU等待/模型加载）',store_proxy:'保存代理',publish:'发布结果',check:'可用性及首尾检查',waiting_live:'等待直播结束',done:'已结束',cancelled:'已停止'}
const isActive=(job:Row)=>['queued','running','cancelling'].includes(job.status)
const sessionJobs=ref(new Set<string>()), sessionBatches=ref(new Set<string>())
let openGeneration=0, submittedBatches=new Set<string>()
const batchActive=(batch:Row)=>isActive(batch)||['queued','running','cancelling'].some(key=>(batch.counts?.[key]||0)>0)
const currentItems=computed(()=>state.value.items.filter((job:Row)=>job.status!=='skipped'&&(isActive(job)||sessionJobs.value.has(job.id))))
const currentBatches=computed(()=>state.value.batches.filter((batch:Row)=>batchActive(batch)||sessionBatches.value.has(batch.id)))
const results=computed(()=>({completed:currentItems.value.filter((job:Row)=>job.status==='completed').length,
  failed:currentItems.value.filter((job:Row)=>job.status==='failed').length,cancelled:currentItems.value.filter((job:Row)=>job.status==='cancelled').length}))
const shown=computed(()=>currentItems.value.filter((job:Row)=>(!batchId.value||job.parent===batchId.value)&&
  (view.value==='active'?isActive(job):view.value==='history'?!isActive(job):job.status===view.value)))
const selectable=computed(()=>shown.value.filter((job:Row)=>['queued','running'].includes(job.status)))
function toggle(id:string,checked:boolean){selected.value=checked?[...new Set([...selected.value,id])]:selected.value.filter(x=>x!==id)}
function selectVisible(){selected.value=selectable.value.map((j:Row)=>j.id)}
function time(value:number){return value?new Date(value*1000).toLocaleString('zh-CN',{hour12:false}):'—'}
function openQueue(){
  if(!visible.value){
    openGeneration++;sessionJobs.value=new Set();sessionBatches.value=new Set();submittedBatches=new Set()
    view.value='active';batchId.value='';selected.value=[];notice.value='';visible.value=true
  }
  void refresh()
}
function closeQueue(){
  visible.value=false;openGeneration++;sessionJobs.value=new Set();sessionBatches.value=new Set();submittedBatches=new Set()
  selected.value=[];batchId.value='';notice.value=''
}
let alive=false, reading=false, timer:ReturnType<typeof setTimeout>|undefined
function saveIntent(value:typeof intent.value){intent.value=value;if(value)localStorage.setItem(storageKey,JSON.stringify(value));else localStorage.removeItem(storageKey)}
async function refresh(){
  if(!alive||reading)return
  reading=true
  const generation=openGeneration
  try{
    const data=await props.api('/assets/update-queue'+(intent.value?'?request_key='+encodeURIComponent(intent.value.key):''))
    if(!alive)return
    if(!data?.counts||!Array.isArray(data.items)||!Array.isArray(data.batches))throw new Error('更新队列响应格式异常，已保留上次结果')
    const changed=JSON.stringify(state.value.counts)!==JSON.stringify(data.counts)
    if(visible.value&&generation===openGeneration){
      for(const job of data.items){
        if(isActive(job)){sessionJobs.value.add(job.id);if(job.parent)sessionBatches.value.add(job.parent)}
        else if(submittedBatches.has(job.parent))sessionJobs.value.add(job.id)
      }
      for(const batch of data.batches)if(batchActive(batch))sessionBatches.value.add(batch.id)
    }
    state.value=data;error.value=''
    selected.value=selected.value.filter(id=>data.items.some((job:Row)=>job.id===id&&['queued','running'].includes(job.status)))
    if(changed)emit('changed')
    if(intent.value && (data.receipt?.queued===true||data.batches.some((b:Row)=>b.request_key===intent.value?.key)))saveIntent(null)
  }catch(e){if(alive)error.value=e instanceof Error?e.message:String(e)}
  finally{reading=false}
}
async function send(){
  if(!intent.value||sending.value)return
  const pending=intent.value
  if(!visible.value)openQueue()
  const generation=openGeneration
  sending.value=true;error.value='';visible.value=true
  try{
    const result=await props.api('/assets/batch/process','POST',pending.body,pending.key)
    if(result?.queued!==true||typeof result.batch_id!=='string'||!Array.isArray(result.processed)||!Array.isArray(result.skipped))throw new Error('后台未返回有效的统一队列回执，结果尚未确认，请核对后端版本后重试原提交')
    if(visible.value&&generation===openGeneration){
      if(result.batch_id){sessionBatches.value.add(result.batch_id);if(result.processed.length)submittedBatches.add(result.batch_id)}
      notice.value=result.processed.length?`本次新增 ${result.processed.length} 条任务${result.skipped.length?'；'+result.skipped.length+' 条已在队列，本次未新增记录':''}`:
        result.skipped.length?'所选视频已在队列，本次没有新增任务或重复记录。':'本次范围内没有可提交视频。'
      view.value='active';batchId.value=''
    }
    saveIntent(null);await refresh();return result
  }catch(e){
    if(e instanceof ApiError && [400,401,403,409,422].includes(e.status))saveIntent(null)
    error.value=e instanceof Error?e.message:String(e);throw e
  }finally{sending.value=false}
}
async function submit(body:Row){
  openQueue()
  if(intent.value)throw new Error('上一笔提交结果尚未确认，请先在更新队列核对或重试原提交')
  saveIntent({key:crypto.randomUUID(),body:{...body,queue:true}})
  return send()
}
async function retry(){try{await send()}catch{/* 保留查询结果和未知提交凭据。 */}}
async function control(action:string,ids?:string[],all=false){
  if(controlling.value)return
  if(!state.value.control_supported){error.value='控制服务尚未加载队列控制功能，请重载后端后重试';return}
  controlling.value=true;error.value=''
  try{
    const result=await props.api('/assets/update-queue/control','POST',{action,job_ids:ids,all})
    if(result?.ok!==true)throw new Error('队列控制响应异常，请刷新核对实际状态')
    notice.value=action==='pause'?'已暂停派发，当前步骤继续；如需停止当前任务请点击停止。':action==='resume'?'已恢复派发等待任务。':
      all?'已停止等待任务并暂停队列；当前任务将在安全边界停止。':'已提交停止请求，正在执行的任务将在安全边界停止。'
    selected.value=[];await refresh();emit('changed')
  }catch(e){error.value=e instanceof Error?e.message:String(e)}finally{controlling.value=false}
}
function poll(){if(!alive)return;void refresh().finally(()=>{if(alive)timer=setTimeout(poll,visible.value||state.value.counts.running||state.value.counts.cancelling||state.value.counts.queued?1500:6000)})}
onMounted(()=>{
  try{const saved=JSON.parse(localStorage.getItem(storageKey)||'null');if(saved?.key&&saved?.body)intent.value=saved}catch{localStorage.removeItem(storageKey)}
  alive=true;poll()
})
onUnmounted(()=>{alive=false;if(timer)clearTimeout(timer)})
defineExpose({submit})
</script>

<template>
  <button @click="openQueue">更新队列 · 等待 {{state.counts.queued||0}} / 处理中 {{state.counts.running||0}}</button>
  <div v-if="visible" class="update-overlay" @click.self="closeQueue">
    <section class="panel update-dialog" role="dialog" aria-modal="true" aria-label="素材统一更新队列">
      <div class="toolbar"><h2>素材统一更新队列</h2><button @click="refresh">刷新</button><button @click="closeQueue">关闭</button></div>
      <div class="toolbar"><button :disabled="controlling||!state.control_supported" @click="control(state.paused?'resume':'pause')">{{state.paused?'继续队列':'暂停派发'}}</button>
        <button :disabled="controlling||!state.control_supported||!(state.counts.queued||state.counts.running||state.counts.cancelling)" @click="control('stop',undefined,true)">停止全部并暂停队列</button></div>
      <p class="muted">等待任务可立即停止；转码或外部口型准备执行中显示“停止中”，等待当前不可中断步骤返回后结束，不会强杀共享服务。关闭窗口只停止观察。</p>
      <p v-if="!state.control_supported" class="notice">后端尚未加载队列控制功能，请重载后端后使用停止操作。</p>
      <p v-if="state.pause_reason||state.waiting_live" class="notice">{{state.pause_reason||'直播期间暂停派发，结束会话后继续。'}}</p>
      <p v-if="error" class="error" role="alert">{{error}}</p>
      <p v-if="notice" class="notice" role="status">{{notice}}</p>
      <div v-if="intent" class="notice">{{sending?'正在提交，等待后台确认…':'上一笔提交结果尚未确认。队列会自动核对；重试沿用原提交编号，不会重复入队。'}}<button :disabled="sending" @click="retry">重试原提交</button></div>
      <p role="status">当前：等待 {{state.counts.queued||0}} · 处理中 {{state.counts.running||0}} · 停止中 {{state.counts.cancelling||0}}。本次打开期间：完成 {{results.completed}} · 失败 {{results.failed}} · 已停止 {{results.cancelled}}</p>
      <div v-if="currentBatches.length" class="update-batches"><article v-for="batch in currentBatches" :key="batch.id">
        <strong>{{batch.force?'强制批量更新':'普通批量更新'}}</strong> · {{time(batch.created)}} · 已结束 {{batch.done}} / {{batch.total}} · 成功 {{batch.counts.completed||0}} · 失败 {{batch.counts.failed||0}} · 已停止 {{batch.counts.cancelled||0}} · 等待 {{batch.counts.queued||0}} · 处理中 {{batch.counts.running||0}} · 停止中 {{batch.counts.cancelling||0}}
        <progress :max="batch.total||1" :value="batch.done" :aria-label="(batch.force?'强制':'普通')+'批次处理进度'"></progress>
      </article></div>
      <div class="toolbar queue-filters"><button v-for="(label,key) in {active:'进行中',completed:'本次已完成',failed:'本次失败',cancelled:'本次已停止',history:'本次结果'}" :key="key" :class="{chosen:view===key}" @click="view=key;selected=[]">{{label}}</button>
        <select :value="batchId" @change="batchId=($event.target as HTMLSelectElement).value;selected=[]" aria-label="按批次筛选"><option value="">全部批次</option><option v-for="batch in currentBatches" :key="batch.id" :value="batch.id">{{time(batch.created)}} · {{batch.force?'强制':'普通'}} · {{batch.total}}条</option></select></div>
      <div v-if="view==='active'" class="toolbar"><button @click="selectVisible" :disabled="!selectable.length">选择当前列表</button><button @click="selected=[]" :disabled="!selected.length">取消选择</button><span>已选 {{selected.length}} 条</span><button :disabled="controlling||!state.control_supported||!selected.length" @click="control('stop',selected)">停止选中任务</button></div>
      <p v-if="!shown.length && !error && !intent">{{view==='active'?'当前没有进行中的更新任务。':'本次打开期间，该分类暂无结果。'}}</p>
      <div v-else class="update-items"><table><thead><tr><th v-if="view==='active'">选择</th><th>视频</th><th>方式</th><th>状态</th><th>当前步骤 / 结果</th><th>提交 / 结束时间</th><th v-if="view==='active'">操作</th></tr></thead><tbody>
        <tr v-for="job in shown" :key="job.id" :class="'job-'+job.status"><td v-if="view==='active'"><input type="checkbox" :aria-label="'选择'+job.name" :checked="selected.includes(job.id)" :disabled="job.status==='cancelling'" @change="toggle(job.id,($event.target as HTMLInputElement).checked)"></td>
          <td>{{job.name}}<small class="muted">{{job.avatar_name}} · {{job.scene_name}}</small></td><td>{{job.force?'强制更新':'普通更新'}}</td><td><strong>{{labels[job.status]||job.status}}</strong></td>
          <td :class="{error:job.status==='failed'}">{{job.status==='cancelling'?'已请求停止，等待当前步骤返回；结果不会继续发布':job.error || (job.status==='completed'?'处理和检查完成':stages[job.stage]||job.stage)}}</td>
          <td><small>{{time(job.created)}}</small><small>{{time(job.finished_at)}}</small></td><td v-if="view==='active'"><button :disabled="controlling||!state.control_supported||job.status==='cancelling'" @click="control('stop',[job.id])">{{job.status==='cancelling'?'停止中':'停止'}}</button></td></tr>
      </tbody></table></div>
      <small class="muted">只展示在途任务及本次打开期间的结束结果；关闭后重开或刷新页面，不再显示之前已结束的任务和批次。重复提交不新增任务或空批次。</small>
    </section>
  </div>
</template>

<style scoped>
.update-overlay{position:fixed;inset:0;z-index:1400;background:#17212b77;display:flex;align-items:center;justify-content:center;padding:24px}
.update-dialog{width:min(1050px,95vw);max-height:90vh;overflow:auto}.update-dialog h2{margin:0;margin-right:auto}
.update-batches{display:grid;gap:8px;margin:12px 0;max-height:180px;overflow:auto}.update-batches article{padding:8px;background:#f3f6f8;border-radius:8px}
progress{display:block;width:100%;height:8px;margin-top:6px}.update-items{max-height:400px;overflow:auto}table{width:100%;border-collapse:collapse}td,th{padding:9px;text-align:left;border-bottom:1px solid #e4e9ef}td:last-child{max-width:460px;overflow-wrap:anywhere}
td small{display:block}
.queue-filters{margin:12px 0}.chosen{background:#dbeafe;border-color:#2563eb}.job-running{background:#eff6ff}.job-cancelling{background:#fff7ed}.job-failed{background:#fff1f2}.job-completed{background:#f0fdf4}
</style>
