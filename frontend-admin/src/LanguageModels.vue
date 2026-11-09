<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import type { Api, Row } from './api'

const props = defineProps<{ api: Api }>()
const services = ref<Row[]>([])
const bindings = ref<Row[]>([])
const selectedId = ref('')
const error = ref('')
const notice = ref('')
const busy = ref(false)
const tab = ref<'models' | 'scenes'>('models')
const createOpen = ref(false)
const draft = ref<Row>({ name: '', provider: 'deepseek', endpoint: 'https://api.deepseek.com', api_key: '' })
const editKey = ref('')
const clearKey = ref(false)
const manual = ref<Row>({ provider_model_id: '', name: '', context_tokens: null, max_output_tokens: null, protocol: '' })
const manualOpen = ref(false)
const sceneDraft = ref<Row>({})
const selectedModels = ref<Record<string, Row[]>>({})
const selected = computed(() => services.value.find(item => item.id === selectedId.value) || null)
const currentModels = computed(() => selected.value
  ? (selectedModels.value[selected.value.id] || []) : [])

function providerLabel(value: string) {
  return value === 'commandcode' ? 'Command Code'
    : value === 'opencode_go' ? 'OpenCode Go'
      : value === 'deepseek' ? 'DeepSeek 直连'
        : value === 'openai_compatible' ? 'OpenAI 格式'
          : value === 'anthropic_compatible' ? 'Anthropic 格式' : value
}

function protocolLabel(value: string) {
  return value === 'anthropic_messages' ? 'Anthropic Messages'
    : value === 'openai_chat' ? 'OpenAI Chat Completions' : '自动判断'
}

function defaultEndpoint(provider: string) {
  if (provider === 'commandcode') return 'https://api.commandcode.ai/provider'
  if (provider === 'opencode_go') return 'https://opencode.ai/inference/go'
  if (provider === 'openai_compatible') return 'https://api.openai.com/v1'
  if (provider === 'anthropic_compatible') return 'https://api.anthropic.com'
  return 'https://api.deepseek.com'
}

function changeProvider() {
  draft.value.endpoint = defaultEndpoint(String(draft.value.provider || ''))
}

async function load() {
  error.value = ''
  try {
    const result = await props.api('/llm/services')
    const data = result?.data ?? result
    services.value = data?.services || []
    bindings.value = data?.bindings || []
    if (!selectedId.value && services.value[0]) selectedId.value = services.value[0].id
    syncSceneDraft()
    if (selectedId.value) await loadModels(selectedId.value)
    for (const item of bindings.value) {
      if (item.service_id) await loadModels(item.service_id)
    }
  } catch (e) { error.value = message(e) }
}

function syncSceneDraft() {
  const next: Row = {}
  for (const item of bindings.value) next[item.scene] = { ...item, params: { ...(item.params || {}) } }
  sceneDraft.value = next
}

function message(e: unknown) { return e instanceof Error ? e.message : String(e) }

async function run(fn: () => Promise<void>) {
  busy.value = true; error.value = ''; notice.value = ''
  try { await fn() } catch (e) { error.value = message(e) } finally { busy.value = false }
}

async function saveService() {
  if (!selected.value) return
  await run(async () => {
    await props.api('/llm/services/' + selected.value!.id, 'PUT', {
      name: selected.value!.name, endpoint: selected.value!.endpoint,
      enabled: !!selected.value!.enabled,
      api_key: editKey.value || null, clear_key: clearKey.value,
    })
    editKey.value = ''; clearKey.value = false
    notice.value = '服务已保存；修改密钥后需要重新验证模型'
    await load()
  })
}

async function createService() {
  await run(async () => {
    await props.api('/llm/services', 'POST', {
      name: draft.value.name, provider: draft.value.provider,
      endpoint: draft.value.endpoint, api_key: draft.value.api_key || null,
    })
    draft.value = { name: '', provider: 'deepseek', endpoint: 'https://api.deepseek.com', api_key: '' }
    createOpen.value = false
    notice.value = '服务已添加，请点击“获取模型目录”'
    await load()
  })
}

async function discover(row: Row) {
  await run(async () => {
    const result = await props.api('/llm/services/' + row.id + '/discover', 'POST', {})
    const data = result?.data ?? result
    notice.value = `获取成功：新增 ${data.added || 0}、更新 ${data.updated || 0}；本次未返回 ${ (data.missing || []).length } 个`
    delete selectedModels.value[row.id]
    await load()
  })
}

