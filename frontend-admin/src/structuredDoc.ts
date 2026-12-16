/**
 * 结构化文档识别、摘要与阅读模型。
 *
 * 文档正文可能有两种存储形式：MCP 直接上传的纯 JSON，或插件提交的
 * Markdown 标题加 ```json 代码块。本模块只读正文，不改变原始文本。
 */

export type JsonRecord = Record<string, unknown>

export type DocShape = 'director_analysis' | 'director_design' | 'storyboard' | 'generic'

export interface ParsedDoc {
  kind: 'json' | 'markdown' | 'empty'
  data?: unknown
  prefix?: string
  suffix?: string
}

export interface DocField {
  key: string
  label: string
  value: unknown
}

export interface DocGroup {
  title?: string
  fields: DocField[]
}

export interface DocColumn {
  key: string
  label: string
}

export interface DocTable {
  columns: DocColumn[]
  rows: JsonRecord[]
}

export interface DocNode {
  id: string
  title: string
  subtitle?: string
  badge?: string
  groups: DocGroup[]
  children: DocNode[]
  table?: DocTable
  level: number
}

export interface DocMetaItem {
  label: string
  value: string
}

const META_KEYS = new Set(['结构版本', '正式版本号', '编号', '修订'])
const FENCE = /```\s*json[^\n]*\n([\s\S]*?)```/i
const TITLE_KEYS = ['场段', '单元编号', '镜号', '组号', '场号', '段落名称', '名称', '标题', 'title', 'name', '编号', 'id']

const ANALYSIS_ORDER = [
  '场段', '段落名称', '关键段判定', '剧情分数', '剧本依据与必要保留内容',
  '本段必需经历、已有承载及待决定演法', '本段必需经历已有承载及待决定演法',
  '候选甲与候选乙', '观众体验与采用决定', '拍法落点',
]
const TASK_ORDER = ['本次范围', '本次镜数作用范围与摄影强度', '实际提供资料与已确认条件', '实际画幅与整体取向', '采用剧本及版本']
const DESIGN_HEAD_ORDER = ['项目与集次', '本次范围与采用剧本版本', '执行设置', '关联分析稿']
const SCENE_ORDER = ['场级空间', '场级人物', '场级状态', '场级承接']
const UNIT_GROUPS: Array<[string, string[]]> = [
  ['人物与表演', ['人物关系', '表演过程', '角色状态']],
  ['画面与摄影', ['画面与摄影', '运镜方式', '背景']],
  ['声音', ['声音安排']],
  ['接续', ['进入退出与接续']],
]
const STORYBOARD_HEAD_ORDER = ['项目与集次与范围', '采用导演', '执行条件', '物理世界依据']
const SHOT_ORDER = ['画面摄影', '人物与环境关系', '角色状态', '镜内过程', '接续']

