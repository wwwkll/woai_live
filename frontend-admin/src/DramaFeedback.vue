<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import type { Api, Row } from './api'

const props = defineProps<{ api: Api }>()

const issues = ref<Row[]>([])
const projects = ref<Row[]>([])
const busy = ref(false)
const error = ref('')
const notice = ref('')

const statusFilter = ref('')
const categoryFilter = ref('')
const severityFilter = ref('')
const projectFilter = ref('')
const keyword = ref('')

const page = ref(1)
const pageSize = ref(20)
const PAGE_SIZES = [20, 50, 100]

const detailOpen = ref(false)
const selected = ref<Row | null>(null)
const editOpen = ref(false)
const editForm = ref<Row>({})

const STATUS_LABEL: Record<string, string> = {
  open: '待处理', investigating: '排查中', fixed: '已修改', verified: '已验证', ignored: '不处理',
}
const STATUSES = ['open', 'investigating', 'fixed', 'verified', 'ignored']
const CATEGORIES = ['物理空间', '对白与台词', '时长与语速', '剧情连续', '画面与素材', '流程与工具', '其他']
const SEVERITIES = ['P0', 'P1', 'P2', 'P3']
const SNAPSHOT_LABEL: Record<string, string> = {
  document: '文档', rule: '规则', skill: '技能', prompt: '提示词',
  project: '项目', episode: '集',
}

const hasFilter = computed(() => Boolean(
  statusFilter.value || categoryFilter.value || severityFilter.value
  || projectFilter.value || keyword.value.trim()))

const filtered = computed(() => {
  const word = keyword.value.trim().toLowerCase()
  return issues.value.filter((item) => {
    if (statusFilter.value && item.status !== statusFilter.value) return false
    if (categoryFilter.value && item.category !== categoryFilter.value) return false
    if (severityFilter.value && item.severity !== severityFilter.value) return false
    if (projectFilter.value && item.project_id !== projectFilter.value) return false
    if (word) {
      const text = (item.code + ' ' + (item.title || '') + ' ' + (item.user_report || '')).toLowerCase()
      if (!text.includes(word)) return false
    }
    return true
  })
})

const pageCount = computed(() => Math.max(1, Math.ceil(filtered.value.length / pageSize.value)))
const paged = computed(() => {
  const start = (page.value - 1) * pageSize.value
  return filtered.value.slice(start, start + pageSize.value)
})
const rangeText = computed(() => {
  if (!filtered.value.length) return '共 0 条'
  const start = (page.value - 1) * pageSize.value + 1
  const end = Math.min(page.value * pageSize.value, filtered.value.length)
  return '第 ' + start + '—' + end + ' 条，共 ' + filtered.value.length + ' 条'
})

function resetPage() {
  page.value = 1
}

function clearFilters() {
  statusFilter.value = ''
  categoryFilter.value = ''
  severityFilter.value = ''
  projectFilter.value = ''
  keyword.value = ''
  resetPage()
}

function projectName(id: string) {
  const project = projects.value.find(item => item.id === id)
  return project ? project.name : ''
}

async function load() {
  busy.value = true
  error.value = ''
  try {
    const data = await props.api('/drama/feedback-issues')
    issues.value = data.data || []
    const total = Math.max(1, Math.ceil(filtered.value.length / pageSize.value))
    if (page.value > total) page.value = total
  } catch (exc: any) {
    error.value = exc?.message || '读取问题列表失败'
  } finally {
    busy.value = false
  }
}

async function refresh() {
  notice.value = ''
  await loadProjects()
  await load()
}

async function loadProjects() {
  try {
    const data = await props.api('/drama/projects')
    projects.value = data.data || data.projects || []
  } catch { projects.value = [] }
}

async function openDetail(row: Row) {
  busy.value = true
  error.value = ''
  try {
    const data = await props.api('/drama/feedback-issues/' + row.id)
    selected.value = data.data || null
    detailOpen.value = true
  } catch (exc: any) {
    error.value = exc?.message || '读取问题详情失败'
  } finally {
    busy.value = false
  }
}

