<script setup lang="ts">
import { onMounted, ref } from 'vue'
import type { Api, Row } from './api'
import PromptManager from './PromptManager.vue'
import LanguageModels from './LanguageModels.vue'

const props = defineProps<{ api: Api, tab: string, avatars: Row[], avatarId: string }>()
const emit = defineEmits<{ (e: 'tab', value: string): void }>()
const services = ref<Row[]>([])
const imageWorkflows = ref<Row[]>([])
const audioWorkflows = ref<Row[]>([])
const mode = ref<Row>({ mode: 'IDLE', reason: '' })
const error = ref('')
const notice = ref('')

const tabs = [['services', '模型服务'], ['language', '语言模型'], ['prompts', '提示词管理'], ['generation', '资源生成类型'], ['runtime', '运行模式'], ['mcp', '外部工具 MCP'], ['storage', '存储与日志']] as const

async function load() {
  try {
    const rows = await props.api('/model-services')
    services.value = (Array.isArray(rows) ? rows : []).filter((row: Row) => row.id !== 'llm')
    const result = await props.api('/drama/mode')
    mode.value = result?.data ?? result
    const workflows = await props.api('/drama/image-workflows')
    imageWorkflows.value = (workflows?.data ?? workflows) || []
    const audio = await props.api('/drama/audio-workflows')
    audioWorkflows.value = (audio?.data ?? audio) || []
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
  }
}

async function saveService(row: Row) {
  try {
    await props.api('/model-services/' + row.id, 'PUT', {
      provider: row.provider, endpoint: row.endpoint, model: row.model,
      api_key: row.newKey ?? null, clear_key: !!row.clearKey,
      ...(row.id === 'lip_sync' ? { gfpgan: !!row.gfpgan, render_fps: Number(row.render_fps || 25) } : {}),
    })
    const rows = await props.api('/model-services')
    services.value = (Array.isArray(rows) ? rows : []).filter((row: Row) => row.id !== 'llm')
    notice.value = '模型服务已保存，请重新检查'
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
  }
}

async function checkService(row: Row) {
  try {
    await props.api('/model-services/' + row.id + '/check', 'POST')
    services.value = await props.api('/model-services')
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
  }
}

async function setMode(next: string) {
  try {
    const result = await props.api('/drama/mode', 'PUT', { mode: next, reason: mode.value.reason })
    mode.value = result?.data ?? result
    notice.value = '运行模式已切换为 ' + next
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
  }
}

onMounted(load)
</script>

