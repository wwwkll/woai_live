<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
type Row = Record<string, any>
const props = defineProps<{api: (path: string, method?: string, data?: any) => Promise<any>, avatars: Row[], avatarId: string}>()
const emit = defineEmits<{dirty: [value:boolean]}>()
const items = ref<Row[]>([]), auxiliary = ref<Row[]>([]), selected = ref('live')
const draft = ref(''), note = ref(''), history = ref<Row[]>([]), records = ref<Row[]>([])
const preview = ref<Row|null>(null), trace = ref<Row|null>(null), error = ref(''), notice = ref(''), busy = ref(false)
const text = ref('你好，今天有什么有趣的事情？'), owner = ref(props.avatarId)
watch([draft, text, owner], () => { preview.value = null })
watch(() => props.avatarId, value => { if (!owner.value) owner.value = value })
const current = computed(() => items.value.find(p => p.id === selected.value))
const dirty = computed(() => current.value && draft.value !== current.value.content)
watch(dirty, value => emit('dirty', !!value))
onUnmounted(() => emit('dirty', false))
const visibleRecords = computed(() => records.value.filter(p => p.module === selected.value))
const format = (value:any) => JSON.stringify(value, null, 2)
const date = (value:number) => value ? new Date(value * 1000).toLocaleString('zh-CN') : '内置版本'
const planningContext = computed(()=>{
  if(selected.value!=='planning'||!preview.value)return null
  try{return JSON.parse(preview.value.messages.find((m:Row)=>m.role==='user')?.content||'null')}catch{return null}
})
const liveContext = computed(()=>{
  if(selected.value!=='live'||!preview.value)return null
  try{return JSON.parse(preview.value.messages.find((m:Row)=>m.role==='user')?.content||'null')}catch{return null}
})
async function run(action:()=>Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''; notice.value = ''
  try { await action() } catch(e) { error.value = e instanceof Error ? e.message : String(e) }
  finally { busy.value = false }
}
async function load() {
  const data = await props.api('/prompts')
  items.value = data.items; auxiliary.value = data.auxiliary
  draft.value = current.value?.content || ''; note.value = ''
  preview.value = null; trace.value = null
  history.value = await props.api(`/prompts/${selected.value}/history`)
  records.value = await props.api('/prompts/traces')
  await makePreview()
}
async function select(id:string) {
  if (dirty.value && !window.confirm('当前草稿尚未保存，切换后会丢失。继续切换？')) return
  selected.value = id; await load()
}
async function save() {
  await props.api(`/prompts/${selected.value}`, 'PUT', {version: current.value!.version, content: draft.value, note: note.value})
  await load(); notice.value = '已保存新版本；后续接纳任务使用新版本，进行中的任务保持原内容。'
}
function useContent(content:string, description:string) {
  draft.value = content; preview.value = null
  notice.value = description + '已载入编辑区，点击“保存新版本”后生效。'
}
async function makePreview() {
  preview.value = await props.api(`/prompts/${selected.value}/preview`, 'POST',
    {avatar_id: owner.value || null, text: text.value, content: draft.value})
}
async function showTrace(id:string) { trace.value = await props.api('/prompts/traces/' + id) }
onMounted(() => run(load))
</script>

