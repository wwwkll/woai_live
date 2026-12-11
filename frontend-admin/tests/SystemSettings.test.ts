import { flushPromises, mount } from '@vue/test-utils'
import { ref } from 'vue'
import { describe, expect, it, vi } from 'vitest'
import SystemSettings from '../src/SystemSettings.vue'
import GenerationQueue from '../src/GenerationQueue.vue'

function makeQueue() {
  return {
    snapshot: ref({
      enabled: true, paused: false, current: null, queued: [], history: [],
      health: {}, blocked_reason: '',
    }),
    error: ref(''), intents: ref({}), loaded: ref(true),
    refresh: vi.fn(async () => {}), refreshRemote: vi.fn(async () => {}),
    control: vi.fn(async () => {}), remove: vi.fn(async () => {}),
    recover: vi.fn(async () => {}), preflight: vi.fn(async () => ({})),
    edit: vi.fn(async () => {}), clearIntent: vi.fn(),
  }
}

function makeApi(mode = 'IDLE') {
  const calls: Array<{ path: string; method: string; body: any }> = []
  const api = vi.fn(async (path: string, method = 'GET', body?: any) => {
    calls.push({ path, method, body })
    if (path === '/model-services' && method === 'GET') {
      return [{ id: 'llm', provider: 'deepseek', endpoint: 'https://api.deepseek.com',
        model: 'deepseek-chat', checked: true, summary: '可用', has_key: true }]
    }
    if (path === '/model-services/llm' && method === 'PUT') return {}
    if (path === '/drama/mode' && method === 'GET') return { mode, reason: '', updated_at: '2026-10-31' }
    if (path === '/drama/mode' && method === 'PUT') return { mode: body.mode, reason: body.reason }
    if (path === '/comfyui/queue') {
      return { current: null, queued: [{ id: 'live-1', status: 'queued' }], history: [] }
    }
    if (path === '/drama/queue') {
      return {
        mode: 'DRAMA', run_mode: 'DRAMA', paused: false, deferred_for_live: false,
        current: { segment_no: 1, pid: 'A', status: 'running', attempt: 1 },
        queued: [{ id: 'drama-1', segment_no: 2, pid: 'B', duration: 6, stage: 'pass2' }],
        history: [],
      }
    }
    if (path === '/drama/queue/pause' && method === 'POST') {
      return { paused: body.paused }
    }
    return null
  })
  return { api, calls }
}

describe('系统设置与共用队列页面', () => {
  it('系统设置显示模型服务并切换运行模式', async () => {
    const setup = makeApi()
    const wrapper = mount(SystemSettings, {
      props: { api: setup.api as any, tab: 'runtime', avatars: [], avatarId: '' },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('全局运行模式')
    expect(wrapper.text()).toContain('当前模式：IDLE')
    const dramaButton = wrapper.findAll('button').find(item => item.text() === 'DRAMA')
    expect(dramaButton).toBeTruthy()
    await dramaButton!.trigger('click')
    await flushPromises()
    const change = setup.calls.find(call => call.path === '/drama/mode' && call.method === 'PUT')
    expect(change?.body).toEqual({ mode: 'DRAMA', reason: '' })
    expect(wrapper.text()).toContain('运行模式已切换为 DRAMA')
  })

  it('共用队列按来源分区并暂停短剧队列', async () => {
    const setup = makeApi()
    const wrapper = mount(GenerationQueue, {
      props: { api: setup.api as any, queue: makeQueue() as any, open: true },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('直播队列')
    expect(wrapper.text()).toContain('短剧队列')
    expect(wrapper.text()).toContain('短剧任务正在执行')
    expect(wrapper.text()).toContain('第1段 A')
    expect(wrapper.text()).toContain('二采')
    const pause = wrapper.findAll('button').find(item => item.text() === '暂停短剧')
    expect(pause).toBeTruthy()
    await pause!.trigger('click')
    await flushPromises()
    expect(setup.calls.some(call => call.path === '/drama/queue/pause'
      && call.method === 'POST' && call.body.paused === true)).toBe(true)
  })
})
