<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import type { Api, Row } from './api'
import DramaTimeline from './DramaTimeline.vue'

const props = withDefaults(defineProps<{ api: Api, view?: string }>(), { view: 'projects' })
const emit = defineEmits<{ (e: 'view', value: string): void }>()

const projects = ref<Row[]>([])
const project = ref<Row | null>(null)
const episodes = ref<Row[]>([])
const episodeId = ref('')
const episodeDocs = ref<Row[]>([])
const projectDocs = ref<Row[]>([])
const segments = ref<Row[]>([])
const segment = ref<Row | null>(null)
const prompts = ref<Row[]>([])
const requests = ref<Row[]>([])
const roles = ref<Row[]>([])
const assets = ref<Row[]>([])
const knowledge = ref<Row[]>([])
const tab = ref('overview')
const module = ref(props.view)
const projectView = ref<'list' | 'detail' | 'storyboard'>('list')
const knowledgeTab = ref<'landing' | 'rules' | 'reference'>('landing')
const refModeTab = ref<'raw' | 'docs'>('raw')
const projectSettingsOpen = ref(false)
const projectCreateOpen = ref(false)
const docCreateOpen = ref(false)
const promptCreateOpen = ref(false)
const roleCreateOpen = ref(false)
const assetCreateOpen = ref(false)
const assetRequestsOpen = ref(false)
const sceneCatsOpen = ref(false)
const ruleCreateOpen = ref(false)
const avatars = ref<Row[]>([])
const projectRequests = ref<Row[]>([])
const requestAssetIds = ref<Record<string, string>>({})
const busy = ref(false)
const error = ref('')
const notice = ref('')

const projectName = ref('')
const episodeTitle = ref('')
const docType = ref('script')
const docTitle = ref('')
const segmentDuration = ref(5)
const segmentIntro = ref('')
const promptPid = ref('A')
const promptIntro = ref('')
const promptText = ref('')
const requestNeed = ref('')
const requestDesc = ref('')
const requestSlot = ref('Picture 1')
const requestType = ref('人物参考')
const roleName = ref('')
const roleDesc = ref('')
const assetType = ref('人物参考')
const assetName = ref('')
const assetDesc = ref('')
const knowledgeTitle = ref('')
const knowledgeBody = ref('')
const editingDoc = ref<Row | null>(null)
const docDraft = ref('')
const docView = ref<'preview' | 'edit'>('preview')
const docVersions = ref<Row[]>([])
const editingPrompt = ref<Row | null>(null)
const promptDraft = ref('')
const promptVersions = ref<Row[]>([])
const knowledgeVersions = ref<Row[]>([])
const selectedAsset = ref<Row | null>(null)
const queue = ref<Row | null>(null)
const refCookie = ref('')
const refMode = ref('single')
const refTarget = ref('')
const refCount = ref(10)
const refStart = ref(1)
const refListOnly = ref(false)
const refTasks = ref<Row[]>([])
const refEpisodes = ref<Row[]>([])
const refDetail = ref<Row | null>(null)
const summaryTitle = ref('')
const summaryType = ref('内容')
const summaryBody = ref('')
const refDraft = ref('')
const refSummaryView = ref<'preview' | 'edit'>('preview')
const docScope = ref<'episode' | 'project'>('episode')
const projectDocType = ref('')
const projectDocSearch = ref('')
const editingKnowledge = ref<Row | null>(null)
const knowledgeDraft = ref('')
const knowledgeView = ref<'preview' | 'edit'>('preview')
const editingRole = ref<Row | null>(null)
const roleEdit = ref<Row>({})
const roleLinkedAvatarId = ref('')
const roleRefOpen = ref(false)
const roleRefSearch = ref('')
const editingAsset = ref<Row | null>(null)
const assetDraft = ref('')
const projectDraft = ref<Row>({})
const scenes = ref<Row[]>([])
const sceneId = ref('')
const sceneTitle = ref('')
const sceneLocation = ref('')
const sceneCategories = ref<Row[]>([])
const newCategory = ref('')
const roleAppearance = ref('')
const roleCostume = ref('')
const roleVoiceId = ref('')
const roleRefIds = ref<string[]>([])
const assetOwner = ref('')
const assetCat1 = ref('角色定妆')
const assetUse = ref('')
const assetFilterType = ref('')
const assetFilterCat = ref('')
const assetFilterOwner = ref('')
const assetSearch = ref('')
const knowledgeKind = ref('rule')
const knowledgeType = ref('其他规则')
const knowledgeSkillId = ref('')
const knowledgeTaskSelection = ref<string[]>(['写剧本'])
const knowledgeTiming = ref('创作前必读')
const knowledgeRead = ref('full')
const knowledgeScopeSelection = ref<string[]>(['通用'])
const knowledgePriority = ref(2)
const knowledgeEdit = ref<Row>({})
const boundKnowledgeIds = ref<string[]>([])
const profiles = ref<Row[]>([])
const batchOpen = ref(false)
const batchMode = ref<'generate' | 'second'>('generate')
const batchCandidates = ref<Row[]>([])
const batchSecond = ref<Row[]>([])
const batchChecked = ref<string[]>([])
const batchSecondChecked = ref<string[]>([])
const batchError = ref('')
const refUpVideos = ref<Row[]>([])
const refUpChecked = ref<string[]>([])
const refSearch = ref('')
const refHits = ref<Row[]>([])
const refSummaryRefs = ref<Row[]>([])
const refProjectOnly = ref(false)
const refCookieConfigured = ref(false)
const refSelectedIndex = ref(-1)

const TYPE_LABELS: Record<string, string> = {
  script: '剧本', storyboard: '分镜稿', setting: '人设', world: '世界观',
  character_visual: '角色视觉', plot_plan: '剧情规划', operations: '运营',
  decision: '决策', research: '调研',
}
const TASK_OPTIONS = ['写剧本', '转分镜', '写提示词', '剪辑', '字幕拆解']
const READ_OPTIONS = [['full', '强制全文'], ['summary', '摘要'], ['chapters', '按章节读取']]
const TIMING_HELP = [
  ['创作前必读', '开始构思、写剧本、写分镜或写提示词之前读；对应任务的必读规则没读齐，写操作会被拒绝。'],
  ['执行前必读', '执行生成、改稿、导出等具体动作前读；本期暂不强制，后续给执行动作加码。'],
  ['按需参考', '不强制读取，也不默认注入；判断与当前任务相关时再读，适合长案例和精读资料。'],
  ['交付前检查', '保存版本后读，逐项核对是否漏项；同一文档 30 分钟内最多提醒 3 次。'],
] as const
const ASSET_CATEGORIES: Record<string, string[]> = {
  '人物参考': ['角色定妆'],
  '场景': [],
  '道具': ['角色道具', '剧情道具', '场景道具'],
  '声音': ['角色声音', '其他声音'],
}
const REF_STATUS: Record<string, string> = {
  queued: '排队中', running: '抓取中', completed: '成功', failed: '失败',
  rate_limited: '被限流', skipped: '已跳过', NO_SUBTITLE: '没有字幕',
  NOT_LOGGED_IN: '未登录', PAID: '付费或充电专属', PAID_REQUIRED: '付费或充电专属', RATE_LIMITED: '被限流',
  NETWORK: '网络失败',
}
const MODULE_TITLES: Record<string, string> = {
  projects: '项目', knowledge: '知识库', roles: '角色与演员', assets: '短剧素材库', integration: '外部剪辑',
}

const currentEpisode = computed(() => episodes.value.find(e => e.id === episodeId.value) || null)
const currentDocs = computed(() => episodeDocs.value)
const projectDocRows = computed(() => projectDocs.value.filter(row => !field(row, 'episode_id')))
const PRIMARY_DOC_TYPES = ['script', 'storyboard', 'setting', 'world', 'plot_plan']
const projectDocFiltered = computed(() => {
  const keyword = projectDocSearch.value.trim().toLowerCase()
  return projectDocRows.value.filter(row => {
    const type = field(row, 'type')
    const typeOk = !projectDocType.value
      || (projectDocType.value === '__other__'
        ? !PRIMARY_DOC_TYPES.includes(type) : type === projectDocType.value)
    return typeOk
      && (!keyword || [row.title, field(row, 'draft')].join(' ').toLowerCase().includes(keyword))
  })
})
const projectDocTags = computed(() => {
  const types = new Set(projectDocRows.value.map(row => field(row, 'type')).filter(Boolean))
  const tags = [{ value: '', label: '全部' }]
  for (const key of PRIMARY_DOC_TYPES) {
    if (types.has(key)) tags.push({ value: key, label: TYPE_LABELS[key] })
  }
  if ([...types].some(type => !PRIMARY_DOC_TYPES.includes(type))) {
    tags.push({ value: '__other__', label: '其他' })
  }
  return tags
})
const roleRefOptions = computed(() => {
  const keyword = roleRefSearch.value.trim().toLowerCase()
  return assets.value.filter(item => item.type === '人物参考'
    && (!keyword || String(item.name || '').toLowerCase().includes(keyword)))
})
function roleRefsLabel(ids: string[]) {
  const names = (ids || [])
    .map((id: string) => assets.value.find(item => item.id === id)?.name)
    .filter(Boolean)
  if (!names.length) return '选择参考图'
  if (names.length <= 2) return names.join('、')
  return `已选 ${names.length} 张`
}
function openRoleCreate() {
  roleCreateOpen.value = true
  roleRefOpen.value = false
  roleRefSearch.value = ''
}
function closeRoleRefMenu() {
  roleRefOpen.value = false
  roleRefSearch.value = ''
}
const primaryDocs = computed(() => {
  const script = episodeDocs.value.find(row => field(row, 'type') === 'script' && row.status === 'final')
    || episodeDocs.value.find(row => field(row, 'type') === 'script')
  const storyboard = episodeDocs.value.find(row => field(row, 'type') === 'storyboard'
    && row.status === 'active' && String(row.title || '').includes('分镜稿'))
    || episodeDocs.value.find(row => field(row, 'type') === 'storyboard' && row.status === 'active')
  return [script, storyboard].filter(Boolean) as Row[]
})
const otherEpisodeDocs = computed(() =>
  episodeDocs.value.filter(row => !primaryDocs.value.some(item => item.id === row.id)))
const docRows = computed(() => docScope.value === 'project' ? projectDocRows.value : episodeDocs.value)
const refSources = computed(() => refEpisodes.value.filter(row => !row.is_summary))
const refSummaries = computed(() => refEpisodes.value.filter(row => row.is_summary))
const pendingRequests = computed(() => requests.value.filter(r => (r.status || r.data?.status) !== 'applied'))
const moduleTitle = computed(() => MODULE_TITLES[module.value] || '项目')
const ruleKnowledge = computed(() => knowledge.value.filter(row => field(row, 'kind') === 'rule'))
const ruleSetOptions = computed(() => ruleKnowledge.value.filter(row => field(row, 'type') !== 'skill'))
const pendingProjectRequests = computed(() => projectRequests.value.filter(row => (row.status || row.data?.status) !== 'applied'))
const assetCategoryOptions = computed(() => assetType.value === '场景'
  ? sceneCategories.value.map(item => item.name) : (ASSET_CATEGORIES[assetType.value] || []))
const assetRequiresRole = computed(() => ['人物参考', '道具'].includes(assetType.value)
  || (assetType.value === '声音' && assetCat1.value === '角色声音'))
const assetOwnerFreeText = computed(() => assetType.value === '声音' && assetCat1.value === '其他声音')
const assetFilterCats = computed(() => {
  const rows = assets.value.filter(row =>
    !assetFilterType.value || field(row, 'type') === assetFilterType.value)
  const names = rows.map(row => field(row, 'cat1')).filter(Boolean) as string[]
  return [...new Set(names)]
})
const assetOwners = computed(() => {
  const names = roles.value.map(row => row.name).filter(Boolean) as string[]
  const custom = assets.value.filter(row => field(row, 'type') === '声音' && field(row, 'owner'))
    .map(row => field(row, 'owner')) as string[]
  return [...new Set([...names, ...custom])]
})
const filteredAssets = computed(() => assets.value.filter(row =>
  (!assetFilterType.value || field(row, 'type') === assetFilterType.value)
  && (!assetFilterCat.value || field(row, 'cat1') === assetFilterCat.value)
  && (!assetFilterOwner.value || field(row, 'owner') === assetFilterOwner.value)
  && (!assetSearch.value.trim() || [field(row, 'name'), field(row, 'desc'), field(row, 'owner'), field(row, 'cat1')]
    .join(' ').includes(assetSearch.value.trim()))))
const refDetailIsSubtitle = computed(() => !!refDetail.value && refDetail.value.is_summary !== true)
const totalEpisodes = computed(() => projects.value.reduce((sum, item) =>
  sum + Number(item.episode_count ?? item.episodes ?? 0), 0))
const totalSegments = computed(() => projects.value.reduce((sum, item) =>
  sum + Number(item.segment_count ?? item.segments ?? 0), 0))
const currentSegmentCount = computed(() => segments.value.length)
const currentSelectedCount = computed(() => prompts.value.filter(item => field(item, 'selected')).length)
const selectedPrompt = computed(() => prompts.value.find(item => field(item, 'selected')) || null)
const segmentRefs = computed(() => {
  const ids = new Set<string>()
  prompts.value.forEach(item => (field(item, 'refs') || []).forEach((id: string) => ids.add(id)))
  return [...ids].map(id => assetById(id)).filter(Boolean) as Row[]
})
const boundReferenceCount = computed(() => refSummaries.value.filter(item =>
  !project.value || (item as Row).bound_projects?.includes(project.value.id)).length)
const queueModeLabel = computed(() => ({
  LIVE: '直播运行中', DRAMA: '短剧生产', MAINTENANCE: '维护中', IDLE: '空闲',
} as Record<string, string>)[queue.value?.run_mode || 'IDLE'] || '空闲')
function projectProgress(row: Row) {
  const total = Number(row.segment_count ?? row.segments ?? 0)
  const selected = Number(row.selected_count ?? row.selected ?? 0)
  return total ? Math.round(selected / total * 100) : 0
}
function projectSelected(row: Row) { return Number(row.selected_count ?? row.selected ?? 0) }

