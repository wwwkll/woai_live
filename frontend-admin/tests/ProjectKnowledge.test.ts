import { mount, flushPromises } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'
import ProjectKnowledge from '../src/ProjectKnowledge.vue'

const catalog = {
  kb: { name: '项目知识库' },
  related_project_ids: [],
  categories: [
    { id: 'place', name: '场地', code: 'place', media: true, fields: [] },
  ],
  catalog: [
    {
      id: 'place-1', category_name: '场地', category_id: 'place', name: '树林',
      summary: '以倚靠树为参照。', aliases: [], relation_count: 1, materials: 9,
      media: [
        ...Array.from({ length: 6 }, (_, i) => ({
          asset_id: 'image-' + i, name: '树林参考 ' + (i + 1), mime: 'image/png',
          type: 'image', field: 'photo', field_name: '场景参考', purpose: '场01',
        })),
        ...Array.from({ length: 3 }, (_, i) => ({
          asset_id: 'audio-' + i, name: '树林底声 ' + (i + 1), mime: 'audio/wav',
          type: 'audio', field: 'sound', field_name: '环境声', purpose: '场01',
        })),
      ],
    },
    {
      id: 'place-2', category_name: '场地', category_id: 'place', name: '海岸',
      summary: '面向海为前方。', aliases: [], relation_count: 0, materials: 0, media: [],
    },
  ],
}

const detail = {
  id: 'place-1', name: '树林', summary: '以倚靠树为参照。', category: { name: '场地' },
  profile_id: null, relations: [], nodes: [], state_count: 1, missing: [], doc_id: null,
  fields: catalog.catalog[0].media.map((m, i) => ({
    id: 'field-' + i, code: m.field, name: m.field_name, type: m.type,
  })),
  values: Object.fromEntries(catalog.catalog[0].media.map(m => [
    m.field, { state: 'filled', value: { asset_id: m.asset_id, name: m.name, purpose: m.purpose } },
  ])),
}

async function page() {
  const wrapper = mount(ProjectKnowledge, {
    props: {
      error: '', projectId: 'p1',
      call: (async (path: string) => {
        if (path.endsWith('/kb?catalog=1')) return catalog
        if (path.includes('/kb/resources/place-1')) return detail
        return {}
      }) as any,
      projects: [], roles: [], episodes: [], documents: [], sources: [],
      assets: [],
    },
  })
  await flushPromises()
  return wrapper
}

describe('ProjectKnowledge 素材卡片', () => {
  it('展示图片和音频的数量及预览入口，并截断超出部分', async () => {
    const wrapper = await page()
    await wrapper.findAll('.resource-tabs button').find(button => button.text().includes('全部资源'))!.trigger('click')
    const cards = wrapper.findAll('.resource-card')
    expect(cards).toHaveLength(2)

    const withMedia = cards[0]
    expect(withMedia.text()).toContain('6 张图 · 3 段音频')
    expect(withMedia.findAll('.card-thumb')).toHaveLength(5)
    expect(withMedia.find('.card-more').text()).toBe('+2')
    expect(withMedia.findAll('.audio-chip')).toHaveLength(3)
    expect(withMedia.find('.audio-more').text()).toBe('+1')
    expect(cards[1].find('.card-media').exists()).toBe(false)
  })

  it('点小图只打开单张预览，不进入资源详情', async () => {
    const dialog = window.HTMLDialogElement?.prototype
    if (dialog && !dialog.showModal) dialog.showModal = function () { this.setAttribute('open', '') }
    const wrapper = await page()
    await wrapper.findAll('.resource-tabs button').find(button => button.text().includes('全部资源'))!.trigger('click')
    await wrapper.find('.card-thumb').trigger('click')
    const preview = wrapper.find('dialog.media-preview')
    expect(preview.exists()).toBe(true)
    expect(preview.find('img').attributes('src')).toBe('/api/drama/assets/image-0/file')
    expect(wrapper.find('.resource-detail').exists()).toBe(false)
  })

  it('详情按图片和音频分组展示关联素材', async () => {
    const wrapper = await page()
    await wrapper.findAll('.resource-tabs button').find(button => button.text().includes('全部资源'))!.trigger('click')
    await wrapper.find('.card-body').trigger('click')
    await flushPromises()
    const media = wrapper.find('.detail-media')
    expect(media.exists()).toBe(true)
    expect(media.text()).toContain('关联素材')
    expect(media.text()).toContain('图片 6 张')
    expect(media.text()).toContain('音频 3 段')
    expect(media.findAll('.media-grid figure')).toHaveLength(6)
    expect(media.findAll('.media-audio audio')).toHaveLength(3)
  })
})