<template>
  <section class="prompt-manager">
    <div class="panel"><h2>核心提示词 · 2个模块</h2><p>这里控制模型如何回复、选动作和策划素材。两套提示词全局共用；数字人人设另行维护。保存只影响后续接纳的任务。</p>
      <div class="toolbar"><button v-for="item in items" :key="item.id" :disabled="busy" :class="{selected:selected===item.id}" @click="run(()=>select(item.id))">{{item.name}} · v{{item.version}}</button></div>
    </div>
    <p v-if="error" role="alert" class="error">{{error}}</p><p v-if="notice" role="status" class="notice">{{notice}}</p>
    <section v-if="current" class="panel form">
      <div class="toolbar"><h2>{{current.name}}</h2><span>{{current.version ? '已保存 v'+current.version : '内置默认'}} · {{date(current.updated)}}</span><strong v-if="dirty">有未保存修改</strong></div>
      <p>{{selected==='live' ? '回复或跳过、台词分段、情绪、视频组选择、无声插入和姿态衔接共用这一套规则。每次请求还会自动拼入当前数字人人设、场景服装/背景、姿态文字、素材目录和近期记忆，见下方拼接预览。' : '项目背景、批量增删改、单条修改、直播首尾帧技能和模板共用这一套规则。当前人物、场景和姿态资料每次自动拼入请求，见下方资料区。'}}</p>
      <p class="muted">修改文字不会改变程序强制校验的字段、数量上限、素材权限和合法姿态路径。</p>
      <label>系统提示词全文<textarea v-model="draft" rows="22" maxlength="40000" :disabled="busy" spellcheck="false"></textarea></label>
      <div class="toolbar"><small>{{draft.length}} / 40000字</small><span>标识：{{current.prompt_version}}</span></div>
      <label>本次修改说明（选填）<input v-model="note" maxlength="300" :disabled="busy" placeholder="例如：缩短回复、调整无声动作节奏"></label>
      <footer class="toolbar"><button :disabled="busy||!draft.trim()||!dirty" @click="run(save)">保存新版本</button><button :disabled="busy||!dirty" @click="useContent(current.content,'当前生效内容')">撤销草稿修改</button><button :disabled="busy" @click="useContent(current.default_content,'内置默认内容')">载入内置默认</button></footer>
      <details><summary>历史版本 · 最近50条</summary><p v-if="!history.length">尚无保存记录，正在使用内置默认内容。</p><article v-for="entry in history" :key="entry.id" class="revision"><div class="toolbar"><strong>v{{entry.revision}}</strong><span>{{date(entry.created)}}</span><span>{{entry.note||'未填写修改说明'}}</span><button :disabled="busy" @click="useContent(entry.content,'历史v'+entry.revision)">载入此版本</button></div><details><summary>查看全文</summary><pre>{{entry.content}}</pre></details></article></details>
    </section>
    <section v-if="selected==='planning'" class="panel form"><h2>模型每次默认收到的资料</h2><p>上方编辑区是固定系统规则；下方是按数字人和当前场景自动附带的文字资料。不向模型发送图片。选择批次后，还会附带生产要求、允许端点、当前列表、版本和历史对话；单条修改使用同一份上下文。</p><template v-if="planningContext"><h3>数字人 · {{planningContext.avatar.name}}</h3><pre>{{planningContext.avatar.persona||'未填写人设介绍'}}</pre><h3>当前场景 · {{planningContext.scene.name}}</h3><p>服装与外貌：{{planningContext.scene.appearance||'未填写；模型收到空值'}}</p><p>场景与背景：{{planningContext.scene.background||'未填写；模型收到空值'}}</p><h3>全部姿态文字 · {{planningContext.poses.length}}项</h3><p v-for="p in planningContext.poses" :key="p.id"><strong>{{p.name}}</strong>：{{p.description||'未填写姿态说明'}} · {{p.has_reference?'已绑定首尾参考帧（不发送图片）':'尚未绑定参考帧'}}</p><h3>执行能力</h3><p>生成素材：批量添加；管理当前对话列表：批量修改、删除。单条修改只更新指定条目；修改和删除保留历史。校验失败最多反馈模型返修两次。</p><details><summary>工具说明数据</summary><pre>{{format(planningContext.tools)}}</pre></details></template><p v-else>选择下方预览数字人，点击“生成拼接预览”可刷新当前资料。</p></section>
    <section class="panel form"><h2>请求拼接预览</h2><p>使用编辑区内容在本地拼接，包含草稿修改；不会调用模型，也不会保存草稿。</p>
      <div class="grid"><label>预览数字人<select v-model="owner" :disabled="busy"><option v-for="avatar in avatars" :key="avatar.id" :value="avatar.id">{{avatar.name}}</option></select></label><label>示例输入<input v-model="text" maxlength="1000" :disabled="busy"></label></div>
      <button :disabled="busy||!current||!draft.trim()||!text.trim()" @click="run(makePreview)">生成拼接预览</button>
      <div v-if="preview"><p>{{preview.notice}}</p><p>{{preview.explanation}}</p><p :class="{error:preview.over_budget}">输入预算占用（含预留）：{{preview.bytes_with_reserve}} / {{preview.budget_bytes}} 字节{{preview.over_budget?' · 超出预算':''}}</p><p>数字人：{{preview.avatar_name}} · 保存版本：{{preview.prompt_version}}；下方使用编辑区内容。</p><section v-if="liveContext?.scene_context"><h3>直播当前场景 · {{liveContext.scene_context.name}}</h3><p>数字人：{{liveContext.avatar_context?.name}}</p><p>服装与外貌：{{liveContext.scene_context.appearance||'未填写，模型收到空值'}}</p><p>场景与背景：{{liveContext.scene_context.background||'未填写，模型收到空值'}}</p><details><summary>当前场景姿态文字 · {{liveContext.pose_context?.length||0}}项</summary><p v-for="p in liveContext.pose_context" :key="p.id">{{p.name}}：{{p.description||'未填写姿态说明'}}</p></details></section><details><summary>本次数字人人设和语音附加设置</summary><pre>{{preview.persona}}</pre><pre>{{format(preview.voice_params)}}</pre></details><article v-for="(message,index) in preview.messages" :key="index"><h3>{{message.role==='system'?'系统消息：固定规则与附加人设':'用户消息：运行时上下文'}}</h3><pre>{{message.content}}</pre></article></div>
    </section>
    <section class="panel"><div class="toolbar"><h2>任务请求快照</h2><button :disabled="busy" @click="run(async()=>{records=await props.api('/prompts/traces')})">刷新记录</button></div><p>展示最近100条任务中的新快照。旧任务没有保存完整请求；快照表示调用前组装的内容，不代表供应商已收到或调用成功。</p><p v-if="!visibleRecords.length">暂无该模块的请求快照。产生新任务后可刷新查看。</p>
      <div class="trace-list"><button v-for="record in visibleRecords" :key="record.id" :disabled="busy" @click="run(()=>showTrace(record.id))">{{date(record.created)}} · {{record.simulation?'模拟':'真实模式'}} · {{record.status}} · {{record.prompt_version}}</button></div>
      <div v-if="trace"><h3>{{trace.id}}</h3><p>{{trace.notice}} {{trace.simulation?'此为模拟任务，未调用真实模型。':''}}</p><p>提示词版本：{{trace.prompt_version}}</p><details v-if="trace.validation_attempts?.length"><summary>生成与返修校验（{{trace.validation_attempts.length}}次）</summary><article v-for="a in trace.validation_attempts" :key="a.attempt"><h4>第{{a.attempt}}次 · {{a.errors.length?'未通过':'通过'}}</h4><p v-for="e in a.errors" class="error">{{e}}</p><details><summary>完整结果与本次反馈</summary><pre>{{format(a)}}</pre></details></article></details><article v-for="(message,index) in trace.messages" :key="index"><h3>{{message.role}}</h3><pre>{{message.content}}</pre></article></div>
    </section>
    <section class="panel"><h2>其他提示内容与编辑入口</h2><p>这些内容也会影响生成，但不是额外的核心系统提示词。</p><details v-for="entry in auxiliary" :key="entry.name"><summary>{{entry.name}} · {{entry.source}}</summary><pre>{{entry.content}}</pre></details></section>
  </section>
</template>

<style scoped>
.prompt-manager{display:grid;gap:18px}.prompt-manager h2{margin-top:0}.prompt-manager textarea{width:100%;box-sizing:border-box;line-height:1.65;resize:vertical}.prompt-manager pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f4f7f9;border:1px solid #dce4e8;padding:16px;border-radius:8px;max-height:560px;overflow:auto;line-height:1.65;color:#18333f}.prompt-manager details{margin-top:14px}.prompt-manager summary{cursor:pointer;font-weight:600}.revision{padding:12px 0;border-bottom:1px solid #e2e8ec}.trace-list{display:grid;gap:8px;max-height:300px;overflow:auto}.trace-list button{text-align:left}.prompt-manager .selected{background:#163f4a;color:white}.prompt-manager article{min-width:0}
</style>
