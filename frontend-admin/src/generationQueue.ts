import { computed, ref } from 'vue'
import { ApiError, type Api, type Row } from './api'

export const generationLabels: Row = {
  queued: '等待生成', preparing: '准备生成', submitting: '正在提交', running: '已提交 / 生成中', collecting: '正在回收',
  unknown: '提交结果待核对', download_failed: '回收失败', recovering: '异常恢复中', completed: '生成已回收',
  failed: '生成失败', oom: '显存异常跳过', cancelled: '已移出队列', partial: '部分完成',
}
export const lockedGenerationStates = new Set(['preparing', 'submitting', 'running', 'collecting', 'unknown', 'download_failed', 'recovering'])
const storageKey = 'woai-generation-intents-v1'
type Intent = { key: string, body: { version: number, batch_size: number }, jobId?: string }

export function createGenerationQueue(api: Api) {
  const snapshot = ref<Row>({ enabled: false, version: 0, paused: false, current: null, queued: [], history: [], health: {} })
  const error = ref(''), loaded = ref(false), posting = ref<string[]>([]), intents = ref<Record<string, Intent>>({})
  try { intents.value = JSON.parse(sessionStorage.getItem(storageKey) || '{}') } catch { /* 禁用本地存储仍可在当前页核对 */ }
  const jobs = computed<Row[]>(() => [snapshot.value.current, ...snapshot.value.queued, ...snapshot.value.history].filter(Boolean))
  const signature = computed(() => JSON.stringify(jobs.value.map(j => [j.id, j.version, j.status, j.finished, j.asset_ids])))
  let timer: ReturnType<typeof setTimeout> | undefined, request: Promise<void> | null = null, alive = false, epoch = 0
  function store() { try { sessionStorage.setItem(storageKey, JSON.stringify(intents.value)) } catch { /* 保留内存意图 */ } }
  function pending(cardId: string) { return jobs.value.find(j => j.parent === cardId && (j.status === 'queued' || lockedGenerationStates.has(j.status))) }
  function locked(cardId: string) { return jobs.value.some(j => j.parent === cardId && lockedGenerationStates.has(j.status)) }
  async function refresh() {
    if (request) return request
    const stamp = epoch
    request = (async () => {
      try {
        const data = await api('/comfyui/queue')
        if (stamp !== epoch) return
        snapshot.value = data; loaded.value = true; error.value = ''
        let acknowledged = false
        for (const [id, intent] of Object.entries(intents.value)) {
          if (intent.jobId && jobs.value.some(j => j.id === intent.jobId)) { delete intents.value[id]; acknowledged = true }
        }
        if (acknowledged) store()
      } catch (e) {
        const failure = e instanceof ApiError && e.status === 404
          ? new ApiError('当前后台缺少视频生成队列接口，请重新加载项目控制后台后刷新页面。', 404)
          : e
        error.value = failure instanceof Error ? failure.message : String(failure)
        throw failure
      }
      finally { request = null }
    })()
    return request
  }
  async function poll() {
    if (!alive) return
    const stamp = epoch
    try { await refresh() } catch { /* 顶部保留失败提示，查询可恢复，不重发写请求 */ }
    if (alive && stamp === epoch) timer = setTimeout(poll, document.hidden ? 15000 : snapshot.value.current || snapshot.value.queued.length ? 2000 : 6000)
  }
  function start() { if (!alive) { epoch++; alive = true; void poll() } }
  function stop() { alive = false; epoch++; if (timer) clearTimeout(timer) }
  async function generate(card: Row, count: number) {
    if (!loaded.value) await refresh()
    if (!snapshot.value.enabled) throw new Error('视频生成未启用，请先完成后台ComfyUI配置；仍可复制资料或上传外部成品。')
    if (!Number.isInteger(count) || count < 1 || count > 100) throw new Error('运行次数必须为1～100整数')
    if (posting.value.includes(card.id)) return
    if (pending(card.id)) throw new Error('该策略已在队列中，请查看已有任务')
    const body = { version: card.version, batch_size: count }
    const saved = intents.value[card.id]
    if (saved?.jobId) {
      await refresh()
      if (jobs.value.some(j => j.id === saved.jobId)) { clearIntent(card.id); return { job_id: saved.jobId, batch_size: saved.body.batch_size } }
      throw new Error('后台已接收上次任务，暂未查到记录，请核对队列历史；不会自动重新生成。')
    }
    if (saved && JSON.stringify(saved.body) !== JSON.stringify(body)) throw new Error('上次提交结果尚未核实。请先在队列核对旧版本/次数，并清除旧提交意图，再发起新请求。')
    const intent = saved || { key: crypto.randomUUID(), body }
    intents.value[card.id] = intent; store(); posting.value.push(card.id)
    try {
      const result = await api(`/comfyui/cards/${card.id}/generate`, 'POST', intent.body, intent.key)
      intents.value[card.id] = { ...intent, jobId: result.job_id }; store()
      try { await refresh(); if (jobs.value.some(j => j.id === result.job_id)) { delete intents.value[card.id]; store() } } catch { /* 入队已成功；查询失败仍保留已接收凭据，禁止重复生成 */ }
      return result
    } catch (e) {
      if (e instanceof ApiError && [401, 403, 409, 422].includes(e.status)) { delete intents.value[card.id]; store() }
      try { await refresh() } catch { /* 原错误优先，仍保留未知提交意图 */ }
      throw e
    } finally { posting.value = posting.value.filter(id => id !== card.id) }
  }
  function clearIntent(id: string) { delete intents.value[id]; store() }
  async function edit(body: Row) { snapshot.value = await api('/comfyui/queue', 'PUT', body) }
  async function control(paused: boolean) { snapshot.value = await api('/comfyui/queue/control', 'PUT', { paused }) }
  async function recover(id: string, action: 'retry-download' | 'skip-unknown') { snapshot.value = await api(`/comfyui/jobs/${id}/${action}`, 'POST') }
  async function preflight() { return api('/comfyui/preflight') }
  return { snapshot, loaded, error, posting, intents, jobs, signature, refresh, start, stop, pending, locked, generate, clearIntent, edit, control, recover, preflight }
}
export type GenerationQueue = ReturnType<typeof createGenerationQueue>
