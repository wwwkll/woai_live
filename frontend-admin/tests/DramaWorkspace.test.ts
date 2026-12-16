import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import DramaWorkspace from '../src/DramaWorkspace.vue'

const project = {
  id: 'p1', name: '异界驻人间办事处', desc: '短剧项目', intro: '短剧项目',
  format: '横屏', target_duration: '2～3 分钟', style: '轻喜剧',
  status: 'producing', episode_count: 3, segment_count: 30, version: 1,
}
const episode = { id: 'e1', no: 1, title: '第01集', status: 'final', duration: '136秒' }
const emptyProject = {
  id: 'p2', name: '空项目', desc: '', intro: '', format: '横屏',
  target_duration: '', style: '', status: 'planning',
  episode_count: 0, segment_count: 0, version: 1,
}
const documentRow = {
  id: 'd1', type: 'script', title: '第01集剧本', draft: '### 小节\n**重点**正文',
  version: 3, revision: 2, episode_id: 'e1', scope: 'episode',
  versions: [{ v: 1, time: '2026-10-31 10:00:00' }],
}
const projectDoc = {
  id: 'pd1', type: 'world', title: '项目世界观', draft: '世界观正文',
  version: 1, revision: 1, scope: 'project', versions: [],
}
const jsonDoc = {
  id: 'jd1', type: 'director_analysis', title: '第01集_导演分析稿', revision: 2,
  version: 1, episode_id: 'e1', scope: 'episode', versions: [],
  draft: JSON.stringify({
    结构版本: '导演分析稿v1', 编号: '第01集_导演分析稿', 修订: 1,
    '一_任务与采用依据': { 本次范围: '第01集全部，共1场', 采用剧本及版本: '采用剧本 rev2' },
    '二_逐段分析': [{
      场段: '场01-段01', 段落名称: '树林初见', 关键段判定: '关键段；命中初见',
      剧情分数: '2到4', 剧本依据与必要保留内容: '午后树林，夏海看书',
      候选甲与候选乙: '甲采用，乙不采用', 观众体验与采用决定: '采用甲',
      拍法落点: '正式稿场01-段01单元01',
    }],
  }),
}
const roleRow = {
  id: 'r1', name: '陆不懂', kind: 'lead', desc: '原始人设', version: 1,
  ref_assets: [], voice_asset: null,
}
const assetRow = {
  id: 'a1', name: '陆不懂参考图', type: '人物参考', desc: '原始素材说明',
  cat1: '角色定妆', owner: '陆不懂', media_key: 'sha256/test', version: 1, has_file: true,
}
const knowledgeRow = {
  id: 'k1', kind: 'rule', type: '规则', title: '编剧规则', body: '原始规则正文',
  tasks: ['写剧本'], timing: '创作前必读', read: 'full', scope: ['通用'],
  revision: 1, version: 1, versions: [],
}
const segment = {
  id: 's1', no: 1, duration: 5, intro: '第一段分镜介绍', status: 'selected',
  selected_prompt_id: 'pr1',
}
const prompt = {
  id: 'pr1', pid: 'A', intro: '提示词介绍', prompt: '第一行\n第二行',
  selected: false, revision: 1, version: 2, refs: ['a1'], video_status: '一采完成',
  videos: [{ stage: 'pass2', asset_id: 'v1' }],
}

function baseQueue() {
  return {
    enabled: true, paused: false, mode: 'DRAMA', run_mode: 'IDLE',
    current: { id: 'job-1', segment_no: 1, pid: 'A', status: 'running', attempt: 1 },
    queued: [{ id: 'job-2', segment_no: 2, pid: 'A', status: 'queued', duration: 6 }],
    history: [], blocked_reason: '',
  }
}

function makeApi() {
  const calls: Array<{ path: string; method: string; body: any }> = []
  const state = {
    queue: baseQueue(),
    legacyKnowledge:false,
    tasks: [] as any[],
    episodes: [{ id: 'ref-1', title: '原始字幕｜测试', type: '内容', segments: 1,
      is_summary: false,
      source: { bvid: 'BV1', url: 'https://www.bilibili.com/video/BV1', title: '测试来源' } }] as any[],
    docs: [documentRow] as any[],
    extraDocs: [] as any[],
    worldDoc: { ...projectDoc } as any,
    roles: [roleRow] as any[],
    assets: [assetRow] as any[],
    knowledge: [knowledgeRow] as any[],
    summary: null as any,
    scenes: [{ id: 'sc1', no: 1, title: '办公室' }] as any[],
    categories: [{ id: 'c1', name: '办公室', version: 1 }] as any[],
    profiles: [{ id: 'wf1', name: 'MiniMax 一采二采', model: 'minimax_h3',
      stages: [{ stage: 'pass1', name: '一采' }, { stage: 'pass2', name: '二采' }], version: 1 }] as any[],
    upVideos: [] as any[],
    hits: [] as any[],
    segments: [segment] as any[],
    keyframes: [] as any[],
    imageRequests: [] as any[],
    imageRequestsFailure: '' as '' | '500' | 'network',
    batchSubmitFailure: false,
    batchSubmitMissingWorkflow: false,
    imageDependencies: { nodes: [], edges: [], levels: {}, cycles: [], blocked: [] } as any,
    /* image-summary 四类响应：null（接口不支持）、对象/数组（正常）、failure 指定 404/500/网络失败。 */
    imageSummary: null as any,
    imageSummaryFailure: '' as '' | '404' | '500' | 'network',
    imageSummaryCalls: 0,
    /* 项目详情里的其他分集：切集用例按需补充，默认只有第一集。 */
    projectEpisodes: [] as any[],
    segmentPrompts: {} as Record<string, any[]>,
    reviewNoteMeta: null as any,
    modelPreview: null as any,
    modelAssets: [] as any[],
    /* 返修意见统一服务：按项目/集存储，支持幂等、回读核对与冲突/失败注入。 */
    opinions: [] as any[],
    opinionSeq: 0,
    opinionFailure: '' as '' | 'save-failed' | 'version-conflict' | 'network-after-save' | 'unverified' | 'idempotency-conflict' | 'target-replaced',
    opinionGetFailure: '' as '' | '500' | 'network',
    opinionHideReadback: false,
    opinionTamper: '' as '' | 'text' | 'location' | 'revision',
  }
  const api = vi.fn(async (path: string, method = 'GET', body?: any) => {
    calls.push({ path, method, body })
    if (path === '/drama/projects' && method === 'GET') return { data: [project, emptyProject] }
    if (path === '/drama/queue' && method === 'GET') return { data: { ...state.queue } }
    if (path === '/drama/reference/tasks' && method === 'GET') return { data: state.tasks }
    if (path === '/drama/reference/cookie' && method === 'GET') return { data: { configured: false } }
    if (path === '/drama/reference/cookie' && method === 'PUT') return { data: { configured: true } }
    if (path === '/drama/reference/episodes' && method === 'GET') return { data: state.episodes }
    if (path.startsWith('/drama/reference/episodes?')) return { data: state.episodes }
    if (path === '/drama/reference/tasks' && method === 'POST') {
      const task = { id: 'task-1', mode: body.mode, target: body.target, status: 'queued',
        done: 0, total: 1, error: '', items: [] }
      state.tasks = [task, ...state.tasks]
      return { data: task }
    }
    if (path === '/drama/reference/up-videos' && method === 'POST') {
      state.upVideos = [{ bvid: 'BV1up', title: '投稿一', length: '10:00' }]
      return { data: { videos: state.upVideos } }
    }
    if (path === '/drama/reference/fetch-selected' && method === 'POST') {
      return { data: { tasks: [{ id: 'task-2' }] } }
    }
    if (path === '/drama/reference/tasks/task-1/retry' && method === 'POST') {
      return { data: { task_id: 'task-1', retry: { id: 'task-3' } } }
    }
    if (path.startsWith('/drama/reference/episodes/ref-1/search')) {
      state.hits = [{ index: 1, start: 1.2, end: 2.4, text: '字幕内容' }]
      return { data: { id: 'ref-1', hits: state.hits } }
    }
    if (path === '/drama/reference/episodes/ref-1' && method === 'PUT') {
      return { data: { id: 'ref-1', body: body.body,
        segments: [{ start: 1.2, end: 2.4, text: body.body }] } }
    }
    if (path === '/drama/reference/episodes/ref-1') {
      return { data: { id: 'ref-1', title: '原始字幕｜测试', type: '内容', version: 1,
        source: { url: 'https://www.bilibili.com/video/BV1', bvid: 'BV1', title: '测试来源' },
        body: '参考正文', segments: [{ start: 1.2, end: 2.4, text: '字幕内容' }] } }
    }
    if (path === '/drama/reference/summaries' && method === 'POST') {
      state.summary = body
      return { data: { id: 'sum-1', ...body } }
    }
    if (path === '/drama/reference/summaries/ref-1' && method === 'PUT') {
      return { data: { id: 'ref-1', body: body.body } }
    }
    if (path === '/drama/projects/p1' && method === 'GET') {
      return { data: { ...project, episodes: [episode, ...state.projectEpisodes], documents: [state.worldDoc] } }
    }
    if (path === '/drama/projects/p1/documents' && method === 'GET') {
      return { data: [documentRow, state.worldDoc, ...state.extraDocs] }
    }
    if (path === '/drama/projects/p2/documents' && method === 'GET') return { data: [] }
    if (path === '/drama/projects/p2' && method === 'GET') {
      return { data: { ...emptyProject, episodes: [], documents: [] } }
    }
    if (path === '/drama/projects/p1' && method === 'PUT') {
      return { data: { ...project, ...body } }
    }
    if (path === '/drama/episodes/e1/scenes' && method === 'GET') return { data: state.scenes }
    if (path === '/drama/episodes/e1/keyframes' && method === 'GET') return { data: state.keyframes }
    if (path === '/drama/segments/s1/keyframes/review' && method === 'POST') {
      return { data: { status: body.status,
        notes: [{ id: 'feedback', text: body.note, ...(state.reviewNoteMeta || {}) }] } }
    }
    if (path === '/drama/episodes/e1/scenes' && method === 'POST') {
      const row = { id: 'sc2', no: 2, title: body.title, location: body.location, version: 1 }
      state.scenes = [...state.scenes, row]
      return { data: row }
    }
    if (path === '/drama/projects/p1/scene-categories' && method === 'GET') return { data: state.categories }
    if (path === '/drama/projects/p1/scene-categories' && method === 'POST') {
      const row = { id: 'c2', name: body.name, version: 1 }
      state.categories = [...state.categories, row]
      return { data: row }
    }
    if (path === '/drama/workflow-profiles' && method === 'GET') return { data: state.profiles }
    if (path.startsWith('/drama/knowledge?project_id=')) {
      return { data: state.knowledge.filter((row: any) => row.bound) }
    }
    if (path === '/drama/knowledge/k1/bindings' && method === 'GET') return { data: [] }
    if (path === '/drama/knowledge' && method === 'POST') {
      const row = { id: 'k2', ...body, revision: 1, version: 1, versions: [] }
      state.knowledge = [row, ...state.knowledge]
      return { data: row }
    }
    if (path === '/drama/projects/p1/bindings' && method === 'POST') {
      state.knowledge = state.knowledge.map((row: any) =>
        row.id === body.knowledge_id ? { ...row, bound: true } : row)
      return { data: { id: 'bind-1', knowledge_id: body.knowledge_id } }
    }
    if (path.startsWith('/drama/projects/p1/bindings/') && method === 'DELETE') {
      state.knowledge = state.knowledge.map((row: any) => ({ ...row, bound: false }))
      return { data: { status: 'deleted' } }
    }
    if (path === '/drama/projects/p1/asset-requests' && method === 'GET') return { data: [] }
    if (path === '/drama/episodes/e1/generation-candidates' && method === 'GET') {
      return { data: { prompts: [{ prompt_id: 'pr1', pid: 'A', segment_id: 's1',
        segment_no: 1, duration: 5, intro: '提示词介绍', has_video: false }],
        second_pass: [{ segment_id: 's1', segment_no: 1, prompt_id: 'pr1', pid: 'A' }] } }
    }
    if (path === '/drama/episodes/e1/generate-batch' && method === 'POST') {
      return { data: { submitted: body.prompt_ids.map((id: string) => ({ id: 'job-9', prompt_id: id })),
        skipped: [] } }
    }
    if (path === '/drama/episodes/e1/second-pass-batch' && method === 'POST') {
      return { data: { submitted: [{ id: 'job-10', stage: 'pass2' }], skipped: [] } }
    }
    if (path === '/drama/segments/s1' && method === 'PUT') {
      state.segments = state.segments.map((row: any) => row.id === 's1' ? { ...row, ...body } : row)
      return { data: state.segments[0] }
    }
    if (path === '/drama/episodes/e1/documents') return { data: state.docs }
    if (path === '/drama/documents' && method === 'POST') {
      const row = { id: 'd2', type: body.type, title: body.title, draft: body.draft,
        version: 1, revision: 1, versions: [] }
      state.docs = [row, ...state.docs]
      return { data: row }
    }
    if (path === '/drama/episodes/e1/segments' && method === 'POST') {
      return { data: { id: 's2', no: 2, duration: body.duration, intro: body.intro,
        status: 'draft' } }
    }
    if (path === '/drama/segments/s1/prompts' && method === 'POST') {
      return { data: { id: 'pr2', pid: body.pid || 'B', intro: body.intro,
        prompt: body.prompt, revision: 1, version: 1 } }
    }
    if (path === '/drama/episodes/e1/segments') return { data: state.segments }
    if (path === '/drama/episodes/e1/image-requests') {
      if (state.imageRequestsFailure === '500') {
        throw Object.assign(new Error('后台内部错误'), { status: 500 })
      }
      if (state.imageRequestsFailure === 'network') throw new Error('Failed to fetch')
      return { data: state.imageRequests }
    }
    if (path === '/drama/episodes/e1/image-dependencies') return { data: state.imageDependencies }
    if (path === '/drama/episodes/e1/image-summary' && method === 'GET') {
      state.imageSummaryCalls += 1
      if (state.imageSummaryFailure === '404') {
        throw Object.assign(new Error('404 Not Found'), { status: 404 })
      }
      if (state.imageSummaryFailure === '500') {
        throw Object.assign(new Error('后台内部错误'), { status: 500 })
      }
      if (state.imageSummaryFailure === 'network') throw new Error('Failed to fetch')
      if (state.imageSummary) return { data: state.imageSummary }
      return { data: null }
    }
    /* 第二集只用于分集切换：没有分镜段、没有图片需求，验证切回第一集后按原数据恢复。 */
    if (path === '/drama/episodes/e2/segments') return { data: [] }
    if (path === '/drama/episodes/e2/documents') return { data: [] }
    if (path === '/drama/episodes/e2/scenes') return { data: [] }
    if (path === '/drama/episodes/e2/keyframes') return { data: [] }
    if (path === '/drama/episodes/e2/source-refs') return { data: [] }
    if (path === '/drama/episodes/e2/sound-plan') return { data: null }
    if (path === '/drama/episodes/e2/image-requests') return { data: [] }
    if (path === '/drama/episodes/e2/image-dependencies') {
      return { data: { nodes: [], edges: [], levels: {}, cycles: [], blocked: [] } }
    }
    if (path === '/drama/episodes/e2/image-summary') return { data: null }
    if (path === '/drama/stage-reviews?episode_id=e2') return { data: [] }
    if (path === '/drama/episodes/e1/image-requests/batch-submit' && method === 'POST') {
      const accepted = (body.items || []).map((item: any) => ({ request_id: item.request_id, revision: item.revision }))
      if (state.batchSubmitFailure || state.batchSubmitMissingWorkflow) {
        const failure = state.batchSubmitMissingWorkflow
          ? { reason: '「参考生图」有多条可用生图工作流，请在需求中明确指定工作流编号', code: 'IMAGE_WORKFLOW_MISSING' }
          : { reason: '参考图文件缺失或为空', code: 'DEPENDENCY_BLOCKED' }
        return { data: { total: 0, accepted: 0, tasks: [], reused: [],
          skipped: accepted.map((item: any) => ({ request_id: item.request_id, ...failure })), deferred: [] } }
      }
      /* 模拟服务端受理：原图位状态变为生成中，再次读取时由占位卡原位展示。 */
      const acceptedIds = new Set(accepted.map((item: any) => item.request_id))
      state.imageRequests = state.imageRequests.map((row: any) => acceptedIds.has(row.request_id)
        ? { ...row, status: 'generating', status_label: '生成中', selectable: false,
            selectable_reason: '生成中，无需重复提交' }
        : row)
      if (state.imageSummary) {
        state.imageSummary = {
          ...state.imageSummary,
          plan_items: (state.imageSummary.plan_items || []).map((item: any) =>
            item.request_id && acceptedIds.has(item.request_id)
              ? { ...item, status: 'generating', status_label: '生成中' } : item),
        }
      }
      return { data: { total: accepted.length, accepted: accepted.length, tasks: accepted,
        reused: [], skipped: [], deferred: [] } }
    }
    if (path.match(/^\/drama\/image-requests\/.+\/replace$/) && method === 'POST') {
      return { data: { request_id: 'rq1', status: 'placeholder', status_label: '待生成',
        revision: Number(body.revision) + 1, history: [{ revision: body.base_revision }] } }
    }
    if (path.match(/^\/drama\/image-requests\/.+\/restore$/) && method === 'POST') {
      if (body.mode === 'complex') {
        return { data: { request_id: 'rq1', status: 'pending_restore', status_label: '待确认恢复',
          affected_tasks: [{ id: 'job-7', title: '第03段视频', status: 'queued', reason: '引用了旧图' }] } }
      }
      return { data: { request_id: 'rq1', status: 'adopted', status_label: '已采用' } }
    }
    const promptRoute = path.match(/^\/drama\/segments\/([^/]+)\/prompts$/)
    if (promptRoute && method === 'GET') {
      const rows = state.segmentPrompts[promptRoute[1]]
      if (rows) return { data: rows }
      return { data: promptRoute[1] === 's1' ? [prompt] : [] }
    }
    if (path === '/drama/assets/m1/model-preview' && method === 'GET') return { data: state.modelPreview }
    if (path.match(/^\/drama\/queue\/[^/]+\/(cancel|retry|order)$/) && method === 'POST') {
      return { data: state.queue }
    }
    if (path === '/drama/projects/p1/model-assets' && method === 'POST') {
      const row = { id: 'm1', name: '教室课桌', type: '三维模型', has_file: true, version: 1 }
      state.assets = [...state.assets, row]
      state.modelAssets = [...state.modelAssets, row]
      return { data: row }
    }
    if (path === '/drama/segments/s1/asset-requests') return { data: [] }
    if (path === '/drama/projects/p1/roles' && method === 'GET') return { data: state.roles }
    if (path === '/drama/projects/p1/roles' && method === 'POST') {
      const row = { id: 'r2', ...body, version: 1 }
      state.roles = [...state.roles, row]
      return { data: row }
    }
    if (path === '/drama/projects/p1/assets' && method === 'GET') return { data: state.assets }
    if (path === '/drama/projects/p1/assets' && method === 'POST') {
      const row = { id: 'a2', ...body, version: 1 }
      state.assets = [...state.assets, row]
      return { data: row }
    }
    if (path.match(/^\/drama\/projects\/[^/]+\/kb(\/|\?|$)/)) {
      const rows = ['张三', '江上豪庭'].map((name,i)=>({id:'res'+i,name,fields:[],nodes:[],missing:[],aliases:[],
        values:{},category:{name:i?'场地':'人物'},relations:[{id:'edge',label:'居住',direction:i?'in':'out',
          other_id:i?'res0':'res1',other_name:i?'张三':'江上豪庭'}]}))
      if(state.legacyKnowledge&&path.endsWith('/kb?catalog=1'))return {data:{kb:{name:'项目知识库'},categories:[]}}
      if(path.endsWith('/migrate-preview'))return {data:{profiles:[{profile_id:'lp1',type:'道具',name:'钥匙',states:2,media:1}]}}
      if(path.endsWith('/kb?catalog=1'))return {data:{kb:{name:'项目知识库'},
        categories:[{id:'person',code:'person',name:'人物',resource_count:1,fields:[]},{id:'place',name:'场地',code:'place',resource_count:1,fields:[]}],
        catalog:rows.map((r,i)=>({...r,category_id:i?'place':'person',category_name:r.category.name,relation_count:1}))}}
      if(path.endsWith('/search'))return {data:{items:rows,total:2,page:1}}
      if(path.includes('/state?'))return {data:{values:{},missing:[]}}
      if(path.includes('/resources/'))return {data:rows.find(r=>path.endsWith(r.id))}
    }
    if (path.startsWith('/drama/knowledge?include_disabled=1') && method === 'GET') return { data: state.knowledge }
    if (path === '/drama/knowledge' && method === 'GET') return { data: state.knowledge }
    if (path === '/drama/roles/r1' && method === 'PUT') {
      state.roles = state.roles.map(row => row.id === 'r1' ? { ...row, ...body } : row)
      return { data: state.roles[0] }
    }
    if (path === '/drama/assets/a1' && method === 'PUT') {
      state.assets = state.assets.map(row => row.id === 'a1' ? { ...row, ...body } : row)
      return { data: state.assets[0] }
    }
    if (path === '/drama/assets/a1' && method === 'DELETE') {
      state.assets = state.assets.filter(row => row.id !== 'a1')
      return { data: { id: 'a1', status: 'deleted' } }
    }
    if (path === '/drama/assets/a1/file' && method === 'POST') {
      const replaced = { ...state.assets[0], input_name: '新图.png', checksum: 'sha256/new' }
      state.assets = state.assets.map(row => row.id === 'a1' ? replaced : row)
      return { data: replaced }
    }
    if (path === '/drama/knowledge/k1' && method === 'PUT') {
      state.knowledge = state.knowledge.map(row => row.id === 'k1'
        ? { ...row, ...(body.body !== undefined ? { body: body.body } : {}),
            ...(body.enabled !== undefined ? { enabled: body.enabled } : {}),
            revision: row.revision + 1, versions: [{ v: 1 }] }
        : row)
      return { data: state.knowledge[0] }
    }
    if (path === '/drama/knowledge/k1' && method === 'DELETE') {
      state.knowledge = []
      return { data: { id: 'k1', status: 'deleted' } }
    }
    if (path === '/drama/segments/s1/generate' && method === 'POST') {
      return { data: { id: 'job-3', status: 'queued', segment_no: 1, pid: 'A' } }
    }
    if (path === '/drama/episodes/e1/edit-timeline' && method === 'GET') {
      return { data: { initialized: true, revision: 1, title: '剪辑时间线',
        tracks: [], items: [], notices: [] } }
    }
    if (path === '/drama/episodes/e1/edit-export' && method === 'POST') {
      return { data: { episode_id: 'e1', target: body?.target || 'package', path: '/tmp/export.zip',
        download: '/api/drama/exports/export.zip', items: 2, missing: [], manifest: {} } }
    }
    if (path === '/drama/documents/d1' && method === 'PUT') {
      state.docs = state.docs.map(row => row.id === 'd1'
        ? { ...row, ...(body.content !== undefined ? { draft: body.content } : {}),
            ...(body.enabled !== undefined ? { enabled: body.enabled } : {}),
            version: row.version + 1, revision: row.revision + 1 }
        : row)
      return { data: state.docs[0] }
    }
    if (path === '/drama/documents/pd1' && method === 'PUT') {
      state.worldDoc = { ...state.worldDoc, ...(body.enabled !== undefined ? { enabled: body.enabled } : {}),
        version: state.worldDoc.version + 1, revision: state.worldDoc.revision + 1 }
      return { data: state.worldDoc }
    }
    if (path === '/drama/documents/d1/save' && method === 'POST') {
      return { data: { ...state.docs[0], version_no: 2 } }
    }
    if (path === '/drama/prompts/pr1' && method === 'PUT') {
      return { data: { ...prompt, prompt: body.prompt, version: 3, revision: 2 } }
    }
    if (path === '/drama/prompts/pr1/revisions') {
      return { data: { prompt_id: 'pr1', revisions: [
        { v: 1, time: '2026-10-31 10:00:00', pid: 'A', intro: '旧版本', prompt: '旧提示词' },
      ] } }
    }
    if (path === '/drama/prompts/pr1/restore' && method === 'POST') {
      return { data: { ...prompt, prompt: '旧提示词', version: 4, revision: 3 } }
    }
    if (path === '/drama/knowledge/k1/revisions') {
      return { data: { knowledge_id: 'k1', revisions: [
        { v: 1, time: '2026-10-31 10:00:00', title: '旧规则', revision: 1 },
      ] } }
    }
    if (path === '/drama/knowledge/k1/restore' && method === 'POST') {
      return { data: { ...knowledgeRow, title: '旧规则', body: '旧规则正文', versions: [] } }
    }
    if (path === '/drama/prompts/pr1/videos' && method === 'DELETE') {
      return { data: { ...prompt, videos: [], video_status: '' } }
    }
    if (path === '/drama/prompts/pr1' && method === 'DELETE') {
      return { data: { id: 'pr1', status: 'deleted', segment_id: 's1', selected_prompt_id: '' } }
    }
    if (path === '/drama/segments/s1/select-prompt' && method === 'POST') {
      return { data: { segment: { ...segment, selected_prompt_id: 'pr1' }, prompt } }
    }
    const repairPath = path.split('?')[0]
    if (repairPath === '/drama/repair-opinions') {
      const query = new URLSearchParams(path.includes('?') ? path.slice(path.indexOf('?') + 1) : '')
      const locationOf = (target: any, targetType: string) => {
        if (targetType === 'shot') return '镜头 ' + (target.shot || '未记录')
        if (targetType === 'reference') {
          /* 与后台一致：按关键帧提交时位置只记关键帧，图号/需求由当前出现位置补齐。 */
          return ['参考图 ' + (target.reference_name || target.reference_asset_id || '未命名'),
            target.keyframe_id ? '' : target.image_no, target.shot,
            target.frame ? '第 ' + target.frame + ' 帧' : '',
            target.reference_scope === 'shared' ? '修改共享来源' : '仅改本镜'].filter(Boolean).join(' · ')
        }
        if (targetType === 'keyframe') {
          return ['关键帧', target.shot, target.frame ? '第 ' + target.frame + ' 帧' : ''].filter(Boolean).join(' ')
        }
        if (targetType === 'plan') {
          return ['规划 ' + (target.image_no || target.plan_key || '未编号'), target.shot,
            target.frame ? '第 ' + target.frame + ' 帧' : ''].filter(Boolean).join(' · ')
        }
        return [target.image_no || target.request_id || '图位未记录', target.shot,
          target.frame ? '第 ' + target.frame + ' 帧' : ''].filter(Boolean).join(' · ')
      }
      const referenceMatches = (ref: any, target: any) =>
        Boolean((target.reference_asset_id && ref.asset_id === target.reference_asset_id) ||
          (target.reference_media_key && ref.media_key === target.reference_media_key))
      const referenceLocationsOf = (target: any) => {
        const rows: any[] = []
        for (const request of state.imageRequests) {
          ;(request.references || []).forEach((ref: any, index: number) => {
            if (!referenceMatches(ref, target)) return
            rows.push({ request_id: request.request_id, image_no: request.image_no, shot: request.shot,
              frame: request.frame, purpose: ref.purpose, order: ref.order || index + 1 })
          })
        }
        if (!rows.length) {
          rows.push({ request_id: target.request_id || '', image_no: target.image_no || '',
            shot: target.shot || '', frame: target.frame ?? null, keyframe_id: target.keyframe_id || '' })
        }
        return rows
      }
      const referenceSourceOf = (target: any) => {
        for (const request of state.imageRequests) {
          for (const ref of request.references || []) {
            if (!referenceMatches(ref, target)) continue
            return { ...ref, request_id: request.request_id, image_no: request.image_no, current: true }
          }
        }
        return { asset_id: target.reference_asset_id || '', media_key: target.reference_media_key || '',
          name: target.reference_name || '', version: null, request_id: target.request_id || '', current: true }
      }
      const linkedNotesOf = (target: any, targetType: string) => {
        if (targetType === 'reference') {
          const frame = state.keyframes.find((row: any) => row.id === target.keyframe_id ||
            (row.shot === target.shot && Number(row.frame) === Number(target.frame)))
          const image = frame?.reference_images?.find((ref: any) => referenceMatches(ref, target))
          return [...(image?.feedback?.notes || [])]
        }
        if (targetType === 'keyframe') {
          return [...(state.keyframes.find((row: any) => row.id === target.keyframe_id)?.notes || [])]
        }
        if (targetType === 'request') {
          return [...(state.imageRequests.find((row: any) => row.request_id === target.request_id)?.notes || [])]
        }
        return []
      }
      const applyTamper = (item: any) => {
        const copy = JSON.parse(JSON.stringify(item))
        if (state.opinionTamper === 'text') copy.text = copy.text + '（回读被改动）'
        if (state.opinionTamper === 'location') {
          if (copy.target_type === 'request') {
            copy.target.request_id = 'wrong-request'; copy.position.request_id = 'wrong-request'
          } else if (copy.target_type === 'plan') {
            copy.target.plan_key = 'wrong-plan'; copy.position.plan_key = 'wrong-plan'
          } else if (copy.target_type === 'shot') {
            copy.target.shot = 'S99'; copy.position.shot = 'S99'
          } else if (copy.target_type === 'keyframe') {
            copy.target.keyframe_id = 'wrong-frame'; copy.position.keyframe_id = 'wrong-frame'
          } else if (copy.target_type === 'reference') {
            copy.target.keyframe_id = 'wrong-frame'; copy.position.keyframe_id = 'wrong-frame'
            copy.target.request_id = 'wrong-request'; copy.position.request_id = 'wrong-request'
          }
        }
        if (state.opinionTamper === 'revision') copy.base_revision = Number(copy.base_revision || 0) + 50
        return copy
      }
      if (method === 'GET') {
        if (state.opinionGetFailure === '500') throw Object.assign(new Error('意见读取失败：后台内部错误'), { status: 500 })
        if (state.opinionGetFailure === 'network') throw new Error('Failed to fetch')
        if (state.opinionHideReadback) {
          return { data: { items: [], count: 0, total: 0, limit: 100, offset: 0, has_more: false,
            project_id: query.get('project_id') || '', episode_id: query.get('episode_id') || '' } }
        }
        const filters = new Map<string, string>()
        for (const key of ['opinion_id', 'opinion_code', 'client_request_id', 'status', 'target_type',
          'request_id', 'image_no', 'segment_id', 'shot', 'frame', 'keyframe_id', 'reference_asset_id', 'plan_key']) {
          const value = query.get(key)
          if (value !== null && value !== '') filters.set(key, value)
        }
        let rows = [...state.opinions].reverse().map(applyTamper)
        rows = rows.filter((item: any) => {
          if (query.get('project_id') && String(item.project_id) !== query.get('project_id')) return false
          if (query.get('episode_id') && String(item.episode_id) !== query.get('episode_id')) return false
          for (const [key, value] of filters.entries()) {
            if (key === 'segment_id') {
              if (!(item.position?.segment_ids || []).map(String).includes(String(value))) return false
              continue
            }
            if (key === 'status') {
              if (![item.status, item.status_code, item.state].map(String).includes(String(value))) return false
              continue
            }
            if (key === 'frame') {
              if (String(item.position?.frame ?? item.frame ?? '') !== String(value)) return false
              continue
            }
            const candidates = [item[key], item.target?.[key], item.position?.[key]]
            if (!candidates.some(candidate => candidate !== undefined && candidate !== null && String(candidate) === String(value))) return false
          }
          return true
        })
        return { data: { items: rows, count: rows.length, total: rows.length,
          limit: Number(query.get('limit') || 100), offset: 0, has_more: false,
          status_options: ['待处理', '待返修', '已处理'],
          target_types: ['request', 'plan', 'shot', 'keyframe', 'reference'],
          project_id: query.get('project_id') || '', episode_id: query.get('episode_id') || '' } }
      }
      if (method === 'POST') {
        const postBody = body || {}
        const clientId = String(postBody.client_request_id || '')
        const existing = state.opinions.find((item: any) => clientId && item.client_request_id === clientId)
        if (existing) {
          if (existing.text === postBody.text && JSON.stringify(existing.target) === JSON.stringify(postBody.target || {})) {
            return { data: { ...JSON.parse(JSON.stringify(existing)), created: false, reused: true,
              deduplicated: true, readback: { verified: true } } }
          }
          throw Object.assign(new Error('IDEMPOTENCY_CONFLICT：同一请求编号已用于意见 ' + existing.opinion_code +
            '，内容不同；请按原意见编号回读或换新请求'), { status: 409, code: 'IDEMPOTENCY_CONFLICT' })
        }
        if (state.opinionFailure === 'save-failed') {
          state.opinionFailure = ''
          throw Object.assign(new Error('意见保存失败：后台暂时无法写入，请稍后重试'), { status: 503, code: 'OPINION_SAVE_FAILED' })
        }
        if (state.opinionFailure === 'target-replaced') {
          state.opinionFailure = ''
          const target = postBody.target || {}
          if (postBody.target_type === 'keyframe' && target.keyframe_id) {
            const replaced = state.keyframes.find((row: any) => row.id === target.keyframe_id)
            state.keyframes = state.keyframes.map((row: any) => row.id === target.keyframe_id
              ? { ...row, current: false, status: 'replaced' } : row)
            state.keyframes.push({ ...(replaced || {}), id: 'f2', status: 'pending', current: true,
              notes: [], reference_images: [], changed_references: [] })
          }
          throw Object.assign(new Error('关键帧 ' + (target.keyframe_id || '') +
            ' 已不是当前版本，当前关键帧为 f2；请刷新后按当前关键帧重新选择'),
          { status: 409, code: 'TARGET_CONFLICT' })
        }
        if (state.opinionFailure === 'version-conflict') {
          state.opinionFailure = ''
          const target = postBody.target || {}
          let currentRevision = Number(postBody.base_revision || 0) + 1
          if (postBody.target_type === 'request' && target.request_id) {
            state.imageRequests = state.imageRequests.map((row: any) => row.request_id === target.request_id
              ? { ...row, revision: Number(row.revision || 0) + 1 } : row)
            currentRevision = Number(state.imageRequests.find((row: any) => row.request_id === target.request_id)?.revision || currentRevision)
          } else if (postBody.target_type === 'plan' && state.imageSummary?.adopted?.image_plan) {
            state.imageSummary = { ...state.imageSummary, adopted: { ...state.imageSummary.adopted,
              image_plan: { ...state.imageSummary.adopted.image_plan,
                revision: Number(state.imageSummary.adopted.image_plan.revision || 0) + 1 } } }
            currentRevision = Number(state.imageSummary.adopted?.image_plan?.revision || currentRevision)
          }
          throw Object.assign(new Error('版本已变化：提交时修订 ' + (postBody.base_revision ?? '未记录') +
            '，当前修订 ' + currentRevision + '（' + locationOf(target, postBody.target_type) + '）；请刷新后重试'),
          { status: 409, code: 'VERSION_CONFLICT' })
        }
        if (state.opinionFailure === 'idempotency-conflict') {
          state.opinionFailure = ''
          throw Object.assign(new Error('同一请求编号已用于另一条意见 OP-9999；请先按原意见编号回读，或修改内容后重新提交'),
            { status: 409, code: 'IDEMPOTENCY_CONFLICT' })
        }
        const ambiguousTarget = postBody.target || {}
        if (postBody.target_type === 'keyframe' && ambiguousTarget.keyframe_id
          && !ambiguousTarget.request_id && !ambiguousTarget.image_no) {
          const ambiguousFrame = state.keyframes.find((row: any) => row.id === ambiguousTarget.keyframe_id)
          const atPosition = ambiguousFrame ? state.imageRequests.filter((row: any) =>
            Number(row.frame || 0) === Number(ambiguousFrame.frame || 0) &&
            String(row.shot || '') === String(ambiguousFrame.shot || '') &&
            (row.segment_ids || []).map(String).includes(String(ambiguousFrame.segment_id || ''))) : []
          if (atPosition.length > 1) {
            throw Object.assign(new Error('关键帧 ' + ambiguousTarget.keyframe_id +
              '（镜头 ' + ambiguousFrame.shot + '，第 ' + ambiguousFrame.frame + ' 帧）当前位置有多张图片需求共用这一帧画面，' +
              '无法确定对应哪一张；请按图片需求编号或图位选择后再提交'),
            { status: 409, code: 'TARGET_CONFLICT' })
          }
        }
        const seq = ++state.opinionSeq
        const opinionId = 'op-' + seq
        const opinionCode = 'OP-' + String(1000 + seq)
        const target = JSON.parse(JSON.stringify(postBody.target || {}))
        const targetType = String(postBody.target_type || 'request')
        const meta = state.reviewNoteMeta || {}
        const operator = meta.operator || '剪辑'
        const created = meta.created || ('2026-12-15T12:00:' + String(seq).padStart(2, '0'))
        const linkedNotes = linkedNotesOf(target, targetType)
        const rejecting = Boolean(postBody.reject) && (targetType === 'keyframe' || targetType === 'reference')
        const status = rejecting ? '待返修' : '待处理'
        const stateCode = rejecting ? 'rework' : 'open'
        const position: any = {
          project_id: postBody.project_id || 'p1', episode_id: postBody.episode_id || 'e1',
          segment_id: (target.segment_ids || [])[0] || '', segment_ids: target.segment_ids || [],
          shot: target.shot || '', frame: target.frame ?? null, request_id: target.request_id || '',
          image_no: target.image_no || '', plan_key: target.plan_key || '',
          keyframe_id: target.keyframe_id || '', reference_asset_id: target.reference_asset_id || '',
          reference_scope: target.reference_scope || '',
        }
        const canonicalTarget = targetType === 'reference' && target.keyframe_id
          ? { ...target, request_id: '', image_no: '' } : target
        const canonicalPosition = targetType === 'reference' && target.keyframe_id
          ? { ...position, request_id: '', image_no: '' } : position
        const opinion: any = {
          opinion_id: opinionId, opinion_code: opinionCode, client_request_id: clientId,
          project_id: position.project_id, episode_id: position.episode_id,
          target_type: targetType, target: canonicalTarget, position: canonicalPosition,
          text: postBody.text, base_revision: postBody.base_revision ?? null,
          status, state: stateCode, status_code: stateCode, status_label: status,
          submitted_at: created, submitted_by: operator, operator,
          rolled_back: rejecting ? (meta.reverted ?? false) : false,
          reject: rejecting, source: 'opinion',
          notes: linkedNotes,
          reference_source: targetType === 'reference' ? referenceSourceOf(target) : null,
          reference_locations: targetType === 'reference' ? referenceLocationsOf(target) : null,
          snapshot: { target_type: targetType, shot: target.shot || '', frame: target.frame ?? null,
            request_id: target.request_id || '', image_no: target.image_no || '',
            plan_key: target.plan_key || '', keyframe_id: target.keyframe_id || '',
            reference_asset_id: target.reference_asset_id || '', reference_scope: target.reference_scope || '' },
        }
        if (rejecting) {
          const newNote = { id: 'note-' + opinionId, text: postBody.text, operator, created,
            reverted: false, opinion_id: opinionId, opinion_code: opinionCode }
          if (targetType === 'keyframe') {
            state.keyframes = state.keyframes.map((row: any) => row.id === target.keyframe_id
              ? { ...row, status: 'changes_requested', notes: [...(row.notes || []), newNote] } : row)
          } else if (targetType === 'reference') {
            state.keyframes = state.keyframes.map((row: any) => row.id === target.keyframe_id
              ? { ...row, reference_images: (row.reference_images || []).map((ref: any) => referenceMatches(ref, target)
                ? { ...ref, feedback: { status: 'changes_requested', notes: [...(ref.feedback?.notes || []), newNote] } } : ref) }
              : row)
          }
          opinion.notes = [...linkedNotes, newNote]
        }
        state.opinions.push(opinion)
        if (state.opinionFailure === 'network-after-save') {
          state.opinionFailure = ''
          throw new Error('Failed to fetch')
        }
        if (state.opinionFailure === 'unverified') {
          state.opinionFailure = ''
          throw Object.assign(new Error('意见可能已保存，但回读核对未确认（' + opinionCode +
            '）；请按请求编号回读，不要重复提交'), { status: 503, code: 'OPINION_UNVERIFIED' })
        }
        return { data: { ...JSON.parse(JSON.stringify(opinion)), created: true, reused: false,
          deduplicated: false, readback: { verified: true } } }
      }
    }
    return { data: null }
  })
  return { api, calls, state }
}

