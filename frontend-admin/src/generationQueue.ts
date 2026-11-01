import { computed, ref } from 'vue'
import { ApiError, type Api, type Row } from './api'

export const generationLabels: Row = {
  queued: '等待生成', preparing: '准备生成', submitting: '正在提交', running: '已提交 / 生成中', collecting: '正在回收',
  unknown: '提交结果待核对', download_failed: '回收失败', recovering: '异常恢复中', completed: '生成已回收',
  failed: '生成失败', oom: '显存异常跳过', cancelled: '已移出队列', partial: '部分完成',
}
export const lockedGenerationStates = new Set(['preparing', 'submitting', 'running', 'collecting', 'unknown', 'download_failed', 'recovering'])
const storageKey = 'woai-generation-intents-v1'
type Intent = { key: string, body: { version: number, batch_size: number, prompt_version_id?: string, target_count?: number }, jobId?: string }

export function createGenerationQueue(api: Api) {
  const snapshot = ref<Row>({ enabled: false, version: 0, paused: false, current: null, queued: [], history: [], health: {} })
  const error = ref(''), loaded = ref(false), posting = ref<string[]>([]), intents = ref<Record<string, Intent>>({})
  try { intents.value = JSON.parse(sessionStorage.getItem(storageKey) || '{}') } catch { /* 禁用本地存储仍可在当前页核对 */ }
  const jobs = computed<Row[]>(() => [snapshot.value.current, ...snapshot.value.queued, ...snapshot.value.history].filter(Boolean))
  const signature = computed(() => JSON.stringify(jobs.value.map(j => [j.id, j.version, j.status, j.finished, j.asset_ids])))
  let request: Promise<void> | null = null, alive = false, epoch = 0, revision = 0
  function store() { try { sessionStorage.setItem(storageKey, JSON.stringify(intents.value)) } catch { /* 保留内存意图 */ } }
  function pending(cardId: string, promptId?: string) { return jobs.value.find(j => j.parent === cardId && (!promptId || (j.prompt_version_id || 'prompt-1') === promptId) && (j.status === 'queued' || lockedGenerationStates.has(j.status))) }
  function locked(cardId: string) { return jobs.value.some(j => j.parent === cardId && lockedGenerationStates.has(j.status)) }
  async function refresh() {
    if (request) return request
    const stamp = epoch
    const readRevision = revision
    request = (async () => {
      try {
        const data = await api('/comfyui/queue')
        if (stamp !== epoch || readRevision !== revision) return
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
  async function refreshRemote() {
    const stamp = epoch
    const readRevision = revision
    const data = await api('/comfyui/queue/refresh', 'POST')
    if (stamp !== epoch || readRevision !== revision) return
    snapshot.value = data; loaded.value = true; error.value = ''
  }
  async function poll() {
    if (!alive) return
    try { await refresh() } catch { /* 顶部保留失败提示，查询可恢复，不重发写请求 */ }
  }
  function start() { if (!alive) { epoch++; alive = true; void poll() } }
  function stop() { alive = false; epoch++ }
  async function generate(card: Row, count: number, targetCount?: number) {
    if (!loaded.value) await refresh()
    if (!snapshot.value.enabled) throw new Error('视频生成未启用，请先完成后台ComfyUI配置；仍可复制资料或上传外部成品。')
    if (!Number.isInteger(count) || count < 1 || count > 100) throw new Error('运行次数必须为1～100整数')
    const intentId = card.prompt_version_id ? card.id + ':' + card.prompt_version_id : card.id
    if (posting.value.includes(intentId)) return
    if (pending(card.id, card.prompt_version_id)) throw new Error('该策略已在队列中，请查看已有任务')
    const body = { version: card.version, batch_size: count, ...(card.prompt_version_id ? {prompt_version_id:card.prompt_version_id} : {}), ...(targetCount !== undefined ? {target_count:targetCount} : {}) }
    const saved = intents.value[intentId]
    if (saved?.jobId) {
      await refresh()
      if (jobs.value.some(j => j.id === saved.jobId)) { clearIntent(intentId); return { job_id: saved.jobId, batch_size: saved.body.batch_size } }
      throw new Error('后台已接收上次任务，暂未查到记录，请核对队列历史；不会自动重新生成。')
    }
    if (saved && JSON.stringify(saved.body) !== JSON.stringify(body)) throw new Error('上次提交结果尚未核实。请先在队列核对旧版本/次数，并清除旧提交意图，再发起新请求。')
    const intent = saved || { key: crypto.randomUUID(), body }
    intents.value[intentId] = intent; store(); posting.value.push(intentId)
    try {
      const result = await api(`/comfyui/cards/${card.id}/generate`, 'POST', intent.body, intent.key)
      if (result.skipped) { clearIntent(intentId); return result }
      intents.value[intentId] = { ...intent, jobId: result.job_id }; store()
      try { await refresh(); if (jobs.value.some(j => j.id === result.job_id)) { delete intents.value[intentId]; store() } } catch { /* 入队已成功；查询失败仍保留已接收凭据，禁止重复生成 */ }
      return result
    } catch (e) {
      if (e instanceof ApiError && [401, 403, 409, 422].includes(e.status)) { delete intents.value[intentId]; store() }
      try { await refresh() } catch { /* 原错误优先，仍保留未知提交意图 */ }
      throw e
    } finally { posting.value = posting.value.filter(id => id !== intentId) }
  }
  function clearIntent(id: string) { delete intents.value[id]; store() }
  async function mutate(url: string, method: string, body?: Row) {
    const data = await api(url, method, body)
    revision++; snapshot.value = data
  }
  async function edit(body: Row) { await mutate('/comfyui/queue', 'PUT', body) }
  async function remove(ids: string[]) {
    try { await edit({ version: snapshot.value.version, delete_ids: [...new Set(ids)] }) }
    catch (e) { try { await refresh() } catch { /* 保留移除错误，不自动重试写请求 */ }; throw e }
  }
  async function control(paused: boolean) { await mutate('/comfyui/queue/control', 'PUT', { paused }) }
  async function recover(id: string, action: 'retry-download' | 'skip-unknown') { await mutate(`/comfyui/jobs/${id}/${action}`, 'POST') }
  async function preflight() { return api('/comfyui/preflight') }
  return { snapshot, loaded, error, posting, intents, jobs, signature, refresh, refreshRemote, start, stop, pending, locked, generate, clearIntent, edit, remove, control, recover, preflight }
}
export type GenerationQueue = ReturnType<typeof createGenerationQueue>