<template>
  <section class="settings">
    <header>
      <div><p class="eyebrow">系统设置</p><h1>运行模式、模型服务与提示词</h1></div>
    </header>
    <nav class="settings-tabs">
      <button v-for="item in tabs" :key="item[0]" :class="{ active: props.tab === item[0] }"
              @click="emit('tab', item[0])">{{ item[1] }}</button>
    </nav>
    <p v-if="error" class="error">{{ error }}</p>
    <p v-if="notice" class="notice">{{ notice }}</p>

    <section v-if="props.tab === 'services'" class="panel form">
      <article v-for="row in services" :key="row.id" class="settings-card">
        <h2>{{ ({ llm: '语言模型', tts: '语音合成', lip_sync: '本地口型处理' } as Row)[row.id] || row.id }}</h2>
        <label>后端<select v-model="row.provider">
          <option value="deepseek">DeepSeek 非思考</option>
          <option value="mimo_tts">MiMo 云端语音合成</option>
          <option value="qwen3_tts">本地 Qwen3-TTS 服务</option>
          <option value="musetalk">本地 MuseTalk 对口型服务</option>
        </select></label>
        <label>服务地址<input v-model="row.endpoint"></label>
        <label>模型<input v-model="row.model"></label>
        <label>密钥<input v-model="row.newKey" type="password" :placeholder="row.has_key ? '已设置，留空沿用' : '未设置'" autocomplete="new-password"></label>
        <label class="check"><input v-model="row.clearKey" type="checkbox">清除密钥</label>
        <p class="muted">{{ row.checked ? '可用' : '未检查 / 不可用' }} · {{ row.summary }}</p>
        <div class="toolbar"><button @click="saveService(row)">保存</button><button @click="checkService(row)">处理</button></div>
      </article>
    </section>

    <section v-if="props.tab === 'language'" class="panel">
      <LanguageModels :api="props.api" />
    </section>

    <section v-if="props.tab === 'prompts'" class="panel">
      <PromptManager :api="props.api" :avatars="props.avatars" :avatar-id="props.avatarId" />
    </section>

    <section v-if="props.tab === 'generation'" class="panel">
      <h2>资源生成类型管理</h2>
      <p class="muted">本版只展示已接入的生成资源。工作流文件、模型和参数配置后续在此扩展。</p>
      <p class="muted">可选生图工作流 {{ imageWorkflows.filter(item => !item.retired && item.status === 'active').length }} 条。按图片的实际路线选工作流，同一种生成形式可有多条工作流。音频工作流已登记 {{ audioWorkflows.length }} 条，用于本集声音设计里的配乐、环境底声和后配音效。</p>
      <table class="settings-table">
        <thead><tr><th>类型</th><th>用途</th><th>本版状态</th></tr></thead>
        <tbody>
          <tr><td>一采工作流</td><td>短剧一采视频</td><td>已接入</td></tr>
          <tr><td>二采工作流</td><td>短剧二采视频</td><td>已接入</td></tr>
          <tr>
            <td>生图工作流</td>
            <td>图片生成，包含文生图、图生图、参考生图三种模式</td>
            <td>本期展示</td>
          </tr>
          <tr>
            <td>音频工作流</td>
            <td>纯音乐与声音生成，服务配乐、环境底声和后配音效</td>
            <td>本期展示</td>
          </tr>
        </tbody>
      </table>
      <div v-if="imageWorkflows.length" class="readbox" style="margin-top:12px">
        <div v-for="item in imageWorkflows" :key="item.id">
          {{ item.name }} · {{ ({ text_to_image: '文生图', image_to_image: '图生图', reference_to_image: '参考生图' } as Row)[item.gen_mode] || item.gen_mode }}
          <span v-if="item.family"> · {{ item.family }}</span>
          <span v-if="item.retired || item.status !== 'active'"> · 停用</span>
          <span v-else-if="item.built_in"> · 内置</span>
        </div>
      </div>
      <div v-if="audioWorkflows.length" class="readbox" style="margin-top:12px">
        <div v-for="item in audioWorkflows" :key="item.id">{{ item.name }} · 音频</div>
      </div>
    </section>

    <section v-if="props.tab === 'runtime'" class="panel form">
      <h2>全局运行模式</h2>
      <p class="muted">一台机器默认只允许一个 GPU 重任务运行。直播运行中不能进入短剧生产；进入直播运行中时短剧队列停止派发。</p>
      <div class="toolbar">
        <button v-for="item in ['IDLE', 'LIVE', 'DRAMA', 'MAINTENANCE']" :key="item"
                :class="{ primary: mode.mode === item }" @click="setMode(item)">{{ item }}</button>
      </div>
      <label>切换原因<input v-model="mode.reason" placeholder="例如：直播开始前暂停短剧"></label>
      <p>当前模式：<strong>{{ mode.mode }}</strong> · {{ mode.updated_at || '尚未切换' }}</p>
    </section>

    <section v-if="props.tab === 'mcp'" class="panel">
      <h2>外部工具 MCP</h2>
      <p class="muted">AI 能力通过 MCP 交给外部 Agent 执行，平台不内置聊天窗口或 Agent 运行时。</p>
      <div class="settings-cards">
        <article class="settings-card"><h3>短剧 MCP <span class="tag good">已启用</span></h3><p class="muted">外部 Agent 读取规则、素材、稿件、分镜、抽卡结果和参考文档，并写回剧本与提示词。</p><div class="readbox">只返回已授权项目的数据。</div></article>
        <article class="settings-card"><h3>直播素材 MCP <span class="tag good">已启用</span></h3><p class="muted">现有直播素材策划 MCP，保持不变。</p><div class="readbox">不与短剧 MCP 合并，避免权限和上下文互相污染。</div></article>
        <article class="settings-card"><h3>AI 能力外置 <span class="tag">默认</span></h3><p class="muted">创作、拆解和编辑由外部 Agent 使用自己的 token 完成。</p></article>
      </div>
    </section>

    <section v-if="props.tab === 'storage'" class="panel form">
      <h2>存储与日志</h2>
      <div class="settings-cards">
        <article class="settings-card"><h3>短剧媒体</h3><p class="muted">独立目录，不进入直播素材回收。</p><div class="readbox">配置路径：config/config.local.json</div></article>
        <article class="settings-card"><h3>日志</h3><p class="muted">继续使用本地事件索引和 JSONL，不写业务数据库。</p><div class="readbox">日志按事件记录，不记录登录凭证和完整 Cookie。</div></article>
        <article class="settings-card"><h3>对象存储</h3><p class="muted">当前使用本地内容寻址对象存储，后续可切换 S3。</p></article>
      </div>
      <p class="muted">对象存储和素材上传按用户要求后置，本页只说明沿用本地配置。</p>
    </section>
  </section>