async function removeService(row: Row) {
  if (!window.confirm(`删除服务「${row.name}」及其模型档案？已有场景绑定会阻止删除。`)) return
  await run(async () => {
    await props.api('/llm/services/' + row.id, 'DELETE')
    if (selectedId.value === row.id) selectedId.value = ''
    notice.value = '服务已删除'
    await load()
  })
}

async function removeModel(row: Row) {
  if (!window.confirm(`删除模型「${row.name || row.provider_model_id}」的档案？已被场景使用的模型会阻止删除。`)) return
  await run(async () => {
    await props.api('/llm/models/' + row.id, 'DELETE')
    if (selected.value) delete selectedModels.value[selected.value.id]
    notice.value = '模型档案已删除；之后重新获取目录会按编号重新收录'
    await loadModels(selectedId.value)
    await load()
  })
}

async function archiveModel(row: Row) {
  await run(async () => {
    await props.api('/llm/models/' + row.id + '/archive', 'POST', { archived: !row.archived })
    notice.value = row.archived ? '已取消存档' : '已存档'
    await load()
  })
}

async function verifyModel(row: Row) {
  await run(async () => {
    await props.api('/llm/models/' + row.id + '/verify', 'POST')
    notice.value = '最小调用验证通过；不等于审核质量已验证'
    await load()
  })
}

async function saveModel(row: Row) {
  await run(async () => {
    await props.api('/llm/models/' + row.id, 'PUT', {
      name: row.name, context_tokens: row.context_tokens, max_output_tokens: row.max_output_tokens,
      ...(row.protocol !== undefined ? { protocol: row.protocol } : {}),
    })
    notice.value = '模型档案已保存'
    await load()
  })
}

async function addManual() {
  if (!selected.value) return
  await run(async () => {
    await props.api('/llm/services/' + selected.value!.id + '/models', 'POST', manual.value)
    manual.value = { provider_model_id: '', name: '', context_tokens: null, max_output_tokens: null, protocol: '' }
    manualOpen.value = false
    notice.value = '已手动添加模型档案，需验证后才能应用'
    await load()
  })
}

async function saveScene(scene: string) {
  const value = sceneDraft.value[scene]
  if (!value?.service_id || !value?.model_id) { error.value = '请选择服务和已存档模型'; return }
  await run(async () => {
    const result = await props.api('/llm/bindings/' + scene, 'PUT', {
      service_id: value.service_id, model_id: value.model_id,
      params: {
        timeout_seconds: Number(value.params?.timeout_seconds || 120),
        thinking: !!value.params?.thinking,
        context_tokens: value.params?.context_tokens ? Number(value.params.context_tokens) : null,
      },
    })
    notice.value = (result?.data ?? result)?.ready ? '场景绑定已保存，自动验证通过' : '场景绑定已保存'
    await load()
  })
}

async function loadModels(serviceId: string) {
  if (!serviceId || selectedModels.value[serviceId]) return
  try {
    const result = await props.api('/llm/services/' + serviceId + '/models')
    selectedModels.value = { ...selectedModels.value, [serviceId]: result?.data ?? result ?? [] }
  } catch (e) { error.value = message(e) }
}

function chooseSceneService(scene: string) {
  const value = sceneDraft.value[scene]
  value.model_id = ''
  loadModels(value.service_id)
}

function sceneModelMaxOutput(scene: string) {
  const value = sceneDraft.value[scene]
  if (!value?.service_id || !value?.model_id) return ''
  const row = (selectedModels.value[value.service_id] || [])
    .find(item => item.id === value.model_id)
  return row?.max_output_tokens ? row.max_output_tokens.toLocaleString() : ''
}

function chooseService(row: Row) {
  selectedId.value = row.id
  loadModels(row.id)
}

onMounted(async () => { await load() })
</script>