function startEdit() {
  if (!selected.value) return
  editForm.value = {
    status: selected.value.status,
    severity: selected.value.severity,
    category: selected.value.category,
    progress: selected.value.progress || '',
    resolution: selected.value.resolution || '',
    solution: selected.value.solution || '',
    unresolved: (selected.value.unresolved || []).join('\n'),
    resolved: (selected.value.resolved || []).join('\n'),
  }
  editOpen.value = true
}

async function save() {
  if (!selected.value) return
  busy.value = true
  error.value = ''
  notice.value = ''
  try {
    const form = editForm.value
    const payload = {
      status: form.status,
      severity: form.severity,
      category: form.category,
      progress: form.progress,
      resolution: form.resolution,
      solution: form.solution,
      unresolved: String(form.unresolved || '').split('\n').map(item => item.trim()).filter(Boolean),
      resolved: String(form.resolved || '').split('\n').map(item => item.trim()).filter(Boolean),
    }
    const data = await props.api('/drama/feedback-issues/' + selected.value.id, 'PUT', payload)
    selected.value = data.data
    editOpen.value = false
    notice.value = '已保存 ' + selected.value?.code
    // 刷新列表但不改变当前页码与筛选，避免在第二页编辑后跳回第一页。
    await load()
  } catch (exc: any) {
    error.value = exc?.message || '保存失败'
  } finally {
    busy.value = false
  }
}

function findings(row: Row) {
  return (row?.agent_findings || []).filter((item: any) => item)
}

function snapshots(row: Row) {
  return (row?.snapshots || []).filter((item: any) => item)
}

function versionText(item: Row) {
  if (item.version == null && item.revision == null) return item.note || '取不到版本'
  return 'v' + (item.version ?? '-') + ' / 修订 ' + (item.revision ?? '-')
}

function formatTime(value: string) {
  if (!value) return ''
  const text = String(value)
  const match = text.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/)
  if (!match) return text
  const [, year, month, day, hour, minute] = match
  return year + '-' + month + '-' + day + ' ' + hour + ':' + minute
}

onMounted(async () => {
  await loadProjects()
  await load()
})
</script>

