import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import StructuredDoc from '../src/StructuredDoc.vue'
import {
  buildDocModel, docShape, docSummary, outlineNodes, parseDocContent, prettyJson,
} from '../src/structuredDoc'

const design = {
  首部: {
    项目与集次: '测试项目，第01集',
    本次范围与采用剧本版本: '第01集全集',
    执行设置: '16:9，共12镜',
    关联分析稿: '分析稿 rev1',
  },
  一_逐段连续拍法: [{
    场段: '场01-段01',
    段落名称: '树林初见',
    场级空间: '外景树林，午后',
    场级人物: '夏海、未晴',
    场级状态: '两人衣着整洁',
    场级承接: null,
    设计单元: [{
      单元编号: '单元01',
      人物关系: '两人相向约两步',
      表演过程: '未晴走入站定，夏海抬头',
      角色状态: '承场级状态',
      画面与摄影: '关系中景，固定平视',
      运镜方式: '固定',
      背景: '树林空地',
      声音安排: '蝉鸣底声；对白现场声',
      进入退出与接续: '接单元02',
    }, {
      单元编号: '单元02',
      人物关系: '两人对视',
      表演过程: '夏海愣住回应',
      角色状态: '承场级状态',
      画面与摄影: '近景',
      运镜方式: '固定',
      背景: '树林空地',
      声音安排: '对白现场声',
      进入退出与接续: '接单元03',
      新增说明: '未来字段内容',
    }],
  }],
  二_制作交接与未决事项: {
    '2.1_已有可用的空间与素材': 'E1 树林',
    '2.2_待创建的素材': '无',
    '2.3_后期声音需求': '蝉鸣与风',
    '2.4_技术可调范围与未决事项': '时长可微调',
  },
  正式版本号: '导演设计v1',
  编号: '第01集_导演设计',
  修订: 1,
}

const storyboard = {
  结构版本: '分镜v1',
  编号: '第01集_分镜稿',
  修订: 1,
  首部: { 采用导演: '导演设计 rev1', 执行条件: '16:9' },
  场: [{
    场号: '场01',
    地点与时间: '树林，午后',
    共用资料: '林间空地',
    场级状态: '两人站立',
    组: [{
      组号: 'G01',
      包含镜: 'S01—S02',
      采用总时长: '12秒',
      分组原因与必要条件: '同场连续初见',
      镜: [{
        镜号: 'S01',
        导演场段或单元原编号: '场01-段01单元01',
        采用秒数: '6秒',
        画面摄影: '关系中景',
        人物与环境关系: '两人相向',
        角色状态: '承场级状态',
        镜内过程: '未晴问，夏海抬头',
        接续: '接 S02',
      }, {
        镜号: 'S02',
        导演场段或单元原编号: '场01-段01单元02',
        采用秒数: '6秒',
        画面摄影: '近景',
        人物与环境关系: '两人对视',
        角色状态: '承上一镜',
        镜内过程: '夏海回应',
        接续: '接场02',
      }],
      组级补充: '组起于独读',
    }],
  }],
  二_制作交接: [{
    类别: '声音',
    事项或实际编号: '连续底声方案',
    状态: '待提供',
    影响场镜组及受限步骤: '场01 G01',
    下一步及验收证据: '声音方案编号',
  }],
}

