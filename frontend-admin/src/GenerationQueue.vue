<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { generationLabels, type GenerationQueue } from './generationQueue'
import type { Row } from './api'

const props = defineProps<{ queue: GenerationQueue, open: boolean }>()
const emit = defineEmits<{ (e: 'close'): void, (e: 'locate', job: Row): void }>()
const { snapshot, error: pollingError, intents, loaded } = props.queue
const base = ref(0), draft = ref<Row[]>([]), selected = ref<string[]>([]), deleted = ref<string[]>([])
const busy = ref(false), error = ref(''), notice = ref(''), conflict = ref(false), bulkCount = ref(2)
const unknownChecked = ref<Record<string, boolean>>({}), diagnostic = ref<Row | null>(null)
const dirty = computed(() => deleted.value.length > 0 || draft.value.some(j => j.batch_size !== j.originalCount)
  || JSON.stringify(draft.value.map(j => j.id)) !== JSON.stringify(snapshot.value.queued.map((j: Row) => j.id)))
function loadDraft() {
  base.value = snapshot.value.version
  draft.value = snapshot.value.queued.map((j: Row) => ({ ...j, originalCount: j.batch_size }))
  selected.value = []; deleted.value = []; conflict.value = false
}
async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''; notice.value = ''
  try { await action() } catch (e) { error.value = e instanceof Error ? e.message : String(e) }
  finally { busy.value = false }
}
watch(() => props.open, async open => { if (open) await run(async () => { await props.queue.refresh(); loadDraft() }) })
watch(() => snapshot.value.version, () => {
  if (!props.open) return
  if (dirty.value) conflict.value = base.value !== snapshot.value.version
  else loadDraft()
})
function selectAll(event: Event) { selected.value = (event.target as HTMLInputElement).checked ? draft.value.map(j => j.id) : [] }
function move(index: number, step: number) {
  const target = index + step
  if (target < 0 || target >= draft.value.length) return
  const list = [...draft.value]; [list[index], list[target]] = [list[target], list[index]]; draft.value = list
}
function remove(ids: string[]) { deleted.value = [...new Set([...deleted.value, ...ids])]; draft.value = draft.value.filter(j => !ids.includes(j.id)); selected.value = [] }
function setBulk() { for (const j of draft.value) if (selected.value.includes(j.id)) j.batch_size = bulkCount.value }
async function rebase() {
  await props.queue.refresh()
  const current = new Map<string, Row>(snapshot.value.queued.map((j: Row) => [j.id, j]))
  draft.value = draft.value.filter(j => current.has(j.id)).map(j => ({ ...current.get(j.id), batch_size: j.batch_size, originalCount: current.get(j.id)!.batch_size }))
  const known = new Set([...draft.value.map(j => j.id), ...deleted.value])
  draft.value.push(...snapshot.value.queued.filter((j: Row) => !known.has(j.id)).map((j: Row) => ({ ...j, originalCount: j.batch_size })))
  deleted.value = deleted.value.filter(id => current.has(id)); selected.value = selected.value.filter(id => current.has(id))
  base.value = snapshot.value.version; conflict.value = false
  notice.value = '已按当前全局队列核对并保留仍可编辑的草稿；请检查后重新保存。'
}
async function save() {
  if (base.value !== snapshot.value.version) { conflict.value = true; throw new Error('队列已经变化，请先核对最新队列，草稿未丢失。') }
  if (draft.value.some(j => !Number.isInteger(j.batch_size) || j.batch_size < 1 || j.batch_size > 100)) throw new Error('运行次数必须为1～100整数')
  try {
    await props.queue.edit({ version: base.value, updates: draft.value.filter(j => j.batch_size !== j.originalCount).map(j => ({ id: j.id, version: j.version, batch_size: j.batch_size })),
      delete_ids: deleted.value, order: draft.value.map(j => j.id) })
    loadDraft(); notice.value = '全局队列调整已保存'
  } catch (e) { try { await props.queue.refresh() } catch { /* 保留本地草稿 */ }; conflict.value = true; throw e }
}
async function recover(job: Row, action: 'retry-download' | 'skip-unknown') {
  if (action === 'skip-unknown' && !unknownChecked.value[job.id]) throw new Error('请先人工核对远端任务与历史记录')
  await props.queue.recover(job.id, action)
  notice.value = action === 'retry-download' ? '已请求重试回收，不重新生成视频' : '未知结果已按后端核查结果处理'
}
function label(job: Row) { return `${job.avatar_name || '人物已移除'} / ${job.scene_name || '历史待整理'}` }
</script>

