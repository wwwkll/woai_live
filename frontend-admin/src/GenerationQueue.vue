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
const dramaHistory = computed<Row[]>(() => (drama.value?.history || []).slice(0, 100))
const dramaGroups = computed(() => {
  const groups = (drama.value?.groups || []) as Row[]
  const byId = new Map(dramaQueued.value.map(job => [job.id, job]))
  return groups.map(group => ({
    kind: String(group.kind || ''),
    label: String(group.label || group.kind || ''),
    jobs: ((group.job_ids || []) as string[]).map(id => byId.get(id)).filter(Boolean) as Row[],
  }))
})
function dramaJobTitle(job: Row) {
  if (job.kind === 'image') return `生图 ${job.image_no || job.pid || ''}`
  if (job.kind === 'sound') return `声音 ${job.clip_name || job.category || ''}`
  return `第${job.segment_no}段 ${job.pid}`
}
function dramaJobDetail(job: Row) {
  const status = dramaStatus[job.status || ''] || job.status
  if (job.kind === 'sound') {
    const part = `${job.category || '声音'} · ${Number(job.seconds || 0)} 秒 · ${status}`
    return `${part}${job.degraded ? ' · 已降级' : ''} · 提交于 ${new Date(job.created * 1000).toLocaleString()}`
  }
  const part = job.kind === 'image'
    ? `${job.gen_mode || '生图'} · ${status}`
    : `${job.duration} 秒 · ${job.kind === 'pass2' ? '二采' : '一采'} · ${status}`
  return `${part}${job.degraded ? ' · 已降级' : ''} · 提交于 ${new Date(job.created * 1000).toLocaleString()}`
}
const activeTab = ref<'overview' | 'drama' | 'live' | 'history'>('overview')
const queueTabs = [['overview', '总览'], ['drama', '短剧队列'],
  ['live', '直播队列'], ['history', '历史']] as const
function setTab(kind: string) {
  activeTab.value = kind as 'overview' | 'drama' | 'live' | 'history'
}
const arbiterActive = computed(() => String(snapshot.value.arbiter_active
  || drama.value?.arbiter_active || ''))