describe('结构化文档识别与阅读模型', () => {
  it('识别纯 JSON、代码块中的 JSON 和普通 Markdown', () => {
    const direct = parseDocContent(JSON.stringify(design))
    expect(direct.kind).toBe('json')
    expect(direct.data).toMatchObject({ 编号: '第01集_导演设计' })

    const fenced = parseDocContent('# 导演设计\n\n```json\n' + JSON.stringify(storyboard, null, 2) + '\n```\n')
    expect(fenced.kind).toBe('json')
    expect(fenced.prefix).toBe('# 导演设计')
    expect(fenced.suffix).toBeUndefined()

    const markdown = parseDocContent('# 标题\n\n普通正文')
    expect(markdown.kind).toBe('markdown')
    expect(parseDocContent('')).toEqual({ kind: 'empty' })

    const bareFence = parseDocContent('说明\n```\n{"结构版本":"导演设计v1"}\n```')
    expect(bareFence.kind).toBe('json')
    expect(bareFence.prefix).toBe('说明')
  })

  it('按结构版本识别类型，兼容用正式版本号标识的导演设计', () => {
    expect(docShape(design)).toBe('director_design')
    expect(docShape(storyboard)).toBe('storyboard')
    expect(docShape({ '二_逐段分析': [] })).toBe('director_analysis')
    expect(docShape({ 任意: '字段' })).toBe('generic')
  })

  it('导演设计按场段和设计单元建模型，新增字段追加在末尾', () => {
    const model = buildDocModel(design, docShape(design))
    expect(model.map(item => item.title)).toEqual(['首部', '一、逐段连续拍法', '二、制作交接与未决事项'])
    const scene = model[1].children[0]
    expect(scene.title).toBe('树林初见')
    expect(scene.subtitle).toBe('场01-段01')
    expect(scene.children.map(unit => unit.title)).toEqual(['单元01', '单元02'])
    const extra = scene.children[1].groups.find(group => group.title === '其他字段')
    expect(extra?.fields.map(field => field.value)).toContain('未来字段内容')
    expect(model[2].groups[0].fields[0].label).toBe('2.1 已有可用的空间与素材')
  })

  it('分镜按场、组、镜三级建模型，制作交接转为表格', () => {
    const model = buildDocModel(storyboard)
    const scenes = model.find(item => item.title === '场')
    expect(scenes?.subtitle).toBe('1 场')
    const scene = scenes?.children[0]
    expect(scene?.title).toBe('场01')
    const groups = scene?.children[0]
    expect(groups?.title).toBe('G01')
    expect(groups?.children.map(shot => shot.title)).toEqual(['S01', 'S02'])
    const handover = model.find(item => item.id === 'storyboard.handover')
    expect(handover?.table?.columns.map(column => column.label)).toContain('下一步及验收证据')
    expect(handover?.table?.rows.length).toBe(1)
  })

  it('卡片摘要与 JSON 源文都不改变原始结构', () => {
    expect(docSummary(JSON.stringify(storyboard))).toContain('分镜稿 · 1 场 · 1 组 · 2 镜')
    expect(docSummary(JSON.stringify(design))).toContain('导演设计 · 1 个场段 · 2 个设计单元')
    expect(docSummary('# 标题\n\n正文')).toContain('标题 正文')
    expect(prettyJson(storyboard)).toContain('\n  "结构版本": "分镜v1"')
    expect(JSON.parse(prettyJson(storyboard))).toEqual(storyboard)
  })

  it('章节大纲覆盖场段层级', () => {
    const model = buildDocModel(design)
    expect(outlineNodes(model).map(node => node.title)).toContain('树林初见')
  })
})

describe('结构化预览组件', () => {
  it('展示导演设计的场段、单元、声音和制作交接字段', () => {
    const wrapper = mount(StructuredDoc, { props: { data: design } })
    const text = wrapper.text()
    expect(text).toContain('导演设计')
    expect(text).toContain('树林初见')
    expect(text).toContain('单元01')
    expect(text).toContain('人物关系')
    expect(text).toContain('声音安排')
    expect(text).toContain('2.1 已有可用的空间与素材')
    expect(text).toContain('未来字段内容')
  })

  it('支持全部收起和全部展开', async () => {
    const wrapper = mount(StructuredDoc, { props: { data: design } })
    expect(wrapper.get('.sd-node-body').attributes('style') || '').not.toContain('display: none')
    const collapse = wrapper.findAll('button').find(item => item.text() === '全部收起')
    await collapse!.trigger('click')
    expect(wrapper.get('.sd-node-body').attributes('style')).toContain('display: none')
    const expand = wrapper.findAll('button').find(item => item.text() === '全部展开')
    await expand!.trigger('click')
    expect(wrapper.get('.sd-node-body').attributes('style') || '').not.toContain('display: none')
  })
})