async function mountPage(view = 'projects') {
  const setup = makeApi()
  const wrapper = mount(DramaWorkspace, { props: { api: setup.api as any, view } })
  await flushPromises()
  return { wrapper, ...setup }
}

async function switchView(wrapper: any, view: string) {
  await wrapper.setProps({ view })
  await flushPromises()
}

async function openProject(wrapper: any) {
  await wrapper.find('.drama-card').trigger('click')
  await flushPromises()
}

async function enterStoryboard(wrapper: any) {
  await click(wrapper, '进入分镜')
}

function button(wrapper: any, text: string, index = 0) {
  const found = wrapper.findAll('button').filter((item: any) => item.text().trim() === text)
  return found[index]
}

async function click(wrapper: any, text: string, index = 0) {
  const target = button(wrapper, text, index)
  expect(target, '找不到按钮：' + text).toBeTruthy()
  await target.trigger('click')
  await flushPromises()
}

function requestCard(wrapper: any, imageNo: string) {
  const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
  const card = timeline.findAll('.storyboard-request').find((item: any) =>
    item.find('.storyboard-request-no').exists() && item.get('.storyboard-request-no').text() === imageNo)
  expect(card, '找不到图片需求卡：' + imageNo).toBeTruthy()
  return card!
}

function opinionComposer(wrapper: any, target: string, index = 0) {
  const nodes = wrapper.findAll(`[data-opinion-target="${target}"]`)
  expect(nodes[index], '找不到意见输入区：' + target).toBeTruthy()
  return nodes[index]
}

async function submitOpinionIn(composer: any, text: string) {
  await composer.get('textarea').setValue(text)
  const submit = composer.findAll('button').find((item: any) => item.text().trim() === '提交意见')
  expect(submit, '找不到提交意见按钮').toBeTruthy()
  await submit!.trigger('click')
  await flushPromises()
}

function opinionPostCalls(calls: Array<{ path: string; method: string; body: any }>) {
  return calls.filter(call => call.path === '/drama/repair-opinions' && call.method === 'POST')
}

function keyframeStatusTag(wrapper: any) {
  const composer = wrapper.get('[data-opinion-target="keyframe"]').element as HTMLElement
  return composer.closest('.readbox')?.querySelector('.drama-inline .drama-tag')?.textContent?.trim() || ''
}

async function editMarkdown(wrapper: any) {
  const tabs = wrapper.findAll('.drama-modal .doc-tabs button')
  const target = tabs.find((item: any) => item.text().trim() === '编辑')
  expect(target, '找不到编辑页签').toBeTruthy()
  await target.trigger('click')
  await flushPromises()
}

/* 下面的第一集快照来自 2026-12-14 只读取证（temp/证据_2026-12-14.md 第 2 节）：
   10 个分镜段覆盖 S01–S12，共 12 条普通登记；3 条母版可生成，9 条关键帧分别等对应母版生效。
   页面级用例只复现登记与展示，不发起真实生成，也不改生产数据。 */
const EP1_MASTER_IDS = {
  S01: 'f205a73a39404a3c855e97d99b3c4d51',
  S06: '54289adb871d491ba17467035703264b',
  S09: '63ff1820e9ba4fe0ba1819006f274b7e',
} as const
const EP1_ACTOR_ASSET_ID = '9f0c8f67ad0c4b2995da285a37d8a56c'
const EP1_SEGMENTS = [
  { id: 'e6d36f3ca85349a580eb214f093e59d1', no: 1, duration: 7,
    shot_coverage: [{ shot: 'S01', start: 0, end: 7 }] },
  { id: 'f56295c42f944dbd80f1b352e0b96243', no: 2, duration: 6,
    shot_coverage: [{ shot: 'S02', start: 0, end: 3 }, { shot: 'S03', start: 3, end: 6 }] },
  { id: '1cc53f3887644afc9880ce7f14c0be75', no: 3, duration: 5,
    shot_coverage: [{ shot: 'S04', start: 0, end: 5 }] },
  { id: '6ff9688b1d044adc867e9a27fbf01b79', no: 4, duration: 6,
    shot_coverage: [{ shot: 'S05', start: 0, end: 6 }] },
  { id: '8de0acd1fd8a40f69fa7f8dfd63d7371', no: 5, duration: 7,
    shot_coverage: [{ shot: 'S06', start: 0, end: 3 }, { shot: 'S07', start: 3, end: 7 }] },
  { id: '08acf8be9fe040f59b37de4e3fff5a00', no: 6, duration: 5,
    shot_coverage: [{ shot: 'S08', start: 0, end: 5 }] },
  { id: '9cad89ef8b1a4fada75fc0ca53318be5', no: 7, duration: 6,
    shot_coverage: [{ shot: 'S09', start: 0, end: 6 }] },
  { id: '816647b8167a4c03a1f6517f15366b13', no: 8, duration: 5,
    shot_coverage: [{ shot: 'S10', start: 0, end: 5 }] },
  { id: 'ea3ff7de3d244ecfa20dc568b623ecb2', no: 9, duration: 8,
    shot_coverage: [{ shot: 'S11', start: 0, end: 8 }] },
  { id: '784b584e2e8842aeb99335b7af77083b', no: 10, duration: 8,
    shot_coverage: [{ shot: 'S12', start: 0, end: 8 }] },
]
function withEpisodeOneAssets(state: any) {
  state.assets = [...state.assets, {
    id: EP1_ACTOR_ASSET_ID, name: '夏海身份发型服装锁定', type: '人物参考',
    cat1: '角色定妆', owner: '夏海', media_key: 'sha256/9f0c8f67', version: 2, has_file: true,
  }]
}
function episodeOneRequests() {
  const segmentId = (index: number) => EP1_SEGMENTS[index - 1].id
  const masterPurpose = (master: 'S01' | 'S06' | 'S09') => master === 'S01' ? '同场景母版画风参考'
    : master === 'S06' ? '同步道母版画风参考' : '同海岸母版画风参考'
  const masterRef = (order: number, master: 'S01' | 'S06' | 'S09') => ({
    order, request_id: EP1_MASTER_IDS[master], purpose: masterPurpose(master),
    source_image_no: 'EP1-' + master + '-M1', state: 'pending', status: 'blocked',
    status_label: '待生成',
    reason: '等待来源需求 EP1-' + master + '-M1 生成生效（当前：待生成）',
  })
  const actorRef = (order: number, purpose: string) => ({
    order, asset_id: EP1_ACTOR_ASSET_ID, version: 2, media_key: 'sha256/9f0c8f67',
    purpose, state: 'resolved', status_label: '已生效',
  })
  const keyframe = (imageNo: string, shot: string, segmentIndex: number,
    master: 'S01' | 'S06' | 'S09', references: any[]) => ({
    request_id: 'keyframe-' + shot, image_no: imageNo, shot, frame: 1,
    segment_ids: [segmentId(segmentIndex)], status: 'blocked', status_label: '参考未就绪',
    revision: 1, selectable: false,
    selectable_reason: '等待上游图片生成并生效：EP1-' + master + '-M1',
    missing: references.filter(item => item.request_id).map(item => ({
      order: item.order, purpose: item.purpose, request_id: item.request_id,
      source_image_no: item.source_image_no, reason: item.reason, state: item.state,
    })),
    references,
  })
  return [
    { request_id: EP1_MASTER_IDS.S01, image_no: 'EP1-S01-M1', shot: 'S01', frame: 1,
      segment_ids: [segmentId(1)], status: 'ready', status_label: '待生成', revision: 3,
      selectable: true, missing: [], references: [] },
    { request_id: EP1_MASTER_IDS.S06, image_no: 'EP1-S06-M1', shot: 'S06', frame: 1,
      segment_ids: [segmentId(5)], status: 'ready', status_label: '待生成', revision: 1,
      selectable: true, missing: [], references: [] },
    { request_id: EP1_MASTER_IDS.S09, image_no: 'EP1-S09-M1', shot: 'S09', frame: 1,
      segment_ids: [segmentId(7)], status: 'ready', status_label: '待生成', revision: 1,
      selectable: true, missing: [], references: [] },
    keyframe('EP1-S02-K1', 'S02', 2, 'S01', [actorRef(1, '夏海身份发型服装锁定'), masterRef(2, 'S01')]),
    keyframe('EP1-S03-K1', 'S03', 2, 'S01', [masterRef(1, 'S01')]),
    keyframe('EP1-S04-K1', 'S04', 3, 'S01', [actorRef(1, '夏海身份锁定'), masterRef(2, 'S01')]),
    keyframe('EP1-S05-K1', 'S05', 4, 'S01', [actorRef(1, '夏海身份锁定'), masterRef(2, 'S01')]),
    keyframe('EP1-S07-K1', 'S07', 5, 'S06', [actorRef(1, '夏海身份锁定'), masterRef(2, 'S06')]),
    keyframe('EP1-S08-K1', 'S08', 6, 'S06', [actorRef(1, '夏海身份锁定'), masterRef(2, 'S06')]),
    keyframe('EP1-S10-K1', 'S10', 8, 'S09', [masterRef(1, 'S09')]),
    keyframe('EP1-S11-K1', 'S11', 9, 'S09', [actorRef(1, '夏海身份锁定'), masterRef(2, 'S09')]),
    keyframe('EP1-S12-K1', 'S12', 10, 'S09', [actorRef(1, '夏海身份锁定'), masterRef(2, 'S09')]),
  ]
}

