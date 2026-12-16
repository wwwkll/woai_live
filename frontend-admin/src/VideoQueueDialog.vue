<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { Api, Row } from './api'

/**
 * 分镜台的“视频生成队列”独立弹窗：打开、关闭和操作都不影响已在执行的任务。
 * 数据只来自 GET /api/drama/queue 的一次读取和操作后的回读，不做定时轮询。
 */
const props = defineProps<{ api: Api, snapshot: Row | null }>()
const emit = defineEmits<{ (e: 'close'): void, (e: 'refreshed', value: Row | null): void }>()

type Task = Row & {
  id?: string
  kind?: string
  engine?: string
  engine_label?: string
  status?: string
  waiting_reason?: string
  pause_reason?: string
  progress?: number | null
}
const tab = ref<'overview' | 'drama' | 'live' | 'history'>('overview')
const busy = ref(false)
const failure = ref('')
const snapshot = ref<Row | null>(props.snapshot)

watch(() => props.snapshot, value => { snapshot.value = value })

const kindLabels: Record<string, string> = { image: '生图', pass1: '视频生成', pass2: '二采', sound: '声音' }
const statusLabels: Record<string, string> = {
  queued: '等待中', preparing: '准备中', running: '运行中', completed: '已完成',
  failed: '失败', cancelled: '已取消', paused: '已暂停', waiting: '等待资源',
}
const current = computed<Task | null>(() => (snapshot.value?.current as Task) || null)
const queued = computed<Task[]>(() => (snapshot.value?.queued || []) as Task[])
const history = computed<Task[]>(() => (snapshot.value?.history || []) as Task[])
const nextTask = computed<Task | null>(() => queued.value[0] || null)
const paused = computed(() => snapshot.value?.paused === true)
const pauseReason = computed(() => String(snapshot.value?.pause_reason || ''))
const switchWait = computed(() => {
  const value = snapshot.value?.switch_wait
  if (!value) return ''
  if (typeof value === 'string') return value
  return String(value.reason || value.message || value.waiting_reason || '')
})
const engines = computed(() => {
  const value = snapshot.value?.engines
  if (Array.isArray(value)) return value.map(item => typeof item === 'string' ? item : item?.label || item?.engine).filter(Boolean)
  if (value && typeof value === 'object') return Object.values(value).filter(Boolean) as string[]
  return []
})
const tabTasks = computed(() => {
  if (tab.value === 'history') return history.value
  const tasks = [current.value, ...queued.value].filter(Boolean) as Task[]
  if (tab.value === 'overview' || tab.value === 'drama') return tasks
  return []
})
const engineSummary = computed(() => current.value?.engine_label || current.value?.engine || '')

function isQueued(task: Task) { return ['queued', 'waiting', 'paused'].includes(String(task.status || '')) }
function canRetry(task: Task) { return ['failed', 'cancelled'].includes(String(task.status || '')) }
function kindLabel(task: Task) { return kindLabels[String(task.kind || '')] || String(task.kind || '任务') }
function statusLabel(task: Task) { return statusLabels[String(task.status || '')] || String(task.status || '未知状态') }
function timeText(value: unknown) {
  if (!value) return '—'
  if (typeof value === 'number') return new Date(value * 1000).toLocaleString()
  const date = new Date(String(value))
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString()
}
function durationText(seconds: unknown) {
  const value = Number(seconds)
  if (!Number.isFinite(value) || value < 0) return '—'
  const minutes = Math.floor(value / 60)
  return minutes ? `${minutes} 分 ${Math.round(value % 60)} 秒` : `${Math.round(value)} 秒`
}
function taskName(task: Task) {
  return task.title || task.name || [
    task.project_name || task.project_id || '',
    task.episode_no ? '第' + String(task.episode_no).padStart(2, '0') + '集' : '',
    task.segment_no ? '第' + task.segment_no + '段' : (task.segment_id || ''),
  ].filter(Boolean).join(' · ') || ('任务 ' + (task.id || '未编号'))
}
function sourceText(task: Task) {
  return { page: '页面提交', plugin: '插件提交', mcp: 'MCP 提交', agent: 'Agent 提交' }[String(task.source || '')] || (task.source ? String(task.source) : '来源未记录')
}