<template>
  <div v-if="open" class="modal" @click.self="emit('close')">
    <section class="dialog generation-dialog" role="dialog" aria-modal="true" aria-label="全局视频生成队列">
      <div class="queue-heading"><div><h2>视频生成队列 <small>全局 · 全部人物与场景</small></h2><p class="muted">同一剧本的多次运行连续串行完成；关闭面板不会中断后台任务。</p></div><button @click="emit('close')">关闭</button></div>
      <p v-if="loaded&&!snapshot.enabled" class="banner">视频生成未启用。需要在后台完成ComfyUI配置；继续队列不会开启服务。</p>
      <p v-if="snapshot.blocked_reason" class="banner">队列暂停原因：{{ snapshot.blocked_reason }}</p>
      <p v-if="error || pollingError" class="error" role="alert">{{ error || pollingError }}</p><p v-if="notice" class="notice">{{ notice }}</p>
      <div class="toolbar"><button :disabled="busy" @click="run(async()=>{await queue.control(!snapshot.paused)})">{{ snapshot.paused ? '检查后继续队列' : '暂停后续任务' }}</button><button :disabled="busy" @click="run(async()=>{await queue.refresh()})">刷新状态</button><button :disabled="busy" @click="run(async()=>{diagnostic=await queue.preflight()})">检查连接</button><span class="muted">{{ snapshot.deferred_for_live ? '直播中暂缓派发与回收，结束后继续' : snapshot.current ? '当前任务继续执行' : '当前无活动任务' }} · 等待 {{ snapshot.queued.length }} 条</span></div>
      <details v-if="diagnostic"><summary>本次连接检查结果</summary><pre>{{ JSON.stringify(diagnostic,null,2) }}</pre></details>
      <div v-if="snapshot.health?.error" class="banner">{{ snapshot.health.error }}</div>
      <p v-if="snapshot.health?.gpu" class="muted">GPU {{ snapshot.health.gpu.utilization ?? '未知' }}% · {{ snapshot.health.gpu.power_w ?? '未知' }}W · {{ snapshot.health.gpu.memory_used_mb ?? '未知' }}/{{ snapshot.health.gpu.memory_total_mb ?? '未知' }}MiB · 采样于 {{ snapshot.health.gpu.time ? new Date(snapshot.health.gpu.time*1000).toLocaleString() : '未知' }}（不代表视频进度）</p>
      <section class="queue-current"><h3>当前任务</h3><template v-if="snapshot.current"><strong>{{ snapshot.current.name }}</strong> <span class="queue-status">{{ generationLabels[snapshot.current.status] || snapshot.current.status }}</span><p>{{ label(snapshot.current) }} · 剧本v{{ snapshot.current.script_revision }} · 已回收 {{ snapshot.current.finished }}/{{ snapshot.current.batch_size }} 次</p><p class="error" v-if="snapshot.current.error">{{ snapshot.current.error }}</p>
        <button v-if="snapshot.current.status==='download_failed'" :disabled="busy" @click="run(()=>recover(snapshot.current,'retry-download'))">重试回收</button>
        <div v-if="snapshot.current.status==='unknown'" class="toolbar"><label class="check"><input type="checkbox" v-model="unknownChecked[snapshot.current.id]">我已核对远端任务及历史</label><button :disabled="busy||!unknownChecked[snapshot.current.id]" @click="run(()=>recover(snapshot.current,'skip-unknown'))">跳过未知结果</button></div>
        <p v-if="snapshot.current.status==='recovering'" class="muted">恢复阶段：{{ snapshot.current.recovery?.stage || '等待后端处理' }}；浏览器不执行取消或重启。</p>
        <details v-if="snapshot.current.oom"><summary>{{ snapshot.current.oom.kind==='confirmed_oom'?'确认OOM':'疑似OOM（非确定诊断）' }} · 证据</summary><pre>{{ JSON.stringify(snapshot.current.oom,null,2) }}</pre></details>
        <button v-if="snapshot.current.finished" @click="emit('locate',snapshot.current)">查看已回收成品</button>
      </template><p v-else class="muted">暂无活动任务</p></section>
      <h3>等待任务 · {{ draft.length }}</h3><p v-if="conflict" class="banner">队列已变化，编辑草稿保留。<button :disabled="busy" @click="run(rebase)">核对最新队列，保留草稿</button></p>
      <div class="toolbar"><label class="check"><input type="checkbox" @change="selectAll">全选等待项</label><input class="queue-count" aria-label="批量运行次数" type="number" min="1" max="100" v-model.number="bulkCount"><button :disabled="busy||!selected.length" @click="setBulk">应用到所选次数</button><button :disabled="busy||!selected.length" @click="remove([...selected])">移除所选</button><button class="primary" :disabled="busy||!dirty||conflict" @click="run(save)">保存队列调整</button></div>
      <article v-for="(job,index) in draft" :key="job.id" class="queue-row"><input type="checkbox" :value="job.id" v-model="selected"><div class="queue-info"><strong>{{ job.name }}</strong><small>{{ label(job) }} · 剧本v{{ job.script_revision }}{{ snapshot.queued.some((j:Row)=>j.id===job.id)?'':' · 已开始或移除，请核对' }}</small></div><label>运行次数<input class="queue-count" type="number" min="1" max="100" v-model.number="job.batch_size"></label><button :disabled="busy||index===0" @click="move(index,-1)">上移</button><button :disabled="busy||index===draft.length-1" @click="move(index,1)">下移</button><button :disabled="busy" @click="remove([job.id])">移除</button></article>
      <p v-if="deleted.length" class="muted">待移除 {{ deleted.length }} 条，保存后生效。</p>
      <details class="queue-history"><summary>最近任务历史（{{ snapshot.history.length }}）</summary><article v-for="job in snapshot.history" :key="job.id" class="queue-row"><div class="queue-info"><strong>{{ job.name }} · {{ generationLabels[job.status] || job.status }}</strong><small>{{ label(job) }} · 剧本v{{ job.script_revision }} · 已回收 {{ job.finished }}/{{ job.batch_size }} 次</small><p v-if="job.error" class="error">{{ job.error }}</p><small v-if="job.oom">{{job.oom.kind==='confirmed_oom'?'确认OOM':'疑似OOM'}}；已回收部分保留。</small></div><button v-if="job.finished" @click="emit('locate',job)">查看成品</button></article></details>
      <details v-if="Object.keys(intents).length"><summary>提交结果未确认的操作</summary><p class="muted">刷新不会重发。先核对队列与历史；仍需重试时回原条目使用相同版本和次数。</p><div v-for="(intent,id) in intents" :key="id" class="queue-row"><span>卡片 {{ id }} · 实体版本 {{ intent.body.version }} · {{ intent.body.batch_size }}次</span><button @click="queue.clearIntent(String(id))">已核对，清除旧提交意图</button></div></details>
      <p class="muted">只展示阶段和已回收次数；回收完成不代表媒体缓存就绪、人工验收或已启用。</p>
    </section>
  </div>
</template>

<style scoped>
.generation-dialog{width:min(1050px,96vw)}.queue-heading,.queue-row{display:flex;gap:12px;align-items:center;justify-content:space-between}.queue-heading{align-items:flex-start}.queue-heading h2{margin:0}.queue-row{border:1px solid #dce4eb;border-radius:7px;padding:12px;margin:10px 0;flex-wrap:wrap}.queue-info{flex:1;min-width:180px}.queue-info small{max-width:none}.queue-count{width:80px;flex:none!important;min-width:0!important}.queue-current{background:#f0f5f7;border:1px solid #dce4eb;padding:16px;border-radius:7px;margin:18px 0}.queue-status{color:#197a70}.queue-history{margin:22px 0}label{font-size:12px}h3{margin-bottom:12px}
</style>