describe('DramaWorkspace 页面功能', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })

  it('显示项目卡片、打开项目并进入分镜', async () => {
    const { wrapper, calls } = await mountPage()
    expect(wrapper.text()).toContain('短剧项目')
    expect(wrapper.text()).toContain('异界驻人间办事处')
    expect(wrapper.text()).toContain('3 集')
    expect(wrapper.text()).toContain('30 段')
    expect(wrapper.text()).toContain('运行模式：空闲')

    await openProject(wrapper)
    expect(wrapper.text()).toContain('第01集')
    expect(wrapper.text()).toContain('本集详情')
    await enterStoryboard(wrapper)
    expect(wrapper.text()).toContain('第01段')
    expect(wrapper.text()).toContain('提示词 A')
    expect(calls.map(call => call.path)).toEqual(expect.arrayContaining([
      '/drama/projects/p1',
      '/drama/episodes/e1/documents',
      '/drama/episodes/e1/segments',
      '/drama/segments/s1/prompts',
    ]))
  })

  it('分镜台时间轴展示参考图版本并可针对参考图提意见', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, shot_coverage: [{ shot: 'S01', start: 0, end: 5 }] }]
    state.keyframes = [{
      id: 'f1', segment_id: 's1', shot: 'S01', frame: 1, status: 'pending', current: true,
      changed_references: [], notes: [],
      reference_images: [{ asset_id: 'a1', media_key: 'old-image', name: '定妆照',
        purpose: '人物参考', used_in_video: true, newly_generated: true }],
    }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const scrollPort = timeline.get('.storyboard-track-scroll').element as HTMLElement
    Object.defineProperties(scrollPort, { clientWidth: { value: 100 }, scrollWidth: { value: 240 } })
    await timeline.get('.storyboard-track-scroll').trigger('scroll')
    const overview = timeline.get('[role="scrollbar"]')
    vi.spyOn(overview.element, 'getBoundingClientRect').mockReturnValue({ left: 0, width: 240 } as DOMRect)
    const pointer = (target: Element, type: string, x: number) => target.dispatchEvent(
      new MouseEvent(type, { clientX: x, button: 0, bubbles: true }),
    )
    pointer(overview.get('.storyboard-overview-window').element, 'pointerdown', 50)
    pointer(overview.element, 'pointermove', 90)
    pointer(overview.element, 'pointerup', 90)
    expect(scrollPort.scrollLeft).toBeCloseTo(40)
    await timeline.get('.storyboard-track-scroll').trigger('scroll')
    pointer(overview.get('.storyboard-overview-edge.right').element, 'pointerdown', 140)
    pointer(overview.element, 'pointermove', 110)
    await flushPromises()
    pointer(overview.element, 'pointerup', 110)
    expect(Number((timeline.get('input[type=range]').element as HTMLInputElement).value)).toBeGreaterThan(48)
    expect(timeline.text()).toContain('已用于视频生成')
    await timeline.get('button[title="定妆照 · 人物参考"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('.storyboard-reference-preview').attributes('src')).toContain('reference_id=a1')
    const referenceEditor = wrapper.findAll('textarea').find(node => node.element.parentElement?.textContent?.includes('参考图意见'))
    expect(referenceEditor).toBeTruthy()
    await referenceEditor!.setValue('保留同一套定妆')
    await click(wrapper, '提交意见')
    const post = calls.find(call => call.path === '/drama/repair-opinions' && call.method === 'POST')
    expect(post?.body).toMatchObject({
      project_id: 'p1', episode_id: 'e1', target_type: 'reference',
      target: { reference_asset_id: 'a1', reference_media_key: 'old-image', reference_scope: 'shot',
        keyframe_id: 'f1', shot: 'S01', frame: 1, segment_ids: ['s1'] },
      text: '保留同一套定妆', reject: true,
    })
    expect(String(post?.body.client_request_id || '')).toMatch(/^ui-/)
    const result = wrapper.get('[data-opinion-result]')
    expect(result.text()).toContain('已提交意见 OP-1001')
    expect(result.text()).toContain('参考图 定妆照')
    expect(result.text()).toContain('仅改本镜')
    expect(result.text()).toContain('处理状态：待返修')
    expect(result.text()).toContain('提交时间：2026-12-15T12:00:01')
  })

  it('参考图片行按需求引用显示待生成空白图框，已挂到关键帧的成品参考不重复', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.keyframes = [{
      id: 'f1', segment_id: 's1', shot: 'S03', frame: 1, status: 'pending', current: true,
      changed_references: [], notes: [],
      reference_images: [{ asset_id: 'a1', media_key: 'old-image', name: '定妆照',
        purpose: '人物参考', used_in_video: true, newly_generated: false }],
    }]
    state.imageRequests = [
      { request_id: 'rq1', image_no: 'S03 K2', shot: 'S03', frame: 2, segment_ids: ['s1'],
        status: 'ready', status_label: '待生成', revision: 2, selectable: true,
        references: [
          { asset_id: 'a2', name: '母版空景', purpose: '母版参考', status: '已就绪' },
          { asset_id: 'a1', media_key: 'old-image', name: '定妆照', purpose: '人物参考', status: '已生效' },
        ] },
      { request_id: 'rq2', image_no: 'S03 K3', shot: 'S03', frame: 3, segment_ids: ['s1'],
        status: 'blocked', status_label: '待补料', revision: 1, selectable: false,
        references: [{ asset_id: 'a3', name: '夏海定妆', purpose: '定妆参考' }] },
    ]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const row = timeline.get('.storyboard-track-references')
    /* 已挂到关键帧的成品参考仍按原样显示图片按钮。 */
    expect(row.findAll('.storyboard-picture').length).toBe(1)
    const placeholders = row.findAll('.storyboard-reference-plan')
    expect(placeholders.length).toBe(2)
    /* 占位卡是空白图框观感：参考标记、状态和名称，用途与来源在浮窗里看。 */
    expect(placeholders[0].find('.storyboard-reference-slot-badge').text()).toBe('参考')
    const texts = placeholders.map(item => item.text()).join('\n')
    expect(texts).toContain('母版空景')
    expect(texts).toContain('已就绪')
    expect(texts).toContain('夏海定妆')
    /* 同素材已有成品参考时不再补一张占位卡。 */
    expect(texts).not.toContain('定妆照')

    /* 占位卡浮窗：名称、用途、状态、来源需求与出图后去向。 */
    await placeholders[0].trigger('mouseenter')
    await flushPromises()
    let popover = wrapper.get('[role="tooltip"]')
    expect(popover.text()).toContain('母版空景')
    expect(popover.text()).toContain('母版参考')
    expect(popover.text()).toContain('已就绪')
    expect(popover.text()).toContain('来源需求 S03 K2')
    expect(popover.text()).toContain('出图后自动挂到关键帧')
    await placeholders[0].trigger('mouseleave')
    await flushPromises()

    /* 成品图卡也有浮窗，点击仍沿用大图预览。 */
    const finished = row.get('.storyboard-picture')
    await finished.trigger('mouseenter')
    await flushPromises()
    popover = wrapper.get('[role="tooltip"]')
    expect(popover.text()).toContain('定妆照')
    expect(popover.text()).toContain('人物参考')
    expect(popover.text()).toContain('已用于视频生成')
    expect(popover.text()).toContain('来源需求 S03 K2')
    expect(popover.text()).toContain('出图后自动挂到关键帧')
    await finished.trigger('mouseleave')
    await flushPromises()
    await finished.trigger('click')
    await flushPromises()
    expect(wrapper.get('.storyboard-reference-preview').attributes('src')).toContain('reference_id=a1')

    /* 点占位卡沿用现有图片需求详情，不新开交互。 */
    await placeholders[0].trigger('click')
    await flushPromises()
    const detail = wrapper.get('.storyboard-request-detail')
    expect(detail.text()).toContain('S03 K2')
    expect(detail.text()).toContain('母版空景')
  })

  it('时间轴行内显示真实成品和已就绪参考图，不把旧图冒充为当前成品', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    const frameFile = { asset_id: 'same-frame', media_key: 'sha256/same' }
    state.keyframes = [{ id: 'f1', segment_id: 's1', shot: 'S03', frame: 1, status: 'confirmed',
      current: true, image: frameFile, changed_references: [], notes: [], reference_images: [] }]
    state.imageRequests = [
      { request_id: 'r-master', image_no: 'EP1-S03-M1', shot: 'S03', segment_ids: ['s1'], revision: 9,
        status: 'adopted', status_label: '已生效', selectable: false,
        actual: { asset_id: 'real-master', media_key: 'sha256/master', mime: 'image/png' } },
      { request_id: 'r-frame', image_no: 'EP1-S03-K1', shot: 'S03', frame: 1, segment_ids: ['s1'],
        status: 'adopted', revision: 6, selectable: false, actual: frameFile },
      { request_id: 'r-next', image_no: 'EP1-S03-K2', shot: 'S03', frame: 2, segment_ids: ['s1'],
        status: 'ready', revision: 3, selectable: true, references: [
          { request_id: 'r-master', source_image_no: 'EP1-S03-M1', asset_id: 'real-master',
            media_key: 'sha256/master', version: 2, state: 'resolved', status_label: '已生效' },
          { request_id: 'r-absent', source_image_no: 'EP1-S04-M1', state: 'pending', status_label: '待生成' },
        ] },
      { request_id: 'r-old', image_no: 'EP1-S03-K3', shot: 'S03', frame: 3, segment_ids: ['s1'],
        status: 'rework', status_label: '待返修', revision: 4, selectable: false,
        actual: { asset_id: 'old-only', media_key: 'sha256/old' } },
    ]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const references = timeline.get('.storyboard-track-references')
    const frames = timeline.get('.storyboard-track-keyframes')
    const masterUrl = '/api/drama/assets/real-master/file?v=sha256%2Fmaster'
    const thumbnailUrl = '/api/drama/assets/real-master/preview?v=sha256%2Fmaster'
    expect(references.get('.storyboard-reference-plan img').attributes('src')).toBe(thumbnailUrl)
    expect(references.findAll('.storyboard-reference-plan img')).toHaveLength(1)
    expect(references.text()).toContain('待生成')
    expect(frames.get('.storyboard-request-result img').attributes('src')).toBe(thumbnailUrl)
    expect(frames.findAll('img')).toHaveLength(2) // 新母版 + 已有关键帧；同一图位不重复预览
    expect(frames.get('.storyboard-picture img').attributes('src')).toBe('/api/drama/assets/same-frame/preview?v=sha256%2Fsame')
    expect(frames.html()).not.toContain('/old-only/file')
    expect(requestCard(wrapper, 'EP1-S03-K2').get('input').attributes('disabled')).toBeUndefined()

    const tile = frames.get('.storyboard-result-card')
    await tile.trigger('mouseenter')
    await flushPromises()
    expect(wrapper.get('[role="tooltip"]').text()).toContain('EP1-S03-M1')
    expect(tile.get('.storyboard-request-result').attributes('aria-pressed')).toBe('false')
    await tile.get('.storyboard-request-result').trigger('click')
    await flushPromises()
    expect(tile.get('.storyboard-request-result').attributes('aria-pressed')).toBe('true')
    expect(tile.classes()).toContain('image-selected')
    expect(wrapper.get('.storyboard-request-detail a').attributes('href')).toBe(masterUrl)
    expect(wrapper.find('.storyboard-zoom-panel img').exists()).toBe(false)
    await tile.get('.storyboard-zoom-button').trigger('click')
    await flushPromises()
    expect(wrapper.get('.storyboard-zoom-panel img').attributes('src')).toBe(masterUrl)
    await wrapper.get('[aria-label="关闭原图"]').trigger('click')
    expect(wrapper.find('.storyboard-zoom-panel img').exists()).toBe(false)
    await frames.get('.storyboard-request-result img').trigger('error')
    expect(frames.get('.storyboard-request-result').text()).toContain('预览不可用')
    expect(frames.find('.storyboard-request-result img').exists()).toBe(false)
  })

  it('参考图已有成品时不重复生成占位卡', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.keyframes = [{
      id: 'f1', segment_id: 's1', shot: 'S03', frame: 1, status: 'pending', current: true,
      changed_references: [], notes: [],
      reference_images: [{ asset_id: 'a1', media_key: 'old-image', name: '定妆照',
        purpose: '人物参考', used_in_video: true, newly_generated: false }],
    }]
    state.imageRequests = [{ request_id: 'rq1', image_no: 'S03 K2', shot: 'S03', frame: 2,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 1, selectable: true,
      references: [{ asset_id: 'a1', media_key: 'old-image', name: '定妆照',
        purpose: '人物参考', status: '已生效' }] }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const row = wrapper.get('[aria-label="分镜台时间轴"]').get('.storyboard-track-references')
    expect(row.findAll('.storyboard-picture').length).toBe(1)
    expect(row.findAll('.storyboard-reference-plan').length).toBe(0)
  })

  it('参考占位按引用自带状态显示生成中、素材已就绪与待生成', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.imageRequests = [{ request_id: 'rq1', image_no: 'S03 K2', shot: 'S03', frame: 2,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 1, selectable: true,
      references: [
        { asset_id: 'b1', name: '母版空景', purpose: '母版参考', status: '生成中' },
        { asset_id: 'b2', name: '夏海定妆', purpose: '定妆参考', media_key: 'sha256/b2' },
        { asset_id: 'b3', name: '道具参考', purpose: '道具参考' },
      ] }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const cards = wrapper.get('[aria-label="分镜台时间轴"]').findAll('.storyboard-reference-plan')
    expect(cards.length).toBe(3)
    const byName = (name: string) => cards.find(card => card.text().includes(name))!
    expect(byName('母版空景').text()).toContain('生成中')
    expect(byName('夏海定妆').text()).toContain('素材已就绪待出图')
    expect(byName('道具参考').text()).toContain('待生成')
    expect(byName('道具参考').classes()).toContain('waiting-plan')
  })

  it('没有需求引用时参考图片行不显示空占位卡', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.imageRequests = [{ request_id: 'rq1', image_no: 'S03 K2', shot: 'S03', frame: 2,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 1, selectable: true,
      references: [] }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const row = wrapper.get('[aria-label="分镜台时间轴"]').get('.storyboard-track-references')
    expect(row.findAll('.storyboard-reference-plan').length).toBe(0)
  })

  it('浮窗和详情按人话显示结构化提示词，未知结构用缩进 JSON，不出现对象占位文字', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.imageRequests = [{ request_id: 'rq1', image_no: 'S03 K2', shot: 'S03', frame: 2,
      segment_ids: ['s1'], status: 'pending', status_label: '待生成', revision: 1, selectable: true,
      missing: [],
      prompt: {
        gen_prompt: '孟超站在走廊尽头\n手里攥着那封信',
        negative_prompt: '模糊、多余手指',
        gen_mode: 'text_to_image',
        image_width: 1024,
        image_height: 768,
        custom_style: { tier: 2 },
      } }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.text()).not.toContain('[object Object]')
    const card = timeline.get('.storyboard-request')
    await card.trigger('mouseenter')
    await flushPromises()
    const popover = wrapper.get('[role="tooltip"]')
    const text = popover.text()
    /* 正文保留换行，负向提示词、生成方式和尺寸分开显示。 */
    expect(text).toContain('孟超站在走廊尽头\n手里攥着那封信')
    expect(text).toContain('负向提示词')
    expect(text).toContain('模糊、多余手指')
    expect(text).toContain('生成方式')
    expect(text).toContain('文生图')
    expect(text).toContain('1024 × 768')
    expect(text).not.toContain('[object Object]')
    /* 未识别字段仍按带缩进的 JSON 显示，内容不丢。 */
    const code = popover.get('.storyboard-pop-code')
    expect(code.text()).toContain('"custom_style"')
    expect(code.text()).toContain('"tier": 2')
    expect(code.text()).toContain('\n')
    await card.trigger('mouseleave')
    await flushPromises()

    await card.trigger('click')
    await flushPromises()
    const detail = wrapper.get('.storyboard-request-detail')
    expect(detail.text()).toContain('手里攥着那封信')
    expect(detail.text()).toContain('模糊、多余手指')
    expect(detail.text()).not.toContain('[object Object]')
  })

  it('缺料按第几张、用途和原因显示，缺料用中性提示，只有失败才标红', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.imageRequests = [
      { request_id: 'rq1', image_no: 'S03 K2', shot: 'S03', frame: 2, segment_ids: ['s1'],
        status: 'blocked', status_label: '待补料', revision: 1, selectable: false,
        selectable_reason: '上游 S03 K1 尚未生效', references: [],
        missing: [
          { order: 2, purpose: '同步道母版画风参考', reason: '参考图没有可用文件', request_id: 'rq9' },
          { order: 0, purpose: '提示词', reason: '生图提示词尚未提交' },
        ] },
      { request_id: 'rq2', image_no: 'S03 K3', shot: 'S03', frame: 3, segment_ids: ['s1'],
        status: 'failed', status_label: '生成失败', revision: 1, selectable: false,
        references: [], missing: [] },
    ]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.text()).not.toContain('[object Object]')
    const cards = timeline.findAll('.storyboard-request')
    await cards[0].trigger('mouseenter')
    await flushPromises()
    let popover = wrapper.get('[role="tooltip"]')
    expect(popover.text()).toContain('第2张：同步道母版画风参考（参考图没有可用文件）')
    expect(popover.text()).toContain('提示词（生图提示词尚未提交）')
    expect(popover.text()).toContain('上游 S03 K1 尚未生效')
    expect(popover.text()).not.toContain('[object Object]')
    /* 缺料是待补提示，不是报错。 */
    expect(popover.find('.storyboard-pop-missing').exists()).toBe(true)
    expect(popover.find('.drama-error').exists()).toBe(false)
    await cards[0].trigger('mouseleave')
    await flushPromises()

    /* 只有真正的生成失败才用错误样式。 */
    await cards[1].trigger('mouseenter')
    await flushPromises()
    popover = wrapper.get('[role="tooltip"]')
    expect(popover.find('.drama-error').exists()).toBe(true)
    expect(popover.text()).toContain('生成失败')
  })

  it('打开没有集的项目时清空上一个项目的分镜', async () => {
    const { wrapper } = await mountPage()
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    expect(wrapper.text()).toContain('第一段分镜介绍')

    await click(wrapper, '全部项目')
    await flushPromises()
    const cards = wrapper.findAll('.drama-card')
    expect(cards.length).toBe(2)
    await cards[1].trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('空项目')
    expect(wrapper.text()).not.toContain('第一段分镜介绍')
    expect(wrapper.text()).not.toContain('提示词 A')
  })

  it('新建文档、分镜段和提示词', async () => {
    const { wrapper, calls } = await mountPage()
    await openProject(wrapper)

    await click(wrapper, '新建文档')
    await wrapper.find('input[placeholder="文档标题"]').setValue('新文档')
    await click(wrapper, '创建')
    const createdDoc = calls.find(call => call.path === '/drama/documents' && call.method === 'POST')
    expect(createdDoc?.body).toMatchObject({
      project_id: 'p1', episode_id: 'e1', type: 'script', title: '新文档', draft: '',
    })

    await enterStoryboard(wrapper)
    await wrapper.find('input[placeholder="分镜稿介绍"]').setValue('新分镜段介绍')
    await wrapper.find('input[type="number"]').setValue('6')
    await click(wrapper, '＋ 新建分镜段')
    const createdSegment = calls.find(call => call.path === '/drama/episodes/e1/segments'
      && call.method === 'POST')
    expect(createdSegment?.body).toEqual({ duration: 6, intro: '新分镜段介绍' })

    await click(wrapper, '＋ 加一段提示词')
    await wrapper.find('input[placeholder="A"]').setValue('B')
    await wrapper.find('input[placeholder="一句话介绍"]').setValue('新提示词介绍')
    await wrapper.find('textarea[placeholder="实际送进 ComfyUI 的提示词"]').setValue('新提示词正文')
    await click(wrapper, '保存提示词')
    const createdPrompt = calls.find(call => call.path === '/drama/segments/s1/prompts'
      && call.method === 'POST')
    expect(createdPrompt?.body).toMatchObject({
      pid: 'B', intro: '新提示词介绍', prompt: '新提示词正文',
    })
  })

  it('项目详情显示文档，并按提示词勾选批量生成', async () => {
    const { wrapper, calls } = await mountPage()
    await openProject(wrapper)
    await flushPromises()
    expect(wrapper.text()).toContain('项目资源')
    expect(wrapper.text()).toContain('项目文档')
    expect(wrapper.text()).toContain('项目世界观')
    expect(wrapper.text()).toContain('项目全局')

    await enterStoryboard(wrapper)
    await click(wrapper, '批量生成')
    expect(wrapper.text()).toContain('本次将生成 0 条')
    await wrapper.find('.drama-modal input[type="checkbox"]').setValue(true)
    await flushPromises()
    expect(wrapper.text()).toContain('本次将生成 1 条')
    await click(wrapper, '提交生成 1 条')
    const generated = calls.find(call => call.path === '/drama/episodes/e1/generate-batch'
      && call.method === 'POST')
    expect(generated?.body).toEqual({ prompt_ids: ['pr1'] })
    expect(calls.some(call => call.path === '/drama/segments/s1/generate')).toBe(false)
  })

  it('项目资源按类型浏览，关系图弹窗内跳转、返回和关闭保留正文与剧情时间', async () => {
    const { wrapper } = await mountPage()
    await openProject(wrapper)
    await flushPromises()
    const panel=wrapper.get('#project-knowledge')
    expect(panel.text()).toContain('项目世界观')
    expect(panel.find('svg').exists()).toBe(false)
    const modal=panel.get('.graph-dialog').element as HTMLDialogElement
    modal.showModal=()=>{modal.open=true}
    modal.close=()=>{modal.open=false}
    await panel.findAll('nav button').find(b=>b.text().startsWith('人物'))!.trigger('click')
    expect(panel.text()).toContain('张三')
    expect(panel.text()).not.toContain('江上豪庭')
    await panel.get('.card-body').trigger('click')
    await flushPromises()
    expect(panel.get('article h2').text()).toBe('张三')
    await panel.get('[aria-label="剧情时间"]').setValue('e1')
    await flushPromises()
    await panel.get('[aria-label="开场或集末"]').setValue('start')
    await flushPromises()
    await panel.findAll('article button').find(b=>b.text().startsWith('关系图'))!.trigger('click')
    await flushPromises()
    expect(modal.open).toBe(true)
    await panel.get('svg .node').trigger('click')
    await flushPromises()
    expect(panel.get('svg').attributes('aria-label')).toBe('江上豪庭的直接关系')
    await click(panel.get('.graph-dialog'),'← 返回')
    expect(panel.get('svg').attributes('aria-label')).toBe('张三的直接关系')
    await click(panel.get('.graph-dialog'),'关闭')
    expect(modal.open).toBe(false)
    expect(panel.get('article h2').text()).toBe('张三')
    expect((panel.get('[aria-label="开场或集末"]').element as HTMLSelectElement).value).toBe('start')
    await panel.findAll('nav button').find(b=>b.text().startsWith('全部资源'))!.trigger('click')
    expect(panel.get('.resource-cards').text()).toContain('项目世界观')
    expect(panel.get('.resource-cards').text()).toContain('江上豪庭')
    expect(panel.get('.resource-cards').text()).toContain(roleRow.name)
  })

  it('文档卡片直接打开关系图，未登记的文档也可选项目角色，浏览不写入', async () => {
    const {wrapper,calls}=await mountPage()
    await openProject(wrapper)
    const panel=wrapper.get('#project-knowledge')
    for(const entry of panel.findAll('dialog')){
      const element=entry.element as HTMLDialogElement
      element.showModal=()=>{element.open=true}
      element.close=()=>{element.open=false}
    }
    const card=panel.findAll('.drama-card').find(item=>item.text().includes('项目世界观'))
    await click(card,'关系图')
    expect(panel.get('svg').attributes('aria-label')).toBe('项目世界观的直接关系')
    expect(wrapper.find('.drama-modal').exists()).toBe(false)
    await click(panel.get('.graph-dialog'),'登记关系')
    const editor=panel.get('dialog:not(.graph-dialog)')
    expect(editor.text()).toContain(roleRow.name)
    expect(editor.text()).toContain(documentRow.title)
    expect(editor.text()).not.toContain(projectDoc.title)
    expect(calls.filter(r=>r.path.includes('/kb')&&r.method!=='GET')).toEqual([])
  })

  it('旧后台能浏览未导入的原文档、项目角色和资产档案，不显示无效的导入按钮', async () => {
    const {wrapper,state,calls}=await mountPage()
    state.legacyKnowledge=true
    await openProject(wrapper)
    const panel=wrapper.get('#project-knowledge')
    expect(panel.text()).toContain('项目世界观')
    expect(panel.text()).toContain('重启后台')
    expect(button(panel,'导入已有资料')).toBeUndefined()
    await panel.findAll('nav button').find(b=>b.text().startsWith('全部资源'))!.trigger('click')
    expect(panel.text()).toContain('钥匙')
    expect(panel.text()).toContain(roleRow.name)
    expect(panel.text()).toContain(documentRow.title)
    expect(calls.filter(r=>r.path.includes('/kb')&&r.method!=='GET')).toEqual([])
  })

  it('项目文档按归属分组，并可切换到某一集查看', async () => {
    const { wrapper } = await mountPage()
    await openProject(wrapper)
    await flushPromises()
    expect(wrapper.text()).toContain('全部项目')
    expect(wrapper.text()).toContain('某一集')
    expect(wrapper.text()).toContain('第01集剧本')
    expect(wrapper.text()).toContain('项目世界观')

    await click(wrapper, '某一集')
    await flushPromises()
    expect(wrapper.text()).toContain('本集文档')
    expect(wrapper.text()).toContain('第01集剧本')
    expect(wrapper.text()).toContain('项目全局资料')
    expect(wrapper.text()).toContain('项目世界观')
  })

  it('文档和规则可在列表直接停用并恢复', async () => {
    const { wrapper, calls } = await mountPage()
    await openProject(wrapper)
    await flushPromises()

    const worldCard = wrapper.findAll('article.drama-card')
      .find(card => card.text().includes('项目世界观'))!
    expect(worldCard.classes()).not.toContain('disabled')
    const disable = worldCard.findAll('button').find(item => item.text() === '停用')
    expect(disable, '非阶段文档应有停用按钮').toBeTruthy()
    await disable!.trigger('click')
    await flushPromises()
    expect(calls.some(call => call.path === '/drama/documents/pd1' && call.method === 'PUT'
      && call.body.enabled === false)).toBe(true)
    expect(wrapper.text()).toContain('文档已停用，不再进入 MCP 上下文和审核')
    const disabledCard = wrapper.findAll('article.drama-card')
      .find(card => card.text().includes('项目世界观'))!
    expect(disabledCard.classes()).toContain('disabled')
    expect(disabledCard.text()).toContain('已停用')

    await disabledCard.findAll('button').find(item => item.text() === '启用')!.trigger('click')
    await flushPromises()
    expect(calls.filter(call => call.path === '/drama/documents/pd1' && call.method === 'PUT')
      .pop()?.body.enabled).toBe(true)
    expect(wrapper.text()).toContain('文档已启用')

    const scriptCard = wrapper.findAll('article.drama-card')
      .find(card => card.text().includes('第01集剧本'))!
    expect(scriptCard.findAll('button').some(item => item.text() === '停用')).toBe(false)

    await switchView(wrapper, 'knowledge')
    await wrapper.findAll('.drama-card').find(card => card.text().includes('规则'))!.trigger('click')
    await flushPromises()
    const ruleRow = wrapper.find('.drama-tablewrap tr.row')
    await ruleRow.findAll('button').find(item => item.text() === '停用')!.trigger('click')
    await flushPromises()
    expect(calls.some(call => call.path === '/drama/knowledge/k1' && call.method === 'PUT'
      && call.body.enabled === false)).toBe(true)
    expect(wrapper.text()).toContain('规则已停用，不再进入 MCP 上下文和审核')
  })

  it('知识规则、角色人设和素材说明可编辑', async () => {
    const { wrapper, calls } = await mountPage()
    await openProject(wrapper)

    await switchView(wrapper, 'knowledge')
    await wrapper.findAll('.drama-card').find(card => card.text().includes('规则'))!.trigger('click')
    await flushPromises()
    await wrapper.find('.drama-tablewrap tr.row').trigger('click')
    await flushPromises()
    await editMarkdown(wrapper)
    await wrapper.find('.drama-modal textarea').setValue('修改后的规则正文')
    await click(wrapper, '保存并生成历史版本')
    const knowledge = calls.find(call => call.path === '/drama/knowledge/k1' && call.method === 'PUT')
    expect(knowledge?.body).toMatchObject({ body: '修改后的规则正文', save: true })

    await switchView(wrapper, 'roles')
    await wrapper.find('.drama-card').trigger('click')
    await flushPromises()
    await wrapper.find('.drama-modal textarea').setValue('修改后的人设')
    await click(wrapper, '保存角色')
    const role = calls.find(call => call.path === '/drama/roles/r1' && call.method === 'PUT')
    expect(role?.body).toMatchObject({ desc: '修改后的人设' })

    await switchView(wrapper, 'assets')
    await wrapper.find('.drama-card').trigger('click')
    await flushPromises()
    await wrapper.find('.drama-modal textarea').setValue('修改后的素材说明')
    await click(wrapper, '保存说明')
    const asset = calls.find(call => call.path === '/drama/assets/a1' && call.method === 'PUT')
    expect(asset?.body).toMatchObject({ desc: '修改后的素材说明' })
  })

  it('规则详情可以删除未绑定规则', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    const { wrapper, calls, state } = await mountPage()
    await switchView(wrapper, 'knowledge')
    await wrapper.findAll('.drama-card').find(card => card.text().includes('规则'))!.trigger('click')
    await flushPromises()
    await wrapper.find('.drama-tablewrap tr.row').trigger('click')
    await flushPromises()
    await click(wrapper, '删除规则')
    const removed = calls.find(call => call.path === '/drama/knowledge/k1' && call.method === 'DELETE')
    expect(removed?.body).toEqual({ version: 1 })
    expect(state.knowledge).toEqual([])
  })

  it('参考资料正文可直接编辑保存', async () => {
    const { wrapper, calls } = await mountPage()
    await openProject(wrapper)
    await switchView(wrapper, 'knowledge')
    await wrapper.findAll('.drama-card').find(card => card.text().includes('参考资料'))!.trigger('click')
    await flushPromises()
    const episodeRow = wrapper.findAll('.drama-row').find(row => row.text().includes('原始字幕｜测试'))
    expect(episodeRow).toBeTruthy()
    await episodeRow!.trigger('click')
    await flushPromises()
    await wrapper.find('textarea[placeholder="可直接修改字幕全文"]').setValue('修改后的参考正文')
    await click(wrapper, '保存全文')
    const saved = calls.find(call => call.path === '/drama/reference/episodes/ref-1'
      && call.method === 'PUT')
    expect(saved?.body).toEqual({ body: '修改后的参考正文' })
  })

  it('生成按钮按提示词入队', async () => {
    const { wrapper, calls } = await mountPage()
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    await click(wrapper, '生成')
    const generate = calls.find(call => call.path === '/drama/segments/s1/generate')
    expect(generate).toBeTruthy()
    expect(generate?.method).toBe('POST')
    expect(generate?.body).toEqual({ prompt_id: 'pr1' })
  })

  it('参考资料填写 Cookie、抓取、打开字幕和保存总结', async () => {
    const { wrapper, calls, state } = await mountPage()
    await openProject(wrapper)
    await switchView(wrapper, 'knowledge')
    await wrapper.findAll('.drama-card').find(card => card.text().includes('参考资料'))!.trigger('click')
    await flushPromises()
    await click(wrapper, '抓取字幕')

    await wrapper.find('input[placeholder^="例如 https://www.bilibili.com/video/BV"]').setValue('BV1n7EvzYEyn')
    await wrapper.find('input[placeholder^="SESSDATA=..."]').setValue('SESSDATA=abc')
    await click(wrapper, '开始抓取')
    const taskCall = calls.find(call => call.path === '/drama/reference/tasks' && call.method === 'POST')
    expect(taskCall?.body).toMatchObject({
      mode: 'single', target: 'BV1n7EvzYEyn', cookie: 'SESSDATA=abc',
    })
    expect(state.tasks.length).toBe(1)

    const episodeRow = wrapper.findAll('.drama-row').find(row => row.text().includes('原始字幕｜测试'))
    expect(episodeRow).toBeTruthy()
    await episodeRow!.trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('1.2s')
    expect(wrapper.text()).toContain('字幕内容')

    await wrapper.find('input[placeholder="总结标题"]').setValue('开场结构')
    await wrapper.find('textarea[placeholder="总结正文"]').setValue('第一行\n第二行')
    await click(wrapper, '保存总结文档')
    expect(state.summary).toMatchObject({
      title: '开场结构', type: '内容', body: '第一行\n第二行', project_ids: ['p1'],
    })
    expect(state.summary.source_refs[0].knowledge_id).toBe('ref-1')
  })

  it('外部剪辑页导出剪映草稿并显示下载入口', async () => {
    const open = vi.spyOn(window, 'open').mockImplementation(() => null)
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    const { wrapper, calls } = await mountPage()
    await openProject(wrapper)
    await switchView(wrapper, 'integration')
    expect(calls.some(call => call.path === '/drama/episodes/e1/edit-timeline')).toBe(true)
    expect(wrapper.text()).toContain('剪辑时间线')
    await click(wrapper, '导出剪映草稿')
    expect(calls.some(call => call.path === '/drama/episodes/e1/edit-export'
      && call.method === 'POST' && call.body?.target === 'jianying')).toBe(true)
    expect(wrapper.text()).toContain('导出完成：2')
    await click(wrapper, '下载')
    expect(open).toHaveBeenCalledWith('/api/drama/exports/export.zip', '_blank')
  })

  it('文档默认按 Markdown 预览并可切换编辑', async () => {
    const { wrapper } = await mountPage()
    await openProject(wrapper)
    await wrapper.findAll('button').find(item => item.text().trim() === '编辑')!.trigger('click')
    await flushPromises()
    expect(wrapper.find('.drama-modal-card.drama-modal-doc').exists()).toBe(true)
    expect(wrapper.find('.drama-modal .md-preview h3').text()).toBe('小节')
    expect(wrapper.find('.drama-modal .md-preview strong').text()).toBe('重点')
    await editMarkdown(wrapper)
    expect(wrapper.find('.drama-modal textarea').exists()).toBe(true)
  })

  it('结构化文档默认阅读预览，可切换 JSON 源文和编辑且浏览不写入', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.extraDocs = [jsonDoc]
    await openProject(wrapper)
    const card = wrapper.findAll('.drama-card').find(item => item.text().includes('第01集_导演分析稿'))
    expect(card, '找不到结构化文档卡片').toBeTruthy()
    await card!.trigger('click')
    await flushPromises()
    const modal = wrapper.find('.drama-modal-card.drama-modal-doc')
    expect(modal.text()).toContain('结构化预览')
    expect(modal.text()).toContain('JSON 源文')
    expect(modal.text()).toContain('任务与采用依据')
    expect(modal.text()).toContain('树林初见')
    expect(modal.text()).toContain('关键段判定')
    await click(wrapper, 'JSON 源文')
    expect(wrapper.get('pre.json-source').text()).toContain('"结构版本": "导演分析稿v1"')
    await editMarkdown(wrapper)
    expect((wrapper.find('.drama-modal textarea').element as HTMLTextAreaElement).value).toContain('"结构版本"')
    expect(calls.some(call => call.method !== 'GET')).toBe(false)
  })

  it('文档编辑、保存草稿和生成历史版本', async () => {
    const { wrapper, calls } = await mountPage()
    await openProject(wrapper)
    await wrapper.findAll('button').find(item => item.text().trim() === '编辑')!.trigger('click')
    await flushPromises()
    await editMarkdown(wrapper)
    await wrapper.find('.drama-modal textarea').setValue('修改后的正文')
    await click(wrapper, '保存草稿')
    const update = calls.find(call => call.path === '/drama/documents/d1' && call.method === 'PUT')
    expect(update?.body).toEqual({ version: 3, revision: 2, content: '修改后的正文' })
    expect(wrapper.find('.drama-modal').exists()).toBe(false)

    await wrapper.findAll('button').find(item => item.text().trim() === '编辑')!.trigger('click')
    await flushPromises()
    await click(wrapper, '保存并生成历史版本')
    expect(calls.some(call => call.path === '/drama/documents/d1/save' && call.method === 'POST')).toBe(true)
  })

  it('提示词编辑、保存和选中', async () => {
    const { wrapper, calls } = await mountPage()
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await click(wrapper, '查看')
    await wrapper.find('.drama-modal textarea').setValue('修改后的提示词')
    await click(wrapper, '保存新版本')
    const update = calls.find(call => call.path === '/drama/prompts/pr1' && call.method === 'PUT')
    expect(update?.body).toEqual({ version: 2, revision: 1, prompt: '修改后的提示词' })
    expect(wrapper.find('.drama-modal').text()).toContain('历史版本')
    expect(wrapper.find('.drama-modal').text()).toContain('v1')

    await click(wrapper, '选这条')
    const select = calls.find(call => call.path === '/drama/segments/s1/select-prompt')
    expect(select?.body).toEqual({ pid: 'A' })
  })

  it('提示词卡片可删除已生成视频和提示词', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
    const { wrapper, calls } = await mountPage()
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await click(wrapper, '删除视频')
    expect(calls.some(call => call.path === '/drama/prompts/pr1/videos'
      && call.method === 'DELETE')).toBe(true)
    await click(wrapper, '删除提示词')
    const deleted = calls.find(call => call.path === '/drama/prompts/pr1' && call.method === 'DELETE')
    expect(deleted?.body).toEqual({ force: true })
    expect(confirm).toHaveBeenCalledTimes(2)
  })

  it('项目设置和场可保存', async () => {
    const { wrapper, calls } = await mountPage()
    await openProject(wrapper)
    await click(wrapper, '项目设置')
    await wrapper.find('input[placeholder="单集 2～3 分钟"]').setValue('单集 2 分钟')
    await wrapper.find('input[placeholder="轻喜剧 / 都市奇幻"]').setValue('都市奇幻')
    await click(wrapper, '保存项目资料')
    const saved = calls.find(call => call.path === '/drama/projects/p1' && call.method === 'PUT')
    expect(saved?.body).toMatchObject({ target_duration: '单集 2 分钟', style: '都市奇幻', version: 1 })

    await enterStoryboard(wrapper)
    await wrapper.find('input[placeholder="新场名称"]').setValue('会议室')
    await wrapper.find('input[placeholder="地点"]').setValue('公司')
    await click(wrapper, '新建场')
    const scene = calls.find(call => call.path === '/drama/episodes/e1/scenes' && call.method === 'POST')
    expect(scene?.body).toEqual({ title: '会议室', location: '公司' })
    await click(wrapper, '归到该场')
    expect(calls.some(call => call.path === '/drama/segments/s1' && call.method === 'PUT')).toBe(true)
  })

  it('角色、素材分类和知识条目可维护', async () => {
    const { wrapper, calls } = await mountPage()
    await openProject(wrapper)

    await switchView(wrapper, 'roles')
    await click(wrapper, '＋ 新建角色')
    await wrapper.find('input[placeholder="角色名"]').setValue('米小满')
    await wrapper.find('input[placeholder="外观约束"]').setValue('仓鼠耳')
    await wrapper.find('input[placeholder="服装"]').setValue('算盘围裙')
    await click(wrapper, '创建角色')
    const role = calls.find(call => call.path === '/drama/projects/p1/roles' && call.method === 'POST')
    expect(role?.body).toMatchObject({ name: '米小满', appearance: '仓鼠耳', costume: '算盘围裙' })

    await switchView(wrapper, 'assets')
    await click(wrapper, '＋ 新建素材')
    const typeSelect = wrapper.findAll('select').find(item =>
      item.text().includes('人物参考') && item.text().includes('声音'))
    await typeSelect!.setValue('场景')
    await flushPromises()
    const categorySelect = wrapper.findAll('select').find(item => item.text().includes('选择分类'))
    await categorySelect!.setValue('办公室')
    await wrapper.find('input[placeholder="素材名"]').setValue('会议室空景')
    await wrapper.find('textarea[placeholder="这是什么、能用来做什么"]').setValue('空景')
    await click(wrapper, '创建素材')
    const asset = calls.find(call => call.path === '/drama/projects/p1/assets' && call.method === 'POST')
    expect(asset?.body).toMatchObject({ name: '会议室空景', desc: '空景', type: '场景', cat1: '办公室', owner: '' })

    await switchView(wrapper, 'knowledge')
    await wrapper.findAll('.drama-card').find(card => card.text().includes('规则'))!.trigger('click')
    await flushPromises()
    await click(wrapper, '＋ 新建规则')
    await wrapper.find('input[placeholder="规则标题"]').setValue('转分镜规则')
    const taskLabel = (text: string) => wrapper.findAll('label')
      .find(item => item.text().replace(/\s+/g, '').includes(text))
    await taskLabel('写剧本')!.find('input').setValue(false)
    await taskLabel('转分镜')!.find('input').setValue(true)
    await taskLabel('写提示词')!.find('input').setValue(true)
    await click(wrapper, '保存规则')
    const knowledge = calls.find(call => call.path === '/drama/knowledge' && call.method === 'POST')
    expect(knowledge?.body).toMatchObject({
      kind: 'rule', title: '转分镜规则', tasks: ['转分镜', '写提示词'], timing: '创作前必读',
    })
  })

  it('素材分类按实际分类筛选，所属来自角色，并可删除素材', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.assets.push({ id: 'a9', name: '办事处空景', type: '场景', cat1: '场景',
      owner: '办事处', desc: '空景', version: 1 })
    await openProject(wrapper)
    await switchView(wrapper, 'assets')

    expect(button(wrapper, '角色定妆')).toBeTruthy()
    expect(button(wrapper, '场景')).toBeTruthy()
    expect(button(wrapper, '办事处')).toBeFalsy()
    await click(wrapper, '场景', 1)
    expect(wrapper.text()).toContain('办事处空景')
    expect(wrapper.text()).not.toContain('陆不懂参考图')

    await click(wrapper, '全部', 1)
    await click(wrapper, '陆不懂')
    expect(wrapper.text()).toContain('陆不懂参考图')
    expect(wrapper.text()).not.toContain('办事处空景')

    await wrapper.findAll('.drama-card').find(card => card.text().includes('陆不懂参考图'))!.trigger('click')
    await flushPromises()
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    await click(wrapper, '删除素材')
    const deleted = calls.find(call => call.path === '/drama/assets/a1' && call.method === 'DELETE')
    expect(deleted?.body).toEqual({ version: 1 })
  })

  it('素材弹窗可以重新上传图片或音频并保留素材编号', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    const { wrapper, calls, state } = await mountPage()
    await openProject(wrapper)
    await switchView(wrapper, 'assets')
    await wrapper.findAll('.drama-card').find(card => card.text().includes('陆不懂参考图'))!.trigger('click')
    await flushPromises()

    expect(wrapper.text()).toContain('当前文件')
    expect(button(wrapper, '重新上传图片')).toBeTruthy()
    const input = wrapper.find('.drama-modal input[type="file"]')
    expect(input.exists()).toBe(true)
    Object.defineProperty(input.element, 'files', {
      value: [new File(['x'], '新图.png', { type: 'image/png' })], configurable: true,
    })
    await input.trigger('change')
    await flushPromises()

    const replaced = calls.find(call => call.path === '/drama/assets/a1/file' && call.method === 'POST')
    expect(replaced?.body).toBeInstanceOf(FormData)
    expect(wrapper.text()).toContain('素材文件已替换')
    expect(state.assets[0].input_name).toBe('新图.png')
  })

  it('批量二采、UP 主投稿勾选和字幕搜索可用', async () => {
    const { wrapper, calls } = await mountPage()
    await openProject(wrapper)

    await enterStoryboard(wrapper)
    await click(wrapper, '批量二采')
    await wrapper.find('.drama-modal input[type="checkbox"]').setValue(true)
    await flushPromises()
    await click(wrapper, '提交二采')
    const second = calls.find(call => call.path === '/drama/episodes/e1/second-pass-batch'
      && call.method === 'POST')
    expect(second?.body).toEqual({ segment_ids: ['s1'] })

    await switchView(wrapper, 'knowledge')
    await wrapper.findAll('.drama-card').find(card => card.text().includes('参考资料'))!.trigger('click')
    await flushPromises()
    await click(wrapper, '抓取字幕')
    const upMode = wrapper.findAll('button').find(item => item.text() === 'UP 主')
    expect(upMode).toBeTruthy()
    await upMode!.trigger('click')
    await wrapper.find('input[placeholder^="例如 123456 或 space.bilibili.com"]').setValue('12345')
    await wrapper.find('input[placeholder^="SESSDATA=..."]').setValue('SESSDATA=abc')
    await click(wrapper, '先看投稿列表')
    const up = calls.find(call => call.path === '/drama/reference/up-videos' && call.method === 'POST')
    expect(up?.body).toMatchObject({ target: '12345', cookie: 'SESSDATA=abc' })
    const checkbox = wrapper.findAll('input[type="checkbox"]')
      .find(item => item.element.parentElement?.textContent?.includes('投稿一'))
    expect(checkbox).toBeTruthy()
    await checkbox!.setValue(true)
    await click(wrapper, '抓取勾选的 1 条')
    expect(calls.some(call => call.path === '/drama/reference/fetch-selected'
      && call.method === 'POST')).toBe(true)

    const episodeRow = wrapper.findAll('.drama-row').find(row => row.text().includes('原始字幕｜测试'))
    await episodeRow!.trigger('click')
    await flushPromises()
    await wrapper.find('input[placeholder="搜索字幕内容"]').setValue('字幕')
    await click(wrapper, '搜索')
    expect(calls.some(call => call.path.startsWith('/drama/reference/episodes/ref-1/search'))).toBe(true)
    expect(wrapper.text()).toContain('命中 1 句')
  })

  it('分镜台显示图片需求占位、缺图原因与循环引用，勾选后按图位提交 ComfyUI', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.keyframes = [{
      id: 'f1', segment_id: 's1', shot: 'S03', frame: 1, status: 'confirmed', current: true,
      changed_references: [], notes: [], reference_images: [],
    }]
    state.imageRequests = [
      { request_id: 'rq1', image_no: 'S03 K2', shot: 'S03', frame: 2, segment_ids: ['s1'],
        status: 'pending', status_label: '待生成', revision: 2, prompt: '孟超惊醒抬头',
        references: [{ asset_id: 'a1', name: '定妆 · 孟超', status: '已生效' }], missing: [], level: 1, selectable: true },
      { request_id: 'rq2', image_no: 'S03 K3', shot: 'S03', frame: 3, segment_ids: ['s1'],
        status: 'pending', status_label: '待生成', revision: 1, prompt: '孟超伏桌',
        references: [{ name: '定妆 · 孟超' }], missing: ['定妆 · 孟超'], level: 2,
        selectable: false, selectable_reason: '上游 S03 K2 尚未生效',
        reuse_source: { image_no: 'S03 K2', shot: 'S01' } },
    ]
    state.imageDependencies = {
      nodes: [], edges: [], levels: { rq1: 1, rq2: 2 },
      cycles: [['S03 K2', 'S04 K1', 'S03 K2']],
      blocked: [{ image_no: 'S03 K3', reason: '上游 S03 K2 尚未生效' }],
    }
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.text()).toContain('图片需求 2 张')
    expect(timeline.text()).toContain('循环引用')
    expect(timeline.text()).toContain('S03 K2 → S04 K1 → S03 K2')
    expect(timeline.text()).toContain('第 2 层')
    expect(timeline.text()).toContain('上游 S03 K2 尚未生效')
    const blocked = timeline.find('.storyboard-request.blocked input[type="checkbox"]')
    expect((blocked.element as HTMLInputElement).disabled).toBe(true)
    expect(timeline.findAll('.storyboard-request.blocked').length).toBe(1)

    await timeline.findAll('.storyboard-request.ready')[0].trigger('mouseenter')
    await flushPromises()
    const popover = wrapper.get('[role="tooltip"]')
    expect(popover.text()).toContain('孟超惊醒抬头')
    expect(popover.text()).toContain('本段视频引用该图')
    expect(popover.text()).toContain('第 1 层')
    await timeline.findAll('.storyboard-request.ready')[0].trigger('mouseleave')
    await flushPromises()
    expect(wrapper.find('[role="tooltip"]').exists()).toBe(false)

    const ready = timeline.find('.storyboard-request.ready input[type="checkbox"]')
    await ready.setValue(true)
    await flushPromises()
    expect(button(wrapper, '提交生成图片（1 张）')).toBeTruthy()
    await click(wrapper, '提交生成图片（1 张）')

    const submitted = calls.find(call => call.path === '/drama/episodes/e1/image-requests/batch-submit'
      && call.method === 'POST')
    expect(submitted?.body).toEqual({ items: [{ request_id: 'rq1', revision: 2 }], engine: 'comfyui' })
    expect(timeline.text()).toContain('生图')
    expect(wrapper.text()).toContain('已受理 1 张')
    expect(button(wrapper, '提交生成图片（1 张）')).toBeFalsy()
    expect(button(wrapper, '提交生成图片（0 张）')).toBeTruthy()
  })

  it('视频在时间轴勾选、确认弹窗默认 Tela、取消保留选择、切换引擎只对当前批次', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [
      { ...segment, duration: 5, shot_coverage: [{ shot: 'S01', start: 0, end: 5 }] },
      { id: 's2', no: 2, duration: 5, intro: '第二段', status: 'selected',
        shot_coverage: [{ shot: 'S04', start: 0, end: 5 }] },
    ]
    state.keyframes = [
      { id: 'f1', segment_id: 's1', shot: 'S01', frame: 1, status: 'confirmed', current: true,
        changed_references: [], notes: [], reference_images: [] },
      { id: 'f2', segment_id: 's2', shot: 'S04', frame: 1, status: 'confirmed', current: true,
        changed_references: [], notes: [], reference_images: [] },
    ]
    state.segmentPrompts = {
      s1: [prompt],
      s2: [{ id: 'pr2', pid: 'B', prompt: '第二段提示词', refs: [], revision: 1, version: 1, video_status: '' }],
    }
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.text()).toContain('视频 · A')
    expect(timeline.text()).toContain('视频 · B')
    const picks = timeline.findAll('.storyboard-prompt-pick input[type="checkbox"]')
    expect(picks.length).toBe(2)
    await picks[0].setValue(true)
    await picks[1].setValue(true)
    await flushPromises()
    expect(button(wrapper, '提交生成视频（2 条）')).toBeTruthy()

    await click(wrapper, '提交生成视频（2 条）')
    let dialog = wrapper.get('[aria-label="提交生成视频"]')
    const tela = dialog.findAll('button').find(item => item.text() === 'Tela')!
    expect(tela.classes()).toContain('active')
    expect(dialog.text()).toContain('Reference to Video')
    await click(wrapper, '取消')
    expect(button(wrapper, '提交生成视频（2 条）')).toBeTruthy()

    await click(wrapper, '提交生成视频（2 条）')
    dialog = wrapper.get('[aria-label="提交生成视频"]')
    await dialog.findAll('button').find(item => item.text() === 'ComfyUI')!.trigger('click')
    expect(wrapper.get('[aria-label="提交生成视频"]').text()).toContain('按项目配置执行一采、二采')
    await click(wrapper, '提交生成 2 条')

    const submitted = calls.find(call => call.path === '/drama/episodes/e1/generate-batch'
      && call.method === 'POST')
    expect(submitted?.body).toEqual({ prompt_ids: ['pr1', 'pr2'], engine: 'comfyui', source: 'page' })
    expect(wrapper.find('[aria-label="视频生成队列"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('可在右下角“视频生成队列”按需查看')
    expect(button(wrapper, '提交生成视频（0 条）')).toBeTruthy()
  })

  it('图片需求可替换旧图与简单/复杂恢复旧图', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.keyframes = [{
      id: 'f1', segment_id: 's1', shot: 'S03', frame: 1, status: 'confirmed', current: true,
      changed_references: [], notes: [], reference_images: [],
    }]
    state.imageRequests = [{
      request_id: 'rq1', image_no: 'S03 K2', shot: 'S03', frame: 2, segment_ids: ['s1'],
      status: 'adopted', status_label: '已采用', revision: 2, prompt: '孟超惊醒抬头',
      references: [{ name: '定妆 · 孟超', status: '已采用' }], level: 1, selectable: true,      actual: { asset_id: 'img-old', revision: 2, position: 'S03 K2', used_in_video: true },
      history: [{ revision: 1, label: '版本 1', created: '2026-12-12 10:00:00' }],
    }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    await wrapper.get('.storyboard-request').trigger('click')
    await flushPromises()
    const detail = wrapper.get('.storyboard-request-detail')
    /* 旧后台仍返回“已采用”时，页面统一显示“已生效”。 */
    expect(detail.text()).toContain('当前生效')
    expect(detail.text()).toContain('已生效')
    expect(detail.text()).not.toContain('已采用')
    expect(detail.text()).toContain('已用于视频生成')

    await detail.findAll('button').find(item => item.text().includes('替换旧图'))!.trigger('click')
    await flushPromises()
    await wrapper.get('.storyboard-request-action input').setValue('S03 K2')
    await wrapper.findAll('.storyboard-request-action input')[1].setValue('2')
    await detail.findAll('button').find(item => item.text() === '确认替换')!.trigger('click')
    await flushPromises()
    const replace = calls.find(call => call.path === '/drama/image-requests/rq1/replace')
    expect(replace?.body).toMatchObject({ revision: 2, base_revision: '2', position: 'S03 K2' })

    await wrapper.get('.storyboard-request').trigger('click')
    await flushPromises()
    await wrapper.get('.storyboard-request-detail').findAll('button')
      .find(item => item.text().includes('恢复旧图'))!.trigger('click')
    await flushPromises()
    await wrapper.findAll('.storyboard-request-action select')[1].setValue('complex')
    await wrapper.get('.storyboard-request-detail').findAll('button')
      .find(item => item.text() === '确认恢复')!.trigger('click')
    await flushPromises()
    const restore = calls.find(call => call.path === '/drama/image-requests/rq1/restore')
    expect(restore?.body).toMatchObject({ revision: 2, history_revision: '1', mode: 'complex' })
    expect(wrapper.text()).toContain('引用了旧图')
    expect(wrapper.text()).toContain('第03段视频')
  })

  it('分镜台按状态显示规划占位，已登记正式需求的位置不重复显示占位', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8,
      shot_coverage: [{ shot: 'S03', start: 0, end: 5 }, { shot: 'S04', start: 5, end: 8 }] }]
    state.imageSummary = {
      episode_id: 'e1',
      counts: { positions: 4, planned: 4, registered: 1, reused: 1, waiting: 1, ready: 2 },
      count_note: '规划、正式需求、复用关系按各自实体统计，不能相加',
      plan_items: [
        { plan_key: 'p-wait', image_no: 'S03 K1', shot: 'S03', frame: 1,
          purpose: '空景底图', status: 'to_prepare', status_label: '待备图', segment_ids: ['s1'] },
        { plan_key: 'p-need', image_no: 'S03 K2', shot: 'S03', frame: 2,
          purpose: '人物近景', status: 'to_supply', status_label: '待补料', segment_ids: ['s1'],
          missing: ['定妆 · 孟超'] },
        { plan_key: 'p-reuse', image_no: 'S04 K1', shot: 'S04', frame: 1,
          purpose: '复用空景', status: 'reused', status_label: '已复用', segment_ids: ['s1'] },
        { plan_key: 'p-registered', image_no: 'S04 K2', shot: 'S04', frame: 2,
          purpose: '已登记镜头', status: 'to_generate', status_label: '待生成', segment_ids: ['s1'] },
      ],
      unmatched: [],
      waiting_items: [{ segment_id: 's1', shot: 'S03', frame: 2, reason: '定妆 · 孟超' }],
      reused_items: [{ asset_id: 'a1', version: 3, kind: '空景底图', shots: ['S04'] }],
    }
    state.imageRequests = [{ request_id: 'rq-s04k2', image_no: 'S04 K2', shot: 'S04', frame: 2,
      segment_ids: ['s1'], status: 'pending', status_label: '待生成', revision: 1, selectable: true }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const plans = timeline.findAll('.storyboard-plan')
    expect(plans.length).toBe(3)
    expect(plans[0].text()).toContain('S03 K1')
    expect(plans[0].text()).toContain('待备图')
    expect(plans[0].text()).toContain('空景底图')
    expect(plans[0].text()).toContain('备图未放行，暂不可生成')
    expect(plans[0].classes()).toContain('waiting-plan')
    expect(plans[1].text()).toContain('S03 K2')
    expect(plans[1].text()).toContain('待补料')
    expect(plans[1].text()).toContain('定妆 · 孟超')
    expect(plans[1].classes()).toContain('blocked')
    expect(plans[2].text()).toContain('S04 K1')
    expect(plans[2].text()).toContain('已复用')
    expect(plans[2].text()).toContain('复用来源：空景底图 · a1 · v3')
    expect(plans[2].classes()).toContain('reused')

    /* 同一位置已有正式需求时只显示正式需求卡，不再显示规划占位。 */
    expect(plans.map(item => item.text()).join('')).not.toContain('S04 K2')
    const requests = timeline.findAll('.storyboard-request.ready')
    expect(requests.length).toBe(1)
    expect(requests[0].text()).toContain('生图')
    expect(requests[0].text()).toContain('S04 K2')
    expect(requests[0].text()).toContain('待生成')
  })

  it('正式图片需求读取失败时用按集汇总的已登记占位兜底，恢复后原位换成正式需求卡', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.imageSummary = {
      counts: { positions: 1, planned: 1, registered: 1, reused: 0, waiting: 0, ready: 1 },
      count_note: '规划、正式需求、复用关系按各自实体统计，不能相加',
      plan_items: [{ plan_key: 'p-reg', image_no: 'EP1-S03-M1', shot: 'S03', frame: 1,
        purpose: '关键帧', status: 'to_generate', status_label: '待生成',
        segment_ids: ['s1'], request_id: 'rq1' }],
      unmatched: [], waiting_items: [], reused_items: [],
    }
    state.imageRequests = [{ request_id: 'rq1', image_no: 'EP1-S03-M1', shot: 'S03', frame: 1,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 1, selectable: true }]
    state.imageRequestsFailure = '500'
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    /* 正式需求数据读取失败时，关键帧位置仍按汇总显示待生成占位，不空白、也不与正式卡叠加。 */
    let timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.text()).toContain('正式图片需求读取失败')
    const plans = timeline.findAll('.storyboard-plan')
    expect(plans.length).toBe(1)
    expect(plans[0].text()).toContain('EP1-S03-M1')
    expect(plans[0].text()).toContain('待生成')
    expect(plans[0].text()).toContain('正式图片需求读取失败，暂按汇总显示占位；可点上方重试')
    expect(plans[0].classes()).toContain('pending-plan')
    expect(timeline.findAll('.storyboard-request:not(.storyboard-plan-request)').length).toBe(0)

    /* 重试成功且该图位能渲染正式需求卡后，占位让位，同位置只保留一张卡。 */
    state.imageRequestsFailure = ''
    await click(wrapper, '重试')
    timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.text()).not.toContain('正式图片需求读取失败')
    expect(timeline.findAll('.storyboard-plan').length).toBe(0)
    const cards = timeline.findAll('.storyboard-track-keyframes .storyboard-request')
    expect(cards.length).toBe(1)
    expect(cards[0].text()).toContain('EP1-S03-M1')
    expect(cards[0].text()).toContain('待生成')
  })

  it('图片需求提交受理后原位置更新为生成中，不重复显示规划占位', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.imageSummary = {
      counts: { positions: 1, planned: 1, registered: 1, reused: 0, waiting: 0, ready: 1 },
      count_note: '规划、正式需求、复用关系按各自实体统计，不能相加',
      plan_items: [{ plan_key: 'p-reg', image_no: 'EP1-S03-M1', shot: 'S03', frame: 1,
        purpose: '关键帧', status: 'to_generate', status_label: '待生成',
        segment_ids: ['s1'], request_id: 'rq1' }],
      unmatched: [], waiting_items: [], reused_items: [],
    }
    state.imageRequests = [{ request_id: 'rq1', image_no: 'EP1-S03-M1', shot: 'S03', frame: 1,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 2, selectable: true }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    let timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.findAll('.storyboard-plan').length).toBe(0)
    expect(timeline.findAll('.storyboard-track-keyframes .storyboard-request').length).toBe(1)
    await timeline.get('.storyboard-request.ready input[type="checkbox"]').setValue(true)
    await flushPromises()
    await click(wrapper, '提交生成图片（1 张）')

    const submitted = calls.find(call => call.path === '/drama/episodes/e1/image-requests/batch-submit'
      && call.method === 'POST')
    expect(submitted?.body).toEqual({ items: [{ request_id: 'rq1', revision: 2 }], engine: 'comfyui' })
    /* 服务端受理后回读：原图位由“待生成”变成“生成中”，仍只有一张卡。 */
    timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const cards = timeline.findAll('.storyboard-track-keyframes .storyboard-request')
    expect(cards.length).toBe(1)
    expect(cards[0].text()).toContain('生成中')
    expect(cards[0].classes()).toContain('blocked')
    expect(timeline.findAll('.storyboard-plan').length).toBe(0)
    expect(button(wrapper, '提交生成图片（0 张）')).toBeTruthy()
  })

  it('图片需求提交被跳过时原位保留占位并给出失败原因', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.imageRequests = [{ request_id: 'rq1', image_no: 'EP1-S03-M1', shot: 'S03', frame: 1,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 2, selectable: true }]
    state.batchSubmitFailure = true
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    await timeline.get('.storyboard-request.ready input[type="checkbox"]').setValue(true)
    await flushPromises()
    await click(wrapper, '提交生成图片（1 张）')

    expect(wrapper.text()).toContain('跳过 1 张')
    expect(wrapper.text()).toContain('参考图文件缺失或为空')
    const cards = wrapper.get('[aria-label="分镜台时间轴"]')
      .findAll('.storyboard-track-keyframes .storyboard-request')
    expect(cards.length).toBe(1)
    expect(cards[0].text()).toContain('待生成')
  })

  it('一键和勾选提交共用正式接口，服务端缺工作流拒绝时没有任务也不丢勾选', async () => {
    const { wrapper, state, calls } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.imageRequests = [
      { request_id: 'rq1', image_no: 'EP1-S03-K1', shot: 'S03', frame: 1, segment_ids: ['s1'],
        status: 'ready', status_label: '待生成', revision: 2, selectable: true,
        prompt: { gen_mode: 'reference_to_image', image_workflow_id: '' } },
      { request_id: 'rq2', image_no: 'EP1-S03-K2', shot: 'S03', frame: 2, segment_ids: ['s1'],
        status: 'ready', status_label: '待生成', revision: 5, selectable: true,
        prompt: { gen_mode: 'reference_to_image', image_workflow_id: '' } },
    ]
    state.batchSubmitMissingWorkflow = true
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await requestCard(wrapper, 'EP1-S03-K1').get('input').setValue(true)
    await click(wrapper, '提交生成图片（1 张）')
    await click(wrapper, '一键生成缺图')

    const submissions = calls.filter(call => call.path === '/drama/episodes/e1/image-requests/batch-submit'
      && call.method === 'POST')
    expect(submissions.map(call => call.body)).toEqual([
      { items: [{ request_id: 'rq1', revision: 2 }], engine: 'comfyui' },
      { items: [{ request_id: 'rq1', revision: 2 }, { request_id: 'rq2', revision: 5 }], engine: 'comfyui' },
    ])
    expect(wrapper.text()).toContain('已受理 0 张')
    expect(wrapper.text()).toContain('跳过 2 张')
    expect(wrapper.text()).toContain('请在需求中明确指定工作流编号')
    expect(button(wrapper, '提交生成图片（1 张）')).toBeTruthy()
  })

  it('正式需求没有镜号时落到段内第一镜占位，不因缺少镜帧数据空白', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8,
      shot_coverage: [{ shot: 'S03', start: 0, end: 5 }, { shot: 'S04', start: 5, end: 8 }] }]
    state.imageRequests = [{ request_id: 'rq1', image_no: '段级拼图', shot: '', frame: null,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 1, selectable: true }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const cards = timeline.findAll('.storyboard-track-keyframes .storyboard-request')
    expect(cards.length).toBe(1)
    expect(cards[0].text()).toContain('段级拼图')
    expect(cards[0].text()).toContain('待生成')
  })

  it('分镜台统计行显示五项数量与口径，不显示相加总数', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S03', start: 0, end: 5 }] }]
    state.imageSummary = {
      counts: { positions: 43, planned: 17, registered: 9, reused: 5, waiting: 9, ready: 3 },
      count_note: '规划、正式需求、复用关系按各自实体统计，不能相加',
      plan_items: [{ plan_key: 'p1', image_no: 'S03 K1', shot: 'S03', frame: 1,
        status: 'to_prepare', status_label: '待备图', segment_ids: ['s1'] }],
      unmatched: [], waiting_items: [], reused_items: [],
    }
    /* 已有正式需求时，旧“图片需求 N 张 · 可生成”行会让位给五项汇总，不重复显示。 */
    state.imageRequests = [{ request_id: 'rq1', image_no: 'S03 K1', shot: 'S03', frame: 1,
      segment_ids: ['s1'], status: 'pending', status_label: '待生成', revision: 1, selectable: true }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const head = wrapper.get('[aria-label="分镜台时间轴"] .drama-cardhead').text()
    expect(head).toContain('规划 17 项 · 已登记 9 项 · 复用 5 项 · 待补料 9 项 · 可生成 3 项')
    expect(head).toContain('规划、正式需求、复用关系按各自实体统计，不能相加')
    expect(head).not.toContain('图片需求')
    expect(head).not.toContain('合计')
    expect(head).not.toContain('总计')
    expect(head).not.toContain('43')
  })

  it('图片汇总接口返回404时说明接口不支持，不显示加载失败', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S03', start: 0, end: 5 }] }]
    state.imageRequests = [{ request_id: 'rq1', image_no: 'S03 K1', shot: 'S03', frame: 1,
      segment_ids: ['s1'], status: 'pending', status_label: '待生成', revision: 1, selectable: true }]
    state.imageSummaryFailure = '404'
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.text()).toContain('按集图片汇总接口不支持，规划占位暂不可用；已登记的正式图片需求仍按原方式显示。')
    expect(timeline.text()).not.toContain('图片汇总加载失败')
    expect(button(wrapper, '重试')).toBeFalsy()
    /* 接口不支持时，已登记的正式图片需求仍按原方式显示。 */
    expect(timeline.text()).toContain('图片需求 1 张')
    expect(timeline.findAll('.storyboard-request.ready').length).toBe(1)
  })

  it('图片汇总5xx与网络失败显示加载失败并可重试，不伪装成后台未提供接口', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S03', start: 0, end: 5 }] }]
    state.imageSummaryFailure = '500'
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    let timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.text()).toContain('图片汇总加载失败')
    expect(timeline.text()).toContain('后台内部错误')
    expect(timeline.text()).not.toContain('后台未提供接口')
    expect(timeline.text()).not.toContain('按集图片汇总接口不支持')
    expect(button(wrapper, '重试')).toBeTruthy()

    state.imageSummaryFailure = 'network'
    await click(wrapper, '重试')
    timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.text()).toContain('图片汇总加载失败')
    expect(timeline.text()).toContain('Failed to fetch')
    expect(timeline.text()).not.toContain('后台未提供接口')

    state.imageSummaryFailure = ''
    state.imageSummary = {
      counts: { planned: 1, registered: 0, reused: 0, waiting: 0, ready: 0 },
      count_note: '规划、正式需求、复用关系按各自实体统计，不能相加',
      plan_items: [], unmatched: [], waiting_items: [], reused_items: [],
    }
    await click(wrapper, '重试')
    timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.text()).toContain('规划 1 项')
    expect(timeline.text()).not.toContain('图片汇总加载失败')
  })

  it('图片汇总返回完整空对象时按0和空态显示，不显示加载失败', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S03', start: 0, end: 5 }] }]
    /* 后端口径：counts + 四类明细数组齐全才算正常空态。 */
    state.imageSummary = {
      episode_id: 'e1', counts: { positions: 0, planned: 0, registered: 0, reused: 0, waiting: 0, ready: 0 },
      count_note: '规划、正式需求、复用关系按各自实体统计，不能相加',
      plan_items: [], unmatched: [], waiting_items: [], reused_items: [],
    }
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.text()).toContain('规划 0 项 · 已登记 0 项 · 复用 0 项 · 待补料 0 项 · 可生成 0 项')
    expect(timeline.text()).toContain('本集还没有规划占位，也没有正式图片需求。')
    expect(timeline.text()).toContain('规划、正式需求、复用关系按各自实体统计，不能相加')
    expect(timeline.text()).not.toContain('图片汇总加载失败')
    expect(timeline.text()).not.toContain('按集图片汇总接口不支持')
    expect(timeline.find('.storyboard-unmatched').exists()).toBe(false)
    expect(timeline.find('.storyboard-summary-details').exists()).toBe(false)
  })

  it('图片汇总返回数组等异常形状时显示加载失败，不当作正常空态', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S03', start: 0, end: 5 }] }]
    state.imageSummary = []
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    let timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.text()).toContain('图片汇总加载失败')
    expect(timeline.text()).toContain('图片汇总返回格式不符合契约（应为包含 counts 与四类明细数组的对象）')
    expect(timeline.text()).not.toContain('规划 0 项')
    expect(timeline.text()).not.toContain('本集还没有规划占位，也没有正式图片需求。')
    expect(button(wrapper, '重试')).toBeTruthy()

    state.imageSummary = {
      counts: { planned: 0, registered: 0, reused: 0, waiting: 0, ready: 0 },
      count_note: '规划、正式需求、复用关系按各自实体统计，不能相加',
      plan_items: [], unmatched: [], waiting_items: [], reused_items: [],
    }
    await click(wrapper, '重试')
    timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.text()).toContain('规划 0 项 · 已登记 0 项 · 复用 0 项 · 待补料 0 项 · 可生成 0 项')
    expect(timeline.text()).not.toContain('图片汇总加载失败')
  })

  it('无法定位的规划项在汇总区显示待关联数量，不挂到第一镜', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S03', start: 0, end: 5 }] }]
    state.imageSummary = {
      counts: { planned: 2 }, count_note: '按各自实体统计',
      plan_items: [
        { plan_key: 'p-lost', image_no: 'S09 K1', shot: 'S09', frame: 1,
          status: 'to_prepare', status_label: '待备图', segment_ids: ['s1'] },
        { plan_key: 'p-ok', image_no: 'S03 K1', shot: 'S03', frame: 1,
          status: 'to_prepare', status_label: '待备图', segment_ids: ['s1'] },
      ],
      unmatched: [{ plan_key: 'p-ext', image_no: 'S10 K1', reason: '规划项未匹配到本集分镜' }],
      waiting_items: [], reused_items: [],
    }
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const unmatched = timeline.get('.storyboard-unmatched')
    expect(unmatched.text()).toContain('待关联 2 项')
    expect(unmatched.text()).toContain('S09 K1')
    expect(unmatched.text()).toContain('镜头 S09 在本集分镜段中找不到')
    expect(unmatched.text()).toContain('S10 K1')
    expect(unmatched.text()).toContain('规划项未匹配到本集分镜')
    /* 无法定位的规划项不硬挂到第一镜，只渲染能定位的规划项。 */
    const plans = timeline.findAll('.storyboard-plan')
    expect(plans.length).toBe(1)
    expect(plans[0].text()).toContain('S03 K1')
    expect(plans.map(item => item.text()).join('')).not.toContain('S09 K1')
  })

  it('规划占位禁用生成选择并写明原因，已登记正式需求仍可选择', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S03', start: 0, end: 5 }] }]
    state.imageSummary = {
      counts: { planned: 2, registered: 1, reused: 0, waiting: 2, ready: 1 },
      count_note: '按各自实体统计',
      plan_items: [
        { plan_key: 'p-seg', image_no: 'S03 K2', status: 'to_supply', status_label: '待补料',
          segment_ids: ['s1'], missing: ['定妆 · 孟超'] },
        { plan_key: 'p-shot', image_no: 'S03 K8', shot: 'S03', frame: 8, status: 'to_supply',
          status_label: '待补料', segment_ids: ['s1'], missing: ['定妆 · 孟超'] },
      ],
      unmatched: [], waiting_items: [], reused_items: [],
    }
    state.imageRequests = [{ request_id: 'rq1', image_no: 'S03 K9', shot: 'S03', frame: 9,
      segment_ids: ['s1'], status: 'pending', status_label: '待生成', revision: 1, selectable: true }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const planSummary = timeline.get('.storyboard-plan-summary')
    expect(planSummary.text()).toContain('规划 1 项')
    expect(planSummary.text()).toContain('待补料 1 项')
    expect(planSummary.text()).toContain('生成选择不可用')

    const planPick = timeline.get('.storyboard-plan input[type="checkbox"]')
    expect((planPick.element as HTMLInputElement).disabled).toBe(true)
    expect(planPick.attributes('aria-label')).toBe('规划占位不可生成：S03 K8')
    expect(planPick.attributes('title')).toContain('缺料未补齐，暂不可生成')

    /* 已登记的正式需求不受规划占位影响，仍可勾选提交。 */
    const registered = timeline.get('.storyboard-request.ready input[type="checkbox"]')
    expect((registered.element as HTMLInputElement).disabled).toBe(false)
    await registered.setValue(true)
    await flushPromises()
    expect(button(wrapper, '提交生成图片（1 张）')).toBeTruthy()
  })

  it('回到页面时按需重新读取图片汇总，不建立定时轮询', async () => {
    const intervalSpy = vi.spyOn(globalThis, 'setInterval')
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S03', start: 0, end: 5 }] }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const summaryCalls = () => calls.filter(call => call.path === '/drama/episodes/e1/image-summary').length
    const afterEnter = summaryCalls()
    expect(afterEnter).toBeGreaterThan(0)

    /* 同一轮 window focus + visibilitychange(visible) 合并成一次读取。 */
    window.dispatchEvent(new Event('focus'))
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(summaryCalls()).toBe(afterEnter + 1)

    /* 离开分镜台后回到页面不再读取图片汇总。 */
    await click(wrapper, '← 返回项目')
    window.dispatchEvent(new Event('focus'))
    document.dispatchEvent(new Event('visibilitychange'))
    await flushPromises()
    expect(summaryCalls()).toBe(afterEnter + 1)

    /* 重新进入分镜台后，focus 仍按需刷新一次。 */
    await enterStoryboard(wrapper)
    const afterReturn = summaryCalls()
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(summaryCalls()).toBe(afterReturn + 1)

    expect(intervalSpy).not.toHaveBeenCalled()
  })

  it('正式需求匹配不到分镜段或镜头时进入待关联并显示', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S03', start: 0, end: 5 }] }]
    state.imageSummary = {
      counts: { planned: 0, registered: 1, reused: 0, waiting: 0, ready: 0 },
      count_note: '按各自实体统计', plan_items: [], unmatched: [], waiting_items: [], reused_items: [],
    }
    state.imageRequests = [{ request_id: 'rq-lost', image_no: 'S99 K1', shot: 'S99', frame: 1,
      segment_ids: ['s1'], status: 'pending', status_label: '待生成', revision: 1, selectable: true }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.find('.storyboard-request.ready').exists()).toBe(false)
    const unmatched = timeline.get('.storyboard-unmatched')
    expect(unmatched.text()).toContain('待关联 1 项')
    expect(unmatched.text()).toContain('S99 K1')
    expect(unmatched.text()).toContain('正式需求')
    expect(unmatched.text()).toContain('找不到对应分镜段或镜头 S99')
  })

  it('待补料与复用来源明细在汇总区显示图号、镜头、原因和来源', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S03', start: 0, end: 5 }] }]
    state.imageSummary = {
      counts: { planned: 0, registered: 0, reused: 1, waiting: 1, ready: 0 },
      count_note: '按各自实体统计', plan_items: [], unmatched: [],
      waiting_items: [{ segment_id: 's1', shot: 'S03', frame: 2, reason: '定妆 · 孟超未补齐' }],
      reused_items: [{ asset_id: 'a1', version: 3, kind: '空景底图', shots: ['S03', 'S04'] }],
    }
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const details = timeline.get('[aria-label="待补料与复用来源明细"]')
    expect(details.get('summary').text()).toBe('待补料 1 项 · 复用来源 1 项')
    expect(details.text()).toContain('第1段 S03 第2帧')
    expect(details.text()).toContain('定妆 · 孟超未补齐')
    expect(details.text()).toContain('复用来源')
    expect(details.text()).toContain('空景底图 · a1 · v3')
    expect(details.text()).toContain('镜头 S03、S04')
  })

  it('规划状态按英文码识别已生效与已生成并显示对应原因', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S03', start: 0, end: 5 }] }]
    state.imageSummary = {
      counts: { planned: 2, registered: 0, reused: 0, waiting: 0, ready: 0 },
      count_note: '按各自实体统计',
      plan_items: [
        { plan_key: 'p-adopted', image_no: 'S03 K3', shot: 'S03', frame: 3,
          status: 'adopted', status_label: '已采用', segment_ids: ['s1'] },
        { plan_key: 'p-generated', image_no: 'S03 K4', shot: 'S03', frame: 4,
          status: 'generated', status_label: '已生成', segment_ids: ['s1'] },
      ],
      unmatched: [], waiting_items: [], reused_items: [],
    }
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const plans = timeline.findAll('.storyboard-plan')
    expect(plans.length).toBe(2)
    expect(plans[0].classes()).toContain('adopted-plan')
    /* 旧数据里的“已采用”统一显示为“已生效”。 */
    expect(plans[0].text()).toContain('已生效')
    expect(plans[0].text()).not.toContain('已采用')
    expect(plans[0].text()).toContain('已有生效图片，暂不可重复生成')
    expect(plans[1].classes()).toContain('generated-plan')
    expect(plans[1].text()).toContain('已生成')
    expect(plans[1].text()).toContain('已有生成实图，暂不可重复生成')
    /* 英文内部码不应该裸露在界面上。 */
    expect(timeline.text()).not.toContain('adopted')
    expect(timeline.text()).not.toContain('generated')
  })

  it('图片生成或上传完成即按已生效显示，不再要求确认或重复提交', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.keyframes = [{ id: 'f1', segment_id: 's1', shot: 'S03', frame: 1, status: 'pending',
      current: true, changed_references: [], notes: [], reference_images: [] }]
    state.imageRequests = [
      { request_id: 'rq-review', image_no: 'S03 K2', shot: 'S03', frame: 2, segment_ids: ['s1'],
        status: 'review', status_label: '待确认', revision: 1, selectable: false,
        selectable_reason: '待确认，无需重复提交', actual: { asset_id: 'img-1' } },
      { request_id: 'rq-adopted', image_no: 'S03 K3', shot: 'S03', frame: 3, segment_ids: ['s1'],
        status: 'adopted', status_label: '已采用', revision: 1, selectable: false,
        selectable_reason: '已采用，无需重复提交', actual: { asset_id: 'img-2' } },
    ]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const cards = timeline.findAll('.storyboard-track-keyframes .storyboard-request')
    expect(cards.length).toBe(2)
    cards.forEach(card => {
      expect(card.text()).toContain('已生效')
      expect(card.text()).not.toContain('不可生成')
    })
    expect(timeline.text()).not.toContain('待确认')
    expect(timeline.text()).not.toContain('已采用')
    /* 已生效的图片不再计入缺图，也不出现人工确认入口。 */
    expect(button(wrapper, '一键生成缺图')!.attributes('disabled')).toBeDefined()
    expect(button(wrapper, '提交生成图片（0 张）')).toBeTruthy()
    expect(wrapper.text()).not.toContain('确认图片')
    /* 关键帧上传或生成完成即生效，不再因待确认阻塞视频提交。 */
    expect(timeline.text()).not.toContain('等待段首关键帧确认')
    const videoPick = timeline.get('.storyboard-prompt-pick input[type="checkbox"]')
    expect((videoPick.element as HTMLInputElement).disabled).toBe(false)
  })

  it('已登记但规划缺失或规划未就绪时显示待生成占位并提示可在生成前补料', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.imageSummary = {
      counts: { positions: 2, planned: 1, registered: 2, reused: 0, waiting: 1, ready: 2 },
      count_note: '按各自实体统计',
      plan_items: [{ plan_key: 'p1', image_no: 'S03 K2', shot: 'S03', frame: 2, status: 'to_prepare',
        status_label: '待备图', segment_ids: ['s1'], request_id: 'rq2' }],
      unmatched: [], waiting_items: [], reused_items: [],
    }
    state.imageRequests = [
      /* 已登记但本集没有任何规划。 */
      { request_id: 'rq1', image_no: 'S03 K1', shot: 'S03', frame: 1, segment_ids: ['s1'],
        status: 'ready', status_label: '待生成', revision: 1, selectable: true },
      /* 已登记但对应规划还没就绪。 */
      { request_id: 'rq2', image_no: 'S03 K2', shot: 'S03', frame: 2, segment_ids: ['s1'],
        status: 'ready', status_label: '待生成', revision: 1, selectable: true },
    ]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const cards = timeline.findAll('.storyboard-track-keyframes .storyboard-request')
    expect(cards.length).toBe(2)
    for (const card of cards) {
      expect(card.text()).toContain('待生成')
      expect(card.text()).toContain('规划未就绪，可在生成前补料')
    }
    /* 正式需求卡已经渲染时不让规划占位再叠一张。 */
    expect(timeline.findAll('.storyboard-plan').length).toBe(0)
  })

  it('正式需求读取失败时，已登记图位即使规划未就绪也保留待生成占位并提示补料', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.imageSummary = {
      counts: { positions: 1, planned: 1, registered: 1, reused: 0, waiting: 1, ready: 1 },
      count_note: '按各自实体统计',
      plan_items: [{ plan_key: 'p1', image_no: 'S03 K1', shot: 'S03', frame: 1, status: 'to_prepare',
        status_label: '待备图', segment_ids: ['s1'], request_id: 'rq1' }],
      unmatched: [], waiting_items: [], reused_items: [],
    }
    state.imageRequestsFailure = '500'
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const plans = timeline.findAll('.storyboard-plan')
    expect(plans.length).toBe(1)
    expect(plans[0].classes()).toContain('pending-plan')
    expect(plans[0].text()).toContain('待生成')
    expect(plans[0].text()).toContain('规划未就绪，可在生成前补料')
    expect(plans[0].text()).toContain('正式图片需求读取失败，暂按汇总显示占位')
  })

  it('打回记录展示原因、操作人、时间与是否回退，统一意见入口同事务打回', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, shot_coverage: [{ shot: 'S01', start: 0, end: 5 }] }]
    state.keyframes = [{
      id: 'f1', segment_id: 's1', shot: 'S01', frame: 1, status: 'changes_requested', current: true,
      changed_references: [],
      notes: [
        { id: 'n1', text: '人物表情不对', operator: '制片', created: '2026-12-13T22:00:00', reverted: true },
        { id: 'n2', text: '泛泛意见' },
      ],
      reference_images: [{ asset_id: 'a1', media_key: 'old-image', name: '定妆照', purpose: '人物参考',
        used_in_video: false, newly_generated: false,
        feedback: { status: 'changes_requested', notes: [{ id: 'n3', text: '参考图要换', operator: '导演',
          created: '2026-12-13T22:05:00', returned: false }] } }],
    }]
    state.reviewNoteMeta = { operator: '剪辑', created: '2026-12-13T23:10:00', reverted: false }
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const text = wrapper.text()
    expect(text).toContain('打回原因：人物表情不对')
    expect(text).toContain('操作人：制片')
    expect(text).toContain('时间：2026-12-13T22:00:00')
    expect(text).toContain('是否回退：已回退')
    expect(text).toContain('打回原因：泛泛意见')
    expect(text).toContain('操作人未记录')
    expect(text).toContain('时间未记录')
    expect(text).toContain('是否回退：未记录')

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    await timeline.get('button[title="定妆照 · 人物参考"]').trigger('click')
    await flushPromises()
    expect(wrapper.text()).toContain('打回原因：参考图要换')
    expect(wrapper.text()).toContain('操作人：导演')
    expect(wrapper.text()).toContain('是否回退：未回退')

    const referenceEditor = wrapper.findAll('textarea')
      .find(node => node.element.parentElement?.textContent?.includes('参考图意见'))
    await referenceEditor!.setValue('重出定妆照')
    await click(wrapper, '提交意见')
    const post = calls.find(call => call.path === '/drama/repair-opinions' && call.method === 'POST')
    expect(post?.body).toMatchObject({
      target_type: 'reference', text: '重出定妆照', reject: true,
      target: { reference_asset_id: 'a1', reference_media_key: 'old-image', reference_scope: 'shot',
        keyframe_id: 'f1', shot: 'S01', frame: 1, segment_ids: ['s1'] },
    })
    expect(calls.some(call => call.path === '/drama/segments/s1/keyframes/review')).toBe(false)
    expect(wrapper.text()).toContain('操作人：剪辑')
    expect(wrapper.text()).toContain('是否回退：未回退')
    const result = wrapper.get('[data-opinion-result]')
    expect(result.text()).toContain('已提交意见 OP-1001')
    expect(result.text()).toContain('处理状态：待返修')
  })

  it('短剧素材库打开模型预览并读取真实文件，关闭后列表保留', async () => {
    const { wrapper, calls, state } = await mountPage()
    const model = { id: 'm1', name: '教室课桌', type: '三维模型', desc: '三维模型素材',
      has_file: true, version: 1 }
    state.assets = [...state.assets, model]
    state.modelPreview = {
      files: [{ file_id: 'f1', role: 'model', name: 'desk.obj', url: '/api/drama/assets/m1/model-files/f1',
        format: 'obj', bytes: 2048 }],
      renderable: true, readonly: true, supported_formats: ['obj'],
    }
    const fetchMock = vi.fn(async () => ({ ok: true, text: async () =>
      'v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 2 3\nf 1 3 4' }))
    vi.stubGlobal('fetch', fetchMock)
    await openProject(wrapper)
    await switchView(wrapper, 'assets')
    expect(wrapper.text()).toContain('上传三维模型')
    const preview = wrapper.findAll('button').find(item => item.text() === '预览模型')
    expect(preview).toBeTruthy()
    await preview!.trigger('click')
    await flushPromises()
    const dialog = wrapper.get('[aria-label="三维模型预览"]')
    expect(dialog.text()).toContain('教室课桌')
    expect(calls.some(call => call.path === '/drama/assets/m1/model-preview')).toBe(true)
    expect(fetchMock).toHaveBeenCalledWith('/api/drama/assets/m1/model-files/f1', expect.anything())
    expect(dialog.find('canvas').exists()).toBe(true)
    expect(dialog.text()).toContain('查看关联文件清单')
    await dialog.findAll('button').find(item => item.text() === '重置视角')!.trigger('click')
    await dialog.find('[aria-label="关闭模型预览"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[aria-label="三维模型预览"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('教室课桌')
    expect(wrapper.find('.drama-cards').exists()).toBe(true)
    vi.unstubAllGlobals()
  })

  it('右下角视频生成队列弹窗按分组显示运行、等待、暂停原因与历史操作', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.queue = {
      enabled: true, paused: false, pause_reason: '', engines: ['ComfyUI', 'Tela'],
      switch_wait: { reason: '等待 ComfyUI 卸载模型并释放显存' },
      current: { id: 'job-1', kind: 'image', status: 'running', engine: 'comfyui',
        engine_label: 'ComfyUI', project_name: '夏日未晴', episode_no: 1, segment_no: 1,
        source: 'page', queued_at: '2026-12-13T14:00:00', started_at: '2026-12-13T14:01:00',
        run_seconds: 65, queue_seconds: 60, progress: null, attempt: 1 },
      queued: [{ id: 'job-2', kind: 'pass1', status: 'queued', engine: 'tela',
        engine_label: 'Tela', project_name: '夏日未晴', episode_no: 1, segment_no: 2,
        source: 'page', queued_at: '2026-12-13T14:02:00', queue_seconds: 12,
        waiting_reason: '等待前一项结束' }],
      history: [{ id: 'job-0', kind: 'pass2', status: 'failed', engine: 'comfyui',
        engine_label: 'ComfyUI', project_name: '夏日未晴', episode_no: 1, segment_no: 3,
        finished_at: '2026-12-13T13:00:00', queue_seconds: 5, run_seconds: 30 }],
    } as any
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    await wrapper.get('.storyboard-queue-trigger').trigger('click')
    await flushPromises()
    const dialog = wrapper.get('[aria-label="视频生成队列"]')
    expect(dialog.text()).toContain('正在运行')
    expect(dialog.text()).toContain('下一项')
    expect(dialog.text()).toContain('等待：1')
    expect(dialog.text()).toContain('等待资源：等待 ComfyUI 卸载模型并释放显存')
    expect(dialog.text()).toContain('运行时间：1 分 5 秒')
    expect(dialog.text()).toContain('进度：引擎未提供可稳定归属的进度事件')
    expect(dialog.text()).toContain('等待前一项结束')

    await dialog.findAll('button').find(item => item.text() === '撤销排队')!.trigger('click')
    await flushPromises()
    expect(calls.some(call => call.path === '/drama/queue/job-2/cancel' && call.method === 'POST')).toBe(true)

    await dialog.findAll('button').find(item => item.text() === '历史')!.trigger('click')
    await flushPromises()
    expect(wrapper.get('[aria-label="视频生成队列"]').text()).toContain('失败')
    await wrapper.get('[aria-label="视频生成队列"]').findAll('button')
      .find(item => item.text() === '重试')!.trigger('click')
    await flushPromises()
    expect(calls.some(call => call.path === '/drama/queue/job-0/retry' && call.method === 'POST')).toBe(true)
  })

  it('第一集 12 条普通登记按分镜段、镜号与帧序落位，母版可生成而关键帧等母版', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = EP1_SEGMENTS.map(row => ({ ...row, status: 'selected' }))
    withEpisodeOneAssets(state)
    state.imageRequests = episodeOneRequests()
    /* 第一集没有素材规划：规划项为空，按集汇总只有 12 条登记（3 可生成、9 被上游卡住）。 */
    state.imageSummary = {
      counts: { planned: 0, registered: 12, reused: 0, waiting: 9, ready: 3 },
      count_note: '按各自实体统计，不能相加', plan_items: [], unmatched: [],
      waiting_items: [], reused_items: [],
    }
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    expect(timeline.text()).toContain('已登记 12 项')
    expect(timeline.text()).toContain('可生成 3 项')
    /* 10 个分镜段、12 个镜号各一张需求卡，不多不少也不重复。 */
    const groups = timeline.findAll('.storyboard-track-group')
    expect(groups.length).toBe(10)
    const cardNos = (group: any) => group.findAll('.storyboard-request-no').map((node: any) => node.text())
    expect(cardNos(groups[0])).toEqual(['EP1-S01-M1'])
    expect(cardNos(groups[1])).toEqual(['EP1-S02-K1', 'EP1-S03-K1'])
    expect(cardNos(groups[2])).toEqual(['EP1-S04-K1'])
    expect(cardNos(groups[3])).toEqual(['EP1-S05-K1'])
    expect(cardNos(groups[4])).toEqual(['EP1-S06-M1', 'EP1-S07-K1'])
    expect(cardNos(groups[5])).toEqual(['EP1-S08-K1'])
    expect(cardNos(groups[6])).toEqual(['EP1-S09-M1'])
    expect(cardNos(groups[7])).toEqual(['EP1-S10-K1'])
    expect(cardNos(groups[8])).toEqual(['EP1-S11-K1'])
    expect(cardNos(groups[9])).toEqual(['EP1-S12-K1'])
    const allCards = timeline.findAll('.storyboard-request')
    expect(allCards.length).toBe(12)
    expect(new Set(timeline.findAll('.storyboard-request-no').map((node: any) => node.text())).size).toBe(12)

    /* 3 条母版可直接勾选生成；9 条关键帧禁止勾选，并写清在等哪张母版。 */
    const cardByNo = (imageNo: string) => allCards
      .find((card: any) => card.get('.storyboard-request-no').text() === imageNo)!
    for (const imageNo of ['EP1-S01-M1', 'EP1-S06-M1', 'EP1-S09-M1']) {
      expect(cardByNo(imageNo).find('input').attributes('disabled')).toBeUndefined()
    }
    const waiting = [
      ['EP1-S02-K1', 'EP1-S01-M1'], ['EP1-S03-K1', 'EP1-S01-M1'],
      ['EP1-S04-K1', 'EP1-S01-M1'], ['EP1-S05-K1', 'EP1-S01-M1'],
      ['EP1-S07-K1', 'EP1-S06-M1'], ['EP1-S08-K1', 'EP1-S06-M1'],
      ['EP1-S10-K1', 'EP1-S09-M1'], ['EP1-S11-K1', 'EP1-S09-M1'], ['EP1-S12-K1', 'EP1-S09-M1'],
    ]
    for (const [imageNo, master] of waiting) {
      expect(cardByNo(imageNo).find('input').attributes('disabled')).toBeDefined()
      expect(cardByNo(imageNo).text()).toContain('等待上游图片生成并生效：' + master)
    }

    /* 参考图片行：同一母版被多个关键帧复用时，每个关键帧行只占一张，浮窗列出全部使用位置。 */
    const placeholders = timeline.findAll('.storyboard-reference-plan')
    const mastersS01 = placeholders.filter((card: any) => card.text().includes('EP1-S01-M1'))
    expect(mastersS01.length).toBe(4)
    expect(placeholders.filter((card: any) => card.text().includes('EP1-S06-M1')).length).toBe(2)
    expect(placeholders.filter((card: any) => card.text().includes('EP1-S09-M1')).length).toBe(3)
    /* 同一人物参考素材在 7 个关键帧用到，按素材归并后每行一张，不重复堆卡。 */
    expect(placeholders.filter((card: any) => card.text().includes('夏海身份发型服装锁定')).length).toBe(7)
    expect(groups[1].findAll('.storyboard-reference-plan').length).toBe(3)

    await mastersS01[0].trigger('mouseenter')
    await flushPromises()
    const popover = wrapper.get('[role="tooltip"]')
    const popoverText = popover.text()
    expect(popoverText).toContain('EP1-S01-M1')
    expect(popoverText).toContain('待生成')
    expect(popoverText).toContain('来源需求 EP1-S01-M1')
    expect(popoverText).toContain('使用位置：')
    for (const usage of ['EP1-S02-K1 第2张（同场景母版画风参考）', 'EP1-S03-K1 第1张（同场景母版画风参考）',
      'EP1-S04-K1 第2张（同场景母版画风参考）', 'EP1-S05-K1 第2张（同场景母版画风参考）']) {
      expect(popoverText).toContain(usage)
    }
    await mastersS01[0].trigger('mouseleave')
    await flushPromises()

    /* 点击参考占位定位到来源母版需求，而不是停在当前关键帧。 */
    await mastersS01[0].trigger('click')
    await flushPromises()
    const detail = wrapper.get('.storyboard-request-detail')
    expect(detail.text()).toContain('EP1-S01-M1')
  })

  it('同一需求里的两个母版参考按来源需求分开显示，不因同名用途并成一张', async () => {
    const { wrapper, state } = await mountPage()
    const segmentId = 'seg-source-split'
    state.segments = [{ id: segmentId, no: 1, duration: 5, status: 'selected',
      shot_coverage: [{ shot: 'S03', start: 0, end: 5 }] }]
    const pendingRef = (order: number, master: 'S01' | 'S06') => ({
      order, request_id: EP1_MASTER_IDS[master], purpose: '母版画风参考',
      source_image_no: 'EP1-' + master + '-M1', state: 'pending', status: 'blocked',
      status_label: '待生成',
      reason: '等待来源需求 EP1-' + master + '-M1 生成生效（当前：待生成）',
    })
    state.imageRequests = [
      { request_id: EP1_MASTER_IDS.S01, image_no: 'EP1-S01-M1', shot: 'S01', frame: 1,
        segment_ids: [segmentId], status: 'ready', status_label: '待生成', revision: 2,
        selectable: true, references: [] },
      { request_id: EP1_MASTER_IDS.S06, image_no: 'EP1-S06-M1', shot: 'S06', frame: 1,
        segment_ids: [segmentId], status: 'ready', status_label: '待生成', revision: 1,
        selectable: true, references: [] },
      { request_id: 'rq-keyframe-split', image_no: 'EP1-S03-K1', shot: 'S03', frame: 1,
        segment_ids: [segmentId], status: 'blocked', status_label: '参考未就绪', revision: 1,
        selectable: false, selectable_reason: '等待上游图片生成并生效：EP1-S01-M1、EP1-S06-M1',
        missing: [{ order: 1, purpose: '母版画风参考', request_id: EP1_MASTER_IDS.S01,
          source_image_no: 'EP1-S01-M1', state: 'pending', reason: '等待来源需求 EP1-S01-M1 生成生效（当前：待生成）' }],
        references: [pendingRef(1, 'S01'), pendingRef(2, 'S06')] },
    ]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const placeholders = wrapper.get('[aria-label="分镜台时间轴"]').findAll('.storyboard-reference-plan')
    expect(placeholders.length).toBe(2)
    expect(placeholders[0].text()).toContain('EP1-S01-M1')
    expect(placeholders[1].text()).toContain('EP1-S06-M1')
    await placeholders[0].trigger('mouseenter')
    await flushPromises()
    expect(wrapper.get('[role="tooltip"]').text()).toContain('来源需求 EP1-S01-M1')
    await placeholders[0].trigger('mouseleave')
    await flushPromises()
    await placeholders[0].trigger('click')
    await flushPromises()
    expect(wrapper.get('.storyboard-request-detail').text()).toContain('EP1-S01-M1')
  })

  it('母版未生成、历史未确认、已生效与被替换四种参考状态分别可辨', async () => {
    const { wrapper, state } = await mountPage()
    const segmentId = 'seg-four-states'
    state.segments = [{ id: segmentId, no: 1, duration: 5, status: 'selected',
      shot_coverage: [{ shot: 'S03', start: 0, end: 5 }] }]
    const base = { shot: 'S03', frame: 1, segment_ids: [segmentId], revision: 1 }
    state.imageRequests = [
      { ...base, request_id: 'rq-pending', image_no: 'EP1-S03-K1', status: 'blocked',
        status_label: '参考未就绪', selectable: false,
        selectable_reason: '等待上游图片生成并生效：EP1-S01-M1',
        missing: [{ order: 1, purpose: '母版画风参考', request_id: 'm-pending',
          source_image_no: 'EP1-S01-M1', state: 'pending',
          reason: '等待来源需求 EP1-S01-M1 生成生效（当前：待生成）' }],
        references: [{ order: 1, request_id: 'm-pending', purpose: '母版画风参考',
          source_image_no: 'EP1-S01-M1', state: 'pending', status: 'blocked', status_label: '待生成',
          reason: '等待来源需求 EP1-S01-M1 生成生效（当前：待生成）' }] },
      { ...base, request_id: 'rq-legacy', image_no: 'EP1-S03-K2', status: 'ready',
        status_label: '待生成', selectable: true,
        references: [{ order: 1, request_id: 'm-legacy', purpose: '母版画风参考',
          source_image_no: 'EP1-S06-M1', status: '待确认' }] },
      { ...base, request_id: 'rq-ready', image_no: 'EP1-S03-K3', status: 'ready',
        status_label: '待生成', selectable: true,
        references: [{ order: 1, request_id: 'm-ready', purpose: '母版画风参考',
          source_image_no: 'EP1-S09-M1', state: 'resolved', status: 'adopted', status_label: '已生效',
          asset_id: 'asset-master', media_key: 'sha256/master', version: 1 }] },
      { ...base, request_id: 'rq-replaced', image_no: 'EP1-S03-K4', status: 'blocked',
        status_label: '参考未就绪', selectable: false,
        selectable_reason: '参考需求已换成新版本，需要按新版本重做',
        missing: [{ order: 1, purpose: '母版画风参考', request_id: 'm-replaced',
          source_image_no: 'EP1-S01-M1', state: 'invalid',
          reason: '来源需求已换成新版本，原参考已失效，需要按新版本重做' }],
        references: [{ order: 1, request_id: 'm-replaced', purpose: '母版画风参考',
          source_image_no: 'EP1-S01-M1', state: 'invalid', status: 'stale', status_label: '已失效',
          reason: '来源需求已换成新版本，原参考已失效，需要按新版本重做' }] },
    ]
    await openProject(wrapper)
    await enterStoryboard(wrapper)

    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const placeholders = timeline.findAll('.storyboard-reference-plan')
    expect(placeholders.length).toBe(4)
    /* 未生成：显示待生成，父需求禁止生成并写清等待哪张图。 */
    expect(placeholders[0].text()).toContain('待生成')
    const requestCard = (imageNo: string) => timeline.findAll('.storyboard-request')
      .find((card: any) => card.get('.storyboard-request-no').text() === imageNo)!
    expect(requestCard('EP1-S03-K1').find('input').attributes('disabled')).toBeDefined()
    expect(requestCard('EP1-S03-K1').text()).toContain('等待上游图片生成并生效：EP1-S01-M1')
    /* 历史“待确认”按生成即生效口径显示已生效，不再要求人工确认；已生效也显示已生效。 */
    expect(placeholders[1].text()).toContain('已生效')
    expect(placeholders[1].classes()).toContain('reused')
    expect(requestCard('EP1-S03-K2').find('input').attributes('disabled')).toBeUndefined()
    expect(placeholders[2].text()).toContain('已生效')
    expect(placeholders[2].classes()).toContain('reused')
    expect(requestCard('EP1-S03-K3').find('input').attributes('disabled')).toBeUndefined()
    /* 被替换：显示已失效并说明需要按新版本重做。 */
    expect(placeholders[3].text()).toContain('已失效')
    expect(placeholders[3].classes()).toContain('blocked')
    expect(requestCard('EP1-S03-K4').find('input').attributes('disabled')).toBeDefined()
    expect(requestCard('EP1-S03-K4').text()).toContain('换成新版本')

    await placeholders[3].trigger('mouseenter')
    await flushPromises()
    const popoverText = wrapper.get('[role="tooltip"]').text()
    expect(popoverText).toContain('来源需求 EP1-S01-M1')
    expect(popoverText).toContain('换成新版本')
    await placeholders[3].trigger('mouseleave')
    await flushPromises()
  })

  it('第二集切回第一集后图片需求按原数据恢复，读取失败时明确提示而不是空列表', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = EP1_SEGMENTS.map(row => ({ ...row, status: 'selected' }))
    state.projectEpisodes = [{ id: 'e2', no: 2, title: '第02集', status: 'draft' }]
    withEpisodeOneAssets(state)
    state.imageRequests = episodeOneRequests()
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    expect(wrapper.get('[aria-label="分镜台时间轴"]').findAll('.storyboard-request').length).toBe(12)

    /* 切到第二集：没有分镜段和登记，不显示第一集的卡片。 */
    await click(wrapper, '← 返回项目')
    const second = wrapper.findAll('.projectside button').find(item => item.text().includes('第02集'))!
    await second.trigger('click')
    await flushPromises()
    await enterStoryboard(wrapper)
    expect(wrapper.text()).toContain('第02集')
    expect(wrapper.find('[aria-label="分镜台时间轴"]').exists()).toBe(false)

    /* 切回第一集：12 条登记与参考占位按原数据恢复。 */
    await click(wrapper, '← 返回项目')
    const first = wrapper.findAll('.projectside button').find(item => item.text().includes('第01集'))!
    await first.trigger('click')
    await flushPromises()
    await enterStoryboard(wrapper)
    expect(wrapper.get('[aria-label="分镜台时间轴"]').findAll('.storyboard-request').length).toBe(12)
    expect(wrapper.get('[aria-label="分镜台时间轴"]').findAll('.storyboard-reference-plan').length).toBe(16)

    /* 依赖变化按事件刷新；这次读取失败要显示失败原因，不能表现成“没有登记”。 */
    state.imageRequestsFailure = '500'
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(wrapper.text()).toContain('正式图片需求读取失败')
    expect(wrapper.text()).toContain('后台内部错误')
    expect(wrapper.get('[aria-label="分镜台时间轴"]').findAll('.storyboard-request').length).toBe(0)
    expect(wrapper.get('[aria-label="分镜台时间轴"]').findAll('.storyboard-reference-plan').length).toBe(0)
  })

  it('无关键帧的图片需求可直接提交意见，回读后展示编号/位置/状态且重开仍可读回', async () => {
    const setup = makeApi()
    const { api, calls, state } = setup
    state.segments = [{ ...segment, duration: 6, shot_coverage: [{ shot: 'S03', start: 0, end: 6 }] }]
    state.keyframes = []
    state.imageRequests = [{ request_id: 'rq-a', image_no: 'S03 K2', shot: 'S03', frame: 2,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 2, selectable: true,
      references: [] }]
    let wrapper = mount(DramaWorkspace, { props: { api, view: 'projects' } })
    await flushPromises()
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await requestCard(wrapper, 'S03 K2').trigger('click')
    await flushPromises()
    await submitOpinionIn(opinionComposer(wrapper, 'request'), '眼神要更警惕，保留当前成品')
    const posts = opinionPostCalls(calls)
    expect(posts.length).toBe(1)
    expect(posts[0].body).toMatchObject({
      project_id: 'p1', episode_id: 'e1', target_type: 'request',
      target: { request_id: 'rq-a', image_no: 'S03 K2', shot: 'S03', frame: 2, segment_ids: ['s1'] },
      base_revision: 2, text: '眼神要更警惕，保留当前成品',
    })
    expect(posts[0].body.reject).not.toBe(true)
    expect(String(posts[0].body.client_request_id || '')).toMatch(/^ui-/)
    /* 没有关键帧、没有成品图，也不新建关键帧或走旧打回接口；除意见保存与回读外没有别的写请求。 */
    expect(state.keyframes.length).toBe(0)
    expect(calls.some(call => call.path === '/drama/segments/s1/keyframes/review')).toBe(false)
    expect(calls.filter(call => call.method !== 'GET' && call.path !== '/drama/repair-opinions')).toEqual([])
    const result = opinionComposer(wrapper, 'request').get('[data-opinion-result]')
    expect(result.text()).toContain('已提交意见 OP-1001')
    expect(result.text()).toContain('位置：S03 K2 · 第 2 帧')
    expect(result.text()).toContain('处理状态：待处理')
    expect(result.text()).toContain('提交时间：2026-12-15T12:00:01')
    expect(result.text()).toContain('原文：眼神要更警惕，保留当前成品')
    expect((opinionComposer(wrapper, 'request').get('textarea').element as HTMLTextAreaElement).value).toBe('')

    /* 模拟刷新页面：本地状态清空后，重开该需求从后台读回原文、提交时间与状态。 */
    wrapper.unmount()
    wrapper = mount(DramaWorkspace, { props: { api, view: 'projects' } })
    await flushPromises()
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await requestCard(wrapper, 'S03 K2').trigger('click')
    await flushPromises()
    const list = opinionComposer(wrapper, 'request').get('[data-opinion-list]')
    expect(list.text()).toContain('OP-1001')
    expect(list.text()).toContain('待处理')
    expect(list.text()).toContain('S03 K2 · 第 2 帧')
    expect(list.text()).toContain('提交时间：2026-12-15T12:00:01')
    expect(list.text()).toContain('眼神要更警惕，保留当前成品')
    expect(opinionPostCalls(calls).length).toBe(1)

    /* 回到页面时按需回读最新状态：后台把意见办结后，列表不再停留在提交时的“待处理”。 */
    state.opinions[0].status = '已处理'
    state.opinions[0].status_label = '已处理'
    state.opinions[0].state = 'resolved'
    state.opinions[0].status_code = 'resolved'
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(opinionComposer(wrapper, 'request').get('[data-opinion-list]').text()).toContain('已处理')
  })

  it('同一镜头两张图各自绑定，第二张意见不记到第一张也不新建关键帧', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 6, shot_coverage: [{ shot: 'S03', start: 0, end: 6 }] }]
    state.keyframes = []
    state.imageRequests = [
      { request_id: 'rq-first', image_no: 'S03 K1', shot: 'S03', frame: 1, segment_ids: ['s1'],
        status: 'ready', status_label: '待生成', revision: 1, selectable: true, references: [] },
      { request_id: 'rq-second', image_no: 'S03 K2', shot: 'S03', frame: 2, segment_ids: ['s1'],
        status: 'ready', status_label: '待生成', revision: 4, selectable: true, references: [] },
    ]
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await requestCard(wrapper, 'S03 K2').trigger('click')
    await flushPromises()
    expect(wrapper.get('.storyboard-request-detail').text()).toContain('S03 K2')
    await submitOpinionIn(opinionComposer(wrapper, 'request'), '第二张人物收一点')
    const post = opinionPostCalls(calls)[0].body
    expect(post.target).toMatchObject({ request_id: 'rq-second', image_no: 'S03 K2', shot: 'S03', frame: 2, segment_ids: ['s1'] })
    expect(post.target.request_id).not.toBe('rq-first')
    expect(post.base_revision).toBe(4)
    expect(state.keyframes.length).toBe(0)
    expect(state.opinions.length).toBe(1)
    expect(state.opinions[0].target.request_id).toBe('rq-second')

    /* 切到第一张：不显示第二张的意见，也没有复用第二张的草稿。 */
    await requestCard(wrapper, 'S03 K1').trigger('click')
    await flushPromises()
    expect(wrapper.get('.storyboard-request-detail').text()).toContain('S03 K1')
    expect(opinionComposer(wrapper, 'request').find('[data-opinion-list]').exists()).toBe(false)
    expect((opinionComposer(wrapper, 'request').get('textarea').element as HTMLTextAreaElement).value).toBe('')
    expect(opinionComposer(wrapper, 'request').find('[data-opinion-switch]').exists()).toBe(false)
  })

  it('切换目标时草稿隔离并提示核对，不把上一张图的意见带过来', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 6, shot_coverage: [{ shot: 'S03', start: 0, end: 6 }] }]
    state.keyframes = []
    state.imageRequests = [
      { request_id: 'rq-first', image_no: 'S03 K1', shot: 'S03', frame: 1, segment_ids: ['s1'],
        status: 'ready', status_label: '待生成', revision: 1, selectable: true, references: [] },
      { request_id: 'rq-second', image_no: 'S03 K2', shot: 'S03', frame: 2, segment_ids: ['s1'],
        status: 'ready', status_label: '待生成', revision: 2, selectable: true, references: [] },
    ]
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await requestCard(wrapper, 'S03 K1').trigger('click')
    await flushPromises()
    await opinionComposer(wrapper, 'request').get('textarea').setValue('第一张的意见草稿')
    await requestCard(wrapper, 'S03 K2').trigger('click')
    await flushPromises()
    const second = opinionComposer(wrapper, 'request')
    expect((second.get('textarea').element as HTMLTextAreaElement).value).toBe('')
    expect(second.get('[data-opinion-switch]').text()).toContain('上一处未提交的意见没有带过来')
    expect(second.get('[data-opinion-switch]').text()).toContain('S03 K2')
    expect(opinionPostCalls(calls).length).toBe(0)
    expect(state.opinions.length).toBe(0)

    /* 回到第一张：草稿仍在原目标，未提交到第二张。 */
    await requestCard(wrapper, 'S03 K1').trigger('click')
    await flushPromises()
    expect((opinionComposer(wrapper, 'request').get('textarea').element as HTMLTextAreaElement).value).toBe('第一张的意见草稿')
    expect(opinionComposer(wrapper, 'request').find('[data-opinion-switch]').exists()).toBe(false)
  })

  it('保存失败时保留原文与目标并显示原因，重试复用同一请求编号', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 6, shot_coverage: [{ shot: 'S03', start: 0, end: 6 }] }]
    state.imageRequests = [{ request_id: 'rq-a', image_no: 'S03 K2', shot: 'S03', frame: 2,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 2, selectable: true,
      references: [] }]
    state.opinionFailure = 'save-failed'
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await requestCard(wrapper, 'S03 K2').trigger('click')
    await flushPromises()
    await submitOpinionIn(opinionComposer(wrapper, 'request'), '保留原图构图')
    let composer = opinionComposer(wrapper, 'request')
    expect(composer.get('[data-opinion-error]').text()).toContain('意见保存失败')
    expect((composer.get('textarea').element as HTMLTextAreaElement).value).toBe('保留原图构图')
    expect(wrapper.get('.storyboard-request-detail').text()).toContain('S03 K2')
    expect(composer.find('[data-opinion-result]').exists()).toBe(false)
    expect(state.opinions.length).toBe(0)
    expect(opinionPostCalls(calls).length).toBe(1)
    const firstClientId = opinionPostCalls(calls)[0].body.client_request_id

    await submitOpinionIn(opinionComposer(wrapper, 'request'), '保留原图构图')
    const posts = opinionPostCalls(calls)
    expect(posts.length).toBe(2)
    expect(posts[1].body.client_request_id).toBe(firstClientId)
    expect(state.opinions.length).toBe(1)
    composer = opinionComposer(wrapper, 'request')
    expect(composer.get('[data-opinion-result]').text()).toContain('OP-1001')
  })

  it('连续点击提交只保存一条意见，成功后清空输入', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 6, shot_coverage: [{ shot: 'S03', start: 0, end: 6 }] }]
    state.imageRequests = [{ request_id: 'rq-a', image_no: 'S03 K2', shot: 'S03', frame: 2,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 2, selectable: true,
      references: [] }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await requestCard(wrapper, 'S03 K2').trigger('click')
    await flushPromises()
    const composer = opinionComposer(wrapper, 'request')
    await composer.get('textarea').setValue('只保存一次')
    const submit = composer.findAll('button').find(item => item.text().trim() === '提交意见')!
    const firstClick = submit.trigger('click')
    const secondClick = submit.trigger('click')
    await Promise.all([firstClick, secondClick])
    await flushPromises()
    expect(opinionPostCalls(calls).length).toBe(1)
    expect(state.opinions.length).toBe(1)
    expect(opinionComposer(wrapper, 'request').get('[data-opinion-result]').text()).toContain('OP-1001')
    expect((opinionComposer(wrapper, 'request').get('textarea').element as HTMLTextAreaElement).value).toBe('')
  })

  it('提交成功但响应丢失时按请求编号回读确认，不重复保存', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 6, shot_coverage: [{ shot: 'S03', start: 0, end: 6 }] }]
    state.imageRequests = [{ request_id: 'rq-a', image_no: 'S03 K2', shot: 'S03', frame: 2,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 2, selectable: true,
      references: [] }]
    state.opinionFailure = 'network-after-save'
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await requestCard(wrapper, 'S03 K2').trigger('click')
    await flushPromises()
    await submitOpinionIn(opinionComposer(wrapper, 'request'), '响应丢了也要认')
    const posts = opinionPostCalls(calls)
    expect(posts.length).toBe(1)
    expect(state.opinions.length).toBe(1)
    expect(calls.some(call => call.method === 'GET' && call.path.startsWith('/drama/repair-opinions?') &&
      call.path.includes('client_request_id=' + encodeURIComponent(posts[0].body.client_request_id)))).toBe(true)
    const composer = opinionComposer(wrapper, 'request')
    expect(composer.get('[data-opinion-message]').text()).toContain('已按请求编号回读确认保存成功')
    expect(composer.get('[data-opinion-result]').text()).toContain('OP-1001')
    expect((composer.get('textarea').element as HTMLTextAreaElement).value).toBe('')
  })

  it('后台回读核对未确认时先按请求编号回读，确认已保存后不重复提交', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 6, shot_coverage: [{ shot: 'S03', start: 0, end: 6 }] }]
    state.imageRequests = [{ request_id: 'rq-a', image_no: 'S03 K2', shot: 'S03', frame: 2,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 2, selectable: true,
      references: [] }]
    state.opinionFailure = 'unverified'
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await requestCard(wrapper, 'S03 K2').trigger('click')
    await flushPromises()
    await submitOpinionIn(opinionComposer(wrapper, 'request'), '先回读再决定')
    const posts = opinionPostCalls(calls)
    expect(posts.length).toBe(1)
    expect(state.opinions.length).toBe(1)
    expect(calls.some(call => call.method === 'GET' && call.path.startsWith('/drama/repair-opinions?') &&
      call.path.includes('client_request_id=' + encodeURIComponent(posts[0].body.client_request_id)))).toBe(true)
    const composer = opinionComposer(wrapper, 'request')
    expect(composer.get('[data-opinion-message]').text()).toContain('后台未确认保存结果')
    expect(composer.get('[data-opinion-message]').text()).toContain('已按请求编号回读确认保存成功')
    expect(composer.get('[data-opinion-result]').text()).toContain('OP-1001')
    expect((composer.get('textarea').element as HTMLTextAreaElement).value).toBe('')
  })

  it('响应丢失且回读未找到时保留原文，重试复用同一请求编号并回读原意见', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 6, shot_coverage: [{ shot: 'S03', start: 0, end: 6 }] }]
    state.imageRequests = [{ request_id: 'rq-a', image_no: 'S03 K2', shot: 'S03', frame: 2,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 2, selectable: true,
      references: [] }]
    state.opinionFailure = 'network-after-save'
    state.opinionHideReadback = true
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await requestCard(wrapper, 'S03 K2').trigger('click')
    await flushPromises()
    await submitOpinionIn(opinionComposer(wrapper, 'request'), '不确定是否保存')
    let composer = opinionComposer(wrapper, 'request')
    expect(composer.get('[data-opinion-message]').text()).toContain('提交结果尚未确认')
    expect((composer.get('textarea').element as HTMLTextAreaElement).value).toBe('不确定是否保存')
    expect(composer.find('[data-opinion-result]').exists()).toBe(false)
    expect(state.opinions.length).toBe(1)
    const firstClientId = opinionPostCalls(calls)[0].body.client_request_id

    state.opinionHideReadback = false
    await submitOpinionIn(opinionComposer(wrapper, 'request'), '不确定是否保存')
    const posts = opinionPostCalls(calls)
    expect(posts.length).toBe(2)
    expect(posts[1].body.client_request_id).toBe(firstClientId)
    expect(state.opinions.length).toBe(1)
    composer = opinionComposer(wrapper, 'request')
    expect(composer.get('[data-opinion-result]').text()).toContain('已回读原意见 OP-1001')
    expect(composer.get('[data-opinion-message]').text()).toContain('本次未重复保存')
    expect((composer.get('textarea').element as HTMLTextAreaElement).value).toBe('')
  })

  it('共享参考图按当前出现位置提交，区分仅改本镜与修改共享来源且不串到另一张图', async () => {
    let { wrapper, calls, state, api } = await mountPage()
    state.segments = [{ ...segment, duration: 10, shot_coverage: [
      { shot: 'S01', start: 0, end: 5 }, { shot: 'S02', start: 5, end: 10 }] }]
    const sharedRef = () => ({ asset_id: 'a1', media_key: 'shared-key', name: '定妆照',
      purpose: '人物参考', used_in_video: false, newly_generated: false })
    state.keyframes = [
      { id: 'f1', segment_id: 's1', shot: 'S01', frame: 1, status: 'pending', current: true,
        changed_references: [], notes: [], reference_images: [sharedRef()] },
      { id: 'f2', segment_id: 's1', shot: 'S02', frame: 1, status: 'pending', current: true,
        changed_references: [], notes: [], reference_images: [sharedRef()] },
    ]
    state.imageRequests = [
      { request_id: 'rq-s01', image_no: 'S01 K1', shot: 'S01', frame: 1, segment_ids: ['s1'],
        status: 'ready', status_label: '待生成', revision: 1, selectable: true,
        references: [{ asset_id: 'a1', media_key: 'shared-key', name: '定妆照', purpose: '人物参考' }] },
      { request_id: 'rq-s02', image_no: 'S02 K1', shot: 'S02', frame: 1, segment_ids: ['s1'],
        status: 'ready', status_label: '待生成', revision: 1, selectable: true,
        references: [{ asset_id: 'a1', media_key: 'shared-key', name: '定妆照', purpose: '人物参考' }] },
    ]
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const referenceButtons = timeline.findAll('button[title="定妆照 · 人物参考"]')
    expect(referenceButtons.length).toBe(2)
    await referenceButtons[0].trigger('click')
    await flushPromises()
    let referenceBox = wrapper.get('.storyboard-reference-detail')
    expect(referenceBox.get('[data-reference-position]').text())
      .toContain('本次意见位置：参考图 定妆照 · S01 K1 · 第 1 帧 · 仅改本镜')
    expect(referenceBox.text()).toContain('这张参考图同时用于以下 2 个位置')
    const sharedRadio = referenceBox.findAll('input[type="radio"]')
      .find(input => input.attributes('value') === 'shared')!
    await sharedRadio.setValue(true)
    await flushPromises()
    referenceBox = wrapper.get('.storyboard-reference-detail')
    expect(referenceBox.get('[data-reference-position]').text())
      .toContain('参考图 定妆照 · S01 K1 · 第 1 帧 · 修改共享来源')
    expect(referenceBox.text()).toContain('已切换为“修改共享来源”')
    await referenceBox.get('textarea').setValue('共享参考图服装不对')
    const submit = referenceBox.findAll('button').find(item => item.text().trim() === '提交意见')!
    await submit.trigger('click')
    await flushPromises()
    const post = opinionPostCalls(calls)[0].body
    expect(post).toMatchObject({
      target_type: 'reference', text: '共享参考图服装不对', reject: true,
      target: { reference_asset_id: 'a1', reference_media_key: 'shared-key', reference_scope: 'shared',
        keyframe_id: 'f1', request_id: 'rq-s01', image_no: 'S01 K1', shot: 'S01', frame: 1, segment_ids: ['s1'] },
    })
    referenceBox = wrapper.get('.storyboard-reference-detail')
    expect(referenceBox.get('[data-opinion-result]').text()).toContain('已提交意见 OP-1001')
    expect(referenceBox.get('[data-opinion-result]').text())
      .toContain('参考图 定妆照 · S01 K1 · 第 1 帧 · 修改共享来源')
    const list = referenceBox.get('[data-opinion-list]')
    /* 后台按关键帧记录位置；列表在当前出现位置补齐图号，仍保留该条意见的共享来源范围。 */
    expect(list.text()).toContain('参考图 定妆照 · S01 K1 · 第 1 帧 · 修改共享来源')
    expect(list.text()).toContain('共享来源：定妆照')
    expect(list.text()).toContain('来源需求 rq-s01')
    expect(list.text()).toContain('引用位置：S01 K1 · S01 · 第 1 帧')
    expect(list.text()).toContain('S02 K1 · S02 · 第 1 帧')

    /* 切到第二个出现位置：共享意见仍保留在 S01 图位，不重复显示，也不带草稿。 */
    await timeline.findAll('button[title="定妆照 · 人物参考"]')[1].trigger('click')
    await flushPromises()
    referenceBox = wrapper.get('.storyboard-reference-detail')
    expect(referenceBox.get('[data-reference-position]').text())
      .toContain('参考图 定妆照 · S02 K1 · 第 1 帧 · 仅改本镜')
    expect(referenceBox.find('[data-opinion-list]').exists()).toBe(false)
    expect((referenceBox.get('textarea').element as HTMLTextAreaElement).value).toBe('')

    /* 刷新页面后从后台读回：共享意见仍在原出现位置，范围与状态可读，旧备注不重复显示。 */
    wrapper.unmount()
    wrapper = mount(DramaWorkspace, { props: { api: api as any, view: 'projects' } })
    await flushPromises()
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await wrapper.get('[aria-label="分镜台时间轴"]').findAll('button[title="定妆照 · 人物参考"]')[0].trigger('click')
    await flushPromises()
    referenceBox = wrapper.get('.storyboard-reference-detail')
    let reloadedList = referenceBox.get('[data-opinion-list]')
    expect(reloadedList.text()).toContain('OP-1001')
    expect(reloadedList.text()).toContain('待返修')
    expect(reloadedList.text()).toContain('参考图 定妆照 · S01 K1 · 第 1 帧 · 修改共享来源')
    expect(reloadedList.text()).toContain('共享来源：定妆照')
    expect(referenceBox.text().split('共享参考图服装不对').length - 1).toBe(1)
    expect(opinionPostCalls(calls).length).toBe(1)

    /* 后台办结后刷新，列表状态跟随后台，不停留在提交时的“待返修”。 */
    state.opinions[0].status = '已处理'
    state.opinions[0].status_label = '已处理'
    state.opinions[0].state = 'resolved'
    state.opinions[0].status_code = 'resolved'
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    reloadedList = wrapper.get('.storyboard-reference-detail').get('[data-opinion-list]')
    expect(reloadedList.text()).toContain('已处理')
  })

  it('规划占位可点开详情并提交意见，显示规划编号、镜头、帧序和缺料/待备图', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8,
      shot_coverage: [{ shot: 'S03', start: 0, end: 5 }, { shot: 'S04', start: 5, end: 8 }] }]
    state.keyframes = []
    state.imageSummary = {
      episode_id: 'e1',
      adopted: { image_plan: { document_id: 'doc-plan', revision: 3 } },
      counts: { positions: 3, planned: 3, registered: 0, reused: 1, waiting: 1, ready: 1 },
      count_note: '规划、正式需求、复用关系按各自实体统计，不能相加',
      plan_items: [
        { plan_key: 'p-wait', image_no: 'S03 K1', shot: 'S03', frame: 1,
          purpose: '空景底图', status: 'to_prepare', status_label: '待备图', segment_ids: ['s1'] },
        { plan_key: 'p-need', image_no: 'S03 K2', shot: 'S03', frame: 2,
          purpose: '人物近景', status: 'to_supply', status_label: '待补料', segment_ids: ['s1'],
          missing: ['定妆 · 孟超'] },
      ],
      unmatched: [],
      waiting_items: [{ segment_id: 's1', shot: 'S03', frame: 2, reason: '定妆 · 孟超' }],
      reused_items: [],
    }
    state.imageRequests = []
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    const waitingPlan = timeline.findAll('.storyboard-plan').find(item => item.attributes('data-plan-key') === 'p-wait')!
    await waitingPlan.trigger('click')
    await flushPromises()
    let detail = wrapper.get('[data-plan-detail]')
    expect(detail.text()).toContain('规划占位 S03 K1')
    expect(detail.text()).toContain('镜头 S03')
    expect(detail.text()).toContain('第 1 帧')
    expect(detail.text()).toContain('规划编号：p-wait')
    expect(detail.text()).toContain('状态：待备图')
    /* 待备图占位也能直接提意见，按规划编号与当前段定位，不创建关键帧、不触发生成。 */
    await submitOpinionIn(opinionComposer(wrapper, 'plan'), '空景底图补充一张参考')
    const postWait = opinionPostCalls(calls)[0].body
    expect(postWait).toMatchObject({
      target_type: 'plan', text: '空景底图补充一张参考', base_revision: 3,
      target: { plan_key: 'p-wait', image_no: 'S03 K1', shot: 'S03', frame: 1,
        purpose: '空景底图', segment_ids: ['s1'] },
    })
    expect(postWait.reject).not.toBe(true)
    expect(state.keyframes.length).toBe(0)
    await flushPromises()
    let result = opinionComposer(wrapper, 'plan').get('[data-opinion-result]')
    expect(result.text()).toContain('已提交意见 OP-1001')
    expect(result.text()).toContain('规划 S03 K1 · 第 1 帧')
    expect(result.text()).toContain('处理状态：待处理')
    await detail.findAll('button').find(item => item.text().trim() === '关闭详情')!.trigger('click')
    await flushPromises()

    const plan = timeline.findAll('.storyboard-plan').find(item => item.attributes('data-plan-key') === 'p-need')!
    await plan.trigger('click')
    await flushPromises()
    detail = wrapper.get('[data-plan-detail]')
    expect(detail.text()).toContain('规划占位 S03 K2')
    expect(detail.text()).toContain('规划编号：p-need')
    expect(detail.text()).toContain('状态：待补料')
    expect(detail.text()).toContain('缺料：定妆 · 孟超')
    expect(detail.text()).toContain('第 2 帧')
    expect(detail.text()).toContain('用途：人物近景')
    await submitOpinionIn(opinionComposer(wrapper, 'plan'), '缺定妆图，先补孟超定妆')
    const post = opinionPostCalls(calls)[1].body
    expect(post).toMatchObject({
      target_type: 'plan', text: '缺定妆图，先补孟超定妆', base_revision: 3,
      target: { plan_key: 'p-need', image_no: 'S03 K2', shot: 'S03', frame: 2,
        purpose: '人物近景', segment_ids: ['s1'] },
    })
    expect(post.reject).not.toBe(true)
    expect(state.keyframes.length).toBe(0)
    expect(calls.filter(call => call.method !== 'GET' && call.path !== '/drama/repair-opinions')).toEqual([])
    result = opinionComposer(wrapper, 'plan').get('[data-opinion-result]')
    expect(result.text()).toContain('已提交意见 OP-1002')
    expect(result.text()).toContain('规划 S03 K2 · 第 2 帧')
    expect(result.text()).toContain('处理状态：待处理')
    expect((opinionComposer(wrapper, 'plan').get('textarea').element as HTMLTextAreaElement).value).toBe('')
    expect(opinionComposer(wrapper, 'plan').get('[data-opinion-list]').findAll('[data-opinion-item]').length).toBe(1)
  })

  it('规划占位版本变化时显示提交时与刷新后位置，保留原文并用新修订重试', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 8, shot_coverage: [{ shot: 'S03', start: 0, end: 8 }] }]
    state.keyframes = []
    state.imageSummary = {
      episode_id: 'e1',
      adopted: { image_plan: { document_id: 'doc-plan', revision: 3 } },
      counts: { positions: 1, planned: 1, registered: 0, reused: 0, waiting: 0, ready: 0 },
      plan_items: [{ plan_key: 'p-wait', image_no: 'S03 K1', shot: 'S03', frame: 1,
        purpose: '空景底图', status: 'to_prepare', status_label: '待备图', segment_ids: ['s1'] }],
      unmatched: [], waiting_items: [], reused_items: [],
    }
    state.imageRequests = []
    state.opinionFailure = 'version-conflict'
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    await timeline.findAll('.storyboard-plan').find(item => item.attributes('data-plan-key') === 'p-wait')!.trigger('click')
    await flushPromises()
    await submitOpinionIn(opinionComposer(wrapper, 'plan'), '按旧规划改')
    let composer = opinionComposer(wrapper, 'plan')
    const error = composer.get('[data-opinion-error]').text()
    expect(error).toContain('意见未提交')
    expect(error).toContain('提交时位置：规划 S03 K1 · 第 1 帧（修订 3）')
    expect(error).toContain('刷新后位置：规划 S03 K1 · 第 1 帧（修订 4）')
    expect(error).toContain('原文已保留')
    expect((composer.get('textarea').element as HTMLTextAreaElement).value).toBe('按旧规划改')
    expect(state.opinions.length).toBe(0)
    const firstClientId = opinionPostCalls(calls)[0].body.client_request_id

    await submitOpinionIn(opinionComposer(wrapper, 'plan'), '按旧规划改')
    const posts = opinionPostCalls(calls)
    expect(posts.length).toBe(2)
    expect(posts[1].body.client_request_id).not.toBe(firstClientId)
    expect(posts[1].body.base_revision).toBe(4)
    expect(state.keyframes.length).toBe(0)
    expect(calls.some(call => call.method !== 'GET' && call.path !== '/drama/repair-opinions')).toBe(false)
    composer = opinionComposer(wrapper, 'plan')
    expect(composer.get('[data-opinion-result]').text()).toContain('已提交意见 OP-1001')
    expect(composer.get('[data-opinion-result]').text()).toContain('规划 S03 K1 · 第 1 帧')
  })

  it('只有镜头时也可在段详情区提交镜头意见，不创建关键帧也不触发生成', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 6, shot_coverage: [{ shot: 'S03', start: 0, end: 6 }] }]
    state.keyframes = []
    state.imageRequests = []
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    const timeline = wrapper.get('[aria-label="分镜台时间轴"]')
    await timeline.get('button.storyboard-track-shot').trigger('click')
    await flushPromises()
    const detail = wrapper.get('[data-shot-detail]')
    expect(detail.text()).toContain('镜头 S03')
    expect(detail.text()).toContain('只有镜头也可以提意见')
    await submitOpinionIn(opinionComposer(wrapper, 'shot'), '这个镜头节奏再慢一点')
    const post = opinionPostCalls(calls)[0].body
    expect(post).toMatchObject({
      target_type: 'shot', text: '这个镜头节奏再慢一点',
      target: { shot: 'S03', segment_ids: ['s1'] },
    })
    expect(post.reject).not.toBe(true)
    expect(post.base_revision).toBeUndefined()
    expect(state.keyframes.length).toBe(0)
    expect(calls.some(call => call.path === '/drama/segments/s1/keyframes/review')).toBe(false)
    const result = opinionComposer(wrapper, 'shot').get('[data-opinion-result]')
    expect(result.text()).toContain('已提交意见 OP-1001')
    expect(result.text()).toContain('位置：镜头 S03')
    expect(result.text()).toContain('处理状态：待处理')
    expect(wrapper.find('.storyboard-request-detail').exists()).toBe(false)
  })

  it('提交时版本变化显示提交时与刷新后位置，保留原文并用新修订重试', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 6, shot_coverage: [{ shot: 'S03', start: 0, end: 6 }] }]
    state.imageRequests = [{ request_id: 'rq-a', image_no: 'S03 K2', shot: 'S03', frame: 2,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 2, selectable: true,
      references: [] }]
    state.opinionFailure = 'version-conflict'
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await requestCard(wrapper, 'S03 K2').trigger('click')
    await flushPromises()
    await submitOpinionIn(opinionComposer(wrapper, 'request'), '按旧版改')
    let composer = opinionComposer(wrapper, 'request')
    const error = composer.get('[data-opinion-error]').text()
    expect(error).toContain('意见未提交')
    expect(error).toContain('提交时修订 2')
    expect(error).toContain('当前修订 3')
    expect(error).toContain('提交时位置：S03 K2 · 第 2 帧（修订 2）')
    expect(error).toContain('刷新后位置：S03 K2 · 第 2 帧（修订 3）')
    expect(error).toContain('原文已保留')
    expect((composer.get('textarea').element as HTMLTextAreaElement).value).toBe('按旧版改')
    expect(wrapper.get('.storyboard-request-detail').text()).toContain('修订 3')
    expect(state.opinions.length).toBe(0)
    expect(opinionPostCalls(calls).length).toBe(1)
    const firstClientId = opinionPostCalls(calls)[0].body.client_request_id

    await submitOpinionIn(opinionComposer(wrapper, 'request'), '按旧版改')
    const posts = opinionPostCalls(calls)
    expect(posts.length).toBe(2)
    expect(posts[1].body.client_request_id).not.toBe(firstClientId)
    expect(posts[1].body.base_revision).toBe(3)
    expect(state.opinions.length).toBe(1)
    composer = opinionComposer(wrapper, 'request')
    expect(composer.get('[data-opinion-result]').text()).toContain('已提交意见 OP-1001')
    expect(composer.get('[data-opinion-result]').text()).toContain('位置：S03 K2 · 第 2 帧')
  })

  it('回读原文与提交不一致时保留原文并提示，核对后重试复用同一请求编号', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 6, shot_coverage: [{ shot: 'S03', start: 0, end: 6 }] }]
    state.imageRequests = [{ request_id: 'rq-a', image_no: 'S03 K2', shot: 'S03', frame: 2,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 2, selectable: true,
      references: [] }]
    state.opinionTamper = 'text'
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await requestCard(wrapper, 'S03 K2').trigger('click')
    await flushPromises()
    await submitOpinionIn(opinionComposer(wrapper, 'request'), '按原文核对')
    let composer = opinionComposer(wrapper, 'request')
    const error = composer.get('[data-opinion-error]').text()
    expect(error).toContain('回读核对与本次提交不一致')
    expect(error).toContain('回读原文与本次提交不一致')
    expect(error).toContain('原文已保留')
    expect((composer.get('textarea').element as HTMLTextAreaElement).value).toBe('按原文核对')
    expect(composer.find('[data-opinion-result]').exists()).toBe(false)
    expect(state.opinions.length).toBe(1)
    const firstClientId = opinionPostCalls(calls)[0].body.client_request_id

    state.opinionTamper = ''
    await submitOpinionIn(opinionComposer(wrapper, 'request'), '按原文核对')
    const posts = opinionPostCalls(calls)
    expect(posts.length).toBe(2)
    expect(posts[1].body.client_request_id).toBe(firstClientId)
    expect(state.opinions.length).toBe(1)
    composer = opinionComposer(wrapper, 'request')
    expect(composer.get('[data-opinion-result]').text()).toContain('已回读原意见 OP-1001')
    expect(composer.get('[data-opinion-result]').text()).toContain('按原文核对')
  })

  it('请求编号已绑定另一条意见时提示核对原意见，不改位置也不自动重复提交', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 6, shot_coverage: [{ shot: 'S03', start: 0, end: 6 }] }]
    state.imageRequests = [{ request_id: 'rq-a', image_no: 'S03 K2', shot: 'S03', frame: 2,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 2, selectable: true,
      references: [] }]
    state.opinionFailure = 'idempotency-conflict'
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await requestCard(wrapper, 'S03 K2').trigger('click')
    await flushPromises()
    await submitOpinionIn(opinionComposer(wrapper, 'request'), '按新版改')
    let composer = opinionComposer(wrapper, 'request')
    const error = composer.get('[data-opinion-error]').text()
    expect(error).toContain('意见未提交')
    expect(error).toContain('已用于另一条意见')
    expect(error).toContain('OP-9999')
    expect(error).toContain('提交时位置：S03 K2 · 第 2 帧（修订 2）')
    expect(error).toContain('原文已保留')
    expect(error).toContain('重试会使用新的请求编号')
    expect(error).not.toContain('刷新后位置')
    expect((composer.get('textarea').element as HTMLTextAreaElement).value).toBe('按新版改')
    expect(state.opinions.length).toBe(0)
    const firstClientId = opinionPostCalls(calls)[0].body.client_request_id

    /* 用户确认不是重复后再次提交：换新请求编号，不覆盖原来的意见记录。 */
    await submitOpinionIn(opinionComposer(wrapper, 'request'), '按新版改')
    const posts = opinionPostCalls(calls)
    expect(posts.length).toBe(2)
    expect(posts[1].body.client_request_id).not.toBe(firstClientId)
    expect(state.opinions.length).toBe(1)
    composer = opinionComposer(wrapper, 'request')
    expect(composer.get('[data-opinion-result]').text()).toContain('已提交意见 OP-1001')
  })

  it('关键帧意见同事务打回为待返修，刷新后可见状态变化且旧接口不再调用', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S01', start: 0, end: 5 }] }]
    state.imageRequests = []
    state.keyframes = [{ id: 'f1', segment_id: 's1', shot: 'S01', frame: 1, status: 'pending', current: true,
      changed_references: [], notes: [], reference_images: [] }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    expect(keyframeStatusTag(wrapper)).toBe('已生效')
    await submitOpinionIn(opinionComposer(wrapper, 'keyframe'), '人物表情再自然一点')
    const post = opinionPostCalls(calls)[0].body
    expect(post).toMatchObject({
      target_type: 'keyframe', text: '人物表情再自然一点', reject: true,
      target: { keyframe_id: 'f1', shot: 'S01', frame: 1, segment_ids: ['s1'] },
    })
    expect(post.target.request_id).toBeUndefined()
    expect(post.target.image_no).toBeUndefined()
    expect(calls.some(call => call.path === '/drama/segments/s1/keyframes/review')).toBe(false)
    expect(state.keyframes[0].status).toBe('changes_requested')
    expect(state.keyframes[0].notes.length).toBe(1)
    expect(keyframeStatusTag(wrapper)).toBe('待返修')
    let composer = opinionComposer(wrapper, 'keyframe')
    expect(composer.get('[data-opinion-result]').text()).toContain('已提交意见 OP-1001')
    expect(composer.get('[data-opinion-result]').text()).toContain('处理状态：待返修')
    expect(composer.get('[data-opinion-list]').findAll('[data-opinion-item]').length).toBe(1)
    /* 同一条打回记录不再以旧备注形式重复显示：结果行与原意见各一次，没有第三条旧备注。 */
    expect(composer.findAll('p').filter(item => item.text().includes('人物表情再自然一点')).length).toBe(2)

    /* 别处完成返修后回到页面：关键帧状态与意见列表按事件重新读取。 */
    state.keyframes[0].status = 'confirmed'
    window.dispatchEvent(new Event('focus'))
    await flushPromises()
    expect(keyframeStatusTag(wrapper)).toBe('已生效')
    composer = opinionComposer(wrapper, 'keyframe')
    expect(composer.get('[data-opinion-result]').text()).toContain('OP-1001')
  })

  it('关键帧打回响应丢失时按请求编号回读，只打回一次且不重复写旧备注', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S01', start: 0, end: 5 }] }]
    state.imageRequests = []
    state.keyframes = [{ id: 'f1', segment_id: 's1', shot: 'S01', frame: 1, status: 'pending', current: true,
      changed_references: [], notes: [], reference_images: [] }]
    state.opinionFailure = 'network-after-save'
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await submitOpinionIn(opinionComposer(wrapper, 'keyframe'), '表情不自然，打回重做')
    const posts = opinionPostCalls(calls)
    expect(posts.length).toBe(1)
    expect(posts[0].body.reject).toBe(true)
    expect(state.keyframes[0].status).toBe('changes_requested')
    expect(state.keyframes[0].notes.length).toBe(1)
    expect(state.opinions.length).toBe(1)
    expect(calls.some(call => call.path === '/drama/segments/s1/keyframes/review')).toBe(false)
    const composer = opinionComposer(wrapper, 'keyframe')
    expect(composer.get('[data-opinion-message]').text()).toContain('已按请求编号回读确认保存成功')
    expect(composer.get('[data-opinion-result]').text()).toContain('OP-1001')
    expect(composer.get('[data-opinion-result]').text()).toContain('待返修')
    expect(keyframeStatusTag(wrapper)).toBe('待返修')
    expect((composer.get('textarea').element as HTMLTextAreaElement).value).toBe('')
  })

  it('关键帧已被替换时保留旧版本详情与原文，提示失败位置且不把意见转给新关键帧', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S01', start: 0, end: 5 }] }]
    state.imageRequests = []
    state.keyframes = [{ id: 'f1', segment_id: 's1', shot: 'S01', frame: 1, status: 'pending', current: true,
      changed_references: [], notes: [], reference_images: [] }]
    state.opinionFailure = 'target-replaced'
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    await submitOpinionIn(opinionComposer(wrapper, 'keyframe'), '旧版本关键帧的意见')
    const posts = opinionPostCalls(calls)
    expect(posts.length).toBe(1)
    expect(state.opinions.length).toBe(0)
    expect(state.keyframes.filter((row: any) => row.current).map((row: any) => row.id)).toEqual(['f2'])
    const composers = wrapper.findAll('[data-opinion-target="keyframe"]')
    expect(composers.length).toBe(2)
    const staleComposer = composers.find((item: any) =>
      (item.get('textarea').element as HTMLTextAreaElement).value === '旧版本关键帧的意见')!
    expect(staleComposer).toBeTruthy()
    const staleDetail = wrapper.get('.stale-keyframe-detail')
    expect(staleDetail.text()).toContain('旧版本')
    expect(staleDetail.text()).toContain('不会自动转给新关键帧')
    const error = staleComposer.get('[data-opinion-error]').text()
    expect(error).toContain('意见未提交')
    expect(error).toContain('已不是当前版本')
    expect(error).toContain('提交时位置：关键帧 S01 第 1 帧')
    expect(error).toContain('原文已保留')
    const currentComposer = composers.find((item: any) => item !== staleComposer)!
    expect((currentComposer.get('textarea').element as HTMLTextAreaElement).value).toBe('')

    /* 旧版本详情可收起；新关键帧不接收上一处原文，后台也没有多写一条意见。 */
    await staleDetail.findAll('button').find((item: any) => item.text().trim() === '关闭旧版本')!.trigger('click')
    await flushPromises()
    expect(wrapper.find('.stale-keyframe-detail').exists()).toBe(false)
    expect(wrapper.findAll('[data-opinion-target="keyframe"]').length).toBe(1)
    expect(opinionPostCalls(calls).length).toBe(1)
  })

  it('关键帧同帧多图时不自动取第一张，先选图位再按所选需求提交', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S01', start: 0, end: 5 }] }]
    state.keyframes = [{ id: 'f1', segment_id: 's1', shot: 'S01', frame: 1, status: 'pending', current: true,
      changed_references: [], notes: [], reference_images: [] }]
    state.imageRequests = [
      { request_id: 'rq-a', image_no: 'S01 K1', shot: 'S01', frame: 1, segment_ids: ['s1'],
        status: 'ready', status_label: '待生成', revision: 2, selectable: true, references: [] },
      { request_id: 'rq-b', image_no: 'S01 K2', shot: 'S01', frame: 1, segment_ids: ['s1'],
        status: 'ready', status_label: '待生成', revision: 2, selectable: true, references: [] },
    ]
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    let box = opinionComposer(wrapper, 'keyframe')
    const choices = box.get('[data-keyframe-request-choice]')
    expect(choices.text()).toContain('这一帧对应多张图片需求')
    expect(choices.findAll('input[type="radio"]').length).toBe(2)
    expect(box.find('[data-keyframe-request-hint]').exists()).toBe(false)

    /* 未选图位直接提交：不自动带第一张的需求编号；后台无法唯一确定，返回候选后保留原文。 */
    await submitOpinionIn(box, '这帧人物表情不对')
    let posts = opinionPostCalls(calls)
    expect(posts.length).toBe(1)
    expect(posts[0].body.target.request_id).toBeUndefined()
    expect(posts[0].body.target.image_no).toBeUndefined()
    expect(state.opinions.length).toBe(0)
    box = opinionComposer(wrapper, 'keyframe')
    expect(box.get('[data-opinion-error]').text()).toContain('有多张图片需求')
    expect(box.get('[data-opinion-error]').text()).toContain('请在该关键帧的图位列明确选择本次意见的图位后重新提交')
    expect(box.get('[data-opinion-error]').text()).toContain('原文已保留')
    expect((box.get('textarea').element as HTMLTextAreaElement).value).toBe('这帧人物表情不对')
    expect(opinionPostCalls(calls).some(call => call.path === '/drama/segments/s1/keyframes/review')).toBe(false)

    /* 明确选择第二张：原文保留，提示已选图位；提交才带第二张的需求编号与图号。 */
    const second = box.get('[data-keyframe-request-choice]').findAll('input[type="radio"]')
      .find(input => input.attributes('value') === 'rq-b')!
    await second.setValue(true)
    await flushPromises()
    box = opinionComposer(wrapper, 'keyframe')
    expect((box.get('textarea').element as HTMLTextAreaElement).value).toBe('这帧人物表情不对')
    expect(box.find('[data-opinion-error]').exists()).toBe(false)
    expect(box.get('[data-opinion-message]').text()).toContain('已选择图位')
    expect(box.get('[data-opinion-message]').text()).toContain('图位 S01 K2')
    await submitOpinionIn(box, '这帧人物表情不对')
    posts = opinionPostCalls(calls)
    expect(posts.length).toBe(2)
    expect(posts[1].body.target).toMatchObject({
      keyframe_id: 'f1', request_id: 'rq-b', image_no: 'S01 K2', shot: 'S01', frame: 1, segment_ids: ['s1'],
    })
    expect(posts[1].body.base_revision).toBe(2)
    expect(posts[1].body.reject).toBe(true)
    expect(state.opinions.length).toBe(1)
    expect(state.opinions[0].target).toMatchObject({ request_id: 'rq-b', image_no: 'S01 K2' })
    box = opinionComposer(wrapper, 'keyframe')
    expect(box.get('[data-opinion-result]').text()).toContain('关键帧 S01 第 1 帧 · 图位 S01 K2')
    expect(box.get('[data-opinion-list]').text()).toContain('图位 S01 K2')
  })

  it('关键帧同帧只有一张需求时自动绑定图位，提交带需求编号、图号与修订', async () => {
    const { wrapper, calls, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S01', start: 0, end: 5 }] }]
    state.keyframes = [{ id: 'f1', segment_id: 's1', shot: 'S01', frame: 1, status: 'pending', current: true,
      changed_references: [], notes: [], reference_images: [] }]
    state.imageRequests = [{ request_id: 'rq-a', image_no: 'S01 K1', shot: 'S01', frame: 1,
      segment_ids: ['s1'], status: 'ready', status_label: '待生成', revision: 2, selectable: true, references: [] }]
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    let box = opinionComposer(wrapper, 'keyframe')
    expect(box.find('[data-keyframe-request-choice]').exists()).toBe(false)
    expect(box.get('[data-keyframe-request-hint]').text()).toContain('本次意见图位：S01 K1（rq-a）')
    await submitOpinionIn(box, '这张关键帧要重出')
    const posts = opinionPostCalls(calls)
    expect(posts.length).toBe(1)
    expect(posts[0].body.target).toMatchObject({
      keyframe_id: 'f1', request_id: 'rq-a', image_no: 'S01 K1', shot: 'S01', frame: 1, segment_ids: ['s1'],
    })
    expect(posts[0].body.base_revision).toBe(2)
    expect(posts[0].body.reject).toBe(true)
    expect(state.opinions.length).toBe(1)
    expect(state.opinions[0].target).toMatchObject({ request_id: 'rq-a', image_no: 'S01 K1' })
    box = opinionComposer(wrapper, 'keyframe')
    expect(box.get('[data-opinion-result]').text()).toContain('关键帧 S01 第 1 帧 · 图位 S01 K1')
    expect(calls.some(call => call.path === '/drama/segments/s1/keyframes/review')).toBe(false)
  })

  it('意见读取服务出错时显示读取失败并可重试，不伪装成暂无意见', async () => {
    const { wrapper, state } = await mountPage()
    state.segments = [{ ...segment, duration: 5, shot_coverage: [{ shot: 'S01', start: 0, end: 5 }] }]
    state.keyframes = [{ id: 'f1', segment_id: 's1', shot: 'S01', frame: 1, status: 'pending', current: true,
      changed_references: [], notes: [], reference_images: [] }]
    state.imageRequests = []
    state.opinionGetFailure = '500'
    await openProject(wrapper)
    await enterStoryboard(wrapper)
    let box = opinionComposer(wrapper, 'keyframe')
    expect(box.text()).toContain('已有意见读取失败')
    expect(box.text()).toContain('后台内部错误')
    expect(box.text()).not.toContain('暂无意见')
    expect(box.text()).not.toContain('该关键帧已有意见（0 条）')

    state.opinionGetFailure = ''
    await box.findAll('button').find((item: any) => item.text().trim() === '重试')!.trigger('click')
    await flushPromises()
    box = opinionComposer(wrapper, 'keyframe')
    expect(box.text()).not.toContain('已有意见读取失败')
    expect(box.text()).not.toContain('暂无意见')
  })
})