<template>
  <section class="drama-panel pad feedback-page">
    <div class="drama-heading">
      <div>
        <h1>问题反馈</h1>
        <p class="muted">记录我们遇到的每个问题、用户原话、核查结论和当时的版本；与审核问题库分开统计。</p>
      </div>
    </div>

    <div v-if="error" class="readbox danger" style="margin-bottom:10px">{{ error }}</div>
    <div v-if="notice" class="readbox" style="margin-bottom:10px">{{ notice }}</div>

    <div class="toolbar feedback-toolbar">
      <select v-model="statusFilter" @change="resetPage">
        <option value="">全部状态</option>
        <option v-for="item in STATUSES" :key="item" :value="item">{{ STATUS_LABEL[item] }}</option>
      </select>
      <select v-model="categoryFilter" @change="resetPage">
        <option value="">全部分类</option>
        <option v-for="item in CATEGORIES" :key="item" :value="item">{{ item }}</option>
      </select>
      <select v-model="severityFilter" @change="resetPage">
        <option value="">全部严重度</option>
        <option v-for="item in SEVERITIES" :key="item" :value="item">{{ item }}</option>
      </select>
      <select v-model="projectFilter" @change="resetPage">
        <option value="">全部项目</option>
        <option v-for="item in projects" :key="item.id" :value="item.id">{{ item.name }}</option>
      </select>
      <input v-model="keyword" placeholder="搜编号、标题或用户原话" @input="resetPage" />
      <button v-if="hasFilter" class="quiet" @click="clearFilters">清空筛选</button>
      <button :disabled="busy" @click="refresh">刷新</button>
    </div>

    <div class="table-wrap">
      <table class="feedback-table">
        <thead>
          <tr>
            <th style="width:100px">编号</th>
            <th style="width:88px">严重度</th>
            <th style="width:92px">状态</th>
            <th>标题</th>
            <th style="width:110px">分类</th>
            <th style="width:150px">项目</th>
            <th style="width:140px">记录时间</th>
            <th style="width:84px">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="item in paged" :key="item.id" class="feedback-row" @click="openDetail(item)">
            <td class="mono">{{ item.code }}</td>
            <td><span class="feedback-sev" :class="'sev-' + item.severity">{{ item.severity }}</span></td>
            <td><span class="feedback-status" :class="'st-' + item.status">{{ STATUS_LABEL[item.status] || item.status }}</span></td>
            <td class="feedback-title-cell">{{ item.title }}</td>
            <td>{{ item.category }}</td>
            <td class="muted">{{ projectName(item.project_id) || '项目已删除' }}</td>
            <td class="muted">{{ formatTime(item.created_at) }}</td>
            <td><button class="quiet" @click.stop="openDetail(item)">查看</button></td>
          </tr>
        </tbody>
      </table>
      <p v-if="!paged.length && !busy" class="empty">{{ issues.length ? '没有符合筛选条件的问题。' : '还没有任何反馈记录。' }}</p>
    </div>

    <footer class="feedback-pager">
      <span class="muted">{{ rangeText }}</span>
      <select v-model.number="pageSize" @change="resetPage">
        <option v-for="size in PAGE_SIZES" :key="size" :value="size">{{ size }} 条/页</option>
      </select>
      <button :disabled="page <= 1 || busy" @click="page--">上一页</button>
      <span class="muted">{{ page }} / {{ pageCount }}</span>
      <button :disabled="page >= pageCount || busy" @click="page++">下一页</button>
    </footer>

        <div v-if="detailOpen && selected" class="drama-modal" @click.self="detailOpen = false">
      <div class="drama-dialog feedback-dialog">
        <header class="feedback-dialog-head">
          <div>
            <p class="feedback-code">{{ selected.code }}</p>
            <h2>{{ selected.title }}</h2>
            <p class="muted">
              {{ formatTime(selected.created_at) }} 记录<span v-if="selected.updated_at !== selected.created_at"> · {{ formatTime(selected.updated_at) }} 更新</span>
              <span v-if="selected.stage"> · 阶段：{{ selected.stage }}</span>
              <span v-if="selected.project_id"> · {{ projectName(selected.project_id) || '项目已删除' }}</span>
            </p>
          </div>
          <div class="feedback-dialog-actions">
            <button class="primary" @click="startEdit">更新状态与处理</button>
            <button @click="detailOpen = false">关闭</button>
          </div>
        </header>

        <div class="feedback-block">
          <h3>用户原话</h3>
          <p class="feedback-text">{{ selected.user_report }}</p>
        </div>

        <div class="feedback-block">
          <h3>处理状态</h3>
          <div class="feedback-badges">
            <span class="feedback-status" :class="'st-' + selected.status">{{ STATUS_LABEL[selected.status] || selected.status }}</span>
            <span class="feedback-sev" :class="'sev-' + selected.severity">{{ selected.severity }}</span>
            <span class="drama-tag">{{ selected.category }}</span>
          </div>
          <p class="feedback-text"><span class="muted">解决进度：</span>{{ selected.progress || '未记录' }}</p>
          <p v-if="selected.resolution" class="feedback-text"><span class="muted">处理结论：</span>{{ selected.resolution }}</p>
          <p v-if="selected.solution" class="feedback-text"><span class="muted">解决方案：</span>{{ selected.solution }}</p>
        </div>

        <div v-if="findings(selected).length" class="feedback-block">
          <h3>核查结论</h3>
          <div v-for="(item, index) in findings(selected)" :key="index" class="feedback-finding">
            <p>{{ item.finding }}</p>
            <p v-if="item.evidence" class="muted">证据：{{ item.evidence }}</p>
          </div>
        </div>

        <div class="feedback-block" v-if="(selected.unresolved || []).length || (selected.resolved || []).length">
          <h3>未解决与已解决</h3>
          <ul v-if="(selected.unresolved || []).length" class="feedback-list-inline">
            <li v-for="(item, index) in selected.unresolved" :key="'u'+index"><span class="flag-open">未解决</span>{{ item }}</li>
          </ul>
          <ul v-if="(selected.resolved || []).length" class="feedback-list-inline">
            <li v-for="(item, index) in selected.resolved" :key="'r'+index"><span class="flag-done">已解决</span>{{ item }}</li>
          </ul>
        </div>

        <div v-if="snapshots(selected).length" class="feedback-block">
          <h3>当时的版本</h3>
          <table class="feedback-table snapshot-table">
            <thead><tr><th style="width:96px">类型</th><th>标题</th><th style="width:150px">版本</th></tr></thead>
            <tbody>
              <tr v-for="(item, index) in snapshots(selected)" :key="index">
                <td>{{ SNAPSHOT_LABEL[item.type] || item.type }}</td>
                <td>{{ item.title || item.id }}</td>
                <td>{{ versionText(item) }}</td>
              </tr>
            </tbody>
          </table>
        </div>

        <div v-if="(selected.next_actions || []).length" class="feedback-block">
          <h3>下一步</h3>
          <ul class="feedback-list-inline">
            <li v-for="(item, index) in selected.next_actions" :key="index">{{ item }}</li>
          </ul>
        </div>
      </div>
    </div>

    <div v-if="editOpen" class="drama-modal">
      <div class="drama-dialog">
        <h2>更新问题 {{ selected?.code }}</h2>
        <div class="drama-form">
          <label><span class="field-head">状态</span>
            <select v-model="editForm.status">
              <option v-for="item in STATUSES" :key="item" :value="item">{{ STATUS_LABEL[item] }}</option>
            </select>
          </label>
          <label><span class="field-head">严重度</span>
            <select v-model="editForm.severity">
              <option v-for="item in SEVERITIES" :key="item" :value="item">{{ item }}</option>
            </select>
          </label>
          <label><span class="field-head">分类</span>
            <select v-model="editForm.category">
              <option v-for="item in CATEGORIES" :key="item" :value="item">{{ item }}</option>
            </select>
          </label>
          <label class="wide"><span class="field-head">解决进度</span>
            <input v-model="editForm.progress" placeholder="例如：已定位原因，等下一版复测" />
          </label>
          <label class="wide"><span class="field-head">未解决项（一行一条）</span>
            <textarea v-model="editForm.unresolved" rows="4"></textarea>
          </label>
          <label class="wide"><span class="field-head">已解决项（一行一条）</span>
            <textarea v-model="editForm.resolved" rows="4"></textarea>
          </label>
          <label class="wide"><span class="field-head">处理结论</span>
            <textarea v-model="editForm.resolution" rows="3"></textarea>
          </label>
          <label class="wide"><span class="field-head">解决方案</span>
            <textarea v-model="editForm.solution" rows="3"></textarea>
          </label>
        </div>
        <div class="drama-actions" style="margin-top:12px">
          <button class="primary" :disabled="busy" @click="save">保存</button>
          <button @click="editOpen=false">取消</button>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.feedback-toolbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:14px}