function isRecord(value: unknown): value is JsonRecord {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function records(value: unknown): JsonRecord[] {
  return Array.isArray(value) ? value.filter(isRecord) : []
}

function has(obj: JsonRecord, key: string) {
  return Object.prototype.hasOwnProperty.call(obj, key)
}

function text(value: unknown): string {
  if (typeof value === 'string') return value.trim()
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return ''
}

function clip(value: string, limit: number) {
  const normalized = value.replace(/\s+/g, ' ').trim()
  return normalized.length > limit ? normalized.slice(0, limit).trimEnd() + '…' : normalized
}

function tryJson(value: string): { ok: true; value: unknown } | { ok: false } {
  try {
    return { ok: true, value: JSON.parse(value) }
  } catch {
    return { ok: false }
  }
}

/** 把中文点号或数字编号字段名显示成可读标签。其他字段名保持原样。 */
export function displayLabel(key: string): string {
  const value = String(key ?? '')
  const numeric = value.match(/^(\d+(?:\.\d+)*)_(.+)$/)
  if (numeric) return `${numeric[1]} ${numeric[2]}`
  const chinese = value.match(/^([一二三四五六七八九十]+)_(.+)$/)
  if (chinese) return `${chinese[1]}、${chinese[2]}`
  return value
}

/** 识别正文：纯 JSON、代码块中的 JSON，或普通 Markdown/纯文本。 */
export function parseDocContent(content: unknown): ParsedDoc {
  const raw = String(content ?? '').replace(/^\uFEFF/, '')
  const trimmed = raw.trim()
  if (!trimmed) return { kind: 'empty' }
  if (trimmed.startsWith('{') || trimmed.startsWith('[')) {
    const direct = tryJson(trimmed)
    if (direct.ok && (isRecord(direct.value) || Array.isArray(direct.value))) {
      return { kind: 'json', data: direct.value }
    }
  }
  const fence = FENCE.exec(raw) || /```[^\n]*\n([\s\S]*?)```/.exec(raw)
  if (fence) {
    const payload = tryJson(fence[1].trim())
    if (payload.ok && (isRecord(payload.value) || Array.isArray(payload.value))) {
      const index = fence.index ?? 0
      return {
        kind: 'json',
        data: payload.value,
        prefix: raw.slice(0, index).trim() || undefined,
        suffix: raw.slice(index + fence[0].length).trim() || undefined,
      }
    }
  }
  return { kind: 'markdown' }
}

/** 按结构版本识别文档类型；无法识别时回退到文档类型字段。 */
export function docShape(data: unknown, docType = ''): DocShape {
  if (!isRecord(data)) return 'generic'
  const version = text(data['结构版本']) || text(data['正式版本号'])
  if (version.includes('导演分析')) return 'director_analysis'
  if (version.includes('导演设计')) return 'director_design'
  if (version.includes('分镜')) return 'storyboard'
  if (Array.isArray(data['二_逐段分析']) || Array.isArray(data['一_逐段分析'])) return 'director_analysis'
  if (Array.isArray(data['一_逐段连续拍法'])) return 'director_design'
  if (Array.isArray(data['场']) && records(data['场']).length) return 'storyboard'
  if (docType === 'director_analysis' || docType === 'director_design' || docType === 'storyboard') return docType
  return 'generic'
}

/** 结构版本、编号、修订等身份字段。 */
export function docMeta(data: unknown): DocMetaItem[] {
  if (!isRecord(data)) return []
  const items: DocMetaItem[] = []
  const version = text(data['结构版本']) || text(data['正式版本号'])
  if (version) items.push({ label: '结构版本', value: version })
  if (data['编号'] !== undefined && data['编号'] !== null) {
    const value = text(data['编号'])
    if (value) items.push({ label: '编号', value })
  }
  if (data['修订'] !== undefined && data['修订'] !== null) {
    const value = text(data['修订'])
    if (value) items.push({ label: '修订', value })
  }
  const witness = text(data['witness'])
  if (witness) items.push({ label: '记录', value: witness })
  return items
}

/** 输出不丢字段的格式化 JSON 源文。 */
export function prettyJson(data: unknown): string {
  try {
    return JSON.stringify(data, null, 2) ?? ''
  } catch {
    return ''
  }
}

function sceneNames(scenes: JsonRecord[]) {
  return scenes.map(scene => text(scene['场段']) || text(scene['段落名称'])).filter(Boolean).join('、')
}

function firstLeafText(value: unknown, limit: number): string {
  const found: string[] = []
  const walk = (item: unknown) => {
    if (found.join('；').length > limit) return
    if (typeof item === 'string') {
      const value = item.trim()
      if (value) found.push(value)
      return
    }
    if (Array.isArray(item)) {
      item.forEach(walk)
      return
    }
    if (isRecord(item)) Object.values(item).forEach(walk)
  }
  walk(value)
  return found.join('；')
}

/** 文档卡片用的一句话摘要；结构化正文不再直接截断原始 JSON。 */
export function docSummary(content: unknown, limit = 140): string {
  const parsed = parseDocContent(content)
  if (parsed.kind === 'json') {
    const data = parsed.data
    if (isRecord(data)) {
      const shape = docShape(data)
      if (shape === 'director_analysis') {
        const scenes = records(data['二_逐段分析'])
        return clip(`导演分析稿 · ${scenes.length} 个场段：${sceneNames(scenes)}`, limit)
      }
      if (shape === 'director_design') {
        const scenes = records(data['一_逐段连续拍法'])
        const units = scenes.reduce((total, scene) => total + records(scene['设计单元']).length, 0)
        return clip(`导演设计 · ${scenes.length} 个场段 · ${units} 个设计单元：${sceneNames(scenes)}`, limit)
      }
      if (shape === 'storyboard') {
        const scenes = records(data['场'])
        const groups = scenes.reduce((total, scene) => total + records(scene['组']).length, 0)
        const shots = scenes.reduce((total, scene) => total
          + records(scene['组']).reduce((sum, group) => sum + records(group['镜']).length, 0), 0)
        const places = scenes.map(scene => [text(scene['场号']), text(scene['地点与时间'])].filter(Boolean).join(' '))
        return clip(`分镜稿 · ${scenes.length} 场 · ${groups} 组 · ${shots} 镜：${places.join('、')}`, limit)
      }
    }
    const leaf = firstLeafText(parsed.data, limit)
    return clip(`结构化文档：${leaf || '暂无正文'}`, limit)
  }
  const plain = String(content ?? '')
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/[#>*_`|<>\-]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
  return clip(plain || '还没有正文', limit)
}

function pickedFields(obj: JsonRecord, keys: string[]): DocField[] {
  return keys.filter(key => has(obj, key))
    .map(key => ({ key, label: displayLabel(key), value: obj[key] }))
}

function remainingFields(obj: JsonRecord, used: string[], skipMeta = true): DocField[] {
  const occupied = new Set([...used, ...(skipMeta ? [...META_KEYS] : [])])
  return Object.keys(obj).filter(key => !occupied.has(key))
    .map(key => ({ key, label: displayLabel(key), value: obj[key] }))
}

function allFields(obj: JsonRecord, order: string[] = [], skipMeta = true): DocField[] {
  return [...pickedFields(obj, order), ...remainingFields(obj, order, skipMeta)]
}

function groupFields(obj: JsonRecord, definitions: Array<[string, string[]]>, used: string[] = []): DocGroup[] {
  const groups: DocGroup[] = []
  for (const [title, keys] of definitions) {
    const fields = pickedFields(obj, keys)
    used.push(...keys)
    if (fields.length) groups.push({ title, fields })
  }
  const rest = remainingFields(obj, used)
  if (rest.length) groups.push({ title: '其他字段', fields: rest })
  return groups
}

function node(id: string, title: string, extra: Partial<DocNode> = {}): DocNode {
  return { id, title: title || '未命名', groups: [], children: [], level: 1, ...extra }
}

function itemTitle(item: JsonRecord, index: number) {
  for (const key of TITLE_KEYS) {
    const value = text(item[key])
    if (value) return value
  }
  return `第 ${index + 1} 条`
}

function collectionNode(id: string, title: string, items: JsonRecord[], subtitle?: string): DocNode {
  return node(id, title, {
    subtitle: subtitle ?? `${items.length} 条`,
    children: items.map((item, index) => node(`${id}.${index}`, itemTitle(item, index), {
      groups: [{ fields: allFields(item, [], false) }],
    })),
  })
}

function entryNodes(key: string, value: unknown, id: string): DocNode[] {
  const title = displayLabel(key)
  if (Array.isArray(value)) {
    const items = records(value)
    if (value.length && items.length === value.length) return [collectionNode(id, title, items)]
    return [node(id, title, { groups: [{ fields: [{ key, label: title, value }] }] })]
  }
  if (isRecord(value)) return [node(id, title, { groups: [{ fields: allFields(value) }] })]
  return [node(id, title, { groups: [{ fields: [{ key, label: title, value }] }] })]
}

function extraNodes(data: JsonRecord, usedKeys: string[]): DocNode[] {
  return Object.keys(data)
    .filter(key => !usedKeys.includes(key) && !META_KEYS.has(key))
    .flatMap(key => entryNodes(key, data[key], `extra.${key}`))
}

function analysisNodes(data: unknown): DocNode[] {
  if (!isRecord(data)) return genericNodes(data)
  const nodes: DocNode[] = []
  const tasks = data['一_任务与采用依据']
  if (isRecord(tasks)) {
    nodes.push(node('analysis.tasks', displayLabel('一_任务与采用依据'), {
      groups: [{ fields: allFields(tasks, TASK_ORDER) }],
    }))
  }
  const scenes = records(data['二_逐段分析'])
  if (scenes.length) {
    nodes.push(node('analysis.scenes', displayLabel('二_逐段分析'), {
      subtitle: `${scenes.length} 段`,
      children: scenes.map((scene, index) => node(`analysis.scenes.${index}`,
        text(scene['段落名称']) || text(scene['场段']) || `第 ${index + 1} 段`, {
          subtitle: text(scene['场段']),
          groups: [{ fields: allFields(scene, ANALYSIS_ORDER) }],
        })),
    }))
  }
  nodes.push(...extraNodes(data, ['一_任务与采用依据', '二_逐段分析']))
  return nodes.length ? nodes : genericNodes(data)
}

function designNodes(data: unknown): DocNode[] {
  if (!isRecord(data)) return genericNodes(data)
  const nodes: DocNode[] = []
  const head = data['首部']
  if (isRecord(head)) {
    nodes.push(node('design.head', '首部', { groups: [{ fields: allFields(head, DESIGN_HEAD_ORDER) }] }))
  }
  const scenes = records(data['一_逐段连续拍法'])
  if (scenes.length) {
    nodes.push(node('design.scenes', displayLabel('一_逐段连续拍法'), {
      subtitle: `${scenes.length} 个场段`,
      children: scenes.map((scene, index) => {
        const units = records(scene['设计单元'])
        return node(`design.scenes.${index}`,
          text(scene['段落名称']) || text(scene['场段']) || `第 ${index + 1} 场段`, {
            subtitle: text(scene['场段']),
            badge: units.length ? `${units.length} 个设计单元` : undefined,
            groups: [{
              title: '场级设置',
              fields: pickedFields(scene, SCENE_ORDER),
            }, ...remainingFields(scene, [...SCENE_ORDER, '设计单元']).length
              ? [{ title: '其他字段', fields: remainingFields(scene, [...SCENE_ORDER, '设计单元']) }]
              : []],
            children: units.map((unit, unitIndex) => node(`design.scenes.${index}.units.${unitIndex}`,
              text(unit['单元编号']) || `单元 ${String(unitIndex + 1).padStart(2, '0')}`, {
                groups: groupFields(unit, UNIT_GROUPS),
              })),
          })
      }),
    }))
  }
  const handover = data['二_制作交接与未决事项']
  if (isRecord(handover)) {
    nodes.push(node('design.handover', displayLabel('二_制作交接与未决事项'), {
      groups: [{ fields: allFields(handover) }],
    }))
  }
  nodes.push(...extraNodes(data, ['首部', '一_逐段连续拍法', '二_制作交接与未决事项']))
  return nodes.length ? nodes : genericNodes(data)
}

function storyboardTable(rows: JsonRecord[]): DocTable {
  const keys: string[] = []
  for (const row of rows) for (const key of Object.keys(row)) if (!keys.includes(key)) keys.push(key)
  return { columns: keys.map(key => ({ key, label: displayLabel(key) })), rows }
}

function storyboardNodes(data: unknown): DocNode[] {
  if (!isRecord(data)) return genericNodes(data)
  const nodes: DocNode[] = []
  const head = data['首部']
  if (isRecord(head)) {
    nodes.push(node('storyboard.head', '首部', { groups: [{ fields: allFields(head, STORYBOARD_HEAD_ORDER) }] }))
  }
  const scenes = records(data['场'])
  if (scenes.length) {
    nodes.push(node('storyboard.scenes', '场', {
      subtitle: `${scenes.length} 场`,
      children: scenes.map((scene, sceneIndex) => {
        const groups = records(scene['组'])
        const shots = groups.reduce((total, group) => total + records(group['镜']).length, 0)
        return node(`storyboard.scenes.${sceneIndex}`, text(scene['场号']) || `场 ${sceneIndex + 1}`, {
          subtitle: text(scene['地点与时间']),
          badge: `${groups.length} 组 · ${shots} 镜`,
          groups: [{
            title: '场级设置',
            fields: pickedFields(scene, ['共用资料', '场级状态']),
          }, ...remainingFields(scene, ['共用资料', '场级状态', '组']).length
            ? [{ title: '其他字段', fields: remainingFields(scene, ['共用资料', '场级状态', '组']) }]
            : []],
          children: groups.map((group, groupIndex) => node(
            `storyboard.scenes.${sceneIndex}.groups.${groupIndex}`,
            text(group['组号']) || `组 ${groupIndex + 1}`, {
              subtitle: text(group['包含镜']),
              badge: text(group['采用总时长']) || undefined,
              groups: [{
                title: '组级',
                fields: pickedFields(group, ['分组原因与必要条件', '组级补充']),
              }, ...remainingFields(group, ['分组原因与必要条件', '组级补充', '镜']).length
                ? [{ title: '其他字段', fields: remainingFields(group, ['分组原因与必要条件', '组级补充', '镜']) }]
                : []],
              children: records(group['镜']).map((shot, shotIndex) => node(
                `storyboard.scenes.${sceneIndex}.groups.${groupIndex}.shots.${shotIndex}`,
                text(shot['镜号']) || `镜 ${shotIndex + 1}`, {
                  subtitle: text(shot['导演场段或单元原编号']),
                  badge: text(shot['采用秒数']) || undefined,
                  groups: [{
                    title: '镜头内容',
                    fields: allFields(shot, SHOT_ORDER),
                  }],
                })),
            })),
        })
      }),
    }))
  }
  const handover = data['二_制作交接']
  if (Array.isArray(handover)) {
    const rows = records(handover)
    nodes.push(rows.length
      ? node('storyboard.handover', displayLabel('二_制作交接'), { subtitle: `${rows.length} 项`, table: storyboardTable(rows) })
      : node('storyboard.handover', displayLabel('二_制作交接'), { groups: [{ fields: [{ key: '二_制作交接', label: '制作交接', value: handover }] }] }))
  }
  nodes.push(...extraNodes(data, ['首部', '场', '二_制作交接']))
  return nodes.length ? nodes : genericNodes(data)
}

function genericNodes(data: unknown): DocNode[] {
  if (Array.isArray(data)) return [collectionNode('generic', '内容', records(data), `${data.length} 条`)]
  if (!isRecord(data)) return [node('generic', '内容', {
    groups: [{ fields: [{ key: 'value', label: '内容', value: data }] }],
  })]
  const nodes = Object.keys(data)
    .filter(key => !META_KEYS.has(key))
    .flatMap(key => entryNodes(key, data[key], `generic.${key}`))
  return nodes.length ? nodes : [node('generic', '内容', {
    groups: [{ fields: [{ key: 'value', label: '内容', value: data }] }],
  })]
}

function withLevels(nodes: DocNode[], level = 1): DocNode[] {
  for (const item of nodes) {
    item.level = level
    withLevels(item.children, level + 1)
  }
  return nodes
}

/** 构建阅读模型。未识别字段会追加在已知字段之后，保证新增字段仍可见。 */
export function buildDocModel(data: unknown, shape?: DocShape): DocNode[] {
  const kind = shape ?? docShape(data)
  let nodes: DocNode[]
  if (kind === 'director_analysis') nodes = analysisNodes(data)
  else if (kind === 'director_design') nodes = designNodes(data)
  else if (kind === 'storyboard') nodes = storyboardNodes(data)
  else nodes = genericNodes(data)
  return withLevels(nodes)
}

/** 顶部快速定位使用的章节清单。 */
export function outlineNodes(nodes: DocNode[], maxLevel = 2): DocNode[] {
  const result: DocNode[] = []
  const walk = (items: DocNode[]) => {
    for (const item of items) {
      result.push(item)
      if (item.level < maxLevel) walk(item.children)
    }
  }
  walk(nodes)
  return result
}
