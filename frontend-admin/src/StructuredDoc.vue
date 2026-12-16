<script setup lang="ts">
import { computed, reactive, ref } from 'vue'
import { buildDocModel, docMeta, docShape, outlineNodes } from './structuredDoc'
import StructuredNode from './StructuredNode.vue'

const props = defineProps<{ data: unknown; docType?: string }>()
const shape = computed(() => docShape(props.data, props.docType || ''))
const meta = computed(() => docMeta(props.data))
const nodes = computed(() => buildDocModel(props.data, shape.value))
const outline = computed(() => outlineNodes(nodes.value, 2))
const shapeLabel = computed(() => ({
  director_analysis: '导演分析稿', director_design: '导演设计', storyboard: '分镜稿', generic: '结构化文档',
} as Record<string, string>)[shape.value] || '结构化文档')

const allOpen = ref(true)
const overrides = reactive<Record<string, boolean>>({})
const root = ref<HTMLElement | null>(null)

function isOpen(id: string) {
  const override = overrides[id]
  return override === undefined ? allOpen.value : override
}
function toggle(id: string) {
  overrides[id] = !isOpen(id)
}
function expandAll() {
  allOpen.value = true
  for (const key of Object.keys(overrides)) delete overrides[key]
}
function collapseAll() {
  allOpen.value = false
  for (const key of Object.keys(overrides)) delete overrides[key]
}
function locate(id: string) {
  const targets = root.value?.querySelectorAll<HTMLElement>('[data-sd]')
  if (!targets) return
  for (const target of Array.from(targets)) {
    if (target.dataset.sd === id) {
      target.scrollIntoView({ block: 'start', behavior: 'smooth' })
      return
    }
  }
}
function outlineLabel(node: { title: string; subtitle?: string }) {
  return node.subtitle ? `${node.title} ${node.subtitle}` : node.title
}
</script>

<template>
  <div ref="root" class="sd">
    <div class="sd-meta">
      <span class="sd-kind">{{ shapeLabel }}</span>
      <span v-for="item in meta" :key="item.label" class="sd-meta-item">
        <small>{{ item.label }}</small>{{ item.value }}
      </span>
    </div>
    <div class="sd-toolbar">
      <div class="sd-outline" aria-label="文档章节">
        <button v-for="item in outline" :key="item.id" type="button" class="sd-chip"
                :title="outlineLabel(item)" @click="locate(item.id)">{{ outlineLabel(item) }}</button>
      </div>
      <div class="sd-actions">
        <button type="button" class="sd-action" @click="expandAll">全部展开</button>
        <button type="button" class="sd-action" @click="collapseAll">全部收起</button>
      </div>
    </div>
    <div class="sd-body">
      <StructuredNode v-for="item in nodes" :key="item.id" :node="item" :is-open="isOpen" @toggle="toggle" />
      <p v-if="!nodes.length" class="sd-null">没有可展示的结构化内容。</p>
    </div>
  </div>
</template>

