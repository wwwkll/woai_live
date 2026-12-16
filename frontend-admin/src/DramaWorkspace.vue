<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import type { Api, Row } from './api'
import SoundDesign from './SoundDesign.vue'
import DramaEdit from './DramaEdit.vue'
import DramaFeedback from './DramaFeedback.vue'
import ProjectKnowledge from './ProjectKnowledge.vue'
import StructuredDoc from './StructuredDoc.vue'
import ModelPreview from './ModelPreview.vue'
import VideoQueueDialog from './VideoQueueDialog.vue'
import { docSummary, parseDocContent, prettyJson } from './structuredDoc'
const projectKnowledgeView = ref<InstanceType<typeof ProjectKnowledge>>()
let returningToKnowledge=false
function openKnowledgeAsset(id:string,state:string,code:string){
  const suffix=state?'?'+new URLSearchParams({state_id:state,field:code}):''
  window.open('/api/drama/assets/'+id+'/file'+suffix,'_blank','noopener')
}
async function jumpKnowledge(link?:Row) {
  if(link?.other_project_id) {
    const next=projects.value.find(p=>p.id===link.other_project_id)
    if(!next){error.value='找不到对应项目';return}
    await openProject(next)
  }
  if(module.value!=='projects'){returningToKnowledge=true;emit('view','projects');module.value='projects';projectView.value='detail'}
  editingAsset.value=null
  await nextTick()
  if(link) await projectKnowledgeView.value?.locate(link.other_id||link.resource_id,link.episode_id||(link.state_id?'initial':''))
  document.getElementById('project-knowledge')?.scrollIntoView({block:'start'})
}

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
const sceneCatsOpen = ref(false)
const ruleCreateOpen = ref(false)
const avatars = ref<Row[]>([])
const projectRequests = ref<Row[]>([])
const requestListOpen = ref(false)
const respondOpen = ref(false)
const respondingRequest = ref<Row | null>(null)
const respondFile = ref<File | null>(null)
const respondPreviewUrl = ref('')
const respondGenMode = ref('')
const respondNegativePrompt = ref('')
const respondSourcePrompt = ref('')
const respondError = ref('')
const imageBatchBusy = ref(false)
const GEN_MODE_OPTIONS = [
  { value: 'text_to_image', label: '文生图' },
  { value: 'image_to_image', label: '图生图' },
  { value: 'reference_to_image', label: '参考生图' },
]
const pickerOpen = ref(false)
const pickerProjectId = ref('')
const pickerAssets = ref<Row[]>([])
const pickerType = ref('')
const pickerCat = ref('')
const pickerOwner = ref('')
const pickerSearch = ref('')
const pickerSelectedId = ref('')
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
const roleName = ref('')
const roleDesc = ref('')
const assetType = ref('人物参考')
const assetName = ref('')
const assetDesc = ref('')
const assetImageNo = ref('')
const assetDepends = ref('')
const assetMainRef = ref('')
const assetEditNo = ref('')
const assetEditDepends = ref('')
const assetEditMainRef = ref('')
const knowledgeTitle = ref('')
const knowledgeBody = ref('')
const editingDoc = ref<Row | null>(null)
const docDraft = ref('')
const docView = ref<'preview' | 'structured' | 'json' | 'edit'>('preview')
const docParsed = computed(() => parseDocContent(docDraft.value))
const docStructured = computed(() => docParsed.value.kind === 'json')
const docJsonText = computed(() => prettyJson(docParsed.value.data))
watch(docStructured, structured => {
  if (!structured && (docView.value === 'structured' || docView.value === 'json')) docView.value = 'preview'
})
const docVersions = ref<Row[]>([])
const editingPrompt = ref<Row | null>(null)
const promptDraft = ref('')
const promptVersions = ref<Row[]>([])
const knowledgeVersions = ref<Row[]>([])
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
const docCenterView = ref<'all' | 'episode'>('all')
const docCenterEpisode = ref('')
const docCenterEpisodeDocs = ref<Row[]>([])
const allProjectDocs = ref<Row[]>([])
const docScopeEdit = ref<'episode' | 'project'>('project')
const docScopeEpisodeEdit = ref('')
const editingKnowledge = ref<Row | null>(null)
const knowledgeDraft = ref('')
const knowledgeView = ref<'preview' | 'edit'>('preview')
const knowledgeTextarea = ref<HTMLTextAreaElement | null>(null)
const knowledgePreview = ref<HTMLElement | null>(null)

const knowledgeSegments = computed(() => parseSegmentDraft(knowledgeDraft.value))

function parseSegmentDraft(body: string) {
  const found: Record<string, { starts: number[], ends: number[] }> = {}
  ;(body || '').split('\n').forEach((line, index) => {
    const pattern = /【([^】]{1,12})段(开始|结束)】/g
    let match: RegExpExecArray | null
    while ((match = pattern.exec(line)) !== null) {
      const label = match[1].trim()
      const item = found[label] || (found[label] = { starts: [], ends: [] })
      ;(match[2] === '开始' ? item.starts : item.ends).push(index + 1)
    }
  })
  const chips: Row[] = []
  const issues: string[] = []
  let global: Row | null = null
  Object.keys(found).forEach(label => {
    const { starts, ends } = found[label]
    if (label === '全局说明') {
      if (starts.length === 1 && ends.length === 1 && ends[0] > starts[0]) {
        global = { label, title: '全局说明', startLine: starts[0], marker: '【全局说明开始】' }
      } else issues.push('全局说明标记不完整')
      return
    }
    if (!/^[A-Z]$/.test(label)) {
      issues.push(`分段名 ${label} 不是单个大写字母`)
      return
    }
    if (starts.length !== 1 || ends.length !== 1 || ends[0] <= starts[0]) {
      issues.push(`${label} 段标记不完整`)
      return
    }
    chips.push({ label, title: label + '段', startLine: starts[0], endLine: ends[0],
                 marker: `【${label}段开始】` })
  })
  chips.sort((a, b) => a.startLine - b.startLine)
  const ordered = chips.every((item, index) => index === 0
    || chips[index - 1].endLine < item.startLine)
  if (!ordered) issues.push('分段存在重叠或嵌套')
  const list: Row[] = []
  if (global) list.push(global)
  list.push(...chips)
  return { chips: list, issues,
           status: issues.length ? 'invalid' : (chips.length ? 'ok' : 'none') }
}

async function jumpToSegment(chip: Row) {
  const line = Number(chip.startLine) || 1
  if (knowledgeView.value === 'edit') {
    const area = knowledgeTextarea.value
    if (!area) return
    let offset = 0
    for (let index = 1; index < line; index += 1) {
      const next = knowledgeDraft.value.indexOf('\n', offset)
      if (next < 0) break
      offset = next + 1
    }
    area.focus()
    area.setSelectionRange(offset, offset)
    const lineHeight = parseFloat(getComputedStyle(area).lineHeight) || 20
    area.scrollTop = Math.max(0, (line - 1) * lineHeight - area.clientHeight / 3)
    return
  }
  const root = knowledgePreview.value
  if (!root) return
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  let node = walker.nextNode()
  while (node) {
    const text = node.nodeValue || ''
    const marker = String(chip.marker)
    if (text.indexOf(marker) >= 0) {
      const target = node.parentElement || root
      target.scrollIntoView({ block: 'start' })
      return
    }
    node = walker.nextNode()
  }
}

const editingRole = ref<Row | null>(null)
const roleEdit = ref<Row>({})
const roleLinkedAvatarId = ref('')
const roleRefOpen = ref(false)
const roleRefSearch = ref('')
const editingAsset = ref<Row | null>(null)
const assetDraft = ref('')
const assetFileInput = ref<HTMLInputElement | null>(null)
const assetFileVersion = ref(0)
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
const knowledgeType = ref('main')
const knowledgeSkillId = ref('')
const knowledgeParentSkillId = ref('')
const knowledgeSkillStatus = ref('enabled')
const knowledgeStageScope = ref<string[]>([])
const knowledgeLine = ref('rule')
const knowledgeKeywords = ref('')
const knowledgeTaskSelection = ref<string[]>(['写剧本'])
const knowledgeReviewStages = ref<string[]>([])
const knowledgeTiming = ref('创作前必读')
const knowledgeRead = ref('full')
const knowledgeScopeMode = ref<'general' | 'categories'>('general')
const knowledgeCategories = ref<string[]>([])
const ruleCategoryFilter = ref('')
const ruleTypeFilter = ref('')
const ruleStatusFilter = ref('enabled')
const ruleTaskFilter = ref('')
const ruleLineFilter = ref('')
const knowledgePriority = ref(2)
const knowledgeEdit = ref<Row>({})
const knowledgeFiles = ref<Row[]>([])
const knowledgeFileOpen = ref(-1)
const knowledgeFileReadonly = ref(true)
const knowledgeFileAdding = ref(false)
const knowledgeFileName = ref('')
const knowledgeFileContent = ref('')
const knowledgeFileError = ref('')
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
const refCookieLogin = ref<boolean | null>(null)
const refCookieMessage = ref('')
const refShowCookie = ref(false)
const refTaskChecked = ref<Record<string, string[]>>({})
const refNewIds = ref<string[]>([])
const refWatchToken = ref(0)
const refWatchingTaskId = ref('')
const refSelectedIndex = ref(-1)
const sources = ref<Row[]>([])
const sourceProgress = ref<Row | null>(null)
const sourceRefs = ref<Row[]>([])
const sourceCreateOpen = ref(false)
const sourceDraft = ref<Row>({ title: '', body: '' })
const sourceFile = ref<File | null>(null)
const sourceReader = ref<Row | null>(null)
const sourceRead = ref<Row | null>(null)
const sourceStart = ref(1)
const sourceEnd = ref(200)
const sourceRevision = ref<number | null>(null)
const sourceAppend = ref('')
const sourceRefOpen = ref(false)
const sourceRefDraft = ref<Row>({ document_id: '', revision: null, range: '', purpose: 'main', decision: '' })
const reviewOpen = ref(false)
const reviewStage = ref('写剧本')
const reviewLine = ref('rule')
const reviewTarget = ref<Row | null>(null)
const reviewPackage = ref<Row | null>(null)
const reviewError = ref('')
const reviewScheduler = ref<Row | null>(null)
const stageReviews = ref<Row[]>([])
const soundView = ref(false)
const soundPlan = ref<Row | null>(null)
const nextSourceGap = computed(() => {
  for (const episode of sourceProgress.value?.episodes || []) {
    for (const source of episode.sources || []) {
      if (source.gaps?.length) {
        return { episode, source, gap: source.gaps[0] }
      }
    }
  }
  return null
})

const TYPE_LABELS: Record<string, string> = {
  script: '改编剧本', director_design: '导演设计', storyboard: '分镜稿',
  handover: '前集交接', setting: '人设', character: '角色人设',
  world: '世界观', director_analysis: '导演分析稿',
  character_visual: '角色视觉', plot_plan: '剧情规划', operations: '运营',
  decision: '决策', research: '调研',
}
const FLOW_TYPES = ['script', 'director_design', 'storyboard']
const WORK_STAGE_OPTIONS = ['写剧本', '导演设计', '物理世界整理', '转分镜', '生图', '写提示词']
// 最后检查适用任务：六个工作环节都能有最后检查；生成/整理环节的审核由工作流步骤执行。
const REVIEW_STAGE_OPTIONS = WORK_STAGE_OPTIONS
const TASK_OPTIONS = [...WORK_STAGE_OPTIONS, '剪辑', '字幕拆解']
const LINE_OPTIONS = [
  { value: 'rule', label: '规则线' },
  { value: 'suggestion', label: '建议线' },
  { value: 'both', label: '两线' },
]
const LINE_FILTER_OPTIONS = LINE_OPTIONS.filter(item => item.value !== 'both')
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
  '声音': ['角色声音', '配音'],
}
const REF_STATUS: Record<string, string> = {
  queued: '排队中', running: '抓取中', completed: '成功', failed: '失败',
  rate_limited: '被限流', skipped: '已跳过', NO_SUBTITLE: '没有字幕',
  NOT_LOGGED_IN: '未登录', PAID: '付费或充电专属', PAID_REQUIRED: '付费或充电专属', RATE_LIMITED: '被限流',
  NETWORK: '网络失败',
}
const MODULE_TITLES: Record<string, string> = {
  projects: '项目', knowledge: '知识库', roles: '角色与演员', assets: '短剧素材库', integration: '剧情剪辑',
}

const currentEpisode = computed(() => episodes.value.find(e => e.id === episodeId.value) || null)
const currentDocs = computed(() => episodeDocs.value)
const projectDocRows = computed(() => projectDocs.value.filter(row => docScopeOf(row) === 'project'))
const PRIMARY_DOC_TYPES = ['script', 'director_design', 'storyboard', 'handover',
  'setting', 'world', 'plot_plan', 'director_analysis']
const STAGE_DOC_TYPES = ['script', 'director_design', 'storyboard']
function docScopeOf(row: Row) { return field(row, 'scope') === 'episode' ? 'episode' : 'project' }
function docScopeLabel(row: Row) {
  if (docScopeOf(row) !== 'episode') return '项目全局'
  const episode = episodes.value.find(item => item.id === field(row, 'episode_id'))
  return episode ? '第' + String(episode.no || 0).padStart(2, '0') + '集' : '集内'
}
function filterDocs(rows: Row[]) {
  const keyword = projectDocSearch.value.trim().toLowerCase()
  return rows.filter(row => {
    const type = field(row, 'type')
    const typeOk = !projectDocType.value
      || (projectDocType.value === '__other__'
        ? !PRIMARY_DOC_TYPES.includes(type) : type === projectDocType.value)
    return typeOk
      && (!keyword || [row.title, field(row, 'draft')].join(' ').toLowerCase().includes(keyword))
  })
}
function docTypeTags(rows: Row[]) {
  const types = new Set(rows.map(row => field(row, 'type')).filter(Boolean))
  const tags = [{ value: '', label: '全部' }]
  for (const key of PRIMARY_DOC_TYPES) {
    if (types.has(key)) tags.push({ value: key, label: TYPE_LABELS[key] })
  }
  if ([...types].some(type => !PRIMARY_DOC_TYPES.includes(type))) {
    tags.push({ value: '__other__', label: '其他' })
  }
  return tags
}
const docCenterTags = computed(() => docTypeTags(allProjectDocs.value))
const docCenterGroups = computed(() => {
  const rows = filterDocs(allProjectDocs.value)
  const groups = [{ key: 'project', label: '项目全局',
                    docs: rows.filter(row => docScopeOf(row) !== 'episode') }]
  const ordered = [...episodes.value].sort((a, b) => (a.no || 0) - (b.no || 0))
  for (const episode of ordered) {
    const docs = rows.filter(row => docScopeOf(row) === 'episode'
      && field(row, 'episode_id') === episode.id)
    if (docs.length) {
      groups.push({ key: episode.id,
                    label: '第' + String(episode.no || 0).padStart(2, '0') + '集 · ' + (episode.title || ''),
                    docs })
    }
  }
  return groups.filter(group => group.docs.length)
})
const episodeDocFiltered = computed(() => filterDocs(docCenterEpisodeDocs.value))
const globalDocReadonly = computed(() =>
  filterDocs(allProjectDocs.value.filter(row => docScopeOf(row) !== 'episode')))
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
const flowCards = computed(() => FLOW_TYPES.map(type => ({
  type, label: TYPE_LABELS[type],
  doc: episodeDocs.value.find(row => field(row, 'type') === type
    && row.status !== 'archived') || null,
})))
const primaryDocs = computed(() => flowCards.value.map(item => item.doc).filter(Boolean) as Row[])
const otherEpisodeDocs = computed(() =>
  episodeDocs.value.filter(row => !primaryDocs.value.some(item => item.id === row.id)))
const docRows = computed(() => docScope.value === 'project' ? projectDocRows.value : episodeDocs.value)
const refSources = computed(() => refEpisodes.value.filter(row => !row.is_summary))
const refSummaries = computed(() => refEpisodes.value.filter(row => row.is_summary))
const refPanelOpen = ref(false)
const refLibrarySearch = ref('')
const refRunningCount = computed(() => refTasks.value.filter(task =>
  task.status === 'queued' || task.status === 'running').length)
function refMatchSearch(row: Row, keyword: string) {
  if (!keyword) return true
  const text = [row.title, row.source?.up_name, row.source?.title, row.source?.bvid]
    .filter(Boolean).join(' ').toLowerCase()
  return text.includes(keyword)
}
const refVisibleSources = computed(() => {
  const keyword = refLibrarySearch.value.trim().toLowerCase()
  return refSources.value.filter(row => refMatchSearch(row, keyword))
})
const refVisibleSummaries = computed(() => {
  const keyword = refLibrarySearch.value.trim().toLowerCase()
  return refSummaries.value.filter(row => refMatchSearch(row, keyword))
})
const REQUEST_DONE = ['applied', 'resolved', 'merged', 'ignored', 'deleted']
const requestPending = (row: Row) => !REQUEST_DONE.includes(row.status || row.data?.status)
const pendingRequests = computed(() => requests.value.filter(requestPending))
const moduleTitle = computed(() => MODULE_TITLES[module.value] || '项目')
const ruleKnowledge = computed(() => knowledge.value.filter(row => field(row, 'kind') === 'rule'))
const skillParentOptions = computed(() => ruleKnowledge.value.filter(row =>
  field(row, 'type') === 'skill' && !field(row, 'parent_skill_id')
  && row.id !== editingKnowledge.value?.id))
const pendingProjectRequests = computed(() => projectRequests.value.filter(requestPending))
const pickerCats = computed(() => {
  const rows = pickerAssets.value.filter(row => !pickerType.value || field(row, 'type') === pickerType.value)
  return [...new Set(rows.map(row => field(row, 'cat1')).filter(Boolean))] as string[]
})
const pickerOwners = computed(() => [...new Set(pickerAssets.value
  .map(row => field(row, 'owner')).filter(Boolean))] as string[])
const pickerFiltered = computed(() => pickerAssets.value.filter(row =>
  (!pickerType.value || field(row, 'type') === pickerType.value)
  && (!pickerCat.value || field(row, 'cat1') === pickerCat.value)
  && (!pickerOwner.value || field(row, 'owner') === pickerOwner.value)
  && (!pickerSearch.value.trim() || [field(row, 'name'), field(row, 'desc'), field(row, 'owner'), field(row, 'cat1')]
    .join(' ').includes(pickerSearch.value.trim()))))
const respondAssetImageUrl = computed(() => {
  const asset = respondingRequest.value?.asset
  return asset && ['人物参考', '场景', '道具'].includes(asset.type)
    && (asset.media_key || asset.media_id) ? assetFileUrl(asset.id) : ''
})
const respondAssetAudioUrl = computed(() => {
  const asset = respondingRequest.value?.asset
  return asset && asset.type === '声音' && (asset.media_key || asset.media_id)
    ? assetFileUrl(asset.id) : ''
})
const assetCategoryOptions = computed(() => assetType.value === '场景'
  ? sceneCategories.value.map(item => item.name) : (ASSET_CATEGORIES[assetType.value] || []))
const editingAssetIsAudio = computed(() => field(editingAsset.value, 'type') === '声音')
const editingAssetFileUrl = computed(() => {
  const row = editingAsset.value
  return row && field(row, 'has_file') ? assetFileUrl(row.id) : ''
})
const assetRequiresRole = computed(() => ['人物参考', '道具'].includes(assetType.value)
  || (assetType.value === '声音' && ['角色声音', '配音'].includes(assetCat1.value)))
const assetOwnerFreeText = computed(() => false)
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

function field(row: Row | null, key: string) { return row?.data?.[key] ?? row?.[key] }
function names(rows: Row[] | undefined, key = 'title') {
  return (rows || []).map(row => row?.[key] || '').filter(Boolean).join('、') || '无'
}
function referenceNames(rows: Row[] | undefined) {
  return (rows || []).map(item => `第${item.episode_no}集第${item.segment_no}段${item.pid}`).join('、')
}
function sceneName(id: string) {
  return scenes.value.find(item => item.id === id)?.title || '未归属'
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
function docPreviewHtml(content: string, size = 200) {
  if (parseDocContent(content).kind === 'json') {
    return '<p class="doc-structured-summary">' + escapeHtml(docSummary(content, size)) + '</p>'
  }
  return renderMarkdown(short(content, size) || '还没有正文')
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
function promptSlotAsset(row: Row, kind: 'image' | 'audio', no: string) {
  const slots = field(row, 'slots') || {}
  const id = slots['ref_' + kind + '_' + no]
  return id ? assetById(id) : null
}
function promptPreviewHtml(text: string, row: Row | null) {
  const source = escapeHtml(text || '')
  // 没有槽位记录时无法判断编号指向哪个素材，保留原文，不显示空占位。
  if (!row || !Object.keys(field(row, 'slots') || {}).length) return source
  // 提示词里的 Picture/Audio 编号按槽位换成对应素材小图，便于核对引用是否指向正确资产。
  const chips: string[] = []
  const marked = source.replace(
    /(?:&lt;|＜|〈|【)\s*(Picture|Audio)\s*(\d+)\s*(?:&gt;|＞|〉|】)|(Picture|Audio)\s*(\d+)/gi,
    (match: string, wordA: string, noA: string, wordB: string, noB: string) => {
      const word = wordA || wordB
      const no = noA || noB
      const kind = word.toLowerCase() === 'picture' ? 'image' : 'audio'
      const label = (kind === 'image' ? 'Picture ' : 'Audio ') + no
      const asset = promptSlotAsset(row, kind, no)
      const name = escapeHtml(asset?.name || '')
      let chip = `<span class="prompt-ref-chip empty">${label}</span>`
      if (asset && kind === 'audio') {
        chip = `<span class="prompt-ref-chip audio" title="${name}">♪ ${label}${asset.name ? ' · ' + name : ''}</span>`
      } else if (asset && ['人物参考', '场景', '道具'].includes(field(asset, 'type'))) {
        chip = `<span class="prompt-ref-chip" title="${name}"><img src="${assetFileUrl(asset.id)}" alt="${name}"><span>${label}</span></span>`
      } else if (asset) {
        chip = `<span class="prompt-ref-chip" title="${name}">${label}</span>`
      }
      chips.push(chip)
      return `\u0000${chips.length - 1}\u0000`
    })
  return marked.replace(/\u0000(\d+)\u0000/g, (_: string, index: string) => chips[Number(index)])
}
function reviewLabel(row: Row) {
  const status = String(field(row, 'review_status') || '')
  const bypass = String(field(row, 'review_bypassed') || '')
  let label = ({
    none: '未审核', reviewing: '最后检查中', passed: '最后检查通过',
    failed: '最后检查不通过', skipped: '已跳过最后检查', error: '最后检查异常',
  } as Record<string, string>)[status] || ''
  if (status === 'passed' && field(row, 'review_partial')) label = '最后检查部分通过'
  else if (status === 'passed' && bypass) label = bypassLabel(bypass)
  const count = Number(field(row, 'review_count') || 0)
  return label ? (count ? label + ' · 已审' + count + '轮' : label) : ''
}

function bypassLabel(code: string) {
  return ({
    unconfigured: '未配置规则，已放行',
    limit: '次数上限，已放行',
    attempts_limit: '次数上限，已放行',
    partial_api_failure: '接口故障，未通过',
    model_error: '接口故障，已放行',
    timeout: '接口故障，已放行',
    simulation: '模拟运行，已放行',
  } as Record<string, string>)[code] || ('已放行：' + code)
}
function assetFileUrl(id: string) {
  return '/api/drama/assets/' + id + '/file' + (assetFileVersion.value ? '?v=' + assetFileVersion.value : '')
}
function statusLabel(status: string) { return REF_STATUS[status] || status || '' }
const REF_MODE_LABEL: Record<string, string> = { single: '单集', season: '合集', up: 'UP 主' }
function humanRefMode(mode: string) { return REF_MODE_LABEL[mode] || mode || '' }
function statusTone(status: string) {
  if (status === 'completed') return 'ok'
  if (status === 'queued' || status === 'running') return 'busy'
  if (status === 'skipped') return 'muted'
  return 'bad'
}
function niceRefTarget(task: Row) {
  const target = String(task.target || '')
  const bvid = (target.match(/BV[0-9A-Za-z]{10}/) || [])[0]
  if (bvid) return bvid
  const uid = (target.match(/space\.bilibili\.com\/(\d+)/) || [])[1] || (target.match(/^\d+$/) || [])[0]
  return uid ? 'UID ' + uid : target
}
function formatRefTime(value: number | string | undefined) {
  const seconds = Number(value)
  if (!seconds) return ''
  const date = new Date(seconds * 1000)
  if (Number.isNaN(date.getTime())) return ''
  const pad = (size: number) => String(size).padStart(2, '0')
  return `${date.getMonth() + 1}月${date.getDate()}日 ${pad(date.getHours())}:${pad(date.getMinutes())}`
}
function parseDepends(text: string) {
  // 每行一条："编号 关系说明"，编号必填、关系选填；最高 20 字符由后端校验。
  return text.split('\n').map(line => line.trim()).filter(Boolean).map(line => {
    const [no, ...rest] = line.split(/\s+/)
    return { image_no: (no || '').trim(), relation: rest.join(' ').trim() }
  }).filter(item => item.image_no)
}
function dependsText(row: Row) {
  const deps = field(row, 'depends_on') || []
  return (deps as Row[]).filter(d => d?.image_no)
    .map(d => d.image_no + (d.relation ? ' ' + d.relation : '')).join('\n')
}
function genModeText(row: Row | null) {
  const code = String(field(row, 'gen_mode') || '')
  return GEN_MODE_OPTIONS.find(item => item.value === code)?.label || ''
}
function requestImageUrl(row: Row | null) {
  const asset = row?.asset
  return asset && asset.type !== '声音' && (asset.media_key || asset.media_id)
    ? assetFileUrl(asset.id) : ''
}
function requestMainRefUrl(row: Row | null) {
  const main = String(field(row, 'main_image') || '')
  if (!main) return ''
  const target = (assets.value as Row[]).find(item => field(item, 'image_no') === main)
  return target && field(target, 'has_file') ? assetFileUrl(target.id) : ''
}
function imageNoLabel(row: Row) {
  const no = String(field(row, 'image_no') || '')
  const deps = (field(row, 'depends_on') || []) as { image_no?: string, relation?: string }[]
  const depText = deps.filter(d => d?.image_no)
    .map(d => d.image_no + (d.relation ? '（' + d.relation + '）' : '')).join('、')
  const main = String(field(row, 'main_image') || '')
  const parts = [no ? '编号 ' + no : '', depText ? '依赖 ' + depText : '',
                 main ? '主参考 ' + main : ''].filter(Boolean)
  return parts.join(' · ')
}
const imageRefOptions = computed(() => (assets.value as Row[])
  .filter(a => a.type !== '声音' && field(a, 'image_no') && a.id !== field(editingAsset.value, 'id'))
  .map(a => ({ no: field(a, 'image_no'), name: (a.name || '') + '（' + (a.type || '') + '）' }) as { no: string, name: string }))
function readLabel(value: string) {
  return value === 'summary' ? '摘要' : value === 'chapters' ? '按章节读取' : '强制全文'
}
function ruleKind(row: Row) {
  if (field(row, 'type') === 'skill') return 'skill'
  return isReviewRule(row) ? 'review' : 'main'
}
function ruleKindLabel(row: Row) {
  const kind = ruleKind(row)
  return kind === 'review' ? '最后检查' : kind === 'skill' ? 'Skill' : '主要规则'
}
function isReviewRule(row: Row) {
  return field(row, 'type') !== 'skill'
    && (field(row, 'tasks') || []).includes('最后检查')
}
function ruleTaskLabel(row: Row) {
  const values = ruleKind(row) === 'skill'
    ? (field(row, 'stage_scope') || [])
    : ruleKind(row) === 'review'
      ? (field(row, 'review_stages') || [])
      : (field(row, 'tasks') || [])
  return values.join('、') || '未指定'
}
function ruleLine(row: Row) {
  const value = field(row, 'line')
  if (value === 'rule' || value === 'suggestion' || value === 'both') return value
  return field(row, 'type') === 'skill' ? 'both' : 'rule'
}
function lineLabel(value: string) {
  if (value === 'suggestion') return '建议线'
  if (value === 'both') return '两线'
  return '规则线'
}
function ruleLineMatches(row: Row, line: string) {
  if (!line) return true
  const value = ruleLine(row)
  if (line === 'both') return value === 'both'
  return value === line || value === 'both'
}
function ruleTaskMatches(row: Row, task: string) {
  if (!task) return true
  const values = ruleKind(row) === 'skill'
    ? (field(row, 'stage_scope') || [])
    : ruleKind(row) === 'review'
      ? (field(row, 'review_stages') || [])
      : (field(row, 'tasks') || [])
  return values.includes(task)
}
const knowledgeEditType = computed({
  get() {
    if (field(knowledgeEdit.value, 'type') === 'skill') return 'skill'
    return isReviewRule(knowledgeEdit.value) ? 'review' : 'main'
  },
  set(value: string) {
    const row = knowledgeEdit.value
    if (!row) return
    if (value === 'skill') {
      row.type = 'skill'
      if (!Array.isArray(row.stage_scope)) row.stage_scope = []
      if (!['rule', 'suggestion', 'both'].includes(row.line)) row.line = 'both'
    } else if (value === 'review') {
      row.type = '其他规则'
      row.tasks = ['最后检查']
      if (!Array.isArray(row.review_stages)) row.review_stages = []
      row.line = row.line === 'suggestion' ? 'suggestion' : 'rule'
    } else {
      row.type = '其他规则'
      row.tasks = (row.tasks || []).filter((item: string) => item !== '最后检查')
      row.review_stages = []
      row.line = 'both'
    }
  },
})
function skillDescription(row: Row) {
  const explicit = field(row, 'description')
  if (explicit) return explicit
  const text = String(field(row, 'body') || '')
  const front = text.match(/^---\s*\n([\s\S]*?)\n---\s*\n/)
  if (front) {
    const line = front[1].match(/^\s*description:\s*(.+)$/im)
    if (line) return line[1].trim().replace(/^["']|["']$/g, '').slice(0, 200)
  }
  for (const line of text.split('\n')) {
    let value = line.trim()
    if (!value || value.startsWith('#') || value.startsWith('---')) continue
    value = value.replace(/^[-*+]\s+/, '').replace(/[*_`>#]/g, '').trim()
    if (value) return value.slice(0, 200)
  }
  return ''
}
function ruleScopeLabel(row: Row) {
  if (field(row, 'migration_pending')) return '待迁移确认'
  if (field(row, 'scope_mode') === 'categories') return (field(row, 'categories') || []).join('、')
  return field(row, 'scope_label') || '通用'
}
function ruleDisabled(row: Row) {
  return field(row, 'type') === 'skill'
    ? field(row, 'skill_status') === 'disabled'
    : field(row, 'enabled') === false
}

const categoryOptions = computed(() => {
  const groups = new Map<string, { value: string; names: string[] }>()
  for (const project of projects.value) {
    const value = String(project.style || '').trim()
    if (!value) continue
    const item = groups.get(value) || { value, names: [] }
    item.names.push(project.name)
    groups.set(value, item)
  }
  return [...groups.values()].sort((a, b) => b.names.length - a.names.length
    || a.value.localeCompare(b.value))
})

const categoryRuleCounts = computed(() => {
  const counts: Record<string, number> = {}
  for (const row of ruleKnowledge.value) {
    if (field(row, 'migration_pending') || field(row, 'scope_mode') !== 'categories') continue
    for (const value of field(row, 'categories') || []) {
      counts[value] = (counts[value] || 0) + 1
    }
  }
  return counts
})
const generalRuleCount = computed(() => ruleKnowledge.value.filter(row =>
  !field(row, 'migration_pending') && field(row, 'scope_mode') !== 'categories').length)

const filteredRuleKnowledge = computed(() => {
  let rows = ruleKnowledge.value
  if (ruleTypeFilter.value) {
    rows = rows.filter(row => ruleKind(row) === ruleTypeFilter.value)
  }
  if (ruleStatusFilter.value) {
    const wantDisabled = ruleStatusFilter.value === 'disabled'
    rows = rows.filter(row => ruleDisabled(row) === wantDisabled)
  }
  if (ruleTaskFilter.value) {
    rows = rows.filter(row => ruleTaskMatches(row, ruleTaskFilter.value))
  }
  if (ruleLineFilter.value) {
    rows = rows.filter(row => ruleLineMatches(row, ruleLineFilter.value))
  }
  const filter = ruleCategoryFilter.value
  if (!filter) return rows
  return rows.filter(row => {
    const pending = field(row, 'migration_pending')
    if (filter === '__pending__') return pending
    if (pending) return false
    if (filter === '__general__') return field(row, 'scope_mode') !== 'categories'
    return field(row, 'scope_mode') === 'categories'
      && (field(row, 'categories') || []).includes(filter)
  })
})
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
async function saveAndVerifyCookie() {
  if (!refCookie.value.trim()) return
  const data = await call('/reference/cookie', 'PUT', { cookie: refCookie.value.trim() })
  if (data) {
    refCookieConfigured.value = Boolean(data.configured)
    refCookieLogin.value = data.login === undefined ? null : data.login
    refCookieMessage.value = data.message || ''
    refCookie.value = ''
    notice.value = data.message || 'Cookie 已加密保存在本机'
  }
}
async function verifyRefCookie() {
  const data = await call('/reference/cookie/check', 'POST', {})
  if (data) {
    refCookieConfigured.value = Boolean(data.configured)
    refCookieLogin.value = data.login === undefined ? null : data.login
    refCookieMessage.value = data.message || ''
  }
}
async function clearRefCookie() {
  const data = await call('/reference/cookie', 'DELETE')
  if (data) {
    refCookieConfigured.value = false
    refCookieLogin.value = null
    refCookieMessage.value = ''
    notice.value = '已清除本机 Cookie'
  }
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
    if (returningToKnowledge) { returningToKnowledge=false; return }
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
function backToProject() { projectView.value = 'detail'; soundView.value = false }
function backToProjects() { project.value = null; episodes.value = []; projectView.value = 'list'; soundView.value = false }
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
  if(project.value?.id!==row.id){
    projectDocType.value=''
    projectDocSearch.value=''
    docCenterView.value='all'
    docCenterEpisode.value=''
    docCenterEpisodeDocs.value=[]
    allProjectDocs.value=[]
    roles.value=[]
    assets.value=[]
    sources.value=[]
  }
  project.value = row
  soundView.value = false
  episodeId.value = ''
  episodes.value = []
  episodeDocs.value = []
  scenes.value = []
  segments.value = []
  segment.value = null
  prompts.value = []
  requests.value = []
  const detail = await call('/projects/' + row.id)
  const current = detail || row
  project.value = current
  projectDraft.value = {
    ...current,
    image_style: current.image_style || 'realistic',
    default_roles: [...(field(current, 'default_roles') || [])],
  }
  episodes.value = detail?.episodes || []
  projectDocs.value = detail?.documents || []
  allProjectDocs.value = await call('/projects/' + current.id + '/documents') || []
  tab.value = 'overview'
  projectView.value = 'detail'
  if (episodes.value[0]) await selectEpisode(episodes.value[0].id)
  await loadProjectExtras()
  await loadReference()
  await loadQueue()
  await loadProjectRequests()
  await loadSources()
}

async function loadProjectExtras() {
  if (!project.value) return
  roles.value = await call('/projects/' + project.value.id + '/roles') || []
  assets.value = await call('/projects/' + project.value.id + '/assets') || []
  knowledge.value = await call('/knowledge?include_disabled=1') || []
  sceneCategories.value = await call('/projects/' + project.value.id + '/scene-categories') || []
  profiles.value = await call('/workflow-profiles') || []
  const avatarRows = await props.api('/avatars')
  avatars.value = Array.isArray(avatarRows) ? avatarRows : []
  const bound = await call('/knowledge?include_disabled=1&project_id=' + project.value.id) || []
  boundKnowledgeIds.value = bound.map((item: Row) => item.id)
}
async function loadProjectRequests() {
  if (!project.value) return
  projectRequests.value = await call('/projects/' + project.value.id + '/asset-requests') || []
}

function skillStatusLabel(value: unknown) {
  return value === 'disabled' ? '已停用' : value === 'draft' ? '草稿' : '启用'
}

async function toggleKnowledge(row: Row) {
  const next = field(row, 'enabled') === false
  const result = await call('/knowledge/' + row.id, 'PUT', {
    version: row.version, revision: field(row, 'revision'),
    enabled: next,
  })
  if (result) {
    knowledge.value = await call('/knowledge?include_disabled=1') || []
    notice.value = next ? '规则已启用' : '规则已停用，不再进入 MCP 上下文和审核'
  }
}

async function toggleDoc(row: Row) {
  const next = field(row, 'enabled') === false
  const result = await call('/documents/' + row.id, 'PUT', {
    version: row.version, revision: field(row, 'revision'),
    enabled: next,
  })
  if (result) {
    if (editingDoc.value?.id === row.id) editingDoc.value = result
    await reloadDocs()
    notice.value = next ? '文档已启用' : '文档已停用，不再进入 MCP 上下文和审核'
  }
}

async function reloadDocs() {
  if (project.value) {
    const projectId = project.value.id
    const detail = await call('/projects/' + projectId)
    if (detail) {
      project.value = detail
      episodes.value = detail.episodes || []
      projectDocs.value = detail.documents || []
    }
    allProjectDocs.value = await call('/projects/' + projectId + '/documents') || []
  }
  if (episodeId.value) {
    episodeDocs.value = await call('/episodes/' + episodeId.value + '/documents') || []
  }
  if(docCenterEpisode.value) await changeDocCenterEpisode(docCenterEpisode.value)
}

async function changeDocCenterEpisode(id: string) {
  const owner=project.value?.id
  docCenterEpisode.value = id
  docCenterEpisodeDocs.value = []
  if(!id)return
  const docs=await call('/episodes/' + id + '/documents')
  if(project.value?.id===owner && docCenterEpisode.value===id)docCenterEpisodeDocs.value=docs||[]
}

function openDocCreate() {
  if (!episodeId.value) docScope.value = 'project'
  docCreateOpen.value = true
}

async function selectEpisode(id: string) {
  episodeId.value = id
  docCenterEpisode.value = id
  episodeDocs.value = await call('/episodes/' + id + '/documents') || []
  docCenterEpisodeDocs.value = episodeDocs.value
  scenes.value = await call('/episodes/' + id + '/scenes') || []
  segments.value = await call('/episodes/' + id + '/segments') || []
  if (!scenes.value.some(item => item.id === sceneId.value)) {
    sceneId.value = scenes.value[0]?.id || ''
  }
  segment.value = null; prompts.value = []; requests.value = []
  imageRequests.value = null; imageDependencies.value = null
  imageRequestsState.value = 'idle'; imageRequestsError.value = ''
  imageSummary.value = null; imageSummaryState.value = 'idle'; imageSummaryError.value = ''
  imageSummaryToken += 1
  imageSummaryPending = null
  imageSelection.value = {}; videoSelection.value = {}; requestDetail.value = null
  planDetail.value = null; shotDetail.value = null
  timelineReference.value = null; timelineFrameId.value = ''; staleKeyframe.value = null
  keyframeRequestChoice.value = {}
  referenceScope.value = 'shot'; activeOpinionKey.value = ''
  opinionStates.value = {}; targetOpinionErrors.value = {}
  repairOpinions.value = []; repairOpinionsState.value = 'idle'; repairOpinionsError.value = ''
  repairOpinionsToken += 1; repairOpinionsPending = null
  sourceRefs.value = await call('/episodes/' + id + '/source-refs') || []
  stageReviews.value = await call('/stage-reviews?episode_id=' + id) || []
  soundPlan.value = await call('/episodes/' + id + '/sound-plan') || null
  if (segments.value[0]) await selectSegment(segments.value[0])
  await refreshTimelineResources()
}

/** 打回意见只要求正文；操作人、时间与是否回退由后台返回，缺字段时页面写明未记录，不猜。 */
type ReviewNote = {
  id?: string
  text?: string
  created?: string
  created_at?: string
  time?: string
  operator?: string
  by?: string
  /** 打回后是否已回退到上一生效版本；后台没返回时写未记录，不按猜测显示。 */
  reverted?: boolean
  returned?: boolean
  rollback?: boolean
  reverted_to_previous?: boolean
  action?: string
  kind?: string
}
type FrameReference = {
  asset_id: string
  media_key: string
  name: string
  purpose: string
  newly_generated: boolean
  used_in_video: boolean
  replacement_asset_id?: string
  feedback?: { status?: string; notes?: ReviewNote[] }
}

type SegmentKeyframe = {
  id: string
  segment_id: string
  shot: string
  frame: number
  status: string
  current: boolean
  changed_references: string[]
  image?: { asset_id?: string; media_key?: string }
  reference_images?: FrameReference[]
  grid?: { rows: number; columns: number; cells: { row: number; column: number; shot: string; purpose: string }[] }
  notes: ReviewNote[]
}
const keyframes = ref<SegmentKeyframe[]>([])
const timelineViewport = ref<HTMLElement | null>(null)
const timelineZoom = ref(48)
const timelineOffset = ref(0)
const timelineScrollLimit = ref(0)
const timelineVisibleWidth = ref(0)
const timelineOverview = ref<HTMLElement | null>(null)
let overviewDrag: { start: number; end: number; pointer: number; mode: 'move' | 'left' | 'right' } | null = null
const timelineFrameId = ref('')
const timelineReference = ref<{ frame: SegmentKeyframe; image: FrameReference } | null>(null)
/** 关键帧被替换后保留旧版本详情，让冲突原因与已填原文仍在输入处可见；不是当前版本，不可作为新提交目标。 */
const staleKeyframe = ref<SegmentKeyframe | null>(null)
/** 同镜同帧多张需求时用户明确选择的图位；未选时不自动取第一张，交由后台按当前画面核对或返回候选。 */
const keyframeRequestChoice = ref<Record<string, string>>({})

type ImageReferenceRow = {
  asset_id?: string
  media_key?: string
  name?: string
  purpose?: string
  status?: string
  version?: number | string
  /** 参考项在需求里的顺序（第几张参考图）。 */
  order?: number | string
  /** 来源图片需求编号；母版还没出图时也保留，用于占位归并与点击定位。 */
  request_id?: string
  /** 来源图片需求的图号，后台按本集索引或一次批量补全。 */
  source_image_no?: string
  /** 后台核对结果：已解析、未就绪、缺失、失效或循环依赖。 */
  state?: string
  status_label?: string
  /** 未就绪或失效的原因，含在等哪张图。 */
  reason?: string
}
type ImageRequestRow = {
  request_id: string
  image_no?: string
  shot?: string
  frame?: number
  segment_ids?: string[]
  purpose?: string
  status?: string
  status_label?: string
  revision?: number
  /** 后台返回的是生成参数对象（正文、负向提示词、生成方式、尺寸等），旧数据可能是纯文字。 */
  prompt?: unknown
  references?: ImageReferenceRow[]
  /** 后台缺料登记是 {order,purpose,reason,request_id} 对象数组；旧数据可能是文字。 */
  missing?: unknown
  level?: number
  selectable?: boolean
  selectable_reason?: string
  reuse_source?: Row | string
  actual?: Row
  history?: Row[]
  /** 后台返修视图返回的打回记录；缺字段时按未记录显示。 */
  notes?: ReviewNote[]
}
/** null 表示后台未提供图片需求接口；数组表示已读取（可能为空）。 */
const imageRequests = ref<ImageRequestRow[] | null>(null)
const imageDependencies = ref<Row | null>(null)
const imageRequestsLoading = ref(false)
/** 正式图片需求单独三态：读取失败要提示并可重试，不能显示成“未提供接口”。 */
const imageRequestsState = ref<'idle' | 'loading' | 'loaded' | 'unsupported' | 'error'>('idle')
const imageRequestsError = ref('')
/** 按集图片汇总：规划占位、复用与待补料统计，和正式需求分开读取（v1.6.2 §4.1）。 */
type ImageSummaryVersion = { document_id?: string; revision?: number }
type ImagePlanItem = {
  plan_key?: string
  shot?: string
  frame?: number
  purpose?: string
  status?: string
  status_label?: string
  segment_ids?: string[]
  image_no?: string
  request_id?: string
  missing?: string[] | string
  route?: string
  camera?: string
}
type ImageSummary = {
  project_id?: string
  episode_id?: string
  adopted?: { storyboard?: ImageSummaryVersion | null; image_plan?: ImageSummaryVersion | null }
  counts?: {
    positions?: number; planned?: number; registered?: number
    reused?: number; waiting?: number; ready?: number
  }
  count_note?: string
  plan_items?: ImagePlanItem[]
  unmatched?: { plan_key?: string; image_no?: string; shot?: string; reason?: string }[]
  waiting_items?: { segment_id?: string; shot?: string; frame?: number; reason?: string }[]
  reused_items?: { asset_id?: string; version?: number | string; kind?: string; shots?: string[] }[]
}
type ImageSummaryState = 'idle' | 'loading' | 'loaded' | 'unsupported' | 'error'
const imageSummary = ref<ImageSummary | null>(null)
const imageSummaryState = ref<ImageSummaryState>('idle')
const imageSummaryError = ref('')
let imageSummaryToken = 0
/** 同一集加载中复用同一个请求，避免 focus 与 visibilitychange 同发造成双读。 */
let imageSummaryPending: { owner: string; promise: Promise<void> } | null = null
const imageSelection = ref<Record<string, number>>({})
const episodePrompts = ref<Record<string, Row[]>>({})
const videoSelection = ref<Record<string, boolean>>({})
const videoDialogOpen = ref(false)
const videoEngine = ref<'tela' | 'comfyui'>('tela')
const videoSubmitting = ref(false)
const imageSubmitting = ref(false)
const queueDialogOpen = ref(false)
const hoverRequest = ref<{ request: ImageRequestRow; left: number; top: number; flip: boolean } | null>(null)
/** 浮窗按实际渲染尺寸再定位一次，长文本换行后也不会超出屏幕。 */
const hoverRequestPop = ref<HTMLElement | null>(null)
type ReferenceHover = {
  name: string
  purpose: string
  status: string
  source: string
  hint: string
  /** 这一张参考在需求里的位置与用途，例如“第1张·母版参考”。 */
  order?: string
  /** 同一来源被多个图位复用时列出全部使用位置。 */
  usage?: string
  /** 未就绪、失效或缺失的原因，含在等哪张图。 */
  reason?: string
  left: number
  top: number
}
/** 参考图片行的浮窗：成品图卡与占位卡共用同一套内容。 */
const hoverReference = ref<ReferenceHover | null>(null)
const hoverReferencePop = ref<HTMLElement | null>(null)
const requestDetail = ref<ImageRequestRow | null>(null)
const requestActionMode = ref<'' | 'replace' | 'restore'>('')
const requestActionError = ref('')
const requestActionAffected = ref<Row[]>([])
const requestActionBusy = ref(false)
const requestActionDraft = ref({ position: '', baseRevision: '', restoreRevision: '', mode: 'simple', note: '' })
/* ---------- 分镜台返修意见：统一意见服务（v1.6.2 §3.1、§6.1.3） ---------- */
type OpinionTargetType = 'request' | 'plan' | 'shot' | 'keyframe' | 'reference'
type OpinionScope = 'shot' | 'shared'
/** 一个可提意见的位置：只带实际存在的字段，提交时按目标类型整理成接口要求的结构。 */
type OpinionTarget = {
  key: string
  target_type: OpinionTargetType
  request_id?: string
  image_no?: string
  shot?: string
  frame?: number | null
  segment_ids: string[]
  base_revision?: number | string | null
  plan_key?: string
  purpose?: string
  keyframe_id?: string
  asset_version?: number | string | null
  reference_asset_id?: string
  reference_media_key?: string
  reference_name?: string
  reference_order?: number | null
  reference_scope?: OpinionScope
  reference_source_request_id?: string
  reference_usages?: string[]
  reference_version?: number | string | null
}
type OpinionResultView = {
  code: string; location: string; status: string; text: string; created: string
  verified: boolean; reused: boolean; note: string
}
/** 同一请求编号只服务一次未确认的提交；成功后清空，换内容或换位置也换新编号。 */
type OpinionAttempt = { clientId: string; text: string; targetSig: string }
type OpinionComposer = {
  text: string; lastAttempt?: OpinionAttempt; submitting: boolean
  error: string; message: string; switchNotice: string; result: OpinionResultView | null
}
type RepairOpinionRow = {
  key: string; opinion_id: string; opinion_code: string; client_request_id: string
  target_type: OpinionTargetType | ''; source: string; legacy_ids: string[]
  text: string; status: string; status_label: string; state: string
  created: string; operator: string; reverted: boolean | null; reject: boolean
  request_id: string; image_no: string; shot: string; frame: number | null
  segment_ids: string[]; plan_key: string; keyframe_id: string
  reference_asset_id: string; reference_media_key: string; reference_name: string
  reference_scope: OpinionScope | ''; reference_source_request_id: string
  reference_source_text: string; reference_locations_text: string
  revision: string; location_text: string; raw: Row
}
const EMPTY_OPINION_COMPOSER: OpinionComposer = {
  text: '', submitting: false, error: '', message: '', switchNotice: '', result: null,
}
const repairOpinions = ref<RepairOpinionRow[]>([])
const repairOpinionsState = ref<'idle' | 'loading' | 'loaded' | 'error'>('idle')
const repairOpinionsError = ref('')
let repairOpinionsToken = 0
let repairOpinionsMutationSeq = 0
let repairOpinionsPending: { owner: string; token: number; promise: Promise<RepairOpinionRow[]> } | null = null
/** 每个意见目标一份草稿与提交状态：换目标时互不带入，避免把上一张图的意见交给当前图。 */
const opinionStates = ref<Record<string, OpinionComposer>>({})
/** 最近一次操作的意见目标；只用于目标切换时提示核对，不参与提交。 */
const activeOpinionKey = ref('')
/** 参考图“仅改本镜 / 修改共享来源”；只有共享参考需要选择。 */
const referenceScope = ref<OpinionScope>('shot')
/** 规划占位与镜头详情复用段详情区：同一时间只显示一个详情，避免旧版位置叠在一起。 */
const planDetail = ref<ImagePlanCard | null>(null)
const shotDetail = ref<{ segment: Row; shot: string } | null>(null)
const targetOpinionErrors = ref<Record<string, string>>({})
/* 当前打开目标的规范意见位置：模板与提交共用，避免两处各算一套错绑。 */
const requestOpinionTarget = computed(() => requestDetail.value ? buildRequestOpinionTarget(requestDetail.value) : null)
const planOpinionTarget = computed(() => planDetail.value ? buildPlanOpinionTarget(planDetail.value) : null)
const shotOpinionTarget = computed(() => shotDetail.value ? buildShotOpinionTarget(shotDetail.value.segment, shotDetail.value.shot) : null)
const referenceOpinionTarget = computed(() => buildReferenceOpinionTarget())
const timelineReferenceUsageRows = computed(() => timelineReference.value
  ? referenceUsageRowsFor(timelineReference.value.frame, timelineReference.value.image) : [])
const timelineReferenceUsages = computed(() => timelineReferenceUsageRows.value.map(row => row.usage))
const timelineReferenceShared = computed(() => timelineReferenceUsages.value.length > 1)
const requestOpinionComposer = computed(() => opinionComposerFor(requestOpinionTarget.value))
const planOpinionComposer = computed(() => opinionComposerFor(planOpinionTarget.value))
const shotOpinionComposer = computed(() => opinionComposerFor(shotOpinionTarget.value))
const referenceOpinionComposer = computed(() => opinionComposerFor(referenceOpinionTarget.value))
const modelPreviewAsset = ref<Row | null>(null)
const modelUploadOpen = ref(false)
const modelUploadError = ref('')
const modelUploadBusy = ref(false)
const modelUploadFile = ref<File | null>(null)
const modelUploadRelated = ref<File[]>([])
let imageLoadToken = 0
let trackPan: { startX: number; startScroll: number } | null = null
/** 图片上传或生成成功即生效，不再有人工确认动作；只有用户打回才转待返修。 */
const keyframeStatusLabels: Record<string, string> = {
  pending: '已生效', changes_requested: '待返修', in_progress: '待返修',
  confirmed: '已生效', revised: '已返修',
}
function reviewNoteText(note: ReviewNote) {
  return String(note.text || '').trim()
}
/** 打回记录展示原因、操作人和时间；后台没返回的项写明未记录。 */
function reviewNoteMeta(note: ReviewNote) {
  const operator = String(note.operator || note.by || '')
  const created = String(note.created || note.created_at || note.time || '')
  return (operator ? '操作人：' + operator : '操作人未记录') + ' · ' + (created ? '时间：' + created : '时间未记录')
}
/** 打回后是否回退到上一生效版本；只按后台字段显示，缺失时写未记录。 */
function reviewNoteRollbackText(note: ReviewNote) {
  const record = note as Row
  const value = record.reverted ?? record.is_reverted ?? record.returned ?? record.returned_to_previous
    ?? record.rollback ?? record.rollback_to ?? record.reverted_to_previous ?? record.reverted_to
  if (value === false) return '是否回退：未回退'
  if (value === true) return '是否回退：已回退'
  if (typeof value === 'string' && value.trim()) {
    return /^(none|no|false|未回退|否)$/i.test(value.trim()) ? '是否回退：未回退' : '是否回退：已回退'
  }
  const action = String(record.action || record.kind || '')
  if (/回退|恢复|revert|rollback|restore/i.test(action)) return '是否回退：已回退'
  return '是否回退：未记录'
}
/** 打回记录一行展示原因、操作人、时间与是否回退，沿用原意见展示位置。 */
function reviewNoteDetail(note: ReviewNote) {
  return '打回原因：' + (reviewNoteText(note) || '原因未记录') + ' · ' +
    reviewNoteMeta(note) + ' · ' + reviewNoteRollbackText(note)
}
const currentKeyframes = computed(() => keyframes.value.filter(
  frame => frame.current && frame.segment_id === segment.value?.id,
))
const displayedKeyframes = computed(() => {
  const current = timelineFrameId.value
    ? currentKeyframes.value.filter(frame => frame.id === timelineFrameId.value)
    : currentKeyframes.value
  const stale = staleKeyframe.value
  if (!stale || currentKeyframes.value.some(frame => frame.id === stale.id)) return current
  if (current.some(frame => frame.id === stale.id)) return current
  /* 只查看某一当前关键帧时，不把旧版本混进别人的详情；旧版本被选中或查看全部时保留在末尾。 */
  if (timelineFrameId.value && timelineFrameId.value !== stale.id) return current
  return [...current, stale]
})
/** 本集参考使用位置索引：同一母版被多镜引用时，占位卡能列出全部使用位置。 */
const referenceUsages = computed(() => referenceUsageIndex(imageRequests.value || []))
const timelineSegments = computed(() => segments.value.map(row => {
  const frames = keyframes.value.filter(frame => frame.current && frame.segment_id === row.id)
  const grid = frames.find(frame => !frame.shot)
  const coverage = field(row, 'shot_coverage') as { shot: string; start: number; end: number }[] | undefined
  const routes = (field(row, 'shot_routes') || []) as { shot: string; frame_count: number }[]
  const shotDefs = coverage?.length ? coverage.map(item => ({ shot: item.shot, duration: item.end - item.start }))
    : [{ shot: '', duration: Number(field(row, 'duration')) || 1 }]
  const firstShot = shotDefs[0]?.shot || ''
  const promptItems = segmentPromptsFor(row.id).map(prompt => {
    const state = videoPromptState(prompt, row, firstShot)
    return { prompt, segment: row, ...state, checked: videoSelection.value[String(prompt.id)] === true }
  })
  const planCards = imagePlanCards()
  const shotRequests = new Map<string, ReturnType<typeof imageRequestsForShot>>()
  for (const item of shotDefs) shotRequests.set(item.shot, imageRequestsForShot(row.id, item.shot, firstShot))
  const segmentPlanItems = planCards.filter(card => card.segmentIds.includes(row.id) && !card.shot &&
    !planItemCoveredByRequest(card))
  return { row, grid, promptItems, planSummary: segmentPlanItems,
    planSummaryText: planStatusSummary(segmentPlanItems),
    planSummaryDetail: planStatusDetail(segmentPlanItems),
    planSummaryTitle: segmentPlanItems.map(card => card.title.replace(/\n/g, '；')).join('；'),
    shots: shotDefs.map(item => {
    const ownFrames = item.shot ? frames.filter(frame => frame.shot === item.shot) : frames.filter(frame => frame.shot)
    const shown = ownFrames.length ? ownFrames : grid ? [grid] : []
    const expected = routes.find(route => route.shot === item.shot)?.frame_count || 1
    const requiredFrames = new Set(projectRequests.value.filter(request =>
      !['deleted', 'ignored'].includes(request.status) && field(request, 'shot') === item.shot &&
      (field(request, 'segment_ids') || []).includes(row.id))
      .map(request => Number(field(request, 'frame')) || 1))
    const notes = shown.flatMap(frame => frame.notes)
    const references = new Map<string, { frame: SegmentKeyframe; image: FrameReference }>()
    for (const frame of shown) {
      for (const image of frame.reference_images || []) references.set(image.asset_id + ':' + image.media_key, { frame, image })
    }
    const referenceIssues = [...references.values()].filter(({ frame, image }) =>
      !frame.changed_references.includes(image.asset_id) &&
      ['changes_requested', 'in_progress'].includes(image.feedback?.status || ''))
    const hasIssue = referenceIssues.length > 0 ||
      shown.some(frame => ['changes_requested', 'in_progress'].includes(frame.status))
    const hasAll = requiredFrames.size ? [...requiredFrames].every(frame => ownFrames.some(own => own.frame === frame))
      : ownFrames.length >= expected || (!ownFrames.length && Boolean(grid))
    /* 关键帧上传或生成完成即生效，只有用户打回（待返修）才算没有图。 */
    const frameEffective = (frame: SegmentKeyframe) =>
      !['changes_requested', 'in_progress'].includes(frame.status)
    const status = hasIssue ? 'issue'
      : hasAll && shown.every(frameEffective) ? 'confirmed'
        : shown.length ? 'pending' : 'missing'
    const requests = shotRequests.get(item.shot) || []
    /* 参考图片行先显示已挂到关键帧的成品参考，再补需求里还没出图/没挂接的参考占位。 */
    const referencePlaceholders = shotReferencePlaceholders(
      requests, [...references.values()], referenceUsages.value)
    return { ...item, width: Math.max(42, Math.round(item.duration * timelineZoom.value)),
      frames: shown, references: [...references.values()], status, notes, referenceIssues,
      imageRequests: requests.map(request => ({
        ...request,
        previewUrl: shown.some(frame => sameRequestFrame(request, frame)) ? '' : request.previewUrl,
      })), referencePlaceholders,
      planItems: planCards.filter(card => card.segmentIds.includes(row.id) && Boolean(card.shot) &&
        card.shot === item.shot && !planItemCoveredByRequest(card)) }
  }) }
}))
const currentTimelineShots = computed(() => timelineSegments.value.flatMap(item => item.shots))
const allVideoPromptItems = computed(() => timelineSegments.value.flatMap(group => group.promptItems))
const selectedVideoPrompts = computed(() => allVideoPromptItems.value.filter(item => item.checked))
const selectedImageRows = computed(() => (imageRequests.value || []).filter(request => {
  const revision = imageSelection.value[String(request.request_id || '')]
  return revision !== undefined && revision === requestRevision(request) && request.selectable !== false
}))
const selectedImageCount = computed(() => selectedImageRows.value.length)
const missingImageRows = computed(() => (imageRequests.value || []).filter(request =>
  requestNeedsGeneration(request) && request.selectable !== false))
const imageRequestCounts = computed(() => {
  const rows = imageRequests.value || []
  return {
    total: rows.length,
    ready: rows.filter(request => request.selectable !== false && requestNeedsGeneration(request)).length,
    blocked: rows.filter(request => request.selectable === false).length,
    effective: rows.filter(request => requestIsEffective(request)).length,
  }
})
const imageCycleText = computed(() => {
  const cycles = (imageDependencies.value?.cycles || []) as any[]
  return cycles.map(cycle => Array.isArray(cycle) ? cycle.join(' → ')
    : String(cycle?.path || cycle?.cycle || cycle?.request_id || '')).filter(Boolean).join('；')
})
/** 五项分开计数：规划、正式需求、复用关系按各自实体统计，不相加成一个总数。 */
const imageSummaryCounts = computed(() => {
  const counts = (imageSummary.value?.counts || {}) as Row
  const summary = imageSummary.value
  return {
    positions: summaryNumber(counts, 'positions', 0),
    planned: summaryNumber(counts, 'planned', (summary?.plan_items || []).length),
    registered: summaryNumber(counts, 'registered', (summary?.plan_items || [])
      .filter(item => String(item.request_id || '')).length || (imageRequests.value || []).length),
    reused: summaryNumber(counts, 'reused', (summary?.reused_items || []).length),
    waiting: summaryNumber(counts, 'waiting', (summary?.waiting_items || []).length),
    ready: summaryNumber(counts, 'ready', 0),
  }
})
const imageSummaryCountNote = computed(() =>
  imageSummary.value?.count_note || '规划、正式需求、复用关系按各自实体统计，不能相加')
const unmatchedTimelineItems = computed(() => {
  const items: { key: string; kind: string; label: string; reason: string }[] = []
  const seen = new Set<string>()
  const summary = imageSummary.value
  if (summary) {
    /* 后端 unmatched 与 plan_items 可能指向同一个规划项，按规划项标识去重计数。 */
    const unmatchedKeys = new Set<string>()
    for (const item of summary.unmatched || []) {
      const planKey = String(item.plan_key || item.image_no || item.shot || '')
      if (unmatchedKeys.has(planKey)) continue
      unmatchedKeys.add(planKey)
      items.push({ key: 'unmatched:' + planKey, kind: '规划',
        label: String(item.image_no || item.plan_key || item.shot || '规划项'),
        reason: String(item.reason || '无法定位到本集分镜段') })
    }
    const segmentIds = new Set(segments.value.map(row => row.id))
    const shotsBySegment = new Map<string, Set<string>>()
    for (const group of timelineSegments.value) {
      shotsBySegment.set(group.row.id, new Set(group.shots.map(shot => shot.shot)))
    }
    const rendered = new Set<string>()
    for (const group of timelineSegments.value) {
      for (const card of group.planSummary) rendered.add(card.key)
      for (const shot of group.shots) for (const card of shot.planItems) rendered.add(card.key)
    }
    for (const card of imagePlanCards()) {
      if (rendered.has(card.key) || unmatchedKeys.has(card.key)) continue
      if (planItemCoveredByRequest(card)) continue
      const ownSegments = card.segmentIds.filter(id => segmentIds.has(id))
      let reason = ''
      if (!ownSegments.length) reason = '所属分镜段不在本集'
      else if (card.shot && !ownSegments.some(id => shotsBySegment.get(id)?.has(card.shot))) {
        reason = '镜头 ' + card.shot + ' 在本集分镜段中找不到'
      } else reason = '无法定位到本集时间轴'
      unmatchedKeys.add(card.key)
      items.push({ key: 'plan:' + card.key, kind: '规划', label: card.label, reason })
    }
  }
  const renderedRequests = new Set<string>()
  for (const group of timelineSegments.value) {
    for (const shot of group.shots) {
      for (const request of shot.imageRequests) {
        const key = requestKey(request)
        if (key) renderedRequests.add(key)
      }
    }
  }
  for (const request of imageRequests.value || []) {
    const key = requestKey(request)
    if (!key || renderedRequests.has(key) || seen.has('request:' + key)) continue
    seen.add('request:' + key)
    items.push({ key: 'request:' + key, kind: '正式需求',
      label: String(request.image_no || request.request_id),
      reason: request.shot ? '找不到对应分镜段或镜头 ' + request.shot : '找不到对应分镜段' })
  }
  return items
})
/** 等待事项与复用来源是独立明细，与五项统计分开列出，便于核对具体待补项和实际复用。 */
const imageSummaryWaitingItems = computed(() => (imageSummary.value?.waiting_items || []).map((item, index) => {
  const row = segments.value.find(segment => segment.id === item.segment_id)
  const segmentLabel = row ? '第' + (row.order ?? row.no) + '段' : String(item.segment_id || '分镜段未定位')
  const shotLabel = [item.shot, item.frame ? '第' + item.frame + '帧' : ''].filter(Boolean).join(' ')
  return {
    key: [item.segment_id, item.shot, item.frame, index].join(':'),
    label: [segmentLabel, shotLabel].filter(Boolean).join(' '),
    reason: String(item.reason || '缺料原因未说明'),
  }
}))
const imageSummaryReusedItems = computed(() => (imageSummary.value?.reused_items || []).map((item, index) => ({
  key: [item.asset_id, item.version, item.kind, index].join(':'),
  label: [item.kind, item.asset_id, item.version ? 'v' + item.version : ''].filter(Boolean).join(' · '),
  shots: (item.shots || []).filter(Boolean).join('、') || '镜头未记录',
})))
/** 时间轴上实际能看到的规划占位数（已登记正式需求、已撤出的不算）。 */
const visiblePlanCount = computed(() =>
  imagePlanCards().filter(card => !planItemCoveredByRequest(card)).length)
const timelineSummary = computed(() => {
  const shots = currentTimelineShots.value
  return {
    /* 已生效：所有必需帧都已上传或生成；待生成：缺帧或还没图；有意见：用户已打回待返修。 */
    confirmed: shots.filter(item => item.status === 'confirmed').length,
    missing: shots.filter(item => item.status === 'missing').length,
    pending: shots.filter(item => item.status === 'pending').length,
    issues: shots.filter(item => item.status === 'issue').length,
  }
})
function updateTimelineScroll() {
  const viewport = timelineViewport.value
  if (!viewport) return
  timelineOffset.value = viewport.scrollLeft
  timelineScrollLimit.value = Math.max(0, viewport.scrollWidth - viewport.clientWidth)
  timelineVisibleWidth.value = viewport.clientWidth
}
const timelineOverviewRange = computed(() => {
  const total = timelineScrollLimit.value + timelineVisibleWidth.value
  return total ? {
    start: timelineOffset.value / total,
    end: (timelineOffset.value + timelineVisibleWidth.value) / total,
  } : { start: 0, end: 1 }
})
function overviewPointer(event: PointerEvent) {
  const bounds = timelineOverview.value?.getBoundingClientRect()
  return bounds?.width ? (event.clientX - bounds.left) / bounds.width : 0
}
function startOverviewDrag(event: PointerEvent, mode: 'move' | 'left' | 'right') {
  if (event.button !== 0) return
  overviewDrag = { ...timelineOverviewRange.value, pointer: overviewPointer(event), mode }
  timelineOverview.value?.setPointerCapture?.(event.pointerId)
}
async function dragOverview(event: PointerEvent) {
  const drag = overviewDrag
  const viewport = timelineViewport.value
  if (!drag || !viewport?.clientWidth) return
  const delta = overviewPointer(event) - drag.pointer
  if (drag.mode === 'move') {
    viewport.scrollLeft = (drag.start + delta) * viewport.scrollWidth
    return
  }
  const minSpan = Math.min(1, viewport.clientWidth / currentTimelineShots.value.reduce(
    (width, shot) => width + Math.max(42, Math.round(shot.duration * 132)), 0))
  const start = drag.mode === 'left' ? Math.max(0, Math.min(drag.end - minSpan, drag.start + delta)) : drag.start
  const end = drag.mode === 'right' ? Math.min(1, Math.max(drag.start + minSpan, drag.end + delta)) : drag.end
  const targetWidth = viewport.clientWidth / (end - start)
  let low = 6
  let high = 132
  while (high - low > 1) {
    const zoom = Math.floor((low + high) / 2)
    const width = currentTimelineShots.value.reduce((sum, shot) => sum + Math.max(42, Math.round(shot.duration * zoom)), 0)
    if (width < targetWidth) low = zoom
    else high = zoom
  }
  timelineZoom.value = high
  await nextTick()
  viewport.scrollLeft = (drag.mode === 'left' ? end * viewport.scrollWidth - viewport.clientWidth
    : start * viewport.scrollWidth)
  updateTimelineScroll()
}
function jumpOverview(event: PointerEvent) {
  const view = timelineViewport.value
  if (view && event.button === 0) view.scrollLeft = overviewPointer(event) * view.scrollWidth - view.clientWidth / 2
}
function nudgeOverview(event: KeyboardEvent) {
  const view = timelineViewport.value
  if (!view || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  if (event.key === 'Home') view.scrollLeft = 0
  else if (event.key === 'End') view.scrollLeft = timelineScrollLimit.value
  else view.scrollLeft += event.key === 'ArrowLeft' ? -64 : 64
}
async function resizeTimeline(zoom: number, anchor?: number) {
  const viewport = timelineViewport.value
  const before = timelineZoom.value
  const x = anchor ?? (viewport?.clientWidth || 0) / 2
  const position = (viewport?.scrollLeft || 0) + x
  timelineZoom.value = Math.min(132, Math.max(6, zoom))
  await nextTick()
  if (viewport) viewport.scrollLeft = position * timelineZoom.value / before - x
  updateTimelineScroll()
}
function wheelTimeline(event: WheelEvent) {
  const viewport = timelineViewport.value
  if (!viewport) return
  if (event.shiftKey || Math.abs(event.deltaX) > Math.abs(event.deltaY)) {
    viewport.scrollLeft += event.deltaX || event.deltaY
    return
  }
  const cursor = event.clientX - viewport.getBoundingClientRect().left
  void resizeTimeline(timelineZoom.value - Math.sign(event.deltaY) * 6, cursor)
}
function fitTimeline() {
  const duration = segments.value.reduce((sum, row) => sum + (Number(field(row, 'duration')) || 1), 0)
  if (timelineViewport.value && duration) void resizeTimeline(Math.floor(timelineViewport.value.clientWidth / duration), 0)
}
watch(timelineViewport, (viewport, _, onCleanup) => {
  updateTimelineScroll()
  if (!viewport || typeof ResizeObserver === 'undefined') return
  const observer = new ResizeObserver(updateTimelineScroll)
  observer.observe(viewport)
  onCleanup(() => observer.disconnect())
}, { flush: 'post' })
watch(timelineSegments, () => updateTimelineScroll(), { flush: 'post' })

/* ---------- 图片需求、依赖层级与勾选（v1.6.2 §3、§6.1.1） ---------- */
function requestKey(request: ImageRequestRow) { return String(request.request_id || '') }
function requestRevision(request: ImageRequestRow) { return Number(request.revision ?? 0) }
/**
 * 图片生成、上传或复用完成即生效，不再要求人工确认（v1.6.2 图片与素材默认生效）。
 * 旧数据里的“已采用/待确认/confirmed”等状态一律按已生效显示。
 */
function requestIsEffective(request: ImageRequestRow) {
  const status = String(request.status || '')
  const text = status + ' ' + String(request.status_label || '')
  if (/生成中|排队|running|queued|submitting|失败|failed|stale|撤出|removed|草稿|draft|恢复/.test(text)) return false
  if (/已生效|已采用|已生成|已确认|待确认|已复用|同图复用|confirmed|adopted|effective|review|generated|reused|completed/i.test(text)) return true
  return Boolean(request.actual && (request.actual.adopted || request.actual.current || request.actual.asset_id))
}
/* 时间轴只显示正式文件；已退回或已换版的旧图仍留在历史，不作为当前缩略图。 */
const failedTimelinePreviews = ref(new Set<string>())
const selectedTimelineImage = ref('')
const timelineZoomDialog = ref<HTMLDialogElement | null>(null)
const timelineZoomImage = ref<{ url: string; label: string } | null>(null)
const timelineZoomFailed = ref(false)
watch(episodeId, () => {
  selectedTimelineImage.value = ''
  failedTimelinePreviews.value.clear()
  closeTimelineZoom()
})
function smallTimelineImage(url: string) {
  return url.replace(/^(\/api\/drama\/assets\/[^/]+)\/file(?=\?|$)/, '$1/preview')
}
function keyframeThumbnail(frame: SegmentKeyframe, reference?: FrameReference) {
  const file = reference || frame.image
  const original = reference ? timelineReferenceUrl(frame, reference) : keyframeUrl(frame)
  // 旧版关键帧及已换版的参考图必须保留当次文件，不能误用同编号的新素材。
  if (!frame.current || (reference && frame.changed_references.includes(reference.asset_id))) return original
  return smallTimelineImage(timelineAssetPreview(file)) || original
}
function chooseTimelineImage(key: string) {
  selectedTimelineImage.value = key
  requestDetail.value = null
  timelineReference.value = null
  timelineFrameId.value = ''
  hideRequestPopover()
  hideReferencePopover()
}
function finishedReferenceKey(frame: SegmentKeyframe, image: FrameReference) {
  return 'ref:' + frame.id + ':' + image.asset_id + ':' + image.media_key
}
function frameTileLabel(frame: SegmentKeyframe) {
  return frame.shot ? frame.shot + ' · 第 ' + frame.frame + ' 帧' : '分镜参考图'
}
async function openTimelineZoom(url: string, label: string) {
  if (!url) return
  hideRequestPopover()
  hideReferencePopover()
  timelineZoomFailed.value = false
  timelineZoomImage.value = { url, label }
  await nextTick()
  const dialog = timelineZoomDialog.value
  if (dialog && !dialog.open) {
    if (typeof dialog.showModal === 'function') dialog.showModal()
    else dialog.setAttribute('open', '')
  }
}
function closeTimelineZoom() {
  const dialog = timelineZoomDialog.value
  if (dialog?.open) {
    if (typeof dialog.close === 'function') dialog.close()
    else dialog.removeAttribute('open')
  }
  timelineZoomImage.value = null
  timelineZoomFailed.value = false
}
function timelineAssetPreview(file: Row | undefined) {
  const assetId = String(file?.asset_id || '')
  const mediaKey = String(file?.media_key || '')
  if (!assetId || !mediaKey || (file?.mime && !String(file.mime).startsWith('image/'))) return ''
  const listed = assets.value.find(row => String(row.id) === assetId)
  const currentMediaKey = listed ? field(listed, 'media_key') : ''
  if (currentMediaKey && currentMediaKey !== mediaKey) return ''
  return '/api/drama/assets/' + encodeURIComponent(assetId) + '/file?v=' + encodeURIComponent(mediaKey)
}
function requestPreviewUrl(request: ImageRequestRow) {
  if (!requestIsEffective(request) || /rework|待返修/.test(String(request.status || '') + ' ' + String(request.status_label || ''))) return ''
  return timelineAssetPreview(request.actual)
}
function sameRequestFrame(request: ImageRequestRow, frame: SegmentKeyframe) {
  return Boolean(request.actual?.asset_id && request.actual?.media_key && request.shot &&
    request.shot === frame.shot && Number(request.frame) === frame.frame &&
    request.actual.asset_id === frame.image?.asset_id && request.actual.media_key === frame.image?.media_key)
}
function requestNeedsGeneration(request: ImageRequestRow) {
  const status = String(request.status || '')
  if (/生成中|排队|running|queued|submitting/.test(status)) return false
  return !requestIsEffective(request)
}
function requestStatusText(request: ImageRequestRow) {
  if (requestIsEffective(request)) return '已生效'
  return effectiveText(String(request.status_label || request.status || '状态未提供'))
}
/** 对外文案统一为“已生效”：旧后台或旧数据里的“已采用”不再显示。 */
function effectiveText(text: string) {
  return String(text || '').replace(/尚未采用/g, '尚未生效').replace(/已采用/g, '已生效')
}
/* ---------- 生成参数与缺料：后台返回对象，页面统一转人话（v1.6.2 生图流程） ---------- */
function isPlainObject(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value)
}
/** 未知结构统一显示带缩进的 JSON 文本；循环引用等无法序列化时退回原值，不显示 [object Object]。 */
function structuredText(value: unknown) {
  if (value === null || value === undefined) return ''
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  const json = prettyJson(value)
  return json || String(value)
}
const GEN_MODE_TEXT: Record<string, string> = {
  text_to_image: '文生图', image_to_image: '图生图', reference_to_image: '参考生图',
  txt2img: '文生图', img2img: '图生图', edit_image: '编辑图片',
}
function generationModeText(value: unknown) {
  const text = String(value || '').trim()
  if (!text) return ''
  return GEN_MODE_TEXT[text] || effectiveText(text)
}
type RequestPromptBlock = { label: string; text: string; code: boolean }
/** 提示词按正文、负向提示词、生成方式等拆开；正文保留换行，未识别字段用缩进 JSON 展示。 */
function requestPromptBlocks(request: ImageRequestRow) {
  const prompt = request.prompt
  if (prompt === null || prompt === undefined || prompt === '') return [] as RequestPromptBlock[]
  if (typeof prompt === 'string') return [{ label: '提示词', text: prompt, code: false }]
  if (!isPlainObject(prompt)) return [{ label: '提示词', text: structuredText(prompt), code: true }]
  const blocks: RequestPromptBlock[] = []
  const push = (label: string, value: unknown) => {
    if (value === null || value === undefined || value === '') return
    if (Array.isArray(value) && !value.length) return
    if (isPlainObject(value) && !Object.keys(value).length) return
    const text = typeof value === 'string' ? value : structuredText(value)
    blocks.push({ label, text, code: typeof value !== 'string' })
  }
  push('提示词正文', prompt.gen_prompt)
  push('负向提示词', prompt.negative_prompt)
  if (prompt.gen_mode) blocks.push({ label: '生成方式', text: generationModeText(prompt.gen_mode), code: false })
  push('基准提示词', prompt.source_prompt)
  if (prompt.image_width || prompt.image_height) {
    blocks.push({ label: '尺寸',
      text: String(prompt.image_width || '?') + ' × ' + String(prompt.image_height || '?'), code: false })
  }
  push('用途', prompt.asset_purpose)
  push('工作流', prompt.image_workflow_id)
  const known = new Set(['gen_prompt', 'negative_prompt', 'gen_mode', 'source_prompt',
    'image_workflow_id', 'image_width', 'image_height', 'asset_purpose'])
  const extra: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(prompt)) {
    if (known.has(key) || value === null || value === undefined || value === '') continue
    extra[key] = value
  }
  if (Object.keys(extra).length) blocks.push({ label: '其他生成参数', text: structuredText(extra), code: true })
  return blocks
}
/** 时间轴卡片只放一句话，取提示词正文首行，不把整段参数塞进小卡。 */
function requestPromptSummary(request: ImageRequestRow) {
  for (const block of requestPromptBlocks(request)) {
    if (block.code || block.label === '生成方式' || block.label === '尺寸' || block.label === '用途') continue
    const text = block.text.replace(/\s+/g, ' ').trim()
    if (text) return text.slice(0, 80)
  }
  return ''
}
type RequestMissingRow = { order: number; purpose: string; reason: string; requestId: string }
/** 缺料项统一成“第几张、用途、原因”，每项单独一行，不再直接拼接对象。 */
function requestMissingRows(request: ImageRequestRow) {
  if (requestIsEffective(request)) return [] as RequestMissingRow[]
  const raw = request.missing
  const list = Array.isArray(raw) ? raw : raw === null || raw === undefined || raw === ''
    ? [] : [raw]
  const rows: RequestMissingRow[] = []
  for (const item of list) {
    if (item === null || item === undefined || item === '') continue
    if (typeof item === 'string' || typeof item === 'number' || typeof item === 'boolean') {
      rows.push({ order: 0, purpose: '', reason: String(item), requestId: '' })
      continue
    }
    if (!isPlainObject(item)) {
      rows.push({ order: 0, purpose: '', reason: structuredText(item), requestId: '' })
      continue
    }
    const order = Number(item.order)
    rows.push({
      order: Number.isFinite(order) && order > 0 ? order : 0,
      purpose: String(item.purpose || item.label || ''),
      reason: String(item.reason || item.message || ''),
      requestId: String(item.request_id || ''),
    })
  }
  return rows
}
/** 例：第2张：同步道母版画风参考（参考图没有可用文件）；提示词缺项写作“提示词（生图提示词尚未提交）”。 */
function missingItemText(item: RequestMissingRow) {
  const purpose = item.purpose || (item.order ? '第 ' + item.order + ' 张参考图' : '缺项')
  const head = item.order ? '第' + item.order + '张：' + purpose : purpose
  const reason = item.reason ? '（' + item.reason + '）' : ''
  const source = !item.purpose && item.requestId ? ' · 需求 ' + item.requestId : ''
  return head + reason + source
}
/** 规划缺料可能是文字或对象，统一转成可读文本。 */
function missingValueText(value: unknown): string {
  if (value === null || value === undefined || value === '') return ''
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
    return String(value)
  }
  if (Array.isArray(value)) return value.map(missingValueText).filter(Boolean).join('、')
  if (isPlainObject(value)) {
    const row: RequestMissingRow = {
      order: Number(value.order) > 0 ? Number(value.order) : 0,
      purpose: String(value.purpose || value.label || ''),
      reason: String(value.reason || value.message || ''),
      requestId: String(value.request_id || ''),
    }
    if (row.purpose || row.reason || row.order) return missingItemText(row)
  }
  return structuredText(value)
}
/** 真正的生成失败才用错误样式；缺料、未备齐、未生成都按待补提示。 */
function requestFailureText(request: ImageRequestRow) {
  const label = String(request.status_label || '').trim()
  const status = String(request.status || '').trim()
  const failurePattern = /失败|错误|异常|failed|error/i
  if (failurePattern.test(label) || failurePattern.test(status)) {
    if (label) return effectiveText(label)
    return status === 'error' ? '生成出错' : '生成失败'
  }
  const failed = requestMissingRows(request).find(item => /失败|错误|异常|failed|error/i.test(item.reason))
  return failed ? missingItemText(failed) : ''
}
function requestMissingText(request: ImageRequestRow) {
  if (requestIsEffective(request)) return ''
  const parts: string[] = []
  const rows = requestMissingRows(request)
  if (rows.length) {
    parts.push('缺：' + rows.map(item => item.order
      ? '第' + item.order + '张' + (item.purpose ? ' ' + item.purpose : '')
      : (item.purpose || '缺项')).join('、'))
  }
  if (request.selectable === false) parts.push(effectiveText(String(
    request.selectable_reason || '当前不可生成，原因未说明')))
  return parts.join('；')
}
function requestReuseText(request: ImageRequestRow) {
  const source = request.reuse_source
  if (!source) return ''
  if (typeof source === 'string') return effectiveText(source)
  return [source.image_no, source.shot, source.request_id].filter(Boolean).join(' · ')
}
function requestReferencesText(request: ImageRequestRow) {
  const references = request.references || []
  return references.map(item => [item.name, effectiveText(String(item.status || ''))].filter(Boolean).join('（') +
    (item.status ? '）' : '')).filter(Boolean).join('、')
}
/** 按段首关键帧与提示词实际引用核对本段视频是否引用这张图，不用整段图片统一判断。 */
function requestVideoUsage(request: ImageRequestRow) {
  const assetIds = new Set((request.references || []).map(item => item.asset_id).filter(Boolean))
  if (!assetIds.size) return '本段视频引用未记录'
  const segmentIds = request.segment_ids || []
  const matched = segmentIds.some(segmentId => segmentPromptsFor(segmentId).some(prompt =>
    ((field(prompt, 'refs') || []) as string[]).some(assetId => assetIds.has(assetId))))
  return matched ? '本段视频引用该图' : '本段视频未引用该图'
}
/* ---------- 规划占位：把按集汇总中的规划项落到时间轴（v1.6.2 §4.1） ---------- */
type PlanStatusKind = 'to_prepare' | 'to_supply' | 'to_generate' | 'generating'
  | 'reused' | 'adopted' | 'generated' | 'removed' | 'unknown'
/** 后端 status 是英文内部码，中文只在 status_label；中文仅作旧数据兜底识别。 */
const PLAN_STATUS_KINDS: Record<string, PlanStatusKind> = {
  to_prepare: 'to_prepare', to_supply: 'to_supply', to_generate: 'to_generate',
  generating: 'generating', reused: 'reused', adopted: 'adopted', effective: 'adopted',
  generated: 'generated', removed: 'removed',
  '待备图': 'to_prepare', '待补料': 'to_supply', '待生成': 'to_generate',
  '生成中': 'generating', '已复用': 'reused', '已采用': 'adopted', '已生效': 'adopted',
  '已生成': 'generated', '已撤出时间轴': 'removed',
}
const PLAN_STATUS_LABELS: Record<PlanStatusKind, string> = {
  to_prepare: '待备图', to_supply: '待补料', to_generate: '待生成',
  generating: '生成中', reused: '已复用', adopted: '已生效',
  generated: '已生成', removed: '已撤出时间轴', unknown: '状态未提供',
}
function planStatusKind(item: ImagePlanItem): PlanStatusKind {
  const byCode = PLAN_STATUS_KINDS[String(item.status || '').trim()]
  if (byCode) return byCode
  const label = String(item.status_label || '').trim()
  const byLabel = PLAN_STATUS_KINDS[label]
  if (byLabel) return byLabel
  if (label.includes('备图')) return 'to_prepare'
  if (label.includes('补料') || label.includes('缺料')) return 'to_supply'
  if (label.includes('生成中')) return 'generating'
  if (label.includes('待生成')) return 'to_generate'
  if (label.includes('复用')) return 'reused'
  if (label.includes('生成')) return 'generated'
  if (label.includes('生效') || label.includes('采用')) return 'adopted'
  return 'unknown'
}
type ImagePlanCard = {
  key: string
  raw: ImagePlanItem
  kind: PlanStatusKind
  shot: string
  frame: number
  segmentIds: string[]
  status: string
  statusLabel: string
  label: string
  purpose: string
  missingText: string
  sourceText: string
  reuseText: string
  reasonText: string
  statusClass: string
  title: string
}
function summaryNumber(counts: Row, key: string, fallback: number) {
  const value = Number(counts[key])
  return Number.isFinite(value) ? value : fallback
}
function planItemKey(item: ImagePlanItem) {
  const explicit = String(item.plan_key || item.image_no || '')
  if (explicit) return explicit
  return [item.shot, item.frame, item.purpose].filter(value => value !== undefined && value !== '')
    .join(':') || 'plan'
}
function planItemMissingText(item: ImagePlanItem) {
  if (Array.isArray(item.missing)) return item.missing.map(missingValueText).filter(Boolean).join('、')
  return missingValueText(item.missing)
}
function planReuseText(item: ImagePlanItem) {
  const shot = String(item.shot || '')
  const match = (imageSummary.value?.reused_items || []).find(row =>
    (row.shots || []).map(String).includes(shot))
  if (!match) return ''
  return [match.kind, match.asset_id, match.version ? 'v' + match.version : ''].filter(Boolean).join(' · ')
}
function imagePlanCard(item: ImagePlanItem): ImagePlanCard {
  const kind = planStatusKind(item)
  const status = String(item.status || '')
  const label = String(item.image_no || item.plan_key || item.shot || '规划项')
  const shot = String(item.shot || '')
  const frame = Number(item.frame || 0)
  const missingText = planItemMissingText(item)
  const reuseText = kind === 'reused' ? planReuseText(item) : ''
  const sourceText = [shot, frame ? '第' + frame + '帧' : ''].filter(Boolean).join(' · ')
  const reasons: string[] = []
  if (kind === 'to_prepare') reasons.push('备图未放行，暂不可生成')
  else if (kind === 'to_supply') reasons.push(missingText ? '缺料未补齐，暂不可生成' : '待补料，暂不可生成')
  else if (kind === 'reused') reasons.push(reuseText ? '复用来源：' + reuseText : '复用来源未记录')
  else if (kind === 'adopted') reasons.push('已有生效图片，暂不可重复生成')
  else if (kind === 'generated') reasons.push('已有生成实图，暂不可重复生成')
  else if (kind === 'generating') reasons.push('正式需求生成中，暂不可重复提交')
  else if (kind === 'to_generate') reasons.push('已登记正式需求，等待生成')
  else if (kind === 'removed') reasons.push('规划项已撤出时间轴')
  else reasons.push('状态未识别，暂不可生成')
  /* 已登记图位的正式需求卡还没渲染出来时，写明为什么先按汇总显示占位，避免看起来空白。 */
  const renderedRequest = planPositionHasRenderedRequest(planItemPosition(item))
  if (item.request_id || kind === 'to_generate' || kind === 'generating') {
    if (!renderedRequest) reasons.push(planRequestFallbackReason())
  }
  /* 登记不以素材规划为前置：已登记但规划缺失或未就绪时，仍按待生成占位并说明可在生成前补料。 */
  /* 旧数据或旧后台仍会返回“已采用”，页面统一显示“已生效”。 */
  const rawLabel = String(item.status_label || '')
  let statusLabel = rawLabel && !rawLabel.includes('已采用') ? rawLabel : PLAN_STATUS_LABELS[kind]
  const planningNotReady = kind === 'to_prepare' || kind === 'to_supply' || kind === 'unknown'
  if (item.request_id && planningNotReady && !renderedRequest) {
    statusLabel = '待生成'
    reasons.push('规划未就绪，可在生成前补料')
  }
  const statusClass = kind === 'to_supply' ? 'blocked'
    : kind === 'reused' ? 'reused'
      : kind === 'to_prepare' ? 'waiting-plan'
        : kind === 'adopted' ? 'adopted-plan'
          : kind === 'generated' ? 'generated-plan' : 'pending-plan'
  const shownStatusClass = item.request_id && planningNotReady && !renderedRequest ? 'pending-plan' : statusClass
  return {
    key: planItemKey(item), raw: item, kind, shot, frame,
    segmentIds: Array.isArray(item.segment_ids) ? item.segment_ids.map(String) : [],
    status, statusLabel,
    label, purpose: String(item.purpose || ''), missingText, sourceText, reuseText,
    reasonText: reasons.join('；'),
    statusClass: shownStatusClass,
    title: [label, statusLabel, String(item.purpose || ''),
      sourceText, missingText ? '缺：' + missingText : '',
      reuseText ? '复用来源：' + reuseText : '', reasons.join('；')].filter(Boolean).join('\n'),
  }
}
function imagePlanCards() {
  const cards: ImagePlanCard[] = []
  const seen = new Set<string>()
  for (const item of imageSummary.value?.plan_items || []) {
    const card = imagePlanCard(item)
    if (card.kind === 'removed' || seen.has(card.key)) continue
    seen.add(card.key)
    cards.push(card)
  }
  return cards
}
/** 正式需求与规划图位是否同一图位：图号一致，或镜号+帧序一致且生成段有交集。 */
function requestMatchesPlanPosition(request: ImageRequestRow, position: {
  imageNo?: string; shot?: string; frame?: number; segmentIds?: string[]
}) {
  const planImageNo = String(position.imageNo || '')
  const requestImageNo = String(request.image_no || '')
  const sameNumber = Boolean(planImageNo) && requestImageNo === planImageNo
  const shot = String(position.shot || '')
  const frame = Number(position.frame || 0)
  const samePosition = Boolean(shot) && String(request.shot || '') === shot &&
    frame > 0 && Number(request.frame || 0) === frame
  if (!sameNumber && !samePosition) return false
  const requestSegments = (request.segment_ids || []).map(String)
  const planSegments = (position.segmentIds || []).map(String)
  return !requestSegments.length || !planSegments.length ||
    requestSegments.some(id => planSegments.includes(id))
}
/** 该图位是否真的会由正式需求卡渲染：只有正式需求数据已加载且能对上才成立。 */
function planPositionHasRenderedRequest(position: {
  imageNo?: string; shot?: string; frame?: number; segmentIds?: string[]
}) {
  if (imageRequestsState.value !== 'loaded') return false
  return (imageRequests.value || []).some(request => requestMatchesPlanPosition(request, position))
}
function planItemPosition(item: ImagePlanItem) {
  return {
    imageNo: item.image_no,
    shot: item.shot,
    frame: Number(item.frame || 0),
    segmentIds: Array.isArray(item.segment_ids) ? item.segment_ids.map(String) : [],
  }
}
/** 已登记（或汇总标记待生成/生成中）的图位在正式需求数据不可用时，写清为何仍按汇总显示。 */
function planRequestFallbackReason() {
  const state = imageRequestsState.value
  if (state === 'loading' || state === 'idle') return '正式图片需求正在读取，先按汇总显示占位'
  if (state === 'error') return '正式图片需求读取失败，暂按汇总显示占位；可点上方重试'
  if (state === 'unsupported') return '后台未提供正式图片需求接口，暂按汇总显示占位'
  return '正式需求视图未返回该图位，暂按汇总显示占位'
}
/**
 * 规划占位是否让位给正式需求卡：必须正式需求数据已加载且该图位确实有卡可渲染。
 * 加载中、读取失败或需求视图没返回该图位时保留占位，避免关键帧位置空白；
 * 命中时占位隐藏，避免与正式需求卡叠加。
 */
function planItemCoveredByRequest(card: ImagePlanCard) {
  return planPositionHasRenderedRequest({
    imageNo: card.raw.image_no, shot: card.shot, frame: card.frame, segmentIds: card.segmentIds,
  })
}
function planStatusSummary(cards: ImagePlanCard[]) {
  const counts = new Map<string, number>()
  for (const card of cards) counts.set(card.statusLabel, (counts.get(card.statusLabel) || 0) + 1)
  return [...counts.entries()].map(([label, count]) => label + ' ' + count + ' 项').join(' · ')
}
function planStatusDetail(cards: ImagePlanCard[]) {
  return cards.map(card => card.label + (card.missingText
    ? '（缺：' + card.missingText + '）'
    : card.kind === 'to_prepare' ? '（待备图）' : '')).join(' · ')
}
/**
 * 登记不以素材规划为前置：没有规划或规划未就绪时，已登记图位仍按待生成显示，
 * 只提示可在生成前补料，不作为登记或展示的拦截理由。
 */
function requestPlanningText(request: ImageRequestRow) {
  if (requestIsEffective(request)) return ''
  /* 已在生成中的图位按生成中显示，不再补“规划未就绪”提示。 */
  if (/生成中|排队|running|queued|submitting/.test(
    String(request.status || '') + ' ' + String(request.status_label || ''))) return ''
  if (imageSummaryState.value !== 'loaded' || !imageSummary.value) return ''
  const position = {
    imageNo: request.image_no,
    shot: request.shot,
    frame: Number(request.frame || 0),
    segmentIds: (request.segment_ids || []).map(String),
  }
  const plans = (imageSummary.value.plan_items || [])
    .filter(item => requestMatchesPlanPosition(request, planItemPosition(item)))
  const readyKinds: PlanStatusKind[] = ['to_generate', 'generating', 'reused', 'adopted', 'generated']
  if (plans.some(item => readyKinds.includes(planStatusKind(item)))) return ''
  return '规划未就绪，可在生成前补料'
}
function imageRequestsForShot(segmentId: string, shot: string, firstShot: string) {
  return (imageRequests.value || []).filter(request => {
    const requestShot = String(request.shot || '')
    if (requestShot) {
      if (requestShot !== shot) return false
    } else if (shot !== firstShot) return false
    const segmentsList = request.segment_ids || []
    return !segmentsList.length || segmentsList.includes(segmentId)
  }).map(request => {
    const missing = requestMissingText(request)
    const planningText = requestPlanningText(request)
    return {
      ...request,
      key: requestKey(request),
      revisionValue: requestRevision(request),
      checked: imageSelection.value[requestKey(request)] === requestRevision(request),
      selectable: request.selectable !== false,
      previewUrl: requestPreviewUrl(request),
      missingText: missing,
      planningText,
      promptText: requestPromptSummary(request),
      reuseText: requestReuseText(request),
      referencesText: requestReferencesText(request),
      videoUsage: requestVideoUsage(request),
      /* 规划缺失或未就绪不是拦截理由，仍按待生成显示。 */
      shortStatus: planningText ? '待生成' : requestStatusText(request),
    }
  })
}
/** 同一来源参考被多个图位复用时的使用位置：一眼看全用在哪、第几张、什么用途。 */
type ReferenceUsage = {
  requestId: string
  requestLabel: string
  shot: string
  frame: number | null
  order: number
  purpose: string
  reference: ImageReferenceRow
}
/** 参考图片行占位：需求已登记、但对应参考图还没出图或还没挂到关键帧时，先显示可辨识的占位。 */
type ReferencePlaceholder = {
  key: string
  /** 来源需求编号：点击沿用现有图片需求详情；没有来源编号时退回登记它的需求。 */
  requestKey: string
  /** 来源需求图号，浮窗里显示“来源需求”。 */
  requestLabel: string
  name: string
  purpose: string
  statusText: string
  statusClass: string
  title: string
  /** 这一张参考在需求里的位置，如“第 1 张”。 */
  orderText: string
  /** 同一来源的全部使用位置；多处复用只在参考行占一张卡。 */
  usageText: string
  /** 未就绪、失效或缺失的原因，含在等哪张图。 */
  reason: string
  state: string
  previewUrl: string
}
/** 本集图片需求按编号索引：只用于补来源图号和点击定位，跨集来源以后台批量补的图号为准。 */
const imageRequestById = computed(() => {
  const index = new Map<string, ImageRequestRow>()
  for (const request of imageRequests.value || []) {
    index.set(String(request.request_id || ''), request)
  }
  return index
})
/** 参考图名称优先取需求引用自带名称，缺失时按素材编号回查当前项目素材。 */
function referenceDisplayName(reference: ImageReferenceRow) {
  const explicit = String(reference.name || '').trim()
  if (explicit) return explicit
  const assetId = String(reference.asset_id || '')
  if (!assetId) return ''
  const asset = assets.value.find(row => String(row.id) === assetId)
  return String(asset?.name || '')
}
/** 已被关键帧成品参考覆盖的同一素材不再重复占位：素材编号优先，其次文件键与名称。 */
function referenceCoveredByFinished(reference: ImageReferenceRow,
  finished: Array<{ image: FrameReference }>) {
  const assetId = String(reference.asset_id || '')
  const mediaKey = String(reference.media_key || '')
  const name = referenceDisplayName(reference)
  return finished.some(({ image }) => {
    if (assetId && String(image.asset_id || '') === assetId) return true
    if (mediaKey && String(image.media_key || '') === mediaKey) return true
    return Boolean(name) && String(image.name || '') === name
  })
}
/**
 * 参考占位身份：来源需求编号优先，其次实际素材和文件键；
 * 都没有时按“所属需求+顺序”分开，避免同名不同需求被并成一张。
 */
function referenceIdentity(reference: ImageReferenceRow, request: ImageRequestRow, order: number) {
  const source = String(reference.request_id || '')
  if (source) return 'source:' + source
  const assetId = String(reference.asset_id || '')
  if (assetId) return 'asset:' + assetId
  const mediaKey = String(reference.media_key || '')
  if (mediaKey) return 'media:' + mediaKey
  return 'slot:' + String(request.request_id || '') + ':' + order
}
/** 一次建好本集每条参考的使用位置索引：同一个来源母版被多处引用时能列出全部位置。 */
function referenceUsageIndex(requests: ImageRequestRow[]) {
  const index = new Map<string, ReferenceUsage[]>()
  for (const request of requests) {
    (request.references || []).forEach((reference, position) => {
      const order = Number((reference as Row).order || position + 1)
      const identity = referenceIdentity(reference, request, order)
      const rows = index.get(identity) || []
      const frame = request.frame === null || request.frame === undefined
        ? null : Number(request.frame) || null
      rows.push({
        requestId: String(request.request_id || ''),
        requestLabel: String(request.image_no || request.request_id || ''),
        shot: String(request.shot || ''),
        frame,
        order,
        purpose: String(reference.purpose || ''),
        reference,
      })
      index.set(identity, rows)
    })
  }
  return index
}
/** 例：S03 K2 第1张（母版参考）。 */
function referenceUsageText(usage: ReferenceUsage) {
  const label = usage.requestLabel || usage.shot || '图位未记录'
  const order = usage.order ? ' 第' + usage.order + '张' : ''
  const purpose = usage.purpose ? '（' + usage.purpose + '）' : ''
  return label + order + purpose
}
function referenceUsageSummary(usages: ReferenceUsage[]) {
  return usages.map(referenceUsageText).join('；')
}
type ReferenceUsageRow = { request: ImageRequestRow; usage: ReferenceUsage }
/** 参考图与需求引用项是否同一张：素材编号优先，其次文件键，最后才按名称。 */
function referenceMatchesImage(reference: ImageReferenceRow, image: FrameReference) {
  const imageAsset = String(image.asset_id || '')
  const referenceAsset = String(reference.asset_id || '')
  if (imageAsset && referenceAsset) return imageAsset === referenceAsset
  const imageMedia = String(image.media_key || '')
  const referenceMedia = String(reference.media_key || '')
  if (imageMedia && referenceMedia) return imageMedia === referenceMedia
  return Boolean(image.name) && String(reference.name || '') === String(image.name)
}
/** 本集图片需求里所有引用这张参考图的位置：共享来源与引用位置由这里核对，不猜。 */
function referenceUsageRowsFor(frame: SegmentKeyframe, image: FrameReference): ReferenceUsageRow[] {
  const rows: ReferenceUsageRow[] = []
  for (const request of imageRequests.value || []) {
    ;(request.references || []).forEach((reference, position) => {
      if (!referenceMatchesImage(reference, image)) return
      const order = Number((reference as Row).order || position + 1)
      const requestFrame = request.frame === null || request.frame === undefined
        ? null : Number(request.frame) || null
      rows.push({ request, usage: {
        requestId: String(request.request_id || ''),
        requestLabel: String(request.image_no || request.request_id || ''),
        shot: String(request.shot || ''),
        frame: requestFrame,
        order,
        purpose: String(reference.purpose || ''),
        reference,
      } })
    })
  }
  return rows
}
/** 参考文件版本：关键帧参考图或需求引用项带版本时才算已知，缺失就交给后台按当前所见版本校验。 */
function referenceVersionForImage(image: FrameReference, rows: ReferenceUsageRow[]) {
  /* 后台按素材版本（asset_version）核对提交时所见版本，其次才兼容旧字段。 */
  const direct = (image as unknown as Row).asset_version ?? (image as unknown as Row).version
    ?? (image as unknown as Row).reference_version
  if (direct !== undefined && direct !== null && direct !== '') return direct
  const versions = rows.map(row => (row.usage.reference as Row).version)
    .filter(value => value !== undefined && value !== null && value !== '')
  return versions.length === 1 ? versions[0] : null
}
/**
 * 占位卡状态：后台核对结果优先显示；旧数据只有状态文字时按默认生效口径显示；
 * 否则按父需求是否生成中、参考素材是否已就绪判断，信息不足时写“待生成”，不猜成已出图。
 */
function referencePlaceholderStatus(reference: ImageReferenceRow, request: ImageRequestRow) {
  const classFor = (text: string, state = '') => {
    if (state === 'resolved') return 'reused'
    if (/invalid|missing|cycle/.test(state)) return 'blocked'
    if (/失败|缺失|缺料|不可用|失效|循环|failed|missing|invalid|cycle/i.test(text)) return 'blocked'
    return 'pending-plan'
  }
  const state = String(reference.state || '')
  const label = effectiveText(String(reference.status_label || reference.status || '').trim())
  if (label) {
    /* 旧数据可能还写着“待确认/已采用”：按默认生效口径统一显示为已生效。 */
    if (/^(待确认|已采用|review|confirmed|adopted)$/i.test(label)) {
      return { text: '已生效', statusClass: 'reused' }
    }
    if (state === 'resolved' && /已生效|已采用|已生成|已就绪|同图复用/i.test(label)) {
      return { text: '已生效', statusClass: 'reused' }
    }
    return { text: label, statusClass: classFor(label, state) }
  }
  const requestText = String(request.status || '') + ' ' + String(request.status_label || '')
  if (/生成中|排队|running|queued|submitting/.test(requestText)) {
    return { text: '生成中', statusClass: 'pending-plan' }
  }
  const version = reference.version
  if (String(reference.media_key || '') || (version !== undefined && version !== null && String(version))) {
    return { text: '素材已就绪待出图', statusClass: 'pending-plan' }
  }
  return { text: '待生成', statusClass: 'waiting-plan' }
}
/**
 * 汇总一个镜头在“参考图片”行要显示的占位：来源为该镜头图片需求的 references，
 * 按来源需求编号优先归并，同一母版多处复用只占一张并在浮窗列出全部使用位置；
 * 已被成品参考覆盖的用法不再占位，相对顺序保持需求、引用顺序。
 */
function shotReferencePlaceholders(requests: ImageRequestRow[],
  finished: Array<{ image: FrameReference }>, usages: Map<string, ReferenceUsage[]>) {
  const parentIds = new Set(requests.map(request => String(request.request_id || '')))
  const placeholders = new Map<string, ReferencePlaceholder>()
  for (const request of requests) {
    (request.references || []).forEach((reference, position) => {
      if (referenceCoveredByFinished(reference, finished)) return
      const order = Number((reference as Row).order || position + 1)
      const identity = referenceIdentity(reference, request, order)
      if (placeholders.has(identity)) return
      const all = usages.get(identity) || []
      if (!all.some(usage => parentIds.has(usage.requestId))) return
      const first = all.find(usage => parentIds.has(usage.requestId)) || all[0]
      const sourceId = String(first.reference.request_id || '')
      const sourceRequest = sourceId ? imageRequestById.value.get(sourceId) : undefined
      const sourceImageNo = String(first.reference.source_image_no || sourceRequest?.image_no || '')
      const name = referenceDisplayName(first.reference) || sourceImageNo || '参考图待生成'
      const requestLabel = sourceImageNo || first.requestLabel
      const status = referencePlaceholderStatus(first.reference, sourceRequest || request)
      const orderText = first.order ? '第 ' + first.order + ' 张' : ''
      const usageText = referenceUsageSummary(all)
      const reason = String(first.reference.reason || '')
      const titleParts = [name, first.purpose, status.text, orderText,
        requestLabel ? '来源需求 ' + requestLabel : '',
        all.length > 1 ? '使用位置：' + usageText : '',
        reason, '出图后自动挂到关键帧'].filter(Boolean)
      placeholders.set(identity, {
        key: identity,
        requestKey: sourceId || String(request.request_id || ''),
        requestLabel, name, purpose: String(first.purpose || ''),
        statusText: status.text, statusClass: status.statusClass, title: titleParts.join('\n'),
        orderText, usageText, reason, state: String(first.reference.state || ''),
        previewUrl: first.reference.state === 'resolved' ? timelineAssetPreview(first.reference) : '',
      })
    })
  }
  return [...placeholders.values()]
}
/** 点参考占位：能定位到来源图片需求时沿用现有需求详情，定位不到只提示，不报错。 */
function openReferencePlaceholder(placeholder: ReferencePlaceholder) {
  const target = imageRequestById.value.get(placeholder.requestKey || '') ||
    (imageRequests.value || []).find(row => String(row.request_id || '') === placeholder.requestKey)
  if (target) {
    openRequestDetail(target)
    return
  }
  if (placeholder.requestKey) {
    notice.value = '「' + placeholder.name + '」的来源需求' +
      (placeholder.requestLabel ? ' ' + placeholder.requestLabel : '') +
      ' 不在本集，请切换到所属分集查看；本集只显示它的当前状态。'
    return
  }
  notice.value = '这条参考图还没有可定位的图片需求，请以图片需求列表为准。'
}
function segmentPromptsFor(segmentId: string) {
  const cached = episodePrompts.value[segmentId]
  if (cached && cached.length) return cached
  if (segment.value?.id === segmentId && prompts.value.length) return prompts.value
  return cached || []
}
function videoPromptState(prompt: Row, row: Row, firstShot: string) {
  const reasons: string[] = []
  const explicit = field(prompt, 'selectable')
  if (explicit === false) {
    reasons.push(String(field(prompt, 'selectable_reason') || '当前不可提交视频，原因未说明'))
  } else {
    const text = String(field(prompt, 'prompt') || field(prompt, 'preview') || '').trim()
    if (!text) reasons.push('缺视频提示词')
    const frames = keyframes.value.filter(frame => frame.current && frame.segment_id === row.id &&
      (!firstShot || frame.shot === firstShot))
    /* 段首关键帧上传或生成完成即生效，只有全部待返修才阻塞视频；不再等待人工确认。 */
    if (!frames.length) reasons.push('缺段首关键帧')
    else if (frames.every(frame => ['changes_requested', 'in_progress'].includes(frame.status))) {
      reasons.push('段首关键帧待返修')
    }
    const refs = (field(prompt, 'refs') || []) as string[]
    const missingRef = refs.find(assetId => !assets.value.some(asset => asset.id === assetId &&
      (asset.has_file || asset.media_key || asset.media_id)))
    if (missingRef) reasons.push('实际引用的素材未就绪')
  }
  return { reasons, selectable: !reasons.length, reason: reasons[0] || '' }
}
function toggleVideoPrompt(item: { prompt: Row; selectable: boolean; reason: string }) {
  if (!item.selectable) { notice.value = item.reason || '当前不可提交这条提示词'; return }
  const id = String(item.prompt.id || '')
  if (!id) return
  videoSelection.value = { ...videoSelection.value, [id]: !videoSelection.value[id] }
}
function toggleImageRequest(request: ImageRequestRow, checked: boolean) {
  if (checked && request.selectable === false) return
  const key = requestKey(request)
  if (!key) return
  const next = { ...imageSelection.value }
  if (checked) next[key] = requestRevision(request)
  else delete next[key]
  imageSelection.value = next
}
function pruneImageSelection() {
  const next: Record<string, number> = {}
  for (const request of imageRequests.value || []) {
    const key = requestKey(request)
    if (!key) continue
    if (imageSelection.value[key] === requestRevision(request) && request.selectable !== false) {
      next[key] = requestRevision(request)
    }
  }
  imageSelection.value = next
}
function pruneVideoSelection(announce = false) {
  const valid = new Set(allVideoPromptItems.value.filter(item => item.selectable).map(item => String(item.prompt.id || '')))
  let removed = 0
  const next: Record<string, boolean> = {}
  for (const [id, checked] of Object.entries(videoSelection.value)) {
    if (checked && valid.has(id)) next[id] = true
    else if (checked) removed += 1
  }
  videoSelection.value = next
  if (announce && removed) notice.value = `有 ${removed} 条已勾选的视频提示词因段首关键帧或引用素材变化，已取消勾选，请重新确认。`
}
async function callOptional(path: string, method = 'GET', data?: any) {
  try {
    const result = await props.api('/drama' + path, method, data)
    return result && typeof result === 'object' && 'data' in result ? result.data : result
  } catch { return null }
}
async function loadImageRequests() {
  const owner = episodeId.value
  if (!owner) {
    imageRequests.value = null; imageDependencies.value = null
    imageRequestsState.value = 'idle'; imageRequestsError.value = ''
    return
  }
  const token = ++imageLoadToken
  imageRequestsLoading.value = true
  imageRequestsState.value = 'loading'
  imageRequestsError.value = ''
  try {
    const [requests, dependencies] = await Promise.all([
      props.api('/drama/episodes/' + owner + '/image-requests'),
      callOptional('/episodes/' + owner + '/image-dependencies'),
    ])
    if (token !== imageLoadToken || owner !== episodeId.value) return
    const data = requests && typeof requests === 'object' && 'data' in requests ? (requests as Row).data : requests
    imageRequests.value = Array.isArray(data) ? data as ImageRequestRow[] : null
    imageRequestsState.value = Array.isArray(data) ? 'loaded' : 'unsupported'
    imageDependencies.value = dependencies && typeof dependencies === 'object' ? dependencies as Row : null
    pruneImageSelection()
  } catch (caught) {
    if (token !== imageLoadToken || owner !== episodeId.value) return
    imageRequests.value = null
    imageDependencies.value = null
    imageRequestsError.value = caught instanceof Error ? caught.message : String(caught || '')
    const status = Number((caught as Row)?.status ?? (caught as Row)?.statusCode ?? 0)
    imageRequestsState.value = status === 404 || status === 405 ? 'unsupported' : 'error'
  } finally {
    if (token === imageLoadToken) imageRequestsLoading.value = false
  }
}
async function loadEpisodePrompts() {
  const owner = episodeId.value
  if (!owner) { episodePrompts.value = {}; return }
  const rows = [...segments.value]
  const entries = await Promise.all(rows.map(async row => {
    const data = await callOptional('/segments/' + row.id + '/prompts')
    return [row.id, Array.isArray(data) ? data as Row[] : []] as const
  }))
  if (owner !== episodeId.value) return
  episodePrompts.value = Object.fromEntries(entries)
  pruneVideoSelection(true)
}
/** 通过契约校验的汇总对象才有正常空态；数组、空对象、缺字段都算异常形状。 */
function isImageSummaryPayload(value: unknown): value is Row {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const data = value as Row
  if (!data.counts || typeof data.counts !== 'object' || Array.isArray(data.counts)) return false
  return ['plan_items', 'unmatched', 'waiting_items', 'reused_items']
    .every(key => Array.isArray(data[key]))
}
function normalizeImageSummary(data: Row): ImageSummary {
  const adopted = field(data, 'adopted')
  const counts = field(data, 'counts')
  return {
    project_id: String(field(data, 'project_id') || ''),
    episode_id: String(field(data, 'episode_id') || ''),
    adopted: adopted && typeof adopted === 'object' ? adopted as ImageSummary['adopted'] : {},
    counts: counts && typeof counts === 'object' ? counts as ImageSummary['counts'] : {},
    count_note: String(field(data, 'count_note') || ''),
    plan_items: field(data, 'plan_items') as ImagePlanItem[],
    unmatched: field(data, 'unmatched') as ImageSummary['unmatched'],
    waiting_items: field(data, 'waiting_items') as ImageSummary['waiting_items'],
    reused_items: field(data, 'reused_items') as ImageSummary['reused_items'],
  }
}
async function runImageSummaryLoad(owner: string): Promise<void> {
  const token = ++imageSummaryToken
  imageSummaryState.value = 'loading'
  imageSummaryError.value = ''
  try {
    const result = await props.api('/drama/episodes/' + owner + '/image-summary')
    if (token !== imageSummaryToken || owner !== episodeId.value) return
    const data = result && typeof result === 'object' && 'data' in result ? (result as Row).data : result
    if (!isImageSummaryPayload(data)) {
      imageSummary.value = null
      imageSummaryError.value = '图片汇总返回格式不符合契约（应为包含 counts 与四类明细数组的对象）'
      imageSummaryState.value = 'error'
      return
    }
    imageSummary.value = normalizeImageSummary(data)
    imageSummaryState.value = 'loaded'
  } catch (caught) {
    if (token !== imageSummaryToken || owner !== episodeId.value) return
    imageSummary.value = null
    imageSummaryError.value = caught instanceof Error ? caught.message : String(caught || '')
    const status = Number((caught as Row)?.status ?? (caught as Row)?.statusCode ?? 0)
    imageSummaryState.value = status === 404 || status === 405 ? 'unsupported' : 'error'
  }
}
/**
 * 按集图片汇总单独三态：只有 404/405 判接口不支持，其余异常一律加载失败；
 * 同一集加载中复用当前请求，focus 与 visibilitychange 同发时只读一次。
 */
function loadImageSummary(): Promise<void> {
  const owner = episodeId.value
  if (!owner) {
    imageSummary.value = null
    imageSummaryState.value = 'idle'
    imageSummaryError.value = ''
    imageSummaryPending = null
    return Promise.resolve()
  }
  if (imageSummaryPending && imageSummaryPending.owner === owner) return imageSummaryPending.promise
  const promise = runImageSummaryLoad(owner).finally(() => {
    if (imageSummaryPending && imageSummaryPending.owner === owner) imageSummaryPending = null
  })
  imageSummaryPending = { owner, promise }
  return promise
}
async function refreshTimelineResources() {
  await Promise.all([loadImageRequests(), loadImageSummary(), loadEpisodePrompts(), loadRepairOpinions()])
}
function imageSubmitItems(rows: ImageRequestRow[]) {
  return rows.map(request => ({ request_id: request.request_id, revision: requestRevision(request) }))
}
function idsFromResult(value: unknown, keys: string[]) {
  const rows = Array.isArray(value) ? value : []
  const ids = new Set<string>()
  for (const row of rows) {
    if (typeof row === 'string') { ids.add(row); continue }
    if (!row || typeof row !== 'object') continue
    for (const key of keys) {
      const found = (row as Row)[key]
      if (typeof found === 'string' && found) ids.add(found)
      if (found && typeof found === 'object' && typeof found.request_id === 'string') ids.add(found.request_id)
      if (found && typeof found === 'object' && typeof found.id === 'string') ids.add(found.id)
    }
    for (const key of ['request_id', 'prompt_id', 'id']) {
      if (typeof (row as Row)[key] === 'string') ids.add((row as Row)[key])
    }
  }
  return ids
}
async function submitImageRows(rows: ImageRequestRow[], label: string) {
  if (!episodeId.value || !rows.length || imageSubmitting.value) return
  imageSubmitting.value = true
  try {
    /* 提交前按最新回读复核一遍：勾选后需求可能已改版、上游母版可能刚好就绪或被替换，
       前端先撤销变化项，后台受理时还会再校验一次修订和依赖。 */
    await loadImageRequests()
    const fresh = new Map((imageRequests.value || []).map(row => [String(row.request_id || ''), row]))
    const stale = rows.filter(row => {
      const current = fresh.get(String(row.request_id || ''))
      if (!current || current.selectable === false) return true
      return requestRevision(current) !== requestRevision(row)
    })
    const validRows = rows.filter(row => !stale.includes(row))
    if (stale.length) {
      notice.value = `有 ${stale.length} 张图片需求在勾选后已变化（${stale.slice(0, 3)
        .map(item => item.image_no || item.request_id).join('、')}），本次未提交；请按最新状态重新勾选。`
      pruneImageSelection()
      if (!validRows.length) return
    }
    const result = await call('/episodes/' + episodeId.value + '/image-requests/batch-submit', 'POST',
      { items: imageSubmitItems(validRows), engine: 'comfyui' })
    if (!result) return
    const acceptedIds = idsFromResult(result.tasks, ['request']).size
      ? new Set([...idsFromResult(result.tasks, ['request']), ...idsFromResult(result.reused, ['request'])])
      : idsFromResult(result.accepted_items || result.items || result.accepted, ['request'])
    const skipped = (result.skipped || []) as Row[]
    const deferred = (result.deferred || []) as Row[]
    if (acceptedIds.size || result.accepted !== undefined) {
      const next = { ...imageSelection.value }
      for (const id of acceptedIds) delete next[id]
      if (!acceptedIds.size && !skipped.length && !deferred.length) {
        for (const request of rows) delete next[requestKey(request)]
      }
      imageSelection.value = next
    }
    const summary = `${label}：共 ${result.total ?? rows.length} 张，已受理 ${result.accepted ?? acceptedIds.size} 张，` +
      `复用 ${(result.reused || []).length} 张` +
      (skipped.length ? `，跳过 ${skipped.length} 张（${skipped.slice(0, 3).map(item =>
        String(item.reason || item.request_id || '原因未说明')).join('；')}）` : '') +
      (deferred.length ? `，延后 ${deferred.length} 张` : '') +
      '；生成完成即按生效处理，无需再确认'
    await Promise.all([loadImageRequests(), loadImageSummary(), loadEpisodePrompts(), loadQueue()])
    notice.value = summary
  } finally { imageSubmitting.value = false }
}
async function submitSelectedImages() {
  await submitImageRows(selectedImageRows.value, '提交生成图片')
}
async function submitMissingImages() {
  const rows = missingImageRows.value
  if (!rows.length) { notice.value = '当前没有可执行的缺图。'; return }
  await submitImageRows(rows, '一键生成缺图')
}
function toggleVideoSelectionAll(checked: boolean) {
  const next: Record<string, boolean> = { ...videoSelection.value }
  for (const item of allVideoPromptItems.value) {
    if (!item.selectable) continue
    const id = String(item.prompt.id || '')
    if (!id) continue
    if (checked) next[id] = true
    else delete next[id]
  }
  videoSelection.value = next
}
async function openVideoSubmit() {
  pruneVideoSelection()
  if (!selectedVideoPrompts.value.length) { notice.value = '请先勾选要生成视频的分镜段提示词。'; return }
  videoEngine.value = 'tela'
  videoDialogOpen.value = true
}
function videoTaskIds(result: Row) {
  const submitted = result.submitted || result.tasks || result.accepted_items || result.items || []
  return idsFromResult(submitted, ['prompt', 'prompt_id'])
}
async function confirmVideoSubmit() {
  if (!episodeId.value || videoSubmitting.value) return
  const items = selectedVideoPrompts.value
  if (!items.length) { notice.value = '没有可提交的视频提示词。'; return }
  videoSubmitting.value = true
  try {
    const result = await call('/episodes/' + episodeId.value + '/generate-batch', 'POST', {
      prompt_ids: items.map(item => item.prompt.id),
      engine: videoEngine.value,
      source: 'page',
    })
    if (!result) return
    const accepted = videoTaskIds(result)
    const ids = accepted.size ? accepted : new Set(items.map(item => String(item.prompt.id)))
    const next = { ...videoSelection.value }
    for (const id of ids) delete next[id]
    videoSelection.value = next
    videoDialogOpen.value = false
    const skipped = (result.skipped || []) as Row[]
    await Promise.all([loadEpisodePrompts(), loadQueue()])
    notice.value = `已提交 ${result.submitted?.length ?? accepted.size ?? items.length} 条视频（${videoEngine.value === 'tela' ? 'Tela' : 'ComfyUI'}）` +
      (skipped.length ? `，跳过 ${skipped.length} 条：` + skipped.slice(0, 3).map(item =>
        String(item.reason || item.prompt_id || '原因未说明')).join('；') : '') +
      '。可在右下角“视频生成队列”按需查看。'
  } finally { videoSubmitting.value = false }
}
async function openQueueDialog() {
  await loadQueue()
  queueDialogOpen.value = true
}
function onQueueRefreshed(value: Row | null) { queue.value = value }

/** 浮窗定位：优先在卡片下方，放不下翻到上方，左右和上下都留 8px，不遮出屏幕。 */
function popoverPosition(bounds: DOMRect, width: number, height: number) {
  const margin = 8
  const popWidth = width || 320
  let left = Math.min(bounds.left, window.innerWidth - popWidth - margin)
  left = Math.max(margin, left)
  let top = bounds.bottom + 6
  if (height && top + height > window.innerHeight - margin) {
    top = Math.max(margin, bounds.top - height - 6)
  }
  return { left, top }
}
async function showRequestPopover(event: Event, request: ImageRequestRow) {
  const target = event.currentTarget as HTMLElement | null
  if (!target) return
  const bounds = target.getBoundingClientRect()
  hoverReference.value = null
  const initial = popoverPosition(bounds, 340, 0)
  hoverRequest.value = { request, left: initial.left, top: initial.top, flip: false }
  await nextTick()
  const pop = hoverRequestPop.value
  const current = hoverRequest.value
  if (!pop || !current || current.request !== request) return
  const rect = pop.getBoundingClientRect()
  const placed = popoverPosition(bounds, rect.width, rect.height)
  hoverRequest.value = { ...current, left: placed.left, top: placed.top }
}
function hideRequestPopover() { hoverRequest.value = null }
/** 参考图片行浮窗：名称、用途、状态、来源需求与出图后去向；成品图和占位卡共用。 */
async function showReferencePopover(event: Event,
  content: { name: string; purpose: string; status: string; source: string
    order?: string; usage?: string; reason?: string; hint?: string }) {
  const target = event.currentTarget as HTMLElement | null
  if (!target) return
  const bounds = target.getBoundingClientRect()
  hoverRequest.value = null
  const initial = popoverPosition(bounds, 300, 0)
  const shown: ReferenceHover = { ...content, hint: content.hint ?? '出图后自动挂到关键帧',
    left: initial.left, top: initial.top }
  hoverReference.value = shown
  await nextTick()
  const pop = hoverReferencePop.value
  if (!pop || hoverReference.value !== shown) return
  const rect = pop.getBoundingClientRect()
  const placed = popoverPosition(bounds, rect.width, rect.height)
  hoverReference.value = { ...shown, left: placed.left, top: placed.top }
}
function hideReferencePopover() { hoverReference.value = null }
function showKeyframePopover(event: Event, frame: SegmentKeyframe, requests: ImageRequestRow[]) {
  const request = requests.find(row => sameRequestFrame(row, frame))
  if (request) return showRequestPopover(event, request)
  return showReferencePopover(event, {
    name: frameTileLabel(frame),
    purpose: '关键帧',
    status: keyframeStatusLabels[frame.status] || '已生效',
    source: frame.reference_images?.length ? '参考图：' + frame.reference_images.map(image => image.name).join('、') : '需求未记录参考图',
    hint: '',
  })
}
/** 成品参考图的状态按后台返修反馈、是否已用于视频和新生成标记显示。 */
function finishedReferenceStatus(image: FrameReference) {
  const feedback = String(image.feedback?.status || '')
  if (feedback === 'changes_requested') return '待返修'
  if (feedback === 'in_progress') return '返修中'
  if (image.newly_generated) return '新生成'
  if (image.used_in_video) return '已用于视频生成'
  return '已生效'
}
/** 成品图浮窗里的来源需求：在本镜头图片需求的参考项里找同一素材，不猜。 */
function finishedReferenceSource(image: FrameReference, requests: ImageRequestRow[]) {
  const matched = requests.find(request => (request.references || []).some(reference =>
    (reference.asset_id && reference.asset_id === image.asset_id) ||
    (!reference.asset_id && reference.name && reference.name === image.name)))
  if (!matched) return '来源需求未记录'
  return '来源需求 ' + String(matched.image_no || matched.request_id || '未编号')
}
function showFinishedReferencePopover(event: Event, image: FrameReference, requests: ImageRequestRow[]) {
  return showReferencePopover(event, {
    name: image.name || '参考图',
    purpose: image.purpose || '',
    status: finishedReferenceStatus(image),
    source: finishedReferenceSource(image, requests),
  })
}
function showPlaceholderReferencePopover(event: Event, placeholder: ReferencePlaceholder) {
  return showReferencePopover(event, {
    name: placeholder.name,
    purpose: placeholder.purpose,
    status: placeholder.statusText,
    source: placeholder.requestLabel ? '来源需求 ' + placeholder.requestLabel : '来源需求未记录',
    order: placeholder.orderText,
    usage: placeholder.usageText,
    reason: placeholder.reason,
  })
}
/** 打开需求时先选中它所属的分镜段，详情区展示的就是这张图的位置；不按首段/同镜第一张猜。 */
async function openRequestDetail(request: ImageRequestRow) {
  const current = (imageRequests.value || []).find(row => String(row.request_id || '') === String(request.request_id || '')) || request
  const ownerRow = (segments.value || []).find(row =>
    (current.segment_ids || []).map(String).includes(String(row.id)))
  if (ownerRow && ownerRow.id !== segment.value?.id) await selectSegment(ownerRow)
  requestDetail.value = current
  planDetail.value = null
  shotDetail.value = null
  requestActionMode.value = ''
  requestActionError.value = ''
  requestActionAffected.value = []
  requestActionDraft.value = {
    position: String(current.actual?.position || current.actual?.asset_id || current.shot || ''),
    baseRevision: String(current.revision ?? ''),
    restoreRevision: String(current.history?.[0]?.revision ?? current.history?.[0]?.v ?? ''),
    mode: 'simple',
    note: '',
  }
  const target = requestOpinionTarget.value
  if (target) {
    noteOpinionSwitch(target)
    void loadOpinionsForTarget(target)
  }
  void loadRepairOpinions()
}
/** 规划占位详情复用段详情区：显示规划编号、镜号、帧序与缺料/待备图，并可在原位提意见。 */
async function openPlanDetail(plan: ImagePlanCard) {
  const ownerId = plan.segmentIds[0] || ''
  const ownerRow = (segments.value || []).find(row => String(row.id || '') === ownerId)
  if (ownerRow && ownerRow.id !== segment.value?.id) await selectSegment(ownerRow)
  requestDetail.value = null
  shotDetail.value = null
  planDetail.value = plan
  const target = planOpinionTarget.value
  if (target) {
    noteOpinionSwitch(target)
    void loadOpinionsForTarget(target)
  }
  void loadRepairOpinions()
}
/** 只有镜头时也能提意见：复用镜头按钮与段详情区，不新增页面或侧栏。 */
async function openShotDetail(row: Row, shot: string) {
  if (segment.value?.id !== row.id) await selectSegment(row)
  requestDetail.value = null
  planDetail.value = null
  shotDetail.value = { segment: row, shot }
  const target = shotOpinionTarget.value
  if (target) {
    noteOpinionSwitch(target)
    void loadOpinionsForTarget(target)
  }
  void loadRepairOpinions()
}
function openSegmentPlanDetail(row: Row) {
  const group = timelineSegments.value.find(item => String(item.row.id || '') === String(row.id || ''))
  const plan = group?.planSummary?.[0]
  if (plan) void openPlanDetail(plan)
}
function startRequestAction(mode: 'replace' | 'restore') {
  if (!requestDetail.value) return
  requestActionMode.value = mode
  requestActionError.value = ''
  requestActionAffected.value = []
  if (mode === 'replace') {
    const target = requestDetail.value
    requestActionDraft.value = {
      ...requestActionDraft.value,
      position: String(target.actual?.position || target.actual?.asset_id || target.shot || ''),
      baseRevision: String(target.revision ?? ''),
      note: '',
    }
  }
}
async function confirmReplaceRequest() {
  const target = requestDetail.value
  if (!target || requestActionBusy.value) return
  const draft = requestActionDraft.value
  if (!draft.position.trim()) { requestActionError.value = '请填写要替换的旧位置或旧图标识。'; return }
  if (!draft.baseRevision.trim()) { requestActionError.value = '请填写基准版本。'; return }
  requestActionBusy.value = true
  requestActionError.value = ''
  try {
    const result = await call('/image-requests/' + target.request_id + '/replace', 'POST', {
      revision: target.revision,
      base_revision: draft.baseRevision.trim(),
      position: draft.position.trim(),
      shot: target.shot,
      frame: target.frame,
      note: draft.note.trim() || undefined,
    })
    if (!result) { requestActionError.value = error.value || '替换失败，旧图与原因已保留。'; error.value = ''; return }
    notice.value = '已提交替换：旧图进入历史，当前位置显示待生成占位；失败会保留旧图并给出原因。'
    requestActionMode.value = ''
    requestDetail.value = { ...target, ...result }
    await refreshTimelineResources()
  } finally { requestActionBusy.value = false }
}
async function confirmRestoreRequest() {
  const target = requestDetail.value
  if (!target || requestActionBusy.value) return
  const draft = requestActionDraft.value
  if (!draft.restoreRevision.trim()) { requestActionError.value = '请选择要恢复的历史版本。'; return }
  requestActionBusy.value = true
  requestActionError.value = ''
  requestActionAffected.value = []
  try {
    const result = await call('/image-requests/' + target.request_id + '/restore', 'POST', {
      revision: target.revision,
      history_revision: draft.restoreRevision.trim(),
      mode: draft.mode,
    })
    if (!result) { requestActionError.value = error.value || '恢复失败，原因未说明。'; error.value = ''; return }
    if (draft.mode === 'complex') {
      requestActionAffected.value = (result.affected_tasks || result.affected || result.tasks || []) as Row[]
      notice.value = '复杂恢复已交给 Agent 评估，请确认受影响任务清单后再执行。'
    } else {
      notice.value = '已恢复旧图：当前生效版本已切换，原图保留在历史。'
      requestActionMode.value = ''
    }
    requestDetail.value = { ...target, ...result }
    await refreshTimelineResources()
  } finally { requestActionBusy.value = false }
}
/* ---------- 返修意见：位置、目标与输入状态 ---------- */
function opinionScopeLabel(scope: string | undefined) {
  if (scope === 'shared') return '修改共享来源'
  if (scope === 'shot' || scope === 'local') return '仅改本镜'
  return ''
}
function opinionFrameText(frame: number | null | undefined) {
  return frame ? '第 ' + frame + ' 帧' : ''
}
/** 意见位置统一含镜号/图号/帧序；参考图额外写明仅改本镜或修改共享来源。 */
function opinionLocationText(target: OpinionTarget) {
  const parts: string[] = []
  if (target.target_type === 'shot') return '镜头 ' + (target.shot || '未记录')
  if (target.target_type === 'reference') {
    parts.push('参考图 ' + (target.reference_name || target.reference_asset_id || '未命名'))
    if (target.image_no) parts.push(target.image_no)
    if (target.shot && !String(target.image_no || '').includes(target.shot)) parts.push(target.shot)
    if (opinionFrameText(target.frame)) parts.push(opinionFrameText(target.frame))
    const scope = opinionScopeLabel(target.reference_scope)
    if (scope) parts.push(scope)
    return parts.join(' · ')
  }
  if (target.target_type === 'keyframe') {
    parts.push('关键帧')
    if (target.shot) parts.push(target.shot)
    if (opinionFrameText(target.frame)) parts.push(opinionFrameText(target.frame))
    if (target.image_no) parts.push('· 图位 ' + target.image_no)
    else if (target.request_id) parts.push('· 需求 ' + target.request_id)
    return parts.join(' ')
  }
  if (target.target_type === 'plan') {
    parts.push('规划 ' + (target.image_no || target.plan_key || '未编号'))
  } else {
    parts.push(target.image_no || target.request_id || '图位未记录')
  }
  if (target.shot && !String(target.image_no || '').includes(target.shot)) parts.push(target.shot)
  if (opinionFrameText(target.frame)) parts.push(opinionFrameText(target.frame))
  return parts.join(' · ')
}
function buildRequestOpinionTarget(request: ImageRequestRow): OpinionTarget {
  return {
    key: 'request:' + String(request.request_id || ''),
    target_type: 'request',
    request_id: String(request.request_id || ''),
    image_no: String(request.image_no || ''),
    shot: String(request.shot || ''),
    frame: request.frame === null || request.frame === undefined ? null : Number(request.frame),
    segment_ids: (request.segment_ids || []).map(String),
    base_revision: request.revision ?? null,
  }
}
function planAdoptedRevision() {
  return imageSummary.value?.adopted?.image_plan?.revision ?? null
}
function buildPlanOpinionTarget(plan: ImagePlanCard): OpinionTarget {
  const raw = plan.raw as Row
  const revision = raw.revision ?? raw.version ?? planAdoptedRevision()
  return {
    key: 'plan:' + plan.key,
    target_type: 'plan',
    plan_key: String(raw.plan_key || plan.key || ''),
    image_no: String(raw.image_no || ''),
    shot: plan.shot || String(raw.shot || ''),
    frame: plan.frame || (Number(raw.frame) || null),
    purpose: plan.purpose || String(raw.purpose || ''),
    segment_ids: plan.segmentIds.length ? plan.segmentIds : (segment.value ? [String(segment.value.id)] : []),
    base_revision: revision ?? null,
  }
}
function buildShotOpinionTarget(row: Row, shot: string): OpinionTarget {
  return {
    key: 'shot:' + String(row.id || '') + ':' + shot,
    target_type: 'shot',
    shot,
    segment_ids: [String(row.id || '')],
  }
}
/** 关键帧同镜同帧的图片需求；后台按生成段定位，没有段归属的旧需求不参与关键帧关联。 */
function keyframeRequestCandidates(frame: SegmentKeyframe) {
  return (imageRequests.value || []).filter(request =>
    Number(request.frame || 0) === Number(frame.frame || 0) &&
    String(request.shot || '') === String(frame.shot || '') &&
    (request.segment_ids || []).map(String).includes(String(frame.segment_id || '')))
}
function keyframeRequestChoiceFor(frame: SegmentKeyframe) {
  const chosen = keyframeRequestChoice.value[String(frame.id || '')] || ''
  if (!chosen) return ''
  /* 刷新后原选择已不在候选里时按未选择处理，避免界面仍显示已选或带着失效编号提交。 */
  return keyframeRequestCandidates(frame).some(request => String(request.request_id || '') === chosen) ? chosen : ''
}
/** 唯一需求或用户已选图位时才带 request_id/image_no；同帧多图不自动取第一张，也不按状态猜图。 */
function requestForKeyframe(frame: SegmentKeyframe) {
  const candidates = keyframeRequestCandidates(frame)
  if (candidates.length === 1) return candidates[0]
  if (candidates.length > 1) {
    const chosen = keyframeRequestChoiceFor(frame)
    return candidates.find(request => String(request.request_id || '') === chosen) || null
  }
  return null
}
function selectKeyframeRequest(frame: SegmentKeyframe, requestId: string) {
  const frameId = String(frame.id || '')
  const chosen = String(requestId || '')
  if (!frameId || !chosen) return
  const candidates = keyframeRequestCandidates(frame)
  if (!candidates.some(request => String(request.request_id || '') === chosen)) return
  keyframeRequestChoice.value = { ...keyframeRequestChoice.value, [frameId]: chosen }
  const target = keyframeOpinionTargetFor(frame)
  updateOpinionState(target.key, {
    error: '', message: '已选择图位 ' + opinionLocationText(target) + '，请核对后提交；原文已保留。',
    lastAttempt: undefined, result: null,
  })
}
function keyframeOpinionTargetFor(frame: SegmentKeyframe): OpinionTarget {
  const matched = requestForKeyframe(frame)
  return {
    key: 'keyframe:' + String(frame.id || ''),
    target_type: 'keyframe',
    keyframe_id: String(frame.id || ''),
    shot: String(frame.shot || ''),
    frame: frame.frame === null || frame.frame === undefined ? null : Number(frame.frame),
    segment_ids: [String(frame.segment_id || '')],
    request_id: matched ? String(matched.request_id || '') : '',
    image_no: matched ? String(matched.image_no || '') : '',
    base_revision: matched?.revision ?? null,
  }
}
function keyframeOpinionComposerFor(frame: SegmentKeyframe): OpinionComposer {
  return opinionComposerFor(keyframeOpinionTargetFor(frame))
}
/**
 * 参考图目标：keyframe_id 锁定本次看到的位置；仅当同镜同帧能唯一对应一张需求时
 * 才带 request_id/image_no，避免共享参考或同镜多图时把意见串到别的图位。
 */
function buildReferenceOpinionTarget(): OpinionTarget | null {
  const context = timelineReference.value
  if (!context) return null
  const { frame, image } = context
  const rows = referenceUsageRowsFor(frame, image)
  const currentShotRows = rows.filter(row => String(row.request.shot || '') === String(frame.shot || ''))
  const currentFrameRows = currentShotRows.filter(row => Number(row.request.frame || 0) === Number(frame.frame || 0))
  const currentSegmentRows = rows.filter(row => (row.request.segment_ids || []).map(String).includes(String(frame.segment_id || '')))
  const primaryRow = currentFrameRows[0] || currentShotRows[0] || currentSegmentRows[0] || rows[0] || null
  const candidates = currentFrameRows.length ? currentFrameRows
    : currentShotRows.length ? currentShotRows : currentSegmentRows
  const unambiguous = new Set(candidates.map(row => String(row.request.request_id || ''))).size === 1
  const primary = unambiguous ? primaryRow?.request || null : null
  const shared = rows.length > 1
  const version = referenceVersionForImage(image, rows)
  return {
    key: 'reference:' + String(frame.id || '') + ':' + String(image.asset_id || image.media_key || image.name || '') +
      ':' + (primary ? String(primary.request_id || '') : ''),
    target_type: 'reference',
    request_id: primary ? String(primary.request_id || '') : '',
    image_no: primary ? String(primary.image_no || '') : '',
    shot: String(frame.shot || ''),
    frame: frame.frame === null || frame.frame === undefined ? null : Number(frame.frame),
    segment_ids: primary?.segment_ids?.length ? primary.segment_ids.map(String) : [String(frame.segment_id || '')],
    keyframe_id: String(frame.id || ''),
    reference_asset_id: String(image.asset_id || ''),
    reference_media_key: String(image.media_key || ''),
    reference_name: String(image.name || ''),
    reference_order: primaryRow?.usage.order ?? null,
    reference_scope: shared ? referenceScope.value : 'shot',
    reference_source_request_id: primaryRow ? String(primaryRow.request.request_id || '') : '',
    reference_usages: rows.map(row => referenceUsageText(row.usage)),
    reference_version: version ?? null,
    base_revision: version ?? null,
  }
}
function opinionState(key: string): OpinionComposer {
  return opinionStates.value[key] || EMPTY_OPINION_COMPOSER
}
function opinionComposerFor(target: OpinionTarget | null | undefined): OpinionComposer {
  return target ? opinionState(target.key) : EMPTY_OPINION_COMPOSER
}
function updateOpinionState(key: string, patch: Partial<OpinionComposer>) {
  if (!key) return
  const current = opinionState(key)
  opinionStates.value = { ...opinionStates.value, [key]: { ...current, ...patch } }
}
function opinionTargetSignature(target: OpinionTarget) {
  return JSON.stringify({
    key: target.key, type: target.target_type, request: target.request_id || '', plan: target.plan_key || '',
    shot: target.shot || '', frame: target.frame ?? null, segments: target.segment_ids,
    keyframe: target.keyframe_id || '', asset: target.reference_asset_id || '', media: target.reference_media_key || '',
    scope: target.reference_scope || '', revision: target.base_revision ?? null,
    version: target.reference_version ?? target.asset_version ?? null,
  })
}
/** 切到另一个目标时提示核对；草稿留在原目标，不把上一张图的意见带过来。 */
function noteOpinionSwitch(target: OpinionTarget | null | undefined) {
  if (!target) return
  const previousKey = activeOpinionKey.value
  activeOpinionKey.value = target.key
  if (!previousKey || previousKey === target.key) return
  const previous = opinionState(previousKey)
  updateOpinionState(target.key, {
    switchNotice: previous.text.trim()
      ? '已切换到' + opinionLocationText(target) + '；上一处未提交的意见没有带过来，请核对当前目标后再填写。'
      : '',
  })
}
function setOpinionText(target: OpinionTarget | null | undefined, text: string) {
  if (!target) return
  noteOpinionSwitch(target)
  const state = opinionState(target.key)
  const patch: Partial<OpinionComposer> = { text, error: '', message: '', switchNotice: state.switchNotice }
  if (state.lastAttempt && state.lastAttempt.text !== text) patch.lastAttempt = undefined
  if (state.result && state.result.text !== text) patch.result = null
  updateOpinionState(target.key, patch)
}
/** 切换“仅改本镜/修改共享来源”会改变意见归属；保留原文，但要求重新核对后再提交。 */
function setReferenceScope(scope: OpinionScope) {
  referenceScope.value = scope
  const target = referenceOpinionTarget.value
  if (!target) return
  /* 作用范围决定意见归属：无论是否已填写，都提示重新核对；旧回执与请求编号不沿用。 */
  updateOpinionState(target.key, {
    result: null, lastAttempt: undefined, error: '',
    message: '已切换为“' + opinionScopeLabel(scope) + '”，请核对本次意见位置后再提交；原文已保留。',
  })
  noteOpinionSwitch(target)
}
let opinionClientSequence = 0
function newOpinionClientId() {
  const uuid = (globalThis as Row).crypto?.randomUUID?.()
  if (typeof uuid === 'string' && uuid) return 'ui-' + uuid
  opinionClientSequence += 1
  return 'ui-' + Date.now().toString(36) + '-' + opinionClientSequence
}
function opinionTargetPayload(target: OpinionTarget): Row {
  const payload: Row = {}
  const assign = (key: string, value: unknown) => {
    if (value === undefined || value === null || value === '') return
    if (Array.isArray(value) && !value.length) return
    payload[key] = value
  }
  if (target.target_type === 'shot') {
    assign('shot', target.shot)
    assign('segment_ids', target.segment_ids)
  } else if (target.target_type === 'request') {
    assign('request_id', target.request_id); assign('image_no', target.image_no); assign('shot', target.shot)
    assign('frame', target.frame); assign('segment_ids', target.segment_ids)
  } else if (target.target_type === 'plan') {
    assign('plan_key', target.plan_key); assign('image_no', target.image_no); assign('shot', target.shot)
    assign('frame', target.frame); assign('purpose', target.purpose); assign('segment_ids', target.segment_ids)
  } else if (target.target_type === 'keyframe') {
    assign('keyframe_id', target.keyframe_id); assign('segment_ids', target.segment_ids); assign('shot', target.shot)
    assign('frame', target.frame); assign('request_id', target.request_id); assign('image_no', target.image_no)
    assign('asset_version', target.asset_version)
  } else {
    assign('reference_asset_id', target.reference_asset_id); assign('reference_version', target.reference_version)
    assign('reference_media_key', target.reference_media_key); assign('reference_scope', target.reference_scope || 'shot')
    assign('keyframe_id', target.keyframe_id); assign('request_id', target.request_id)
    assign('segment_ids', target.segment_ids); assign('shot', target.shot); assign('frame', target.frame)
    assign('image_no', target.image_no)
  }
  return payload
}
function buildOpinionPayload(target: OpinionTarget, text: string, clientId: string): Row {
  const body: Row = {
    project_id: String(project.value?.id || ''),
    episode_id: String(episodeId.value || ''),
    target_type: target.target_type,
    target: opinionTargetPayload(target),
    text,
    client_request_id: clientId,
  }
  if (target.base_revision !== undefined && target.base_revision !== null && target.base_revision !== '') {
    body.base_revision = target.base_revision
  }
  if (target.target_type === 'keyframe' || target.target_type === 'reference') body.reject = true
  return body
}
/* ---------- 返修意见：读取、保存与回读核对 ---------- */
type OpinionApiFailure = {
  status: number; message: string; code: string; current: Row | null; opinionCode: string; raw: Row
}
type OpinionApiResult = { ok: true; data: any } | ({ ok: false } & OpinionApiFailure)
function tryParseOpinionJson(value: unknown): unknown {
  if (typeof value !== 'string') return value
  const text = value.trim()
  if (!text || !/^[[{]/.test(text)) return value
  try { return JSON.parse(text) } catch { return value }
}
/** 现有 HTTP 客户端对非 2xx 只保证错误信息与状态码；这里兼容结构化错误，拿不到时只按可读信息处理。 */
function opinionFailureFromError(caught: unknown): OpinionApiFailure {
  const record = (caught && typeof caught === 'object' ? caught : {}) as Row
  const rawMessage = caught instanceof Error ? caught.message
    : typeof caught === 'string' ? caught : String(record.message || '')
  const sources: Row[] = []
  const pushSource = (value: unknown) => {
    const parsed = tryParseOpinionJson(value)
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return
    sources.push(parsed as Row)
    if ((parsed as Row).detail && typeof (parsed as Row).detail === 'object') sources.push((parsed as Row).detail as Row)
    if ((parsed as Row).error && typeof (parsed as Row).error === 'object') sources.push((parsed as Row).error as Row)
  }
  pushSource(rawMessage); pushSource(record.detail); pushSource(record.body); pushSource(record.data)
  pushSource(record.error); pushSource(record.response)
  const holders = sources.map(source => source.error && typeof source.error === 'object' ? source.error as Row : source)
  const detail = holders.find(source => source.code || source.message || source.current || source.opinion_code) || {}
  const status = Number(record.status ?? record.statusCode ?? detail.status ?? 0) || 0
  const code = String(record.code || detail.code || record.error_code || '').trim()
  let message = String(detail.message || detail.reason || '').trim()
  if (!message) {
    const parsedMessage = tryParseOpinionJson(rawMessage)
    message = typeof parsedMessage === 'string' ? rawMessage
      : parsedMessage && typeof parsedMessage === 'object' ? String((parsedMessage as Row).message || '') : rawMessage
  }
  const currentRaw = detail.current ?? detail.current_target ?? record.current
  const current = currentRaw && typeof currentRaw === 'object' && !Array.isArray(currentRaw)
    ? currentRaw as Row : null
  const opinionCode = String(detail.opinion_code || record.opinion_code
    || (code.startsWith('OP-') ? code : '') || '').trim()
  return { status, message: message || rawMessage || '后台未说明原因', code, current, opinionCode, raw: { ...record, ...detail } }
}
async function opinionApi(path: string, method = 'GET', data?: any): Promise<OpinionApiResult> {
  try {
    const result = await props.api('/drama' + path, method, data)
    const payload = result && typeof result === 'object' && 'data' in result ? (result as Row).data : result
    return { ok: true, data: payload }
  } catch (caught) {
    return { ok: false, ...opinionFailureFromError(caught) }
  }
}
function opinionQueryPath(params: Record<string, unknown>) {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue
    query.set(key, String(value))
  }
  const text = query.toString()
  return '/repair-opinions' + (text ? '?' + text : '')
}
function currentOpinionOwner() {
  return String(project.value?.id || '') + ':' + String(episodeId.value || '')
}
function pickRowText(...values: unknown[]) {
  for (const value of values) {
    if (value === undefined || value === null || typeof value === 'object') continue
    const text = String(value).trim()
    if (text) return text
  }
  return ''
}
function uniqueTexts(values: unknown[]) {
  const seen = new Set<string>()
  const result: string[] = []
  for (const value of values) {
    if (value === undefined || value === null || typeof value === 'object') continue
    const text = String(value).trim()
    if (!text || seen.has(text)) continue
    seen.add(text); result.push(text)
  }
  return result
}
function normalizeOpinionBoolean(value: unknown): boolean | null {
  if (value === true || value === false) return value
  if (typeof value === 'string') {
    if (/^(true|1|yes|已回退|是)$/i.test(value.trim())) return true
    if (/^(false|0|no|未回退|否)$/i.test(value.trim())) return false
  }
  return null
}
function isLegacyOpinionSource(source: string) {
  return /note|rejection|legacy/i.test(String(source || ''))
}
const OPINION_STATUS_LABELS: Record<string, string> = {
  open: '待处理', pending: '待处理', new: '待处理', todo: '待处理', queued: '待处理', submitted: '待处理',
  rework: '待返修', in_progress: '待返修', processing: '待返修', changes_requested: '待返修',
  rework_required: '待返修', pending_rework: '待返修',
  resolved: '已处理', done: '已处理', completed: '已处理', fixed: '已处理', closed: '已处理', handled: '已处理',
  confirmed: '已确认', accepted: '已确认', adopted: '已确认', effective: '已确认',
  rejected: '已驳回', invalid: '已关闭', dismissed: '已关闭', cancelled: '已关闭', canceled: '已关闭',
}
function opinionStatusLabel(code: unknown, explicit?: unknown) {
  const explicitText = String(explicit || '').trim()
  if (explicitText) return explicitText
  const raw = String(code || '').trim()
  if (!raw) return '状态未说明'
  if (/[\u4e00-\u9fa5]/.test(raw)) return raw
  return OPINION_STATUS_LABELS[raw.toLowerCase()] || '状态未说明'
}
function normalizeOpinionTargetType(raw: unknown, fields: Row): OpinionTargetType | '' {
  const text = String(raw || '').toLowerCase()
  if (/keyframe|关键帧/.test(text)) return 'keyframe'
  if (/reference|参考/.test(text)) return 'reference'
  if (/plan|规划/.test(text)) return 'plan'
  if (/request|需求/.test(text)) return 'request'
  if (/shot|镜头/.test(text)) return 'shot'
  if (fields.reference_asset_id || fields.reference_media_key || fields.asset_id) return 'reference'
  if (fields.keyframe_id) return 'keyframe'
  if (fields.plan_key) return 'plan'
  if (fields.request_id) return 'request'
  if (fields.shot) return 'shot'
  return ''
}
function opinionReferenceSourceText(raw: unknown) {
  if (!raw) return ''
  if (typeof raw === 'string') return raw
  if (typeof raw !== 'object' || Array.isArray(raw)) return ''
  const row = raw as Row
  const asset = row.asset_id || row.reference_asset_id || ''
  const name = row.name || row.reference_name || ''
  const version = row.version ?? row.reference_version ?? ''
  const currentVersion = row.current_version ?? row.currentVersion ?? ''
  const parts: string[] = []
  if (name) parts.push(String(name))
  if (asset && !name) parts.push('素材 ' + asset)
  if (version !== '' && version !== null && version !== undefined) parts.push('版本 ' + version)
  else if (currentVersion !== '' && currentVersion !== null && currentVersion !== undefined) parts.push('当前版本 ' + currentVersion)
  if (row.current === false || row.is_current === false || row.is_stale === true) parts.push('已不是当前版本')
  if (row.source_request_id || row.request_id) parts.push('来源需求 ' + String(row.source_request_id || row.request_id))
  return parts.join(' · ') || '来源信息未记录'
}
function opinionReferenceLocationsText(raw: unknown) {
  const list = Array.isArray(raw) ? raw : raw ? [raw] : []
  return list.map(item => {
    if (typeof item === 'string') return item
    if (!item || typeof item !== 'object') return ''
    const row = item as Row
    return [
      row.image_no || row.request_id || '', row.shot || '',
      row.frame ? '第 ' + row.frame + ' 帧' : '',
      row.keyframe_id ? '关键帧 ' + row.keyframe_id : '',
      row.purpose || '',
    ].filter(Boolean).join(' · ')
  }).filter(Boolean).join('；')
}
function unwrapOpinionRecord(raw: unknown): Row {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {}
  const row = raw as Row
  for (const key of ['opinion', 'item', 'record']) {
    const nested = row[key]
    if (nested && typeof nested === 'object' && !Array.isArray(nested)) {
      const inner = nested as Row
      if (inner.opinion_id || inner.opinion_code || inner.id || inner.text) {
        return { ...row, ...inner, target: inner.target ?? row.target, position: inner.position ?? row.position }
      }
    }
  }
  return row
}
function extractOpinionRows(data: unknown): Row[] {
  if (Array.isArray(data)) return data as Row[]
  if (!data || typeof data !== 'object') return []
  const row = data as Row
  for (const key of ['items', 'opinions', 'records', 'list', 'results']) {
    if (Array.isArray(row[key])) return row[key] as Row[]
  }
  if (row.opinion && typeof row.opinion === 'object') return [row.opinion as Row]
  if (row.opinion_id || row.opinion_code || row.text) return [row]
  return []
}
function opinionRowLocationText(row: RepairOpinionRow) {
  if (!row.target_type) return [row.image_no, row.shot, row.plan_key, row.request_id].filter(Boolean).join(' · ') || '位置未记录'
  return opinionLocationText({
    key: row.key, target_type: row.target_type, request_id: row.request_id, image_no: row.image_no,
    shot: row.shot, frame: row.frame, segment_ids: row.segment_ids, plan_key: row.plan_key,
    keyframe_id: row.keyframe_id, reference_asset_id: row.reference_asset_id,
    reference_media_key: row.reference_media_key,
    reference_name: String(row.raw.reference_name || row.raw.name ||
      (row.raw.reference_source && typeof row.raw.reference_source === 'object'
        ? (row.raw.reference_source as Row).name || '' : '') || ''),
    reference_scope: row.reference_scope || undefined, base_revision: null, reference_version: null,
  }) || '位置未记录'
}
function normalizeOpinionRow(rawLike: unknown): RepairOpinionRow | null {
  const row = unwrapOpinionRecord(rawLike)
  if (!row || !Object.keys(row).length) return null
  const target = row.target && typeof row.target === 'object' && !Array.isArray(row.target) ? row.target as Row : {}
  const position = row.position && typeof row.position === 'object' && !Array.isArray(row.position) ? row.position as Row : {}
  const location = row.location && typeof row.location === 'object' && !Array.isArray(row.location) ? row.location as Row : {}
  const merged: Row = { ...target, ...location, ...position, ...row }
  const opinionId = pickRowText(row.opinion_id, target.opinion_id, position.opinion_id)
  const opinionCode = pickRowText(row.opinion_code, row.code, target.opinion_code, position.opinion_code)
  const legacyId = pickRowText(row.id, row.note_id, row.legacy_id, row.source_id, row.keyframe_note_id,
    row.reference_note_id, row.request_rejection_id, target.note_id, position.note_id)
  const id = opinionId || legacyId || opinionCode
  if (!id) return null
  const code = opinionCode || opinionId || legacyId
  const source = pickRowText(row.source, target.source, position.source) || 'opinion'
  const targetType = normalizeOpinionTargetType(pickRowText(row.target_type, target.target_type, position.target_type), merged)
  const rawStatus = pickRowText(row.status, row.status_code, target.status, position.status)
  const rawState = pickRowText(row.state, target.state, position.state)
  const rawNotes = Array.isArray(row.notes) ? row.notes as Row[]
    : Array.isArray(target.notes) ? target.notes as Row[] : []
  const firstNote = rawNotes[0] || {}
  const segmentsRaw = (Array.isArray(row.segment_ids) && row.segment_ids.length ? row.segment_ids : null)
    ?? (Array.isArray(target.segment_ids) && target.segment_ids.length ? target.segment_ids : null)
    ?? (Array.isArray(position.segment_ids) && position.segment_ids.length ? position.segment_ids : null)
    ?? position.segment_id ?? target.segment_id ?? row.segment_id ?? []
  const segmentIds = Array.isArray(segmentsRaw) ? segmentsRaw.map(String) : [String(segmentsRaw)]
  const frameRaw = pickRowText(row.frame, target.frame, position.frame)
  const frameNumber = frameRaw === '' ? null : Number(frameRaw)
  const scopeRaw = pickRowText(row.reference_scope, target.reference_scope, position.reference_scope, row.scope)
  const scope: OpinionScope | '' = scopeRaw === 'shared' ? 'shared'
    : (scopeRaw === 'shot' || scopeRaw === 'local') ? 'shot' : ''
  const legacyIds = uniqueTexts([
    row.note_id, row.legacy_id, row.source_id, row.keyframe_note_id, row.reference_note_id,
    row.request_rejection_id, target.note_id, position.note_id, ...rawNotes.map(note => note.id),
  ]).filter(value => value !== opinionId && value !== opinionCode)
  /* 后台以 rolled_back 表示“打回是否已回退”；纯意见不展示这一项，存量打回与本次打回才展示。 */
  const legacySource = isLegacyOpinionSource(source)
  const reject = normalizeOpinionBoolean(row.reject ?? target.reject) === true
  const explicitRollback = row.reverted ?? row.returned ?? row.rollback ?? row.reverted_to_previous
    ?? row.is_reverted ?? row.reverted_to ?? firstNote.reverted ?? firstNote.returned
  const rollback = explicitRollback !== undefined && explicitRollback !== null
    ? explicitRollback : ((reject || legacySource) ? row.rolled_back : undefined)
  const result: RepairOpinionRow = {
    key: id,
    opinion_id: opinionId || id,
    opinion_code: code,
    client_request_id: pickRowText(row.client_request_id, target.client_request_id, position.client_request_id),
    target_type: targetType,
    source,
    legacy_ids: legacyIds,
    text: pickRowText(row.text, row.original_text, row.content, row.note, target.text),
    status: rawStatus,
    status_label: opinionStatusLabel(rawStatus || rawState, pickRowText(row.status_label, row.status_text, target.status_label, position.status_label)),
    state: rawState,
    created: pickRowText(row.submitted_at, row.created_at, row.created, row.submitted_time, row.time, target.submitted_at),
    operator: pickRowText(row.operator, row.submitted_by, row.rejected_by, row.by, target.operator),
    reverted: normalizeOpinionBoolean(rollback),
    reject,
    request_id: pickRowText(merged.request_id, target.request_id, position.request_id),
    image_no: pickRowText(merged.image_no, target.image_no, position.image_no),
    shot: pickRowText(merged.shot, target.shot, position.shot),
    frame: Number.isFinite(frameNumber) ? frameNumber : null,
    segment_ids: segmentIds,
    plan_key: pickRowText(merged.plan_key, target.plan_key, position.plan_key),
    keyframe_id: pickRowText(merged.keyframe_id, target.keyframe_id, position.keyframe_id),
    reference_asset_id: pickRowText(merged.reference_asset_id, merged.asset_id, target.reference_asset_id, target.asset_id, position.reference_asset_id),
    reference_media_key: pickRowText(merged.reference_media_key, target.reference_media_key, position.reference_media_key),
    reference_name: pickRowText(merged.reference_name, target.reference_name, position.reference_name,
      row.reference_source && typeof row.reference_source === 'object' ? (row.reference_source as Row).name : ''),
    reference_scope: scope,
    reference_source_request_id: pickRowText(merged.reference_source_request_id, target.reference_source_request_id,
      position.reference_source_request_id, row.reference_source && typeof row.reference_source === 'object' ? (row.reference_source as Row).request_id : ''),
    reference_source_text: opinionReferenceSourceText(row.reference_source ?? target.reference_source ?? position.reference_source),
    reference_locations_text: opinionReferenceLocationsText(row.reference_locations ?? target.reference_locations ?? position.reference_locations),
    revision: pickRowText(row.base_revision, row.revision, target.base_revision, target.revision,
      position.base_revision, position.revision, merged.base_revision, merged.revision),
    location_text: '',
    raw: { ...row, target, position },
  }
  result.location_text = pickRowText(row.location_text, row.position_text, row.location_label)
    || opinionRowLocationText(result)
  return result
}
function opinionRowMapKey(row: RepairOpinionRow) {
  return row.opinion_id || row.opinion_code || row.key
}
function sortOpinionRows(rows: RepairOpinionRow[]) {
  return [...rows].sort((left, right) => {
    const leftTime = String(left.created || '')
    const rightTime = String(right.created || '')
    if (leftTime !== rightTime) return rightTime.localeCompare(leftTime)
    return String(right.opinion_code || '').localeCompare(String(left.opinion_code || ''))
  })
}
function dedupeOpinionRows(rows: RepairOpinionRow[]) {
  const seenIds = new Set<string>()
  const seenLegacy = new Set<string>()
  const result: RepairOpinionRow[] = []
  for (const row of rows) {
    const ids = [row.opinion_id, row.opinion_code].filter(Boolean)
    if (ids.some(id => seenIds.has(id))) continue
    if (row.legacy_ids.some(id => seenLegacy.has(id))) continue
    ids.forEach(id => seenIds.add(id))
    row.legacy_ids.forEach(id => seenLegacy.add(id))
    result.push(row)
  }
  return result
}
function mergeOpinionRows(incoming: RepairOpinionRow[]) {
  if (!incoming.length) return
  repairOpinionsMutationSeq += 1
  const map = new Map<string, RepairOpinionRow>()
  for (const row of repairOpinions.value) map.set(opinionRowMapKey(row), row)
  for (const row of incoming) {
    const mapKey = opinionRowMapKey(row)
    const existing = map.get(mapKey)
    map.set(mapKey, existing
      ? { ...existing, ...row, legacy_ids: uniqueTexts([...existing.legacy_ids, ...row.legacy_ids]) }
      : row)
  }
  repairOpinions.value = sortOpinionRows(dedupeOpinionRows([...map.values()]))
}
function replaceOpinionRows(rows: RepairOpinionRow[]) {
  repairOpinions.value = sortOpinionRows(dedupeOpinionRows(rows))
}
function opinionMatchingSegments(left: string[], right: string[]) {
  return !left.length || !right.length || left.some(id => right.includes(id))
}
/** 读回的意见是否属于当前目标：按类型、目标编号与本次位置核对；共享参考按提出位置归属，不串图。 */
function opinionMatchesTarget(opinion: RepairOpinionRow, target: OpinionTarget) {
  if (opinion.target_type && opinion.target_type !== target.target_type) return false
  if (target.target_type === 'request') {
    if (target.request_id && opinion.request_id) return target.request_id === opinion.request_id
    if (target.image_no && opinion.image_no) {
      return target.image_no === opinion.image_no && (!target.shot || !opinion.shot || target.shot === opinion.shot)
    }
    return false
  }
  if (target.target_type === 'plan') {
    if (target.plan_key && opinion.plan_key) return target.plan_key === opinion.plan_key
    if (target.image_no && opinion.image_no) return target.image_no === opinion.image_no
    return Boolean(target.shot && opinion.shot === target.shot && target.frame !== null && opinion.frame === target.frame)
  }
  if (target.target_type === 'shot') {
    return Boolean(target.shot && opinion.shot === target.shot &&
      opinionMatchingSegments(opinion.segment_ids, target.segment_ids))
  }
  if (target.target_type === 'keyframe') {
    if (target.keyframe_id && opinion.keyframe_id) return target.keyframe_id === opinion.keyframe_id
    return Boolean(target.shot && opinion.shot === target.shot && target.frame !== null &&
      opinion.frame === target.frame && opinionMatchingSegments(opinion.segment_ids, target.segment_ids))
  }
  /* reference：共享参考保留本次提出意见的位置，必须按关键帧/需求定位，不按素材在所有引用位置重复显示。
     范围（仅改本镜/修改共享来源）是每条意见自己的属性，只用于展示与提交，不因当前单选切换而隐藏已有意见。 */
  if (target.reference_asset_id && opinion.reference_asset_id && target.reference_asset_id !== opinion.reference_asset_id) return false
  if (target.reference_media_key && opinion.reference_media_key && target.reference_media_key !== opinion.reference_media_key) return false
  if (!opinion.reference_asset_id && !opinion.reference_media_key) return false
  if (target.keyframe_id && opinion.keyframe_id) {
    /* 两边都有位置时按关键帧严格归属：旧关键帧上的共享意见不在新关键帧重复出现。 */
    return target.keyframe_id === opinion.keyframe_id
  }
  if (target.request_id && opinion.request_id) return target.request_id === opinion.request_id
  return Boolean(target.shot && opinion.shot === target.shot &&
    (target.frame === null || opinion.frame === null || target.frame === opinion.frame) &&
    opinionMatchingSegments(opinion.segment_ids, target.segment_ids))
}
/**
 * 参考图意见按关键帧提交时，后台位置以关键帧为准；若当前打开位置能唯一对应到一张需求，
 * 列表位置补齐图号，但范围文字仍用该条意见自己的“仅改本镜/修改共享来源”，不随当前选择变化。
 */
function opinionLocationForTarget(row: RepairOpinionRow, target: OpinionTarget | null | undefined) {
  if (!target || target.target_type !== 'reference' || row.target_type !== 'reference') return row.location_text
  if (!row.keyframe_id || row.keyframe_id !== target.keyframe_id) return row.location_text
  if (target.reference_asset_id && row.reference_asset_id && target.reference_asset_id !== row.reference_asset_id) {
    return row.location_text
  }
  return opinionLocationText({
    key: row.key, target_type: 'reference',
    reference_asset_id: row.reference_asset_id || target.reference_asset_id,
    reference_media_key: row.reference_media_key || target.reference_media_key,
    reference_name: row.reference_name || target.reference_name,
    reference_scope: row.reference_scope || target.reference_scope || 'shot',
    request_id: row.request_id || target.request_id,
    image_no: row.image_no || target.image_no,
    shot: row.shot || target.shot,
    frame: row.frame ?? target.frame,
    segment_ids: row.segment_ids.length ? row.segment_ids : target.segment_ids,
  })
}
function opinionsForTarget(target: OpinionTarget | null | undefined) {
  if (!target) return []
  return repairOpinions.value.filter(opinion => opinionMatchesTarget(opinion, target))
}
/**
 * 旧打回记录与统一意见合并显示：同一意见编号只显示一次；存量记录按来源和原文精确配对去重，
 * 不做模糊合并，避免把同文本的两条独立意见误并。
 */
function visibleLegacyNotes(notes: ReviewNote[] | undefined, target: OpinionTarget | null | undefined) {
  const list = notes || []
  if (!target) return list
  const opinions = opinionsForTarget(target)
  const ids = new Set<string>()
  for (const opinion of opinions) {
    if (opinion.opinion_id) ids.add(opinion.opinion_id)
    if (opinion.opinion_code) ids.add(opinion.opinion_code)
    for (const id of opinion.legacy_ids) ids.add(id)
  }
  const legacyTextCounts = new Map<string, number>()
  for (const opinion of opinions) {
    if (!isLegacyOpinionSource(opinion.source)) continue
    const text = opinion.text.trim()
    if (!text) continue
    legacyTextCounts.set(text, (legacyTextCounts.get(text) || 0) + 1)
  }
  const result: ReviewNote[] = []
  for (const note of list) {
    const record = note as Row
    const noteIds = [record.id, record.opinion_id, record.opinion_code, record.note_id]
      .map(value => String(value || '')).filter(Boolean)
    if (noteIds.some(id => ids.has(id))) continue
    const text = reviewNoteText(note)
    const remaining = legacyTextCounts.get(text) || 0
    if (remaining > 0) {
      legacyTextCounts.set(text, remaining - 1)
      continue
    }
    result.push(note)
  }
  return result
}
function opinionRowMeta(row: RepairOpinionRow) {
  const parts: string[] = []
  if (row.operator) parts.push('操作人：' + row.operator)
  if (row.reverted !== null) parts.push('是否回退：' + (row.reverted ? '已回退' : '未回退'))
  else if (row.reject) parts.push('是否回退：未记录')
  return parts.join(' · ')
}
async function fetchOpinionList(params: Record<string, unknown>) {
  const result = await opinionApi(opinionQueryPath(params))
  if (!result.ok) {
    return { ok: false as const, rows: [] as RepairOpinionRow[], error: result.message || '意见读取失败', status: result.status }
  }
  const rows = extractOpinionRows(result.data).map(normalizeOpinionRow)
    .filter((row): row is RepairOpinionRow => Boolean(row))
  return { ok: true as const, rows: dedupeOpinionRows(rows), error: '', status: 200 }
}
function loadRepairOpinions(): Promise<RepairOpinionRow[]> {
  const projectId = String(project.value?.id || '')
  const episode = String(episodeId.value || '')
  if (!projectId || !episode) {
    replaceOpinionRows([])
    repairOpinionsState.value = 'idle'; repairOpinionsError.value = ''
    return Promise.resolve([])
  }
  const owner = currentOpinionOwner()
  if (repairOpinionsPending && repairOpinionsPending.owner === owner) return repairOpinionsPending.promise
  const token = ++repairOpinionsToken
  const mutationSeq = repairOpinionsMutationSeq
  if (!repairOpinions.value.length) repairOpinionsState.value = 'loading'
  repairOpinionsError.value = ''
  const promise = (async () => {
    const result = await fetchOpinionList({ project_id: projectId, episode_id: episode, limit: 500 })
    if (token !== repairOpinionsToken || owner !== currentOpinionOwner()) return []
    if (!result.ok) {
      repairOpinionsError.value = result.error
      repairOpinionsState.value = 'error'
      return repairOpinions.value
    }
    if (mutationSeq !== repairOpinionsMutationSeq) mergeOpinionRows(result.rows)
    else replaceOpinionRows(result.rows)
    repairOpinionsState.value = 'loaded'
    repairOpinionsError.value = ''
    return repairOpinions.value
  })().finally(() => {
    if (repairOpinionsPending?.token === token) repairOpinionsPending = null
  })
  repairOpinionsPending = { owner, token, promise }
  return promise
}
function opinionTargetQuery(target: OpinionTarget): Record<string, unknown> {
  if (target.target_type === 'request') {
    if (target.request_id) return { request_id: target.request_id }
    if (target.image_no) return { image_no: target.image_no, ...(target.shot ? { shot: target.shot } : {}) }
    return {}
  }
  if (target.target_type === 'plan') {
    if (target.plan_key) return { plan_key: target.plan_key }
    if (target.image_no) return { image_no: target.image_no }
    return target.shot ? { shot: target.shot, ...(target.frame ? { frame: target.frame } : {}) } : {}
  }
  if (target.target_type === 'shot') {
    return { shot: target.shot || '', ...(target.segment_ids[0] ? { segment_id: target.segment_ids[0] } : {}) }
  }
  if (target.target_type === 'keyframe') {
    if (target.keyframe_id) return { keyframe_id: target.keyframe_id }
    return target.shot ? { shot: target.shot, ...(target.frame ? { frame: target.frame } : {}) } : {}
  }
  return target.reference_asset_id ? { reference_asset_id: target.reference_asset_id } : {}
}
/** 打开一个位置时按目标补读意见：不受全量列表分页影响，也不会把其他位置的意见带过来。 */
async function loadOpinionsForTarget(target: OpinionTarget | null | undefined) {
  if (!target) return
  const projectId = String(project.value?.id || '')
  const episode = String(episodeId.value || '')
  if (!projectId || !episode) return
  const owner = currentOpinionOwner()
  const params = opinionTargetQuery(target)
  if (!Object.keys(params).length) return
  const result = await fetchOpinionList({ project_id: projectId, episode_id: episode, ...params, limit: 200 })
  if (owner !== currentOpinionOwner()) return
  if (!result.ok) {
    targetOpinionErrors.value = { ...targetOpinionErrors.value, [target.key]: result.error || '意见读取失败' }
    return
  }
  const nextErrors = { ...targetOpinionErrors.value }
  delete nextErrors[target.key]
  targetOpinionErrors.value = nextErrors
  mergeOpinionRows(result.rows)
  if (repairOpinionsState.value === 'idle' || repairOpinionsState.value === 'loading') repairOpinionsState.value = 'loaded'
  if (repairOpinionsState.value === 'error' && !repairOpinionsError.value) repairOpinionsState.value = 'loaded'
}
function targetOpinionErrorFor(target: OpinionTarget | null | undefined) {
  return target ? targetOpinionErrors.value[target.key] || '' : ''
}
function currentTargetForKey(key: string): OpinionTarget | null {
  if (requestOpinionTarget.value?.key === key) return requestOpinionTarget.value
  if (planOpinionTarget.value?.key === key) return planOpinionTarget.value
  if (shotOpinionTarget.value?.key === key) return shotOpinionTarget.value
  if (referenceOpinionTarget.value?.key === key) return referenceOpinionTarget.value
  if (key.startsWith('keyframe:')) {
    const frame = keyframes.value.find(item => 'keyframe:' + String(item.id || '') === key)
    return frame ? keyframeOpinionTargetFor(frame) : null
  }
  return null
}
async function refreshEpisodeKeyframes(): Promise<boolean> {
  const owner = episodeId.value
  if (!owner) return false
  try {
    const result = await props.api('/drama/episodes/' + owner + '/keyframes')
    const data = result && typeof result === 'object' && 'data' in result ? (result as Row).data : result
    if (owner !== episodeId.value || !Array.isArray(data)) return false
    keyframes.value = data as SegmentKeyframe[]
    return true
  } catch { return false }
}
function refreshTimelineReferenceFromKeyframes() {
  const context = timelineReference.value
  if (!context) return
  const frame = keyframes.value.find(item => item.id === context.frame.id)
  const image = frame?.reference_images?.find(item =>
    (context.image.asset_id && item.asset_id === context.image.asset_id) ||
    (context.image.media_key && item.media_key === context.image.media_key))
  if (frame && image) timelineReference.value = { frame, image }
}
async function refreshTargetAfterConflict(target: OpinionTarget) {
  const owner = currentOpinionOwner()
  if (target.target_type === 'request' || target.target_type === 'plan') {
    await Promise.all([loadImageRequests(), loadImageSummary()])
    if (owner !== currentOpinionOwner()) return
    if (requestDetail.value) {
      const updated = (imageRequests.value || []).find(row =>
        String(row.request_id || '') === String(requestDetail.value?.request_id || ''))
      if (updated) requestDetail.value = { ...requestDetail.value, ...updated }
    }
    if (planDetail.value) {
      /* 规划条目已撤出时保留原详情与原文，让冲突原因和已填内容仍在输入处可见；不能静默把输入区关掉。 */
      const updated = imagePlanCards().find(card => card.key === planDetail.value?.key)
      if (updated) planDetail.value = updated
    }
  } else if (target.target_type === 'keyframe' || target.target_type === 'reference') {
    const previousFrame = target.target_type === 'keyframe'
      ? keyframes.value.find(item => item.id === target.keyframe_id) || null : null
    const [refreshed] = await Promise.all([refreshEpisodeKeyframes(), loadImageRequests()])
    if (refreshed) {
      refreshTimelineReferenceFromKeyframes()
      if (target.target_type === 'keyframe') {
        const stillCurrent = keyframes.value.some(item => item.id === target.keyframe_id && item.current)
        if (stillCurrent) staleKeyframe.value = null
        else staleKeyframe.value = previousFrame || staleKeyframe.value
      }
    }
  }
  await loadOpinionsForTarget(currentTargetForKey(target.key) || target)
}
function verifyOpinionReadback(row: RepairOpinionRow, target: OpinionTarget, text: string, responseRow: RepairOpinionRow | null) {
  if (responseRow) {
    const matchesId = Boolean(
      (responseRow.opinion_id && (row.opinion_id === responseRow.opinion_id || row.opinion_code === responseRow.opinion_id)) ||
      (responseRow.opinion_code && (row.opinion_code === responseRow.opinion_code || row.opinion_id === responseRow.opinion_code)),
    )
    if (!matchesId) return '回读意见编号与本次返回不一致'
  }
  if (row.text.trim() !== text.trim()) return '回读原文与本次提交不一致'
  if (!opinionMatchesTarget(row, target)) return '回读位置与当前提交目标不一致'
  if (target.target_type === 'reference' && target.reference_scope && row.reference_scope
    && target.reference_scope !== row.reference_scope) {
    return '回读的参考图作用范围与本次选择不一致'
  }
  const readRevision = String(row.revision || '').trim()
  const targetRevision = String(target.base_revision ?? '').trim()
  if (readRevision && targetRevision && readRevision !== targetRevision) {
    return '回读版本（' + readRevision + '）与本次提交版本（' + targetRevision + '）不一致'
  }
  return ''
}
function opinionMismatchDetail(row: RepairOpinionRow, target: OpinionTarget) {
  const rowRevision = row.revision ? '（修订 ' + row.revision + '）' : ''
  const targetRevision = target.base_revision !== undefined && target.base_revision !== null && target.base_revision !== ''
    ? '（修订 ' + target.base_revision + '）' : ''
  return '回读意见 ' + (row.opinion_code || row.opinion_id) + ' 在 ' + row.location_text + rowRevision +
    '；当前选择 ' + opinionLocationText(target) + targetRevision
}
type OpinionReadbackResult = { outcome: 'verified' | 'mismatch' | 'missing' | 'error'; row: RepairOpinionRow | null; error: string; detail: string }
async function readBackSubmittedOpinion(target: OpinionTarget, text: string, clientId: string,
  responseRow: RepairOpinionRow | null): Promise<OpinionReadbackResult> {
  const projectId = String(project.value?.id || '')
  const episode = String(episodeId.value || '')
  const queries: Array<{ params: Record<string, unknown>; match: (row: RepairOpinionRow) => boolean }> = []
  /* 先按对外意见编号回读（与用户看到的编号一致），再按内部编号和请求编号兜底。 */
  if (responseRow?.opinion_code) {
    const wanted = responseRow.opinion_code
    queries.push({ params: { project_id: projectId, episode_id: episode, opinion_code: wanted },
      match: row => row.opinion_code === wanted || row.opinion_id === wanted })
  }
  if (responseRow?.opinion_id) {
    const wanted = responseRow.opinion_id
    queries.push({ params: { project_id: projectId, episode_id: episode, opinion_id: wanted },
      match: row => row.opinion_id === wanted || row.opinion_code === wanted })
  }
  queries.push({ params: { project_id: projectId, client_request_id: clientId },
    match: row => row.client_request_id === clientId })
  let lastError = ''
  let sawOk = false
  for (const query of queries) {
    const result = await fetchOpinionList(query.params)
    if (!result.ok) { lastError = result.error; continue }
    sawOk = true
    const matched = result.rows.find(query.match)
    if (!matched) continue
    const mismatch = verifyOpinionReadback(matched, target, text, responseRow)
    if (mismatch) return { outcome: 'mismatch', row: matched, error: '', detail: mismatch + '；' + opinionMismatchDetail(matched, target) }
    return { outcome: 'verified', row: matched, error: '', detail: '' }
  }
  if (!sawOk && lastError) return { outcome: 'error', row: null, error: lastError, detail: '' }
  return { outcome: 'missing', row: null, error: lastError, detail: '' }
}
async function refreshKeyframesAfterOpinion(target: OpinionTarget) {
  if (target.target_type !== 'keyframe' && target.target_type !== 'reference') return
  const refreshed = await refreshEpisodeKeyframes()
  if (refreshed) {
    refreshTimelineReferenceFromKeyframes()
    await loadOpinionsForTarget(currentTargetForKey(target.key) || target)
    return
  }
  const state = opinionState(target.key)
  updateOpinionState(target.key, {
    message: [state.message, '意见已保存；关键帧/参考图状态暂未刷新，请稍后刷新核对。'].filter(Boolean).join(' '),
  })
}
function applyOpinionSuccess(target: OpinionTarget, row: RepairOpinionRow, options: { reused?: boolean; verified?: boolean; message?: string }) {
  mergeOpinionRows([row])
  const previous = opinionState(target.key)
  const reused = options.reused !== undefined ? options.reused : Boolean(row.raw.reused || row.raw.created === false)
  const result: OpinionResultView = {
    code: row.opinion_code || row.opinion_id || '编号未返回',
    /* 参考图名称来自当前打开位置；回读已核对为同一目标，结果行优先显示带名称的位置。 */
    location: target.target_type === 'reference' && target.reference_name
      ? opinionLocationText(target) : (row.location_text || opinionLocationText(target)),
    status: row.status_label || row.status || '状态未记录',
    text: row.text || previous.text.trim(),
    created: row.created,
    verified: options.verified !== false,
    reused,
    note: options.message || '',
  }
  updateOpinionState(target.key, {
    submitting: false,
    text: options.verified === false ? previous.text : '',
    lastAttempt: options.verified === false ? previous.lastAttempt : undefined,
    error: '',
    message: options.message || (reused ? '本次未重复保存，已按原意见编号回读。' : ''),
    switchNotice: '',
    result,
  })
  if (target.target_type === 'keyframe' || target.target_type === 'reference') {
    void refreshKeyframesAfterOpinion(target)
  }
}
async function handleOpinionConflict(target: OpinionTarget, failure: OpinionApiFailure) {
  const oldText = opinionLocationText(target) +
    (target.base_revision !== undefined && target.base_revision !== null && target.base_revision !== ''
      ? '（修订 ' + target.base_revision + '）' : '')
  updateOpinionState(target.key, { submitting: true, error: '', message: '目标或版本有变化，正在刷新当前目标位置…' })
  await refreshTargetAfterConflict(target)
  const currentTarget = currentTargetForKey(target.key)
  const currentText = currentTarget ? opinionLocationText(currentTarget) + (
    currentTarget.base_revision !== undefined && currentTarget.base_revision !== null && currentTarget.base_revision !== ''
      ? '（修订 ' + currentTarget.base_revision + '）' : '') : ''
  const parts = ['意见未提交：' + (failure.message || '后台未说明原因')]
  parts.push('提交时位置：' + oldText)
  if (currentText && currentText !== oldText) parts.push('刷新后位置：' + currentText)
  parts.push('请核对当前目标与版本后再提交；原文已保留，不会自动转给其他图位')
  if (target.target_type === 'keyframe') {
    const frame = keyframes.value.find(item => item.id === target.keyframe_id)
    const candidates = frame && frame.current ? keyframeRequestCandidates(frame) : []
    if (frame && frame.current && candidates.length > 1 && !keyframeRequestChoiceFor(frame)) {
      parts.push('请在该关键帧的图位列明确选择本次意见的图位后重新提交，不会自动取第一张')
    }
  }
  updateOpinionState(target.key, {
    submitting: false, error: parts.join('；'), message: '', lastAttempt: undefined,
  })
}
/**
 * 统一提交：每个目标独立草稿与请求编号；失败保留原文与目标；响应不确定先回读；
 * 成功后按意见编号回读校验目标、版本、原文，再清空输入并显示编号/位置/状态。
 */
async function submitOpinion(target: OpinionTarget | null | undefined): Promise<RepairOpinionRow | null> {
  if (!target) return null
  const key = target.key
  const state = opinionState(key)
  if (state.submitting) return null
  const projectId = String(project.value?.id || '')
  const episode = String(episodeId.value || '')
  if (!projectId || !episode) {
    updateOpinionState(key, { error: '未选定项目和集，意见未提交。', message: '' })
    return null
  }
  const text = state.text.trim()
  if (!text) {
    updateOpinionState(key, { error: '请先填写意见原文。', message: '' })
    return null
  }
  const sig = opinionTargetSignature(target)
  const reuseAttempt = Boolean(state.lastAttempt && state.lastAttempt.text === text && state.lastAttempt.targetSig === sig)
  const clientId = reuseAttempt ? state.lastAttempt!.clientId : newOpinionClientId()
  noteOpinionSwitch(target)
  updateOpinionState(key, {
    submitting: true, error: '', message: '正在提交意见…', switchNotice: '',
    lastAttempt: { clientId, text, targetSig: sig },
  })
  const posted = await opinionApi('/repair-opinions', 'POST', buildOpinionPayload(target, text, clientId))
  if (posted.ok) {
    const responseRow = normalizeOpinionRow(posted.data)
    const readback = await readBackSubmittedOpinion(target, text, clientId, responseRow)
    if (readback.outcome === 'verified' && readback.row) {
      applyOpinionSuccess(target, readback.row, { verified: true, reused: Boolean(responseRow?.raw?.reused || responseRow?.raw?.created === false) })
      return readback.row
    }
    if (readback.outcome === 'mismatch') {
      if (readback.row) mergeOpinionRows([readback.row])
      updateOpinionState(key, {
        submitting: false, message: '',
        error: '意见已保存，但回读核对与本次提交不一致：' + readback.detail +
          '。原文已保留，请不要直接重复提交；请刷新页面核对该意见的位置与原文。',
      })
      return null
    }
    const code = responseRow?.opinion_code || responseRow?.opinion_id || ''
    if (responseRow) mergeOpinionRows([responseRow])
    updateOpinionState(key, {
      submitting: false, error: '',
      message: (code
        ? '意见已保存（编号 ' + code + '），但回读校验未完成'
        : '提交已发出，但后台未返回意见编号，回读也未查到该意见') +
        '；原文已保留，请稍后点击“提交意见”重试或刷新核对（会复用同一请求编号，不会重复保存）。',
      result: code ? {
        code, location: responseRow?.location_text || opinionLocationText(target),
        status: responseRow?.status_label || responseRow?.status || '状态未确认',
        text: responseRow?.text || text, created: responseRow?.created || '',
        verified: false, reused: false, note: '',
      } : null,
    })
    return null
  }
  const status = posted.status
  const failureMessage = posted.message || '后台未说明原因'
  const uncertain = status === 0 || status === 408 || status === 429 || status >= 500
  if (uncertain) {
    updateOpinionState(key, { message: '提交结果尚未确认，正在按请求编号回读…' })
    const readback = await readBackSubmittedOpinion(target, text, clientId, null)
    if (readback.outcome === 'verified' && readback.row) {
      const unverified = /可能已保存|回读核对未确认|OPINION_UNVERIFIED/i.test(failureMessage)
      applyOpinionSuccess(target, readback.row, {
        verified: true, reused: true,
        message: unverified
          ? '后台未确认保存结果，已按请求编号回读确认保存成功，未重复提交。'
          : '提交时连接中断，已按请求编号回读确认保存成功，未重复提交。',
      })
      return readback.row
    }
    if (readback.outcome === 'mismatch') {
      if (readback.row) mergeOpinionRows([readback.row])
      updateOpinionState(key, {
        submitting: false, message: '',
        error: '提交时连接中断；按请求编号读回的意见与本次提交不一致：' + readback.detail +
          '。原文已保留，请刷新核对后再决定是否重试。',
      })
      return null
    }
    const readbackNote = readback.outcome === 'error' ? '；按请求编号回读也失败：' + readback.error : ''
    const saveFailed = Boolean(posted.code === 'OPINION_SAVE_FAILED'
      || /保存失败|未保存|未写入|已回滚|OPINION_SAVE_FAILED/i.test(failureMessage))
    if (saveFailed) {
      updateOpinionState(key, {
        submitting: false, error: (failureMessage.startsWith('意见保存失败') ? failureMessage : '意见保存失败：' + failureMessage) +
          readbackNote + '；原文已保留，请重试（会复用同一请求编号，不会重复保存）。', message: '',
      })
    } else {
      updateOpinionState(key, {
        submitting: false, error: '',
        message: '提交结果尚未确认：' + failureMessage + readbackNote +
          '；原文已保留，请稍后点击“提交意见”重试或刷新核对（会复用同一请求编号，不会重复保存）。',
      })
    }
    return null
  }
  if (status === 409 && /已用于另一条意见|IDEMPOTENCY_CONFLICT|请求编号.*已用于/i.test(failureMessage)) {
    /* 请求编号已绑定到另一条意见：不是目标变了，不引导用户改位置重提；先核对已有意见，再决定是否换编号。 */
    const oldText = opinionLocationText(target) +
      (target.base_revision !== undefined && target.base_revision !== null && target.base_revision !== ''
        ? '（修订 ' + target.base_revision + '）' : '')
    updateOpinionState(key, {
      submitting: false, message: '', lastAttempt: undefined,
      error: '意见未提交：' + failureMessage + '；提交时位置：' + oldText +
        '；原文已保留。请先按已有意见编号核对，确认不是重复后再提交（重试会使用新的请求编号，不会覆盖原意见）。',
    })
    return null
  }
  if (status === 409) {
    await handleOpinionConflict(target, posted)
    return null
  }
  if (status === 404) await refreshTargetAfterConflict(target)
  updateOpinionState(key, {
    submitting: false, error: '意见未提交：' + failureMessage + '；原文已保留，请核对后重试。',
    message: '', lastAttempt: undefined,
  })
  return null
}
async function submitRequestFeedback() {
  await submitOpinion(requestOpinionTarget.value)
}
function startTrackPan(event: PointerEvent) {
  if (event.button !== 0) return
  const target = event.target as HTMLElement
  if (target.closest('button, input, label, a, textarea, select')) return
  const viewport = timelineViewport.value
  if (!viewport) return
  trackPan = { startX: event.clientX, startScroll: viewport.scrollLeft }
  ;(event.currentTarget as HTMLElement)?.setPointerCapture?.(event.pointerId)
}
function moveTrackPan(event: PointerEvent) {
  if (!trackPan) return
  const viewport = timelineViewport.value
  if (!viewport) return
  viewport.scrollLeft = trackPan.startScroll - (event.clientX - trackPan.startX)
}
function endTrackPan() { trackPan = null }

/* ---------- 素材库三维模型预览（v1.6.2 §3.4） ---------- */
function isModelAsset(row: Row) {
  const type = String(field(row, 'type') || '')
  return /模型/.test(type) || Boolean(field(row, 'model') || field(row, 'model_files') ||
    field(row, 'is_model') || field(row, 'model_preview'))
}
function openModelPreview(row: Row) {
  modelPreviewAsset.value = row
}
function chooseModelUploadFile(event: Event) {
  modelUploadFile.value = (event.target as HTMLInputElement).files?.[0] || null
}
function chooseModelRelatedFiles(event: Event) {
  modelUploadRelated.value = Array.from((event.target as HTMLInputElement).files || [])
}
async function uploadModelAsset() {
  if (!project.value || modelUploadBusy.value) return
  if (!modelUploadFile.value) { modelUploadError.value = '请先选择要上传的模型文件。'; return }
  if (!/\.(glb|gltf|obj|stl|fbx)$/i.test(modelUploadFile.value.name)) {
    modelUploadError.value = '支持 glb、gltf、obj、stl、fbx 等三维模型文件，请重新选择。'
    return
  }
  const form = new FormData()
  form.append('file', modelUploadFile.value)
  for (const related of modelUploadRelated.value) form.append('related_files', related)
  modelUploadBusy.value = true
  modelUploadError.value = ''
  try {
    const result = await call('/projects/' + project.value.id + '/model-assets', 'POST', form)
    if (!result) { modelUploadError.value = error.value || '上传失败，原因未说明。'; error.value = ''; return }
    notice.value = '三维模型已上传并保存关联资源，可在素材卡片上打开预览。'
    modelUploadOpen.value = false
    modelUploadFile.value = null
    modelUploadRelated.value = []
    await loadProjectExtras()
  } finally { modelUploadBusy.value = false }
}

function keyframeUrl(frame: SegmentKeyframe) {
  return '/api/drama/segments/' + frame.segment_id + '/keyframes/' + frame.id + '/file'
}
function timelineReferenceUrl(frame: SegmentKeyframe, image: FrameReference) {
  return keyframeUrl(frame) + '?reference_id=' + encodeURIComponent(image.asset_id)
}
async function inspectTimelineFrame(frame: SegmentKeyframe, image?: FrameReference) {
  const row = segments.value.find(item => item.id === frame.segment_id)
  if (!row) return
  if (segment.value?.id !== row.id) await selectSegment(row)
  staleKeyframe.value = null
  timelineFrameId.value = image ? '' : frame.id
  referenceScope.value = 'shot'
  timelineReference.value = image ? { frame, image } : null
  if (image) {
    const target = referenceOpinionTarget.value
    if (target) {
      noteOpinionSwitch(target)
      void loadOpinionsForTarget(target)
    }
  }
  void loadRepairOpinions()
}
async function inspectTimelineSegment(row: Row) {
  await selectSegment(row)
  const prompt = selectedPrompt.value || prompts.value[0]
  if (prompt) await editPrompt(prompt)
}
function dismissStaleKeyframe() {
  const id = staleKeyframe.value?.id || ''
  staleKeyframe.value = null
  if (id && timelineFrameId.value === id) timelineFrameId.value = ''
}
async function reviewTimelineReference() {
  await submitOpinion(referenceOpinionTarget.value)
}
async function reviewKeyframe(frame: SegmentKeyframe, status: string) {
  if (status === 'changes_requested') {
    await submitOpinion(keyframeOpinionTargetFor(frame))
    return
  }
  const result = await call('/segments/' + frame.segment_id + '/keyframes/review', 'POST', {
    keyframe_id: frame.id, status, note: '',
  })
  if (!result) return
  keyframes.value = keyframes.value.map(item => item.id === frame.id ? { ...item, ...result } : item)
  if (status === 'confirmed' && segment.value?.id === frame.segment_id) {
    prompts.value = await call('/segments/' + frame.segment_id + '/prompts') || []
  }
}
async function selectSegment(row: Row) {
  timelineFrameId.value = ''
  timelineReference.value = null
  staleKeyframe.value = null
  keyframeRequestChoice.value = {}
  planDetail.value = null
  shotDetail.value = null
  segment.value = row
  prompts.value = await call('/segments/' + row.id + '/prompts') || []
  episodePrompts.value = { ...episodePrompts.value, [row.id]: prompts.value }
  requests.value = await call('/segments/' + row.id + '/asset-requests') || []
  const owner = episodeId.value
  if (owner) {
    const frames = await call('/episodes/' + owner + '/keyframes') || []
    if (owner === episodeId.value) keyframes.value = frames
  }
  pruneVideoSelection()
}

async function refreshAll() {
  if (!project.value) return
  if (episodeId.value) await selectEpisode(episodeId.value)
  await loadProjectExtras()
  await loadProjectRequests()
  await loadQueue()
  await loadReference()
  await loadSources()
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
    scope: docScope.value,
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

async function loadSources() {
  if (!project.value) return
  sources.value = await call('/projects/' + project.value.id + '/source-documents') || []
  sourceProgress.value = await call('/projects/' + project.value.id + '/source-progress') || null
}

function openSourceCreate() {
  sourceDraft.value = { title: '', body: '' }
  sourceFile.value = null
  sourceCreateOpen.value = true
}

function pickSourceFile(event: Event) {
  const input = event.target as HTMLInputElement
  sourceFile.value = input.files?.[0] || null
  if (sourceFile.value && !sourceDraft.value.title) {
    sourceDraft.value.title = sourceFile.value.name.replace(/\.(txt|md)$/i, '')
  }
}

async function createSourceDoc() {
  if (!project.value || !sourceDraft.value.title.trim()) return
  let row: Row | null = null
  if (sourceFile.value) {
    const form = new FormData()
    form.append('file', sourceFile.value)
    const result = await props.api('/drama/projects/' + project.value.id
      + '/source-documents/upload?title=' + encodeURIComponent(sourceDraft.value.title.trim()),
      'POST', form)
    row = result?.data ?? result
  } else {
    row = await call('/projects/' + project.value.id + '/source-documents', 'POST', {
      title: sourceDraft.value.title.trim(), body: sourceDraft.value.body || '',
    })
  }
  if (row) {
    sourceCreateOpen.value = false
    sourceFile.value = null
    await loadSources()
    notice.value = '原文文档已创建'
  }
}

async function openSource(row: Row) {
  const detail = await call('/source-documents/' + row.id) || row
  sourceReader.value = detail
  sourceStart.value = 1
  sourceEnd.value = Math.min(detail.line_count || 200, 200)
  sourceRevision.value = detail.revision || 1
  sourceRead.value = null
  sourceAppend.value = ''
  readSource()
}

async function saveSourceMeta() {
  if (!sourceReader.value) return
  const row = await call('/source-documents/' + sourceReader.value.id, 'PUT', {
    title: sourceReader.value.title, order: sourceReader.value.order || 0,
  })
  if (row) {
    await loadSources()
    notice.value = '原文文档名称与排序已保存'
  }
}

async function readSource() {
  if (!sourceReader.value) return
  const query = `?start=${sourceStart.value}&end=${sourceEnd.value}`
    + (sourceRevision.value ? `&revision=${sourceRevision.value}` : '')
  sourceRead.value = await call('/source-documents/' + sourceReader.value.id + '/range' + query)
}

async function appendSource() {
  if (!sourceReader.value || !sourceAppend.value.trim()) return
  const row = await call('/source-documents/' + sourceReader.value.id + '/text', 'POST', {
    mode: 'append', body: sourceAppend.value, version: sourceReader.value.version,
    revision: sourceReader.value.revision,
  })
  if (row) {
    sourceAppend.value = ''
    sourceReader.value = null
    await loadSources()
    await selectEpisode(episodeId.value)
    notice.value = row.invalidated_refs?.length
      ? `原文已追加；${row.invalidated_refs.length} 个引用区间需重新核对`
      : '原文已追加，旧引用内容未变化'
  }
}

function openSourceRef(row?: Row) {
  sourceRefDraft.value = {
    document_id: row?.document_id || sources.value[0]?.id || '',
    revision: row?.revision || null,
    range: row?.ranges?.map((item: Row) => `${item.start}-${item.end}`).join(', ') || '',
    purpose: row?.purpose || 'main',
    decision: row?.decision || '',
    id: row?.id || '',
  }
  sourceRefOpen.value = true
}

async function saveSourceRef() {
  if (!episodeId.value) return
  const ranges = String(sourceRefDraft.value.range || '').split(/[,，\n]+/)
    .map((item: string) => item.trim()).filter(Boolean)
    .map((item: string) => {
      const [start, end] = item.split('-').map(value => Number(value.trim()))
      return { start, end: end || start }
    })
  if (!ranges.length || ranges.some(item => !item.start || !item.end)) {
    error.value = '范围格式应为“起始行-结束行”，可写多个并用逗号分隔'
    return
  }
  const row = await call('/episodes/' + episodeId.value + '/source-refs', 'POST', {
    id: sourceRefDraft.value.id || undefined,
    document_id: sourceRefDraft.value.document_id,
    revision: sourceRefDraft.value.revision || undefined,
    ranges, purpose: sourceRefDraft.value.purpose,
    decision: sourceRefDraft.value.decision,
  })
  if (row) {
    sourceRefOpen.value = false
    sourceRefs.value = await call('/episodes/' + episodeId.value + '/source-refs') || []
    sourceProgress.value = await call('/projects/' + project.value!.id + '/source-progress') || null
    notice.value = '本集来源已保存'
  }
}

async function removeSourceRef(row: Row) {
  if (!window.confirm('删除这条来源引用？改编进度会随之重算。')) return
  await call('/source-refs/' + row.id, 'DELETE')
  sourceRefs.value = await call('/episodes/' + episodeId.value + '/source-refs') || []
  sourceProgress.value = await call('/projects/' + project.value!.id + '/source-progress') || null
}

async function loadStageReviews() {
  if (!episodeId.value) return
  stageReviews.value = await call('/stage-reviews?episode_id=' + episodeId.value) || []
}

function reviewTargetPayload() {
  if (!reviewTarget.value) return null
  const stage = reviewStage.value
  if (stage === '写提示词') return { prompt_id: reviewTarget.value.id }
  return { document_id: reviewTarget.value.id }
}

async function openReview(stage: string, row: Row | null) {
  reviewStage.value = stage
  reviewLine.value = 'rule'
  reviewTarget.value = row
  reviewPackage.value = null
  reviewError.value = ''
  reviewOpen.value = true
  const preview = await previewReview()
  if (preview?.provider !== 'deepseek_harness') await loadScheduler()
}

async function loadScheduler() {
  try {
    const data = await props.api('/drama/review-scheduler')
    reviewScheduler.value = data?.data ?? data
  } catch {
    reviewScheduler.value = null
  }
}

async function previewReview() {
  if (!project.value || !episodeId.value || !reviewTarget.value) return
  reviewError.value = ''
  const base = { project_id: project.value.id, episode_id: episodeId.value,
    stage: reviewStage.value, line: reviewLine.value, ...(reviewTargetPayload() || {}) }
  try {
    const data = await props.api('/drama/stage-reviews/prepare', 'POST', base)
    reviewPackage.value = data?.data ?? data
    return reviewPackage.value
  } catch (e) {
    reviewError.value = e instanceof Error ? e.message : String(e)
  }
}

async function submitReview() {
  if (!reviewPackage.value || !reviewTarget.value) return
  reviewError.value = ''
  const base = { project_id: project.value!.id, episode_id: episodeId.value,
    stage: reviewStage.value, ...(reviewTargetPayload() || {}) }
  if (reviewPackage.value.provider === 'deepseek_harness') {
    try {
      const reply = await props.api('/drama/stage-reviews/submit', 'POST', base)
      reviewPackage.value = reply?.data ?? reply
      notice.value = reviewPackage.value?.reason || ''
    } catch (e) {
      reviewError.value = e instanceof Error ? e.message : String(e)
    }
    return
  }
  const lines = ['rule', 'suggestion']
  try {
    const results = await Promise.all(lines.map(async line => {
      const data = await props.api('/drama/stage-reviews/submit', 'POST',
        { ...base, line })
      return data?.data ?? data
    }))
    const ruleResult = results[0]
    if (ruleResult && ruleResult.status !== 'skipped') reviewPackage.value = ruleResult
    await loadStageReviews()
    await reloadDocs()
    await loadScheduler()
    const parts = ['规则线：' + reviewStatusText(ruleResult)]
    if (results[1]) parts.push('建议线：' + reviewStatusText(results[1]))
    notice.value = parts.join('；')
  } catch (e) {
    reviewError.value = e instanceof Error ? e.message : String(e)
  }
}

function docReview(stage: string) {
  const map: Record<string, string> = { 写剧本: 'script', 导演设计: 'director_design', 转分镜: 'storyboard' }
  return stageReviews.value.find(row => row.stage === stage && (row.line || 'rule') === 'rule'
    && row.document_id === flowCards.value.find(item => item.type === map[stage])?.doc?.id)
}

function reviewTag(row: Row | null) {
  if (!row) return ''
  if (row.status === 'passed' && row.partial) return '部分通过'
  if (row.status === 'bypass') return bypassLabel(String(row.bypass || ''))
  return ({ passed: '通过', failed: '不通过', reviewing: '审核中', queued: '排队中',
    bypass: '放行', skipped: '未触发', stale: '需重查', error: '异常' } as Record<string, string>)[row.status] || row.status
}

function reviewStatusText(row: Row | null) {
  if (!row) return '未返回'
  if (row.error) return '提交失败：' + (row.error.message || row.error.code || '')
  if (row.status === 'queued') return '排队中'
  if (row.status === 'passed' && row.partial) return '部分通过'
  if (row.status === 'passed') return '通过'
  if (row.status === 'failed') return '不通过'
  if (row.status === 'bypass') return '未执行：' + bypassLabel(String(row.bypass || ''))
  if (row.status === 'skipped') return '未触发：' + (row.reason || '本阶段没有该审核线的最后检查规则')
  return reviewTag(row) || '已提交'
}

function openSound() {
  if (!episodeId.value) { error.value = '请先选择一集'; return }
  soundView.value = true
}

async function loadSoundPlan() {
  if (!episodeId.value) return
  soundPlan.value = await call('/episodes/' + episodeId.value + '/sound-plan') || null
}

async function editDoc(row: Row) {
  editingDoc.value = row
  docDraft.value = field(row, 'draft') || ''
  docView.value = parseDocContent(docDraft.value).kind === 'json' ? 'structured' : 'preview'
  docVersions.value = []
  docScopeEdit.value = docScopeOf(row)
  docScopeEpisodeEdit.value = field(row, 'episode_id') || episodeId.value || ''
  const data = await call('/documents/' + row.id + '/revisions')
  if (Array.isArray(data?.revisions)) docVersions.value = data.revisions
}

async function saveDocScope() {
  const row = editingDoc.value
  if (!row) return
  if (docScopeEdit.value === 'episode' && !docScopeEpisodeEdit.value) {
    error.value = '请选择归属的集'
    return
  }
  const result = await call('/documents/' + row.id, 'PUT', {
    version: row.version, revision: field(row, 'revision'),
    scope: docScopeEdit.value,
    episode_id: docScopeEdit.value === 'episode' ? docScopeEpisodeEdit.value : '',
  })
  if (result) {
    editingDoc.value = result
    docScopeEdit.value = docScopeOf(result)
    docScopeEpisodeEdit.value = field(result, 'episode_id') || ''
    await reloadDocs()
    notice.value = '文档归属已保存'
  }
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

async function saveDocMeta(payload: Row) {
  const row = editingDoc.value
  if (!row) return
  const result = await call('/documents/' + row.id, 'PUT', {
    version: row.version, revision: field(row, 'revision'), ...payload,
  })
  if (result) {
    await reloadDocs()
    notice.value = '文档交接设置已保存'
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

async function reloadSegment() {
  if (!segment.value) return
  if (episodeId.value) segments.value = await call('/episodes/' + episodeId.value + '/segments') || []
  const row = segments.value.find(x => x.id === segment.value?.id)
  if (row) await selectSegment(row)
}

async function deletePromptVideos(row: Row) {
  if (!window.confirm(`删除提示词 ${field(row, 'pid')} 已生成的视频？提示词会保留，可以重新生成。`)) return
  const result = await call('/prompts/' + row.id + '/videos', 'DELETE', {})
  if (result) { await reloadSegment(); notice.value = '已删除该提示词生成的视频' }
}

async function deletePrompt(row: Row) {
  if (!window.confirm(`删除提示词 ${field(row, 'pid')}？删除后该段的生成结果与选中状态会相应更新。`)) return
  const result = await call('/prompts/' + row.id, 'DELETE', { force: true })
  if (result) { await reloadSegment(); notice.value = '提示词已删除' }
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

function openRequestList() {
  requestListOpen.value = true
  loadProjectRequests()
}

function clearRespondPreview() {
  if (respondPreviewUrl.value) URL.revokeObjectURL(respondPreviewUrl.value)
  respondPreviewUrl.value = ''
}

function openRespond(row: Row) {
  clearRespondPreview()
  respondingRequest.value = row
  respondFile.value = null
  respondError.value = ''
  respondGenMode.value = String(field(row, 'gen_mode') || '')
  respondNegativePrompt.value = String(field(row, 'negative_prompt') || '')
  respondSourcePrompt.value = String(field(row, 'source_prompt') || '')
  respondOpen.value = true
}

function chooseRespondFile(event: Event) {
  const input = event.target as HTMLInputElement
  clearRespondPreview()
  respondFile.value = input.files?.[0] || null
  if (respondFile.value && /^(image|audio)\//.test(respondFile.value.type)) {
    respondPreviewUrl.value = URL.createObjectURL(respondFile.value)
  }
}

async function afterRequestResponded(requestId: string) {
  pickerOpen.value = false
  clearRespondPreview()
  respondFile.value = null
  await loadProjectRequests()
  if (project.value) assets.value = await call('/projects/' + project.value.id + '/assets') || []
  if (segment.value) {
    prompts.value = await call('/segments/' + segment.value.id + '/prompts') || []
    requests.value = await call('/segments/' + segment.value.id + '/asset-requests') || []
  }
  const updated = projectRequests.value.find(item => item.id === requestId)
  if (updated) respondingRequest.value = updated
  notice.value = '需求已响应'
}

async function saveRespondFields() {
  const row = respondingRequest.value
  if (!row) return false
  const body: Row = {}
  if (respondGenMode.value !== String(field(row, 'gen_mode') || '')) {
    body.gen_mode = respondGenMode.value
  }
  if (respondNegativePrompt.value !== String(field(row, 'negative_prompt') || '')) {
    body.negative_prompt = respondNegativePrompt.value
  }
  if (respondSourcePrompt.value !== String(field(row, 'source_prompt') || '')) {
    body.source_prompt = respondSourcePrompt.value
  }
  if (!Object.keys(body).length) return true
  if ((row.status || row.data?.status) !== 'pending') {
    error.value = '需求已响应或已生成，不能再改生图字段'
    return false
  }
  body.version = row.version
  const result = await call('/asset-requests/' + row.id, 'PUT', body)
  if (!result) return false
  respondingRequest.value = result
  await loadProjectRequests()
  const updated = projectRequests.value.find(item => item.id === row.id)
  if (updated) respondingRequest.value = updated
  return true
}

async function submitRespondGeneration(rerun = false) {
  const row = respondingRequest.value
  if (!row) return
  respondError.value = ''
  if (!(await saveRespondFields())) {
    respondError.value = error.value || '保存生图字段失败'
    error.value = ''
    return
  }
  const result = await call('/asset-requests/' + row.id + '/generate', 'POST',
    rerun ? { rerun: true } : {})
  if (!result) {
    respondError.value = error.value || '提交生成失败'
    error.value = ''
    return
  }
  respondError.value = ''
  notice.value = '已提交生图，可在生成队列查看进度'
  await loadProjectRequests()
  const updated = projectRequests.value.find(item => item.id === row.id)
  if (updated) respondingRequest.value = updated
}

async function submitAllImageRequests() {
  if (!project.value || imageBatchBusy.value) return
  imageBatchBusy.value = true
  try {
    const result = await call('/asset-requests/generate-batch', 'POST',
      { project_id: project.value.id })
    if (!result) return
    const skipped = (result.skipped || []) as Row[]
    notice.value = `已提交 ${result.accepted || 0} 条` +
      (skipped.length ? `，跳过 ${skipped.length} 条：` +
        skipped.slice(0, 3).map((item: Row) => `${item.image_no || item.request_id} ${item.reason}`).join('；') : '')
    await loadProjectRequests()
  } finally {
    imageBatchBusy.value = false
  }
}

async function confirmGeneratedImage() {
  const row = respondingRequest.value
  if (!row) return
  const result = await call('/asset-requests/' + row.id + '/apply', 'POST',
    { version: row.version })
  if (result) await afterRequestResponded(row.id)
}

async function uploadRespondFile() {
  const row = respondingRequest.value
  if (!row || !respondFile.value) { error.value = '请先选择要上传的文件'; return }
  const form = new FormData()
  form.append('file', respondFile.value)
  const result = await call('/asset-requests/' + row.id + '/upload', 'POST', form)
  if (result) await afterRequestResponded(row.id)
}

async function loadPickerAssets() {
  pickerAssets.value = pickerProjectId.value
    ? (await call('/projects/' + pickerProjectId.value + '/assets') || []) : []
}

function openPicker() {
  pickerOpen.value = true
  pickerSelectedId.value = ''
  pickerProjectId.value = project.value?.id || ''
  pickerType.value = field(respondingRequest.value, 'type') || ''
  pickerCat.value = ''
  pickerOwner.value = ''
  pickerSearch.value = ''
  loadPickerAssets()
}

async function confirmPicker() {
  const row = respondingRequest.value
  if (!row || !pickerSelectedId.value) { error.value = '请先选择一个素材'; return }
  const result = await call('/asset-requests/' + row.id + '/link', 'POST',
    { asset_id: pickerSelectedId.value })
  if (result) await afterRequestResponded(row.id)
}

async function openKnowledge(row: Row) {
  editingKnowledge.value = row
  knowledgeDraft.value = field(row, 'body') || ''
  knowledgeView.value = 'preview'
  knowledgeEdit.value = {
    title: field(row, 'title') || '',
    type: field(row, 'type') || '其他规则',
    skill_id: field(row, 'skill_id') || '',
    parent_skill_id: field(row, 'parent_skill_id') || '',
    skill_status: field(row, 'skill_status') || 'enabled',
    stage_scope: [...(field(row, 'stage_scope') || [])],
    line: field(row, 'type') === 'skill'
      ? (field(row, 'line') || 'both')
      : ((field(row, 'tasks') || []).includes('最后检查')
          ? (field(row, 'line') === 'suggestion' ? 'suggestion' : 'rule')
          : 'both'),
    keywords: [...(field(row, 'keywords') || [])].join('、'),
    group_iteration: field(row, 'group_iteration') || 1,
    tasks: [...(field(row, 'tasks') || [])],
    timing: field(row, 'timing') || '创作前必读',
    review_stages: [...(field(row, 'review_stages') || [])],
    read: field(row, 'read') || 'full',
    scope_mode: field(row, 'migration_pending') ? 'categories'
      : (field(row, 'scope_mode') === 'categories' ? 'categories' : 'general'),
    categories: [...(field(row, 'categories') || [])],
    migration_pending: !!field(row, 'migration_pending'),
    priority: field(row, 'priority') || 2,
  }
  knowledgeVersions.value = []
  resetKnowledgeFiles(field(row, 'files') || [])
  const revisions = await call('/knowledge/' + row.id + '/revisions')
  if (Array.isArray(revisions?.revisions)) knowledgeVersions.value = revisions.revisions
}

async function restoreKnowledge(version: Row) {
  const row = editingKnowledge.value
  if (!row) return
  if (!window.confirm(`恢复 v${version.v}？标题、正文、适用范围和附属文件会一起回退；旧版本没有附件快照时保留当前附件。`)) return
  const result = await call('/knowledge/' + row.id + '/restore', 'POST',
    { version: row.version, v: version.v })
  if (result) {
    knowledge.value = await call('/knowledge?include_disabled=1') || []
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
    knowledge.value = await call('/knowledge?include_disabled=1') || []
    notice.value = '知识条目已删除'
  }
}

async function saveKnowledge() {
  const row = editingKnowledge.value
  if (!row) return
  const editKind = knowledgeEditType.value
  if (editKind === 'review' && !(knowledgeEdit.value.review_stages || []).length) {
    error.value = '最后检查规则至少选择一个适用任务'
    return
  }
  const payload: Row = {
    version: row.version, revision: field(row, 'revision') || 1,
    title: knowledgeEdit.value.title,
    body: knowledgeDraft.value,
    tasks: editKind === 'review' ? ['最后检查'] : [...(knowledgeEdit.value.tasks || [])],
    timing: knowledgeEdit.value.timing,
    review_stages: editKind === 'review' ? [...(knowledgeEdit.value.review_stages || [])] : [],
    read: knowledgeEdit.value.read,
    scope_mode: knowledgeEdit.value.scope_mode === 'categories' ? 'categories' : 'general',
    categories: knowledgeEdit.value.scope_mode === 'categories'
      ? [...(knowledgeEdit.value.categories || [])] : [],
    priority: Number(knowledgeEdit.value.priority || 2),
    type: editKind === 'skill' ? 'skill' : '其他规则',
    skill_id: editKind === 'skill' ? (knowledgeEdit.value.skill_id || '') : '',
    line: editKind === 'skill'
      ? (knowledgeEdit.value.line || 'both')
      : (editKind === 'review'
          ? (knowledgeEdit.value.line === 'suggestion' ? 'suggestion' : 'rule')
          : 'both'),
    save: true,
  }
  if (editKind === 'skill') {
    payload.timing = '按需参考'
    payload.read = 'summary'
    payload.skill_status = knowledgeEdit.value.skill_status || 'enabled'
    payload.stage_scope = [...(knowledgeEdit.value.stage_scope || [])]
    payload.keywords = String(knowledgeEdit.value.keywords || '')
      .split(/[、,，\s]+/).map(item => item.trim()).filter(Boolean)
    payload.files = knowledgeFiles.value
  }
  const result = await call('/knowledge/' + row.id, 'PUT', payload)
  if (result) {
    knowledge.value = await call('/knowledge?include_disabled=1') || []
    editingKnowledge.value = null
    notice.value = '知识条目已保存并生成历史版本'
  }
}

function resetKnowledgeFiles(files: Row[] = []) {
  knowledgeFiles.value = (files || []).map((item: Row) => ({
    name: String(item.name || ''),
    content: String(item.content || ''),
  }))
  knowledgeFileOpen.value = -1
  knowledgeFileReadonly.value = true
  knowledgeFileAdding.value = false
  knowledgeFileName.value = ''
  knowledgeFileContent.value = ''
  knowledgeFileError.value = ''
}

function openKnowledgeFile(index: number, readonly: boolean) {
  knowledgeFileOpen.value = index
  knowledgeFileReadonly.value = readonly
  knowledgeFileAdding.value = false
  knowledgeFileError.value = ''
}

function removeKnowledgeFile(index: number) {
  const file = knowledgeFiles.value[index]
  if (!file) return
  if (!window.confirm(`删除附属文件“${file.name}”？保存后生效。`)) return
  knowledgeFiles.value.splice(index, 1)
  if (knowledgeFileOpen.value === index) knowledgeFileOpen.value = -1
  else if (knowledgeFileOpen.value > index) knowledgeFileOpen.value -= 1
}

function startAddKnowledgeFile() {
  knowledgeFileAdding.value = true
  knowledgeFileOpen.value = -1
  knowledgeFileName.value = 'references/'
  knowledgeFileContent.value = ''
  knowledgeFileError.value = ''
}

function cancelAddKnowledgeFile() {
  knowledgeFileAdding.value = false
  knowledgeFileName.value = ''
  knowledgeFileContent.value = ''
  knowledgeFileError.value = ''
}

async function pickKnowledgeFile(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files && input.files[0]
  input.value = ''
  if (!file) return
  if (!/\.(md|txt)$/i.test(file.name)) {
    knowledgeFileError.value = '只支持 .md 或 .txt 文件'
    return
  }
  const text = await file.text()
  const name = knowledgeFileName.value.trim()
  if (!name || name === 'references/') knowledgeFileName.value = 'references/' + file.name
  knowledgeFileContent.value = text
  knowledgeFileError.value = ''
}

function addKnowledgeFile() {
  const name = knowledgeFileName.value.trim().replace(/\\/g, '/')
  const content = knowledgeFileContent.value
  if (!name) { knowledgeFileError.value = '请填写附件路径'; return }
  if (name === 'SKILL.md') { knowledgeFileError.value = '主文档放在正文，不能作为附件'; return }
  if (!/\.(md|txt)$/i.test(name)) { knowledgeFileError.value = '附件只支持 .md 或 .txt'; return }
  if (name.includes(':') || name.startsWith('/')
      || name.split('/').some(part => !part || part === '.' || part === '..')) {
    knowledgeFileError.value = '附件路径必须是相对路径，例如 references/xxx.md'
    return
  }
  if (knowledgeFiles.value.some(item => item.name === name)) {
    knowledgeFileError.value = '附件路径已存在'
    return
  }
  if (!content.trim()) { knowledgeFileError.value = '附件内容不能为空'; return }
  if (content.length > 50000) { knowledgeFileError.value = '附件不能超过5万字'; return }
  if (new TextEncoder().encode(content).length > 200 * 1024) {
    knowledgeFileError.value = '附件不能超过200KB'
    return
  }
  knowledgeFiles.value.push({ name, content })
  knowledgeFileOpen.value = knowledgeFiles.value.length - 1
  knowledgeFileReadonly.value = true
  knowledgeFileAdding.value = false
  knowledgeFileName.value = ''
  knowledgeFileContent.value = ''
  knowledgeFileError.value = ''
}

function openRuleCreate() {
  resetKnowledgeFiles()
  knowledgeReviewStages.value = ['写提示词']
  knowledgeScopeMode.value = 'general'
  knowledgeCategories.value = []
  ruleCreateOpen.value = true
}

function closeRuleCreate() {
  ruleCreateOpen.value = false
  resetKnowledgeFiles()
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
  assetEditNo.value = field(row, 'image_no') || ''
  assetEditDepends.value = dependsText(row)
  assetEditMainRef.value = field(row, 'main_image') || ''
}

async function saveAsset() {
  const row = editingAsset.value
  if (!row) return
  if (assetEditNo.value.trim().length > 20) { error.value = '素材编号不能超过 20 个字符'; return }
  if (!editingAssetIsAudio.value && assetEditMainRef.value.trim()
      && assetEditNo.value.trim() === assetEditMainRef.value.trim()) {
    error.value = '主参考不能是本素材编号'; return
  }
  const result = await call('/assets/' + row.id, 'PUT', {
    version: row.version, desc: assetDraft.value,
    image_no: assetEditNo.value.trim(),
    depends_on: editingAssetIsAudio.value ? [] : parseDepends(assetEditDepends.value),
    main_image: editingAssetIsAudio.value ? '' : assetEditMainRef.value.trim(),
  })
  if (result) {
    editingAsset.value = null
    assets.value = await call('/projects/' + project.value?.id + '/assets') || []
    notice.value = '素材说明已保存'
  }
}

async function replaceAssetFile(event: Event) {
  const row = editingAsset.value
  const input = event.target as HTMLInputElement
  const file = input.files?.[0] || null
  input.value = ''
  if (!row || !file) return
  if (!window.confirm(`用“${file.name}”替换素材“${row.name}”的文件？素材编号和引用关系保持不变。`)) return
  const form = new FormData()
  form.append('file', file)
  const result = await call('/assets/' + row.id + '/file', 'POST', form)
  if (!result) return
  editingAsset.value = { ...row, ...result, has_file: true }
  assetFileVersion.value += 1
  assets.value = await call('/projects/' + project.value?.id + '/assets') || []
  notice.value = '素材文件已替换'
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
    image_style: projectDraft.value.image_style || 'realistic',
    style: projectDraft.value.style,
    default_roles: [...(projectDraft.value.default_roles || [])],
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
  const deps = assetType.value === '声音' ? [] : parseDepends(assetDepends.value)
  if (assetImageNo.value.trim().length > 20) { error.value = '素材编号不能超过 20 个字符'; return }
  if (assetType.value !== '声音' && assetMainRef.value.trim()
      && assetImageNo.value.trim() === assetMainRef.value.trim()) {
    error.value = '主参考不能是本素材编号'; return
  }
  const owner = assetType.value === '场景' ? '' : assetOwner.value.trim()
  const row = await call('/projects/' + project.value.id + '/assets', 'POST', {
    type: assetType.value, name: assetName.value.trim(), desc: assetDesc.value,
    owner, cat1: category, use: assetUse.value,
    image_no: assetImageNo.value.trim(),
    depends_on: deps,
    main_image: assetType.value === '声音' ? '' : assetMainRef.value.trim(),
  })
  if (row) {
    assetName.value = ''; assetDesc.value = ''; assetOwner.value = ''
    assetCat1.value = ''; assetUse.value = ''; assetImageNo.value = ''; assetDepends.value = ''
    assetMainRef.value = ''
    assetCreateOpen.value = false
    assets.value = await call('/projects/' + project.value.id + '/assets') || []
    notice.value = '素材已创建'
  }
}

async function createKnowledgeFull() {
  if (!knowledgeTitle.value.trim()) return
  const isSkill = knowledgeType.value === 'skill'
  const isReview = knowledgeType.value === 'review'
  if (isReview && !knowledgeReviewStages.value.length) {
    error.value = '最后检查规则至少选择一个适用任务'
    return
  }
  if (knowledgeScopeMode.value === 'categories' && !knowledgeCategories.value.length) {
    error.value = '指定题材分类时至少选择一个分类'
    return
  }
  const payload: Row = {
    kind: knowledgeKind.value, title: knowledgeTitle.value.trim(), body: knowledgeBody.value,
    tasks: isReview ? ['最后检查'] : [...knowledgeTaskSelection.value],
    timing: knowledgeTiming.value,
    read: knowledgeRead.value,
    scope_mode: knowledgeScopeMode.value,
    categories: knowledgeScopeMode.value === 'categories' ? [...knowledgeCategories.value] : [],
    priority: knowledgePriority.value,
    review_stages: isReview ? [...knowledgeReviewStages.value] : [],
  }
  if (knowledgeKind.value === 'rule') {
    payload.type = isSkill ? 'skill' : '其他规则'
    if (isSkill) {
      payload.line = knowledgeLine.value
      payload.timing = '按需参考'
      payload.read = 'summary'
      if (knowledgeSkillId.value.trim()) payload.skill_id = knowledgeSkillId.value.trim()
      if (knowledgeParentSkillId.value) payload.parent_skill_id = knowledgeParentSkillId.value
      payload.skill_status = knowledgeSkillStatus.value
      payload.stage_scope = [...knowledgeStageScope.value]
      payload.keywords = String(knowledgeKeywords.value || '')
        .split(/[、,，\s]+/).map(item => item.trim()).filter(Boolean)
      payload.files = knowledgeFiles.value
    } else if (isReview) {
      payload.line = knowledgeLine.value === 'suggestion' ? 'suggestion' : 'rule'
    } else {
      // 创作规则两线共用；审核线只对最后检查规则开放。
      payload.line = 'both'
    }
  }
  const row = await call('/knowledge', 'POST', payload)
  if (row) {
    knowledgeTitle.value = ''; knowledgeBody.value = ''; ruleCreateOpen.value = false
    knowledgeType.value = 'main'; knowledgeSkillId.value = ''
    knowledgeParentSkillId.value = ''; knowledgeSkillStatus.value = 'enabled'
    knowledgeStageScope.value = []; knowledgeLine.value = 'both'; knowledgeKeywords.value = ''
    knowledgeReviewStages.value = []
    resetKnowledgeFiles()
    knowledge.value = await call('/knowledge?include_disabled=1') || []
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
  const bound = await call('/knowledge?include_disabled=1&project_id=' + project.value.id) || []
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
  if (result) {
    notice.value = '已提交单条重试'
    await loadReference()
    const retry = result.retry
    if (retry) watchReferenceTask(retry.id, Number(retry.version || 0))
  }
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
  if (Array.isArray(episodes) && !refDetail.value && refModeTab.value === 'raw' && episodes.length) {
    openRefEpisode(episodes[0])
  }
  const running = ((tasks || []) as Row[]).find(item =>
    (item.status === 'queued' || item.status === 'running') && item.id !== refWatchingTaskId.value)
  if (running) watchReferenceTask(running.id, Number(running.version || 0))
}

function updateTaskRow(detail: Row) {
  const index = refTasks.value.findIndex(item => item.id === detail.id)
  if (index >= 0) refTasks.value.splice(index, 1, { ...refTasks.value[index], ...detail })
  else refTasks.value.unshift(detail)
}

function taskResultText(task: Row) {
  const items = task.items || []
  const ok = items.filter((item: Row) => item.status === 'completed').length
  const skipped = items.filter((item: Row) => item.status === 'skipped').length
  const failed = items.length - ok - skipped
  const parts = [`成功 ${ok} 条`]
  if (skipped) parts.push(`跳过 ${skipped} 条（已抓过）`)
  if (failed) parts.push(`失败 ${failed} 条`)
  return parts.join('，')
}

async function watchReferenceTask(taskId: string, version = 0) {
  const token = ++refWatchToken.value
  refWatchingTaskId.value = taskId
  let current = version
  for (let round = 0; round < 150; round += 1) {
    let detail: Row | null = null
    try {
      const result = await props.api(`/drama/reference/tasks/${taskId}/wait?version=${current}`, 'GET')
      detail = (result && typeof result === 'object' && 'data' in result ? result.data : result) as Row
    } catch {
      if (refWatchingTaskId.value === taskId) refWatchingTaskId.value = ''
      return
    }
    if (token !== refWatchToken.value) return
    if (!detail) {
      if (refWatchingTaskId.value === taskId) refWatchingTaskId.value = ''
      return
    }
    current = Number(detail.version || 0)
    updateTaskRow(detail)
    if (['completed', 'failed', 'rate_limited', 'cancelled'].includes(detail.status)) {
      if (refWatchingTaskId.value === taskId) refWatchingTaskId.value = ''
      await loadReference()
      const done = (detail.items || []).filter((item: Row) =>
        item.status === 'completed' && item.document_id)
      if (done.length) {
        refNewIds.value = [...new Set([...refNewIds.value, ...done.map((item: Row) => item.document_id)])]
      }
      notice.value = detail.error || `${humanRefMode(detail.mode)}抓取完成：${taskResultText(detail)}`
      return
    }
  }
}

async function startReference() {
  if (!refTarget.value.trim()) return
  const task = await call('/reference/tasks', 'POST', {
    mode: refMode.value, target: refTarget.value.trim(), cookie: refCookie.value,
    count: Number(refCount.value), start: Number(refStart.value), list_only: refListOnly.value,
  })
  if (task) {
    updateTaskRow(task)
    notice.value = '任务已提交，正在抓取…'
    await loadReference()
    watchReferenceTask(task.id, Number(task.version || 0))
  }
}

function toggleTaskBvid(taskId: string, bvid: string) {
  const list = refTaskChecked.value[taskId] || []
  const index = list.indexOf(bvid)
  if (index >= 0) list.splice(index, 1)
  else list.push(bvid)
  refTaskChecked.value = { ...refTaskChecked.value, [taskId]: [...list] }
}

async function fetchTaskSelected(task: Row) {
  const bvids = refTaskChecked.value[task.id] || []
  if (!bvids.length) return
  const result = await call(`/reference/tasks/${task.id}/fetch-selected`, 'POST',
    { cookie: refCookie.value, bvids })
  if (result) {
    delete refTaskChecked.value[task.id]
    notice.value = `已提交 ${result.tasks.length} 条抓取任务`
    await loadReference()
    const created = result.tasks[result.tasks.length - 1]
    if (created) watchReferenceTask(created.id, Number(created.version || 0))
  }
}

async function openRefItemById(id: string) {
  const detail = await call('/reference/episodes/' + id)
  if (!detail) return
  refModeTab.value = 'raw'
  refPanelOpen.value = false
  refDetail.value = detail
  summaryTitle.value = detail.title || ''
  summaryType.value = detail.type || '内容'
  summaryBody.value = field(detail, 'body') || ''
  refDraft.value = field(detail, 'body') || ''
  refSummaryView.value = 'preview'
  refSummaryRefs.value = [...(field(detail, 'source_refs') || [])]
  refHits.value = []
  refSearch.value = ''
  refSelectedIndex.value = -1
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
/* 回到页面时按需刷新图片汇总与需求依赖，不新增定时轮询；只在确实停留在分镜台时读取。 */
function inStoryboardView() {
  return module.value === 'projects' && projectView.value === 'storyboard' && Boolean(episodeId.value)
}
function refreshStoryboardImagesOnFocus() {
  if (!inStoryboardView()) return
  /* 依赖、占位、返修意见和关键帧状态可能已在别处变化：事件触发时重读正式需求（含依赖）、按集汇总与意见。 */
  void loadImageRequests()
  void loadImageSummary()
  void loadRepairOpinions()
  void refreshEpisodeKeyframes().then(refreshed => {
    if (refreshed) refreshTimelineReferenceFromKeyframes()
  })
}
function refreshStoryboardImagesOnVisible() {
  if (typeof document === 'undefined' || document.visibilityState !== 'visible') return
  refreshStoryboardImagesOnFocus()
}
onMounted(() => {
  if (typeof window !== 'undefined') window.addEventListener('focus', refreshStoryboardImagesOnFocus)
  if (typeof document !== 'undefined') document.addEventListener('visibilitychange', refreshStoryboardImagesOnVisible)
})
onUnmounted(() => {
  if (typeof window !== 'undefined') window.removeEventListener('focus', refreshStoryboardImagesOnFocus)
  if (typeof document !== 'undefined') document.removeEventListener('visibilitychange', refreshStoryboardImagesOnVisible)
})
watch(() => props.view, (next) => { void applyView(next) })
watch(respondOpen, (open) => { if (!open) clearRespondPreview() })
watch(knowledgeType, (value) => {
  knowledgeLine.value = value === 'review' ? 'rule' : 'both'
})
watch(reviewStage, (value) => {
  if (value === '写提示词') reviewLine.value = 'rule'
})
watch(ruleTypeFilter, () => {
  if (ruleTypeFilter.value !== 'review') ruleLineFilter.value = ''
})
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

    <template v-if="module==='projects' && soundView">
      <SoundDesign :api="props.api" :episode-id="episodeId" :episode="currentEpisode"
                   @back="soundView=false" @notice="notice=$event" />
    </template>

    <template v-else-if="module==='projects' && projectView==='list'">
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
        <div class="drama-actions"><button v-if="pendingProjectRequests.length" @click="openRequestList">响应需求 {{ pendingProjectRequests.length }}</button><button @click="jumpKnowledge()">项目资源</button><button @click="docCreateOpen=true">新建文档</button><button @click="projectSettingsOpen=true">项目设置</button><button class="primary" @click="openStoryboard">进入分镜</button></div>
      </div>
      <section class="drama-panel sourcebar">
        <div class="drama-cardhead">
          <div>
            <h2>小说原文</h2>
            <span class="muted">
              {{ sources.length }} 份文档 · 已改编 {{ sourceProgress?.covered_lines || 0 }} / {{ sourceProgress?.total_lines || 0 }} 行
              · {{ sourceProgress?.percent || 0 }}%
              <template v-if="nextSourceGap"> · 继续位置：第{{ nextSourceGap.episode.no }}集 第{{ nextSourceGap.gap.start }}行</template>
            </span>
          </div>
          <div class="drama-actions">
            <button @click="openSourceCreate">导入原文</button>
            <button v-if="currentEpisode" class="quiet" @click="openSourceRef()">登记本集来源</button>
          </div>
        </div>
        <div class="source-chiprow">
          <button v-for="doc in sources" :key="doc.id" class="source-chip" @click="openSource(doc)">
            <strong>{{ doc.title }}</strong>
            <small>{{ doc.line_count }} 行 · v{{ doc.revision }}</small>
          </button>
          <span v-if="!sources.length" class="muted">还没有原文；也可以直接写原创剧本。</span>
        </div>
        <div v-if="sourceRefs.length" class="source-refs">
          <div v-for="ref in sourceRefs" :key="ref.id" class="source-ref" :class="{ stale: ref.stale }">
            <span>
              <b>{{ ref.document_title }}</b>
              <small>v{{ ref.revision }} · {{ ref.purpose === 'main' ? '主要改编' : '上下文回查' }} ·
                {{ (ref.ranges || []).map((item: Row) => item.start + '-' + item.end).join('、') }}</small>
              <em v-if="ref.stale">{{ ref.stale_reason }}</em>
            </span>
            <span class="drama-actions">
              <button class="quiet" @click="openSourceRef(ref)">编辑</button>
              <button class="quiet" @click="removeSourceRef(ref)">删除</button>
            </span>
          </div>
        </div>
      </section>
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
            <div class="readbox"><b>制作顺序</b><br>剧本定稿 → 分镜 → 提示词 → 一采 → 选集 → 二采 → 时间线 → 剧情剪辑。</div>
            <div class="readbox"><b>本项目角色</b><br>{{ roles.length ? roles.map(item => item.name).join(' · ') : '还没有角色' }}</div>
          </div>
          <section class="sound-entry" style="margin-top:14px">
            <div>
              <b>本集声音设计</b>
              <span class="muted">
                {{ (soundPlan?.clips || []).length }} 条声音需求 ·
                {{ ({ not_started: '未开始', intent_draft: '意图草稿', needs_timing: '待时间编排',
                  arranged: '已编排', needs_check: '待核对' } as Row)[soundPlan?.status] || '未开始' }}
                · 未接声音接口
              </span>
            </div>
            <button class="primary" :disabled="!currentEpisode" @click="openSound">进入声音设计</button>
          </section>
          <div class="drama-grid flowdocs" style="margin-top:14px">
            <div v-for="card in flowCards" :key="card.type" class="readbox flowdoc">
              <div class="drama-cardhead" style="margin-bottom:6px">
                <b>{{ card.label }}</b>
                <span v-if="card.doc" class="drama-tag"
                      :class="{ good: (card.doc.stage_review?.status || '') === 'passed' }">
                  {{ reviewTag(docReview(card.type === 'script' ? '写剧本' : card.type === 'director_design' ? '导演设计' : '转分镜') || null) || '未检查' }}
                </span>
              </div>
              <template v-if="card.doc">
                <div class="md-preview compact flush" v-html="docPreviewHtml(field(card.doc, 'draft') || '还没有正文', 200)"></div>
                <div class="drama-actions" style="margin-top:8px">
                  <button class="quiet" @click="editDoc(card.doc)">编辑</button>
                  <button class="quiet" @click="editDoc(card.doc)">历史</button>
                  <button class="quiet" @click="openReview(card.type === 'script' ? '写剧本' : card.type === 'director_design' ? '导演设计' : '转分镜', card.doc)">审核资料</button>
                </div>
              </template>
              <template v-else>
                <p class="muted">还没有{{ card.label }}。</p>
                <button class="quiet" @click="docScope='episode'; docType=card.type; docTitle=card.label; docCreateOpen=true">新建{{ card.label }}</button>
              </template>
            </div>
          </div>
        </section>
      </div>
      <ProjectKnowledge ref="projectKnowledgeView" :key="project.id" :project-id="project.id" :call="call" :error="error"
          :roles="roles" :projects="projects" :episodes="episodes" :assets="assets" :documents="allProjectDocs" :sources="sources"
          @role="openRole" @document="editDoc" @asset="openKnowledgeAsset" @jump="jumpKnowledge" @changed="loadProjectExtras">
        <template #documents="{showGraph}">
          <div class="drama-cardhead">
            <b>项目文档</b>
            <div class="drama-actions">
              <div class="drama-chips" style="margin:0">
                <button class="chip" :class="{ active: docCenterView === 'all' }"
                        @click="docCenterView = 'all'">全部项目</button>
                <button class="chip" :class="{ active: docCenterView === 'episode' }"
                        @click="docCenterView = 'episode'">某一集</button>
              </div>
              <select v-if="docCenterView === 'episode'" :value="docCenterEpisode"
                      @change="changeDocCenterEpisode(($event.target as HTMLSelectElement).value)">
                <option value="">选择集</option>
                <option v-for="item in episodes" :key="item.id" :value="item.id">
                  第{{ String(item.no || 0).padStart(2, '0') }}集 · {{ item.title }}
                </option>
              </select>
              <input v-model="projectDocSearch" placeholder="搜索标题或正文" style="width:200px">
              <button @click="openDocCreate">新建文档</button>
            </div>
          </div>
          <div class="drama-chips" style="margin:10px 0">
            <button v-for="tag in docCenterTags" :key="tag.value" class="chip"
                    :class="{ active: projectDocType === tag.value }"
                    @click="projectDocType = tag.value">{{ tag.label }}</button>
          </div>
          <template v-if="docCenterView === 'all'">
            <div v-for="group in docCenterGroups" :key="group.key" style="margin-bottom:14px">
              <div class="drama-inline" style="margin:6px 0 8px">
                <b>{{ group.label }}</b><span class="muted">{{ group.docs.length }} 份</span>
              </div>
              <div class="drama-cards">
                <article v-for="d in group.docs" :key="d.id" class="drama-card" :class="{ disabled: field(d, 'enabled') === false }" @click="editDoc(d)">
                  <div class="drama-cardhead">
                    <div>
                      <h3>{{ d.title }}</h3>
                      <span class="muted">{{ typeLabel(field(d, 'type')) }} · {{ (d.versions || []).length }} 个历史版本<template v-if="formatRefTime(d.updated)"> · {{ formatRefTime(d.updated) }}</template></span>
                    </div>
                    <span class="drama-tag" :class="{ good: docScopeOf(d) === 'project' }">{{ docScopeLabel(d) }}</span>
                  </div>
                  <div class="md-preview compact flush" v-html="docPreviewHtml(field(d, 'draft') || '还没有正文', 90)"></div>
                  <div class="drama-actions" style="margin-top:10px">
                    <span class="drama-tag" :class="{ good: field(d, 'enabled') !== false }">{{ field(d, 'enabled') === false ? '已停用' : '启用' }}</span>
                    <button v-if="!STAGE_DOC_TYPES.includes(field(d, 'type'))" class="quiet"
                            @click.stop="toggleDoc(d)">{{ field(d, 'enabled') === false ? '启用' : '停用' }}</button>
                    <button class="quiet" @click.stop="showGraph(d.id)">关系图</button>
                    <button class="quiet" @click.stop="editDoc(d)">编辑</button>
                  </div>
                </article>
              </div>
            </div>
            <div v-if="!docCenterGroups.length" class="drama-empty">没有匹配的文档。</div>
          </template>
          <template v-else>
            <div class="drama-inline" style="margin:6px 0 8px">
              <b>{{ docCenterEpisode ? '本集文档' : '还没有选择集' }}</b>
              <span class="muted">{{ episodeDocFiltered.length }} 份</span>
            </div>
            <div class="drama-cards">
              <article v-for="d in episodeDocFiltered" :key="d.id" class="drama-card" :class="{ disabled: field(d, 'enabled') === false }" @click="editDoc(d)">
                <div class="drama-cardhead">
                  <div>
                    <h3>{{ d.title }}</h3>
                    <span class="muted">{{ typeLabel(field(d, 'type')) }} · {{ (d.versions || []).length }} 个历史版本<template v-if="formatRefTime(d.updated)"> · {{ formatRefTime(d.updated) }}</template></span>
                  </div>
                  <span class="drama-tag">{{ docScopeLabel(d) }}</span>
                </div>
                <div class="md-preview compact flush" v-html="docPreviewHtml(field(d, 'draft') || '还没有正文', 90)"></div>
                <div class="drama-actions" style="margin-top:10px">
                  <span class="drama-tag" :class="{ good: field(d, 'enabled') !== false }">{{ field(d, 'enabled') === false ? '已停用' : '启用' }}</span>
                  <button v-if="!STAGE_DOC_TYPES.includes(field(d, 'type'))" class="quiet"
                          @click.stop="toggleDoc(d)">{{ field(d, 'enabled') === false ? '启用' : '停用' }}</button>
                  <button class="quiet" @click.stop="showGraph(d.id)">关系图</button>
                    <button class="quiet" @click.stop="editDoc(d)">编辑</button>
                </div>
              </article>
            </div>
            <div v-if="!episodeDocFiltered.length" class="drama-empty">
              {{ docCenterEpisode ? '这一集还没有文档。' : '请先选择一集。' }}
            </div>
            <div class="drama-inline" style="margin:16px 0 8px">
              <b>项目全局资料</b><span class="muted">只读展示，所有集通用</span>
            </div>
            <div class="drama-cards">
              <article v-for="d in globalDocReadonly" :key="d.id" class="drama-card" :class="{ disabled: field(d, 'enabled') === false }">
                <div class="drama-cardhead">
                  <div><h3>{{ d.title }}</h3>
                    <span class="muted">{{ typeLabel(field(d, 'type')) }} · {{ (d.versions || []).length }} 个历史版本<template v-if="formatRefTime(d.updated)"> · {{ formatRefTime(d.updated) }}</template></span>
                  </div>
                  <span class="drama-tag good">项目全局</span>
                </div>
                <div class="md-preview compact flush" v-html="docPreviewHtml(field(d, 'draft') || '还没有正文', 90)"></div>
                <div class="drama-actions" style="margin-top:10px">
                  <span class="drama-tag" :class="{ good: field(d, 'enabled') !== false }">{{ field(d, 'enabled') === false ? '已停用' : '启用' }}</span>
                  <button class="quiet" @click.stop="showGraph(d.id)">关系图</button>
                    <button class="quiet" @click.stop="editDoc(d)">编辑</button>
                </div>
              </article>
            </div>
            <div v-if="!globalDocReadonly.length" class="drama-empty">没有项目全局资料。</div>
          </template>
        </template>
      </ProjectKnowledge>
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
        <div><h1>第{{ String(currentEpisode?.no || 0).padStart(2, '0') }}集 · {{ currentEpisode?.title }}</h1><p class="muted">{{ segments.length }} 个分镜段 · 每条提示词只生成一个视频 · 勾选分镜段生成视频，勾选关键帧生成图片</p></div>
        <div class="drama-actions">
          <span class="drama-tag">MiniMax 一采二采</span>
          <button :disabled="busy || !missingImageRows.length || imageSubmitting" @click="submitMissingImages">一键生成缺图</button>
          <button class="primary" :disabled="busy || !selectedImageCount || imageSubmitting" @click="submitSelectedImages">
            提交生成图片（{{ selectedImageCount }} 张）
          </button>
          <button class="primary" :disabled="busy || !selectedVideoPrompts.length" @click="openVideoSubmit">
            提交生成视频（{{ selectedVideoPrompts.length }} 条）
          </button>
          <button :disabled="busy" @click="openBatch('generate')">批量生成</button>
          <button :disabled="busy" @click="openBatch('second')">批量二采</button>
        </div>
      </div>
      <section v-if="timelineSegments.length" class="drama-panel storyboard-timeline" aria-label="分镜台时间轴">
        <div class="drama-cardhead">
          <div class="drama-inline">
            <b>分镜台时间轴</b>
            <span class="muted">已生效 {{ timelineSummary.confirmed }} 镜 · 待生成 {{ timelineSummary.missing + timelineSummary.pending }} 镜 · 有意见 {{ timelineSummary.issues }} 镜</span>
            <template v-if="imageSummaryState === 'loaded' && imageSummary">
              <span class="muted">规划 {{ imageSummaryCounts.planned }} 项 · 已登记 {{ imageSummaryCounts.registered }} 项 · 复用 {{ imageSummaryCounts.reused }} 项 · 待补料 {{ imageSummaryCounts.waiting }} 项 · 可生成 {{ imageSummaryCounts.ready }} 项</span>
              <span class="storyboard-count-note">{{ imageSummaryCountNote }}</span>
            </template>
            <span v-else-if="imageSummaryState === 'unsupported'" class="muted">按集图片汇总接口不支持，规划占位暂不可用；已登记的正式图片需求仍按原方式显示。</span>
            <span v-else-if="imageSummaryState === 'error'" class="storyboard-warning">
              图片汇总加载失败：{{ imageSummaryError || '网络或后台异常，未读到数据' }}
              <button class="quiet" @click="loadImageSummary">重试</button>
            </span>
            <span v-else class="muted">正在读取按集图片汇总…</span>
            <span v-if="imageSummaryState !== 'loaded' && imageRequestsState === 'loaded' && imageRequests" class="muted">图片需求 {{ imageRequestCounts.total }} 张 · 可生成 {{ imageRequestCounts.ready }} 张 · 已生效 {{ imageRequestCounts.effective }} 张</span>
            <span v-else-if="imageRequestsState === 'error'" class="storyboard-warning">
              正式图片需求读取失败：{{ imageRequestsError || '网络或后台异常，未读到数据' }}
              <button class="quiet" @click="loadImageRequests">重试</button>
            </span>
            <span v-else-if="imageRequestsState === 'unsupported'" class="muted">当前后台未提供图片需求校验接口：只显示关键帧与参考图，不显示占位与缺图原因。</span>
            <span v-else-if="imageRequestsState !== 'loaded'" class="muted">正在读取正式图片需求…</span>
          </div>
          <div class="drama-actions">
            <label>缩放 <input type="range" min="6" max="132" step="1" :value="timelineZoom"
              @input="resizeTimeline(Number(($event.target as HTMLInputElement).value))"></label>
            <button class="quiet" @click="fitTimeline">适屏</button>
          </div>
        </div>
        <p v-if="imageRequestsLoading" class="muted">正在读取图片需求与依赖…</p>
        <p v-if="imageCycleText" class="storyboard-warning">循环引用：{{ imageCycleText }}。涉及的图片不能开工，请先解除引用。</p>
        <p v-else-if="(imageDependencies?.blocked || []).length" class="storyboard-warning">
          上游未就绪：{{ (imageDependencies?.blocked || []).map((item: any) =>
            [item.image_no || item.request_id, item.reason || item.selectable_reason].filter(Boolean).join(' ')).join('；') }}
        </p>
        <p v-if="imageRequests && !imageRequests.length && imageSummaryState === 'loaded'" class="muted">
          {{ visiblePlanCount
            ? '本集还没有正式图片需求，当前只显示规划占位。'
            : '本集还没有规划占位，也没有正式图片需求。' }}
        </p>
        <p v-if="unmatchedTimelineItems.length" class="storyboard-unmatched" aria-label="待关联项">
          待关联 {{ unmatchedTimelineItems.length }} 项：
          <span v-for="item in unmatchedTimelineItems" :key="item.key">{{ item.label }}（{{ item.kind }} · {{ item.reason }}）</span>
        </p>
        <details v-if="imageSummaryState === 'loaded' && (imageSummaryWaitingItems.length || imageSummaryReusedItems.length)"
          class="storyboard-summary-details" aria-label="待补料与复用来源明细">
          <summary>待补料 {{ imageSummaryWaitingItems.length }} 项 · 复用来源 {{ imageSummaryReusedItems.length }} 项</summary>
          <p v-for="item in imageSummaryWaitingItems" :key="'wait:' + item.key">
            <b>{{ item.label }}</b>：{{ item.reason }}
          </p>
          <p v-for="item in imageSummaryReusedItems" :key="'reuse:' + item.key">
            <b>复用来源</b>：{{ item.label }} · 镜头 {{ item.shots }}
          </p>
        </details>
        <div class="storyboard-tracks">
          <div class="storyboard-track-labels" aria-hidden="true">
            <span>分镜段</span><span>镜头</span><span>参考图片</span><span>关键帧</span><span>备注</span>
          </div>
          <div ref="timelineViewport" class="storyboard-track-scroll" @scroll="updateTimelineScroll"
            @wheel.prevent="wheelTimeline" @pointerdown="startTrackPan" @pointermove="moveTrackPan"
            @pointerup="endTrackPan" @pointercancel="endTrackPan" @lostpointercapture="endTrackPan">
            <div class="storyboard-track-content">
              <div v-for="group in timelineSegments" :key="group.row.id" class="storyboard-track-group">
                <div class="storyboard-track-segments">
                  <button class="storyboard-track-segment" :class="{ active: segment?.id === group.row.id }"
                    @click="inspectTimelineSegment(group.row)">
                    第{{ group.row.order ?? group.row.no }}段 · {{ group.row.duration }} 秒
                  </button>
                  <div v-if="group.promptItems.length" class="storyboard-prompt-picks">
                    <label v-for="item in group.promptItems" :key="item.prompt.id"
                      class="storyboard-prompt-pick" :class="{ blocked: !item.selectable }"
                      :title="item.reason || '勾选这条提示词生成视频'">
                      <input type="checkbox" :checked="item.checked" :disabled="!item.selectable"
                        :aria-label="'选择第' + (group.row.order ?? group.row.no) + '段提示词' + (field(item.prompt, 'pid') || '') + '生成视频'"
                        @click.stop @change="toggleVideoPrompt(item)">
                      <span>视频 · {{ field(item.prompt, 'pid') || '提示词' }}</span>
                      <small v-if="item.reason">{{ item.reason }}</small>
                    </label>
                  </div>
                  <p v-else class="storyboard-prompt-empty">这段还没有已写好的视频提示词</p>
                  <p v-if="group.planSummary.length" class="storyboard-plan-summary storyboard-plan-summary-link"
                    role="button" tabindex="0"
                    :title="group.planSummaryTitle + '（点击查看规划占位详情并提意见）'"
                    @click="openSegmentPlanDetail(group.row)"
                    @keydown.enter.prevent="openSegmentPlanDetail(group.row)"
                    @keydown.space.prevent="openSegmentPlanDetail(group.row)">
                    规划 {{ group.planSummary.length }} 项 · {{ group.planSummaryText }} · {{ group.planSummaryDetail }} · 生成选择不可用
                  </p>
                </div>
                <div class="storyboard-track-row">
                  <button v-for="shot in group.shots" :key="shot.shot" class="storyboard-track-shot"
                    :class="shot.status" :style="{ width: shot.width + 'px' }"
                    :title="shot.shot ? '查看镜头 ' + shot.shot + ' 详情并提意见' : '查看本段详情'"
                    @click="shot.shot ? openShotDetail(group.row, shot.shot) : selectSegment(group.row)">
                    {{ shot.shot || '分镜段' }}
                  </button>
                </div>
                <div class="storyboard-track-row storyboard-track-references">
                  <div v-for="shot in group.shots" :key="shot.shot" class="storyboard-track-pictures"
                    :style="{ width: shot.width + 'px' }">
                    <div v-for="reference in shot.references" :key="reference.image.asset_id + ':' + reference.image.media_key"
                      class="storyboard-image-card storyboard-linked-image"
                      :class="{ 'image-selected': selectedTimelineImage === finishedReferenceKey(reference.frame, reference.image) }"
                      @mouseleave="hideReferencePopover">
                      <button type="button" class="storyboard-picture" :title="reference.image.name + ' · ' + reference.image.purpose"
                        @mouseenter="showFinishedReferencePopover($event, reference.image, shot.imageRequests)"
                        :aria-pressed="selectedTimelineImage === finishedReferenceKey(reference.frame, reference.image)"
                        @focus="showFinishedReferencePopover($event, reference.image, shot.imageRequests)" @blur="hideReferencePopover"
                        @click="chooseTimelineImage(finishedReferenceKey(reference.frame, reference.image)); inspectTimelineFrame(reference.frame, reference.image)">
                        <img :src="keyframeThumbnail(reference.frame, reference.image)" :alt="reference.image.name" loading="lazy">
                        <small v-if="reference.image.used_in_video">已用于视频生成</small>
                        <small v-else-if="reference.image.newly_generated">新生成</small>
                      </button>
                      <button type="button" class="storyboard-zoom-button" title="放大图片"
                        :aria-label="'放大图片：' + reference.image.name"
                        @click="openTimelineZoom(timelineReferenceUrl(reference.frame, reference.image), reference.image.name)">⤢</button>
                    </div>
                    <div v-for="placeholder in shot.referencePlaceholders" :key="'ref-placeholder:' + placeholder.key"
                      class="storyboard-image-card storyboard-reference-card"
                      :class="{ 'image-selected': selectedTimelineImage === 'ref:' + group.row.id + ':' + shot.shot + ':' + placeholder.key }"
                      @mouseleave="hideReferencePopover">
                    <button type="button" @mouseenter="showPlaceholderReferencePopover($event, placeholder)"
                      class="storyboard-reference-plan"
                      :class="[placeholder.statusClass, { 'storyboard-file-tile': placeholder.previewUrl }]"
                      :aria-label="(placeholder.previewUrl ? '参考图片 ' : '参考图占位 ') + placeholder.name + ' · ' + placeholder.statusText"
                      :aria-pressed="placeholder.previewUrl ? selectedTimelineImage === 'ref:' + group.row.id + ':' + shot.shot + ':' + placeholder.key : undefined"
                      @focusin="showPlaceholderReferencePopover($event, placeholder)" @focusout="hideReferencePopover"
                      @click="chooseTimelineImage('ref:' + group.row.id + ':' + shot.shot + ':' + placeholder.key); openReferencePlaceholder(placeholder)">
                      <template v-if="placeholder.previewUrl">
                        <img v-if="!failedTimelinePreviews.has(placeholder.previewUrl)" :key="placeholder.previewUrl"
                          :src="smallTimelineImage(placeholder.previewUrl)" :alt="placeholder.name" loading="lazy" decoding="async"
                          @error="failedTimelinePreviews.add(placeholder.previewUrl)">
                        <span v-else class="storyboard-preview-missing">预览不可用</span>
                        <span class="storyboard-file-caption">{{ placeholder.name }} · {{ placeholder.statusText }}</span>
                      </template>
                      <template v-else>
                        <span class="storyboard-reference-slot-badge">参考</span>
                        <span class="storyboard-reference-slot-status">{{ placeholder.statusText }}</span>
                        <span class="storyboard-reference-slot-name">{{ placeholder.name }}</span>
                      </template>
                    </button>
                    <button v-if="placeholder.previewUrl" type="button" class="storyboard-zoom-button" title="放大图片"
                      :aria-label="'放大图片：' + placeholder.name"
                      @click="openTimelineZoom(placeholder.previewUrl, placeholder.name)">⤢</button>
                    </div>
                  </div>
                </div>
                <div class="storyboard-track-row storyboard-track-keyframes">
                  <div v-for="(shot, shotIndex) in group.shots" :key="shot.shot" class="storyboard-track-pictures"
                    :style="{ width: shot.width + 'px' }">
                    <template v-for="frame in shot.frames" :key="frame.id">
                      <div v-if="frame.shot || shotIndex === 0" class="storyboard-image-card storyboard-linked-image"
                        :class="{ 'image-selected': selectedTimelineImage === 'frame:' + frame.id }"
                        @mouseenter="showKeyframePopover($event, frame, shot.imageRequests)"
                        @mouseleave="hideReferencePopover(); hideRequestPopover()">
                        <button type="button" class="storyboard-picture" :class="shot.status"
                          :aria-label="frameTileLabel(frame)" :aria-pressed="selectedTimelineImage === 'frame:' + frame.id"
                          @focus="showKeyframePopover($event, frame, shot.imageRequests)" @blur="hideReferencePopover(); hideRequestPopover()"
                          @click="chooseTimelineImage('frame:' + frame.id); inspectTimelineFrame(frame)">
                          <img :src="keyframeThumbnail(frame)" :alt="frame.shot || '分镜参考图'" loading="lazy">
                        </button>
                        <button type="button" class="storyboard-zoom-button" title="放大图片"
                          :aria-label="'放大图片：' + frameTileLabel(frame)"
                          @click="openTimelineZoom(keyframeUrl(frame), frameTileLabel(frame))">⤢</button>
                      </div>
                    </template>
                    <div v-for="plan in shot.planItems" :key="'plan:' + plan.key"
                      class="storyboard-request storyboard-plan storyboard-plan-request"
                      :class="plan.statusClass" role="button" tabindex="0" :data-plan-key="plan.key"
                      :aria-label="'规划占位 ' + plan.label + ' · ' + plan.statusLabel + '，点击查看详情并提意见'"
                      :title="plan.title + '（点击查看详情并提意见）'"
                      @click="openPlanDetail(plan)"
                      @keydown.enter.prevent="openPlanDetail(plan)"
                      @keydown.space.prevent="openPlanDetail(plan)">
                      <input type="checkbox" disabled :aria-label="'规划占位不可生成：' + plan.label"
                        :title="plan.reasonText" @click.stop>
                      <span class="storyboard-request-picklabel">规划</span>
                      <span class="storyboard-request-no">{{ plan.label }}</span>
                      <small class="storyboard-plan-status">{{ plan.statusLabel }}</small>
                      <span v-if="plan.purpose" class="storyboard-plan-purpose">{{ plan.purpose }}</span>
                      <span v-if="plan.sourceText" class="storyboard-plan-source">{{ plan.sourceText }}</span>
                      <span v-if="plan.missingText" class="storyboard-request-missing">{{ plan.missingText }}</span>
                      <span v-else class="storyboard-plan-reason">{{ plan.reasonText }}</span>
                    </div>
                    <template v-for="request in shot.imageRequests" :key="'req:' + request.key">
                     <div v-if="request.previewUrl" class="storyboard-image-card storyboard-result-card"
                      :class="{ 'image-selected': selectedTimelineImage === 'req:' + request.key }"
                      @mouseenter="showRequestPopover($event, request)" @mouseleave="hideRequestPopover">
                     <button type="button" class="storyboard-file-tile storyboard-request-result"
                      :aria-label="'查看图片 ' + (request.image_no || request.key) + ' · ' + requestStatusText(request)"
                      :aria-pressed="selectedTimelineImage === 'req:' + request.key"
                      @focus="showRequestPopover($event, request)" @blur="hideRequestPopover"
                      @click="chooseTimelineImage('req:' + request.key); openRequestDetail(request)">
                      <img v-if="!failedTimelinePreviews.has(request.previewUrl)" :key="request.previewUrl"
                        :src="smallTimelineImage(request.previewUrl)" :alt="request.image_no || '当前图片'" loading="lazy" decoding="async"
                        @error="failedTimelinePreviews.add(request.previewUrl)">
                      <span v-else class="storyboard-preview-missing">预览不可用</span>
                      <span class="storyboard-file-caption">{{ request.image_no || '图位' }} · {{ requestStatusText(request) }}</span>
                     </button>
                     <button type="button" class="storyboard-zoom-button" title="放大图片"
                       :aria-label="'放大图片：' + (request.image_no || request.key)"
                       @click="openTimelineZoom(request.previewUrl, request.image_no || request.key)">⤢</button>
                     </div>
                     <div v-else class="storyboard-request" :class="[request.selectable ? 'ready' : 'blocked', { checked: request.checked }]"
                      role="group" :aria-label="'图片需求 ' + (request.image_no || request.key)"
                      @mouseenter="showRequestPopover($event, request)" @mouseleave="hideRequestPopover"
                      @focusin="showRequestPopover($event, request)" @focusout="hideRequestPopover"
                      @click="openRequestDetail(request)">
                      <input type="checkbox" :checked="request.checked" :disabled="!request.selectable"
                        :aria-label="'选择 ' + (request.image_no || request.key) + ' 生成图片'"
                        @click.stop @change="toggleImageRequest(request, ($event.target as HTMLInputElement).checked)">
                      <span class="storyboard-request-picklabel">生图</span>
                      <span class="storyboard-request-no">{{ request.image_no || '图位' }}</span>
                      <small>{{ request.shortStatus }}</small>
                      <span v-if="request.level" class="storyboard-request-level">第 {{ request.level }} 层</span>
                      <span v-if="request.reuseText" class="drama-tag">复用 {{ request.reuseText }}</span>
                      <span v-if="request.missingText" class="storyboard-request-missing">{{ request.missingText }}</span>
                      <span v-if="request.planningText" class="storyboard-plan-reason">{{ request.planningText }}</span>
                     </div>
                    </template>
                  </div>
                </div>
                <div class="storyboard-track-row">
                  <div v-for="shot in group.shots" :key="shot.shot" class="storyboard-track-notes"
                    :style="{ width: shot.width + 'px' }">
                    <button v-if="shot.referenceIssues[0]" class="quiet"
                      @click="inspectTimelineFrame(shot.referenceIssues[0].frame, shot.referenceIssues[0].image)">
                      参考图意见
                    </button>
                    <button v-else-if="shot.notes.length && shot.frames[0]" class="quiet"
                      @click="inspectTimelineFrame(shot.frames.find(frame => frame.notes.length) || shot.frames[0])">
                      {{ shot.notes.length }} 条意见
                    </button>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
        <div ref="timelineOverview" class="storyboard-overview" role="scrollbar" tabindex="0"
          aria-label="时间轴位置" aria-orientation="horizontal" :aria-valuemin="0"
          :aria-valuemax="timelineScrollLimit" :aria-valuenow="timelineOffset"
          @keydown="nudgeOverview" @pointerdown.self="jumpOverview" @pointermove="dragOverview"
          @pointerup="overviewDrag = null" @pointercancel="overviewDrag = null"
          @lostpointercapture="overviewDrag = null">
          <span v-for="group in timelineSegments" :key="group.row.id" class="storyboard-overview-segment"
            :style="{ flexGrow: group.shots.reduce((sum, shot) => sum + shot.width, 0) }">
            {{ group.row.order ?? group.row.no }}
          </span>
          <div class="storyboard-overview-window"
            :style="{ left: timelineOverviewRange.start * 100 + '%', width: (timelineOverviewRange.end - timelineOverviewRange.start) * 100 + '%' }"
            @pointerdown.stop="startOverviewDrag($event, 'move')">
            <span class="storyboard-overview-edge left" title="拖动左边缘缩放"
              @pointerdown.stop="startOverviewDrag($event, 'left')"></span>
            <span class="storyboard-overview-edge right" title="拖动右边缘缩放"
              @pointerdown.stop="startOverviewDrag($event, 'right')"></span>
          </div>
        </div>
      </section>
      <div class="drama-storyboard">
        <details class="drama-panel seglist" :open="!segments.length">
          <summary>新建分镜段</summary>
          <div class="drama-inline" style="margin-top:10px">
            <input v-model.number="segmentDuration" type="number" min="1" max="10" style="width:70px">
            <input v-model="segmentIntro" placeholder="分镜稿介绍">
            <button :disabled="busy" @click="createSegment">＋ 新建分镜段</button>
          </div>
        </details>
        <section v-if="segment" class="drama-panel segdetail">
          <div class="drama-cardhead">
            <div><h2>第{{ String(segment.order ?? segment.no).padStart(2, '0') }}段 · {{ segment.duration }} 秒</h2><span class="muted">{{ selectedPrompt ? '当前选中：提示词 ' + field(selectedPrompt, 'pid') + '（' + (field(selectedPrompt, 'video_status') || '未生成') + '）' : '还没有选中提示词' }}</span></div>
            <div class="drama-actions"><button @click="(selectedPrompt || prompts[0]) && editPrompt(selectedPrompt || prompts[0])">查看引用素材</button><button class="primary" @click="promptCreateOpen=true">＋ 加一段提示词</button></div>
          </div>
          <section v-if="timelineReference" class="drama-sub storyboard-reference-detail">
            <div class="drama-inline">
              <b>{{ timelineReference.image.name }}</b>
              <span class="muted">{{ timelineReference.image.purpose }}</span>
              <span v-if="timelineReference.image.used_in_video" class="drama-tag">已用于视频生成</span>
              <span v-else-if="timelineReference.image.newly_generated" class="drama-tag">新生成</span>
            </div>
            <a :href="timelineReferenceUrl(timelineReference.frame, timelineReference.image)" target="_blank" rel="noopener">
              <img :src="keyframeThumbnail(timelineReference.frame, timelineReference.image)"
                :alt="timelineReference.image.name" class="storyboard-reference-preview">
            </a>
            <a v-if="timelineReference.frame.changed_references.includes(timelineReference.image.asset_id)"
              :href="assetFileUrl(timelineReference.image.replacement_asset_id || timelineReference.image.asset_id)"
              target="_blank" rel="noopener">查看重出的参考图</a>
            <div class="storyboard-reference-context">
              <p data-reference-position><b>本次意见位置：</b>{{ referenceOpinionTarget ? opinionLocationText(referenceOpinionTarget) : '参考图位置未记录' }}</p>
              <template v-if="timelineReferenceShared">
                <p class="muted">这张参考图同时用于以下 {{ timelineReferenceUsages.length }} 个位置：{{ timelineReferenceUsages.map(referenceUsageText).join('；') }}</p>
                <div class="storyboard-opinion-scope" role="group" aria-label="参考图意见作用范围">
                  <label><input type="radio" name="reference-opinion-scope" value="shot"
                    :checked="referenceScope === 'shot'" @change="setReferenceScope('shot')"> 仅改本镜</label>
                  <label><input type="radio" name="reference-opinion-scope" value="shared"
                    :checked="referenceScope === 'shared'" @change="setReferenceScope('shared')"> 修改共享来源</label>
                  <span class="muted">仅改本镜只影响当前图位；修改共享来源会影响这张图及其全部使用位置。</span>
                </div>
              </template>
              <p v-else class="muted">这张参考图只用于当前图位，意见按“仅改本镜”记录；不会改动其他图位。</p>
            </div>
            <p v-for="note in visibleLegacyNotes(timelineReference.image.feedback?.notes || [], referenceOpinionTarget)"
              :key="note.id">{{ reviewNoteDetail(note) }}</p>
            <label>参考图意见
              <textarea :value="referenceOpinionComposer.text" rows="2" maxlength="4000" data-opinion-input="reference"
                :placeholder="timelineReferenceShared ? '写清哪里不行；可只改本镜，也可修改共享来源' : '写清哪里不行，提交后这张参考图转为待返修'"
                @input="setOpinionText(referenceOpinionTarget, ($event.target as HTMLTextAreaElement).value)"></textarea>
            </label>
            <p v-if="referenceOpinionComposer.switchNotice" class="storyboard-opinion-switch" data-opinion-switch>{{ referenceOpinionComposer.switchNotice }}</p>
            <p v-if="targetOpinionErrorFor(referenceOpinionTarget)" class="storyboard-opinion-message">
              该参考图已有意见读取失败：{{ targetOpinionErrorFor(referenceOpinionTarget) }}
              <button class="quiet" @click="loadOpinionsForTarget(referenceOpinionTarget)">重试</button>
            </p>
            <p v-else-if="repairOpinionsState === 'error'" class="storyboard-opinion-message">
              已有意见读取失败：{{ repairOpinionsError }}
              <button class="quiet" @click="loadRepairOpinions()">重试</button>
            </p>
            <div class="drama-actions"><button :disabled="referenceOpinionComposer.submitting || !referenceOpinionComposer.text.trim()"
              @click="reviewTimelineReference">提交意见</button></div>
            <p v-if="referenceOpinionComposer.error" class="drama-error" data-opinion-error>{{ referenceOpinionComposer.error }}</p>
            <p v-if="referenceOpinionComposer.message" class="storyboard-opinion-message" data-opinion-message>{{ referenceOpinionComposer.message }}</p>
            <div v-if="referenceOpinionComposer.result" class="storyboard-opinion-result" data-opinion-result>
              <b>{{ referenceOpinionComposer.result.reused ? '已回读原意见' : '已提交意见' }} {{ referenceOpinionComposer.result.code }}</b>
              · 位置：{{ referenceOpinionComposer.result.location }}
              · 处理状态：{{ referenceOpinionComposer.result.status }}
              · 提交时间：{{ referenceOpinionComposer.result.created || '未返回' }}
              <template v-if="!referenceOpinionComposer.result.verified"> · 回读校验未完成</template>
              <p>原文：{{ referenceOpinionComposer.result.text }}</p>
            </div>
            <div v-if="opinionsForTarget(referenceOpinionTarget).length" class="storyboard-opinion-list" data-opinion-list>
              <b>该参考图已有意见（{{ opinionsForTarget(referenceOpinionTarget).length }} 条）</b>
              <article v-for="opinion in opinionsForTarget(referenceOpinionTarget)" :key="opinion.key"
                class="storyboard-opinion-item" data-opinion-item>
                <div class="storyboard-opinion-meta">
                  <b>{{ opinion.opinion_code }}</b>
                  <span class="drama-tag">{{ opinion.status_label }}</span>
                  <span class="muted">{{ opinionLocationForTarget(opinion, referenceOpinionTarget) }}</span>
                  <span v-if="opinion.created" class="muted">提交时间：{{ opinion.created }}</span>
                  <span v-else class="muted">提交时间未记录</span>
                </div>
                <p>{{ opinion.text || '原文未记录' }}</p>
                <p v-if="opinion.reference_source_text" class="muted">共享来源：{{ opinion.reference_source_text }}</p>
                <p v-if="opinion.reference_locations_text" class="muted">引用位置：{{ opinion.reference_locations_text }}</p>
                <p v-if="opinionRowMeta(opinion)" class="muted">{{ opinionRowMeta(opinion) }}</p>
              </article>
            </div>
          </section>
          <section v-if="requestDetail" class="drama-sub storyboard-request-detail">
            <div class="drama-cardhead">
              <div>
                <h4>{{ requestDetail.image_no || requestDetail.request_id }} · {{ requestDetail.shot || '镜头待定' }}
                  <template v-if="requestDetail.frame"> 第 {{ requestDetail.frame }} 帧</template>
                </h4>
                <span class="muted">{{ requestStatusText(requestDetail) }} · 修订 {{ requestDetail.revision ?? '未提供' }}
                  <template v-if="requestDetail.level"> · 第 {{ requestDetail.level }} 层</template>
                  <template v-if="requestDetail.selectable === false"> · 不可生成</template>
                </span>
              </div>
              <button class="quiet" @click="requestDetail = null">关闭详情</button>
            </div>
            <div v-if="requestPromptBlocks(requestDetail).length" class="storyboard-detail-prompt">
              <div v-for="block in requestPromptBlocks(requestDetail)" :key="'detail-prompt:' + block.label">
                <b>{{ block.label }}</b>
                <pre v-if="block.code" class="storyboard-pop-code">{{ block.text }}</pre>
                <p v-else class="storyboard-detail-text">{{ block.text }}</p>
              </div>
            </div>
            <p class="muted">参考：{{ requestReferencesText(requestDetail) || '需求未记录参考图' }}</p>
            <div v-if="requestMissingRows(requestDetail).length" class="storyboard-detail-missing">
              <b>待补（缺料）</b>
              <p v-for="(item, index) in requestMissingRows(requestDetail)" :key="'detail-missing:' + index">
                {{ missingItemText(item) }}
              </p>
            </div>
            <p v-if="requestDetail.selectable === false" class="muted">
              不可生成原因：{{ effectiveText(String(requestDetail.selectable_reason || '原因未说明')) }}
            </p>
            <p v-if="requestFailureText(requestDetail)" class="drama-error">{{ requestFailureText(requestDetail) }}</p>
            <p v-if="requestReuseText(requestDetail)" class="muted">复用来源：{{ requestReuseText(requestDetail) }}（同一需求只生成一次）</p>
            <a v-if="requestPreviewUrl(requestDetail)" :href="requestPreviewUrl(requestDetail)"
              target="_blank" rel="noopener">查看原图</a>
            <p v-if="requestDetail.actual" class="muted">
              当前生效：{{ requestDetail.actual.image_no || requestDetail.actual.asset_id || requestDetail.actual.request_id || '已记录' }}
              <template v-if="requestDetail.actual.revision"> · 基准版本 {{ requestDetail.actual.revision }}</template>
              <template v-if="requestDetail.actual.used_in_video"> · 已用于视频生成</template>
            </p>
            <p v-for="note in visibleLegacyNotes(requestDetail.notes, requestOpinionTarget)" :key="note.id || note.text">{{ reviewNoteDetail(note) }}</p>
            <p v-if="requestPlanningText(requestDetail)" class="muted">{{ requestPlanningText(requestDetail) }}</p>
            <div class="drama-actions">
              <button :disabled="requestActionBusy" @click="startRequestAction('replace')">替换旧图…</button>
              <button :disabled="requestActionBusy || !(requestDetail.history || []).length" @click="startRequestAction('restore')">
                恢复旧图…{{ (requestDetail.history || []).length ? '（' + (requestDetail.history || []).length + ' 个历史版本）' : '（暂无历史版本）' }}
              </button>
            </div>
            <div v-if="requestActionMode" class="storyboard-request-action">
              <p v-if="requestActionError" class="drama-error">{{ requestActionError }}</p>
              <template v-if="requestActionMode === 'replace'">
                <p class="muted">替换必须指定旧位置和基准版本：旧图会转入历史，主位置立即改为待生成占位；失败保留旧图和本次原因。</p>
                <label>旧位置 / 旧图标识
                  <input v-model="requestActionDraft.position" placeholder="例如 S03 K2 或旧图编号">
                </label>
                <label>基准版本 <input v-model="requestActionDraft.baseRevision" placeholder="当前需求的修订号"></label>
                <label>替换说明 <textarea v-model="requestActionDraft.note" rows="2" placeholder="为什么替换、需要保留什么"></textarea></label>
                <div class="drama-actions">
                  <button :disabled="requestActionBusy" @click="requestActionMode = ''">取消</button>
                  <button class="primary" :disabled="requestActionBusy" @click="confirmReplaceRequest">确认替换</button>
                </div>
              </template>
              <template v-else>
                <p class="muted">简单恢复只切换生效版本并重算可选状态；涉及改段、改镜、共用图或已生成下游时按复杂恢复交给 Agent 评估。</p>
                <label>恢复的历史版本
                  <select v-model="requestActionDraft.restoreRevision">
                    <option v-for="item in requestDetail.history || []" :key="String(item.revision ?? item.v ?? item.version ?? item.id)"
                      :value="String(item.revision ?? item.v ?? item.version ?? item.id)">
                      {{ item.label || ('版本 ' + (item.revision ?? item.v ?? item.version ?? item.id)) }}
                      <template v-if="item.created"> · {{ item.created }}</template>
                    </option>
                  </select>
                </label>
                <label>恢复方式
                  <select v-model="requestActionDraft.mode">
                    <option value="simple">简单恢复：直接切换生效版本</option>
                    <option value="complex">复杂恢复：交给 Agent 评估影响</option>
                  </select>
                </label>
                <div class="drama-actions">
                  <button :disabled="requestActionBusy" @click="requestActionMode = ''">取消</button>
                  <button class="primary" :disabled="requestActionBusy" @click="confirmRestoreRequest">确认恢复</button>
                </div>
                <div v-if="requestActionAffected.length" class="storyboard-request-affected">
                  <b>受影响任务</b>
                  <p v-for="item in requestActionAffected" :key="String(item.id || item.request_id || item.task_id)">
                    {{ item.title || item.name || item.image_no || item.request_id || item.id }} · {{ item.status || '状态未提供' }}
                    <template v-if="item.reason"> · {{ item.reason }}</template>
                  </p>
                </div>
              </template>
            </div>
            <div class="storyboard-opinion-composer" data-opinion-target="request">
              <label>图片需求意见
                <textarea :value="requestOpinionComposer.text" rows="2" maxlength="4000" data-opinion-input="request"
                  placeholder="对这张图提意见，当前成品和失败原因都会保留"
                  @input="setOpinionText(requestOpinionTarget, ($event.target as HTMLTextAreaElement).value)"></textarea>
              </label>
              <p v-if="requestOpinionComposer.switchNotice" class="storyboard-opinion-switch" data-opinion-switch>{{ requestOpinionComposer.switchNotice }}</p>
              <p v-if="targetOpinionErrorFor(requestOpinionTarget)" class="storyboard-opinion-message">
                该需求已有意见读取失败：{{ targetOpinionErrorFor(requestOpinionTarget) }}
                <button class="quiet" @click="loadOpinionsForTarget(requestOpinionTarget)">重试</button>
              </p>
              <p v-else-if="repairOpinionsState === 'error'" class="storyboard-opinion-message">
                已有意见读取失败：{{ repairOpinionsError }}
                <button class="quiet" @click="loadRepairOpinions()">重试</button>
              </p>
              <div class="drama-actions">
                <button :disabled="requestOpinionComposer.submitting || !requestOpinionComposer.text.trim()"
                  @click="submitRequestFeedback">提交意见</button>
              </div>
              <p v-if="requestOpinionComposer.error" class="drama-error" data-opinion-error>{{ requestOpinionComposer.error }}</p>
              <p v-if="requestOpinionComposer.message" class="storyboard-opinion-message" data-opinion-message>{{ requestOpinionComposer.message }}</p>
              <div v-if="requestOpinionComposer.result" class="storyboard-opinion-result" data-opinion-result>
                <b>{{ requestOpinionComposer.result.reused ? '已回读原意见' : '已提交意见' }} {{ requestOpinionComposer.result.code }}</b>
                · 位置：{{ requestOpinionComposer.result.location }}
                · 处理状态：{{ requestOpinionComposer.result.status }}
                · 提交时间：{{ requestOpinionComposer.result.created || '未返回' }}
                <template v-if="!requestOpinionComposer.result.verified"> · 回读校验未完成</template>
                <p>原文：{{ requestOpinionComposer.result.text }}</p>
              </div>
              <div v-if="opinionsForTarget(requestOpinionTarget).length" class="storyboard-opinion-list" data-opinion-list>
                <b>该需求已有意见（{{ opinionsForTarget(requestOpinionTarget).length }} 条）</b>
                <article v-for="opinion in opinionsForTarget(requestOpinionTarget)" :key="opinion.key"
                  class="storyboard-opinion-item" data-opinion-item>
                  <div class="storyboard-opinion-meta">
                    <b>{{ opinion.opinion_code }}</b>
                    <span class="drama-tag">{{ opinion.status_label }}</span>
                    <span class="muted">{{ opinion.location_text }}</span>
                    <span v-if="opinion.created" class="muted">提交时间：{{ opinion.created }}</span>
                    <span v-else class="muted">提交时间未记录</span>
                  </div>
                  <p>{{ opinion.text || '原文未记录' }}</p>
                  <p v-if="opinionRowMeta(opinion)" class="muted">{{ opinionRowMeta(opinion) }}</p>
                </article>
              </div>
            </div>
          </section>
          <section v-else-if="planDetail" class="drama-sub storyboard-plan-detail" data-plan-detail>
            <div class="drama-cardhead">
              <div>
                <h4>规划占位 {{ planDetail.label }}
                  <template v-if="planDetail.shot"> · 镜头 {{ planDetail.shot }}</template>
                  <template v-if="planDetail.frame"> · 第 {{ planDetail.frame }} 帧</template>
                </h4>
                <span class="muted">规划编号：{{ planDetail.raw.plan_key || planDetail.key }}
                  · 状态：{{ planDetail.statusLabel }}
                  <template v-if="planDetail.missingText"> · 缺料：{{ planDetail.missingText }}</template>
                  <template v-else-if="planDetail.kind === 'to_prepare' && !planDetail.statusLabel.includes('待备图')"> · 待备图</template>
                  <template v-if="planDetail.sourceText"> · {{ planDetail.sourceText }}</template>
                </span>
              </div>
              <button class="quiet" @click="planDetail = null">关闭详情</button>
            </div>
            <p v-if="planDetail.purpose" class="muted">用途：{{ planDetail.purpose }}</p>
            <p class="muted">规划占位不能勾选生成；{{ planDetail.reasonText || '生成选择不可用。' }}</p>
            <div class="storyboard-opinion-composer" data-opinion-target="plan">
              <label>规划意见
                <textarea :value="planOpinionComposer.text" rows="2" maxlength="4000" data-opinion-input="plan"
                  placeholder="对规划占位提意见，例如缺什么料、需要补什么图；不会自动开始生成"
                  @input="setOpinionText(planOpinionTarget, ($event.target as HTMLTextAreaElement).value)"></textarea>
              </label>
              <p v-if="planOpinionComposer.switchNotice" class="storyboard-opinion-switch" data-opinion-switch>{{ planOpinionComposer.switchNotice }}</p>
              <p v-if="targetOpinionErrorFor(planOpinionTarget)" class="storyboard-opinion-message">
                该规划占位已有意见读取失败：{{ targetOpinionErrorFor(planOpinionTarget) }}
                <button class="quiet" @click="loadOpinionsForTarget(planOpinionTarget)">重试</button>
              </p>
              <p v-else-if="repairOpinionsState === 'error'" class="storyboard-opinion-message">
                已有意见读取失败：{{ repairOpinionsError }}
                <button class="quiet" @click="loadRepairOpinions()">重试</button>
              </p>
              <div class="drama-actions">
                <button :disabled="planOpinionComposer.submitting || !planOpinionComposer.text.trim()"
                  @click="submitOpinion(planOpinionTarget)">提交意见</button>
              </div>
              <p v-if="planOpinionComposer.error" class="drama-error" data-opinion-error>{{ planOpinionComposer.error }}</p>
              <p v-if="planOpinionComposer.message" class="storyboard-opinion-message" data-opinion-message>{{ planOpinionComposer.message }}</p>
              <div v-if="planOpinionComposer.result" class="storyboard-opinion-result" data-opinion-result>
                <b>{{ planOpinionComposer.result.reused ? '已回读原意见' : '已提交意见' }} {{ planOpinionComposer.result.code }}</b>
                · 位置：{{ planOpinionComposer.result.location }}
                · 处理状态：{{ planOpinionComposer.result.status }}
                · 提交时间：{{ planOpinionComposer.result.created || '未返回' }}
                <template v-if="!planOpinionComposer.result.verified"> · 回读校验未完成</template>
                <p>原文：{{ planOpinionComposer.result.text }}</p>
              </div>
              <div v-if="opinionsForTarget(planOpinionTarget).length" class="storyboard-opinion-list" data-opinion-list>
                <b>该规划占位已有意见（{{ opinionsForTarget(planOpinionTarget).length }} 条）</b>
                <article v-for="opinion in opinionsForTarget(planOpinionTarget)" :key="opinion.key"
                  class="storyboard-opinion-item" data-opinion-item>
                  <div class="storyboard-opinion-meta">
                    <b>{{ opinion.opinion_code }}</b>
                    <span class="drama-tag">{{ opinion.status_label }}</span>
                    <span class="muted">{{ opinion.location_text }}</span>
                    <span v-if="opinion.created" class="muted">提交时间：{{ opinion.created }}</span>
                    <span v-else class="muted">提交时间未记录</span>
                  </div>
                  <p>{{ opinion.text || '原文未记录' }}</p>
                  <p v-if="opinionRowMeta(opinion)" class="muted">{{ opinionRowMeta(opinion) }}</p>
                </article>
              </div>
            </div>
          </section>
          <section v-else-if="shotDetail" class="drama-sub storyboard-shot-detail" data-shot-detail>
            <div class="drama-cardhead">
              <div>
                <h4>镜头 {{ shotDetail.shot }} · 第{{ String(shotDetail.segment.order ?? shotDetail.segment.no).padStart(2, '0') }}段</h4>
                <span class="muted">只有镜头也可以提意见：只绑定当前镜头与分镜段，不创建关键帧，也不触发生成。</span>
              </div>
              <button class="quiet" @click="shotDetail = null">关闭详情</button>
            </div>
            <div class="storyboard-opinion-composer" data-opinion-target="shot">
              <label>镜头意见
                <textarea :value="shotOpinionComposer.text" rows="2" maxlength="4000" data-opinion-input="shot"
                  placeholder="写清这个镜头哪里需要调整，例如镜头顺序、动作或节奏"
                  @input="setOpinionText(shotOpinionTarget, ($event.target as HTMLTextAreaElement).value)"></textarea>
              </label>
              <p v-if="shotOpinionComposer.switchNotice" class="storyboard-opinion-switch" data-opinion-switch>{{ shotOpinionComposer.switchNotice }}</p>
              <p v-if="targetOpinionErrorFor(shotOpinionTarget)" class="storyboard-opinion-message">
                该镜头已有意见读取失败：{{ targetOpinionErrorFor(shotOpinionTarget) }}
                <button class="quiet" @click="loadOpinionsForTarget(shotOpinionTarget)">重试</button>
              </p>
              <p v-else-if="repairOpinionsState === 'error'" class="storyboard-opinion-message">
                已有意见读取失败：{{ repairOpinionsError }}
                <button class="quiet" @click="loadRepairOpinions()">重试</button>
              </p>
              <div class="drama-actions">
                <button :disabled="shotOpinionComposer.submitting || !shotOpinionComposer.text.trim()"
                  @click="submitOpinion(shotOpinionTarget)">提交意见</button>
              </div>
              <p v-if="shotOpinionComposer.error" class="drama-error" data-opinion-error>{{ shotOpinionComposer.error }}</p>
              <p v-if="shotOpinionComposer.message" class="storyboard-opinion-message" data-opinion-message>{{ shotOpinionComposer.message }}</p>
              <div v-if="shotOpinionComposer.result" class="storyboard-opinion-result" data-opinion-result>
                <b>{{ shotOpinionComposer.result.reused ? '已回读原意见' : '已提交意见' }} {{ shotOpinionComposer.result.code }}</b>
                · 位置：{{ shotOpinionComposer.result.location }}
                · 处理状态：{{ shotOpinionComposer.result.status }}
                · 提交时间：{{ shotOpinionComposer.result.created || '未返回' }}
                <template v-if="!shotOpinionComposer.result.verified"> · 回读校验未完成</template>
                <p>原文：{{ shotOpinionComposer.result.text }}</p>
              </div>
              <div v-if="opinionsForTarget(shotOpinionTarget).length" class="storyboard-opinion-list" data-opinion-list>
                <b>该镜头已有意见（{{ opinionsForTarget(shotOpinionTarget).length }} 条）</b>
                <article v-for="opinion in opinionsForTarget(shotOpinionTarget)" :key="opinion.key"
                  class="storyboard-opinion-item" data-opinion-item>
                  <div class="storyboard-opinion-meta">
                    <b>{{ opinion.opinion_code }}</b>
                    <span class="drama-tag">{{ opinion.status_label }}</span>
                    <span class="muted">{{ opinion.location_text }}</span>
                    <span v-if="opinion.created" class="muted">提交时间：{{ opinion.created }}</span>
                    <span v-else class="muted">提交时间未记录</span>
                  </div>
                  <p>{{ opinion.text || '原文未记录' }}</p>
                  <p v-if="opinionRowMeta(opinion)" class="muted">{{ opinionRowMeta(opinion) }}</p>
                </article>
              </div>
            </div>
          </section>
          <section v-if="displayedKeyframes.length" class="drama-sub">
            <div class="drama-cardhead"><h4>关键帧</h4><button v-if="timelineFrameId" class="quiet"
              @click="timelineFrameId = ''">查看全部关键帧</button></div>
            <article v-for="frame in displayedKeyframes" :key="frame.id" class="readbox"
              :class="{ 'stale-keyframe-detail': staleKeyframe && frame.id === staleKeyframe.id }">
              <div class="drama-inline">
                <b>{{ frame.shot ? frame.shot + ' · 第 ' + frame.frame + ' 帧' : '分镜参考图' }}</b>
                <span class="drama-tag">{{ keyframeStatusLabels[frame.status] }}</span>
                <span v-if="staleKeyframe && frame.id === staleKeyframe.id" class="drama-tag">旧版本</span>
                <button v-if="staleKeyframe && frame.id === staleKeyframe.id" class="quiet"
                  @click="dismissStaleKeyframe">关闭旧版本</button>
                <span v-if="frame.changed_references.length" class="drama-tag">参考图已重新生成</span>
              </div>
              <p v-if="staleKeyframe && frame.id === staleKeyframe.id" class="storyboard-opinion-message">
                这张关键帧已不是当前版本：可核对下方失败原因并复制原文，再选择当前关键帧重新提交；原文不会自动转给新关键帧。
              </p>
              <a :href="keyframeUrl(frame)" target="_blank" rel="noopener"><img :src="keyframeThumbnail(frame)" alt="关键帧" style="max-width:100%;max-height:360px"></a>
              <ul v-if="frame.grid">
                <li v-for="cell in frame.grid.cells" :key="cell.row + '-' + cell.column">
                  第 {{ cell.row }} 行第 {{ cell.column }} 列 · {{ cell.shot }} · {{ cell.purpose }}
                </li>
              </ul>
              <p v-for="note in visibleLegacyNotes(frame.notes, keyframeOpinionTargetFor(frame))"
                :key="note.id">{{ reviewNoteDetail(note) }}</p>
              <div class="storyboard-opinion-composer" :data-opinion-key="'keyframe:' + frame.id" data-opinion-target="keyframe">
                <label>图片意见
                  <textarea :value="keyframeOpinionComposerFor(frame).text" rows="2" maxlength="4000" data-opinion-input="keyframe"
                    placeholder="写清哪里不行，提交后这张图转为待返修"
                    @input="setOpinionText(keyframeOpinionTargetFor(frame), ($event.target as HTMLTextAreaElement).value)"></textarea>
                </label>
                <div v-if="!(staleKeyframe && frame.id === staleKeyframe.id) && keyframeRequestCandidates(frame).length > 1"
                  class="storyboard-opinion-scope" data-keyframe-request-choice role="group" aria-label="选择关键帧对应的图片需求">
                  <span class="muted">这一帧对应多张图片需求，请先选择本次意见的图位：</span>
                  <label v-for="candidate in keyframeRequestCandidates(frame)" :key="'kf-choice-' + candidate.request_id">
                    <input type="radio" :name="'keyframe-request-' + frame.id" :value="candidate.request_id"
                      :checked="keyframeRequestChoiceFor(frame) === String(candidate.request_id)"
                      @change="selectKeyframeRequest(frame, String(candidate.request_id))">
                    {{ candidate.image_no || '未编号' }}（{{ candidate.request_id }}）
                  </label>
                  <span class="muted">不选时由后台按当前画面核对，无法唯一确定时不会自动取第一张。</span>
                </div>
                <p v-else-if="!(staleKeyframe && frame.id === staleKeyframe.id) && keyframeRequestCandidates(frame).length === 1"
                  class="muted" data-keyframe-request-hint>
                  本次意见图位：{{ keyframeRequestCandidates(frame)[0].image_no || '未编号' }}（{{ keyframeRequestCandidates(frame)[0].request_id }}）
                </p>
                <p v-if="keyframeOpinionComposerFor(frame).switchNotice" class="storyboard-opinion-switch" data-opinion-switch>{{ keyframeOpinionComposerFor(frame).switchNotice }}</p>
                <p v-if="targetOpinionErrorFor(keyframeOpinionTargetFor(frame))" class="storyboard-opinion-message">
                  该关键帧已有意见读取失败：{{ targetOpinionErrorFor(keyframeOpinionTargetFor(frame)) }}
                  <button class="quiet" @click="loadOpinionsForTarget(keyframeOpinionTargetFor(frame))">重试</button>
                </p>
                <p v-else-if="repairOpinionsState === 'error'" class="storyboard-opinion-message">
                  已有意见读取失败：{{ repairOpinionsError }}
                  <button class="quiet" @click="loadRepairOpinions()">重试</button>
                </p>
                <div class="drama-actions">
                  <button :disabled="keyframeOpinionComposerFor(frame).submitting || !keyframeOpinionComposerFor(frame).text.trim()"
                    @click="reviewKeyframe(frame, 'changes_requested')">提交意见</button>
                </div>
                <p v-if="keyframeOpinionComposerFor(frame).error" class="drama-error" data-opinion-error>{{ keyframeOpinionComposerFor(frame).error }}</p>
                <p v-if="keyframeOpinionComposerFor(frame).message" class="storyboard-opinion-message" data-opinion-message>{{ keyframeOpinionComposerFor(frame).message }}</p>
                <div v-if="keyframeOpinionComposerFor(frame).result" class="storyboard-opinion-result" data-opinion-result>
                  <b>{{ keyframeOpinionComposerFor(frame).result?.reused ? '已回读原意见' : '已提交意见' }} {{ keyframeOpinionComposerFor(frame).result?.code }}</b>
                  · 位置：{{ keyframeOpinionComposerFor(frame).result?.location }}
                  · 处理状态：{{ keyframeOpinionComposerFor(frame).result?.status }}
                  · 提交时间：{{ keyframeOpinionComposerFor(frame).result?.created || '未返回' }}
                  <template v-if="!keyframeOpinionComposerFor(frame).result?.verified"> · 回读校验未完成</template>
                  <p>原文：{{ keyframeOpinionComposerFor(frame).result?.text }}</p>
                </div>
                <div v-if="opinionsForTarget(keyframeOpinionTargetFor(frame)).length" class="storyboard-opinion-list" data-opinion-list>
                  <b>该关键帧已有意见（{{ opinionsForTarget(keyframeOpinionTargetFor(frame)).length }} 条）</b>
                  <article v-for="opinion in opinionsForTarget(keyframeOpinionTargetFor(frame))" :key="opinion.key"
                    class="storyboard-opinion-item" data-opinion-item>
                    <div class="storyboard-opinion-meta">
                      <b>{{ opinion.opinion_code }}</b>
                      <span class="drama-tag">{{ opinion.status_label }}</span>
                      <span class="muted">{{ opinion.location_text }}</span>
                      <span v-if="opinion.created" class="muted">提交时间：{{ opinion.created }}</span>
                      <span v-else class="muted">提交时间未记录</span>
                    </div>
                    <p>{{ opinion.text || '原文未记录' }}</p>
                    <p v-if="opinionRowMeta(opinion)" class="muted">{{ opinionRowMeta(opinion) }}</p>
                  </article>
                </div>
              </div>
            </article>
          </section>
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
                  <span v-if="reviewLabel(p)" class="drama-tag" :class="{ good: field(p, 'review_status') === 'passed' }">{{ reviewLabel(p) }}</span>
                  <span v-if="field(p, 'keyframe_updated')" class="drama-tag">关键帧已更新，是否重新写视频提示词？</span>
                  <span v-if="field(p, 'rerun_suggested')" class="drama-tag">建议重跑：{{ field(p, 'rerun_reason') || '素材已更新' }}</span>
                  <button class="quiet" @click="editPrompt(p)">查看</button>
                  <button v-if="!field(p, 'selected')" @click="selectPrompt(p)">选这条</button>
                  <span v-else class="drama-tag good">已选</span>
                  <button class="quiet" @click="openReview('写提示词', p)">阶段审核</button>
                  <button @click="generatePrompt(p)">生成</button>
                  <button v-if="videoAssetId(p)" class="quiet" @click="openAssetFile(videoAssetId(p))">看视频</button>
                  <button v-if="videoCount(p)" class="quiet" @click="deletePromptVideos(p)">删除视频</button>
                  <button class="quiet" @click="deletePrompt(p)">删除提示词</button>
                </div>
              </div>
              <div v-if="promptRefs(p).length" class="drama-inline" style="margin-top:6px">
                <template v-for="ref in promptRefs(p)" :key="ref.id">
                  <img v-if="['人物参考', '场景', '道具'].includes(field(ref, 'type'))" :src="assetFileUrl(ref.id)" :title="ref.name" style="height:34px;border-radius:5px">
                  <span v-else class="drama-tag">♪ {{ ref.name }}</span>
                </template>
              </div>
              <div v-if="field(p, 'review_status') === 'failed' && field(p, 'review_reason')" class="drama-error" style="margin-top:8px">
                最后检查不通过：{{ field(p, 'review_reason') }}
              </div>
              <div v-else-if="field(p, 'review_partial')" class="muted" style="margin-top:8px">
                部分通过：仍有 {{ (field(p, 'review_failed_calls') || []).length }} 个分段未成功审核，下一轮继续。
              </div>
              <div v-else-if="field(p, 'review_bypassed')" class="muted" style="margin-top:8px">
                {{ bypassLabel(String(field(p, 'review_bypassed'))) }}
              </div>
            </article>
            <div v-if="!prompts.length" class="drama-empty">这一段还没有提示词。</div>
          </div>
          <div class="drama-sub">
            <h4>素材需求 {{ pendingRequests.length ? '· ' + pendingRequests.length + ' 条待处理' : '' }}</h4>
            <p class="muted">素材需求由 MCP Agent 在读到缺失素材时提出；点“响应”可以上传文件，或从已有素材里选一个。</p>
            <div v-for="r in pendingRequests" :key="r.id" class="drama-row">
              <span><strong>{{ field(r, 'name') || field(r, 'need') }} · {{ field(r, 'slot') || '槽位待定' }} · {{ field(r, 'type') }}</strong><small>{{ field(r, 'desc') }}{{ field(r, 'gen_prompt') ? ' · 提示词：' + field(r, 'gen_prompt') : '' }}{{ imageNoLabel(r) ? ' · ' + imageNoLabel(r) : '' }}</small><small>形式：{{ genModeText(r) || '未填' }}{{ field(r, 'main_image') ? ' · 主参考：' + field(r, 'main_image') : '' }}{{ field(r, 'negative_prompt') ? ' · 负面：' + field(r, 'negative_prompt') : '' }}</small></span>
              <span class="drama-actions"><button @click="openRespond(r)">响应</button></span>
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
            <button @click="assetFilterType = '需求'">素材需求 {{ pendingProjectRequests.length }}</button>
            <button @click="modelUploadOpen = true">上传三维模型</button>
            <button class="primary" @click="assetCreateOpen=true">＋ 新建素材</button>
          </div>
        </div>
        <div class="readbox" style="margin-bottom:12px">人物参考的“所属”就是本项目演员/角色列表；场景不设所属，只用可编辑的大类；道具和声音的所属来自角色，自定义声音可以自己改所属。</div>
        <div v-if="assetFilterType !== '需求'" class="drama-inline">
          <input v-model="assetSearch" placeholder="搜索名称、说明或归属" style="width:280px">
          <div class="drama-chips">
            <button v-for="t in ['全部', '人物参考', '场景', '道具', '声音', '三维模型', '需求']" :key="t"
                    class="chip" :class="{ active: (assetFilterType || '全部') === t }"
                    @click="assetFilterType = t === '全部' ? '' : t; assetFilterCat = ''; assetFilterOwner = ''">{{ t }}</button>
          </div>
        </div>
        <div v-else class="drama-inline">
          <div class="drama-chips">
            <button v-for="t in ['全部', '人物参考', '场景', '道具', '声音', '三维模型', '需求']" :key="t"
                    class="chip" :class="{ active: (assetFilterType || '全部') === t }"
                    @click="assetFilterType = t === '全部' ? '' : t; assetFilterCat = ''; assetFilterOwner = ''">{{ t }}</button>
          </div>
        </div>
        <div v-if="assetFilterType !== '需求'" class="drama-inline">
          <span class="muted">分类</span>
          <div class="drama-chips">
            <button v-for="c in ['全部', ...assetFilterCats]" :key="c" class="chip"
                    :class="{ active: (assetFilterCat || '全部') === c }" @click="assetFilterCat = c === '全部' ? '' : c">{{ c }}</button>
          </div>
          <button v-if="assetFilterType === '场景' || !assetFilterType" @click="sceneCatsOpen=true">管理场景大类</button>
        </div>
        <div v-if="assetFilterType !== '场景' && assetFilterType !== '需求'" class="drama-inline">
          <span class="muted">所属</span>
          <div class="drama-chips">
            <button v-for="o in ['全部', ...assetOwners]" :key="o" class="chip"
                    :class="{ active: (assetFilterOwner || '全部') === o }" @click="assetFilterOwner = o === '全部' ? '' : o">{{ o }}</button>
          </div>
        </div>
        <div v-if="assetFilterType === '需求'" class="drama-cards">
          <article v-for="r in pendingProjectRequests" :key="r.id" class="drama-card" @click="openRespond(r)">
            <div class="drama-cardhead">
              <div><h3>{{ field(r, 'name') || field(r, 'need') }}</h3><span class="muted">{{ field(r, 'desc') }}</span></div>
              <span class="drama-tag">{{ field(r, 'type') }}</span>
            </div>
            <div class="drama-meta"><span>{{ field(r, 'slot') || '槽位待定' }} · {{ field(r, 'cat1') || '未分类' }}</span><span>{{ field(r, 'owner') || '无归属' }}</span></div>
            <div v-if="imageNoLabel(r)" class="drama-meta"><span>{{ imageNoLabel(r) }}</span></div>
            <div class="drama-meta"><span>形式：{{ genModeText(r) || '未填' }}</span></div>
            <div v-if="requestMainRefUrl(r)" class="drama-meta"><span>主参考：{{ field(r, 'main_image') }}</span></div>
            <div class="readbox" v-if="field(r, 'gen_prompt')">生成提示词：{{ field(r, 'gen_prompt') }}</div>
            <div class="readbox" v-if="field(r, 'negative_prompt')">负面提示词：{{ field(r, 'negative_prompt') }}</div>
            <div class="readbox" v-if="field(r, 'source_prompt')">基准提示词：{{ field(r, 'source_prompt') }}</div>
            <img v-if="requestImageUrl(r)" :src="requestImageUrl(r)" style="max-width:160px;max-height:110px;border-radius:8px;margin-top:8px">
            <div class="drama-actions" style="margin-top:10px"><button class="primary" @click="openRespond(r)">响应需求</button></div>
          </article>
          <div v-if="!pendingProjectRequests.length" class="drama-empty">当前项目没有待响应需求。</div>
        </div>
        <div v-else class="drama-cards">
          <article v-for="a in filteredAssets" :key="a.id" class="drama-card" @click="openAsset(a)">
            <div class="drama-asset-thumb">
              <img v-if="a.has_file && ['人物参考', '场景', '道具'].includes(a.type)" :src="assetFileUrl(a.id)" alt="素材">
              <audio v-else-if="a.type === '声音' && a.has_file" :src="assetFileUrl(a.id)" controls></audio>
              <span v-else-if="isModelAsset(a)" class="storyboard-model-thumb">三维模型
                <button class="primary" @click.stop="openModelPreview(a)">预览模型</button>
              </span>
              <span v-else>{{ a.type }}</span>
            </div>
            <div class="drama-cardhead">
              <div><h3>{{ a.name }}</h3><span class="muted">{{ a.desc }}</span></div>
              <span class="drama-tag">{{ a.type }}</span>
            </div>
            <div class="drama-meta"><span>{{ a.type === '场景' ? '大类：' + (a.cat1 || '未分类') : '所属：' + (a.owner || '无') }}</span><span>{{ a.cat1 }}</span></div>
            <div class="drama-meta"><span>{{ a.use || '未使用' }}</span><span v-if="field(a, 'image_no')">编号 {{ field(a, 'image_no') }}</span></div>
          </article>
          <div v-if="!filteredAssets.length" class="drama-empty">没有匹配的素材。</div>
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
          <div><h1>规则库</h1><p class="muted">按类型、状态、适用任务和题材分类筛选；最后检查作为独立类型，可再按审核线细分。主要规则默认必读并强制全文，Skill 默认按需参考、列表只给名称和描述。</p></div>
          <button class="primary" @click="openRuleCreate">＋ 新建规则</button>
        </div>
        <div class="drama-chips" style="margin-bottom:6px">
          <span class="muted" style="margin-right:4px">类型</span>
          <button class="chip" :class="{ active: !ruleTypeFilter }" @click="ruleTypeFilter=''">全部</button>
          <button class="chip" :class="{ active: ruleTypeFilter === 'main' }" @click="ruleTypeFilter='main'">主要规则</button>
          <button class="chip" :class="{ active: ruleTypeFilter === 'skill' }" @click="ruleTypeFilter='skill'">Skill</button>
          <button class="chip" :class="{ active: ruleTypeFilter === 'review' }" @click="ruleTypeFilter='review'">最后检查</button>
        </div>
        <div class="drama-chips" style="margin-bottom:6px">
          <span class="muted" style="margin-right:4px">状态</span>
          <button class="chip" :class="{ active: ruleStatusFilter === 'enabled' }" @click="ruleStatusFilter='enabled'">启用</button>
          <button class="chip" :class="{ active: ruleStatusFilter === 'disabled' }" @click="ruleStatusFilter='disabled'">停用</button>
          <button class="chip" :class="{ active: !ruleStatusFilter }" @click="ruleStatusFilter=''">全部</button>
        </div>
        <div class="drama-chips" style="margin-bottom:6px">
          <span class="muted" style="margin-right:4px">适用任务</span>
          <button class="chip" :class="{ active: !ruleTaskFilter }" @click="ruleTaskFilter=''">全部</button>
          <button v-for="task in TASK_OPTIONS" :key="task"
                  class="chip" :class="{ active: ruleTaskFilter === task }"
                  @click="ruleTaskFilter=task">{{ task }}</button>
        </div>
        <div v-if="ruleTypeFilter === 'review'" class="drama-chips" style="margin-bottom:6px">
          <span class="muted" style="margin-right:4px">审核线</span>
          <button class="chip" :class="{ active: !ruleLineFilter }" @click="ruleLineFilter=''">全部</button>
          <button v-for="item in LINE_FILTER_OPTIONS" :key="item.value" class="chip"
                  :class="{ active: ruleLineFilter === item.value }"
                  @click="ruleLineFilter=item.value">{{ item.label }}</button>
        </div>
        <div class="drama-chips" style="margin-bottom:10px">
          <span class="muted" style="margin-right:4px">题材分类</span>
          <button class="chip" :class="{ active: !ruleCategoryFilter }" @click="ruleCategoryFilter=''">全部分类</button>
          <button class="chip" :class="{ active: ruleCategoryFilter === '__general__' }"
                  @click="ruleCategoryFilter='__general__'">通用（{{ generalRuleCount }}）</button>
          <button v-for="item in categoryOptions" :key="item.value" class="chip"
                  :class="{ active: ruleCategoryFilter === item.value }"
                  :title="item.names.join('、')"
                  @click="ruleCategoryFilter=item.value">{{ item.value }}（{{ categoryRuleCounts[item.value] || 0 }}）</button>
          <button class="chip" :class="{ active: ruleCategoryFilter === '__pending__' }"
                  @click="ruleCategoryFilter='__pending__'">待迁移确认</button>
        </div>
        <div class="drama-tablewrap">
            <table>
              <thead><tr><th>规则</th><th>类型</th><th>适用题材分类</th><th>适用任务</th><th>读取时机</th><th>读取方式</th><th>版本</th><th>状态</th><th></th></tr></thead>
              <tbody>
                <tr v-for="k in filteredRuleKnowledge" :key="k.id" class="row" :class="{ disabled: ruleDisabled(k) }" @click="openKnowledge(k)">
                  <td><strong>{{ k.title }}</strong><span v-if="field(k,'parent_skill_id')" class="muted"> · 子技能</span><br><span class="muted">{{ short(field(k, 'type') === 'skill' ? skillDescription(k) : field(k, 'body'), 60) }}</span></td>
                  <td>{{ ruleKindLabel(k) }}<span v-if="ruleKind(k) !== 'main'" class="muted"> · {{ lineLabel(ruleLine(k)) }}</span></td>
                  <td :class="{ 'error-text': field(k, 'migration_pending') }">{{ ruleScopeLabel(k) }}</td>
                  <td>{{ ruleTaskLabel(k) }}</td>
                  <td>{{ field(k, 'type') === 'skill' ? '默认按需参考' : (field(k, 'timing') || '未设置') }}</td>
                  <td>{{ field(k, 'type') === 'skill' ? '默认摘要' : readLabel(field(k, 'read')) }}</td>
                  <td>v{{ field(k, 'revision') || 1 }}</td>
                  <td><span v-if="field(k, 'type') === 'skill'" class="drama-tag">{{ skillStatusLabel(field(k, 'skill_status')) }}</span>
                      <span v-else class="drama-tag" :class="{ good: field(k, 'enabled') !== false }">{{ field(k, 'enabled') === false ? '已停用' : '启用' }}</span></td>
                  <td><button class="quiet" @click.stop="toggleKnowledge(k)">{{ field(k, 'enabled') === false ? '启用' : '停用' }}</button>
                      <button class="quiet" @click.stop="openKnowledge(k)">查看 →</button></td>
                </tr>
              </tbody>
            </table>
            <div v-if="!filteredRuleKnowledge.length" class="drama-empty">没有匹配的规则。</div>
          </div>
        <details class="drama-sub">
          <summary>＋ 新建规则</summary>
          <div class="drama-inline">
            <input v-model="knowledgeTitle" placeholder="规则标题">
            <select v-model="knowledgeType"><option value="main">主要规则</option><option value="skill">Skill</option><option value="review">最后检查</option></select>
            <input v-if="knowledgeType==='skill'" v-model="knowledgeSkillId" placeholder="技能编号（留空自动生成）">
            <select v-if="knowledgeType==='skill'" v-model="knowledgeParentSkillId"><option value="">无父级（主 Skill）</option><option v-for="item in skillParentOptions" :key="item.id" :value="field(item,'skill_id')">{{ item.title }}</option></select>
            <select v-if="knowledgeType==='skill'" v-model="knowledgeSkillStatus"><option value="enabled">启用</option><option value="draft">草稿</option><option value="disabled">停用</option></select>
            <select v-if="knowledgeType==='skill'" v-model="knowledgeLine"><option value="rule">规则线</option><option value="suggestion">建议线</option><option value="both">两线</option></select>
            <input v-if="knowledgeType==='skill'" v-model="knowledgeKeywords" placeholder="关键词（顿号或逗号分隔）">
            <template v-if="knowledgeType!=='skill'">
              <select v-model="knowledgeTiming"><option>创作前必读</option><option>执行前必读</option><option>按需参考</option><option>交付前检查</option></select>
              <span class="info-tip" tabindex="0" aria-label="读取时机说明">
                <span class="info-mark">i</span>
                <span class="info-pop">
                  <strong>读取时机</strong>
                  <span v-for="item in TIMING_HELP" :key="item[0]"><b>{{ item[0] }}</b>：{{ item[1] }}</span>
                </span>
              </span>
              <select v-model="knowledgeRead"><option v-for="item in READ_OPTIONS" :key="item[0]" :value="item[0]">{{ item[1] }}</option></select>
            </template>
            <span v-else class="muted">Skill 默认：按需参考、摘要</span>
            <input v-model.number="knowledgePriority" type="number" min="1" max="5" style="width:70px" title="优先级">
          </div>
          <div v-if="knowledgeType==='review'" class="drama-inline">
            <strong>适用任务（可多选）</strong>
            <label v-for="stage in REVIEW_STAGE_OPTIONS" :key="stage" class="check muted">
              <input type="checkbox" :value="stage" v-model="knowledgeReviewStages"> {{ stage }}
            </label>
          </div>
          <div v-else class="drama-inline">
            <strong>适用任务</strong>
            <label v-for="task in TASK_OPTIONS" :key="task" class="check muted"><input type="checkbox" :value="task" v-model="knowledgeTaskSelection"> {{ task }}</label>
          </div>
          <div v-if="knowledgeType==='review'" class="drama-inline">
            <strong>审核线</strong>
            <select v-model="knowledgeLine">
              <option value="rule">规则线</option>
              <option value="suggestion">建议线</option>
            </select>
            <span class="muted">规则线含基础问题审核；建议线为表演提升审核</span>
          </div>
          <div v-if="knowledgeType==='skill'" class="drama-inline">
            <strong>适用阶段</strong>
            <label v-for="stage in WORK_STAGE_OPTIONS" :key="stage" class="check muted">
              <input type="checkbox" :value="stage" v-model="knowledgeStageScope"> {{ stage }}
            </label>
          </div>
          <div class="drama-inline">
            <strong>适用题材分类</strong>
            <label class="check muted"><input type="radio" value="general" v-model="knowledgeScopeMode"> 通用</label>
            <label class="check muted"><input type="radio" value="categories" v-model="knowledgeScopeMode"> 指定分类</label>
            <template v-if="knowledgeScopeMode==='categories'">
              <label v-for="item in categoryOptions" :key="item.value" class="check muted" :title="item.names.join('、')">
                <input type="checkbox" :value="item.value" v-model="knowledgeCategories"> {{ item.value }}（{{ item.names.length }}）
              </label>
              <span v-if="!categoryOptions.length" class="muted">先在项目设置填写风格与题材。</span>
            </template>
          </div>
          <div class="drama-inline">
            <input v-model="knowledgeBody" placeholder="正文" style="flex:1">
            <button :disabled="busy" @click="createKnowledgeFull">保存规则</button>
          </div>
        </details>
      </section>

      <section v-if="module==='knowledge' && knowledgeTab==='reference'" class="drama-panel ref-page">
        <button class="quiet" @click="knowledgeTab='landing'">← 知识库</button>
        <div class="drama-heading">
          <div>
            <h1>参考资料</h1>
            <p class="muted">抓取 B 站字幕、查阅原文、整理总结。左边挑内容，右边读和改；抓取放在独立抽屉里，不打断阅读。</p>
          </div>
          <div class="drama-actions">
            <span class="muted">原始字幕 {{ refSources.length }} 篇 · 总结 {{ refSummaries.length }} 篇</span>
            <button class="primary" @click="refPanelOpen = true">
              抓取字幕<span v-if="refRunningCount"> · {{ refRunningCount }} 个进行中</span>
            </button>
            <button :disabled="busy" @click="loadReference">刷新</button>
          </div>
        </div>

        <div class="ref-toolbar">
          <nav class="drama-tabs">
            <button :class="{ active: refModeTab === 'raw' }" @click="refModeTab = 'raw'">原始字幕 {{ refSources.length }}</button>
            <button :class="{ active: refModeTab === 'docs' }" @click="refModeTab = 'docs'">总结文档 {{ refSummaries.length }}</button>
          </nav>
          <div class="ref-toolbar-right">
            <input v-model="refLibrarySearch" :placeholder="refModeTab === 'raw' ? '搜索标题或 UP 主' : '搜索总结标题'">
            <label v-if="project" class="ref-check">
              <input v-model="refProjectOnly" type="checkbox" @change="loadReferenceFiltered"> 只看本项目已绑定
            </label>
          </div>
        </div>

        <div class="ref-layout">
          <div class="ref-list">
            <template v-if="refModeTab === 'raw'">
              <div v-for="item in refVisibleSources" :key="item.id" class="drama-row"
                   :class="{ active: refDetail?.id === item.id }" @click="openRefEpisode(item)">
                <span>
                  <strong>{{ item.title }}<span v-if="refNewIds.includes(item.id)" class="ref-badge ok">新</span></strong>
                  <small>{{ item.source?.up_name || item.source?.title || item.source?.bvid || '来源' }} · {{ item.segments }} 段<span v-if="formatRefTime(item.created)"> · {{ formatRefTime(item.created) }}</span></small>
                </span>
              </div>
              <div v-if="!refVisibleSources.length" class="drama-empty">
                {{ refLibrarySearch ? '没有匹配的字幕。' : '还没有原始字幕。点右上角“抓取字幕”从 B 站导入。' }}
              </div>
            </template>
            <template v-else>
              <div v-for="item in refVisibleSummaries" :key="item.id" class="drama-row"
                   :class="{ active: refDetail?.id === item.id }" @click="openRefEpisode(item)">
                <span>
                  <strong>{{ item.title }}</strong>
                  <small>{{ item.type }} · 来源 {{ (item.source_refs || []).length }} 条</small>
                </span>
                <button class="quiet" @click.stop="deleteSummary(item)">删除</button>
              </div>
              <div v-if="!refVisibleSummaries.length" class="drama-empty">
                {{ refLibrarySearch ? '没有匹配的总结。' : '还没有总结文档。打开一篇原始字幕，在右侧即可新建。' }}
              </div>
            </template>
          </div>
          <div class="ref-detail-col">
          <div v-if="refDetail" class="ref-reader">
          <h4 class="ref-reader-title">{{ refDetail.title }}</h4>
          <p class="muted">
            <span v-if="refDetail.source?.up_name">UP 主 {{ refDetail.source.up_name }} · </span>
            <a v-if="refDetail.source?.url" :href="refDetail.source.url" target="_blank">打开原视频</a>
            <span v-if="refDetailIsSubtitle"> · {{ (refDetail.segments || []).length }} 句</span>
          </p>
          <div v-if="refDetailIsSubtitle" class="drama-inline">
            <span class="muted">点击任意一句，可把该时间段和短引用加进下方的新总结。</span>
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
          <div v-else class="ref-empty-detail">
            <strong>从左侧选择一篇字幕</strong>
            <p>可以查看时间轴、搜索原句、导出文件，或把选中的句子整理成总结。</p>
          </div>
          </div>
        </div>
      </section>

      <template v-if="refPanelOpen && module==='knowledge' && knowledgeTab==='reference'">
        <div class="ref-drawer-mask" @click="refPanelOpen = false"></div>
        <aside class="ref-drawer">
          <header class="ref-drawer-head">
            <div>
              <h2>抓取字幕</h2>
              <p>从 B 站导入新字幕；抓取进度和记录也在这里查看。</p>
            </div>
            <button class="quiet" @click="refPanelOpen = false">关闭</button>
          </header>
          <div class="ref-drawer-body">
            <div class="ref-block">
              <h3>
                B 站登录
                <span class="ref-badge" :class="refCookieLogin === true ? 'ok' : (refCookieLogin === false ? 'bad' : '')">
                  {{ refCookieLogin === true ? '登录有效' : (refCookieConfigured ? '已保存 · 未验证' : '未保存') }}
                </span>
              </h3>
              <div class="ref-cookie-row">
                <div class="ref-secret">
                  <input v-model="refCookie" :type="refShowCookie ? 'text' : 'password'"
                         placeholder="SESSDATA=...; bili_jct=...（粘贴整段 Cookie）">
                  <button class="quiet" @click="refShowCookie = !refShowCookie">{{ refShowCookie ? '隐藏' : '显示' }}</button>
                </div>
                <button class="primary" :disabled="busy || !refCookie.trim()" @click="saveAndVerifyCookie">保存并验证</button>
                <button v-if="refCookieConfigured" :disabled="busy" @click="verifyRefCookie">重新验证</button>
                <button v-if="refCookieConfigured" class="quiet" :disabled="busy" @click="clearRefCookie">清除</button>
              </div>
              <p v-if="refCookieLogin === false" class="drama-error">{{ refCookieMessage || 'B 站返回未登录，请重新复制 Cookie' }}</p>
              <p v-else-if="refCookieMessage" class="drama-notice">{{ refCookieMessage }}</p>
              <details class="ref-help">
                <summary>怎么拿到 Cookie？</summary>
                <p>在电脑浏览器登录 B 站 → 按 F12 → 打开 Network 面板 → 刷新任意一个 bilibili.com 页面 → 找到请求头里的 Cookie，整段复制过来。至少要包含 SESSDATA。</p>
              </details>
            </div>

            <div class="ref-block">
              <h3>抓取内容</h3>
              <div class="ref-modes">
                <button :class="{ active: refMode === 'single' }" @click="refMode = 'single'">单集</button>
                <button :class="{ active: refMode === 'season' }" @click="refMode = 'season'">合集</button>
                <button :class="{ active: refMode === 'up' }" @click="refMode = 'up'">UP 主</button>
              </div>
              <div class="ref-form">
                <label class="ref-field ref-field-wide">
                  <span>{{ refMode === 'up' ? 'UP 主 UID 或空间链接' : '视频 / 合集链接或 BV 号' }}</span>
                  <input v-model="refTarget"
                         :placeholder="refMode === 'up' ? '例如 123456 或 space.bilibili.com/123456' : '例如 https://www.bilibili.com/video/BV... 或 BV...'">
                </label>
                <label v-if="refMode !== 'single'" class="ref-field">
                  <span>{{ refMode === 'up' ? '最多抓取条数' : '抓取集数' }}</span>
                  <input v-model.number="refCount" type="number" min="1" :max="refMode === 'up' ? 100 : undefined">
                </label>
                <label v-if="refMode === 'season'" class="ref-field">
                  <span>从第几集开始</span>
                  <input v-model.number="refStart" type="number" min="1">
                </label>
                <label v-if="refMode === 'up'" class="ref-check ref-field-wide">
                  <input v-model="refListOnly" type="checkbox"> 只列出投稿，先不抓字幕
                </label>
              </div>
              <div class="drama-actions ref-submit">
                <button class="primary" :disabled="busy || !refTarget.trim()" @click="startReference">开始抓取</button>
                <button v-if="refMode === 'up'" :disabled="busy || !refTarget.trim()" @click="listUpVideos">先看投稿列表</button>
                <span class="muted">
                  {{ refMode === 'single' ? '单集只抓 1 条。' : (refMode === 'season' ? '按合集顺序抓取。' : '按发布时间抓取。') }}
                </span>
              </div>
              <div v-if="refUpVideos.length" class="ref-up">
                <h4>UP 主投稿（勾选后抓取）</h4>
                <label v-for="video in refUpVideos" :key="video.bvid" class="ref-up-row">
                  <input type="checkbox" :value="video.bvid" :checked="refUpChecked.includes(video.bvid)" @change="toggleRef(video.bvid, refUpChecked)">
                  <span>{{ video.title }}</span>
                  <small>{{ video.bvid }} · {{ video.length }}</small>
                </label>
                <button class="primary" :disabled="busy || !refUpChecked.length" @click="fetchSelectedUp">抓取勾选的 {{ refUpChecked.length }} 条</button>
              </div>
            </div>

            <div class="ref-block">
              <h3>抓取记录 <small>{{ refTasks.length }} 条</small></h3>
              <div v-if="!refTasks.length" class="drama-empty">还没有抓取记录。</div>
              <article v-for="task in refTasks" :key="task.id" class="ref-task">
                <div class="ref-task-head">
                  <div class="ref-task-title">
                    <strong>{{ humanRefMode(task.mode) }} · {{ niceRefTarget(task) }}</strong>
                    <small>{{ formatRefTime(task.created) }}<span v-if="formatRefTime(task.created)"> · </span>进度 {{ task.done }}/{{ task.total || '—' }}{{ task.list_only ? ' · 只列投稿' : '' }}</small>
                  </div>
                  <span class="ref-badge" :class="statusTone(task.status)">{{ statusLabel(task.status) }}</span>
                </div>
                <p v-if="task.error" class="drama-error">{{ task.error }}</p>
                <template v-if="task.list_only && (task.videos || []).length">
                  <p class="muted">已列出 {{ (task.videos || []).length }} 条投稿，勾选后抓取：</p>
                  <label v-for="video in task.videos" :key="video.bvid" class="ref-up-row">
                    <input type="checkbox" :value="video.bvid" :checked="(refTaskChecked[task.id] || []).includes(video.bvid)" @change="toggleTaskBvid(task.id, video.bvid)">
                    <span>{{ video.title }}</span>
                    <small>{{ video.bvid }}{{ video.length ? ' · ' + video.length : '' }}</small>
                  </label>
                  <button class="primary" :disabled="busy || !(refTaskChecked[task.id] || []).length" @click="fetchTaskSelected(task)">
                    抓取勾选的 {{ (refTaskChecked[task.id] || []).length }} 条
                  </button>
                </template>
                <div v-else-if="(task.items || []).length" class="ref-items">
                  <div v-for="item in task.items" :key="item.bvid" class="ref-item">
                    <span class="ref-badge" :class="statusTone(item.status)">{{ statusLabel(item.status) }}</span>
                    <span class="ref-item-main">
                      <strong>{{ item.title || item.bvid }}</strong>
                      <small>{{ item.bvid }}{{ item.segments ? ' · ' + item.segments + ' 段' : '' }}{{ item.reason ? ' · ' + item.reason : '' }}</small>
                    </span>
                    <button v-if="item.document_id" class="quiet" @click="openRefItemById(item.document_id)">打开</button>
                    <button v-else-if="item.status !== 'skipped'" class="quiet" :disabled="busy" @click="retryTaskItem(task, item)">重试</button>
                  </div>
                </div>
                <p v-else-if="task.status === 'completed'" class="muted">没有抓到新字幕：目标里没有未抓取的内容。</p>
                <p v-else-if="task.status === 'queued'" class="muted">排队中，前面还有任务时会稍等。</p>
                <p v-else class="muted">正在读取视频信息，结果会自动更新…</p>
              </article>
            </div>
          </div>
        </aside>
      </template>

      <section v-if="module==='feedback'" class="drama-panel">
        <DramaFeedback :api="api" />
      </section>

      <section v-if="module==='integration'" class="drama-panel">
        <div class="drama-heading">
          <div><h1>剧情剪辑</h1><p class="muted">平台内完成粗剪定稿：初始化带入分镜视频与规划音频，占位与增量同步保留时间结构，导出剪映精修。</p></div>
          <div class="drama-actions">
            <select :value="episodeId" @change="onModuleEpisodeChange">
              <option value="">选择集</option>
              <option v-for="item in episodes" :key="item.id" :value="item.id">第{{ String(item.no).padStart(2, '0') }}集 · {{ item.title }}</option>
            </select>
            <button v-if="project" :disabled="busy" @click="refreshAll">刷新</button>
          </div>
        </div>
        <DramaEdit v-if="episodeId" :api="api" :episode-id="episodeId" />
        <div v-else class="drama-empty">请先选择项目和集。</div>
      </section>

    <div v-if="editingDoc" class="drama-modal">
      <div class="drama-modal-card drama-modal-doc">
        <header><div><small>{{ typeLabel(field(editingDoc, 'type')) }}</small><h2>{{ editingDoc.title }}</h2></div><button @click="editingDoc=null">✕</button></header>
        <div class="modal-scroll">
        <div class="readbox" style="margin-bottom:10px">
          <div class="drama-inline" style="flex-wrap:wrap;margin-bottom:8px">
            <span class="muted">归属</span>
            <label class="check"><input type="radio" value="episode" v-model="docScopeEdit"> 集内</label>
            <label class="check"><input type="radio" value="project" v-model="docScopeEdit"> 项目全局</label>
            <select v-if="docScopeEdit === 'episode'" v-model="docScopeEpisodeEdit">
              <option value="">选择集</option>
              <option v-for="item in episodes" :key="item.id" :value="item.id">
                第{{ String(item.no || 0).padStart(2, '0') }}集 · {{ item.title }}
              </option>
            </select>
            <button class="quiet" :disabled="busy" @click="saveDocScope">保存归属</button>
          </div>
          <div class="drama-inline" style="flex-wrap:wrap">
            <label v-if="docScopeEdit === 'project'" class="check"><input type="checkbox" v-model="editingDoc.required_reading">项目必读资料</label>
            <span class="muted">适用阶段</span>
            <label v-for="item in WORK_STAGE_OPTIONS" :key="item" class="check muted">
              <input type="checkbox" :value="item" v-model="editingDoc.applies_to"> {{ item }}
            </label>
            <label>从第<input v-model.number="editingDoc.episode_from" type="number" min="1" style="width:64px">集</label>
            <label>到第<input v-model.number="editingDoc.episode_to" type="number" min="1" style="width:64px">集</label>
            <button class="quiet" :disabled="busy" @click="saveDocMeta({
              required_reading: !!editingDoc.required_reading,
              applies_to: editingDoc.applies_to || [],
              episode_from: editingDoc.episode_from || null,
              episode_to: editingDoc.episode_to || null,
            })">保存交接设置</button>
          </div>
          <p class="muted" style="margin:6px 0 0">项目必读资料会由审核服务自动装入资料包，不依赖创作 Agent 是否再次读取；未填写阶段表示所有阶段适用。集范围只对项目全局文档的跨集必读生效。</p>
        </div>
        <div class="drama-split">
          <div class="doc-pane">
            <div class="drama-tabs doc-tabs">
              <template v-if="docStructured">
                <button :class="{active:docView==='structured'}" @click="docView='structured'">结构化预览</button>
                <button :class="{active:docView==='json'}" @click="docView='json'">JSON 源文</button>
                <button :class="{active:docView==='edit'}" @click="docView='edit'">编辑</button>
              </template>
              <template v-else>
                <button :class="{active:docView==='preview'}" @click="docView='preview'">预览</button>
                <button :class="{active:docView==='edit'}" @click="docView='edit'">编辑</button>
              </template>
            </div>
            <div v-if="docView==='structured' && docStructured" class="doc-structured">
              <div v-if="docParsed.prefix" class="doc-wrapper-note">{{ docParsed.prefix }}</div>
              <StructuredDoc :data="docParsed.data" :doc-type="field(editingDoc, 'type')" />
              <div v-if="docParsed.suffix" class="doc-wrapper-note">{{ docParsed.suffix }}</div>
            </div>
            <pre v-else-if="docView==='json' && docStructured" class="json-source">{{ docJsonText }}</pre>
            <div v-else-if="docView==='preview'" class="md-preview" v-html="renderMarkdown(docDraft)"></div>
            <label v-else>当前草稿<textarea v-model="docDraft" rows="12"></textarea></label>
          </div>
          <div class="version-pane">
            <h4>历史版本</h4>
            <div v-for="v in docVersions" :key="v.v" class="drama-row">
              <span><strong>v{{ v.v }}</strong><small>{{ versionDate(v.time) }} · {{ v.body ? docSummary(v.body, 40) : '空' }}</small></span>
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
          <div>
            <label>完整提示词<textarea v-model="promptDraft" rows="14"></textarea></label>
            <div v-if="promptDraft.trim()" class="prompt-ref-preview-box">
              <small class="muted">引用位置预览</small>
              <div class="prompt-ref-preview" v-html="promptPreviewHtml(promptDraft, editingPrompt)"></div>
            </div>
          </div>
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
        <header><div><small>知识库 · {{ ruleKindLabel(editingKnowledge) }}</small><h2>{{ editingKnowledge.title }}</h2></div><button @click="editingKnowledge=null">✕</button></header>
        <div class="modal-scroll">
        <div class="drama-grid">
          <label>标题<input v-model="knowledgeEdit.title"></label>
          <label>类型<select v-model="knowledgeEditType"><option value="main">主要规则</option><option value="skill">Skill</option><option value="review">最后检查</option></select></label>
          <label v-if="knowledgeEditType==='review'">审核线<select v-model="knowledgeEdit.line"><option value="rule">规则线</option><option value="suggestion">建议线</option></select></label>
          <label v-if="knowledgeEditType==='skill'">技能编号<input v-model="knowledgeEdit.skill_id" placeholder="例如 short-drama-h3-prompt"></label>
          <label v-if="knowledgeEditType==='skill'">父级 Skill<select v-model="knowledgeEdit.parent_skill_id"><option value="">无（主 Skill）</option><option v-for="item in skillParentOptions" :key="item.id" :value="field(item,'skill_id')">{{ item.title }}</option></select></label>
          <label v-if="knowledgeEditType==='skill'">状态<select v-model="knowledgeEdit.skill_status"><option value="enabled">启用</option><option value="draft">草稿</option><option value="disabled">停用</option></select></label>
          <label v-if="knowledgeEditType==='skill'">适用线<select v-model="knowledgeEdit.line"><option value="rule">规则线</option><option value="suggestion">建议线</option><option value="both">两线</option></select></label>
          <label v-if="knowledgeEditType==='skill'">关键词<input v-model="knowledgeEdit.keywords" placeholder="用顿号或逗号分隔"></label>
          <label v-if="knowledgeEditType==='skill' && knowledgeEdit.group_iteration > 1">组合迭代<output>第 {{ knowledgeEdit.group_iteration }} 次</output></label>
        </div>
        <div v-if="knowledgeEditType==='skill'" class="drama-inline">
          <strong>适用阶段</strong>
          <label v-for="stage in WORK_STAGE_OPTIONS" :key="stage" class="check muted">
            <input type="checkbox" :value="stage" v-model="knowledgeEdit.stage_scope"> {{ stage }}
          </label>
        </div>
          <template v-if="knowledgeEditType!=='skill'">
            <label><span class="field-head">读取时机<span class="info-tip" tabindex="0" aria-label="读取时机说明"><span class="info-mark">i</span><span class="info-pop"><strong>读取时机</strong><span v-for="item in TIMING_HELP" :key="item[0]"><b>{{ item[0] }}</b>：{{ item[1] }}</span></span></span></span><select v-model="knowledgeEdit.timing"><option>创作前必读</option><option>执行前必读</option><option>按需参考</option><option>交付前检查</option></select></label>
            <label>读取方式<select v-model="knowledgeEdit.read"><option v-for="item in READ_OPTIONS" :key="item[0]" :value="item[0]">{{ item[1] }}</option></select></label>
          </template>
          <label v-else>读取设置<output>默认：按需参考、摘要</output></label>
          <label>优先级<input v-model.number="knowledgeEdit.priority" type="number" min="1" max="5"></label>
        <div v-if="knowledgeEditType==='review'" class="drama-inline">
          <strong>适用任务（可多选）</strong>
          <label v-for="stage in REVIEW_STAGE_OPTIONS" :key="stage" class="check muted">
            <input type="checkbox" :value="stage" v-model="knowledgeEdit.review_stages"> {{ stage }}
          </label>
        </div>
        <div v-else class="drama-inline">
          <strong>适用任务</strong>
          <label v-for="task in TASK_OPTIONS" :key="task" class="check muted">
            <input type="checkbox" :value="task" v-model="knowledgeEdit.tasks"> {{ task }}
          </label>
        </div>
        <div v-if="knowledgeEdit.migration_pending" class="drama-error" style="margin:6px 0">
          旧的项目范围存在缺失分类或异常关联，已标为“待迁移确认”。请明确选择题材分类后保存；不会自动转通用。
        </div>
        <div class="drama-inline">
          <strong>适用题材分类</strong>
          <label class="check muted"><input type="radio" value="general" v-model="knowledgeEdit.scope_mode"> 通用</label>
          <label class="check muted"><input type="radio" value="categories" v-model="knowledgeEdit.scope_mode"> 指定分类</label>
          <template v-if="knowledgeEdit.scope_mode==='categories'">
            <label v-for="item in categoryOptions" :key="item.value" class="check muted" :title="item.names.join('、')">
              <input type="checkbox" :value="item.value" v-model="knowledgeEdit.categories"> {{ item.value }}（{{ item.names.length }}）
            </label>
            <span v-if="!categoryOptions.length" class="muted">先在项目设置填写风格与题材。</span>
          </template>
        </div>
        <div v-if="knowledgeSegments.chips.length || knowledgeSegments.issues.length" class="drama-inline knowledge-segments">
          <strong>分段</strong>
          <button v-for="chip in knowledgeSegments.chips" :key="chip.label" class="quiet"
            @click="jumpToSegment(chip)">{{ chip.title }}</button>
          <span v-if="knowledgeSegments.issues.length" class="drama-error">{{ knowledgeSegments.issues.join('；') }}</span>
        </div>
        <div class="drama-split">
          <div class="doc-pane">
            <div class="drama-tabs doc-tabs">
              <button :class="{active:knowledgeView==='preview'}" @click="knowledgeView='preview'">预览</button>
              <button :class="{active:knowledgeView==='edit'}" @click="knowledgeView='edit'">编辑</button>
            </div>
            <div v-if="knowledgeView==='preview'" ref="knowledgePreview" class="md-preview" v-html="renderMarkdown(knowledgeDraft)"></div>
            <label v-else>{{ knowledgeEdit.type==='skill' ? '主文档（SKILL.md）' : '正文' }}<textarea v-model="knowledgeDraft" ref="knowledgeTextarea" rows="14"></textarea></label>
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
        <div v-if="knowledgeEdit.type==='skill'" class="skill-files">
          <div class="skill-files-head">
            <strong>附属文件（{{ knowledgeFiles.length }}）</strong>
            <button class="quiet" :disabled="busy" @click="startAddKnowledgeFile">＋ 新增附件</button>
          </div>
          <div class="muted">主文档是上面的正文；这里维护 references 等附属文本，保存时和正文一起写入同一个历史版本。</div>
          <div v-for="(file, index) in knowledgeFiles" :key="file.name" class="drama-row">
            <span><strong>{{ file.name }}</strong><small>{{ (file.content || '').length }} 字</small></span>
            <span class="drama-actions">
              <button @click="openKnowledgeFile(index, true)">查看</button>
              <button @click="openKnowledgeFile(index, false)">编辑</button>
              <button class="danger" :disabled="busy" @click="removeKnowledgeFile(index)">删除</button>
            </span>
          </div>
          <div v-if="!knowledgeFiles.length && !knowledgeFileAdding" class="muted">还没有附属文件，技能只能读取主文档。</div>
          <div v-if="knowledgeFileOpen>=0" class="skill-file-editor">
            <div class="skill-files-head">
              <strong>{{ knowledgeFiles[knowledgeFileOpen]?.name }}</strong>
              <span class="drama-actions">
                <button v-if="knowledgeFileReadonly" @click="knowledgeFileReadonly=false">修改</button>
                <button v-else @click="knowledgeFileReadonly=true">预览</button>
                <button @click="knowledgeFileOpen=-1">收起</button>
              </span>
            </div>
            <div v-if="knowledgeFileReadonly" class="md-preview compact flush" v-html="renderMarkdown(knowledgeFiles[knowledgeFileOpen]?.content || '')"></div>
            <textarea v-else v-model="knowledgeFiles[knowledgeFileOpen].content" rows="10"></textarea>
          </div>
          <div v-if="knowledgeFileAdding" class="skill-file-editor">
            <div class="drama-grid">
              <label>文件路径<input v-model="knowledgeFileName" placeholder="references/xxx.md"></label>
              <label>从本地填充<input type="file" accept=".md,.txt" @change="pickKnowledgeFile"></label>
            </div>
            <label>文件内容<textarea v-model="knowledgeFileContent" rows="8"></textarea></label>
            <p v-if="knowledgeFileError" class="drama-error">{{ knowledgeFileError }}</p>
            <div class="drama-actions">
              <button @click="cancelAddKnowledgeFile">取消</button>
              <button class="primary" :disabled="busy" @click="addKnowledgeFile">加入附件</button>
            </div>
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
        <div class="readbox" style="margin-bottom:12px">
          <div v-if="editingAsset.knowledge_references?.length" class="drama-actions">
            <b>项目资源</b><button v-for="r in editingAsset.knowledge_references" :key="r.state_id+r.code"
              type="button" class="quiet" @click="jumpKnowledge(r)">{{r.name}} · {{r.purpose}} · {{r.episode_id?'第 '+episodes.find(e=>e.id===r.episode_id)?.no+' 集末':'初始'}}</button>
          </div>
          <div class="muted">当前文件：{{ editingAsset.input_name || (editingAsset.has_file ? '已上传' : '还没有文件') }}</div>
          <img v-if="editingAsset.has_file && !editingAssetIsAudio" :src="editingAssetFileUrl"
               alt="素材预览" style="max-width:320px;max-height:240px;border-radius:8px">
          <audio v-else-if="editingAsset.has_file" :src="editingAssetFileUrl" controls></audio>
          <div class="drama-inline" style="margin-top:8px">
            <button type="button" :disabled="busy" @click="assetFileInput?.click()">{{ editingAssetIsAudio ? '重新上传音频' : '重新上传图片' }}</button>
            <span class="muted">替换后素材编号和引用关系不变，引用它的提示词和角色会使用新文件。</span>
          </div>
          <input ref="assetFileInput" type="file" :accept="editingAssetIsAudio ? '.wav,.mp3' : '.png,.jpg,.jpeg'"
                 hidden @change="replaceAssetFile">
        </div>
        <label>文字说明<textarea v-model="assetDraft" rows="10"></textarea></label>
        <div class="drama-grid">
          <label>图片编号<input v-model="assetEditNo" maxlength="20" placeholder="任意不超过 20 字符；留空不填"></label>
        </div>
        <label>生成依赖<textarea v-model="assetEditDepends" rows="3" placeholder="选填；每行一条「编号 关系」，如 pic-1 同机位变体"></textarea></label>
        <div v-if="!editingAssetIsAudio" class="drama-grid">
          <label>主参考图<select v-model="assetEditMainRef">
            <option value="">不指定主参考图</option>
            <option v-for="(o, i) in imageRefOptions" :key="'em-' + o.no + '-' + i" :value="o.no">{{ o.no }} · {{ o.name }}</option>
          </select></label>
        </div>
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
          <label>归到<select v-model="docScope"><option value="episode" :disabled="!episodeId">本集文档</option><option value="project">项目文档</option></select></label>
          <label>类型<select v-model="docType"><option value="script">改编剧本</option><option value="director_design">导演设计</option><option value="storyboard">分镜稿</option><option value="handover">前集交接</option><option value="setting">人设</option><option value="character">角色人设</option><option value="world">世界观</option><option value="plot_plan">剧情规划</option><option value="operations">运营</option><option value="decision">决策记录</option><option value="research">调研</option><option value="director_analysis">导演分析稿</option></select></label>
        </div>
        <p v-if="!episodeId" class="muted">还没有当前集，只能创建项目文档。</p>
        <p v-else-if="docScope === 'project' && FLOW_TYPES.includes(docType)" class="muted">项目全局文档不能作为本集创作候选，只能作为参考资料。</p>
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
          <label>画面风格<select v-model="projectDraft.image_style"><option value="realistic">写实</option><option value="render3d">3D 建模（3D 动画渲染质感）</option></select></label>
        </div>
        <p class="muted">使用相同风格与题材的项目会共享对应题材分类的规则；留空时只匹配通用规则，不会自动变成通用。</p>
        <p class="muted">画面风格按项目统一：写提示词、人物参考、场景空景和道具都按这一档生成，不在单张图里另写风格。</p>
        <div class="drama-inline">
          <strong>默认角色</strong>
          <label v-for="item in roles" :key="item.id" class="check muted"><input type="checkbox" :value="item.id" v-model="projectDraft.default_roles"> {{ item.name }}</label>
        </div>
        <p class="muted">规则由上方“风格与题材”自动匹配，不再逐项目勾选；需要调整时到规则库修改适用题材分类。</p>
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
        <div class="drama-grid">
          <label>图片编号<input v-model="assetImageNo" maxlength="20" placeholder="留空自动生成"></label>
        </div>
        <label>生成依赖<textarea v-model="assetDepends" rows="3" placeholder="选填；每行一条「编号 关系」，如 pic-1 同机位变体"></textarea></label>
        <div class="drama-grid">
          <label>主参考图<select v-model="assetMainRef">
            <option value="">不指定主参考图</option>
            <option v-for="(o, i) in imageRefOptions" :key="'main-' + o.no + '-' + i" :value="o.no">{{ o.no }} · {{ o.name }}</option>
          </select></label>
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
        <header><div><small>规则库</small><h2>新建规则</h2></div><button @click="closeRuleCreate">✕</button></header>
        <div class="drama-grid">
          <label>规则名称<input v-model="knowledgeTitle" placeholder="规则标题"></label>
          <label>类型<select v-model="knowledgeType"><option value="main">主要规则</option><option value="skill">Skill</option><option value="review">最后检查</option></select></label>
          <label v-if="knowledgeType==='skill'">技能编号<input v-model="knowledgeSkillId" placeholder="留空自动生成，例如 short-drama-h3-prompt"></label>
          <template v-if="knowledgeType!=='skill'">
            <label><span class="field-head">读取时机<span class="info-tip" tabindex="0" aria-label="读取时机说明"><span class="info-mark">i</span><span class="info-pop"><strong>读取时机</strong><span v-for="item in TIMING_HELP" :key="item[0]"><b>{{ item[0] }}</b>：{{ item[1] }}</span></span></span></span><select v-model="knowledgeTiming"><option>创作前必读</option><option>执行前必读</option><option>按需参考</option><option>交付前检查</option></select></label>
            <label>读取方式<select v-model="knowledgeRead"><option v-for="item in READ_OPTIONS" :key="item[0]" :value="item[0]">{{ item[1] }}</option></select></label>
          </template>
          <label v-else>读取设置<output>默认：按需参考、摘要</output></label>
          <label>优先级<input v-model.number="knowledgePriority" type="number" min="1" max="5"></label>
        </div>
        <div v-if="knowledgeType==='review'" class="drama-inline">
          <strong>适用任务（可多选）</strong>
          <label v-for="stage in REVIEW_STAGE_OPTIONS" :key="stage" class="check muted">
            <input type="checkbox" :value="stage" v-model="knowledgeReviewStages"> {{ stage }}
          </label>
          <span v-if="!knowledgeReviewStages.length" class="drama-error">最后检查规则至少选择一个适用任务</span>
        </div>
        <div v-else class="drama-inline">
          <strong>适用任务</strong>
          <label v-for="task in TASK_OPTIONS" :key="task" class="check muted"><input type="checkbox" :value="task" v-model="knowledgeTaskSelection"> {{ task }}</label>
        </div>
        <div v-if="knowledgeType==='review'" class="drama-inline">
          <strong>审核线</strong>
          <select v-model="knowledgeLine">
            <option value="rule">规则线</option>
            <option value="suggestion">建议线</option>
          </select>
          <span class="muted">规则线含基础问题审核；建议线为表演提升审核</span>
        </div>
        <div class="drama-inline">
          <strong>适用题材分类</strong>
          <label class="check muted"><input type="radio" value="general" v-model="knowledgeScopeMode"> 通用</label>
          <label class="check muted"><input type="radio" value="categories" v-model="knowledgeScopeMode"> 指定分类</label>
          <template v-if="knowledgeScopeMode==='categories'">
            <label v-for="item in categoryOptions" :key="item.value" class="check muted" :title="item.names.join('、')">
              <input type="checkbox" :value="item.value" v-model="knowledgeCategories"> {{ item.value }}（{{ item.names.length }}）
            </label>
            <span v-if="!categoryOptions.length" class="muted">先在项目设置填写风格与题材。</span>
          </template>
        </div>
        <label>{{ knowledgeType==='skill' ? '主文档（SKILL.md）' : '正文' }}<textarea v-model="knowledgeBody" rows="10"></textarea></label>
        <div v-if="knowledgeType==='skill'" class="skill-files">
          <div class="skill-files-head">
            <strong>附属文件（{{ knowledgeFiles.length }}）</strong>
            <button class="quiet" :disabled="busy" @click="startAddKnowledgeFile">＋ 新增附件</button>
          </div>
          <div class="muted">主文档读取正文；这里维护 references 等附属文本，保存时一起写入。</div>
          <div v-for="(file, index) in knowledgeFiles" :key="file.name" class="drama-row">
            <span><strong>{{ file.name }}</strong><small>{{ (file.content || '').length }} 字</small></span>
            <span class="drama-actions">
              <button @click="knowledgeFileOpen=index; knowledgeFileReadonly=true; knowledgeFileAdding=false">查看</button>
              <button @click="knowledgeFileOpen=index; knowledgeFileReadonly=false; knowledgeFileAdding=false">编辑</button>
              <button class="danger" @click="removeKnowledgeFile(index)">删除</button>
            </span>
          </div>
          <div v-if="!knowledgeFiles.length && !knowledgeFileAdding" class="muted">还没有附属文件，技能只能读取主文档。</div>
          <div v-if="knowledgeFileOpen>=0" class="skill-file-editor">
            <div class="skill-files-head">
              <strong>{{ knowledgeFiles[knowledgeFileOpen]?.name }}</strong>
              <span class="drama-actions">
                <button v-if="knowledgeFileReadonly" @click="knowledgeFileReadonly=false">修改</button>
                <button v-else @click="knowledgeFileReadonly=true">预览</button>
                <button @click="knowledgeFileOpen=-1">收起</button>
              </span>
            </div>
            <div v-if="knowledgeFileReadonly" class="md-preview compact flush" v-html="renderMarkdown(knowledgeFiles[knowledgeFileOpen]?.content || '')"></div>
            <textarea v-else v-model="knowledgeFiles[knowledgeFileOpen].content" rows="10"></textarea>
          </div>
          <div v-if="knowledgeFileAdding" class="skill-file-editor">
            <div class="drama-grid">
              <label>文件路径<input v-model="knowledgeFileName" placeholder="references/xxx.md"></label>
              <label>从本地填充<input type="file" accept=".md,.txt" @change="pickKnowledgeFile"></label>
            </div>
            <label>文件内容<textarea v-model="knowledgeFileContent" rows="8"></textarea></label>
            <p v-if="knowledgeFileError" class="drama-error">{{ knowledgeFileError }}</p>
            <div class="drama-actions">
              <button @click="cancelAddKnowledgeFile">取消</button>
              <button class="primary" :disabled="busy" @click="addKnowledgeFile">加入附件</button>
            </div>
          </div>
        </div>
        <footer><button @click="closeRuleCreate">取消</button><button class="primary" :disabled="busy || !knowledgeTitle.trim()" @click="createKnowledgeFull">保存规则</button></footer>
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
    <div v-if="requestListOpen" class="drama-modal">
      <div class="drama-modal-card">
        <header><div><small>素材需求</small><h2>响应需求</h2></div><button @click="requestListOpen=false">✕</button></header>
        <div v-for="r in pendingProjectRequests" :key="r.id" class="drama-row">
          <span>
            <strong>{{ field(r, 'name') || field(r, 'need') }} · {{ field(r, 'slot') || '槽位待定' }} · {{ field(r, 'type') }}</strong>
            <small>{{ field(r, 'desc') }}{{ field(r, 'gen_prompt') ? ' · 提示词：' + field(r, 'gen_prompt') : '' }}{{ imageNoLabel(r) ? ' · ' + imageNoLabel(r) : '' }}</small>
            <small>形式：{{ genModeText(r) || '未填' }}{{ field(r, 'main_image') ? ' · 主参考：' + field(r, 'main_image') : '' }}</small>
            <small v-if="field(r, 'negative_prompt')">负面提示词：{{ field(r, 'negative_prompt') }}</small>
            <small v-if="field(r, 'source_prompt')">基准提示词：{{ field(r, 'source_prompt') }}</small>
          </span>
          <span class="drama-actions">
            <img v-if="requestImageUrl(r)" :src="requestImageUrl(r)" style="max-width:96px;max-height:72px;border-radius:6px">
            <button @click="openRespond(r)">响应</button>
          </span>
        </div>
        <div v-if="!pendingProjectRequests.length" class="muted">当前项目没有待响应需求。</div>
        <footer>
          <button @click="requestListOpen=false">关闭</button>
          <button :disabled="imageBatchBusy || !pendingProjectRequests.length" @click="submitAllImageRequests">提交全部符合条件的需求</button>
        </footer>
      </div>
    </div>

    <div v-if="respondOpen && respondingRequest" class="drama-modal">
      <div class="drama-modal-card">
        <header><div><small>素材需求</small><h2>响应素材需求</h2></div><button @click="respondOpen=false">✕</button></header>
        <div class="readbox">
          <div><strong>{{ field(respondingRequest, 'name') || field(respondingRequest, 'need') }}</strong></div>
          <div class="muted">项目：{{ project?.name }} · 类型：{{ field(respondingRequest, 'type') }} · 分类：{{ field(respondingRequest, 'cat1') }}</div>
          <div class="muted">槽位：{{ field(respondingRequest, 'slot') }} · 所属：{{ field(respondingRequest, 'owner') || '无' }} · 状态：{{ field(respondingRequest, 'status') }}</div>
          <div>素材说明：{{ field(respondingRequest, 'desc') }}</div>
          <div v-if="imageNoLabel(respondingRequest)" class="muted">{{ imageNoLabel(respondingRequest) }}</div>
          <div v-if="field(respondingRequest, 'gen_prompt')">生成提示词：{{ field(respondingRequest, 'gen_prompt') }}</div>
          <label class="muted">生图形式
            <select v-model="respondGenMode" :disabled="field(respondingRequest, 'status') !== 'pending'" @change="respondError = ''">
              <option value="">未填</option>
              <option v-for="item in GEN_MODE_OPTIONS" :key="item.value" :value="item.value">{{ item.label }}</option>
            </select>
          </label>
          <label v-if="field(respondingRequest, 'type') !== '声音'" class="muted">负面提示词（文生图、图生图、参考生图都填）
            <textarea v-model="respondNegativePrompt" rows="2"
                      :disabled="field(respondingRequest, 'status') !== 'pending'"></textarea>
          </label>
          <label class="muted">基准提示词
            <textarea v-model="respondSourcePrompt" rows="2"
                      :disabled="field(respondingRequest, 'status') !== 'pending'"></textarea>
          </label>
        </div>
        <div v-if="requestMainRefUrl(respondingRequest)" class="readbox" style="margin-top:12px">
          <div class="muted">主参考图：{{ field(respondingRequest, 'main_image') }}</div>
          <img :src="requestMainRefUrl(respondingRequest)" style="max-width:320px;max-height:240px;border-radius:8px">
        </div>
        <div v-if="respondPreviewUrl || respondAssetImageUrl || respondAssetAudioUrl" class="readbox" style="margin-top:12px">
          <div class="muted">素材预览</div>
          <img v-if="(respondPreviewUrl && respondFile?.type?.startsWith('image/')) || respondAssetImageUrl"
               :src="respondPreviewUrl && respondFile?.type?.startsWith('image/') ? respondPreviewUrl : respondAssetImageUrl"
               style="max-width:320px;max-height:240px;border-radius:8px">
          <audio v-else :src="respondPreviewUrl && respondFile?.type?.startsWith('audio/') ? respondPreviewUrl : respondAssetAudioUrl" controls></audio>
        </div>
        <div v-if="requestPending(respondingRequest)" class="drama-inline" style="margin-top:12px">
          <input type="file" accept=".png,.jpg,.jpeg,.wav,.mp3" @change="chooseRespondFile">
          <button :disabled="busy || !respondFile" @click="uploadRespondFile">上传并响应</button>
          <button @click="openPicker">从已有素材选择</button>
        </div>
        <p v-if="respondError" class="drama-error">{{ respondError }}</p>
        <div class="drama-inline" style="margin-top:12px">
          <button v-if="field(respondingRequest, 'status') === 'pending'" :disabled="busy"
                  @click="submitRespondGeneration()">提交生成</button>
          <button v-if="field(respondingRequest, 'status') === 'uploaded'" :disabled="busy"
                  @click="confirmGeneratedImage">确认入库</button>
          <button v-if="field(respondingRequest, 'status') === 'uploaded'" :disabled="busy"
                  @click="submitRespondGeneration(true)">重新生成</button>
        </div>
        <p v-if="requestPending(respondingRequest)" class="muted">上传会生成正式素材并直接写入提示词槽位；选同项目已有素材只关联、不改原素材，跨项目会复制文件到当前项目。</p>
        <p v-else class="muted">该需求已响应完成，可以继续查看预览；关闭弹窗不会影响已保存的结果。</p>
        <footer><button @click="respondOpen=false">{{ requestPending(respondingRequest) ? '取消' : '关闭' }}</button></footer>
      </div>
    </div>

    <div v-if="pickerOpen" class="drama-modal">
      <div class="drama-modal-card">
        <header><div><small>选择已有素材</small><h2>跨项目选择</h2></div><button @click="pickerOpen=false">✕</button></header>
        <div class="drama-inline">
          <select v-model="pickerProjectId" @change="loadPickerAssets"><option v-for="p in projects" :key="p.id" :value="p.id">{{ p.name }}</option></select>
          <input v-model="pickerSearch" placeholder="搜索名称、说明或归属" style="width:240px">
        </div>
        <div class="drama-chips">
          <button v-for="t in ['全部', '人物参考', '场景', '道具', '声音']" :key="t" class="chip"
                  :class="{ active: (pickerType || '全部') === t }"
                  @click="pickerType = t === '全部' ? '' : t; pickerCat = ''; pickerOwner = ''">{{ t }}</button>
        </div>
        <div class="drama-inline" v-if="pickerCats.length">
          <span class="muted">分类</span>
          <div class="drama-chips">
            <button v-for="c in ['全部', ...pickerCats]" :key="c" class="chip"
                    :class="{ active: (pickerCat || '全部') === c }" @click="pickerCat = c === '全部' ? '' : c">{{ c }}</button>
          </div>
        </div>
        <div class="drama-inline" v-if="pickerOwners.length && pickerType !== '场景'">
          <span class="muted">所属</span>
          <div class="drama-chips">
            <button v-for="o in ['全部', ...pickerOwners]" :key="o" class="chip"
                    :class="{ active: (pickerOwner || '全部') === o }" @click="pickerOwner = o === '全部' ? '' : o">{{ o }}</button>
          </div>
        </div>
        <div class="drama-cards">
          <article v-for="a in pickerFiltered" :key="a.id" class="drama-card"
                   :style="{ outline: pickerSelectedId === a.id ? '2px solid #2f7d75' : 'none' }"
                   @click="pickerSelectedId = a.id">
            <div class="drama-asset-thumb">
              <img v-if="a.has_file && ['人物参考', '场景', '道具'].includes(a.type)" :src="assetFileUrl(a.id)" alt="素材">
              <audio v-else-if="a.type === '声音' && a.has_file" :src="assetFileUrl(a.id)" controls></audio>
              <span v-else>{{ a.type }}</span>
            </div>
            <div class="drama-cardhead"><div><h3>{{ a.name }}</h3><span class="muted">{{ a.desc }}</span></div><span class="drama-tag">{{ a.type }}</span></div>
            <div class="drama-meta"><span>{{ a.cat1 }}</span><span>{{ a.owner || '无归属' }}</span></div>
          </article>
          <div v-if="!pickerFiltered.length" class="drama-empty">该项目没有匹配素材。</div>
        </div>
        <footer><button @click="pickerOpen=false">取消</button><button class="primary" :disabled="busy || !pickerSelectedId" @click="confirmPicker">使用这个素材</button></footer>
      </div>
    </div>

    <div v-if="sourceCreateOpen" class="drama-modal">
      <div class="drama-modal-card wide">
        <header><div><small>项目原文</small><h2>导入原文文档</h2></div><button @click="sourceCreateOpen=false">✕</button></header>
        <div class="drama-grid">
          <label>文档名称<input v-model="sourceDraft.title" placeholder="例如 第一部 · 第1-300章"></label>
          <label>从本地文件导入（UTF-8 .txt/.md）<input type="file" accept=".txt,.md,text/plain" @change="pickSourceFile"></label>
        </div>
        <label>正文<textarea v-model="sourceDraft.body" rows="16" placeholder="粘贴或输入 UTF-8 正文；行号按真实换行从 1 开始"></textarea></label>
        <p v-if="sourceFile" class="muted">已选择 {{ sourceFile.name }}；提交时按文件分块导入，正文文本域内容不会重复写入。</p>
        <p class="muted">原文使用独立入口，不受短文档 1MB / 200000 字限制；具体上限由部署配置决定，超限会原子失败。</p>
        <footer><button @click="sourceCreateOpen=false">取消</button><button class="primary" :disabled="busy || !sourceDraft.title.trim()" @click="createSourceDoc">导入</button></footer>
      </div>
    </div>

    <div v-if="sourceReader" class="drama-modal">
      <div class="drama-modal-card wide">
        <header>
          <div><small>原文阅读 · 第 {{ sourceReader.line_count }} 行</small><h2>{{ sourceReader.title }}</h2></div>
          <button @click="sourceReader=null">✕</button>
        </header>
        <div class="drama-inline">
          <label>名称<input v-model="sourceReader.title" style="width:220px"></label>
          <label>排序<input v-model.number="sourceReader.order" type="number" min="0" style="width:70px"></label>
          <button @click="saveSourceMeta">保存名称与排序</button>
        </div>
        <div class="drama-inline">
          <label>版本<select v-model.number="sourceRevision">
            <option v-for="v in (sourceReader.versions || [])" :key="v.v" :value="v.v">v{{ v.v }} · {{ v.line_count }} 行</option>
          </select></label>
          <label>起<input v-model.number="sourceStart" type="number" min="1" style="width:80px"></label>
          <label>止<input v-model.number="sourceEnd" type="number" min="1" style="width:90px"></label>
          <button @click="readSource">读取范围</button>
          <span v-if="sourceRead" class="muted">实际 {{ sourceRead.start }}–{{ sourceRead.end }} 行 · {{ sourceRead.lines }} 行
            {{ sourceRead.truncated ? '（已到文末）' : '' }}</span>
        </div>
        <div v-if="sourceRead" class="source-text">
          <div v-for="(line, index) in sourceRead.content.split('\n')" :key="index" class="source-line">
            <span class="source-ln">{{ sourceRead.start + index }}</span>
            <span class="source-code">{{ line }}</span>
          </div>
        </div>
        <p v-else class="muted">选择范围后读取；读取不推进改编进度。</p>
        <details>
          <summary>追加正文</summary>
          <textarea v-model="sourceAppend" rows="6" placeholder="尾部追加不会改变旧行号；若影响已引用区间，会提示重新核对"></textarea>
          <div class="drama-actions"><button :disabled="busy || !sourceAppend.trim()" @click="appendSource">追加并保存新版本</button></div>
        </details>
        <footer><button class="primary" @click="sourceReader=null">关闭</button></footer>
      </div>
    </div>

    <div v-if="sourceRefOpen" class="drama-modal">
      <div class="drama-modal-card">
        <header><div><small>本集来源</small><h2>登记原文引用</h2></div><button @click="sourceRefOpen=false">✕</button></header>
        <div class="drama-grid">
          <label>原文文档<select v-model="sourceRefDraft.document_id">
            <option v-for="doc in sources" :key="doc.id" :value="doc.id">{{ doc.title }}（{{ doc.line_count }} 行）</option>
          </select></label>
          <label>用途<select v-model="sourceRefDraft.purpose">
            <option value="main">主要改编</option><option value="context">上下文回查</option>
          </select></label>
          <label>版本（留空用当前版本）<input v-model.number="sourceRefDraft.revision" type="number" min="1"></label>
          <label>范围<input v-model="sourceRefDraft.range" placeholder="1001-1100, 38-55"></label>
        </div>
        <label>改编决定 / 处理说明<textarea v-model="sourceRefDraft.decision" rows="4" placeholder="保留、合并、删减、倒叙或换载体的理由与去向"></textarea></label>
        <p class="muted">只有主要改编范围计入进度；上下文回查不推进覆盖。引用区间内容变化后会标为待核对，不静默移动旧行号。</p>
        <footer><button @click="sourceRefOpen=false">取消</button><button class="primary" :disabled="busy" @click="saveSourceRef">保存来源</button></footer>
      </div>
    </div>

    <div v-if="reviewOpen" class="drama-modal">
      <div class="drama-modal-card wide">
        <header>
          <div><small>{{ reviewPackage?.provider === 'deepseek_harness' ? '阶段审核 · DeepSeek Harness' : '阶段审核' }}</small><h2>{{ reviewStage }} · {{ reviewTarget?.title || field(reviewTarget, 'pid') || '' }}</h2></div>
          <button @click="reviewOpen=false">✕</button>
        </header>
        <div v-if="reviewPackage?.provider !== 'deepseek_harness'" class="drama-inline">
          <label>检查阶段<select v-model="reviewStage" @change="previewReview">
            <option v-for="item in ['写剧本', '导演设计', '转分镜', '写提示词']" :key="item" :value="item">{{ item }}</option>
          </select></label>
          <label>审核线<select v-model="reviewLine" @change="previewReview">
            <option value="rule">规则线</option>
            <option value="suggestion">建议线</option>
          </select></label>
          <button @click="previewReview">重新组装</button>
          <span class="drama-tag">审核员不检索，资料一次发送</span>
        </div>
        <div v-if="reviewScheduler && reviewPackage?.provider !== 'deepseek_harness'" class="drama-inline">
          <span class="drama-tag">全局审核 在途 {{ reviewScheduler.active }} / {{ reviewScheduler.limit }}</span>
          <span class="drama-tag">排队 {{ reviewScheduler.queued_calls || 0 }}</span>
          <span v-if="reviewScheduler.overshoot_times" class="drama-tag">临时超出 {{ reviewScheduler.overshoot_times }} 次</span>
        </div>
        <p v-if="reviewError" class="drama-error">{{ reviewError }}</p>
        <p v-if="reviewPackage?.status === 'skipped'" class="muted">
          {{ reviewPackage.reason || '本阶段没有该审核线的最后检查规则，未触发审核' }}
        </p>
        <template v-if="reviewPackage?.measure">
          <div class="review-measure">
            <span>资料包 {{ Math.round((reviewPackage.measure.bytes || 0) / 1024) }} KiB</span>
            <span>约 {{ reviewPackage.measure.estimated_tokens }} tokens</span>
            <span>模型容量 {{ reviewPackage.measure.context_tokens || '未配置' }}</span>
            <span>输出预留 {{ reviewPackage.measure.output_tokens || '未配置' }}</span>
          </div>
        </template>
        <div v-if="reviewPackage?.candidate" class="review-grid">
          <section>
            <h3>当前候选</h3>
            <div class="review-item">
              <b>{{ reviewPackage.candidate.title || reviewPackage.candidate.pid }}</b>
              <small>v{{ reviewPackage.candidate.revision }} · {{ reviewPackage.candidate.chars || 0 }} 字</small>
              <p>{{ short(reviewPackage.candidate.content || '', 500) }}</p>
            </div>
          </section>
          <section>
            <h3>直接上游</h3>
            <div v-for="item in reviewPackage.upstream" :key="item.kind + (item.id || item.title)" class="review-item">
              <b>{{ item.title || item.kind }}</b>
              <small>{{ item.ranges?.map((x: Row) => x.start + '-' + x.end).join('、') || ('v' + (item.revision || 0)) }}</small>
              <p>{{ short(item.content || '', 240) }}</p>
            </div>
            <p v-if="!reviewPackage.upstream?.length" class="muted">未提供上游材料。</p>
          </section>
          <section>
            <h3>必需资料</h3>
            <div v-for="item in reviewPackage.required" :key="item.kind + item.id" class="review-item">
              <b>{{ item.title }}</b>
              <small>{{ item.kind === 'skill' ? '技能全文与子文件' : item.kind === 'rule' ? '规则' : '项目必读' }}
                · v{{ item.revision }}</small>
            </div>
            <p v-if="!reviewPackage.required?.length" class="muted">没有适用规则或项目必读资料。</p>
          </section>
          <section>
            <h3>本次实际读取</h3>
            <div v-for="item in reviewPackage.reads" :key="item.resource_id + item.revision" class="review-item">
              <b>{{ item.title }}</b>
              <small>{{ item.resource_type }} · v{{ item.revision }} ·
                {{ item.ranges?.map((x: Row) => x.start + '-' + x.end).join('、') }}</small>
            </div>
            <p v-if="!reviewPackage.reads?.length" class="muted">本任务暂无平台可观测读取记录。</p>
          </section>
        </div>
        <div v-if="reviewPackage?.issues?.length" class="review-issues">
          <h3>检查问题</h3>
          <article v-for="(item, index) in reviewPackage.issues" :key="index">
            <b>{{ item.severity }} · {{ item.segment || '本次提交' }}</b>
            <span>{{ item.problem }}</span>
            <small v-if="item.fix">建议：{{ item.fix }}</small>
          </article>
        </div>
        <div v-if="reviewPackage?.provider === 'deepseek_harness'">
          <p>{{ reviewPackage.reason }}</p>
          <p v-if="reviewPackage.status !== 'ready' && reviewPackage.review_request_id && !reviewPackage.run_id">
            审核交接编号 <code>{{ reviewPackage.review_request_id }}</code>
          </p>
          <p v-if="reviewPackage.run_id">工作流编号 <code>{{ reviewPackage.run_id }}</code></p>
        </div>
        <p v-else-if="reviewPackage?.status && !reviewPackage?.candidate" class="muted">
          审核状态：{{ reviewTag(reviewPackage) }} · 第 {{ reviewPackage.attempt || 1 }} / 4 轮
          <span v-if="reviewPackage.calls?.length"> · {{ reviewPackage.calls.length }} 个分段调用</span>
          <span v-if="reviewPackage.reason"> · {{ reviewPackage.reason }}</span>
        </p>
        <footer>
          <button @click="reviewOpen=false">关闭</button>
          <button class="primary" :disabled="busy || !reviewTarget || !reviewPackage || reviewPackage.status === 'released'" @click="submitReview">{{ reviewPackage?.provider === 'deepseek_harness' || reviewStage === '写提示词' ? '提交审核' : '提交两线审核' }}</button>
        </footer>
      </div>
    </div>
    <dialog ref="timelineZoomDialog" class="storyboard-zoom-dialog" aria-label="查看原图"
      @cancel.prevent="closeTimelineZoom" @close="closeTimelineZoom" @click.self="closeTimelineZoom">
      <div v-if="timelineZoomImage" class="storyboard-zoom-panel">
        <header><strong>{{ timelineZoomImage.label }}</strong>
          <button type="button" aria-label="关闭原图" autofocus @click="closeTimelineZoom">✕</button>
        </header>
        <img v-if="!timelineZoomFailed" :src="timelineZoomImage.url" :alt="timelineZoomImage.label"
          @error="timelineZoomFailed = true">
        <p v-else role="status">原图暂不可用</p>
      </div>
    </dialog>
    <div v-if="hoverRequest" ref="hoverRequestPop" class="storyboard-request-pop" role="tooltip"
      :style="{ left: hoverRequest.left + 'px', top: hoverRequest.top + 'px' }">
      <b>{{ hoverRequest.request.image_no || hoverRequest.request.request_id }} · {{ hoverRequest.request.shot || '镜头待定' }}
        <template v-if="hoverRequest.request.frame"> 第 {{ hoverRequest.request.frame }} 帧</template>
      </b>
      <p>{{ requestStatusText(hoverRequest.request) }}
        <template v-if="hoverRequest.request.level"> · 第 {{ hoverRequest.request.level }} 层</template>
        <template v-if="hoverRequest.request.selectable === false"> · 勾选禁用</template>
      </p>
      <div v-for="block in requestPromptBlocks(hoverRequest.request)" :key="'pop-prompt:' + block.label"
        class="storyboard-pop-block">
        <b>{{ block.label }}</b>
        <pre v-if="block.code" class="storyboard-pop-code">{{ block.text }}</pre>
        <p v-else class="storyboard-pop-text">{{ block.text }}</p>
      </div>
      <p class="muted">参考图：{{ requestReferencesText(hoverRequest.request) || '需求未记录参考图' }}</p>
      <div v-if="requestMissingRows(hoverRequest.request).length" class="storyboard-pop-missing">
        <b>待补（缺料）</b>
        <p v-for="(item, index) in requestMissingRows(hoverRequest.request)" :key="'pop-missing:' + index">
          {{ missingItemText(item) }}
        </p>
      </div>
      <p v-if="hoverRequest.request.selectable === false && !requestFailureText(hoverRequest.request)" class="muted">
        不可生成原因：{{ effectiveText(String(hoverRequest.request.selectable_reason || '原因未说明')) }}
      </p>
      <p v-if="requestFailureText(hoverRequest.request)" class="drama-error">{{ requestFailureText(hoverRequest.request) }}</p>
      <p v-if="requestPlanningText(hoverRequest.request)" class="muted">{{ requestPlanningText(hoverRequest.request) }}</p>
      <p v-if="requestReuseText(hoverRequest.request)" class="muted">复用来源：{{ requestReuseText(hoverRequest.request) }}</p>
      <p v-if="hoverRequest.request.references?.length" class="muted">
        {{ requestVideoUsage(hoverRequest.request) }}（按段首关键帧与提示词实际引用核对）
      </p>
    </div>
    <div v-if="hoverReference" ref="hoverReferencePop" class="storyboard-request-pop storyboard-reference-pop"
      role="tooltip" :style="{ left: hoverReference.left + 'px', top: hoverReference.top + 'px' }">
      <b>{{ hoverReference.name }}</b>
      <p v-if="hoverReference.purpose" class="muted">用途：{{ hoverReference.purpose }}</p>
      <p v-if="hoverReference.order" class="muted">位置：{{ hoverReference.order }}</p>
      <p>状态：{{ hoverReference.status }}</p>
      <p class="muted">{{ hoverReference.source }}</p>
      <p v-if="hoverReference.usage" class="muted">使用位置：{{ hoverReference.usage }}</p>
      <p v-if="hoverReference.reason" class="muted">说明：{{ hoverReference.reason }}</p>
      <p v-if="hoverReference.hint" class="storyboard-reference-hint">{{ hoverReference.hint }}</p>
    </div>

    <div v-if="videoDialogOpen" class="drama-modal" role="dialog" aria-modal="true" aria-label="提交生成视频">
      <div class="drama-modal-card">
        <header>
          <div><small>视频提交确认</small><h2>提交生成视频（{{ selectedVideoPrompts.length }} 条）</h2></div>
          <button aria-label="取消视频提交" @click="videoDialogOpen = false">✕</button>
        </header>
        <p class="muted">只读选择快照：{{ allVideoPromptItems.filter(item => item.checked).map(item =>
          '第' + (item.segment.order ?? item.segment.no) + '段 ' + (field(item.prompt, 'pid') || '提示词')).join('、') }}</p>
        <p><b>视频引擎</b></p>
        <div class="drama-chips">
          <button class="chip" :class="{ active: videoEngine === 'tela' }" @click="videoEngine = 'tela'">Tela</button>
          <button class="chip" :class="{ active: videoEngine === 'comfyui' }" @click="videoEngine = 'comfyui'">ComfyUI</button>
        </div>
        <p class="muted">{{ videoEngine === 'tela'
          ? 'Reference to Video · Turbo 8 步 · 768P · 一次生成，串行调度，展示计划时长与实际成片时长。'
          : '按项目配置执行一采、二采，保留现有工作流与成品选择。' }}</p>
        <p class="muted">切换只对当前批次生效，已排队任务保持原引擎。取消返回原选择；提交后不会自动打开队列。</p>
        <footer>
          <button @click="videoDialogOpen = false">取消</button>
          <button class="primary" :disabled="videoSubmitting || !selectedVideoPrompts.length" @click="confirmVideoSubmit">
            提交生成 {{ selectedVideoPrompts.length }} 条
          </button>
        </footer>
      </div>
    </div>

    <div v-if="modelUploadOpen" class="drama-modal" role="dialog" aria-modal="true" aria-label="上传三维模型">
      <div class="drama-modal-card">
        <header><div><small>短剧素材库</small><h2>上传三维模型</h2></div><button aria-label="关闭上传三维模型" @click="modelUploadOpen = false">✕</button></header>
        <p class="muted">模型文件保存为可读取的素材引用，关联贴图作为附属文件一并保存；上传成功后在素材卡片上打开预览。</p>
        <p v-if="modelUploadError" class="drama-error">{{ modelUploadError }}</p>
        <label>模型文件<input type="file" accept=".glb,.gltf,.obj,.stl,.fbx" @change="chooseModelUploadFile"></label>
        <p v-if="modelUploadFile" class="muted">已选择：{{ modelUploadFile.name }}</p>
        <label>关联文件（贴图等，可多选）<input type="file" multiple @change="chooseModelRelatedFiles"></label>
        <p v-if="modelUploadRelated.length" class="muted">关联文件 {{ modelUploadRelated.length }} 个</p>
        <footer>
          <button @click="modelUploadOpen = false">取消</button>
          <button class="primary" :disabled="modelUploadBusy || !modelUploadFile" @click="uploadModelAsset">上传并保存</button>
        </footer>
      </div>
    </div>

    <VideoQueueDialog v-if="queueDialogOpen" :api="api" :snapshot="queue"
      @close="queueDialogOpen = false" @refreshed="onQueueRefreshed" />
    <ModelPreview v-if="modelPreviewAsset" :api="api" :asset-id="modelPreviewAsset.id"
      :name="modelPreviewAsset.name" @close="modelPreviewAsset = null" />
    <button v-if="module === 'projects' && projectView === 'storyboard' && currentEpisode"
      class="storyboard-queue-trigger" @click="openQueueDialog">视频生成队列</button>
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
.drama-storyboard{display:grid;grid-template-columns:minmax(0,1fr);gap:12px;align-items:start}
.storyboard-timeline{padding:12px;margin-bottom:14px;min-width:0}
.storyboard-tracks{display:grid;grid-template-columns:76px minmax(0,1fr);margin-top:10px}
.storyboard-track-labels{display:grid;grid-template-rows:80px 32px 72px 88px 30px}
.storyboard-track-labels span{display:flex;align-items:center;font-size:12px}
.storyboard-track-scroll{overflow-x:auto;overscroll-behavior-x:contain}
.storyboard-track-content{display:flex;width:max-content}
.storyboard-track-group{border-right:1px solid var(--border,#d8dee6)}
.storyboard-track-row{display:flex}
.storyboard-track-segment,.storyboard-track-shot,.storyboard-track-notes{height:32px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.storyboard-track-segment{display:block;width:100%;text-align:left}
.storyboard-track-segment.active,.storyboard-track-shot.confirmed{box-shadow:inset 0 -2px #20805e}
.storyboard-track-shot.pending,.storyboard-track-shot.missing{box-shadow:inset 0 -2px #b8842f}
.storyboard-track-shot.issue,.storyboard-picture.issue{box-shadow:inset 0 -2px #bc5351}
.storyboard-track-pictures{height:72px;display:flex;gap:3px;align-items:center;padding:3px;box-sizing:border-box;border-bottom:1px solid var(--border,#d8dee6);overflow:hidden}
.storyboard-picture{display:flex;flex:1 1 0;min-width:0;flex-direction:column;align-items:center;justify-content:center;padding:2px;height:64px;overflow:hidden}
.storyboard-picture img{width:100%;min-height:0;max-height:100%;object-fit:contain}
.storyboard-picture small{font-size:10px;white-space:nowrap;max-width:100%;overflow:hidden;text-overflow:ellipsis}
.storyboard-track-notes{height:30px;padding:2px;box-sizing:border-box}
.storyboard-overview{position:relative;display:flex;height:26px;margin:6px 0 0 76px;background:var(--surface-2,#eef2f6);border:1px solid var(--border,#d8dee6);border-radius:4px;touch-action:none;user-select:none}
.storyboard-overview-segment{flex-basis:0;min-width:0;overflow:hidden;pointer-events:none;border-right:1px solid var(--border,#d8dee6);font-size:11px;text-align:center}
.storyboard-overview-window{position:absolute;top:0;bottom:0;box-sizing:border-box;border:1px solid #277363;background:#27736322;border-radius:3px;cursor:grab}
.storyboard-overview-window:active{cursor:grabbing}
.storyboard-overview-edge{position:absolute;inset-block:0;width:8px;cursor:ew-resize;background:#27736380}
.storyboard-overview-edge.left{left:0}
.storyboard-overview-edge.right{right:0}
.storyboard-reference-preview{display:block;max-width:100%;max-height:360px}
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
.drama-tablewrap tr.row.disabled{opacity:.6;background:#f7f9f9}
.drama-tablewrap tr.row.disabled:hover td{background:#f7f9f9}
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
.drama-card.disabled{background:#f4f6f6;border-style:dashed;opacity:.72}
.drama-card.disabled h3{color:#8a9a9d}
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
.prompt-ref-preview-box{display:grid;gap:4px;margin-top:10px}
.prompt-ref-preview{max-height:220px;overflow:auto;border:1px solid #e6edec;border-radius:9px;padding:10px 12px;background:#fbfcfc;white-space:pre-wrap;line-height:1.8;font-size:12px;color:#3c5257}
.prompt-ref-chip{display:inline-flex;align-items:center;gap:6px;vertical-align:middle;margin:0 3px;padding:2px 8px 2px 2px;border:1px solid #cdd7e1;border-radius:14px;background:#f2f8f6;color:#246f5f;white-space:nowrap}
.prompt-ref-chip img{width:26px;height:26px;object-fit:cover;border-radius:50%;background:#e9eef2}
.prompt-ref-chip.audio{padding:2px 9px}
.prompt-ref-chip.empty{border-style:dashed;opacity:.65}
.skill-files{display:grid;gap:8px;border:1px solid #e6edec;border-radius:9px;padding:10px;background:#fbfcfc;margin-top:10px}
.skill-files-head{display:flex;justify-content:space-between;align-items:center;gap:10px}
.skill-file-editor{display:grid;gap:8px;border-top:1px dashed #e0e8e8;padding-top:10px}
.skill-file-editor textarea{flex:none;min-height:160px;height:auto;resize:vertical}
.doc-pane{display:flex;flex-direction:column;min-height:0;min-width:0;flex:1}
.doc-pane>label{display:flex;flex-direction:column;min-height:0;flex:1}
.doc-pane .md-preview{flex:1;min-height:320px}
.doc-structured{display:flex;flex-direction:column;gap:8px;flex:1;min-height:320px;min-width:0}
.doc-wrapper-note{flex:0 0 auto;white-space:pre-wrap;word-break:break-word;font-size:12px;line-height:1.6;color:#6f8589;background:#fbfcfc;border:1px solid #edf3f2;border-radius:8px;padding:6px 10px;max-height:120px;overflow:auto}
.json-source{flex:1;min-height:320px;margin:0;overflow:auto;background:#f7faf9;border:1px solid #e6edec;border-radius:8px;padding:12px;font-family:Consolas,monospace;font-size:12px;line-height:1.6;white-space:pre;color:#304b4f}
.doc-structured-summary{margin:0;color:#557074}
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
.sourcebar{margin-bottom:16px}
.source-chiprow{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
.source-chip{display:flex;flex-direction:column;gap:2px;text-align:left;border:1px solid #dbe5e3;background:#f8fbfa;border-radius:8px;padding:8px 12px;cursor:pointer}
.source-chip small{color:#7a8b89;font-size:11px}
.source-refs{display:flex;flex-direction:column;gap:6px;margin-top:12px}
.source-ref{display:flex;justify-content:space-between;gap:10px;align-items:flex-start;border:1px solid #e6eceb;border-radius:8px;padding:8px 10px}
.source-ref small{display:block;color:#728381;font-size:12px}
.source-ref em{display:block;color:#9a5b00;font-size:12px;font-style:normal}
.source-ref.stale{border-color:#f0c987;background:#fffaf0}
.sound-entry{display:flex;justify-content:space-between;align-items:center;gap:12px;border:1px solid #d8e8e4;background:#f4fbf8;border-radius:10px;padding:12px 14px}
.sound-entry b{display:block;margin-bottom:3px}
.flowdocs{grid-template-columns:repeat(3,minmax(0,1fr))}
.flowdoc{min-height:150px;display:flex;flex-direction:column}
.source-text{background:#0f1c24;color:#d9e8ea;border-radius:8px;padding:12px;max-height:46vh;overflow:auto;font-size:12px;line-height:1.7;font-family:Consolas,'Courier New',monospace}
.source-line{display:grid;grid-template-columns:56px minmax(0,1fr);gap:10px}
.source-ln{color:#6f8b92;text-align:right;user-select:none}
.source-code{white-space:pre-wrap;word-break:break-word}
.drama-modal-card.wide{width:min(1180px,96vw);max-height:88vh;overflow:auto}
.review-measure{display:flex;gap:14px;flex-wrap:wrap;background:#f5f8f7;border-radius:8px;padding:9px 12px;font-size:12px;color:#4d605e;margin:10px 0}
.review-grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.review-grid section{border:1px solid #e5eceb;border-radius:9px;padding:10px;min-width:0}
.review-grid h3{font-size:14px;margin:0 0 6px}
.review-item{border-top:1px dashed #edf1f1;padding:6px 0;min-width:0}
.review-item:first-of-type{border-top:0}
.review-item b{font-size:13px;display:block}
.review-item small{color:#7b8b89;font-size:11px;display:block}
.review-item p{margin:4px 0 0;color:#556563;font-size:12px;white-space:pre-wrap;word-break:break-word}
.review-issues{margin-top:10px;border-top:1px solid #edf1f1;padding-top:8px}
.review-issues article{display:flex;flex-direction:column;gap:2px;border:1px solid #f0d9d6;background:#fffafa;border-radius:7px;padding:8px;margin-bottom:6px}
.review-issues small{color:#8a5a00}
.ref-toolbar{display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap;margin:4px 0 14px}
.ref-toolbar-right{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.ref-toolbar-right input{min-width:220px}
.ref-layout{display:grid;grid-template-columns:minmax(280px,350px) minmax(0,1fr);gap:16px;align-items:start}
.ref-list{display:flex;flex-direction:column;gap:6px;max-height:calc(100vh - 270px);min-height:220px;overflow:auto;padding-right:4px}
.ref-list .drama-row{cursor:pointer;margin:0}
.ref-list .drama-row.active{border-color:#197a70;background:#f1f9f6;box-shadow:inset 3px 0 0 #197a70}
.ref-detail-col{min-width:0}
.ref-reader{border:1px solid #e0e8e8;border-radius:10px;padding:16px 18px;background:#fff;min-height:320px}
.ref-reader-title{margin:0 0 4px;font-size:16px}
.ref-empty-detail{border:1px dashed #d9e3e2;border-radius:10px;min-height:320px;display:flex;flex-direction:column;justify-content:center;align-items:center;gap:6px;color:#8c9b9c;text-align:center;padding:30px}
.ref-empty-detail strong{color:#5d7276;font-size:14px}
.ref-empty-detail p{margin:0;font-size:12px;max-width:320px;line-height:1.7}
.ref-badge{flex-shrink:0;font-size:11px;padding:3px 9px;border-radius:999px;border:1px solid #d9e2e2;color:#5f7379;background:#fff;white-space:nowrap}
.ref-badge.ok{border-color:#a8d9c8;background:#eaf6f0;color:#1f7358}
.ref-badge.bad{border-color:#e8c1bd;background:#fdf0ef;color:#a33a3a}
.ref-badge.busy{border-color:#c9dced;background:#eef6fc;color:#2f6489}
.ref-badge.muted{opacity:.75}
.ref-cookie-row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.ref-secret{display:flex;gap:6px;align-items:center;flex:1;min-width:280px}
.ref-secret input{flex:1;min-width:0;border:1px solid #d5e0df;border-radius:7px;padding:8px 10px;background:#fff;font-family:Consolas,monospace;font-size:12px}
.ref-secret button{border:0;background:transparent;color:#197a70;padding:4px 6px}
.ref-help{margin-top:10px;font-size:12px;color:#788995}
.ref-help summary{cursor:pointer;color:#526b7c}
.ref-help p{margin:6px 0 0;line-height:1.7}
.ref-modes{display:inline-flex;gap:4px;background:#edf2f1;border-radius:9px;padding:4px;margin-bottom:12px}
.ref-modes button{border:0;background:transparent;border-radius:7px;padding:7px 18px;color:#5c7378}
.ref-modes button.active{background:#fff;color:#1f5f56;font-weight:600;box-shadow:0 1px 3px #122e3b1a}
.ref-form{display:grid;grid-template-columns:minmax(200px,2fr) minmax(110px,1fr);gap:12px;align-items:end}
.ref-field{display:grid;gap:6px;font-size:12px;color:#627b81}
.ref-field-wide{grid-column:1/-1}
.ref-field input{border:1px solid #d5e0df;border-radius:7px;padding:8px 10px;background:#fff}
.ref-check{display:flex;flex-direction:row;align-items:center;gap:7px;font-size:12px;color:#627b81}
.ref-check input{width:auto}
.ref-submit{margin-top:14px}
.ref-up{margin-top:12px;border-top:1px solid #e8eeed;padding-top:10px}
.ref-up h4{margin:0 0 8px}
.ref-up-row{display:flex;align-items:center;gap:8px;padding:7px 8px;border-radius:7px;font-size:13px;cursor:pointer}
.ref-up-row:hover{background:#f2f8f6}
.ref-up-row span{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ref-up-row small{color:#849699;font-size:11px;white-space:nowrap;max-width:none}
.ref-task{border:1px solid #e6edec;border-radius:10px;background:#fbfcfc;padding:12px 14px;margin-bottom:10px}
.ref-task-head{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}
.ref-task-title{display:grid;gap:2px;min-width:0}
.ref-task-title strong{font-size:13px}
.ref-task-title small{color:#849699;font-size:11px}
.ref-items{margin-top:10px;border-top:1px solid #eef3f2;padding-top:6px}
.ref-item{display:flex;align-items:center;gap:9px;padding:7px 0;border-bottom:1px dashed #eef3f2}
.ref-item:last-child{border-bottom:0}
.ref-item-main{display:grid;gap:2px;flex:1;min-width:0}
.ref-item-main strong{font-size:13px;font-weight:500}
.ref-item-main small{color:#849699;font-size:11px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:none}
.ref-drawer-mask{position:fixed;inset:0;background:#0b1f1a2e;z-index:60}
.ref-drawer{position:fixed;top:0;right:0;bottom:0;width:min(620px,96vw);background:#f5f8f7;z-index:61;display:flex;flex-direction:column;box-shadow:-18px 0 44px #0d28362e}
.ref-drawer-head{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;padding:16px 18px;background:#fff;border-bottom:1px solid #e6edec}
.ref-drawer-head h2{font-size:17px;margin:0 0 3px}
.ref-drawer-head p{margin:0;font-size:12px;color:#788995}
.ref-drawer-body{flex:1;overflow:auto;padding:16px 18px 28px}
.ref-block{background:#fff;border:1px solid #e6edec;border-radius:10px;padding:14px;margin-bottom:12px}
.ref-block h3{font-size:13px;margin:0 0 10px;display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.ref-block h3 small{color:#8c9b9c;font-weight:400}
@media(max-width:1000px){.ref-layout{grid-template-columns:1fr}.ref-list{max-height:340px}}
@media(max-width:900px){.ref-form{grid-template-columns:1fr}.ref-secret{min-width:100%}}
@media(max-width:1200px){.flowdocs{grid-template-columns:1fr}.review-grid{grid-template-columns:1fr}}
@media(max-width:900px){.drama-grid,.drama-split{grid-template-columns:1fr}.drama-row small{max-width:220px}.drama-modal-card.drama-modal-doc{width:calc(100vw - 32px);height:80vh}}

/* v1.6.2 分镜台图片需求、视频勾选、队列与模型预览 */
.storyboard-warning{margin:6px 0;padding:7px 10px;border:1px solid #f0d9b5;background:#fff8ec;color:#8a5a1a;border-radius:7px;font-size:12px}
.storyboard-track-segments{height:80px;box-sizing:border-box;padding:4px 5px;border-bottom:1px solid var(--border,#d8dee6);overflow:hidden}
.storyboard-track-segment{height:24px;line-height:24px}
.storyboard-prompt-picks{display:flex;flex-wrap:wrap;gap:3px;margin-top:3px}
.storyboard-prompt-pick{display:inline-flex;align-items:center;gap:3px;font-size:10px;background:#eef7f3;border:1px solid #cfe5db;border-radius:5px;padding:1px 5px;cursor:pointer;max-width:100%}
.storyboard-prompt-pick.blocked{background:#fbf2e0;border-color:#ecd9b0;color:#916530;cursor:not-allowed}
.storyboard-prompt-pick span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.storyboard-prompt-pick small{color:#a35f18;font-size:9px;white-space:nowrap}
.storyboard-prompt-empty{margin:4px 0 0;font-size:10px;color:#93a5a7}
.storyboard-track-keyframes .storyboard-track-pictures{height:88px}
.storyboard-request{position:relative;display:flex;flex-direction:column;gap:1px;min-width:64px;max-width:132px;border:1px dashed #9fb6b3;border-radius:6px;background:#fbfcfc;padding:2px 4px;font-size:10px;cursor:pointer;overflow:hidden}
.storyboard-request.checked{background:#ddf2e9;border-color:#197a70}
.storyboard-request.blocked{background:#fbf2e0;border-style:solid;border-color:#e7cfa4;color:#8a5a1a}
.storyboard-request input{width:13px;height:13px;margin:0}
.storyboard-request-no{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.storyboard-request small{color:#7d8f92;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.storyboard-request-level,.storyboard-request-missing{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#9a6417;font-size:9px}
.storyboard-request-pop{position:fixed;z-index:70;width:max-content;max-width:min(380px,calc(100vw - 16px));
  max-height:70vh;overflow:auto;background:#fff;border:1px solid #dbe5e3;border-radius:10px;
  box-shadow:0 12px 32px #122e3b26;padding:10px;font-size:12px;overflow-wrap:anywhere;word-break:break-word}
.storyboard-request-pop b{color:#1f5f56}
.storyboard-request-pop p{margin:4px 0;line-height:1.6}
.storyboard-request-detail{background:#f7fbfa;border:1px solid #e2ecea;border-radius:10px;padding:12px}
.storyboard-request-action{border:1px dashed #cfe0dc;border-radius:8px;padding:9px;margin-top:8px;background:#fbfefd;display:grid;gap:7px}
.storyboard-request-action label{display:grid;gap:3px;font-size:12px;color:#5d7378}
.storyboard-request-action input,.storyboard-request-action select,.storyboard-request-action textarea{width:100%}
.storyboard-request-affected{border-top:1px dashed #dfe9e7;padding-top:6px;font-size:12px;color:#5d7378}
.storyboard-queue-trigger{position:fixed;right:24px;bottom:24px;z-index:11;box-shadow:0 6px 18px #122e3b2e}
.storyboard-model-thumb{display:flex;flex-direction:column;gap:6px;align-items:center;justify-content:center;color:#d8efe7}
.storyboard-request-picklabel{font-size:9px;color:#197a70;background:#e3f3ed;border-radius:3px;padding:0 3px}
.storyboard-request.blocked .storyboard-request-picklabel{color:#8a5a1a;background:#f6e7c8}
/* 规划占位：与正式需求卡同一时间轴位置，样式沿用 .storyboard-request，只补状态外观 */
.storyboard-plan{cursor:pointer;border-style:dashed;background:#f4f7fb;border-color:#aebfd4;color:#3f5a6b}
.storyboard-plan:hover,.storyboard-plan:focus-visible{border-color:#7fa6c8;box-shadow:0 0 0 2px #cfe3f4;outline:none}
.storyboard-plan.waiting-plan{background:#f4f7fb;border-color:#aebfd4}
.storyboard-plan.pending-plan{background:#f6f9fc;border-color:#c3d2e2}
.storyboard-plan.blocked{background:#fbf2e0;border-color:#e7cfa4;color:#8a5a1a}
.storyboard-plan.reused{background:#eef7f3;border-color:#9dcbb9;color:#286a58}
.storyboard-plan.adopted-plan,.storyboard-plan.generated-plan{background:#eef7f3;border-color:#7fb8a2;color:#286a58}
.storyboard-plan .storyboard-request-picklabel{color:#3f6a86;background:#e6eef7}
.storyboard-plan.blocked .storyboard-request-picklabel{color:#8a5a1a;background:#f6e7c8}
.storyboard-plan.reused .storyboard-request-picklabel,
.storyboard-plan.adopted-plan .storyboard-request-picklabel,
.storyboard-plan.generated-plan .storyboard-request-picklabel{color:#286a58;background:#e3f3ed}
.storyboard-plan input[type="checkbox"]{cursor:not-allowed;opacity:.65}
.storyboard-plan-status{font-size:9px;color:#3f6a86;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.storyboard-plan.blocked .storyboard-plan-status{color:#8a5a1a}
.storyboard-plan.reused .storyboard-plan-status,
.storyboard-plan.adopted-plan .storyboard-plan-status,
.storyboard-plan.generated-plan .storyboard-plan-status{color:#286a58}
.storyboard-plan-purpose,.storyboard-plan-source,.storyboard-plan-reason{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:9px;color:#5d7378}
.storyboard-plan-reason{color:#9a6417}
.storyboard-plan-summary{margin:2px 0 0;font-size:10px;color:#5d7378;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.storyboard-plan-summary-link{cursor:pointer;border-radius:4px}
.storyboard-plan-summary-link:hover,.storyboard-plan-summary-link:focus-visible{color:#1f5f56;background:#eef7f5;outline:none}
/* 返修意见：位置在原有详情区内，用与需求详情一致的浅底；结果与已提交意见紧贴输入处 */
.storyboard-reference-context{margin:6px 0;font-size:12px;line-height:1.7;color:#5d7378}
.storyboard-reference-context p{margin:3px 0}
.storyboard-reference-context b{color:#1f5f56}
.storyboard-plan-detail,.storyboard-shot-detail{background:#f7fbfa;border:1px solid #e2ecea;border-radius:10px;padding:12px}
.storyboard-opinion-scope{display:flex;flex-wrap:wrap;gap:6px 14px;align-items:center;margin:6px 0;padding:7px 9px;
  border:1px dashed #cfe0dc;border-radius:8px;background:#fbfefd;font-size:12px;line-height:1.6}
.storyboard-opinion-scope label{display:inline-flex;align-items:center;gap:4px;color:#1f5f56;cursor:pointer}
.storyboard-opinion-composer{display:grid;gap:7px;margin-top:8px}
.storyboard-opinion-composer label{display:grid;gap:4px;font-size:12px;color:#5d7378}
.storyboard-opinion-composer textarea{width:100%;box-sizing:border-box;font:inherit;line-height:1.6;
  border:1px solid #d5e2df;border-radius:6px;padding:6px 8px;resize:vertical;min-height:58px;background:#fff}
.storyboard-opinion-switch{margin:0;padding:5px 8px;border-left:3px solid #d9a441;background:#fffaf0;
  color:#8a5a1a;font-size:12px;line-height:1.6;border-radius:4px}
.storyboard-opinion-message{margin:0;font-size:12px;line-height:1.6;color:#5d7378}
.storyboard-opinion-result{padding:8px 10px;border:1px solid #bfe0d6;border-radius:8px;background:#f2fbf8;
  font-size:12px;line-height:1.7;color:#286a58;overflow-wrap:anywhere}
.storyboard-opinion-result p{margin:4px 0 0;color:#315e57}
.storyboard-opinion-list{margin-top:4px;padding-top:7px;border-top:1px dashed #dfe9e7;display:grid;gap:7px;font-size:12px}
.storyboard-opinion-item{padding:7px 9px;border:1px solid #e2ecea;border-radius:8px;background:#fff}
.storyboard-opinion-item p{margin:4px 0 0;line-height:1.6;overflow-wrap:anywhere}
.storyboard-opinion-meta{display:flex;flex-wrap:wrap;gap:4px 8px;align-items:center;color:#5d7378}
.storyboard-opinion-meta b{color:#1f5f56}
.storyboard-count-note{font-size:10px;color:#93a5a7}
.storyboard-unmatched{margin:6px 0;padding:7px 10px;border:1px dashed #d8c3a0;background:#fffbf3;color:#8a5a1a;border-radius:7px;font-size:12px;line-height:1.7}
.storyboard-unmatched span{margin-right:10px}
.storyboard-summary-details{margin:6px 0;padding:6px 10px;border:1px solid #e2ecea;border-radius:7px;background:#fbfefd;font-size:12px;color:#5d7378}
.storyboard-summary-details summary{cursor:pointer;color:#1f5f56}
.storyboard-summary-details p{margin:5px 0;line-height:1.6;word-break:break-all}
.storyboard-summary-details b{color:#1f5f56}
/* 规划项多时关键帧行自身横向滚动，避免卡片被裁掉；占位卡不压缩 */
.storyboard-track-keyframes .storyboard-track-pictures{height:88px;overflow-x:auto;overflow-y:hidden}
.storyboard-track-keyframes .storyboard-request{flex:0 0 auto}
.storyboard-image-card{position:relative;min-width:0;height:64px;display:flex}
.storyboard-image-card>button:first-child{width:100%}
.storyboard-image-card.image-selected>button:first-child{box-shadow:inset 0 0 0 2px #197a70}
.storyboard-linked-image{flex:1 0 55px}
.storyboard-reference-card{flex:0 0 104px}
.storyboard-result-card{flex:0 0 clamp(52px, 88%, 108px)}
.storyboard-zoom-button{position:absolute;top:4px;right:4px;z-index:1;width:24px;height:24px;padding:0;
  display:grid;place-items:center;border:1px solid #b6ceca;border-radius:5px;background:#ffffffed;
  color:#164c44;line-height:1;font-size:16px;cursor:zoom-in;opacity:0;pointer-events:none}
.storyboard-image-card:hover .storyboard-zoom-button,.storyboard-image-card:focus-within .storyboard-zoom-button,
.storyboard-image-card.image-selected .storyboard-zoom-button{opacity:1;pointer-events:auto}
@media (hover:none){.storyboard-zoom-button{opacity:1;pointer-events:auto}}
.storyboard-zoom-dialog{padding:0;max-width:92vw;max-height:90vh;border:0;border-radius:12px;background:var(--surface,#fff);color:inherit}
.storyboard-zoom-dialog::backdrop{background:#0f2429b3}
.storyboard-zoom-panel{display:flex;flex-direction:column;gap:8px;padding:10px;max-height:90vh;box-sizing:border-box}
.storyboard-zoom-panel header{display:flex;align-items:center;justify-content:space-between;gap:14px}
.storyboard-zoom-panel header button{width:32px;height:32px;border:1px solid #b6ceca;border-radius:6px;background:#fff;cursor:pointer}
.storyboard-zoom-panel img{width:auto;height:auto;max-width:calc(92vw - 20px);max-height:calc(90vh - 65px);object-fit:contain}
.storyboard-file-tile{flex:1 1 auto;height:64px;min-width:0;display:grid;
  grid-template-rows:minmax(0,1fr) auto;gap:2px;padding:2px;box-sizing:border-box;
  background:var(--surface,#fff);border:1px solid #9dcbb9;border-radius:6px;overflow:hidden;cursor:pointer}
.storyboard-file-tile img{width:100%;height:100%;object-fit:contain;background:#f0f5f4;border-radius:3px}
.storyboard-file-tile:focus-visible{outline:2px solid #197a70;outline-offset:-2px}
.storyboard-file-caption,.storyboard-preview-missing{display:block;min-width:0;max-width:100%;overflow:hidden;
  text-overflow:ellipsis;white-space:nowrap;font-size:10px;line-height:1.2;text-align:center}
.storyboard-preview-missing{align-self:center;color:#5d7378}
.storyboard-track-references .storyboard-reference-plan.storyboard-file-tile{display:grid;align-items:stretch;
  justify-content:stretch;justify-items:stretch;padding:2px;gap:2px}
/* 参考图片行：成品参考后追加需求里的参考占位；占位做成空白图框，详细信息看悬浮浮窗 */
.storyboard-track-references .storyboard-track-pictures{overflow-x:auto;overflow-y:hidden;scrollbar-width:thin}
.storyboard-track-references .storyboard-track-pictures::-webkit-scrollbar{height:6px}
.storyboard-reference-plan{position:relative;flex:0 0 auto;width:104px;height:64px;display:flex;
  flex-direction:column;align-items:center;justify-content:center;gap:3px;padding:4px;box-sizing:border-box;
  border:1px dashed #aebfd4;border-radius:6px;background:#f4f7fb;color:#3f5a6b;font-family:inherit;
  font-size:10px;cursor:pointer;overflow:hidden;appearance:none;text-align:center}
.storyboard-reference-plan.pending-plan{background:#f6f9fc;border-color:#c3d2e2}
.storyboard-reference-plan.blocked{background:#fbf2e0;border-color:#e7cfa4;color:#8a5a1a}
.storyboard-reference-plan.reused{background:#eef7f3;border-color:#9dcbb9;color:#286a58}
.storyboard-reference-slot-badge{position:absolute;right:3px;top:2px;font-size:9px;color:#3f6a86;
  background:#e6eef7;border-radius:3px;padding:0 3px;line-height:1.3}
.storyboard-reference-plan.blocked .storyboard-reference-slot-badge{color:#8a5a1a;background:#f6e7c8}
.storyboard-reference-plan.reused .storyboard-reference-slot-badge{color:#286a58;background:#e3f3ed}
.storyboard-reference-slot-status{max-width:100%;font-size:11px;font-weight:600;line-height:1.25;
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.storyboard-reference-slot-name{max-width:100%;font-size:9px;line-height:1.25;color:#5d7378;
  white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.storyboard-reference-plan.blocked .storyboard-reference-slot-name,
.storyboard-reference-plan.blocked .storyboard-reference-slot-status{color:#8a5a1a}
.storyboard-reference-plan.reused .storyboard-reference-slot-name,
.storyboard-reference-plan.reused .storyboard-reference-slot-status{color:#286a58}
/* 参考图浮窗：与图片需求浮窗共用外观，内容自适应宽高 */
.storyboard-reference-pop p{margin:4px 0}
.storyboard-reference-hint{color:#197a70}
/* 浮窗里的结构化内容：正文保留换行，未知结构用等宽字体 JSON，过长时可滚动 */
.storyboard-pop-block{margin:6px 0}
.storyboard-pop-block>b{display:block;margin-bottom:2px}
.storyboard-pop-text{margin:0;line-height:1.6;white-space:pre-wrap;overflow-wrap:anywhere}
.storyboard-pop-code{margin:2px 0 0;padding:6px 8px;background:#f6f9f8;border:1px solid #e2ecea;
  border-radius:6px;font-family:ui-monospace,Consolas,monospace;font-size:11px;line-height:1.5;
  white-space:pre-wrap;overflow-wrap:anywhere;max-height:32vh;overflow:auto}
/* 缺料按待补提示，不用错误红；只有真正的失败才标红 */
.storyboard-pop-missing{margin:6px 0;padding:6px 8px;border:1px solid #ecdcbb;border-radius:6px;
  background:#fffaf0;color:#8a6417}
.storyboard-pop-missing>b{display:block;margin-bottom:2px;color:#8a6417}
.storyboard-pop-missing p{margin:2px 0;line-height:1.6;white-space:pre-wrap;overflow-wrap:anywhere}
.storyboard-detail-prompt{margin:6px 0}
.storyboard-detail-prompt>b,.storyboard-detail-prompt>div>b{display:block;margin-bottom:2px}
.storyboard-detail-text{margin:0;line-height:1.6;white-space:pre-wrap;overflow-wrap:anywhere}
.storyboard-detail-missing{margin:6px 0;padding:6px 8px;border:1px solid #ecdcbb;border-radius:6px;
  background:#fffaf0;color:#8a6417}
.storyboard-detail-missing>b{display:block;margin-bottom:2px;color:#8a6417}
.storyboard-detail-missing p{margin:2px 0;line-height:1.6;white-space:pre-wrap;overflow-wrap:anywhere}
</style>