.feedback-toolbar input{flex:1;min-width:200px}
.feedback-table{table-layout:auto}
.feedback-table th{white-space:nowrap}
.feedback-row{cursor:pointer}
.feedback-row:hover td{background:#f7fbfa}
.mono{font-variant-numeric:tabular-nums;color:#5c7174;white-space:nowrap}
.feedback-title-cell{color:#22383a;font-weight:600;line-height:1.5}
.feedback-title-cell:hover{color:#197a70}
.feedback-status{display:inline-block;font-size:12px;padding:1px 8px;border-radius:10px;background:#eef2f2;color:#51686b;white-space:nowrap}
.st-open{background:#fff2e2;color:#a8621a}.st-investigating{background:#e8f1ff;color:#2b5fa8}
.st-fixed{background:#e9f5f1;color:#1f6a5b}.st-verified{background:#e4f6e6;color:#237042}.st-ignored{background:#f0f0f2;color:#6b7278}
.feedback-sev{display:inline-block;font-size:12px;font-weight:600;padding:1px 7px;border-radius:4px;background:#f2f4f5;color:#5c7174}
.sev-P0{background:#fdeaea;color:#b3362f}.sev-P1{background:#fff0e6;color:#b4631f}
.sev-P2{background:#eef4fb;color:#3a628f}.sev-P3{background:#f2f4f5;color:#6b7278}
.feedback-pager{display:flex;gap:12px;align-items:center;justify-content:flex-end;flex-wrap:wrap;margin-top:12px}
.feedback-dialog{width:min(860px,96vw);max-height:88vh;overflow:auto;padding:18px 20px}
.feedback-dialog-head{display:flex;justify-content:space-between;gap:16px;align-items:flex-start;position:sticky;top:-18px;background:#fff;margin:-18px -20px 0;padding:18px 20px 10px;border-bottom:1px solid #edf1f1;z-index:2}
.feedback-dialog-head h2{font-size:19px;margin:2px 0 4px;line-height:1.4}
.feedback-dialog-actions{display:flex;gap:8px;flex-shrink:0}
.feedback-code{font-size:11px;color:#839397;letter-spacing:.04em;margin:0}
.feedback-badges{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px}
.feedback-block{border-top:1px solid #edf1f1;padding:12px 0}
.feedback-block h3{font-size:13px;margin:0 0 8px;color:#1f5f56}
.feedback-text{font-size:13px;line-height:1.75;color:#33494b;white-space:pre-wrap;margin:0 0 6px}
.feedback-finding{border-left:3px solid #dbeae6;padding:2px 0 2px 10px;margin-bottom:10px;font-size:13px;line-height:1.65}
.feedback-finding p{margin:0 0 4px}
.feedback-list-inline{margin:0;padding-left:0;list-style:none;font-size:13px;line-height:1.8;color:#33494b}
.flag-open,.flag-done{display:inline-block;margin-right:8px;font-size:11px;padding:0 6px;border-radius:4px}
.flag-open{background:#fff2e2;color:#a8621a}.flag-done{background:#e9f5f1;color:#1f6a5b}
.snapshot-table td{font-size:12px}
.drama-modal{position:fixed;inset:0;background:#0d283650;display:flex;align-items:center;justify-content:center;padding:20px;z-index:50;overflow:auto}
.drama-dialog{background:#fff;border-radius:14px;width:min(720px,96vw);max-height:88vh;overflow:auto;padding:18px 20px;box-shadow:0 24px 80px #122e3b2e}
.drama-dialog h2{font-size:18px;margin:0 0 12px}
.drama-form{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px}
.drama-form label{display:grid;gap:6px;font-size:12px;color:#627b81}
.drama-form .wide{grid-column:1 / -1}
.drama-form input,.drama-form select,.drama-form textarea{border:1px solid #d5e0df;border-radius:7px;padding:7px 9px;font:inherit;background:#fbfcfc;width:100%}
.drama-form textarea{resize:vertical;line-height:1.7}
.field-head{font-size:12px;color:#627b81}
.drama-dialog .drama-actions{display:flex;justify-content:flex-end;gap:8px}
.drama-dialog button{border:1px solid #d5e0df;border-radius:7px;background:#fff;padding:7px 13px;cursor:pointer}
.drama-dialog button.primary{background:#197a70;color:#fff;border-color:#197a70}
.drama-dialog button.primary:hover{background:#12665e}
.drama-dialog.feedback-dialog{width:min(980px,96vw)}
@media (max-width:1080px){.drama-form{grid-template-columns:1fr}}
</style>