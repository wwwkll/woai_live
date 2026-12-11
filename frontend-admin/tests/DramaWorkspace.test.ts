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
    tasks: [] as any[],
    episodes: [{ id: 'ref-1', title: '原始字幕｜测试', type: '内容', segments: 1,
      is_summary: false,
      source: { bvid: 'BV1', url: 'https://www.bilibili.com/video/BV1', title: '测试来源' } }] as any[],
    docs: [documentRow] as any[],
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
      return { data: { ...project, episodes: [episode], documents: [state.worldDoc] } }
    }
    if (path === '/drama/projects/p1/documents' && method === 'GET') {
      return { data: [documentRow, state.worldDoc] }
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
      return { data: { status: body.status, notes: [{ id: 'feedback', text: body.note }] } }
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
    if (path === '/drama/segments/s1/prompts') return { data: [prompt] }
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

async function editMarkdown(wrapper: any) {
  const tabs = wrapper.findAll('.drama-modal .doc-tabs button')
  const target = tabs.find((item: any) => item.text().trim() === '编辑')
  expect(target, '找不到编辑页签').toBeTruthy()
  await target.trigger('click')
  await flushPromises()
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
    expect(calls.find(call => call.path === '/drama/segments/s1/keyframes/review')?.body).toMatchObject({
      keyframe_id: 'f1', reference_id: 'a1', note: '保留同一套定妆',
    })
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
    expect(wrapper.text()).toContain('文档中心')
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

  it('文档中心按归属分组，并可切换到某一集查看', async () => {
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
})