async function refresh() {
  try {
    const data = await props.api('/drama/queue')
    const row = (data && typeof data === 'object' && 'data' in data ? data.data : data) as Row | null
    if (row) { snapshot.value = row; emit('refreshed', row) }
  } catch (error) {
    failure.value = error instanceof Error ? error.message : String(error)
  }
}

async function act(path: string, body?: Row) {
  if (busy.value) return
  busy.value = true
  failure.value = ''
  try {
    const data = await props.api('/drama/queue/' + path, 'POST', body || {})
    const row = (data && typeof data === 'object' && 'data' in data ? data.data : data) as Row | null
    if (row) { snapshot.value = row; emit('refreshed', row) } else await refresh()
  } catch (error) {
    failure.value = error instanceof Error ? error.message : String(error)
  } finally { busy.value = false }
}

function cancel(task: Task) { if (task.id) void act(String(task.id) + '/cancel') }
function retry(task: Task) { if (task.id) void act(String(task.id) + '/retry') }
function order(task: Task, direction: 'up' | 'down') {
  if (task.id) void act(String(task.id) + '/order', { direction })
}

refresh()
</script>

<template>
  <div class="storyboard-queue-mask" role="dialog" aria-modal="true" aria-label="视频生成队列">
    <section class="storyboard-queue-card">
      <header>
        <div>
          <p class="muted">全局 · 直播与短剧共用</p>
          <h2>视频生成队列</h2>
        </div>
        <div class="drama-actions">
          <button :disabled="busy" @click="refresh">刷新</button>
          <button class="quiet" @click="$emit('close')">关闭</button>
        </div>
      </header>

      <p v-if="failure" class="error" role="alert">{{ failure }}</p>

      <div class="drama-chips">
        <button class="chip" :class="{ active: tab === 'overview' }" @click="tab = 'overview'">总览</button>
        <button class="chip" :class="{ active: tab === 'drama' }" @click="tab = 'drama'">短剧队列</button>
        <button class="chip" :class="{ active: tab === 'live' }" @click="tab = 'live'">直播队列</button>
        <button class="chip" :class="{ active: tab === 'history' }" @click="tab = 'history'">历史</button>
      </div>

      <div v-if="tab !== 'history' && tab !== 'live'" class="storyboard-queue-summary">
        <span class="drama-tag">运行模式：{{ paused ? '已暂停后续' : '按提交顺序执行' }}</span>
        <span class="drama-tag">正在运行：{{ current ? taskName(current) : '无' }}</span>
        <span class="drama-tag">下一项：{{ nextTask ? taskName(nextTask) : '无' }}</span>
        <span class="drama-tag">等待：{{ queued.length }}</span>
        <span v-if="engineSummary" class="drama-tag">当前引擎：{{ engineSummary }}</span>
        <span v-if="engines.length" class="drama-tag">本队列引擎：{{ engines.join('、') }}</span>
        <span v-if="pauseReason" class="drama-tag">暂停原因：{{ pauseReason }}</span>
        <span v-if="switchWait" class="drama-tag">等待资源：{{ switchWait }}</span>
      </div>

      <div v-if="tab === 'live'" class="drama-empty">
        直播队列不在这份短剧队列快照里。直播任务请在直播模块的队列入口查看，短剧任务不受影响。
      </div>

      <p v-else-if="tab === 'history' && !history.length" class="drama-empty">还没有已结束的任务。</p>
      <p v-else-if="tab !== 'history' && !tabTasks.length" class="drama-empty">当前没有排队的视频任务。</p>

      <article v-for="task in tabTasks" :key="String(task.id || taskName(task))" class="storyboard-queue-task">
        <div class="storyboard-queue-taskhead">
          <b>{{ taskName(task) }}</b>
          <span class="drama-tag">{{ kindLabel(task) }} · {{ task.engine_label || task.engine || '引擎未记录' }}</span>
          <span class="drama-tag">{{ statusLabel(task) }}</span>
          <span v-if="task.workflow_version" class="drama-tag">工作流 {{ task.workflow_version }}</span>
          <span v-if="Number(task.attempt) > 1" class="drama-tag">第 {{ task.attempt }} 次尝试</span>
        </div>
        <div class="storyboard-queue-meta">
          <span>提交来源：{{ sourceText(task) }}</span>
          <span>排队时间：{{ durationText(task.queue_seconds) }}</span>
          <span>运行时间：{{ durationText(task.run_seconds) }}</span>
          <span>提交：{{ timeText(task.queued_at) }}</span>
          <span v-if="task.started_at">开始：{{ timeText(task.started_at) }}</span>
          <span v-if="task.finished_at">结束：{{ timeText(task.finished_at) }}</span>
          <span v-if="task.planned_seconds">计划时长：{{ durationText(task.planned_seconds) }}</span>
          <span v-if="task.planned_frames">计划帧数：{{ task.planned_frames }}</span>
          <span v-if="task.ref_order">素材顺序：{{ Array.isArray(task.ref_order) ? task.ref_order.join(' → ') : task.ref_order }}</span>
        </div>
        <p v-if="task.waiting_reason || task.pause_reason" class="muted">
          等待原因：{{ task.waiting_reason || task.pause_reason }}
        </p>
        <p v-if="task.late" class="muted">这是一条迟到结果，已归入历史，不会覆盖新的需求。</p>
        <p class="muted">
          <template v-if="typeof task.progress === 'number'">进度：{{ Math.round(task.progress) }}%</template>
          <template v-else>进度：引擎未提供可稳定归属的进度事件，按已运行时间显示</template>
        </p>
        <div v-if="tab !== 'history'" class="drama-actions">
          <template v-if="isQueued(task)">
            <button :disabled="busy" @click="order(task, 'up')">上移</button>
            <button :disabled="busy" @click="order(task, 'down')">下移</button>
            <button :disabled="busy" @click="cancel(task)">撤销排队</button>
          </template>
          <span v-else-if="task.status === 'running'" class="muted">正在执行的任务单独显示，不受关闭弹窗影响。</span>
        </div>
        <div v-else class="drama-actions">
          <button v-if="canRetry(task)" :disabled="busy" @click="retry(task)">重试</button>
          <span class="muted">可回到对应分镜段查看成品或错误原因。</span>
        </div>
      </article>

      <p class="muted">队列只在打开、刷新和操作后读取一次，不按固定间隔查询；关闭本弹窗不改变任何任务的执行。</p>
    </section>
  </div>
</template>

<style scoped>
.storyboard-queue-mask{position:fixed;inset:0;background:#10273366;display:flex;align-items:flex-start;justify-content:center;padding:34px 20px;z-index:55;overflow:auto}
.storyboard-queue-card{width:min(880px,96vw);background:#fff;border-radius:14px;padding:18px;box-shadow:0 24px 80px #122e3b2e}
.storyboard-queue-card header{display:flex;justify-content:space-between;gap:12px;align-items:flex-start;margin-bottom:8px}
.storyboard-queue-card h2{margin:4px 0 0;font-size:20px}
.storyboard-queue-summary{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0}
.storyboard-queue-task{border:1px solid #e0e8e8;border-radius:10px;padding:10px 12px;margin:8px 0;background:#fbfcfc}
.storyboard-queue-taskhead{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.storyboard-queue-meta{display:flex;flex-wrap:wrap;gap:4px 14px;color:#5d7378;font-size:12px;margin:6px 0}
.storyboard-queue-task p{margin:4px 0;font-size:12px}
</style>
