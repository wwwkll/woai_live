<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
import { ApiError, type Api, type Row } from './api'
const props=defineProps<{api:Api}>()
const emit=defineEmits<{changed:[]}>()
const visible=ref(false), error=ref(''), sending=ref(false)
const state=ref<Row>({counts:{},items:[],batches:[]})
const storageKey='woai-asset-update-intent'
const intent=ref<{key:string,body:Row}|null>(null)
const labels:Row={queued:'等待中',running:'处理中',completed:'已完成',failed:'失败',skipped:'未重复提交'}
const stages:Row={queued:'等待媒体线程',dispatching:'准备更新',white_balance:'白平衡分析/复检',transcode:'视频转码',
  lip_cache:'口型缓存准备',store_proxy:'保存代理',publish:'发布结果',check:'可用性及首尾检查',waiting_live:'等待直播结束',done:'已结束'}
let alive=false, reading=false, timer:ReturnType<typeof setTimeout>|undefined
function saveIntent(value:typeof intent.value){intent.value=value;if(value)localStorage.setItem(storageKey,JSON.stringify(value));else localStorage.removeItem(storageKey)}
async function refresh(){
  if(!alive||reading)return
  reading=true
  try{
    const data=await props.api('/assets/update-queue')
    if(!alive)return
    if(!data?.counts||!Array.isArray(data.items)||!Array.isArray(data.batches))throw new Error('更新队列响应格式异常，已保留上次结果')
    const changed=JSON.stringify(state.value.counts)!==JSON.stringify(data.counts)
    state.value=data;error.value=''
    if(changed)emit('changed')
    if(intent.value && data.batches.some((b:Row)=>b.request_key===intent.value?.key))saveIntent(null)
  }catch(e){if(alive)error.value=e instanceof Error?e.message:String(e)}
  finally{reading=false}
}
async function send(){
  if(!intent.value||sending.value)return
  const pending=intent.value
  sending.value=true;error.value='';visible.value=true
  try{
    const result=await props.api('/assets/batch/process','POST',pending.body,pending.key)
    if(result?.queued!==true||typeof result.batch_id!=='string'||!Array.isArray(result.processed)||!Array.isArray(result.skipped))throw new Error('后台未返回有效的统一队列回执，结果尚未确认，请核对后端版本后重试原提交')
    saveIntent(null);await refresh();return result
  }catch(e){
    if(e instanceof ApiError && [400,401,403,409,422].includes(e.status))saveIntent(null)
    error.value=e instanceof Error?e.message:String(e);throw e
  }finally{sending.value=false}
}
async function submit(body:Row){
  visible.value=true
  if(intent.value)throw new Error('上一笔提交结果尚未确认，请先在更新队列核对或重试原提交')
  saveIntent({key:crypto.randomUUID(),body:{...body,queue:true}})
  return send()
}
async function retry(){try{await send()}catch{/* 保留查询结果和未知提交凭据。 */}}
function poll(){if(!alive)return;void refresh().finally(()=>{if(alive)timer=setTimeout(poll,visible.value||state.value.counts.running||state.value.counts.queued?1500:6000)})}
onMounted(()=>{
  try{const saved=JSON.parse(localStorage.getItem(storageKey)||'null');if(saved?.key&&saved?.body)intent.value=saved}catch{localStorage.removeItem(storageKey)}
  alive=true;poll()
})
onUnmounted(()=>{alive=false;if(timer)clearTimeout(timer)})
defineExpose({submit})
</script>

<template>
  <button @click="visible=true;refresh()">更新队列 · 等待 {{state.counts.queued||0}} / 处理中 {{state.counts.running||0}}</button>
  <div v-if="visible" class="update-overlay" @click.self="visible=false">
    <section class="panel update-dialog" role="dialog" aria-modal="true" aria-label="素材统一更新队列">
      <div class="toolbar"><h2>素材统一更新队列</h2><button @click="refresh">刷新</button><button @click="visible=false">关闭</button></div>
      <p class="muted">普通更新、强制更新共用串行队列。关闭窗口或刷新页面不会取消任务；进度按已结束的视频数计算。</p>
      <p v-if="state.pause_reason||state.waiting_live" class="notice">{{state.pause_reason||'直播期间暂停派发，结束会话后继续。'}}</p>
      <p v-if="error" class="error" role="alert">{{error}}</p>
      <div v-if="intent" class="notice">{{sending?'正在提交，等待后台确认…':'上一笔提交结果尚未确认。队列会自动核对；重试沿用原提交编号，不会重复入队。'}}<button :disabled="sending" @click="retry">重试原提交</button></div>
      <p role="status">等待 {{state.counts.queued||0}} · 处理中 {{state.counts.running||0}} · 完成 {{state.counts.completed||0}} · 失败 {{state.counts.failed||0}} · 未重复提交 {{state.counts.skipped||0}}</p>
      <div class="update-batches"><article v-for="batch in state.batches" :key="batch.id">
        <strong>{{batch.force?'强制批量更新':'普通批量更新'}}</strong> · {{new Date(batch.created*1000).toLocaleString('zh-CN',{hour12:false})}} · 已结束 {{batch.done}} / {{batch.total}} · 成功 {{batch.counts.completed}} · 失败 {{batch.counts.failed}} · 等待 {{batch.counts.queued}} · 处理中 {{batch.counts.running||0}} · 未重复提交 {{batch.counts.skipped||0}}
        <progress :max="batch.total||1" :value="batch.done" :aria-label="(batch.force?'强制':'普通')+'批次处理进度'"></progress>
      </article></div>
      <p v-if="!state.items.length && !error && !intent">暂无更新任务。</p>
      <div v-else class="update-items"><table><thead><tr><th>视频</th><th>方式</th><th>状态</th><th>当前步骤 / 结果</th></tr></thead><tbody>
        <tr v-for="job in state.items" :key="job.id"><td>{{job.name}}<small class="muted">{{job.avatar_name}} · {{job.scene_name}}</small></td><td>{{job.force?'强制更新':'普通更新'}}</td><td>{{labels[job.status]||job.status}}</td><td :class="{error:job.status==='failed'}">{{job.error || (job.status==='completed'?'处理和检查完成':stages[job.stage]||job.stage)}}</td></tr>
      </tbody></table></div>
      <small class="muted">展示全部进行中任务和最近100条结果；上方显示最近10次提交。</small>
    </section>
  </div>
</template>

<style scoped>
.update-overlay{position:fixed;inset:0;z-index:1400;background:#17212b77;display:flex;align-items:center;justify-content:center;padding:24px}
.update-dialog{width:min(1050px,95vw);max-height:90vh;overflow:auto}.update-dialog h2{margin:0;margin-right:auto}
.update-batches{display:grid;gap:8px;margin:12px 0;max-height:180px;overflow:auto}.update-batches article{padding:8px;background:#f3f6f8;border-radius:8px}
progress{display:block;width:100%;height:8px;margin-top:6px}.update-items{max-height:400px;overflow:auto}table{width:100%;border-collapse:collapse}td,th{padding:9px;text-align:left;border-bottom:1px solid #e4e9ef}td:last-child{max-width:460px;overflow-wrap:anywhere}
td small{display:block}
</style>