<template>
  <section class="llm">
    <header class="llm-head">
      <div>
        <h2>语言模型</h2>
        <p class="muted">多个服务与模型档案；目录获取、能力验证和场景绑定分开记录。密钥只保存在本机，不回显。</p>
      </div>
      <div class="llm-tabs">
        <button :class="{ active: tab === 'models' }" @click="tab = 'models'">服务与模型</button>
        <button :class="{ active: tab === 'scenes' }" @click="tab = 'scenes'">使用场景</button>
      </div>
    </header>
    <p v-if="error" class="error">{{ error }}</p>
    <p v-if="notice" class="notice">{{ notice }}</p>

    <template v-if="tab === 'models'">
      <div class="llm-toolrow">
        <button class="primary add-config" @click="createOpen = !createOpen">{{ createOpen ? '收起添加配置' : '＋ 添加配置' }}</button>
        <div class="llm-servicebar">
          <button v-for="row in services" :key="row.id" class="llm-service"
                  :class="{ active: row.id === selectedId }" @click="chooseService(row)">
            <b>{{ row.name }}</b><span class="llm-tag" :class="{ good: row.enabled }">{{ row.enabled ? '启用' : '停用' }}</span>
          </button>
          <p v-if="!services.length" class="muted">还没有语言模型服务。</p>
        </div>
      </div>
      <div class="llm-layout">
        <form v-if="createOpen" class="llm-form" @submit.prevent="createService">
          <label>服务名称<input v-model="draft.name" required maxlength="60" placeholder="例如 DeepSeek 主账号"></label>
          <label>服务类型<select v-model="draft.provider" @change="changeProvider">
            <option value="deepseek">DeepSeek 直连</option>
            <option value="opencode_go">OpenCode Go</option>
            <option value="commandcode">Command Code</option>
            <option value="openai_compatible">OpenAI 格式（兼容网关）</option>
            <option value="anthropic_compatible">Anthropic 格式（兼容网关）</option>
          </select></label>
          <label>服务地址<input v-model="draft.endpoint" required></label>
          <label>密钥<input v-model="draft.api_key" type="password" autocomplete="new-password" placeholder="仅本次提交，不写入浏览器存储"></label>
          <div class="llm-actions"><button class="primary" :disabled="busy" type="submit">添加</button><button type="button" @click="createOpen = false">取消</button></div>
        </form>

        <section v-if="selected" class="llm-main">
          <div class="llm-card">
            <div class="llm-cardhead">
              <div><h3>{{ selected.name }}</h3><small class="muted">{{ providerLabel(selected.provider) }} · {{ selected.has_key ? '密钥已设置' : '未设置密钥' }}</small></div>
              <div class="llm-actions"><button :disabled="busy" @click="discover(selected)">获取模型目录</button><button :disabled="busy" @click="removeService(selected)">删除服务</button></div>
            </div>
            <div class="llm-grid">
              <label>服务名称<input v-model="selected.name"></label>
              <label>服务地址<input v-model="selected.endpoint"></label>
              <label>密钥<input v-model="editKey" type="password" autocomplete="new-password" :placeholder="selected.has_key ? '已设置，留空沿用' : '未设置'"></label>
              <label class="check"><input v-model="clearKey" type="checkbox">清除密钥</label>
              <label class="check"><input v-model="selected.enabled" type="checkbox">启用该服务</label>
            </div>
            <p class="muted">最近获取：{{ selected.last_discovery?.at || '尚未获取' }} · 目录数 {{ selected.last_discovery?.count ?? 0 }}</p>
            <div class="llm-actions"><button class="primary" :disabled="busy" @click="saveService">保存服务</button></div>
          </div>

          <div class="llm-card">
            <div class="llm-cardhead">
              <div><h3>模型档案</h3><small class="muted">获取成功、已存档、已验证和场景已采用是四种状态。</small></div>
              <button class="quiet" @click="manualOpen = !manualOpen">手动添加</button>
            </div>
            <form v-if="manualOpen" class="llm-form" @submit.prevent="addManual">
              <label>模型编号<input v-model="manual.provider_model_id" required placeholder="供应商返回的模型 ID"></label>
              <label>显示名称<input v-model="manual.name"></label>
              <label>上下文容量<input v-model.number="manual.context_tokens" type="number" min="1" placeholder="未知可留空"></label>
              <label>最大输出<input v-model.number="manual.max_output_tokens" type="number" min="1" placeholder="未知可留空"></label>
              <label v-if="selected.provider === 'commandcode'">调用协议<select v-model="manual.protocol">
                <option value="">自动判断</option>
                <option value="openai_chat">OpenAI Chat Completions</option>
                <option value="anthropic_messages">Anthropic Messages</option>
              </select></label>
              <div class="llm-actions"><button class="primary" type="submit" :disabled="busy">添加并标记待验证</button><button type="button" @click="manualOpen = false">取消</button></div>
            </form>
            <div class="llm-models">
              <article v-for="row in currentModels" :key="row.id" class="llm-model">
                <div class="llm-modelhead">
                  <div><b>{{ row.name || row.provider_model_id }}</b><small class="muted">{{ row.provider_model_id }} · {{ row.source === 'manual' ? '手动添加' : '目录获取' }}<template v-if="selected.provider === 'commandcode'"> · {{ protocolLabel(row.protocol) }}</template></small></div>
                  <div class="llm-actions">
                    <span class="llm-tag" :class="{ good: row.verified }">{{ row.verified ? '已验证' : '未验证' }}</span>
                    <span v-if="row.missing" class="llm-tag warn">本次未返回</span>
                    <span class="llm-tag" :class="{ good: row.archived }">{{ row.archived ? '已存档' : '未存档' }}</span>
                  </div>
                </div>
                <div class="llm-grid compact">
                  <label>显示名称<input v-model="row.name"></label>
                  <label>上下文容量<input v-model.number="row.context_tokens" type="number" min="1" placeholder="未知"></label>
                  <label>最大输出<input v-model.number="row.max_output_tokens" type="number" min="1" placeholder="未知"></label>
                  <label v-if="selected.provider === 'commandcode'">调用协议<select v-model="row.protocol">
                    <option value="">自动判断</option>
                    <option value="openai_chat">OpenAI Chat Completions</option>
                    <option value="anthropic_messages">Anthropic Messages</option>
                  </select></label>
                </div>
                <p v-if="row.verification" class="muted">{{ row.verification.summary }} · {{ row.verification.checked_at }}</p>
                <div class="llm-actions">
                  <button :disabled="busy" @click="saveModel(row)">保存档案</button>
                  <button :disabled="busy" @click="verifyModel(row)">最小调用验证</button>
                  <button :disabled="busy" @click="archiveModel(row)">{{ row.archived ? '取消存档' : '存档' }}</button>
                  <button :disabled="busy" class="danger" @click="removeModel(row)">删除</button>
                </div>
              </article>
              <p v-if="!currentModels.length" class="muted">还没有模型档案。点击“获取模型目录”后勾选存档，或手动添加。</p>
            </div>
          </div>
        </section>
        <section v-else class="llm-main llm-empty">选择或添加一个语言模型服务。</section>
      </div>
    </template>

    <section v-else class="llm-scenes">
      <article v-for="scene in ['live_decision', 'review']" :key="scene" class="llm-card">
        <div class="llm-cardhead">
          <div>
            <h3>{{ scene === 'live_decision' ? '直播决策模型' : '审核模型' }}</h3>
            <small class="muted">{{ scene === 'live_decision' ? '低延迟非思考；同一会话重试沿用同一标识' : '四个文字阶段共用；资料包按该模型容量计量' }}</small>
          </div>
          <span class="llm-tag" :class="{ good: bindings.find(x => x.scene === scene)?.ready }">
            {{ bindings.find(x => x.scene === scene)?.ready ? '已就绪' : '未就绪' }}
          </span>
        </div>
        <div v-if="sceneDraft[scene]" class="llm-grid">
          <label>服务<select v-model="sceneDraft[scene].service_id" @change="chooseSceneService(scene)">
            <option value="">未绑定</option>
            <option v-for="row in services" :key="row.id" :value="row.id">{{ row.name }}</option>
          </select></label>
          <label>模型<select v-model="sceneDraft[scene].model_id">
            <option value="">未选择</option>
            <option v-for="row in (selectedModels[sceneDraft[scene].service_id] || [])" :key="row.id"
                    :value="row.id">{{ row.name || row.provider_model_id }}{{ row.verified ? ' · 已验证' : ' · 未验证' }}</option>
          </select></label>
          <label>超时（秒）<input v-model.number="sceneDraft[scene].params.timeout_seconds" type="number" min="10" max="1800"></label>
          <p class="muted" style="align-self:end">输出预留：跟随模型档案（{{ sceneModelMaxOutput(scene) || '未设置' }}），不在此处单独配置</p>
          <label v-if="scene === 'review'">上下文容量<input v-model.number="sceneDraft[scene].params.context_tokens" type="number" min="1" placeholder="审核必须填写"></label>
          <label v-if="scene === 'review'" class="check"><input v-model="sceneDraft[scene].params.thinking" type="checkbox">模型支持时开启思考</label>
        </div>
        <p class="muted">当前：{{ bindings.find(x => x.scene === scene)?.service_name }} / {{ bindings.find(x => x.scene === scene)?.model_name }}。保存时自动发起一次最小调用验证，成功才应用；修改只影响新接纳任务。</p>
        <div class="llm-actions"><button class="primary" :disabled="busy" @click="saveScene(scene)">保存场景</button></div>
      </article>
    </section>
  </section>