</template>

<style scoped>
.settings{padding:26px 30px 70px;max-width:1200px;margin:auto}
.settings h1{font-size:24px;margin:4px 0 14px}
.eyebrow{font-size:11px;letter-spacing:1px;color:#6f8a8a;margin:0}
.settings-tabs{display:flex;gap:6px;border-bottom:1px solid #e0e8e8;margin-bottom:16px}
.settings-tabs button{border:0;border-bottom:2px solid transparent;background:transparent;padding:9px 13px;cursor:pointer;color:#74898f}
.settings-tabs button.active{border-bottom-color:#197a70;color:#1f5f56;font-weight:600}
.panel{background:#fff;border:1px solid #e0e8e8;border-radius:12px;padding:18px;margin-bottom:14px}
.settings-card{border:1px solid #e8eeee;border-radius:10px;padding:14px;margin-bottom:12px}
.settings-cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:14px;margin-top:12px}
.settings-cards .settings-card{margin-bottom:0}
.settings-card h3{display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:15px;margin:0 0 8px}
.tag{display:inline-flex;align-items:center;padding:3px 8px;border-radius:5px;background:#f1f4f4;color:#7b8d92;font-size:11px;white-space:nowrap;font-weight:400}
.tag.good{color:#287e65;background:#eaf6f0}
.tag.warn{color:#a47b36;background:#fff5e3}
.readbox{background:#f6f9f8;border:1px solid #e3ece9;border-radius:8px;padding:12px;font-size:12px;color:#71888a;line-height:1.7}
.settings-card h2{font-size:15px;margin:0 0 8px}
.form label{display:grid;gap:5px;font-size:12px;color:#627b81;margin-bottom:8px}
.form input,.form select{border:1px solid #d5e0df;border-radius:7px;padding:7px 9px;font:inherit;background:#fbfcfc}
.toolbar{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}
.toolbar button{border:1px solid #d5e0df;border-radius:7px;background:#fff;padding:7px 11px;cursor:pointer}
.toolbar button.primary{background:#197a70;color:#fff;border-color:#197a70}
.muted{color:#849699;font-size:12px}
.error{background:#fdf0f0;color:#a33a3a;padding:9px 12px;border-radius:8px}
.notice{background:#eaf6f0;color:#287e65;padding:9px 12px;border-radius:8px}
.check{display:flex!important;align-items:center;gap:6px}
.settings-table{width:100%;border-collapse:collapse;margin-top:12px;font-size:13px}
.settings-table th,.settings-table td{border:1px solid #e0e8e8;padding:9px 12px;text-align:left}
.settings-table th{background:#f6f9f8;color:#516a70;font-weight:600}
</style>