function field(row: Row, key: string) { return row?.data?.[key] ?? row?.[key] }
function names(rows: Row[] | undefined, key = 'title') {
  return (rows || []).map(row => row?.[key] || '').filter(Boolean).join('、') || '无'
}
function referenceNames(rows: Row[] | undefined) {
  return (rows || []).map(item => `第${item.episode_no}集第${item.segment_no}段${item.pid}`).join('、')
}
function sceneName(id: string) {
  return scenes.value.find(item => item.id === id)?.title || '未归属'
}
function failedItems(items: Row[] | undefined) {
  return (items || []).filter(item => item.status !== 'completed' && item.status !== 'skipped').slice(0, 3)
}
function short(text: string, size = 200) { return (text || '').slice(0, size) + ((text || '').length > size ? '…' : '') }
function escapeHtml(text: string) {
  return String(text ?? '').replace(/[&<>"']/g, ch => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' } as Row
  )[ch])
}
function inlineMarkdown(text: string) {
  return text
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|[^*])\*([^*]+)\*/g, '$1<em>$2</em>')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
      '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
}
function renderMarkdown(source: string) {
  const lines = escapeHtml(source).replace(/\r\n?/g, '\n').split('\n')
  const out: string[] = []
  let code: string[] | null = null
  let list: 'ul' | 'ol' | null = null
  let paragraph: string[] = []
  const flush = () => {
    if (paragraph.length) {
      out.push('<p>' + paragraph.map(inlineMarkdown).join('<br>') + '</p>')
      paragraph = []
    }
  }
  const closeList = () => {
    if (list) { out.push(`</${list}>`); list = null }
  }
  const cells = (line: string) => line.replace(/^\s*\|/, '').replace(/\|\s*$/, '')
    .split('|').map(item => item.trim())
  for (let index = 0; index < lines.length; index++) {
    const line = lines[index]
    if (code !== null) {
      if (/^\s*```/.test(line)) {
        out.push('<pre><code>' + code.join('\n') + '</code></pre>')
        code = null
      } else {
        code.push(line)
      }
      continue
    }
    if (/^\s*```/.test(line)) { flush(); closeList(); code = []; continue }
    if (!line.trim()) { flush(); closeList(); continue }
    const heading = line.match(/^(#{1,6})\s+(.*)$/)
    if (heading) {
      flush(); closeList()
      const level = heading[1].length
      out.push(`<h${level}>${inlineMarkdown(heading[2])}</h${level}>`)
      continue
    }
    if (/^\s*(---+|\*\*\*+|___+)\s*$/.test(line)) { flush(); closeList(); out.push('<hr>'); continue }
    if (/^\s*>\s?/.test(line)) {
      flush(); closeList()
      out.push('<blockquote>' + inlineMarkdown(line.replace(/^\s*>\s?/, '')) + '</blockquote>')
      continue
    }
    const unordered = line.match(/^\s*[-*+]\s+(.*)$/)
    if (unordered) {
      flush()
      if (list !== 'ul') { closeList(); out.push('<ul>'); list = 'ul' }
      out.push('<li>' + inlineMarkdown(unordered[1]) + '</li>')
      continue
    }
    const ordered = line.match(/^\s*\d+\.\s+(.*)$/)
    if (ordered) {
      flush()
      if (list !== 'ol') { closeList(); out.push('<ol>'); list = 'ol' }
      out.push('<li>' + inlineMarkdown(ordered[1]) + '</li>')
      continue
    }
    if (line.includes('|') && index + 1 < lines.length
        && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[index + 1]) && lines[index + 1].includes('-')) {
      flush(); closeList()
      out.push('<table><thead><tr>' + cells(line)
        .map(item => `<th>${inlineMarkdown(item)}</th>`).join('') + '</tr></thead><tbody>')
      index += 2
      while (index < lines.length && lines[index].includes('|') && lines[index].trim()) {
        out.push('<tr>' + cells(lines[index])
          .map(item => `<td>${inlineMarkdown(item)}</td>`).join('') + '</tr>')
        index++
      }
      out.push('</tbody></table>')
      index--
      continue
    }
    paragraph.push(line.trim())
  }
  if (code !== null) out.push('<pre><code>' + code.join('\n') + '</code></pre>')
  flush(); closeList()
  return out.join('')
}
function typeLabel(type: string) { return TYPE_LABELS[type] || type || '文档' }
function videoAssetId(row: Row) {
  return field(row, 'video_asset_id') || (field(row, 'videos') || []).slice(-1)[0]?.asset_id || ''
}
function videoCount(row: Row) {
  const videos = field(row, 'videos')
  return Array.isArray(videos) ? videos.length : 0
}
function assetById(id: string) { return assets.value.find(item => item.id === id) }
function promptRefs(row: Row) {
  return (field(row, 'refs') || []).map((id: string) => assetById(id)).filter(Boolean) as Row[]
}
function assetFileUrl(id: string) { return '/api/drama/assets/' + id + '/file' }
function statusLabel(status: string) { return REF_STATUS[status] || status || '' }
function readLabel(value: string) {
  return value === 'summary' ? '摘要' : value === 'chapters' ? '按章节读取' : '强制全文'
}
function scopeLabel(values: string[] | undefined) {
  const list = values || []
  if (!list.length) return '通用'
  return list.map(item => item === '通用' ? '通用'
    : (projects.value.find(project => project.id === item)?.name || item)).join('、')
}
function srtTime(seconds: number) {
  const value = Math.max(0, Number(seconds) || 0)
  const hour = Math.floor(value / 3600)
  const minute = Math.floor((value % 3600) / 60)
  const second = Math.floor(value % 60)
  const ms = Math.round((value - Math.floor(value)) * 1000)
  return [hour, minute, second].map(item => String(item).padStart(2, '0')).join(':')
    + ',' + String(ms).padStart(3, '0')
}
function bilibiliAt(seconds: number) {
  const url = refDetail.value?.source?.url || ''
  if (!url) return ''
  return url + (url.includes('?') ? '&' : '?') + 't=' + Math.floor(Number(seconds) || 0)
}
function downloadText(filename: string, content: string) {
  const blob = new Blob([content], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url; link.download = filename
  document.body.appendChild(link); link.click(); link.remove()
  URL.revokeObjectURL(url)
}
function exportSubtitles(kind: 'txt' | 'srt') {
  const segments = refDetail.value?.segments || []
  const title = String(refDetail.value?.title || '字幕').replace(/[\\/:*?"<>|]/g, '_')
  if (kind === 'txt') {
    downloadText(title + '.txt', segments.map((line: Row) => line.text || '').join('\n'))
    return
  }
  const body = segments.map((line: Row, index: number) =>
    `${index + 1}\n${srtTime(line.start)} --> ${srtTime(line.end)}\n${line.text || ''}\n`).join('\n')
  downloadText(title + '.srt', body)
}
function versionDate(value: unknown) {
  return String(value || '').slice(0, 10)
}
function refKey(ref: unknown) {
  if (typeof ref === 'string') return ref
  const row = ref as Row
  return String(row?.knowledge_id || row?.id || '')
}
function refTitle(ref: unknown) {
  const id = refKey(ref)
  return refEpisodes.value.find(item => item.id === id)?.title || id
}
function refTimeRange(ref: unknown) {
  const row = ref as Row
  if (row?.start === undefined || row?.end === undefined) return '整篇'
  return `${Number(row.start).toFixed(1)}s - ${Number(row.end).toFixed(1)}s`
}
function refQuote(ref: unknown) { return String((ref as Row)?.quote || '') }
function hasSourceRef(id: string) {
  return refSummaryRefs.value.some(item => refKey(item) === id)
}
function toggleSourceRef(id: string) {
  const index = refSummaryRefs.value.findIndex(item => refKey(item) === id)
  if (index >= 0) refSummaryRefs.value.splice(index, 1)
  else refSummaryRefs.value.push({ knowledge_id: id })
}
function removeSummaryRef(index: number) { refSummaryRefs.value.splice(index, 1) }
function addSentenceRef(line: Row) {
  if (!refDetail.value) return
  const id = refDetail.value.id
  const exists = refSummaryRefs.value.some(item => refKey(item) === id
    && Number((item as Row).start) === Number(line.start))
  refSelectedIndex.value = Number(line.start)
  if (exists) return
  refSummaryRefs.value.push({
    knowledge_id: id, start: line.start, end: line.end,
    quote: String(line.text || '').slice(0, 60),
  })
}
async function saveRefCookie() {
  if (!refCookie.value.trim()) return
  const data = await call('/reference/cookie', 'PUT', { cookie: refCookie.value.trim() })
  if (data) {
    refCookieConfigured.value = Boolean(data.configured)
    refCookie.value = ''
    notice.value = 'Cookie 已加密保存在本机'
  }
}
async function clearRefCookie() {
  const data = await call('/reference/cookie', 'DELETE')
  if (data) { refCookieConfigured.value = false; notice.value = '已清除本机 Cookie' }
}
async function regenerateSummary() {
  const row = refDetail.value
  if (!row || refDetailIsSubtitle.value) return
  if (!window.confirm('重新生成会先保存当前版本，再等待 Agent 写回新正文。')) return
  const result = await call('/reference/summaries/' + row.id + '/regenerate', 'POST', {})
  if (result) {
    await openRefEpisode(row)
    notice.value = `旧版本已保存为 v${result.version_no}，等待 Agent 写回新正文`
  }
}
async function deleteRefEpisode() {
  const row = refDetail.value
  if (!row || !refDetailIsSubtitle.value) return
  if (!window.confirm('删除这篇原始字幕？已绑定项目时需要先解绑。')) return
  const result = await call('/reference/episodes/' + row.id, 'DELETE', { version: row.version })
  if (result) { refDetail.value = null; await loadReference(); notice.value = '原始字幕已删除' }
}
async function rebuildTimeline() {
  const row = refDetail.value
  if (!row) return
  const result = await call('/reference/episodes/' + row.id + '/rebuild-timeline', 'POST', {})
  if (result) {
    refDetail.value = { ...row, segments: result.segments }
    notice.value = '已从保存的 SRT 补齐时间轴'
  }
}

async function refetchRefEpisode() {
  const row = refDetail.value
  if (!row || !refDetailIsSubtitle.value) return
  if (!window.confirm('按原视频地址重新抓取？成功后旧字幕会被替换。')) return
  const result = await call('/reference/episodes/' + row.id + '/refetch', 'POST',
    { cookie: refCookie.value })
  if (result) { refDetail.value = null; await loadReference(); notice.value = '已提交重新抓取' }
}

async function applyView(next: string) {
  module.value = next
  if (next === 'projects') {
    projectView.value = 'list'
    project.value = null
    episodes.value = []
    return
  }
  if (!project.value && projects.value[0]) await openProject(projects.value[0])
  if (next === 'knowledge') await loadReference()
  if (next === 'integration' && project.value && !episodeId.value && episodes.value[0]) {
    await selectEpisode(episodes.value[0].id)
  }
  if (next === 'assets' && project.value) await loadProjectRequests()
}
async function onModuleProjectChange(event: Event) {
  const id = (event.target as HTMLSelectElement).value
  const row = projects.value.find(item => item.id === id)
  if (!row) return
  await openProject(row)
  if (module.value === 'integration' && episodes.value[0]) await selectEpisode(episodes.value[0].id)
  if (module.value === 'assets') await loadProjectRequests()
}
async function onModuleEpisodeChange(event: Event) {
  const id = (event.target as HTMLSelectElement).value
  if (id) await selectEpisode(id)
}
function openStoryboard() { projectView.value = 'storyboard' }
function backToProject() { projectView.value = 'detail' }
function backToProjects() { project.value = null; episodes.value = []; projectView.value = 'list' }
function onAssetTypeChange() {
  assetCat1.value = assetType.value === '人物参考' ? '角色定妆' : ''
  assetOwner.value = ''
}
function onAssetCategoryChange() {
  if (!assetRequiresRole.value) assetOwner.value = ''
}
function roleAvatarName(id: string) {
  return avatars.value.find(item => item.id === id)?.name || ''
}
function onProjectChange(event: Event) {
  const id = (event.target as HTMLSelectElement).value
  const row = projects.value.find(item => item.id === id)
  if (row) openProject(row)
}

async function call(path: string, method = 'GET', data?: any) {
  busy.value = true; error.value = ''; notice.value = ''
  try {
    const result = await props.api('/drama' + path, method, data)
    if (result && typeof result === 'object' && 'data' in result) return result.data
    return result
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
    return null
  } finally { busy.value = false }
}

async function loadProjects() {
  const data = await call('/projects')
  if (Array.isArray(data)) projects.value = data
}

async function openProject(row: Row) {
  project.value = row
  const detail = await call('/projects/' + row.id)
  const current = detail || row
  project.value = current
  projectDraft.value = {
    ...current,
    default_roles: [...(field(current, 'default_roles') || [])],
    rule_set: [...(field(current, 'rule_set') || [])],
  }
  episodes.value = detail?.episodes || []
  projectDocs.value = detail?.documents || []
  tab.value = 'overview'
  projectView.value = 'detail'
  if (episodes.value[0]) await selectEpisode(episodes.value[0].id)
  await loadProjectExtras()
  await loadReference()
  await loadQueue()
  await loadProjectRequests()
}

async function loadProjectExtras() {
  if (!project.value) return
  roles.value = await call('/projects/' + project.value.id + '/roles') || []
  assets.value = await call('/projects/' + project.value.id + '/assets') || []
  knowledge.value = await call('/knowledge') || []
  sceneCategories.value = await call('/projects/' + project.value.id + '/scene-categories') || []
  profiles.value = await call('/workflow-profiles') || []
  const avatarRows = await props.api('/avatars')
  avatars.value = Array.isArray(avatarRows) ? avatarRows : []
  const bound = await call('/knowledge?project_id=' + project.value.id) || []
  boundKnowledgeIds.value = bound.map((item: Row) => item.id)
}
async function loadProjectRequests() {
  if (!project.value) return
  projectRequests.value = await call('/projects/' + project.value.id + '/asset-requests') || []
}

async function reloadDocs() {
  if (project.value) {
    const detail = await call('/projects/' + project.value.id)
    if (detail) {
      project.value = detail
      episodes.value = detail.episodes || []
      projectDocs.value = detail.documents || []
    }
  }
  if (episodeId.value) episodeDocs.value = await call('/episodes/' + episodeId.value + '/documents') || []
}

async function selectEpisode(id: string) {
  episodeId.value = id
  episodeDocs.value = await call('/episodes/' + id + '/documents') || []
  scenes.value = await call('/episodes/' + id + '/scenes') || []
  segments.value = await call('/episodes/' + id + '/segments') || []
  if (!scenes.value.some(item => item.id === sceneId.value)) {
    sceneId.value = scenes.value[0]?.id || ''
  }
  segment.value = null; prompts.value = []; requests.value = []
  if (segments.value[0]) await selectSegment(segments.value[0])
}

async function selectSegment(row: Row) {
  segment.value = row
  prompts.value = await call('/segments/' + row.id + '/prompts') || []
  requests.value = await call('/segments/' + row.id + '/asset-requests') || []
}

async function refreshAll() {
  if (!project.value) return
  if (episodeId.value) await selectEpisode(episodeId.value)
  await loadProjectExtras()
  await loadProjectRequests()
  await loadQueue()
  await loadReference()
}

async function createProject() {
  if (!projectName.value.trim()) return
  const row = await call('/projects', 'POST', { name: projectName.value.trim() })
  if (row) { projectName.value = ''; projectCreateOpen.value = false; await loadProjects(); notice.value = '项目已创建' }
}

async function createEpisode() {
  if (!project.value) return
  const row = await call('/projects/' + project.value.id + '/episodes', 'POST', {
    title: episodeTitle.value.trim() || undefined,
  })
  if (row) { episodeTitle.value = ''; await openProject(project.value); notice.value = '集已创建' }
}

async function createDocument() {
  if (!project.value) return
  if (docScope.value === 'episode' && !episodeId.value) return
  const row = await call('/documents', 'POST', {
    project_id: project.value.id,
    episode_id: docScope.value === 'episode' ? episodeId.value : '',
    type: docType.value, title: docTitle.value.trim() || '未命名文档', draft: '',
  })
  if (row) {
    docTitle.value = ''
    docCreateOpen.value = false
    await reloadDocs()
    notice.value = docScope.value === 'episode' ? '本集文档已创建' : '项目文档已创建'
  }
}

async function editDoc(row: Row) {
  editingDoc.value = row
  docDraft.value = field(row, 'draft') || ''
  docView.value = 'preview'
  docVersions.value = []
  const data = await call('/documents/' + row.id + '/revisions')
  if (Array.isArray(data?.revisions)) docVersions.value = data.revisions
}

async function restoreDoc(version: Row) {
  const row = editingDoc.value
  if (!row) return
  if (!window.confirm(`恢复 v${version.v}？当前草稿会先作为历史版本保留。`)) return
  const result = await call('/documents/' + row.id + '/restore', 'POST',
    { version: row.version, v: version.v })
  if (result) {
    docDraft.value = field(result, 'draft') || ''
    await editDoc(result)
    await reloadDocs()
    notice.value = `已恢复到 v${version.v}`
  }
}

async function saveDocDraft() {
  const row = editingDoc.value
  if (!row) return
  const result = await call('/documents/' + row.id, 'PUT', {
    version: row.version, revision: field(row, 'revision'), content: docDraft.value,
  })
  if (result) {
    editingDoc.value = null
    await reloadDocs()
    notice.value = '草稿已保存'
  }
}

async function saveDocVersion() {
  const row = editingDoc.value
  if (!row) return
  const result = await call('/documents/' + row.id + '/save', 'POST', { version: row.version })
  if (result) {
    editingDoc.value = null
    await reloadDocs()
    notice.value = '已生成历史版本'
  }
}

async function createSegment() {
  if (!episodeId.value) return
  const row = await call('/episodes/' + episodeId.value + '/segments', 'POST', {
    duration: Number(segmentDuration.value), intro: segmentIntro.value.trim(),
  })
  if (row) { segmentIntro.value = ''; segments.value = await call('/episodes/' + episodeId.value + '/segments') || []; notice.value = '分镜段已创建' }
}

async function createPrompt() {
  if (!segment.value) return
  const row = await call('/segments/' + segment.value.id + '/prompts', 'POST', {
    pid: promptPid.value.trim() || undefined, intro: promptIntro.value.trim(),
    prompt: promptText.value,
  })
  if (row) {
    promptIntro.value = ''; promptText.value = ''; promptCreateOpen.value = false
    prompts.value = await call('/segments/' + segment.value.id + '/prompts') || []
    notice.value = '提示词已创建'
  }
}

async function selectPrompt(row: Row) {
  if (!segment.value) return
  const result = await call('/segments/' + segment.value.id + '/select-prompt', 'POST', { pid: field(row, 'pid') })
  if (result) { prompts.value = await call('/segments/' + segment.value.id + '/prompts') || []; notice.value = '已选中提示词' }
}

async function editPrompt(row: Row) {
  editingPrompt.value = row
  promptDraft.value = field(row, 'prompt') || ''
  promptVersions.value = []
  const data = await call('/prompts/' + row.id + '/revisions')
  if (Array.isArray(data?.revisions)) promptVersions.value = data.revisions
}

async function savePrompt() {
  const row = editingPrompt.value
  if (!row) return
  const result = await call('/prompts/' + row.id, 'PUT', {
    version: row.version, revision: field(row, 'revision'), prompt: promptDraft.value,
  })
  if (result) {
    await editPrompt(result)
    prompts.value = await call('/segments/' + segment.value?.id + '/prompts') || []
    notice.value = '提示词已保存，旧正文进入历史版本'
  }
}

async function restorePrompt(version: Row) {
  const row = editingPrompt.value
  if (!row) return
  if (!window.confirm(`恢复提示词 v${version.v}？当前正文会先作为历史版本保留。`)) return
  const result = await call('/prompts/' + row.id + '/restore', 'POST',
    { version: row.version, v: version.v })
  if (result) {
    promptDraft.value = field(result, 'prompt') || ''
    await editPrompt(result)
    prompts.value = await call('/segments/' + segment.value?.id + '/prompts') || []
    notice.value = `已恢复到 v${version.v}`
  }
}

async function createRequest() {
  if (!segment.value) return
  const row = await call('/segments/' + segment.value.id + '/asset-requests', 'POST', {
    slot: requestSlot.value, type: requestType.value,
    need: requestNeed.value.trim(), desc: requestDesc.value.trim(),
    prompt_ids: prompts.value.map(p => field(p, 'pid')),
    segment_ids: [segment.value.id],
  })
  if (row) {
    requestNeed.value = ''; requestDesc.value = ''
    requests.value = await call('/segments/' + segment.value.id + '/asset-requests') || []
    notice.value = '素材需求已创建'
  }
}

async function bindRequest(row: Row) {
  if (!selectedAsset.value) return
  const result = await call('/asset-requests/' + row.id + '/bind', 'POST', { asset_id: selectedAsset.value.id })
  if (result) { requests.value = await call('/segments/' + segment.value?.id + '/asset-requests') || []; notice.value = '素材已绑定' }
}

async function applyRequest(row: Row) {
  const result = await call('/asset-requests/' + row.id + '/apply', 'POST', {})
  if (result) { requests.value = await call('/segments/' + segment.value?.id + '/asset-requests') || []; notice.value = '已应用到提示词' }
}

async function openKnowledge(row: Row) {
  editingKnowledge.value = row
  knowledgeDraft.value = field(row, 'body') || ''
  knowledgeView.value = 'preview'
  knowledgeEdit.value = {
    title: field(row, 'title') || '',
    type: field(row, 'type') || '其他规则',
    skill_id: field(row, 'skill_id') || '',
    tasks: [...(field(row, 'tasks') || [])],
    timing: field(row, 'timing') || '创作前必读',
    read: field(row, 'read') || 'full',
    scope: (field(row, 'scope') || []).map((value: string) => value === '通用' ? value
      : (projects.value.find(project => project.name === value)?.id || value)),
    priority: field(row, 'priority') || 2,
  }
  knowledgeVersions.value = []
  const revisions = await call('/knowledge/' + row.id + '/revisions')
  if (Array.isArray(revisions?.revisions)) knowledgeVersions.value = revisions.revisions
}

async function restoreKnowledge(version: Row) {
  const row = editingKnowledge.value
  if (!row) return
  if (!window.confirm(`恢复 v${version.v}？标题、正文、适用范围会一起回退。`)) return
  const result = await call('/knowledge/' + row.id + '/restore', 'POST',
    { version: row.version, v: version.v })
  if (result) {
    knowledge.value = await call('/knowledge') || []
    const fresh = knowledge.value.find(item => item.id === row.id) || result
    await openKnowledge(fresh)
    notice.value = `已恢复到 v${version.v}`
  }
}

async function deleteKnowledge() {
  const row = editingKnowledge.value
  if (!row) return
  if (!window.confirm(`删除知识条目“${row.title}”？已绑定项目时会被拒绝。`)) return
  const result = await call('/knowledge/' + row.id, 'DELETE', { version: row.version })
  if (result) {
    editingKnowledge.value = null
    knowledge.value = await call('/knowledge') || []
    notice.value = '知识条目已删除'
  }
}

async function saveKnowledge() {
  const row = editingKnowledge.value
  if (!row) return
  const result = await call('/knowledge/' + row.id, 'PUT', {
    version: row.version, revision: field(row, 'revision') || 1,
    title: knowledgeEdit.value.title,
    body: knowledgeDraft.value,
    tasks: [...(knowledgeEdit.value.tasks || [])],
    timing: knowledgeEdit.value.timing,
    read: knowledgeEdit.value.read,
    scope: [...(knowledgeEdit.value.scope || [])],
    priority: Number(knowledgeEdit.value.priority || 2),
    type: knowledgeEdit.value.type || '其他规则',
    skill_id: knowledgeEdit.value.type === 'skill' ? (knowledgeEdit.value.skill_id || '') : '',
    save: true,
  })
  if (result) {
    knowledge.value = await call('/knowledge') || []
    editingKnowledge.value = null
    notice.value = '知识条目已保存并生成历史版本'
  }
}

function openRole(row: Row) {
  editingRole.value = row
  roleRefOpen.value = false
  roleRefSearch.value = ''
  roleEdit.value = {
    desc: field(row, 'desc') || '',
    appearance: field(row, 'appearance') || '',
    costume: field(row, 'costume') || '',
    voice_id: field(row, 'voice_id') || '',
    linked_avatar_id: field(row, 'linked_avatar_id') || '',
    ref_images: [...(field(row, 'ref_images') || [])],
  }
}

async function saveRole() {
  const row = editingRole.value
  if (!row) return
  const result = await call('/roles/' + row.id, 'PUT', {
    version: row.version,
    desc: roleEdit.value.desc,
    appearance: roleEdit.value.appearance,
    costume: roleEdit.value.costume,
    voice_id: roleEdit.value.voice_id,
    linked_avatar_id: roleEdit.value.linked_avatar_id,
    ref_images: [...(roleEdit.value.ref_images || [])],
  })
  if (result) {
    editingRole.value = null
    roles.value = await call('/projects/' + project.value?.id + '/roles') || []
    notice.value = '角色已保存'
  }
}

async function promoteRole(row: Row) {
  if (field(row, 'linked_avatar_id')) return
  if (!window.confirm('把角色“' + row.name + '”提升为数字人？会新建一个直播数字人档案并建立关联。')) return
  const avatar = await props.api('/avatars', 'POST', { name: row.name })
  if (!avatar) return
  const result = await call('/roles/' + row.id, 'PUT', {
    version: row.version, linked_avatar_id: avatar.id,
  })
  if (result) {
    roles.value = await call('/projects/' + project.value?.id + '/roles') || []
    const avatarRows = await props.api('/avatars')
    avatars.value = Array.isArray(avatarRows) ? avatarRows : []
    notice.value = '已提升为数字人并建立关联'
  }
}

function openAsset(row: Row) {
  editingAsset.value = row
  assetDraft.value = field(row, 'desc') || ''
}

async function saveAsset() {
  const row = editingAsset.value
  if (!row) return
  const result = await call('/assets/' + row.id, 'PUT', {
    version: row.version, desc: assetDraft.value,
  })
  if (result) {
    editingAsset.value = null
    assets.value = await call('/projects/' + project.value?.id + '/assets') || []
    notice.value = '素材说明已保存'
  }
}

async function deleteAsset() {
  const row = editingAsset.value
  if (!row) return
  if (!window.confirm('删除素材“' + row.name + '”？被提示词引用时将无法删除。')) return
  const result = await call('/assets/' + row.id, 'DELETE', { version: row.version })
  if (result) {
    editingAsset.value = null
    assets.value = await call('/projects/' + project.value?.id + '/assets') || []
    notice.value = '素材已删除'
  }
}

function openAssetFile(assetId: string) {
  if (assetId) window.open('/api/drama/assets/' + assetId + '/file', '_blank')
}

async function saveProjectFields() {
  if (!project.value) return
  const result = await call('/projects/' + project.value.id, 'PUT', {
    version: project.value.version,
    name: projectDraft.value.name,
    intro: projectDraft.value.intro ?? projectDraft.value.desc,
    format: projectDraft.value.format,
    target_duration: projectDraft.value.target_duration,
    style: projectDraft.value.style,
    default_roles: [...(projectDraft.value.default_roles || [])],
    rule_set: [...(projectDraft.value.rule_set || [])],
  })
  if (result) { project.value = { ...project.value, ...result }; projectSettingsOpen.value = false; notice.value = '项目资料已保存' }
}

async function createScene() {
  if (!episodeId.value) return
  const row = await call('/episodes/' + episodeId.value + '/scenes', 'POST',
    { title: sceneTitle.value.trim(), location: sceneLocation.value.trim() })
  if (row) {
    sceneTitle.value = ''; sceneLocation.value = ''
    scenes.value = await call('/episodes/' + episodeId.value + '/scenes') || []
    sceneId.value = row.id
    notice.value = '场已创建'
  }
}

async function assignScene() {
  if (!segment.value) return
  const result = await call('/segments/' + segment.value.id, 'PUT',
    { version: segment.value.version, scene_id: sceneId.value })
  if (result) {
    segment.value = result
    segments.value = await call('/episodes/' + episodeId.value + '/segments') || []
    notice.value = '分镜段所属场已更新'
  }
}

async function assignProfile() {
  if (!segment.value) return
  const result = await call('/segments/' + segment.value.id, 'PUT',
    { version: segment.value.version, workflow_profile_id: segment.value.workflow_profile_id || '' })
  if (result) { segment.value = result; notice.value = '工作流档案已更新' }
}

async function createSceneCategory() {
  if (!project.value || !newCategory.value.trim()) return
  const row = await call('/projects/' + project.value.id + '/scene-categories', 'POST',
    { name: newCategory.value.trim() })
  if (row) {
    newCategory.value = ''
    sceneCategories.value = await call('/projects/' + project.value.id + '/scene-categories') || []
  }
}

async function renameSceneCategory(row: Row) {
  if (!project.value) return
  const name = window.prompt('场景大类名称', row.name)
  if (!name || name === row.name) return
  await call('/scene-categories/' + row.id, 'PUT', { version: row.version, name })
  sceneCategories.value = await call('/projects/' + project.value.id + '/scene-categories') || []
}

async function removeSceneCategory(row: Row) {
  if (!project.value) return
  if (!window.confirm('删除场景大类“' + row.name + '”？已有素材说明不受影响。')) return
  await call('/scene-categories/' + row.id, 'DELETE')
  sceneCategories.value = await call('/projects/' + project.value.id + '/scene-categories') || []
}

async function createRoleFull() {
  if (!project.value || !roleName.value.trim()) return
  const row = await call('/projects/' + project.value.id + '/roles', 'POST', {
    name: roleName.value.trim(), desc: roleDesc.value,
    appearance: roleAppearance.value, costume: roleCostume.value,
    voice_id: roleVoiceId.value, ref_images: [...roleRefIds.value],
    linked_avatar_id: roleLinkedAvatarId.value,
  })
  if (row) {
    roleName.value = ''; roleDesc.value = ''; roleAppearance.value = ''
    roleCostume.value = ''; roleVoiceId.value = ''; roleRefIds.value = []
    roleLinkedAvatarId.value = ''
    roleCreateOpen.value = false
    roles.value = await call('/projects/' + project.value.id + '/roles') || []
    notice.value = '角色已创建'
  }
}

function toggleRef(value: string, list: string[]) {
  const index = list.indexOf(value)
  if (index >= 0) list.splice(index, 1)
  else list.push(value)
}

async function createAssetFull() {
  if (!project.value || !assetName.value.trim()) return
  const category = assetType.value === '人物参考' ? '角色定妆' : assetCat1.value
  if (!assetDesc.value.trim()) { error.value = '素材必须填写文字说明'; return }
  if (!category) { error.value = '请先选择素材分类'; return }
  if (assetRequiresRole.value && !assetOwner.value.trim()) { error.value = '请选择所属角色'; return }
  const owner = assetType.value === '场景' ? '' : assetOwner.value.trim()
  const row = await call('/projects/' + project.value.id + '/assets', 'POST', {
    type: assetType.value, name: assetName.value.trim(), desc: assetDesc.value,
    owner, cat1: category, use: assetUse.value,
  })
  if (row) {
    assetName.value = ''; assetDesc.value = ''; assetOwner.value = ''
    assetCat1.value = ''; assetUse.value = ''
    assetCreateOpen.value = false
    assets.value = await call('/projects/' + project.value.id + '/assets') || []
    notice.value = '素材已创建'
  }
}
async function bindProjectRequest(row: Row) {
  const assetId = requestAssetIds.value[row.id]
  if (!assetId) { error.value = '请先选择要绑定的素材'; return }
  const result = await call('/asset-requests/' + row.id + '/bind', 'POST', { asset_id: assetId })
  if (result) { await loadProjectRequests(); notice.value = '素材已绑定到需求' }
}
async function applyProjectRequest(row: Row) {
  const result = await call('/asset-requests/' + row.id + '/apply', 'POST', {})
  if (result) { await loadProjectRequests(); notice.value = '素材已应用到提示词' }
}

async function createKnowledgeFull() {
  if (!knowledgeTitle.value.trim()) return
  const payload: Row = {
    kind: knowledgeKind.value, title: knowledgeTitle.value.trim(), body: knowledgeBody.value,
    tasks: [...knowledgeTaskSelection.value],
    timing: knowledgeTiming.value,
    read: knowledgeRead.value,
    scope: [...knowledgeScopeSelection.value],
    priority: knowledgePriority.value,
  }
  if (knowledgeKind.value === 'rule') {
    payload.type = knowledgeType.value
    if (knowledgeType.value === 'skill' && knowledgeSkillId.value.trim()) {
      payload.skill_id = knowledgeSkillId.value.trim()
    }
  }
  const row = await call('/knowledge', 'POST', payload)
  if (row) {
    knowledgeTitle.value = ''; knowledgeBody.value = ''; ruleCreateOpen.value = false
    knowledgeType.value = '其他规则'; knowledgeSkillId.value = ''
    knowledge.value = await call('/knowledge') || []
    notice.value = '知识条目已创建'
  }
}

async function toggleBinding(row: Row) {
  if (!project.value) return
  if (boundKnowledgeIds.value.includes(row.id)) {
    await call('/projects/' + project.value.id + '/bindings/' + row.id, 'DELETE')
    notice.value = '已取消项目绑定'
  } else {
    await call('/projects/' + project.value.id + '/bindings', 'POST', { knowledge_id: row.id })
    notice.value = '已绑定到当前项目'
  }
  const bound = await call('/knowledge?project_id=' + project.value.id) || []
  boundKnowledgeIds.value = bound.map((item: Row) => item.id)
}

async function listUpVideos() {
  const data = await call('/reference/up-videos', 'POST', {
    target: refTarget.value.trim(), count: Number(refCount.value), cookie: refCookie.value,
  })
  if (data) { refUpVideos.value = data.videos || []; refUpChecked.value = []; notice.value = '已列出投稿，请勾选后抓取' }
}

async function fetchSelectedUp() {
  if (!refUpChecked.value.length) return
  const result = await call('/reference/fetch-selected', 'POST',
    { cookie: refCookie.value, bvids: [...refUpChecked.value] })
  if (result) { notice.value = `已提交 ${result.tasks.length} 条抓取任务`; await loadReference() }
}

async function retryTaskItem(task: Row, item: Row) {
  const result = await call('/reference/tasks/' + task.id + '/retry', 'POST',
    { cookie: refCookie.value, bvid: item.bvid })
  if (result) { notice.value = '已提交单条重试'; await loadReference() }
}

async function searchReferenceWithQuery() {
  if (!refDetail.value || !refSearch.value.trim()) return
  const result = await call('/reference/episodes/' + refDetail.value.id + '/search?q=' +
    encodeURIComponent(refSearch.value.trim()))
  if (result) { refHits.value = result.hits || [] }
}

async function loadReferenceFiltered() {
  const path = refProjectOnly.value && project.value
    ? '/reference/episodes?project_id=' + project.value.id : '/reference/episodes'
  const episodes = await call(path)
  if (Array.isArray(episodes)) refEpisodes.value = episodes
}

async function saveReferenceBody() {
  const row = refDetail.value
  if (!row) return
  const path = field(row, 'type') === '内容'
    ? '/reference/episodes/' + row.id : '/reference/summaries/' + row.id
  const result = await call(path, 'PUT', { body: refDraft.value })
  if (result) {
    refDetail.value = { ...row, ...result }
    await loadReference()
    notice.value = '参考正文已保存'
  }
}

async function openBatch(mode: 'generate' | 'second' = 'generate') {
  if (!episodeId.value) return
  batchError.value = ''
  batchMode.value = mode
  const data = await call('/episodes/' + episodeId.value + '/generation-candidates')
  batchCandidates.value = (data?.prompts || []).filter((item: Row) => !item.has_video)
  batchSecond.value = data?.second_pass || []
  batchChecked.value = []
  batchSecondChecked.value = []
  batchOpen.value = true
}

async function submitBatch() {
  if (!episodeId.value || !batchChecked.value.length) { batchError.value = '请先勾选要生成的提示词'; return }
  const result = await call('/episodes/' + episodeId.value + '/generate-batch', 'POST',
    { prompt_ids: batchChecked.value })
  if (result) {
    batchOpen.value = false
    notice.value = `已提交 ${result.submitted.length} 条提示词` +
      (result.skipped.length ? `，跳过 ${result.skipped.length} 条` : '')
    await loadQueue(true)
  }
}

async function submitSecondPass() {
  if (!episodeId.value) return
  if (!batchSecondChecked.value.length) { batchError.value = '请先勾选要二采的镜头'; return }
  const segmentIds = batchSecond.value
    .filter(item => batchSecondChecked.value.includes(item.segment_id))
    .map(item => item.segment_id)
  const result = await call('/episodes/' + episodeId.value + '/second-pass-batch', 'POST',
    { segment_ids: segmentIds })
  if (result) {
    batchOpen.value = false
    notice.value = `已提交 ${result.submitted.length} 个二采任务` +
      (result.skipped.length ? `，跳过 ${result.skipped.length} 个` : '')
    await loadQueue(true)
  }
}

async function generatePrompt(row: Row) {
  if (!segment.value) return
  const job = await call('/segments/' + segment.value.id + '/generate', 'POST', { prompt_id: row.id })
  if (job) { notice.value = '已加入生成队列；进度和失败原因在右上角“视频生成队列”的短剧最近结果里'; await loadQueue(true) }
}

async function generateSelected() {
  if (!segment.value) return
  const job = await call('/segments/' + segment.value.id + '/generate', 'POST', {})
  if (job) { notice.value = '已加入生成队列'; await loadQueue(true) }
}

async function loadQueue(sync = false) {
  const data = await call('/queue')
  if (data) queue.value = data
  if (sync && segment.value) {
    prompts.value = await call('/segments/' + segment.value.id + '/prompts') || []
    requests.value = await call('/segments/' + segment.value.id + '/asset-requests') || []
  }
}

async function loadReference() {
  const [tasks, episodes, cookie] = await Promise.all([
    call('/reference/tasks'), call('/reference/episodes'), call('/reference/cookie'),
  ])
  if (Array.isArray(tasks)) refTasks.value = tasks
  if (Array.isArray(episodes)) refEpisodes.value = episodes
  if (cookie) refCookieConfigured.value = Boolean(cookie.configured)
}

async function startReference() {
  if (!refTarget.value.trim()) return
  const task = await call('/reference/tasks', 'POST', {
    mode: refMode.value, target: refTarget.value.trim(), cookie: refCookie.value,
    count: Number(refCount.value), start: Number(refStart.value), list_only: refListOnly.value,
  })
  if (task) { notice.value = '抓取任务已提交'; await loadReference() }
}

async function openRefEpisode(row: Row) {
  const detail = await call('/reference/episodes/' + row.id)
  refDetail.value = detail || row
  summaryTitle.value = row.title || ''
  summaryType.value = row.type || '内容'
  summaryBody.value = field(detail || row, 'body') || ''
  refDraft.value = field(detail || row, 'body') || ''
  refSummaryView.value = 'preview'
  refSummaryRefs.value = [...(field(detail || row, 'source_refs') || [])]
  refHits.value = []
  refSearch.value = ''
  refSelectedIndex.value = -1
}

async function createSummary() {
  if (!summaryTitle.value.trim()) return
  const refs = refSummaryRefs.value.length ? [...refSummaryRefs.value]
    : (refDetail.value ? [refDetail.value.id] : [])
  const row = await call('/reference/summaries', 'POST', {
    title: summaryTitle.value.trim(), type: summaryType.value, body: summaryBody.value,
    source_refs: refs.map(ref => typeof ref === 'string' ? { knowledge_id: ref } : ref),
    project_ids: project.value ? [project.value.id] : [],
  })
  if (row) { notice.value = '总结文档已创建'; summaryBody.value = ''; await loadReference() }
}

async function saveSummaryMeta() {
  if (!refDetail.value || refDetailIsSubtitle.value) return
  const result = await call('/reference/summaries/' + refDetail.value.id, 'PUT', {
    title: summaryTitle.value.trim(), type: summaryType.value,
    source_refs: [...refSummaryRefs.value],
  })
  if (result) { await loadReference(); notice.value = '总结文档属性已保存' }
}

async function deleteSummary(row: Row) {
  if (!window.confirm('删除总结文档“' + row.title + '”？')) return
  await call('/knowledge/' + row.id, 'DELETE', { version: row.version })
  if (refDetail.value?.id === row.id) refDetail.value = null
  await loadReference()
  notice.value = '总结文档已删除'
}

function closeProject() {
  project.value = null; episodes.value = []; segments.value = []; segment.value = null
  projectView.value = 'list'
  emit('view', 'projects')
}

onMounted(async () => {
  await loadProjects(); await loadQueue(); await loadReference()
  if (props.view !== 'projects') await applyView(props.view)
})
watch(() => props.view, (next) => { void applyView(next) })
</script>

<template>
  <div class="drama">
    <header class="drama-head">
      <div class="drama-context">
        <span class="muted">当前短剧</span>
        <select :value="project?.id || ''" @change="onProjectChange" aria-label="切换项目">
          <option value="">选择项目</option>
          <option v-for="item in projects" :key="item.id" :value="item.id">{{ item.name }}</option>
        </select>
        <span class="drama-mode" :class="{ live: queue?.run_mode === 'LIVE' }">● 运行模式：{{ queueModeLabel }}</span>
      </div>
      <div class="drama-actions">
        <span v-if="busy" class="muted">处理中…</span>
        <span class="boundchip">本项目可读 {{ boundReferenceCount }} 篇</span>
        <button v-if="project" @click="refreshAll">刷新</button>
      </div>
    </header>
    <p v-if="error" class="drama-error">{{ error }}</p>
    <p v-if="notice" class="drama-notice">{{ notice }}</p>

    <template v-if="module==='projects' && projectView==='list'">
      <section class="drama-panel pad">
        <div class="drama-heading">
          <div><h1>短剧项目</h1><p class="muted">一个项目一部剧，一集一条时间线。</p></div>
          <button class="primary" @click="projectCreateOpen=true">＋ 新建项目</button>
        </div>
        <div class="drama-stats">
          <span class="stat"><b>{{ projects.length }}</b><small>项目</small></span>
          <span class="stat"><b>{{ totalEpisodes }}</b><small>集</small></span>
          <span class="stat"><b>{{ totalSegments }}</b><small>分镜段</small></span>
          <span class="stat"><b>{{ roles.length }}</b><small>角色</small></span>
        </div>
        <div class="drama-cards">
          <article v-for="p in projects" :key="p.id" class="drama-card" @click="openProject(p)">
            <div class="drama-cardhead">
              <div><h3>{{ p.name }}</h3><span class="muted">{{ p.desc || '未填写简介' }}</span></div>
              <span class="drama-tag">{{ p.status }}</span>
            </div>
            <div class="drama-meta"><span>{{ p.format }}</span><span>{{ p.episode_count ?? p.episodes }} 集</span><span>{{ p.segment_count ?? p.segments }} 段</span></div>
            <div class="drama-progress"><i :style="{ width: projectProgress(p) + '%' }"></i></div>
            <div class="drama-inline" style="justify-content:space-between">
              <span class="muted">已选 {{ projectSelected(p) }} / {{ p.segment_count ?? p.segments }} 段</span>
              <span class="muted">打开 →</span>
            </div>
          </article>
          <div v-if="!projects.length" class="drama-empty">还没有项目，先新建一个。</div>
        </div>
      </section>
    </template>

    <template v-else-if="module==='projects' && projectView==='detail' && project">
      <button class="quiet" @click="backToProjects">← 全部项目</button>
      <div class="drama-heading">
        <div><h1>{{ project.name }}</h1><p class="muted">{{ project.format }} · 目标单集 2～3 分钟 · {{ project.style || project.desc }}</p></div>
        <div class="drama-actions"><button @click="docCreateOpen=true">新建文档</button><button @click="projectSettingsOpen=true">项目设置</button><button class="primary" @click="openStoryboard">进入分镜</button></div>
      </div>
      <div class="drama-stats">
        <span class="stat"><b>{{ episodes.length }}</b><small>集</small></span>
        <span class="stat"><b>{{ segments.length }}</b><small>分镜段</small></span>
        <span class="stat"><b>{{ roles.length }}</b><small>角色</small></span>
        <span class="stat"><b>{{ currentSelectedCount }}</b><small>本集已选</small></span>
      </div>
      <div class="drama-two">
        <section class="drama-panel projectside">
          <h3>分集</h3>
          <button v-for="e in episodes" :key="e.id" :class="{ active: episodeId === e.id }" @click="selectEpisode(e.id)">
            <strong>第{{ String(e.no).padStart(2, '0') }}集 · {{ e.title }}</strong>
            <small>{{ e.duration || '' }}{{ e.status ? ' · ' + e.status : '' }}</small>
          </button>
          <div class="drama-inline"><input v-model="episodeTitle" placeholder="新集标题" @keyup.enter="createEpisode"><button :disabled="busy" @click="createEpisode">新建集</button></div>
        </section>
        <section class="drama-panel pad">
          <div class="drama-cardhead">
            <div><h2>本集详情</h2><span class="muted">{{ currentEpisode?.title }}</span></div>
            <div class="drama-actions"><button @click="openStoryboard">进入分镜 →</button></div>
          </div>
          <div class="readbox" style="margin-top:10px">分镜用于生成与抽卡；剪辑在外部软件里完成，平台只做快速换素材。</div>
          <div class="drama-stats" style="margin-top:14px">
            <span class="stat"><b>{{ segments.length }}</b><small>分镜段</small></span>
            <span class="stat"><b>{{ currentSelectedCount }}</b><small>已选</small></span>
            <span class="stat"><b>{{ refSummaries.length }}</b><small>参考总结</small></span>
          </div>
          <div class="drama-grid" style="margin-top:14px">
            <div class="readbox"><b>制作顺序</b><br>剧本定稿 → 分镜 → 提示词 → 一采 → 选集 → 二采 → 时间线 → 外部剪辑。</div>
            <div class="readbox"><b>本项目角色</b><br>{{ roles.length ? roles.map(item => item.name).join(' · ') : '还没有角色' }}</div>
          </div>
          <div class="drama-grid" style="margin-top:14px">
            <div v-for="d in primaryDocs" :key="d.id" class="readbox">
              <div class="drama-cardhead" style="margin-bottom:6px">
                <b>{{ typeLabel(field(d, 'type')) }}</b>
                <div class="drama-actions"><button class="quiet" @click="editDoc(d)">编辑</button><button class="quiet" @click="editDoc(d)">历史</button></div>
              </div>
              <div class="md-preview compact flush" v-html="renderMarkdown(short(field(d, 'draft'), 200) || '还没有正文')"></div>
            </div>
            <div v-if="!primaryDocs.length" class="drama-empty">本集还没有剧本或分镜稿。</div>
          </div>
        </section>
      </div>
      <section class="drama-panel pad" style="margin-top:16px">
        <div class="drama-cardhead">
          <div><h2>项目文档</h2><span class="muted">项目自己的资料，不进入共享知识库</span></div>
          <div class="drama-actions"><input v-model="projectDocSearch" placeholder="搜索标题或正文" style="width:220px"></div>
        </div>
        <div class="drama-chips" style="margin:10px 0">
          <button v-for="tag in projectDocTags" :key="tag.value" class="chip"
                  :class="{ active: projectDocType === tag.value }"
                  @click="projectDocType = tag.value">{{ tag.label }}</button>
        </div>
        <div class="drama-cards">
          <article v-for="d in projectDocFiltered" :key="d.id" class="drama-card" @click="editDoc(d)">
            <div class="drama-cardhead">
              <div><h3>{{ d.title }}</h3><span class="muted">{{ typeLabel(field(d, 'type')) }} · {{ (d.versions || []).length }} 个历史版本</span></div>
              <span class="drama-tag">{{ typeLabel(field(d, 'type')) }}</span>
            </div>
            <div class="md-preview compact flush" v-html="renderMarkdown(short(field(d, 'draft'), 90) || '还没有正文')"></div>
            <div class="drama-actions" style="margin-top:10px"><button class="quiet" @click.stop="editDoc(d)">编辑</button></div>
          </article>
          <div v-if="!projectDocFiltered.length" class="drama-empty">没有匹配的项目文档。</div>
        </div>
      </section>
    </template>

    <template v-else-if="module==='projects' && projectView==='storyboard' && !currentEpisode">
      <section class="drama-panel pad">
        <h2>还没有分集</h2>
        <p class="muted">先新建一集，再开始分镜和提示词。</p>
        <div class="drama-inline"><input v-model="episodeTitle" placeholder="新集标题" @keyup.enter="createEpisode"><button class="primary" :disabled="busy" @click="createEpisode">新建集</button></div>
      </section>
    </template>

    <template v-else-if="module==='projects' && projectView==='storyboard' && project && currentEpisode">
      <div class="drama-actions"><button class="quiet" @click="backToProject">← 返回项目</button><button class="quiet" @click="backToProjects">全部项目</button></div>
      <div class="drama-heading">
        <div><h1>第{{ String(currentEpisode?.no || 0).padStart(2, '0') }}集 · {{ currentEpisode?.title }}</h1><p class="muted">{{ segments.length }} 个分镜段 · 每条提示词只生成一个视频</p></div>
        <div class="drama-actions"><span class="drama-tag">MiniMax 一采二采</span><button :disabled="busy" @click="openBatch('generate')">批量生成</button><button class="primary" :disabled="busy" @click="openBatch('second')">批量二采</button></div>
      </div>
      <div class="readbox" style="margin-bottom:14px">每个提示词只生成一个视频。想要更多选择，就“加一段提示词”；没有重抽。批量生成只处理还没有视频的提示词；批量二采处理当前选中的镜头。</div>
      <div class="drama-storyboard">
        <section class="drama-panel seglist">
          <h3>分镜段</h3>
          <div v-for="s in segments" :key="s.id" class="seg" :class="{ active: segment?.id === s.id }" @click="selectSegment(s)">
            <span style="min-width:0"><b>第{{ String(s.no).padStart(2, '0') }}段</b><small>{{ s.duration }} 秒</small><small class="drama-segment-intro">{{ field(s, 'intro') }}</small></span>
            <span class="drama-tag">{{ s.status }}</span>
          </div>
          <div class="drama-inline" style="margin-top:10px">
            <input v-model.number="segmentDuration" type="number" min="1" max="10" style="width:70px">
            <input v-model="segmentIntro" placeholder="分镜稿介绍">
            <button :disabled="busy" @click="createSegment">＋ 新建分镜段</button>
          </div>
        </section>
        <section v-if="segment" class="drama-panel segdetail">
          <div class="drama-cardhead">
            <div><h2>第{{ String(segment.no).padStart(2, '0') }}段 · {{ segment.duration }} 秒</h2><span class="muted">{{ selectedPrompt ? '当前选中：提示词 ' + field(selectedPrompt, 'pid') + '（' + (field(selectedPrompt, 'video_status') || '未生成') + '）' : '还没有选中提示词' }}</span></div>
            <div class="drama-actions"><button @click="prompts[0] && editPrompt(prompts[0])">查看引用素材</button><button class="primary" @click="promptCreateOpen=true">＋ 加一段提示词</button></div>
          </div>
          <div class="readbox" style="margin:10px 0"><b>分镜稿介绍</b><br>{{ field(segment, 'intro') || '还没有介绍' }}</div>
          <div class="readbox" style="margin-bottom:10px">
            <div class="drama-inline">
              <span class="muted">引用素材</span>
              <template v-for="ref in segmentRefs" :key="ref.id">
                <img v-if="['人物参考', '场景', '道具'].includes(field(ref, 'type'))" :src="assetFileUrl(ref.id)" :title="ref.name" style="height:38px;border-radius:5px" @click="openAssetFile(ref.id)">
                <button v-else class="drama-tag" @click="openAssetFile(ref.id)">♪ {{ ref.name }}</button>
              </template>
              <span class="muted">在提示词里看编号</span>
            </div>
          </div>
          <div class="drama-stack">
            <article v-for="p in prompts" :key="p.id" class="drama-variant" :class="{ selected: field(p, 'selected') }">
              <div class="drama-variant-head">
                <div class="drama-inline">
                  <span class="drama-vthumb" :class="{ empty: !videoAssetId(p) }">{{ videoAssetId(p) ? '▶' : '未生成' }}</span>
                  <span style="min-width:0"><b>提示词 {{ field(p, 'pid') }}</b><small class="drama-clamp1">{{ field(p, 'intro') }}</small><small v-if="field(p, 'error')" class="error-text">{{ field(p, 'error') }}</small></span>
                </div>
                <div class="drama-actions">
                  <span class="drama-tag">{{ field(p, 'video_status') || '未生成' }}</span>
                  <span v-if="field(p, 'rerun_suggested')" class="drama-tag">建议重跑：{{ field(p, 'rerun_reason') || '素材已更新' }}</span>
                  <button class="quiet" @click="editPrompt(p)">查看</button>
                  <button v-if="!field(p, 'selected')" @click="selectPrompt(p)">选这条</button>
                  <span v-else class="drama-tag good">已选</span>
                  <button @click="generatePrompt(p)">生成</button>
                  <button v-if="videoAssetId(p)" class="quiet" @click="openAssetFile(videoAssetId(p))">看视频</button>
                </div>
              </div>
              <div v-if="promptRefs(p).length" class="drama-inline" style="margin-top:6px">
                <template v-for="ref in promptRefs(p)" :key="ref.id">
                  <img v-if="['人物参考', '场景', '道具'].includes(field(ref, 'type'))" :src="assetFileUrl(ref.id)" :title="ref.name" style="height:34px;border-radius:5px">
                  <span v-else class="drama-tag">♪ {{ ref.name }}</span>
                </template>
              </div>
            </article>
            <div v-if="!prompts.length" class="drama-empty">这一段还没有提示词。</div>
          </div>
          <div class="drama-sub">
            <h4>素材需求 {{ pendingRequests.length ? '· ' + pendingRequests.length + ' 条待处理' : '' }}</h4>
            <p class="muted">素材需求由 MCP Agent 在读到缺失素材时提出；这里只查看、绑定素材并应用到提示词。</p>
            <div v-for="r in requests" :key="r.id" class="drama-row">
              <span><strong>{{ field(r, 'slot') }} · {{ field(r, 'type') }}</strong><small>{{ field(r, 'status') }} · {{ field(r, 'need') }}</small></span>
              <span class="drama-actions">
                <select v-model="selectedAsset" style="max-width:150px"><option :value="null">选素材</option><option v-for="a in assets" :key="a.id" :value="a">{{ a.name }}</option></select>
                <button @click="bindRequest(r)">绑定</button>
                <button @click="applyRequest(r)">应用</button>
              </span>
            </div>
          </div>
          <div class="drama-inline" style="margin-top:12px">
            <strong>场</strong>
            <select v-model="sceneId"><option value="">未归属</option><option v-for="item in scenes" :key="item.id" :value="item.id">{{ item.no }} · {{ item.title }}</option></select>
            <input v-model="sceneTitle" placeholder="新场名称">
            <input v-model="sceneLocation" placeholder="地点">
            <button :disabled="busy" @click="createScene">新建场</button>
            <button :disabled="busy || !segment" @click="assignScene">归到该场</button>
            <strong>工作流档案</strong>
            <select v-model="segment.workflow_profile_id">
              <option value="">沿用默认</option>
              <option v-for="item in profiles" :key="item.id" :value="item.id">{{ item.name }}</option>
            </select>
            <button :disabled="busy" @click="assignProfile">保存档案</button>
          </div>
        </section>
        <div v-else class="drama-panel pad drama-empty">选择左侧分镜段查看提示词。</div>
      </div>
    </template>

      <section v-if="module==='roles' && project" class="drama-panel">
        <div class="drama-heading">
          <div><h1>角色与演员</h1><p class="muted">短剧角色独立存在，也可以关联已有数字人。</p></div>
          <button class="primary" @click="openRoleCreate">＋ 新建角色</button>
        </div>
        <div class="readbox" style="margin-bottom:14px">角色页负责身份、声音和引用关系；图片和声音文件只存一份在短剧素材库，不重复上传。</div>
        <div class="drama-cards">
          <article v-for="r in roles" :key="r.id" class="drama-card" @click="openRole(r)">
            <div class="drama-cardhead">
              <div><h3>{{ r.name }}</h3><span class="muted">{{ r.kind }} · {{ r.linked_avatar_id ? '已关联数字人' : '短剧独占' }}</span></div>
              <span class="drama-tag">{{ r.linked_avatar_id ? '已关联' : '独占' }}</span>
            </div>
            <div class="drama-inline" style="gap:6px;margin:8px 0">
              <template v-if="r.ref_assets && r.ref_assets.length">
                <img v-for="ref in r.ref_assets" :key="ref.id" :src="ref.file" style="width:66px;height:86px;object-fit:cover;border-radius:7px" @click.stop="openAssetFile(ref.id)">
              </template>
              <div v-else class="drama-empty" style="width:66px;height:86px;padding:0;display:grid;place-items:center;border:1px dashed #d5e0df;border-radius:7px">无图</div>
            </div>
            <div class="readbox">{{ r.desc || '未填写人设' }}</div>
            <div class="drama-meta"><span>音色 {{ r.voice_asset?.name || '未指定' }}</span><span>{{ (r.ref_assets || []).length }} 张参考图</span></div>
            <div class="drama-actions" style="margin-top:12px">
              <span class="drama-tag">{{ r.appearance || '未填写外观' }}</span>
              <audio v-if="r.voice_asset" :src="r.voice_asset.file" controls style="height:28px"></audio>
              <button class="quiet" @click.stop="openRole(r)">编辑</button>
              <button v-if="!r.linked_avatar_id" class="quiet" @click.stop="promoteRole(r)">提升为数字人</button>
            </div>
          </article>
          <div v-if="!roles.length" class="drama-empty">还没有角色。</div>
        </div>
      </section>

      <section v-if="module==='assets' && project" class="drama-panel">
        <div class="drama-heading">
          <div><h1>短剧素材库</h1><p class="muted">人物参考按项目角色同步；场景只用可编辑的大类；道具和声音按角色归属。</p></div>
          <div class="drama-actions">
            <button @click="assetRequestsOpen=!assetRequestsOpen">素材需求 {{ pendingProjectRequests.length }}</button>
            <button class="primary" @click="assetCreateOpen=true">＋ 新建素材</button>
          </div>
        </div>
        <div class="readbox" style="margin-bottom:12px">人物参考的“所属”就是本项目演员/角色列表；场景不设所属，只用可编辑的大类；道具和声音的所属来自角色，自定义声音可以自己改所属。</div>
        <div class="drama-inline">
          <input v-model="assetSearch" placeholder="搜索名称、说明或归属" style="width:280px">
          <div class="drama-chips">
            <button v-for="t in ['全部', '人物参考', '场景', '道具', '声音']" :key="t"
                    class="chip" :class="{ active: (assetFilterType || '全部') === t }"
                    @click="assetFilterType = t === '全部' ? '' : t; assetFilterCat = ''; assetFilterOwner = ''">{{ t }}</button>
          </div>
        </div>
        <div class="drama-inline">
          <span class="muted">分类</span>
          <div class="drama-chips">
            <button v-for="c in ['全部', ...assetFilterCats]" :key="c" class="chip"
                    :class="{ active: (assetFilterCat || '全部') === c }" @click="assetFilterCat = c === '全部' ? '' : c">{{ c }}</button>
          </div>
          <button v-if="assetFilterType === '场景' || !assetFilterType" @click="sceneCatsOpen=true">管理场景大类</button>
        </div>
        <div v-if="assetFilterType !== '场景'" class="drama-inline">
          <span class="muted">所属</span>
          <div class="drama-chips">
            <button v-for="o in ['全部', ...assetOwners]" :key="o" class="chip"
                    :class="{ active: (assetFilterOwner || '全部') === o }" @click="assetFilterOwner = o === '全部' ? '' : o">{{ o }}</button>
          </div>
        </div>
        <div class="drama-cards">
          <article v-for="a in filteredAssets" :key="a.id" class="drama-card" @click="openAsset(a)">
            <div class="drama-asset-thumb">
              <img v-if="a.has_file && ['人物参考', '场景', '道具'].includes(a.type)" :src="assetFileUrl(a.id)" alt="素材">
              <audio v-else-if="a.type === '声音' && a.has_file" :src="assetFileUrl(a.id)" controls></audio>
              <span v-else>{{ a.type }}</span>
            </div>
            <div class="drama-cardhead">
              <div><h3>{{ a.name }}</h3><span class="muted">{{ a.desc }}</span></div>
              <span class="drama-tag">{{ a.type }}</span>
            </div>
            <div class="drama-meta"><span>{{ a.type === '场景' ? '大类：' + (a.cat1 || '未分类') : '所属：' + (a.owner || '无') }}</span><span>{{ a.cat1 }}</span></div>
            <div class="drama-meta"><span>{{ a.use || '未使用' }}</span></div>
          </article>
          <div v-if="!filteredAssets.length" class="drama-empty">没有匹配的素材。</div>
        </div>
        <div v-if="assetRequestsOpen" class="drama-sub">
          <h4>素材需求 {{ pendingProjectRequests.length ? '· ' + pendingProjectRequests.length + ' 条待处理' : '' }}</h4>
          <div v-for="r in projectRequests" :key="r.id" class="drama-row">
            <span><strong>{{ field(r, 'slot') }} · {{ field(r, 'type') }}</strong><small>{{ field(r, 'status') }} · {{ field(r, 'need') }}{{ field(r, 'desc') ? ' · ' + field(r, 'desc') : '' }}</small></span>
            <span class="drama-actions">
              <select v-model="requestAssetIds[r.id]">
                <option value="">选素材</option>
                <option v-for="a in assets" :key="a.id" :value="a.id">{{ a.name }}</option>
              </select>
              <button @click="bindProjectRequest(r)">绑定</button>
              <button @click="applyProjectRequest(r)">应用到提示词</button>
            </span>
          </div>
          <div v-if="!projectRequests.length" class="muted">当前项目没有素材需求。</div>
        </div>
      </section>

      <section v-if="module==='knowledge' && knowledgeTab==='landing'" class="drama-panel">
        <div class="drama-heading">
          <div><h1>知识库</h1><p class="muted">规则和参考资料是同一类共享知识，项目按需绑定。</p></div>
        </div>
        <div class="drama-cards">
          <article class="drama-card" @click="knowledgeTab='rules'">
            <div class="drama-cardhead"><div><h3>规则</h3><span class="muted">编剧、分镜、提示词与工作流、剪辑、字幕拆解规则。</span></div><span class="drama-tag">共享</span></div>
            <div class="drama-meta"><span>规则条目</span><span>读取时机</span></div>
          </article>
          <article class="drama-card" @click="knowledgeTab='reference'; loadReference()">
            <div class="drama-cardhead"><div><h3>参考资料</h3><span class="muted">外部字幕、总结文档和来源引用。</span></div><span class="drama-tag">共享</span></div>
            <div class="drama-meta"><span>{{ refSources.length }} 来源</span><span>{{ refSummaries.length }} 总结文档</span></div>
          </article>
        </div>
        <div class="readbox" style="margin-top:14px">项目自己的剧本、分镜稿、人设、背景和运营文档在项目详情里，不放在知识库。</div>
      </section>

      <section v-if="module==='knowledge' && knowledgeTab==='rules'" class="drama-panel">
        <button class="quiet" @click="knowledgeTab='landing'">← 知识库</button>
        <div class="drama-heading">
          <div><h1>规则库</h1><p class="muted">规则按适用任务、读取时机、读取方式和适用剧目标注；适用哪个项目，哪个项目的 Agent 就能读取。</p></div>
          <button class="primary" @click="ruleCreateOpen=true">＋ 新建规则</button>
        </div>
        <div class="drama-tablewrap">
            <table>
              <thead><tr><th>规则</th><th>类型</th><th>适用剧目</th><th>适用任务</th><th>读取时机</th><th>读取方式</th><th>版本</th><th></th></tr></thead>
              <tbody>
                <tr v-for="k in ruleKnowledge" :key="k.id" class="row" @click="openKnowledge(k)">
                  <td><strong>{{ k.title }}</strong><br><span class="muted">{{ short(field(k, 'body'), 60) }}</span></td>
                  <td>{{ field(k, 'type') || '其他规则' }}</td>
                  <td>{{ scopeLabel(field(k, 'scope')) }}</td>
                  <td>{{ (field(k, 'tasks') || []).join('、') || '未指定' }}</td>
                  <td>{{ field(k, 'timing') || '未设置' }}</td>
                  <td>{{ readLabel(field(k, 'read')) }}</td>
                  <td>v{{ field(k, 'revision') || 1 }}</td>
                  <td><button class="quiet" @click.stop="openKnowledge(k)">查看 →</button></td>
                </tr>
              </tbody>
            </table>
            <div v-if="!ruleKnowledge.length" class="drama-empty">还没有规则。</div>
          </div>
        <details class="drama-sub">
          <summary>＋ 新建规则</summary>
          <div class="drama-inline">
            <input v-model="knowledgeTitle" placeholder="规则标题">
            <select v-model="knowledgeType"><option value="其他规则">其他规则</option><option value="skill">skill</option></select>
            <input v-if="knowledgeType==='skill'" v-model="knowledgeSkillId" placeholder="技能编号（留空自动生成）">
            <select v-model="knowledgeTiming"><option>创作前必读</option><option>执行前必读</option><option>按需参考</option><option>交付前检查</option></select>
            <span class="info-tip" tabindex="0" aria-label="读取时机说明">
              <span class="info-mark">i</span>
              <span class="info-pop">
                <strong>读取时机</strong>
                <span v-for="item in TIMING_HELP" :key="item[0]"><b>{{ item[0] }}</b>：{{ item[1] }}</span>
              </span>
            </span>
            <select v-model="knowledgeRead"><option v-for="item in READ_OPTIONS" :key="item[0]" :value="item[0]">{{ item[1] }}</option></select>
            <input v-model.number="knowledgePriority" type="number" min="1" max="5" style="width:70px" title="优先级">
          </div>
          <div class="drama-inline">
            <strong>适用任务</strong>
            <label v-for="task in TASK_OPTIONS" :key="task" class="check muted"><input type="checkbox" :value="task" v-model="knowledgeTaskSelection"> {{ task }}</label>
          </div>
          <div class="drama-inline">
            <strong>适用剧目</strong>
            <label class="check muted"><input type="checkbox" value="通用" v-model="knowledgeScopeSelection"> 通用</label>
            <label v-for="item in projects" :key="item.id" class="check muted"><input type="checkbox" :value="item.id" v-model="knowledgeScopeSelection"> {{ item.name }}</label>
          </div>
          <div class="drama-inline">
            <input v-model="knowledgeBody" placeholder="正文" style="flex:1">
            <button :disabled="busy" @click="createKnowledgeFull">保存规则</button>
          </div>
        </details>
      </section>

      <section v-if="module==='knowledge' && knowledgeTab==='reference'" class="drama-panel">
        <button class="quiet" @click="knowledgeTab='landing'">← 知识库</button>
        <div class="drama-heading">
          <div><h1>参考资料</h1><p class="muted">抓外部字幕，拆成小文档，再按项目授权给 Agent 读取。</p></div>
        </div>
        <nav class="drama-tabs">
          <button :class="{active:refModeTab==='raw'}" @click="refModeTab='raw'">原始字幕</button>
          <button :class="{active:refModeTab==='docs'}" @click="refModeTab='docs'">总结文档 {{ refSummaries.length }}</button>
        </nav>
        <p class="muted">只保存字幕、标题、链接和总结，不保存视频。Cookie 可以临时填写，也可以加密保存在本机，只用于抓取。</p>
        <div class="drama-inline">
          <span class="drama-tag" :class="{ good: refCookieConfigured }">{{ refCookieConfigured ? '本机已保存 Cookie' : '本机未保存 Cookie' }}</span>
          <button :disabled="busy || !refCookie.trim()" @click="saveRefCookie">加密保存 Cookie</button>
          <button v-if="refCookieConfigured" :disabled="busy" @click="clearRefCookie">清除本机 Cookie</button>
          <label class="check muted"><input v-model="refProjectOnly" type="checkbox" @change="loadReferenceFiltered"> 只看本项目已绑定</label>
        </div>
        <div class="drama-inline">
          <select v-model="refMode"><option value="single">单集</option><option value="season">合集</option><option value="up">UP 主</option></select>
          <input v-model="refTarget" :placeholder="refMode==='up' ? 'UID 或空间链接' : '视频/合集链接或 BV 号'">
          <input v-model.number="refCount" type="number" min="1" style="width:80px" title="抓取数量">
          <input v-if="refMode==='season'" v-model.number="refStart" type="number" min="1" style="width:80px" title="起始集">
          <label class="check muted"><input v-model="refListOnly" type="checkbox"> 只列投稿</label>
          <input v-model="refCookie" placeholder="SESSDATA=...；留空则用本机已保存" style="min-width:260px">
          <button :disabled="busy" @click="startReference">开始抓取</button>
          <button v-if="refMode==='up'" :disabled="busy" @click="listUpVideos">先列投稿</button>
        </div>
        <div v-if="refUpVideos.length" class="drama-sub">
          <h4>UP 主投稿（勾选后抓取）</h4>
          <div v-for="video in refUpVideos" :key="video.bvid" class="drama-row">
            <span><label class="check"><input type="checkbox" :value="video.bvid" :checked="refUpChecked.includes(video.bvid)" @change="toggleRef(video.bvid, refUpChecked)"> {{ video.title }}</label><small>{{ video.bvid }} · {{ video.length }}</small></span>
          </div>
          <button :disabled="busy || !refUpChecked.length" @click="fetchSelectedUp">抓取勾选投稿</button>
        </div>
        <div class="drama-split">
          <div>
            <h4>抓取任务</h4>
            <div v-for="task in refTasks" :key="task.id" class="drama-row">
              <span><strong>{{ task.mode }} · {{ statusLabel(task.status) }}</strong><small>{{ task.target }} · {{ task.done }}/{{ task.total }}{{ task.error ? ' · ' + task.error : '' }}</small></span>
              <span class="drama-actions">
                <button v-for="item in failedItems(task.items)" :key="item.bvid" @click="retryTaskItem(task, item)">重试 {{ item.bvid }}（{{ statusLabel(item.status) }}）</button>
              </span>
            </div>
            <div v-if="!refTasks.length" class="muted">还没有抓取任务。</div>
          </div>
          <div>
            <template v-if="refModeTab==='raw'">
              <h4>原始字幕</h4>
              <div v-for="item in refSources" :key="item.id" class="drama-row" @click="openRefEpisode(item)">
                <span><strong>{{ item.title }}</strong><small>{{ item.source?.up_name || item.source?.title || item.source?.bvid || '来源' }} · {{ item.segments }} 段</small></span>
                <a v-if="item.source?.url" :href="item.source.url" target="_blank" @click.stop>原链接</a>
              </div>
              <div v-if="!refSources.length" class="muted">还没有参考字幕。</div>
            </template>
            <template v-else>
              <h4>总结文档</h4>
              <div v-for="item in refSummaries" :key="item.id" class="drama-row">
                <span @click="openRefEpisode(item)"><strong>{{ item.title }}</strong><small>{{ item.type }} · 来源 {{ (item.source_refs || []).length }} 条</small></span>
                <span class="drama-actions">
                  <button @click="openRefEpisode(item)">打开</button>
                  <button @click="deleteSummary(item)">删除</button>
                </span>
              </div>
              <div v-if="!refSummaries.length" class="muted">还没有总结文档。</div>
            </template>
          </div>
        </div>
        <div v-if="refDetail" class="drama-sub">
          <h4>{{ refDetail.title }}</h4>
          <p class="muted">
            <span v-if="refDetail.source?.up_name">UP 主 {{ refDetail.source.up_name }} · </span>
            <a v-if="refDetail.source?.url" :href="refDetail.source.url" target="_blank">{{ refDetail.source.url }}</a>
            <span v-if="refDetailIsSubtitle"> · {{ (refDetail.segments || []).length }} 句</span>
          </p>
          <div v-if="refDetailIsSubtitle" class="drama-inline">
            <span class="muted">点击任意一句，可把该时间段和短引用加进右侧的新总结。</span>
            <button v-if="!(refDetail.segments || []).length" :disabled="busy" @click="rebuildTimeline">补齐时间轴</button>
            <button :disabled="busy" @click="refetchRefEpisode">重新抓取</button>
            <button class="danger" :disabled="busy" @click="deleteRefEpisode">删除这篇字幕</button>
          </div>
          <template v-if="refDetailIsSubtitle">
            <div class="drama-inline">
              <input v-model="refSearch" placeholder="搜索字幕内容">
              <button :disabled="busy" @click="searchReferenceWithQuery">搜索</button>
              <button :disabled="busy" @click="exportSubtitles('txt')">导出 txt</button>
              <button :disabled="busy" @click="exportSubtitles('srt')">导出 srt</button>
              <span v-if="refHits.length" class="muted">命中 {{ refHits.length }} 句</span>
            </div>
            <div v-for="hit in refHits" :key="hit.index" class="drama-row">
              <span><strong>第{{ hit.index }}句 · {{ Number(hit.start).toFixed(1) }}s - {{ Number(hit.end).toFixed(1) }}s</strong><small>{{ hit.text }}</small></span>
              <a v-if="bilibiliAt(hit.start)" :href="bilibiliAt(hit.start)" target="_blank">原片 {{ Math.floor(hit.start) }}s</a>
            </div>
            <div class="drama-split">
              <div class="drama-list" style="max-height:360px;overflow:auto">
                <div v-for="(line, index) in (refDetail.segments || [])" :key="index"
                     class="drama-row ref-line" :class="{ active: Number(line.start) === refSelectedIndex }"
                     @click="addSentenceRef(line)">
                  <span><strong>{{ Number(line.start).toFixed(1) }}s - {{ Number(line.end).toFixed(1) }}s</strong><small>{{ line.text }}</small></span>
                  <a v-if="bilibiliAt(line.start)" :href="bilibiliAt(line.start)" target="_blank" @click.stop>跳转</a>
                </div>
              </div>
              <div>
                <h4>新建总结</h4>
                <div class="drama-inline">
                  <input v-model="summaryTitle" placeholder="总结标题">
                  <select v-model="summaryType"><option>内容</option><option>故事情节</option><option>笑话</option><option>写作技巧</option></select>
                </div>
                <div v-if="refSummaryRefs.length" class="drama-chips" style="margin:8px 0">
                  <span v-for="(ref, index) in refSummaryRefs" :key="index" class="chip active">
                    {{ refTitle(ref) }} · {{ refTimeRange(ref) }}{{ refQuote(ref) ? ' · ' + refQuote(ref) : '' }}
                    <button class="quiet" @click="removeSummaryRef(index)">✕</button>
                  </span>
                </div>
                <textarea v-model="summaryBody" rows="8" placeholder="总结正文" style="width:100%"></textarea>
                <button :disabled="busy" @click="createSummary">保存总结文档</button>
                <div class="drama-sub">
                  <h4>字幕全文（可直接修改）</h4>
                  <p class="muted">保存只更新参考正文，字幕时间轴仍按原抓取记录展示。</p>
                  <textarea v-model="refDraft" rows="6" placeholder="可直接修改字幕全文" style="width:100%"></textarea>
                  <button :disabled="busy" @click="saveReferenceBody">保存全文</button>
                </div>
              </div>
            </div>
          </template>
          <template v-else>
            <div class="drama-inline">
              <input v-model="summaryTitle" placeholder="总结标题">
              <select v-model="summaryType"><option>内容</option><option>故事情节</option><option>笑话</option><option>写作技巧</option></select>
              <button :disabled="busy" @click="saveSummaryMeta">保存标题与类型</button>
            </div>
            <div class="drama-inline">
              <strong>来源</strong>
              <label v-for="source in refSources" :key="source.id" class="check muted">
                <input type="checkbox" :value="source.id" :checked="hasSourceRef(source.id)" @change="toggleSourceRef(source.id)"> {{ source.title }}
              </label>
            </div>
            <div v-if="refSummaryRefs.length" class="drama-chips" style="margin:8px 0">
              <span v-for="(ref, index) in refSummaryRefs" :key="index" class="chip active">
                {{ refTitle(ref) }} · {{ refTimeRange(ref) }}{{ refQuote(ref) ? ' · ' + refQuote(ref) : '' }}
                <button class="quiet" @click="removeSummaryRef(index)">✕</button>
              </span>
            </div>
            <div class="drama-tabs doc-tabs">
              <button :class="{active:refSummaryView==='preview'}" @click="refSummaryView='preview'">预览</button>
              <button :class="{active:refSummaryView==='edit'}" @click="refSummaryView='edit'">编辑</button>
            </div>
            <div v-if="refSummaryView==='preview'" class="md-preview compact" v-html="renderMarkdown(refDraft)"></div>
            <textarea v-else v-model="refDraft" rows="10" placeholder="总结正文，可直接修改" style="width:100%"></textarea>
            <div class="drama-inline">
              <button :disabled="busy" @click="saveReferenceBody">保存正文</button>
              <button :disabled="busy" @click="saveSummaryMeta">保存标题与来源</button>
              <button :disabled="busy" @click="regenerateSummary">请求重新生成</button>
              <button :disabled="busy" @click="deleteSummary(refDetail)">删除总结文档</button>
            </div>
            <div class="muted">已保存 {{ (refDetail.versions || []).length }} 个历史版本；重新生成会先冻结当前版本，等待 Agent 写回。</div>
          </template>
        </div>
      </section>

      <section v-if="module==='integration'" class="drama-panel">
        <div class="drama-heading">
          <div><h1>外部剪辑</h1><p class="muted">剪辑在剪映或 Premiere 里完成；平台只做镜头级时间线、快速换素材和工程导出。</p></div>
          <div class="drama-actions">
            <select :value="episodeId" @change="onModuleEpisodeChange">
              <option value="">选择集</option>
              <option v-for="item in episodes" :key="item.id" :value="item.id">第{{ String(item.no).padStart(2, '0') }}集 · {{ item.title }}</option>
            </select>
            <button v-if="project" :disabled="busy" @click="refreshAll">刷新</button>
          </div>
        </div>
        <div class="readbox" style="margin-bottom:14px">这个页面不是剪辑器。转场、调色、配乐和渲染在外部软件完成；平台只维护镜头采用关系、候选视频和导出清单。</div>
        <DramaTimeline v-if="episodeId" :api="api" :episode-id="episodeId" @second-pass="openBatch('second')" />
        <div v-else class="drama-empty">请先选择项目和集。</div>
        <div class="readbox" style="margin-top:14px"><b>外部剪辑交接</b><br>导出剪映草稿或通用包后，在剪映/Premiere 中完成精剪。替换同名素材时保留入出点和已有剪辑点；平台不修改已编辑的外部工程。</div>
      </section>

    <div v-if="editingDoc" class="drama-modal">
      <div class="drama-modal-card drama-modal-doc">
        <header><div><small>{{ editingDoc.type }}</small><h2>{{ editingDoc.title }}</h2></div><button @click="editingDoc=null">✕</button></header>
        <div class="modal-scroll">
        <div class="drama-split">
          <div class="doc-pane">
            <div class="drama-tabs doc-tabs">
              <button :class="{active:docView==='preview'}" @click="docView='preview'">预览</button>
              <button :class="{active:docView==='edit'}" @click="docView='edit'">编辑</button>
            </div>
            <div v-if="docView==='preview'" class="md-preview" v-html="renderMarkdown(docDraft)"></div>
            <label v-else>当前草稿<textarea v-model="docDraft" rows="12"></textarea></label>
          </div>
          <div class="version-pane">
            <h4>历史版本</h4>
            <div v-for="v in docVersions" :key="v.v" class="drama-row">
              <span><strong>v{{ v.v }}</strong><small>{{ versionDate(v.time) }} · {{ short(v.body, 40) || '空' }}</small></span>
              <button class="quiet" :disabled="busy" @click="restoreDoc(v)">恢复</button>
            </div>
            <div v-if="!docVersions.length" class="muted">还没有历史版本</div>
          </div>
        </div>
        </div>
        <footer><button @click="editingDoc=null">关闭</button><button :disabled="busy" @click="saveDocDraft">保存草稿</button><button class="primary" :disabled="busy" @click="saveDocVersion">保存并生成历史版本</button></footer>
      </div>
    </div>

    <div v-if="editingPrompt" class="drama-modal">
      <div class="drama-modal-card drama-modal-doc">
        <header><div><small>提示词 {{ field(editingPrompt, 'pid') }}</small><h2>{{ field(editingPrompt, 'intro') }}</h2></div><button @click="editingPrompt=null">✕</button></header>
        <div class="modal-scroll">
        <div v-if="promptRefs(editingPrompt).length" class="drama-inline">
          <strong>引用素材</strong>
          <template v-for="ref in promptRefs(editingPrompt)" :key="ref.id">
            <img v-if="['人物参考', '场景', '道具'].includes(field(ref, 'type'))" :src="assetFileUrl(ref.id)"
                 :alt="ref.name" :title="ref.name" style="height:44px;border-radius:6px">
            <span v-else class="drama-tag">音频 · {{ ref.name }}</span>
          </template>
        </div>
        <div class="drama-split">
          <div><label>完整提示词<textarea v-model="promptDraft" rows="14"></textarea></label></div>
          <div class="version-pane">
            <h4>历史版本</h4>
            <div v-for="v in promptVersions" :key="v.v" class="drama-row">
              <span><strong>v{{ v.v }}</strong><small>{{ versionDate(v.time) }} · {{ short(v.prompt, 40) || '空' }}</small></span>
              <button class="quiet" :disabled="busy" @click="restorePrompt(v)">恢复</button>
            </div>
            <div v-if="!promptVersions.length" class="muted">还没有历史版本</div>
          </div>
        </div>
        </div>
        <footer><button @click="editingPrompt=null">关闭</button><button class="primary" :disabled="busy" @click="savePrompt">保存新版本</button></footer>
      </div>
    </div>

    <div v-if="editingKnowledge" class="drama-modal">
      <div class="drama-modal-card drama-modal-doc">
        <header><div><small>知识库 · {{ editingKnowledge.type || '其他规则' }}</small><h2>{{ editingKnowledge.title }}</h2></div><button @click="editingKnowledge=null">✕</button></header>
        <div class="modal-scroll">
        <div class="drama-grid">
          <label>标题<input v-model="knowledgeEdit.title"></label>
          <label>类型<select v-model="knowledgeEdit.type"><option value="其他规则">其他规则</option><option value="skill">skill</option></select></label>
          <label v-if="knowledgeEdit.type==='skill'">技能编号<input v-model="knowledgeEdit.skill_id" placeholder="例如 short-drama-h3-prompt"></label>
          <label><span class="field-head">读取时机<span class="info-tip" tabindex="0" aria-label="读取时机说明"><span class="info-mark">i</span><span class="info-pop"><strong>读取时机</strong><span v-for="item in TIMING_HELP" :key="item[0]"><b>{{ item[0] }}</b>：{{ item[1] }}</span></span></span></span><select v-model="knowledgeEdit.timing"><option>创作前必读</option><option>执行前必读</option><option>按需参考</option><option>交付前检查</option></select></label>
          <label>读取方式<select v-model="knowledgeEdit.read"><option v-for="item in READ_OPTIONS" :key="item[0]" :value="item[0]">{{ item[1] }}</option></select></label>
          <label>优先级<input v-model.number="knowledgeEdit.priority" type="number" min="1" max="5"></label>
        </div>
        <div class="drama-inline">
          <strong>适用任务</strong>
          <label v-for="task in TASK_OPTIONS" :key="task" class="check muted">
            <input type="checkbox" :value="task" v-model="knowledgeEdit.tasks"> {{ task }}
          </label>
        </div>
        <div class="drama-inline">
          <strong>适用剧目</strong>
          <label class="check muted"><input type="checkbox" value="通用" v-model="knowledgeEdit.scope"> 通用</label>
          <label v-for="item in projects" :key="item.id" class="check muted">
            <input type="checkbox" :value="item.id" v-model="knowledgeEdit.scope"> {{ item.name }}
          </label>
        </div>
        <div class="drama-split">
          <div class="doc-pane">
            <div class="drama-tabs doc-tabs">
              <button :class="{active:knowledgeView==='preview'}" @click="knowledgeView='preview'">预览</button>
              <button :class="{active:knowledgeView==='edit'}" @click="knowledgeView='edit'">编辑</button>
            </div>
            <div v-if="knowledgeView==='preview'" class="md-preview" v-html="renderMarkdown(knowledgeDraft)"></div>
            <label v-else>正文<textarea v-model="knowledgeDraft" rows="14"></textarea></label>
          </div>
          <div class="version-pane">
            <h4>历史版本</h4>
            <div v-for="v in knowledgeVersions" :key="v.v" class="drama-row">
              <span><strong>v{{ v.v }}</strong><small>{{ versionDate(v.time) }} · {{ v.title || editingKnowledge.title }}</small></span>
              <button class="quiet" :disabled="busy" @click="restoreKnowledge(v)">恢复</button>
            </div>
            <div v-if="!knowledgeVersions.length" class="muted">还没有历史版本</div>
          </div>
        </div>
        <div class="muted">保存后生成新的历史版本，历史记录只追加不覆盖。</div>
        </div>
        <footer><button v-if="editingKnowledge.kind==='rule'" class="danger" :disabled="busy" @click="deleteKnowledge">删除规则</button><button @click="editingKnowledge=null">关闭</button><button class="primary" :disabled="busy" @click="saveKnowledge">保存并生成历史版本</button></footer>
      </div>
    </div>

    <div v-if="editingRole" class="drama-modal">
      <div class="drama-modal-card">
        <header><div><small>角色 · {{ editingRole.kind }}</small><h2>{{ editingRole.name }}</h2></div><button @click="editingRole=null">✕</button></header>
        <div class="drama-grid">
          <label>外观约束<input v-model="roleEdit.appearance"></label>
          <label>服装<input v-model="roleEdit.costume"></label>
          <label>音色素材<select v-model="roleEdit.voice_id"><option value="">不指定</option><option v-for="a in assets.filter(item => item.type === '声音')" :key="a.id" :value="a.id">{{ a.name }}</option></select></label>
          <label>关联数字人<select v-model="roleEdit.linked_avatar_id"><option value="">不关联</option><option v-for="a in avatars" :key="a.id" :value="a.id">{{ a.name }}</option></select></label>
        </div>
        <label>人设<textarea v-model="roleEdit.desc" rows="8"></textarea></label>
        <div class="drama-inline">
          <strong>参考图</strong>
          <div class="multiselect">
            <button type="button" class="multiselect-toggle" @click="roleRefOpen = !roleRefOpen">{{ roleRefsLabel(roleEdit.ref_images || []) }}</button>
            <div v-if="roleRefOpen" class="multiselect-menu">
              <input v-model="roleRefSearch" class="multiselect-search" placeholder="搜索参考图">
              <label v-for="a in roleRefOptions" :key="a.id" class="multiselect-option">
                <input type="checkbox" :value="a.id" v-model="roleEdit.ref_images">
                <span>{{ a.name }}</span><small>{{ a.desc }}</small>
              </label>
              <div v-if="!roleRefOptions.length" class="muted">没有匹配的人物参考图</div>
              <div class="multiselect-foot"><button class="quiet" @click="closeRoleRefMenu">完成</button></div>
            </div>
          </div>
        </div>
        <footer><button @click="editingRole=null">关闭</button><button class="primary" :disabled="busy" @click="saveRole">保存角色</button></footer>
      </div>
    </div>

    <div v-if="editingAsset" class="drama-modal">
      <div class="drama-modal-card">
        <header><div><small>素材 · {{ editingAsset.type }}</small><h2>{{ editingAsset.name }}</h2></div><button @click="editingAsset=null">✕</button></header>
        <label>文字说明<textarea v-model="assetDraft" rows="10"></textarea></label>
        <footer>
          <button class="danger" :disabled="busy" @click="deleteAsset">删除素材</button>
          <button @click="editingAsset=null">关闭</button>
          <button class="primary" :disabled="busy" @click="saveAsset">保存说明</button>
        </footer>
      </div>
    </div>

    <div v-if="docCreateOpen" class="drama-modal">
      <div class="drama-modal-card">
        <header><div><small>文档</small><h2>新建文档</h2></div><button @click="docCreateOpen=false">✕</button></header>
        <div class="drama-grid">
          <label>归到<select v-model="docScope"><option value="episode">本集文档</option><option value="project">项目文档</option></select></label>
          <label>类型<select v-model="docType"><option value="script">剧本</option><option value="storyboard">分镜稿</option><option value="setting">人设</option><option value="world">世界观</option><option value="plot_plan">剧情规划</option><option value="operations">运营</option><option value="decision">决策记录</option><option value="research">调研</option></select></label>
        </div>
        <label>文档标题<input v-model="docTitle" placeholder="文档标题"></label>
        <footer><button @click="docCreateOpen=false">取消</button><button class="primary" :disabled="busy || !docTitle.trim()" @click="createDocument">创建</button></footer>
      </div>
    </div>

    <div v-if="projectCreateOpen" class="drama-modal">
      <div class="drama-modal-card">
        <header><div><small>新建项目</small><h2>短剧项目</h2></div><button @click="projectCreateOpen=false">✕</button></header>
        <label>项目名称<input v-model="projectName" maxlength="60" placeholder="例如：异界驻人间办事处"></label>
        <footer><button @click="projectCreateOpen=false">取消</button><button class="primary" :disabled="busy || !projectName.trim()" @click="createProject">创建</button></footer>
      </div>
    </div>

    <div v-if="projectSettingsOpen" class="drama-modal">
      <div class="drama-modal-card">
        <header><div><small>项目设置</small><h2>{{ projectDraft.name }}</h2></div><button @click="projectSettingsOpen=false">✕</button></header>
        <div class="drama-grid">
          <label>项目名称<input v-model="projectDraft.name" maxlength="60"></label>
          <label>画幅<select v-model="projectDraft.format"><option value="横屏">横屏 16:9</option><option value="竖屏">竖屏 9:16</option></select></label>
          <label>目标时长<input v-model="projectDraft.target_duration" placeholder="单集 2～3 分钟"></label>
          <label>风格与题材<input v-model="projectDraft.style" placeholder="轻喜剧 / 都市奇幻"></label>
        </div>
        <div class="drama-inline">
          <strong>默认角色</strong>
          <label v-for="item in roles" :key="item.id" class="check muted"><input type="checkbox" :value="item.id" v-model="projectDraft.default_roles"> {{ item.name }}</label>
        </div>
        <div class="drama-inline">
          <strong>规则集</strong>
          <label v-for="item in ruleSetOptions" :key="item.id" class="check muted"><input type="checkbox" :value="item.id" v-model="projectDraft.rule_set"> {{ item.title }}</label>
        </div>
        <label>项目简介<textarea v-model="projectDraft.intro" rows="4" maxlength="2000"></textarea></label>
        <footer><button @click="projectSettingsOpen=false">取消</button><button class="primary" :disabled="busy" @click="saveProjectFields">保存项目资料</button></footer>
      </div>
    </div>

    <div v-if="promptCreateOpen" class="drama-modal">
      <div class="drama-modal-card">
        <header><div><small>分镜段 · 提示词</small><h2>加一段提示词</h2></div><button @click="promptCreateOpen=false">✕</button></header>
        <div class="drama-grid">
          <label>提示词编号<input v-model="promptPid" placeholder="A"></label>
          <label>这条提示词讲什么<input v-model="promptIntro" placeholder="一句话介绍"></label>
        </div>
        <label>完整提示词<textarea v-model="promptText" rows="12" placeholder="实际送进 ComfyUI 的提示词"></textarea></label>
        <footer><button @click="promptCreateOpen=false">取消</button><button class="primary" :disabled="busy || !promptText.trim()" @click="createPrompt">保存提示词</button></footer>
      </div>
    </div>

    <div v-if="roleCreateOpen" class="drama-modal">
      <div class="drama-modal-card">
        <header><div><small>短剧角色</small><h2>新建角色</h2></div><button @click="roleCreateOpen=false">✕</button></header>
        <div class="drama-grid">
          <label>角色名<input v-model="roleName" placeholder="角色名"></label>
          <label>角色类型<input v-model="roleDesc" placeholder="主角 / 配角 / 新角色"></label>
          <label>外观约束<input v-model="roleAppearance" placeholder="外观约束"></label>
          <label>服装<input v-model="roleCostume" placeholder="服装"></label>
          <label>音色素材<select v-model="roleVoiceId"><option value="">不指定</option><option v-for="a in assets.filter(item => item.type === '声音')" :key="a.id" :value="a.id">{{ a.name }}</option></select></label>
          <label>关联数字人<select v-model="roleLinkedAvatarId"><option value="">不关联</option><option v-for="a in avatars" :key="a.id" :value="a.id">{{ a.name }}</option></select></label>
        </div>
        <div class="drama-inline">
          <strong>参考图</strong>
          <div class="multiselect">
            <button type="button" class="multiselect-toggle" @click="roleRefOpen = !roleRefOpen">{{ roleRefsLabel(roleRefIds) }}</button>
            <div v-if="roleRefOpen" class="multiselect-menu">
              <input v-model="roleRefSearch" class="multiselect-search" placeholder="搜索参考图">
              <label v-for="a in roleRefOptions" :key="a.id" class="multiselect-option">
                <input type="checkbox" :value="a.id" :checked="roleRefIds.includes(a.id)" @change="toggleRef(a.id, roleRefIds)">
                <span>{{ a.name }}</span><small>{{ a.desc }}</small>
              </label>
              <div v-if="!roleRefOptions.length" class="muted">没有匹配的人物参考图</div>
              <div class="multiselect-foot"><button class="quiet" @click="closeRoleRefMenu">完成</button></div>
            </div>
          </div>
        </div>
        <footer><button @click="roleCreateOpen=false">取消</button><button class="primary" :disabled="busy || !roleName.trim()" @click="createRoleFull">创建角色</button></footer>
      </div>
    </div>

    <div v-if="assetCreateOpen" class="drama-modal">
      <div class="drama-modal-card">
        <header><div><small>短剧素材库</small><h2>新建素材</h2></div><button @click="assetCreateOpen=false">✕</button></header>
        <div class="drama-inline">
          <select v-model="assetType" @change="onAssetTypeChange"><option>人物参考</option><option>场景</option><option>道具</option><option>声音</option></select>
          <select v-model="assetCat1" :disabled="assetType === '人物参考'" @change="onAssetCategoryChange">
            <option value="">选择分类</option>
            <option v-for="c in assetCategoryOptions" :key="c" :value="c">{{ c }}</option>
          </select>
          <select v-if="assetRequiresRole" v-model="assetOwner"><option value="">选择所属角色</option><option v-for="r in roles" :key="r.id" :value="r.name">{{ r.name }}</option></select>
          <input v-else-if="assetOwnerFreeText" v-model="assetOwner" placeholder="自定义所属">
        </div>
        <div class="drama-grid">
          <label>素材名<input v-model="assetName" placeholder="素材名"></label>
          <label>用途<input v-model="assetUse" placeholder="用途"></label>
        </div>
        <label>文字说明<textarea v-model="assetDesc" rows="6" placeholder="这是什么、能用来做什么"></textarea></label>
        <footer><button @click="assetCreateOpen=false">取消</button><button class="primary" :disabled="busy || !assetName.trim()" @click="createAssetFull">创建素材</button></footer>
      </div>
    </div>

    <div v-if="sceneCatsOpen" class="drama-modal">
      <div class="drama-modal-card">
        <header><div><small>短剧素材库</small><h2>管理场景大类</h2></div><button @click="sceneCatsOpen=false">✕</button></header>
        <div class="readbox" style="margin-bottom:12px">场景不使用“所属”，只使用大类。大类可以在这里新增、改名、删除。</div>
        <div v-for="c in sceneCategories" :key="c.id" class="drama-row">
          <span><strong>{{ c.name }}</strong></span>
          <span class="drama-actions"><button @click="renameSceneCategory(c)">改名</button><button class="danger" @click="removeSceneCategory(c)">删除</button></span>
        </div>
        <div class="drama-inline"><input v-model="newCategory" placeholder="新增大类，例如：医院、学校"><button :disabled="busy" @click="createSceneCategory">添加</button></div>
        <footer><button class="primary" @click="sceneCatsOpen=false">关闭</button></footer>
      </div>
    </div>

    <div v-if="ruleCreateOpen" class="drama-modal">
      <div class="drama-modal-card">
        <header><div><small>规则库</small><h2>新建规则</h2></div><button @click="ruleCreateOpen=false">✕</button></header>
        <div class="drama-grid">
          <label>规则名称<input v-model="knowledgeTitle" placeholder="规则标题"></label>
          <label>类型<select v-model="knowledgeType"><option value="其他规则">其他规则</option><option value="skill">skill</option></select></label>
          <label v-if="knowledgeType==='skill'">技能编号<input v-model="knowledgeSkillId" placeholder="留空自动生成，例如 short-drama-h3-prompt"></label>
          <label><span class="field-head">读取时机<span class="info-tip" tabindex="0" aria-label="读取时机说明"><span class="info-mark">i</span><span class="info-pop"><strong>读取时机</strong><span v-for="item in TIMING_HELP" :key="item[0]"><b>{{ item[0] }}</b>：{{ item[1] }}</span></span></span></span><select v-model="knowledgeTiming"><option>创作前必读</option><option>执行前必读</option><option>按需参考</option><option>交付前检查</option></select></label>
          <label>读取方式<select v-model="knowledgeRead"><option v-for="item in READ_OPTIONS" :key="item[0]" :value="item[0]">{{ item[1] }}</option></select></label>
          <label>优先级<input v-model.number="knowledgePriority" type="number" min="1" max="5"></label>
        </div>
        <div class="drama-inline">
          <strong>适用任务</strong>
          <label v-for="task in TASK_OPTIONS" :key="task" class="check muted"><input type="checkbox" :value="task" v-model="knowledgeTaskSelection"> {{ task }}</label>
        </div>
        <div class="drama-inline">
          <strong>适用剧目</strong>
          <label class="check muted"><input type="checkbox" value="通用" v-model="knowledgeScopeSelection"> 通用</label>
          <label v-for="item in projects" :key="item.id" class="check muted"><input type="checkbox" :value="item.id" v-model="knowledgeScopeSelection"> {{ item.name }}</label>
        </div>
        <label>正文<textarea v-model="knowledgeBody" rows="10"></textarea></label>
        <footer><button @click="ruleCreateOpen=false">取消</button><button class="primary" :disabled="busy || !knowledgeTitle.trim()" @click="createKnowledgeFull">保存规则</button></footer>
      </div>
    </div>

    <div v-if="batchOpen" class="drama-modal">
      <div class="drama-modal-card">
        <header>
          <div><small>{{ batchMode === 'generate' ? '按提示词勾选，不自动全量，也不重抽' : '只处理当前选中且已完成一采的镜头' }}</small><h2>{{ batchMode === 'generate' ? '批量生成' : '批量二采' }}</h2></div>
          <button @click="batchOpen=false">✕</button>
        </header>
        <template v-if="batchMode === 'generate'">
          <p class="muted">只处理还没有视频的提示词；本次将生成 {{ batchChecked.length }} 条。</p>
          <div v-if="batchCandidates.length" class="drama-list">
            <div v-for="item in batchCandidates" :key="item.prompt_id" class="drama-row">
              <span>
                <label class="check"><input type="checkbox" :value="item.prompt_id" :checked="batchChecked.includes(item.prompt_id)" @change="toggleRef(item.prompt_id, batchChecked)"> 第{{ item.segment_no }}段 {{ item.pid }}</label>
                <small>{{ item.intro }} · {{ item.duration }} 秒 · {{ item.video_status || '未生成' }}</small>
              </span>
            </div>
          </div>
          <div v-else class="muted">没有可生成的提示词。</div>
        </template>
        <template v-else>
          <p class="muted">只处理当前选中且已完成一采的镜头；本次将提交 {{ batchSecondChecked.length }} 个。</p>
          <div v-for="item in batchSecond" :key="item.prompt_id" class="drama-row">
            <span><label class="check"><input type="checkbox" :value="item.segment_id" :checked="batchSecondChecked.includes(item.segment_id)" @change="toggleRef(item.segment_id, batchSecondChecked)"> 第{{ item.segment_no }}段 {{ item.pid }}</label><small>二采只对选中的视频执行</small></span>
          </div>
          <div v-if="!batchSecond.length" class="muted">没有等待二采的镜头。</div>
        </template>
        <p v-if="batchError" class="drama-error">{{ batchError }}</p>
        <footer>
          <button @click="batchOpen=false">关闭</button>
          <button v-if="batchMode === 'generate'" :disabled="busy || !batchChecked.length" @click="submitBatch">提交生成 {{ batchChecked.length }} 条</button>
          <button v-else :disabled="busy || !batchSecondChecked.length" @click="submitSecondPass">提交二采</button>
        </footer>
      </div>
    </div>
  </div>
</template>

<style scoped>
.drama{padding:26px 30px 70px;max-width:1500px;margin:auto}
.drama-head{display:flex;justify-content:space-between;gap:16px;align-items:flex-start;margin-bottom:18px}
.drama-head h1{font-size:26px;margin:4px 0 0}
.eyebrow{font-size:11px;letter-spacing:1px;color:#6f8a8a;margin:0}
.drama-actions{display:flex;gap:8px;align-items:center}
.drama-head select{border:1px solid #d5e0df;border-radius:7px;padding:7px 9px;background:#fff;font:inherit;max-width:260px}
.drama-context{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.drama-mode{font-size:11px;color:#287e65;background:#eaf6f0;padding:5px 10px;border-radius:999px;white-space:nowrap}
.drama-mode.live{color:#96601a;background:#fff5e8}
.boundchip{border:1px solid #cfe5dc;background:#f4fbf8;color:#287e65;padding:7px 12px;border-radius:999px;font-size:12px;white-space:nowrap}
.drama-heading{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;margin-bottom:18px}
.drama-heading h1{font-size:26px;letter-spacing:-.5px;margin:0 0 7px}
.drama-stats{display:flex;gap:9px;flex-wrap:wrap;margin-bottom:18px}
.stat{background:#fff;border:1px solid #e0e8e8;border-radius:10px;padding:10px 15px;display:flex;align-items:baseline;gap:8px}
.stat b{font-size:21px;line-height:1}
.stat small{font-size:11px;color:#829396;display:inline}
.drama-cardhead{display:flex;justify-content:space-between;gap:10px;align-items:flex-start;margin-bottom:10px}
.drama-progress{height:5px;background:#e8efed;border-radius:99px;overflow:hidden;margin:13px 0 8px}
.drama-progress i{display:block;height:100%;background:#5fbc9f}
.drama-two{display:grid;grid-template-columns:300px 1fr;gap:16px;align-items:start}
.projectside{padding:14px}
.projectside button{display:block;width:100%;text-align:left;border:1px solid transparent;background:transparent;padding:12px;border-radius:8px;margin-bottom:3px}
.projectside button:hover{background:#f5faf8}
.projectside button.active{background:#edf7f3;border-color:#c9e6dc}
.projectside strong{display:block;font-size:13px;margin-bottom:3px}
.projectside small{display:block;color:#889b9d;font-size:11px}
.drama-storyboard{display:grid;grid-template-columns:300px 1fr;gap:16px;align-items:start}
.seglist{padding:10px;max-height:720px;overflow:auto}
.seg{display:flex;justify-content:space-between;gap:8px;align-items:center;padding:10px 11px;border-radius:7px;cursor:pointer;border:1px solid transparent}
.seg:hover{background:#f5faf8}
.seg.active{background:#eaf6f1;border-color:#c6e4d9}
.seg b{font-size:13px}
.seg small{display:block;color:#889b9d;font-size:11px;margin-top:2px}
.drama-stack{display:grid;gap:10px}
.drama-variant{border:1px solid #e0e8e8;border-radius:9px;padding:10px 12px;background:#fff}
.drama-variant.selected{border-color:#197a70;box-shadow:0 0 0 2px #197a7014;background:#fbfefd}
.drama-variant-head{display:flex;justify-content:space-between;gap:10px;align-items:flex-start}
.drama-vthumb{width:58px;height:34px;border-radius:5px;background:linear-gradient(135deg,#315f5d,#4b8c7c);display:grid;place-items:center;color:#e0f3ec;font-size:10px;flex-shrink:0}
.drama-vthumb.empty{background:#f1f4f4;color:#8a9b9e}
.drama-clamp1{display:-webkit-box;-webkit-line-clamp:1;-webkit-box-orient:vertical;overflow:hidden}
.drama-chips{display:flex;gap:6px;flex-wrap:wrap}
.chip{border:1px solid #e0e8e8;background:#fff;border-radius:999px;padding:6px 12px;font-size:12px;color:#6d8287}
.chip.active{background:#197a70;border-color:#197a70;color:#fff}
.drama-tablewrap{overflow:auto;margin-top:12px}
.drama-tablewrap table{border-collapse:collapse;width:100%;text-align:left}
.drama-tablewrap th{font-size:11px;font-weight:500;color:#839397;background:#fafcfc;padding:11px 16px;white-space:nowrap}
.drama-tablewrap td{padding:12px 16px;border-top:1px solid #edf1f1;vertical-align:middle}
.drama-tablewrap tr.row{cursor:pointer}
.drama-tablewrap tr.row:hover td{background:#f8fbfa}
.drama-asset-thumb{width:100%;height:96px;border-radius:7px;background:linear-gradient(135deg,#244c4f,#3d7a6b);display:grid;place-items:center;color:#d8efe7;font-size:12px;margin-bottom:10px;overflow:hidden}
.drama-asset-thumb img{width:100%;height:100%;object-fit:cover}
.readbox{background:#f6f9f8;border:1px solid #e3ece9;border-radius:8px;padding:12px;font-size:12px;color:#71888a;line-height:1.7}
.pad{padding:20px}
.quiet{border-color:transparent;background:transparent}
.danger{color:#b75555}
.drama-row span:first-child{display:grid;gap:2px;min-width:0}
.drama-modules{display:flex;gap:4px;flex-wrap:wrap;border-bottom:1px solid #dce5e4;margin:0 0 16px}
.drama-modules button{border:0;border-bottom:2px solid transparent;background:transparent;padding:9px 15px;cursor:pointer;color:#607b7e;font:inherit}
.drama-modules button.active{border-bottom-color:#197a70;color:#1f5f56;font-weight:600}
.drama-actions button,.drama-inline button,.drama-row button,.drama-modal button{border:1px solid #d5e0df;border-radius:7px;background:#fff;padding:7px 11px;cursor:pointer;white-space:nowrap}
.drama-actions button.primary,.drama-inline button.primary,.drama-modal button.primary{background:#197a70;color:#fff;border-color:#197a70}
.drama button.quiet{background:transparent;border-color:transparent}
.drama-actions button{flex-shrink:0}
.drama-actions button:hover,.drama-inline button:hover,.drama-row button:hover{background:#f1f8f6}
.drama-actions button.primary:hover,.drama-inline button.primary:hover,.drama-modal button.primary:hover{background:#12665e}
.drama-inline{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:10px 0}
.field-head{display:flex;align-items:center;gap:6px}
.info-tip{position:relative;display:inline-flex;align-items:center;justify-content:center;width:16px;height:16px;border-radius:50%;background:#e8f3ef;color:#197a70;font-size:11px;font-weight:700;line-height:1;cursor:help;flex-shrink:0}
.info-tip:focus{outline:2px solid #8fc6b7;outline-offset:2px}
.info-pop{position:absolute;left:0;top:calc(100% + 8px);width:300px;padding:10px 12px;border-radius:8px;background:#1f3f42;color:#eef6f4;font-size:12px;font-weight:400;line-height:1.6;text-align:left;display:grid;gap:4px;opacity:0;visibility:hidden;pointer-events:none;transition:opacity .12s;z-index:90;box-shadow:0 10px 30px #122e3b33}
.info-tip:hover .info-pop,.info-tip:focus .info-pop{opacity:1;visibility:visible}
.info-pop strong{color:#fff;font-size:12px}
.info-pop b{color:#9fe0cf;font-weight:600}
.drama-inline label.check,.drama-modal-card label.check{display:flex;flex-direction:row;align-items:center;gap:6px}
.drama-inline label.check input[type="checkbox"],.drama-modal-card label.check input[type="checkbox"]{min-width:0;width:auto;margin:0;padding:0}
.drama-inline input,.drama-inline select,.drama-inline textarea,.drama-modal input,.drama-modal textarea,.drama-modal select{border:1px solid #d5e0df;border-radius:7px;padding:7px 9px;font:inherit;background:#fbfcfc}
.drama-inline input{min-width:160px}.drama-inline textarea{flex:1;min-width:220px}
.drama-panel{background:#fff;border:1px solid #e0e8e8;border-radius:12px;padding:18px;margin-bottom:16px}
.drama-panel h2{font-size:17px;margin:0 0 8px}
.drama-cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:12px;margin-top:12px}
.drama-card{border:1px solid #e0e8e8;border-radius:10px;padding:16px;cursor:pointer;background:#fbfcfc}
.drama-card:hover{border-color:#8fc6b7;background:#f5faf8}
.drama-card h3{margin:0 0 6px}.drama-card p{color:#72888c;font-size:12px;min-height:34px}
.drama-meta{display:flex;gap:10px;flex-wrap:wrap;color:#7d9196;font-size:11px;margin-top:8px}
.drama-tabs{display:flex;gap:4px;border-bottom:1px solid #e0e8e8;margin-top:14px;flex-wrap:wrap}
.drama-tabs button{border:0;border-bottom:2px solid transparent;border-radius:0;background:transparent;padding:9px 13px;cursor:pointer;color:#74898f}
.drama-tabs button.active{border-bottom-color:#197a70;color:#1f5f56;font-weight:600}
.drama-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.drama-doc{border:1px solid #e0e8e8;border-radius:9px;padding:12px;background:#fbfcfc}
.drama-doc p{font-size:12px;color:#71888a;line-height:1.7;white-space:pre-wrap}
.drama-list{display:grid;gap:6px;margin-top:10px}
.drama-row{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:9px 10px;border:1px solid #edf1f1;border-radius:8px;background:#fff;cursor:pointer}
.drama-row.active{border-color:#8fc6b7;background:#f1f9f6}
.drama-row span:first-child{display:grid;gap:2px;min-width:0}
.drama-row small{color:#849699;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:560px}
.drama-row small.drama-segment-intro{display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;white-space:normal;line-height:1.5}
.drama-row small.error-text{color:#a33a3a}
.drama-tag{font-size:11px;color:#287e65;background:#eaf6f0;border-radius:999px;padding:3px 8px;white-space:nowrap}
.drama-split{display:grid;grid-template-columns:300px 1fr;gap:16px;align-items:start;margin-top:10px}
.drama-detail{border:1px solid #e0e8e8;border-radius:9px;padding:14px;min-height:200px}
.drama-detail h3{margin:0 0 4px}.drama-sub{border-top:1px solid #edf1f1;margin-top:12px;padding-top:10px}
.drama-sub h4{margin:0 0 6px;font-size:13px}
.drama-error{background:#fdf0f0;color:#a33a3a;padding:9px 12px;border-radius:8px}
.drama-notice{background:#eaf6f0;color:#287e65;padding:9px 12px;border-radius:8px}
.drama-empty{padding:30px;text-align:center;color:#8c9b9c;font-size:12px}
.drama-modal{position:fixed;inset:0;background:#0d283650;display:flex;align-items:center;justify-content:center;padding:20px;z-index:50;overflow:auto}
.drama-modal-card{background:#fff;border-radius:14px;width:min(900px,96vw);padding:18px;box-shadow:0 24px 80px #122e3b2e}
.drama-modal-card header{display:flex;justify-content:space-between;gap:12px;align-items:flex-start;margin-bottom:12px}
.drama-modal-card h2{font-size:18px;margin:2px 0 0}
.drama-modal-card label{display:grid;gap:6px;font-size:12px;color:#627b81}
.drama-modal-card textarea{width:100%;font:inherit;line-height:1.7}
.drama-modal-card footer{display:flex;justify-content:flex-end;gap:8px;margin-top:12px}
.drama-modal-card h4{margin:0 0 8px;font-size:13px}
.drama-modal-card .drama-split{grid-template-columns:1fr 320px}
.version-pane{max-height:360px;overflow:auto;border:1px solid #e6edec;border-radius:9px;padding:10px}
.version-pane .drama-row{align-items:flex-start}
.drama-modal-card.drama-modal-doc{width:max(1200px,80vw);max-width:calc(100vw - 40px);height:80vh;max-height:80vh;display:flex;flex-direction:column;overflow:hidden;padding:20px}
.drama-modal-doc header,.drama-modal-doc footer{flex-shrink:0}
.drama-modal-doc footer{border-top:1px solid #edf1f1;margin-top:10px;padding-top:10px;background:#fff}
.drama-modal-doc .modal-scroll{flex:1;min-height:0;overflow:auto;display:flex;flex-direction:column;padding-right:4px}
.drama-modal-doc .drama-split{flex:1 0 auto;min-height:420px;align-items:stretch;margin-top:10px}
.drama-modal-doc .drama-split>div:first-child{display:flex;flex-direction:column;min-height:0}
.drama-modal-doc .version-pane{max-height:none;height:100%;overflow:auto}
.drama-modal-doc textarea{flex:1;min-height:240px;height:100%;resize:none}
.doc-pane{display:flex;flex-direction:column;min-height:0;flex:1}
.doc-pane>label{display:flex;flex-direction:column;min-height:0;flex:1}
.doc-pane .md-preview{flex:1;min-height:320px}
.doc-tabs{margin:0 0 8px;border-bottom:1px solid #e0e8e8;flex-shrink:0}
.doc-tabs button{padding:7px 12px}
.md-preview{color:#304b4f;font-size:13px;line-height:1.75;overflow:auto;min-height:0}
.md-preview.compact{max-height:150px;font-size:12px;line-height:1.65;color:#6f8589;background:#fbfcfc;border:1px solid #e6edec;border-radius:8px;padding:10px 12px}
.md-preview.compact.flush{border:0;background:transparent;padding:0;border-radius:0}
.md-preview h1,.md-preview h2,.md-preview h3,.md-preview h4,.md-preview h5,.md-preview h6{margin:16px 0 8px;line-height:1.35;color:#1f3f42}
.md-preview h1{font-size:22px}.md-preview h2{font-size:19px}.md-preview h3{font-size:16px}
.md-preview h4,.md-preview h5,.md-preview h6{font-size:14px}
.md-preview p{margin:0 0 10px}
.md-preview ul,.md-preview ol{margin:0 0 10px;padding-left:22px}
.md-preview li{margin:3px 0}
.md-preview blockquote{margin:0 0 10px;padding:4px 12px;border-left:3px solid #b9d8ce;color:#637b7f;background:#f7fbf9}
.md-preview pre{background:#f2f6f5;padding:10px 12px;border-radius:7px;overflow:auto;white-space:pre-wrap}
.md-preview code{background:#eef4f3;padding:1px 5px;border-radius:4px;font-family:Consolas,monospace;font-size:.92em}
.md-preview pre code{background:none;padding:0}
.md-preview table{border-collapse:collapse;width:100%;margin:0 0 12px;font-size:12px;display:block;overflow:auto}
.md-preview th,.md-preview td{border:1px solid #e0e8e8;padding:6px 8px;text-align:left;vertical-align:top}
.md-preview th{background:#f7faf9;font-weight:600}
.md-preview hr{border:0;border-top:1px solid #e0e8e8;margin:14px 0}
.md-preview a{color:#197a70;text-decoration:underline}
.md-preview img{max-width:100%}
.md-preview.compact h1,.md-preview.compact h2,.md-preview.compact h3{margin:8px 0 4px;font-size:13px}
.md-preview.compact p,.md-preview.compact ul,.md-preview.compact ol{margin-bottom:6px}
.ref-line{cursor:pointer}
.ref-line.active{background:#eaf6f0;border-radius:6px}
.chip .quiet{border:0;background:transparent;color:inherit;padding:0 4px}
.multiselect{position:relative;display:inline-block}
.multiselect-toggle{border:1px solid #d5e0df;border-radius:7px;background:#fff;padding:7px 10px;min-width:220px;text-align:left;cursor:pointer;font:inherit}
.multiselect-menu{position:absolute;top:calc(100% + 4px);left:0;z-index:60;width:420px;max-height:260px;overflow:auto;background:#fff;border:1px solid #d5e0df;border-radius:9px;box-shadow:0 16px 40px #122e3b26;padding:8px}
.multiselect-search{width:100%;border:1px solid #d5e0df;border-radius:7px;padding:6px 8px;font:inherit;margin-bottom:6px}
.multiselect-option{display:flex;align-items:center;gap:8px;height:44px;padding:0 6px;border-radius:6px;font-size:13px;color:#2d4a4d}
.multiselect-option:hover{background:#f2f8f6}
.multiselect-option small{color:#849699;font-size:11px;margin-left:auto;max-width:180px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.multiselect-foot{display:flex;justify-content:flex-end;border-top:1px solid #edf1f1;margin-top:6px;padding-top:6px}
@media(max-width:900px){.drama-grid,.drama-split{grid-template-columns:1fr}.drama-row small{max-width:220px}.drama-modal-card.drama-modal-doc{width:calc(100vw - 32px);height:80vh}}
</style>
