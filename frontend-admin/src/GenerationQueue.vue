<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { generationLabels, type GenerationQueue } from './generationQueue'
import type { Api, Row } from './api'

const props = defineProps<{ queue: GenerationQueue, open: boolean, api: Api }>()
const emit = defineEmits<{ (e: 'close'): void, (e: 'locate', job: Row): void }>()
const { snapshot, error: pollingError, intents, loaded } = props.queue
const selected = ref<string[]>([]), bulkCount = ref(2)
const busy = ref(false), error = ref(''), notice = ref('')
const unknownChecked = ref<Record<string, boolean>>({}), diagnostic = ref<Row | null>(null)
const waiting = computed<Row[]>(() => snapshot.value.queued)
const drama = ref<Row | null>(null)
const dramaBusy = ref(false), dramaError = ref('')
const dramaStatus: Row = {
  queued: '排队中', running: '生成中', completed: '已完成', partial: '部分完成',
  failed: '失败', oom: '显存不足', cancelled: '已取消', unknown: '结果未知',
}
const dramaCurrent = computed<Row | null>(() => drama.value?.current || null)
const dramaQueued = computed<Row[]>(() => drama.value?.queued || [])
const dramaHistory = computed<Row[]>(() => (drama.value?.history || []).slice(0, 5))