const liveHead = computed<Row | null>(() => waiting.value[0] || null)
const dramaHead = computed<Row | null>(() => dramaQueued.value[0] || null)
const nextJob = computed<{ source: 'live' | 'drama', job: Row, reason: string } | null>(() => {
  if (snapshot.value.current) {
    return { source: 'live', job: snapshot.value.current, reason: '直播任务正在执行' }
  }
  if (dramaCurrent.value) {
    return { source: 'drama', job: dramaCurrent.value, reason: '短剧任务正在执行' }
  }
  const active = arbiterActive.value
  const live = liveHead.value
  const dramaJob = dramaHead.value
  if (active === 'live' && live) {
    return { source: 'live', job: live, reason: '直播队列尚未清空，继续直播' }
  }
  if (active === 'drama' && dramaJob) {
    return { source: 'drama', job: dramaJob, reason: '短剧队列尚未清空，继续短剧' }
  }
  if (live && dramaJob) {
    return Number(live.created) <= Number(dramaJob.created)
      ? { source: 'live', job: live, reason: '两边都未开始，直播队首提交更早' }
      : { source: 'drama', job: dramaJob, reason: '两边都未开始，短剧队首提交更早' }
  }
  if (live) return { source: 'live', job: live, reason: '只有直播有等待任务' }
  if (dramaJob) return { source: 'drama', job: dramaJob, reason: '只有短剧有等待任务' }
  return null
})
function groupCount(kind: string) {
  return dramaGroups.value.find(group => group.kind === kind)?.jobs.length || 0
}
function liveTitle(job: Row) {
  return `${job.name} · ${job.prompt_name || '提示词1'}`
}
const historyRows = computed(() => {
  const live = snapshot.value.history.map((job: Row) => ({
    key: 'live:' + job.id, source: 'live' as const, job,
    title: liveTitle(job),
    detail: `${label(job)} · 已回收 ${job.finished}/${job.batch_size} 次`,
    created: Number(job.created) || 0,
  }))
  const dramaRows = dramaHistory.value.map((job: Row) => ({
    key: 'drama:' + job.id, source: 'drama' as const, job,
    title: dramaJobTitle(job),
    detail: `${dramaStatus[job.status || ''] || job.status} · 已产生 ${(job.results || []).length} 个结果`,
    created: Number(job.created) || 0,
  }))
  return [...live, ...dramaRows].sort((a, b) => b.created - a.created)
})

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
async function moveDramaGroup(index: number, step: number) {
  const target = index + step
  if (target < 0 || target >= dramaGroups.value.length) return
  const types = dramaGroups.value.map(group => group.kind)
  ;[types[index], types[target]] = [types[target], types[index]]
  await runDrama(async () => {
    const result = await props.api('/drama/queue/order', 'POST',
      { version: drama.value?.version, type_order: types })
    drama.value = (result?.data ?? result) as Row
  })
  notice.value = '短剧大组顺序已更新'
}
async function moveDramaJob(kind: string, index: number, step: number) {
  const group = dramaGroups.value.find(item => item.kind === kind)
  if (!group) return
  const target = index + step
  if (target < 0 || target >= group.jobs.length) return
  const ids = group.jobs.map(job => job.id)
  ;[ids[index], ids[target]] = [ids[target], ids[index]]
  const order = dramaGroups.value.flatMap(item =>
    item.kind === kind ? ids : item.jobs.map(job => job.id))
  await runDrama(async () => {
    const result = await props.api('/drama/queue/order', 'POST',
      { version: drama.value?.version, order })
    drama.value = (result?.data ?? result) as Row
  })
  notice.value = '组内任务顺序已更新'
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
      <div class="queue-heading">
        <div>
          <h2>视频生成队列 <small>全局 · 直播与短剧共用</small></h2>
          <p class="muted">同一时间只跑一个任务；哪边先开始，就把它当时的队列全部跑完，再换另一边。关闭面板不会中断后台任务。</p>
        </div>
        <div class="toolbar">
          <button :disabled="busy" @click="run(async()=>{await queue.refreshRemote(); await loadDrama()})">刷新状态</button>
          <button :disabled="busy" @click="run(async()=>{diagnostic=await queue.preflight()})">检查连接</button>
          <button @click="emit('close')">关闭</button>
        </div>
      </div>
      <p v-if="loaded&&!snapshot.enabled" class="banner">视频生成未启用。需要在后台完成ComfyUI配置；继续队列不会开启服务。</p>
      <p v-if="snapshot.blocked_reason" class="banner">直播队列暂停原因：{{ snapshot.blocked_reason }}</p>
      <p v-if="drama?.blocked_reason" class="banner">短剧队列暂停原因：{{ drama?.blocked_reason }}</p>
      <p v-if="error || pollingError" class="error" role="alert">{{ error || pollingError }}</p>
      <p v-if="notice" class="notice">{{ notice }}</p>

      <div class="queue-statusbar">
        <div class="queue-stat">
          <small>当前执行</small>
          <strong v-if="snapshot.current">直播 · {{ liveTitle(snapshot.current) }}</strong>
          <strong v-else-if="dramaCurrent">短剧 · {{ dramaJobTitle(dramaCurrent) }}</strong>
          <strong v-else>当前无活动任务</strong>
          <div class="queue-chips">
            <span v-if="snapshot.current" class="chip">{{ generationLabels[snapshot.current.status] || snapshot.current.status }}</span>
            <span v-if="dramaCurrent" class="chip">{{ dramaStatus[dramaCurrent.status || ''] || dramaCurrent.status }}</span>
            <span v-if="snapshot.deferred_for_live" class="chip warn">直播中暂缓派发</span>
            <span v-if="drama?.deferred_for_live" class="chip warn">短剧暂缓派发</span>
          </div>
        </div>
        <div class="queue-stat">
          <small>等待任务</small>
          <strong>{{ waiting.length + dramaQueued.length }} 条</strong>
          <div class="queue-chips">
            <span class="chip">生图 {{ groupCount('image') }}</span>
            <span class="chip">一采 {{ groupCount('pass1') }}</span>
            <span class="chip">二采 {{ groupCount('pass2') }}</span>
            <span class="chip">声音 {{ groupCount('sound') }}</span>
            <span class="chip blue">直播 {{ waiting.length }}</span>
          </div>
        </div>
        <div class="queue-stat">
          <small>队列控制</small>
          <strong>{{ snapshot.paused ? '直播已暂停' : '直播运行中' }} · {{ drama?.paused ? '短剧已暂停' : '短剧运行中' }}</strong>
          <div class="queue-chips">
            <button class="chip-button" :disabled="busy" @click="run(async()=>{await queue.control(!snapshot.paused)})">{{ snapshot.paused ? '继续直播' : '暂停直播' }}</button>
            <button class="chip-button" :disabled="dramaBusy" @click="runDrama(toggleDrama)">{{ drama?.paused ? '继续短剧' : '暂停短剧' }}</button>
          </div>
        </div>
      </div>
      <p v-if="snapshot.health?.error" class="banner">{{ snapshot.health.error }}</p>
      <p v-if="snapshot.deferred_reason" class="queue-hint">当前让位：{{ snapshot.deferred_reason }}</p>
      <p v-if="drama?.defer_reason" class="queue-hint">短剧让位：{{ drama.defer_reason }}</p>
      <p v-if="dramaError" class="error" role="alert">{{ dramaError }}</p>

      <nav class="queue-tabs">
        <button v-for="item in queueTabs" :key="item[0]" :class="{ active: activeTab === item[0] }"
                @click="setTab(item[0])">{{ item[1] }}</button>
      </nav>

      <div v-if="activeTab==='overview'" class="queue-panel">
        <div class="queue-hint">
          <b>调度规则：</b>同一时间只跑一个任务；哪边先开始，就继续跑它的队列，直到该队列清空，再换另一边。
          第一次派发时比较两边队首的提交时间；短剧内部先按大组、再按组内顺序。
        </div>
        <div v-if="nextJob" class="queue-next">
          <div>
            <small>{{ snapshot.current || dramaCurrent ? '当前执行' : '下一条' }}</small>
            <h3><span class="source-tag" :class="'source-' + nextJob.source">{{ nextJob.source === 'live' ? '直播' : '短剧' }}</span>
              {{ nextJob.source === 'live' ? liveTitle(nextJob.job) : dramaJobTitle(nextJob.job) }}</h3>
            <p>{{ nextJob.reason }}<span v-if="nextJob.job.created"> · 提交于 {{ new Date(nextJob.job.created * 1000).toLocaleString() }}</span></p>
          </div>
          <span class="chip" :class="{ green: arbiterActive === nextJob.source }">
            {{ arbiterActive === nextJob.source ? '当前优先清空这一边' : '等待派发' }}
          </span>
        </div>
        <p v-else class="muted">两边队列都为空。</p>
        <div class="queue-lanes">
          <div class="queue-lane">
            <div class="queue-lane-head"><h3>直播队列 · {{ waiting.length }} 条</h3></div>
            <p v-if="!waiting.length" class="muted">暂无等待任务。</p>
            <article v-for="(job, index) in waiting" :key="job.id" class="queue-row">
              <span class="queue-status">{{ index + 1 }}</span>
              <div class="queue-info"><strong>{{ liveTitle(job) }}</strong><small>{{ label(job) }} · 剧本v{{ job.script_revision }}</small></div>
            </article>
          </div>
          <div class="queue-lane">
            <div class="queue-lane-head"><h3>短剧队列 · {{ dramaQueued.length }} 条</h3></div>
            <article v-for="(group, index) in dramaGroups" :key="group.kind" class="queue-row">
              <span class="queue-status">{{ index + 1 }}</span>
              <div class="queue-info">
                <strong>{{ group.label }} · {{ group.jobs.length }} 条</strong>
                <small>{{ group.jobs.length ? group.jobs.slice(0, 2).map(job => dramaJobTitle(job)).join('、') : '暂无等待任务' }}</small>
              </div>
            </article>
          </div>
        </div>
        <p class="muted">总览只读；要调整组顺序或组内顺序，去“短剧队列”页签。</p>
        <details v-if="Object.keys(intents).length" class="queue-history">
          <summary>提交结果未确认的操作</summary>
          <p class="muted">刷新不会重发。先核对队列与历史；仍需重试时回原条目使用相同版本和次数。</p>
          <div v-for="(intent,id) in intents" :key="id" class="queue-row"><span>卡片 {{ id }} · 实体版本 {{ intent.body.version }} · {{ intent.body.batch_size }}次</span><button @click="queue.clearIntent(String(id))">已核对，清除旧提交意图</button></div>
        </details>
        <details v-if="diagnostic || snapshot.health?.gpu" class="queue-history">
          <summary>连接与 GPU 信息</summary>
          <p v-if="snapshot.health?.gpu" class="muted">GPU {{ snapshot.health.gpu.utilization ?? '未知' }}% · {{ snapshot.health.gpu.power_w ?? '未知' }}W · {{ snapshot.health.gpu.memory_used_mb ?? '未知' }}/{{ snapshot.health.gpu.memory_total_mb ?? '未知' }}MiB · 采样于 {{ snapshot.health.gpu.time ? new Date(snapshot.health.gpu.time*1000).toLocaleString() : '未知' }}（不代表视频进度）</p>
          <pre v-if="diagnostic">{{ JSON.stringify(diagnostic,null,2) }}</pre>
        </details>
      </div>

      <div v-if="activeTab==='drama'" class="queue-panel">
        <section class="queue-current">
          <template v-if="dramaCurrent">
            <strong>正在生成 · {{ dramaJobTitle(dramaCurrent) }}</strong>
            <span class="queue-status">{{ dramaStatus[dramaCurrent?.status || ''] || dramaCurrent?.status }}</span>
            <p>尝试 {{ dramaCurrent?.attempt }} 次<span v-if="dramaCurrent?.degraded"> · 已降级</span><span v-if="dramaCurrent?.error"> · {{ dramaCurrent.error }}</span></p>
            <button :disabled="dramaBusy" @click="runDrama(()=>cancelDrama(dramaCurrent))">取消当前</button>
          </template>
          <p v-else class="muted">暂无活动任务</p>
        </section>
        <div class="queue-hint">
          <b>排序规则：</b>组上移/下移调整四类任务的执行先后；任务上移/下移只调整本组内顺序。正在运行的任务不参与排序。
        </div>
        <h3>短剧等待任务 · {{ dramaQueued.length }}</h3>
        <section v-for="(group, groupIndex) in dramaGroups" :key="group.kind" class="queue-group">
          <div class="queue-group-head">
            <span class="group-no">{{ groupIndex + 1 }}</span>
            <strong>{{ group.label }} · {{ group.jobs.length }}</strong>
            <span class="source-tag source-drama">组顺序</span>
            <span class="queue-group-tools">
              <button :disabled="dramaBusy||groupIndex===0" @click="moveDramaGroup(groupIndex,-1)">组上移</button>
              <button :disabled="dramaBusy||groupIndex===dramaGroups.length-1" @click="moveDramaGroup(groupIndex,1)">组下移</button>
            </span>
          </div>
          <article v-for="(job, index) in group.jobs" :key="job.id" class="queue-row">
            <div class="queue-info"><strong>{{ dramaJobTitle(job) }}</strong><small>{{ dramaJobDetail(job) }}</small></div>
            <button :disabled="dramaBusy||index===0" @click="moveDramaJob(group.kind,index,-1)">上移</button>
            <button :disabled="dramaBusy||index===group.jobs.length-1" @click="moveDramaJob(group.kind,index,1)">下移</button>
            <button :disabled="dramaBusy" @click="runDrama(()=>cancelDrama(job))">取消</button>
          </article>
          <p v-if="!group.jobs.length" class="muted">该组暂无等待任务。</p>
        </section>
        <details class="queue-history">
          <summary>短剧最近结果（{{ dramaHistory.length }}）</summary>
          <article v-for="job in dramaHistory" :key="job.id" class="queue-row">
            <div class="queue-info">
              <strong>{{ dramaJobTitle(job) }} · {{ dramaStatus[job.status] || job.status }}</strong>
              <small>已产生 {{ (job.results || []).length }} 个结果{{ job.degraded ? ' · 已降级' : '' }}</small>
              <p v-if="job.error" class="error">{{ job.error }}</p>
            </div>
          </article>
          <p v-if="!dramaHistory.length" class="muted">还没有短剧生成结果。</p>
        </details>
      </div>

      <div v-if="activeTab==='live'" class="queue-panel">
        <section class="queue-current">
          <h3>直播当前任务</h3>
          <template v-if="snapshot.current">
            <strong>{{ liveTitle(snapshot.current) }}</strong>
            <span class="queue-status">{{ generationLabels[snapshot.current.status] || snapshot.current.status }}</span>
            <p>{{ label(snapshot.current) }} · 剧本v{{ snapshot.current.script_revision }} · 已回收 {{ snapshot.current.finished }}/{{ snapshot.current.batch_size }} 次</p>
            <p class="error" v-if="snapshot.current.error">{{ snapshot.current.error }}</p>
            <button v-if="snapshot.current.status==='download_failed'" :disabled="busy" @click="run(()=>recover(snapshot.current,'retry-download'))">重试回收</button>
            <div v-if="snapshot.current.status==='unknown'" class="toolbar"><label class="check"><input type="checkbox" v-model="unknownChecked[snapshot.current.id]">我已核对远端任务及历史</label><button :disabled="busy||!unknownChecked[snapshot.current.id]" @click="run(()=>recover(snapshot.current,'skip-unknown'))">跳过未知结果</button></div>
            <p v-if="snapshot.current.status==='recovering'" class="muted">恢复阶段：{{ snapshot.current.recovery?.stage || '等待后端处理' }}；浏览器不执行取消或重启。</p>
            <details v-if="snapshot.current.oom"><summary>{{ snapshot.current.oom.kind==='confirmed_oom'?'确认OOM':'疑似OOM（非确定诊断）' }} · 证据</summary><pre>{{ JSON.stringify(snapshot.current.oom,null,2) }}</pre></details>
            <button v-if="snapshot.current.finished" @click="emit('locate',snapshot.current)">查看已回收成品</button>
          </template>
          <p v-else class="muted">暂无活动任务</p>
        </section>
        <h3>直播等待任务 · {{ waiting.length }}</h3>
        <div class="toolbar"><label class="check"><input type="checkbox" :disabled="busy" :checked="waiting.length>0&&selected.length===waiting.length" @change="selectAll">全选等待项</label><input class="queue-count" aria-label="批量运行次数" type="number" min="1" max="100" :disabled="busy" v-model.number="bulkCount"><button :disabled="busy||!selected.length" @click="run(setBulk)">应用到所选次数</button><button :disabled="busy||!selected.length" @click="run(()=>remove([...selected]))">移除所选</button></div>
        <article v-for="(job,index) in waiting" :key="job.id" class="queue-row"><input type="checkbox" :value="job.id" :disabled="busy" v-model="selected"><div class="queue-info"><strong>{{ liveTitle(job) }}</strong><small>{{ label(job) }} · 剧本v{{ job.script_revision }}</small></div><label>运行次数<input class="queue-count" type="number" min="1" max="100" :disabled="busy" :value="job.batch_size" @change="run(()=>setCount(job,$event))"></label><button :disabled="busy||index===0" @click="run(()=>move(index,-1))">上移</button><button :disabled="busy||index===waiting.length-1" @click="run(()=>move(index,1))">下移</button><button :disabled="busy" @click="run(()=>remove([job.id]))">移除</button></article>
        <p class="muted">上移、下移、移除及运行次数修改均立即生效；批量次数点击“应用到所选次数”后立即生效。</p>
        <details class="queue-history"><summary>直播最近任务历史（{{ snapshot.history.length }}）</summary><article v-for="job in snapshot.history" :key="job.id" class="queue-row"><div class="queue-info"><strong>{{ liveTitle(job) }} · {{ generationLabels[job.status] || job.status }}</strong><small>{{ label(job) }} · 剧本v{{ job.script_revision }} · 已回收 {{ job.finished }}/{{ job.batch_size }} 次</small><p v-if="job.error" class="error">{{ job.error }}</p><small v-if="job.oom">{{job.oom.kind==='confirmed_oom'?'确认OOM':'疑似OOM'}}；已回收部分保留。</small></div><button v-if="job.finished" @click="emit('locate',job)">查看成品</button></article></details>
      </div>

      <div v-if="activeTab==='history'" class="queue-panel">
        <div class="queue-hint">直播和短剧最近结果按时间倒序放在同一页；这里只读，不再提供排序。</div>
        <article v-for="row in historyRows" :key="row.key" class="queue-row">
          <span class="source-tag" :class="'source-' + row.source">{{ row.source === 'live' ? '直播' : '短剧' }}</span>
          <div class="queue-info">
            <strong>{{ row.title }}</strong>
            <small>{{ row.detail }} · {{ new Date(row.created * 1000).toLocaleString() }}</small>
            <p v-if="row.job.error" class="error">{{ row.job.error }}</p>
          </div>
          <button v-if="row.source==='live' && row.job.finished" @click="emit('locate',row.job)">查看成品</button>
        </article>
        <p v-if="!historyRows.length" class="muted">还没有生成结果。</p>
      </div>

      <p class="muted">只展示阶段和已回收次数；回收完成不代表媒体缓存就绪、人工验收或已启用。</p>
    </section>
  </div>
</template>

<style scoped>
.generation-dialog{width:min(1050px,96vw)}.queue-heading,.queue-row{display:flex;gap:12px;align-items:center;justify-content:space-between}.queue-heading{align-items:flex-start}.queue-heading h2{margin:0}.queue-row{border:1px solid #dce4eb;border-radius:7px;padding:12px;margin:10px 0;flex-wrap:wrap}.queue-info{flex:1;min-width:180px}.queue-info small{max-width:none}.queue-count{width:80px;flex:none!important;min-width:0!important}.queue-current{background:#f0f5f7;border:1px solid #dce4eb;padding:16px;border-radius:7px;margin:18px 0}.queue-status{color:#197a70}.queue-history{margin:22px 0}label{font-size:12px}h3{margin-bottom:12px}
.source-tag{flex:none;font-size:11px;padding:2px 8px;border-radius:999px;border:1px solid #d5e0e8;background:#f5f8fa;color:#516a7a}.source-live{border-color:#b8d4ea;background:#eef6fd;color:#1f5f8b}.source-drama{border-color:#b8e0d2;background:#eefaf5;color:#1c7360}
.queue-group{margin:12px 0 18px}.queue-group-head{display:flex;align-items:center;justify-content:space-between;padding:8px 12px;background:#f5f8fa;border:1px solid #dce4eb;border-radius:7px}.queue-group-head span{display:flex;gap:8px}
.queue-heading{flex-wrap:wrap}.queue-statusbar{display:grid;grid-template-columns:1.2fr 1fr 1.2fr;gap:10px;margin:12px 0}
.queue-stat{background:#f7f9fb;border:1px solid #dce4eb;border-radius:9px;padding:10px 12px;min-width:0}
.queue-stat small{display:block;color:#77838f;font-size:11px;margin-bottom:3px}
.queue-stat strong{display:block;font-size:14px;margin-bottom:6px}
.queue-chips{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.chip{font-size:11px;padding:2px 8px;border-radius:999px;background:#eef3f7;color:#51606e;white-space:nowrap}
.chip.blue{background:#eef6fd;color:#1f5f8b}.chip.green{background:#e6f4f1;color:#0f766e}.chip.warn{background:#fff7e6;color:#9a5b00}
.chip-button{font:inherit;font-size:11px;padding:3px 9px;border-radius:999px;border:1px solid #d5dbe3;background:#fff;cursor:pointer}
.queue-tabs{display:flex;gap:6px;border-bottom:1px solid #dce4eb;margin:10px 0 0}
.queue-tabs button{border:0;background:none;padding:10px 14px;cursor:pointer;color:#5b6773;border-bottom:2px solid transparent;font:inherit}
.queue-tabs button.active{color:#0f766e;border-bottom-color:#0f766e;font-weight:600}
.queue-panel{padding-top:12px}
.queue-hint{background:#e6f4f1;border:1px solid #bfe3db;color:#0b5f57;border-radius:8px;padding:9px 12px;font-size:13px;margin:10px 0}
.queue-next{display:flex;justify-content:space-between;gap:12px;align-items:flex-start;border:1px solid #b8e0d2;background:#f3fbf8;border-radius:9px;padding:12px;margin:10px 0}
.queue-next h3{margin:4px 0;font-size:15px}.queue-next p{margin:2px 0;color:#4c5a66;font-size:13px}
.queue-lanes{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:10px}
.queue-lane{min-width:0}.queue-lane-head h3{margin:8px 0}
.group-no{width:22px;height:22px;border-radius:50%;background:#e6edf3;color:#4d5b68;display:flex;align-items:center;justify-content:center;font-size:12px;font-weight:700;flex:none}
.queue-group-head{gap:8px;flex-wrap:wrap}.queue-group-tools{margin-left:auto;display:flex;gap:6px}
@media(max-width:900px){.queue-statusbar{grid-template-columns:1fr}.queue-lanes{grid-template-columns:1fr}}
</style>