</template>

<style scoped>
.llm { display: flex; flex-direction: column; gap: 14px; }
.llm-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; flex-wrap: wrap; }
.llm-headright { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
.add-config { border: 1px solid #0f766e; background: #0f766e; color: #fff; border-radius: 7px; padding: 8px 14px; cursor: pointer; }
.add-config:hover { background: #0b5f57; }
.llm-head h2 { margin: 0 0 4px; }
.llm-tabs { display: flex; gap: 6px; }
.llm-tabs button { border: 1px solid #d5dbe3; background: #fff; border-radius: 7px; padding: 7px 14px; cursor: pointer; }
.llm-tabs button.active { background: #0f766e; border-color: #0f766e; color: #fff; }
.llm-toolrow { display: flex; align-items: flex-start; gap: 12px; flex-wrap: wrap; border: 1px solid #e3e8ef; border-radius: 10px; background: #fff; padding: 12px 14px; }
.llm-servicebar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.llm-servicebar .muted { margin: 0; }
.llm-layout { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; align-items: start; }
.llm-service { display: inline-flex; align-items: center; gap: 8px; text-align: left; padding: 8px 12px; border: 1px solid #dde3ea; border-radius: 8px; background: #fff; cursor: pointer; }
.llm-service.active { border-color: #0f766e; box-shadow: 0 0 0 2px rgba(15,118,110,.12); }
.llm-service span { min-width: 0; }
.llm-service b { font-size: 13px; }
.llm-main { display: flex; flex-direction: column; gap: 14px; }
.llm-card { border: 1px solid #dfe5ec; border-radius: 10px; background: #fff; padding: 16px; display: flex; flex-direction: column; gap: 12px; }
.llm-cardhead { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
.llm-cardhead h3 { margin: 0 0 3px; }
.llm-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 10px; }
.llm-grid.compact { grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); }
.llm-grid label { display: flex; flex-direction: column; gap: 4px; font-size: 13px; color: #45525f; }
.llm-grid input, .llm-grid select { padding: 7px 9px; border: 1px solid #d5dbe3; border-radius: 6px; }
.llm-grid label.check { flex-direction: row; align-items: center; gap: 6px; }
.llm-form { display: flex; flex-direction: column; gap: 8px; padding: 12px; border: 1px dashed #cfd7e0; border-radius: 8px; max-width: 560px; }
.llm-form label { display: flex; flex-direction: column; gap: 4px; font-size: 13px; }
.llm-form input, .llm-form select { padding: 7px 9px; border: 1px solid #d5dbe3; border-radius: 6px; }
.llm-actions { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
.llm-actions button { padding: 6px 11px; border: 1px solid #d5dbe3; border-radius: 6px; background: #fff; cursor: pointer; }
.llm-actions button.primary { background: #0f766e; color: #fff; border-color: #0f766e; }
.llm-actions button.danger { color: #b42318; border-color: #e4b5ac; }
.llm-actions button.danger:hover { background: #fdf2ef; }
.llm-actions button:disabled { opacity: .6; cursor: default; }
.llm-tag { display: inline-block; padding: 2px 8px; border-radius: 999px; background: #eef1f5; color: #59636f; font-size: 12px; white-space: nowrap; }
.llm-tag.good { background: #d9f3ee; color: #0b6b62; }
.llm-tag.warn { background: #fff1d6; color: #8a5a00; }
.llm-models { display: flex; flex-direction: column; gap: 10px; }
.llm-model { border: 1px solid #e5e9ef; border-radius: 8px; padding: 12px; display: flex; flex-direction: column; gap: 8px; }
.llm-modelhead { display: flex; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
.llm-empty { padding: 40px; text-align: center; color: #7a8794; border: 1px dashed #d9e0e8; border-radius: 10px; }
.llm-scenes { display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 16px; }
.muted { color: #77838f; font-size: 13px; }
.error { color: #b42318; }
.notice { color: #0b6b62; }
@media (max-width: 900px) { .llm-layout { grid-template-columns: 1fr; } }
</style>