async function loadDrama() {
  try {
    const data = await props.api('/drama/queue')
    drama.value = (data?.data ?? data) as Row
    dramaError.value = ''
  } catch (e) { dramaError.value = e instanceof Error ? e.message : String(e) }
}
async function runDrama(action: () => Promise<void>) {
  if (dramaBusy.value) return
  dramaBusy.value = true; dramaError.value = ''
  try { await action(); await loadDrama() }
  catch (e) { dramaError.value = e instanceof Error ? e.message : String(e) }
  finally { dramaBusy.value = false }
}
async function toggleDrama() {
  const paused = !drama.value?.paused
  const result = await props.api('/drama/queue/pause', 'POST', { paused })
  drama.value = (result?.data ?? result) as Row
}
async function cancelDrama(job: Row | null) {
  if (!job) return
  await props.api('/drama/queue/' + job.id + '/cancel', 'POST')
  await loadDrama()
}
function pruneSelection() {
  selected.value = selected.value.filter(id => waiting.value.some(job => job.id === id))
}
async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''; notice.value = ''
  try { await action() } catch (e) { error.value = e instanceof Error ? e.message : String(e) }
  finally { busy.value = false; pruneSelection() }
}
watch(() => props.open, async open => {
  if (!open) return
  await run(async () => { await props.queue.refresh() })
  await loadDrama()
}, { immediate: true })
watch(() => snapshot.value, pruneSelection)
function selectAll(event: Event) { selected.value = (event.target as HTMLInputElement).checked ? waiting.value.map(j => j.id) : [] }
async function edit(body: Row) {
  try { await props.queue.edit({ version: snapshot.value.version, ...body }) }
  catch (e) { try { await props.queue.refresh() } catch { /* 显示原错误，不重放写请求 */ }; throw e }
}
async function move(index: number, step: number) {
  const target = index + step
  if (target < 0 || target >= waiting.value.length) return
  const order = waiting.value.map(job => job.id)
  ;[order[index], order[target]] = [order[target], order[index]]
  await edit({ order })
  notice.value = '执行顺序已更新'
}
async function remove(ids: string[]) {
  await props.queue.remove(ids)
  notice.value = `已移除 ${ids.length} 条等待任务，后续不再调度；可在历史中查看。`
}
function validateCount(count: number) {
  if (!Number.isInteger(count) || count < 1 || count > 100) throw new Error('运行次数必须为1～100整数')
}
async function setCount(job: Row, event: Event) {
  const input = event.target as HTMLInputElement
  try {
    const count = Number(input.value)
    validateCount(count)
    if (count === job.batch_size) return
    await edit({ updates: [{ id: job.id, version: job.version, batch_size: count }] })
    notice.value = '运行次数已更新'
  } finally {
    input.value = String(waiting.value.find(item => item.id === job.id)?.batch_size ?? job.batch_size)
  }
}
async function setBulk() {
  validateCount(bulkCount.value)
  const updates = waiting.value.filter(job => selected.value.includes(job.id))
    .map(job => ({ id: job.id, version: job.version, batch_size: bulkCount.value }))
  if (!updates.length) return
  await edit({ updates })
  notice.value = `已更新 ${updates.length} 条等待任务的运行次数`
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
      <div class="queue-heading"><div><h2>视频生成队列 <small>全局 · 直播与短剧共用</small></h2><p class="muted">按来源分区展示；同一时间只跑一个重任务，关闭面板不会中断后台任务。</p></div><button @click="emit('close')">关闭</button></div>
      <p v-if="loaded&&!snapshot.enabled" class="banner">视频生成未启用。需要在后台完成ComfyUI配置；继续队列不会开启服务。</p>
      <p v-if="snapshot.blocked_reason" class="banner">队列暂停原因：{{ snapshot.blocked_reason }}</p>
      <p v-if="error || pollingError" class="error" role="alert">{{ error || pollingError }}</p><p v-if="notice" class="notice">{{ notice }}</p>
      <div class="toolbar"><button :disabled="busy" @click="run(async()=>{await queue.control(!snapshot.paused)})">{{ snapshot.paused ? '检查后继续队列' : '暂停后续任务' }}</button><button :disabled="busy" @click="run(async()=>{await queue.refreshRemote(); await loadDrama()})">刷新状态</button><button :disabled="busy" @click="run(async()=>{diagnostic=await queue.preflight()})">检查连接</button><span class="muted">{{ snapshot.deferred_for_live ? '直播中暂缓派发与回收，结束后继续' : snapshot.current ? '当前任务继续执行' : '当前无活动任务' }} · 等待 {{ snapshot.queued.length }} 条</span></div>
      <details v-if="diagnostic"><summary>本次连接检查结果</summary><pre>{{ JSON.stringify(diagnostic,null,2) }}</pre></details>
      <div v-if="snapshot.health?.error" class="banner">{{ snapshot.health.error }}</div>
      <p v-if="snapshot.health?.gpu" class="muted">GPU {{ snapshot.health.gpu.utilization ?? '未知' }}% · {{ snapshot.health.gpu.power_w ?? '未知' }}W · {{ snapshot.health.gpu.memory_used_mb ?? '未知' }}/{{ snapshot.health.gpu.memory_total_mb ?? '未知' }}MiB · 采样于 {{ snapshot.health.gpu.time ? new Date(snapshot.health.gpu.time*1000).toLocaleString() : '未知' }}（不代表视频进度）</p>
      <section class="queue-current"><h3>直播来源 · 当前任务</h3><template v-if="snapshot.current"><strong>{{ snapshot.current.name }} · {{snapshot.current.prompt_name||'提示词1'}}</strong> <span class="queue-status">{{ generationLabels[snapshot.current.status] || snapshot.current.status }}</span><p>{{ label(snapshot.current) }} · 剧本v{{ snapshot.current.script_revision }} · 已回收 {{ snapshot.current.finished }}/{{ snapshot.current.batch_size }} 次</p><p class="error" v-if="snapshot.current.error">{{ snapshot.current.error }}</p>
        <button v-if="snapshot.current.status==='download_failed'" :disabled="busy" @click="run(()=>recover(snapshot.current,'retry-download'))">重试回收</button>
        <div v-if="snapshot.current.status==='unknown'" class="toolbar"><label class="check"><input type="checkbox" v-model="unknownChecked[snapshot.current.id]">我已核对远端任务及历史</label><button :disabled="busy||!unknownChecked[snapshot.current.id]" @click="run(()=>recover(snapshot.current,'skip-unknown'))">跳过未知结果</button></div>
        <p v-if="snapshot.current.status==='recovering'" class="muted">恢复阶段：{{ snapshot.current.recovery?.stage || '等待后端处理' }}；浏览器不执行取消或重启。</p>
        <details v-if="snapshot.current.oom"><summary>{{ snapshot.current.oom.kind==='confirmed_oom'?'确认OOM':'疑似OOM（非确定诊断）' }} · 证据</summary><pre>{{ JSON.stringify(snapshot.current.oom,null,2) }}</pre></details>
        <button v-if="snapshot.current.finished" @click="emit('locate',snapshot.current)">查看已回收成品</button>
      </template><p v-else class="muted">暂无活动任务</p></section>
      <h3>等待任务 · {{ waiting.length }}</h3>
      <div class="toolbar"><label class="check"><input type="checkbox" :disabled="busy" :checked="waiting.length>0&&selected.length===waiting.length" @change="selectAll">全选等待项</label><input class="queue-count" aria-label="批量运行次数" type="number" min="1" max="100" :disabled="busy" v-model.number="bulkCount"><button :disabled="busy||!selected.length" @click="run(setBulk)">应用到所选次数</button><button :disabled="busy||!selected.length" @click="run(()=>remove([...selected]))">移除所选</button></div>
      <article v-for="(job,index) in waiting" :key="job.id" class="queue-row"><input type="checkbox" :value="job.id" :disabled="busy" v-model="selected"><div class="queue-info"><strong>{{ job.name }} · {{job.prompt_name||'提示词1'}}</strong><small>{{ label(job) }} · 剧本v{{ job.script_revision }}</small></div><label>运行次数<input class="queue-count" type="number" min="1" max="100" :disabled="busy" :value="job.batch_size" @change="run(()=>setCount(job,$event))"></label><button :disabled="busy||index===0" @click="run(()=>move(index,-1))">上移</button><button :disabled="busy||index===waiting.length-1" @click="run(()=>move(index,1))">下移</button><button :disabled="busy" @click="run(()=>remove([job.id]))">移除</button></article>
      <p class="muted">上移、下移、移除及运行次数修改均立即生效；批量次数点击“应用到所选次数”后立即生效。</p>
      <details class="queue-history"><summary>最近任务历史（{{ snapshot.history.length }}）</summary><article v-for="job in snapshot.history" :key="job.id" class="queue-row"><div class="queue-info"><strong>{{ job.name }} · {{job.prompt_name||'提示词1'}} · {{ generationLabels[job.status] || job.status }}</strong><small>{{ label(job) }} · 剧本v{{ job.script_revision }} · 已回收 {{ job.finished }}/{{ job.batch_size }} 次</small><p v-if="job.error" class="error">{{ job.error }}</p><small v-if="job.oom">{{job.oom.kind==='confirmed_oom'?'确认OOM':'疑似OOM'}}；已回收部分保留。</small></div><button v-if="job.finished" @click="emit('locate',job)">查看成品</button></article></details>
      <section class="queue-current">
        <h3>短剧来源 <small>{{ drama?.run_mode || 'IDLE' }} · {{ drama?.paused ? '已暂停' : '运行中' }}</small></h3>
        <div class="toolbar">
          <button :disabled="dramaBusy" @click="runDrama(toggleDrama)">{{ drama?.paused ? '继续短剧队列' : '暂停短剧队列' }}</button>
          <span class="muted">等待 {{ dramaQueued.length }} 条 · 最近 {{ dramaHistory.length }} 条结果</span>
        </div>
        <p v-if="dramaError" class="error" role="alert">{{ dramaError }}</p>
        <p v-if="drama?.blocked_reason" class="banner">{{ drama?.blocked_reason }}</p>
        <p v-if="drama?.deferred_for_live" class="muted">因直播运行或维护模式暂停，短剧队列暂不派发新任务。</p>
        <template v-if="dramaCurrent">
          <strong>正在生成 · 第{{ dramaCurrent?.segment_no }}段 {{ dramaCurrent?.pid }}</strong>
          <span class="queue-status">{{ dramaStatus[dramaCurrent?.status || ''] || dramaCurrent?.status }}</span>
          <p>尝试 {{ dramaCurrent?.attempt }} 次<span v-if="dramaCurrent?.error"> · {{ dramaCurrent.error }}</span></p>
          <button :disabled="dramaBusy" @click="runDrama(()=>cancelDrama(dramaCurrent))">取消</button>
        </template>
        <p v-else class="muted">暂无活动任务</p>
      </section>
      <h3>短剧等待任务 · {{ dramaQueued.length }}</h3>
      <article v-for="job in dramaQueued" :key="job.id" class="queue-row">
        <div class="queue-info"><strong>第{{ job.segment_no }}段 {{ job.pid }}</strong><small>{{ job.duration }} 秒 · {{ job.stage === 'pass2' ? '二采' : '一采' }}</small></div>
        <button :disabled="dramaBusy" @click="runDrama(()=>cancelDrama(job))">取消</button>
      </article>
      <details class="queue-history">
        <summary>短剧最近结果（{{ dramaHistory.length }}）</summary>
        <article v-for="job in dramaHistory" :key="job.id" class="queue-row">
          <div class="queue-info">
            <strong>第{{ job.segment_no }}段 {{ job.pid }} · {{ dramaStatus[job.status] || job.status }}</strong>
            <small>已产生 {{ (job.results || []).length }} 个结果</small>
            <p v-if="job.error" class="error">{{ job.error }}</p>
          </div>
        </article>
        <p v-if="!dramaHistory.length" class="muted">还没有短剧生成结果。</p>
      </details>
      <details v-if="Object.keys(intents).length"><summary>提交结果未确认的操作</summary><p class="muted">刷新不会重发。先核对队列与历史；仍需重试时回原条目使用相同版本和次数。</p><div v-for="(intent,id) in intents" :key="id" class="queue-row"><span>卡片 {{ id }} · 实体版本 {{ intent.body.version }} · {{ intent.body.batch_size }}次</span><button @click="queue.clearIntent(String(id))">已核对，清除旧提交意图</button></div></details>
      <p class="muted">只展示阶段和已回收次数；回收完成不代表媒体缓存就绪、人工验收或已启用。</p>
    </section>
  </div>
</template>

<style scoped>
.generation-dialog{width:min(1050px,96vw)}.queue-heading,.queue-row{display:flex;gap:12px;align-items:center;justify-content:space-between}.queue-heading{align-items:flex-start}.queue-heading h2{margin:0}.queue-row{border:1px solid #dce4eb;border-radius:7px;padding:12px;margin:10px 0;flex-wrap:wrap}.queue-info{flex:1;min-width:180px}.queue-info small{max-width:none}.queue-count{width:80px;flex:none!important;min-width:0!important}.queue-current{background:#f0f5f7;border:1px solid #dce4eb;padding:16px;border-radius:7px;margin:18px 0}.queue-status{color:#197a70}.queue-history{margin:22px 0}label{font-size:12px}h3{margin-bottom:12px}
</style>