<style scoped>
.sd{display:flex;flex-direction:column;gap:8px;color:#304b4f;font-size:13px;line-height:1.7;min-height:0}
.sd-meta{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px}
.sd-kind{background:#197a70;color:#fff;border-radius:999px;padding:1px 10px;font-size:12px;line-height:20px}
.sd-meta-item{font-size:12px;color:#4c666a;background:#f2f7f6;border:1px solid #e2ecea;border-radius:6px;padding:1px 8px;word-break:break-all}
.sd-meta-item small{color:#7d9295;margin-right:5px}
.sd-toolbar{position:sticky;top:0;z-index:3;background:#fff;display:flex;align-items:flex-start;justify-content:space-between;gap:8px;padding:6px 0;border-bottom:1px solid #e6edec}
.sd-outline{display:flex;flex-wrap:wrap;gap:4px;max-height:62px;overflow:auto;min-width:0}
.sd-chip{border:1px solid #dbe8e5;background:#f7fbf9;color:#3b6064;border-radius:999px;padding:1px 9px;font-size:12px;line-height:19px;cursor:pointer;max-width:220px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sd-chip:hover{border-color:#8fc3b7;color:#197a70}
.sd-actions{display:flex;gap:6px;flex-shrink:0}
.sd-action{border:1px solid #dbe8e5;background:#fff;color:#4c666a;border-radius:6px;padding:2px 8px;font-size:12px;cursor:pointer}
.sd-action:hover{border-color:#8fc3b7;color:#197a70}
.sd-body{display:flex;flex-direction:column;gap:8px}
.sd :deep(.sd-node){border:1px solid #e4eceb;border-radius:10px;background:#fff;overflow:hidden}
.sd :deep(.sd-node .sd-node){margin:8px 0 0 12px;border-left:3px solid #d6e8e3}
.sd :deep(.sd-node .sd-node .sd-node){border-left-color:#b9d8ce}
.sd :deep(.sd-node .sd-node .sd-node .sd-node){border-left-color:#8fc3b7}
.sd :deep(.sd-node-head){width:100%;display:flex;align-items:center;gap:8px;padding:8px 12px;background:#f7faf9;border:0;text-align:left;cursor:pointer;color:inherit;font:inherit}
.sd :deep(.sd-node-head:hover){background:#eef7f4}
.sd :deep(.sd-chev){font-size:10px;color:#7d9295;transition:transform .15s;flex-shrink:0}
.sd :deep(.sd-chev.open){transform:rotate(90deg)}
.sd :deep(.sd-node-title){font-weight:600;color:#1f3f42;font-size:13px}
.sd :deep(.sd-node-sub){color:#6f8589;font-size:12px;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.sd :deep(.sd-badge){margin-left:auto;flex-shrink:0;background:#eef7f4;color:#197a70;border-radius:999px;padding:0 8px;font-size:11px;line-height:19px}
.sd :deep(.sd-node-body){padding:4px 12px 12px}
.sd :deep(.sd-group){margin-top:10px}
.sd :deep(.sd-group-title){font-size:12px;font-weight:600;color:#197a70;border-left:3px solid #b9d8ce;padding-left:7px;margin:0 0 6px}
.sd :deep(.sd-field){display:grid;grid-template-columns:132px minmax(0,1fr);gap:10px;padding:5px 0;border-bottom:1px dashed #edf3f2}
.sd :deep(.sd-field:last-child){border-bottom:0}
.sd :deep(.sd-label){color:#6f8589;font-size:12px;line-height:1.7}
.sd :deep(.sd-value){min-width:0}
.sd :deep(.sd-text){white-space:pre-wrap;word-break:break-word;display:block}
.sd :deep(.sd-scalar){font-family:Consolas,monospace;background:#f2f6f5;border-radius:4px;padding:0 5px}
.sd :deep(.sd-null){color:#9fb1b3;font-style:italic}
.sd :deep(.sd-list){margin:0;padding-left:20px}
.sd :deep(.sd-list li){margin:2px 0}
.sd :deep(.sd-array){display:flex;flex-direction:column;gap:8px}
.sd :deep(.sd-array-item){border:1px solid #edf3f2;border-radius:7px;padding:6px 10px;background:#fbfdfc}
.sd :deep(.sd-array-title){font-size:12px;color:#197a70;font-weight:600;margin-bottom:2px}
.sd :deep(.sd-object){display:block}
.sd :deep(.sd-detail){margin:4px 0;border:1px solid #edf3f2;border-radius:7px;padding:4px 8px;background:#fbfdfc}
.sd :deep(.sd-detail>summary){cursor:pointer;color:#197a70;font-size:12px;font-weight:600}
.sd :deep(.sd-detail-body){padding-top:4px}
.sd :deep(.sd-table-wrap){margin-top:8px;overflow:auto}
.sd :deep(.sd-table){border-collapse:collapse;width:100%;font-size:12px}
.sd :deep(.sd-table th),.sd :deep(.sd-table td){border:1px solid #e4eceb;padding:6px 8px;text-align:left;vertical-align:top}
.sd :deep(.sd-table th){background:#f7faf9;font-weight:600;white-space:nowrap}
.sd :deep(.sd-table td .sd-text){min-width:140px}
@media(max-width:760px){
  .sd :deep(.sd-field){grid-template-columns:1fr;gap:2px}
  .sd-toolbar{flex-direction:column}
}
</style>
