<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import type { Api, Row } from './api'

const props = defineProps<{ api: Api, episodeId: string, episode?: Row | null }>()
const emit = defineEmits<{ (e: 'back'): void; (e: 'notice', value: string): void }>()

const plan = ref<Row | null>(null)
const selectedId = ref('')
const checked = ref<string[]>([])
const error = ref('')
const notice = ref('')
const busy = ref(false)
const preview = ref<Row | null>(null)
const addOpen = ref(false)
const newClip = ref<Row>({ category: '配乐', name: '', start: 0, end: 2, prompt: '' })
const edit = ref<Row>({})

const CATEGORIES = ['配乐', '环境底声', '后配对白', '旁白', '后配音效', '画内同步事件声']
const COLORS: Record<string, string> = {
  '配乐': '#7c3aed', '环境底声': '#0e7490', '后配对白': '#b45309',
  '旁白': '#0369a1', '后配音效': '#be123c', '画内同步事件声': '#4d7c0f',
}

const clips = computed<Row[]>(() => plan.value?.clips || [])
const tracks = computed<Row[]>(() => plan.value?.tracks || [])
const total = computed(() => Number(plan.value?.timeline_total_ms || 0))
const selected = computed(() => clips.value.find(item => item.id === selectedId.value) || null)
const issues = computed(() => plan.value?.issues || { errors: [], warnings: [] })

const grouped = computed(() => {
  const values = tracks.value.map(track => ({
    track,
    rows: clips.value.filter(clip => clip.track_id === track.id),
  }))
  const orphan = clips.value.filter(clip => !tracks.value.some(track => track.id === clip.track_id))
  if (orphan.length) values.push({ track: { id: 'orphan', name: '未分轨', category: '' }, rows: orphan })
  return values
})

function message(e: unknown) { return e instanceof Error ? e.message : String(e) }

async function load() {
  error.value = ''
  try {
    const result = await props.api('/drama/episodes/' + props.episodeId + '/sound-plan')
    plan.value = result?.data ?? result
    if (selectedId.value && !clips.value.some(item => item.id === selectedId.value)) selectedId.value = ''
    if (selectedId.value) {
      const row = clips.value.find(item => item.id === selectedId.value)
      if (row) edit.value = { ...row, start: msToSeconds(row.start_ms), end: msToSeconds(row.end_ms) }
    }
  } catch (e) { error.value = message(e) }
}

async function run(fn: () => Promise<void>) {
  busy.value = true; error.value = ''
  try { await fn() } catch (e) { error.value = message(e) } finally { busy.value = false }
}

async function setBasis(basis: string) {
  await run(async () => {
    const result = await props.api('/drama/episodes/' + props.episodeId + '/sound-plan', 'PUT', {
      time_basis: basis, version: plan.value?.version,
    })
    plan.value = result?.data ?? result
    notice.value = basis === 'timeline' ? '已切换到采用剪辑时间' : '已切换到预计时间'
  })
}

function selectClip(row: Row) {
  selectedId.value = row.id
  edit.value = { ...row, start: msToSeconds(row.start_ms), end: msToSeconds(row.end_ms) }
}

function msToSeconds(value: number) { return Math.round(Number(value || 0)) / 1000 }
function toMs(value: number) { return Math.max(0, Math.round(Number(value || 0) * 1000)) }
function seconds(value: number) {
  const total = Math.round(Number(value || 0))
  const minutes = Math.floor(total / 60)
  return `${String(minutes).padStart(2, '0')}:${String(total % 60).padStart(2, '0')}`
}
function timeLabel(ms: number) {
  const total = Math.max(0, Math.round(Number(ms || 0) / 100) / 10)
  return total >= 60 ? `${Math.floor(total / 60)}:${String(Math.round(total % 60)).padStart(2, '0')}` : `${total.toFixed(1)}s`
}
function barLeft(row: Row) { return total.value ? Math.max(0, Math.min(100, Number(row.start_ms) / total.value * 100)) : 0 }
function barWidth(row: Row) {
  if (!total.value) return 8
  return Math.max(1.5, Math.min(100 - barLeft(row), (Number(row.end_ms) - Number(row.start_ms)) / total.value * 100))
}
function clipColor(row: Row) { return COLORS[row.category] || '#5b6470' }
function statusLabel(status: string) {
  return ({ planned: '仅方案', needs_check: '待核对', pending_generation: '待生成',
    generated: '已生成', adopted: '已采用', failed: '生成失败' } as Record<string, string>)[status] || status
}

async function saveClip() {
  if (!selected.value) return
  await run(async () => {
    const payload = {
      version: plan.value?.version,
      name: edit.value.name, category: edit.value.category, track_id: edit.value.track_id,
      start_ms: toMs(edit.value.start), end_ms: toMs(edit.value.end),
      prompt: edit.value.prompt, dialogue: edit.value.dialogue,
      performance: edit.value.performance, speaker: edit.value.speaker,
      target_duration_ms: edit.value.target_duration_ms ? Number(edit.value.target_duration_ms) : null,
      fade_in_ms: Number(edit.value.fade_in_ms || 0), fade_out_ms: Number(edit.value.fade_out_ms || 0),
      volume: Number(edit.value.volume || 1), loop: !!edit.value.loop,
      trim: edit.value.trim, segment_id: edit.value.segment_id,
      purpose: edit.value.purpose, story_function: edit.value.story_function,
    }
    const result = await props.api('/drama/episodes/' + props.episodeId +
      '/sound-plan/clips/' + selected.value!.id, 'PUT', payload)
    plan.value = result?.data ?? result
    selectClip(clips.value.find(item => item.id === selected.value!.id) || {})
    notice.value = '声音片段已保存到方案'
  })
}

async function addClip() {
  await run(async () => {
    const payload = {
      version: plan.value?.version,
      category: newClip.value.category, name: newClip.value.name || newClip.value.category,
      start_ms: toMs(newClip.value.start), end_ms: toMs(newClip.value.end),
      prompt: newClip.value.prompt, dialogue: newClip.value.dialogue || '',
      segment_id: newClip.value.segment_id || '',
    }
    const result = await props.api('/drama/episodes/' + props.episodeId + '/sound-plan/clips',
      'POST', payload)
    plan.value = result?.data ?? result
    addOpen.value = false
    newClip.value = { category: '配乐', name: '', start: 0, end: 2, prompt: '' }
    notice.value = '已新增声音片段'
  })
}

async function removeClip() {
  if (!selected.value) return
  if (!window.confirm(`删除声音片段「${selected.value.name}」？已采用的音频不会被删除。`)) return
  await run(async () => {
    const result = await props.api('/drama/episodes/' + props.episodeId +
      '/sound-plan/clips/' + selected.value!.id, 'DELETE')
    plan.value = result?.data ?? result
    selectedId.value = ''
    notice.value = '声音片段已删除'
  })
}

async function commit() {
  await run(async () => {
    const result = await props.api('/drama/episodes/' + props.episodeId + '/sound-plan/commit',
      'POST', {})
    plan.value = result?.data ?? result
    notice.value = '声音方案版本已提交'
  })
}

function generationLabel(status: string) {
  return ({ planned: '未生成', pending_generation: '待生成', queued: '排队中',
    preparing: '准备中', generating: '生成中', generated: '有候选音频',
    adopted: '已采用', failed: '生成失败', cancelled: '已取消' } as Record<string, string>)[status]
    || status || '未生成'
}
function hasCandidate(row: Row) { return !!row.candidate_media_key }
function audioUrl(row: Row) {
  const version = row.adopted_at || row.generated_at || ''
  return '/api/drama/episodes/' + props.episodeId + '/sound-plan/clips/' + row.id + '/audio'
    + (version ? '?v=' + encodeURIComponent(version) : '')
}

async function checkGeneration(ids: string[]) {
  if (!ids.length) { error.value = '请先勾选要生成的声音片段'; return }
  await run(async () => {
    const result = await props.api('/drama/episodes/' + props.episodeId +
      '/sound-plan/generation-preview', 'POST', { clip_ids: ids })
    preview.value = result?.data ?? result
    notice.value = '已检查可生成项'
  })
}

async function generate(ids: string[]) {
  if (!ids.length) { error.value = '请先勾选要生成的声音片段'; return }
  await run(async () => {
    if (ids.length === 1) {
      await props.api('/drama/episodes/' + props.episodeId + '/sound-plan/clips/' +
        ids[0] + '/generate', 'POST', {})
      notice.value = '已提交声音生成；完成后可在此试听候选音频'
    } else {
      const result = await props.api('/drama/episodes/' + props.episodeId +
        '/sound-plan/generate-batch', 'POST', { clip_ids: ids })
      const data = result?.data ?? result
      const skipped = data.skipped || []
      notice.value = '已提交 ' + (data.accepted || 0) + ' 条，跳过 ' + skipped.length + ' 条'
        + (skipped.length ? '：' + skipped[0].reason : '')
    }
    await load()
  })
}

async function applyCandidate() {
  if (!selected.value) return
  await run(async () => {
    const result = await props.api('/drama/episodes/' + props.episodeId +
      '/sound-plan/clips/' + selected.value!.id + '/apply', 'POST', {})
    plan.value = result?.data ?? result
    const row = clips.value.find(item => item.id === selected.value!.id)
    if (row) selectClip(row)
    notice.value = '已采用候选音频'
  })
}

function chooseEligible() {
  checked.value = clips.value
    .filter(clip => ['配乐', '环境底声', '后配音效'].includes(clip.category)
      && clip.status !== 'needs_check' && clip.status !== 'adopted'
      && !['queued', 'generating'].includes(clip.generation_status))
    .map(clip => clip.id)
}

function toggleCheck(id: string) {
  checked.value = checked.value.includes(id)
    ? checked.value.filter(item => item !== id) : [...checked.value, id]
}

watch(() => props.episodeId, () => { selectedId.value = ''; checked.value = []; preview.value = null; load() })
onMounted(load)
</script>

<template>
  <section class="sound" v-if="plan">
    <div class="sound-head">
      <div>
        <button class="quiet" @click="emit('back')">← 返回本集</button>
        <h2>本集声音设计</h2>
        <p class="muted">{{ episode?.title || ('第' + (episode?.no || '') + '集') }} · 两步完成：导演/分镜记意图，采用剪辑后统一编排时间</p>
      </div>
      <div class="sound-actions">
        <button :class="{ primary: plan.time_basis === 'estimate' }" @click="setBasis('estimate')">预计时间</button>
        <button :class="{ primary: plan.time_basis === 'timeline' }" @click="setBasis('timeline')">采用剪辑时间</button>
        <button class="primary" :disabled="busy" @click="commit">提交方案版本</button>
      </div>
    </div>
    <p v-if="error" class="error">{{ error }}</p>
    <p v-if="notice" class="notice">{{ notice }}</p>

    <div class="sound-status">
      <span>方案状态 <b>{{ ({ not_started: '未开始', intent_draft: '意图草稿', needs_timing: '待时间编排', arranged: '已编排', needs_check: '待核对' } as Row)[plan.status] || plan.status }}</b></span>
      <span>版本 v{{ plan.version_no || 0 }}</span>
      <span>总时长 {{ seconds(total / 1000) }}</span>
      <span>采用剪辑 {{ plan.timeline?.adopted || 0 }} 段</span>
      <span class="warn" v-if="plan.timeline_stale">剪辑依据已变化，受影响片段需核对旧秒数</span>
      <span class="tag" :class="{ warn: !plan.generation?.connected }">
        {{ plan.generation?.connected ? '音频工作流：' + plan.generation.workflow_name : '未登记音频工作流' }}
      </span>
      <span>单条上限 {{ plan.generation?.max_seconds || 150 }} 秒</span>
    </div>

    <div class="sound-timeline">
      <div class="sound-ruler">
        <span>00:00</span><span>{{ seconds(total / 2000) }}</span><span>{{ seconds(total / 1000) }}</span>
      </div>
      <div class="sound-segments">
        <span v-for="clip in (plan.timeline?.clips || [])" :key="clip.segment_id" class="sound-segment"
              :class="{ adopted: clip.adopted }" :style="{ flex: Math.max(1, clip.out - clip.in) }"
              :title="'第' + clip.segment_no + '段 ' + clip.in + '-' + clip.out + ' 秒'">
          {{ clip.segment_no }}<small>{{ clip.adopted ? '采用' : '未采用' }}</small>
        </span>
        <span v-if="!(plan.timeline?.clips || []).length" class="muted">还没有分镜段或采用剪辑。</span>
      </div>
    </div>

    <div class="sound-main">
      <div class="sound-tracks">
        <div class="sound-toolbar">
          <button class="primary" @click="addOpen = !addOpen">＋ 新增声音片段</button>
          <button @click="chooseEligible">选择可生成项</button>
          <button :disabled="busy || !checked.length" @click="checkGeneration(checked)">检查可生成</button>
          <button class="primary" :disabled="busy || !checked.length" @click="generate(checked)">生成所选</button>
          <button :disabled="busy" @click="load">刷新状态</button>
          <span class="muted">已选 {{ checked.length }} 条；同类声音可重叠，生成结果先作为候选音频</span>
        </div>
        <form v-if="addOpen" class="sound-add" @submit.prevent="addClip">
          <label>类别<select v-model="newClip.category">
            <option v-for="item in CATEGORIES" :key="item" :value="item">{{ item }}</option>
          </select></label>
          <label>名称<input v-model="newClip.name" placeholder="例如 主题音乐"></label>
          <label>开始（秒）<input v-model.number="newClip.start" type="number" min="0" step="0.1"></label>
          <label>结束（秒）<input v-model.number="newClip.end" type="number" min="0" step="0.1"></label>
          <label class="wide">提示词<input v-model="newClip.prompt" placeholder="配乐、环境底声或后配音效必填"></label>
          <label class="wide">逐字台词<input v-model="newClip.dialogue" placeholder="后配对白或旁白必填"></label>
          <button class="primary" type="submit" :disabled="busy">添加</button>
        </form>

        <div v-for="group in grouped" :key="group.track.id" class="sound-track">
          <div class="sound-trackhead">
            <strong>{{ group.track.name }}</strong>
            <small class="muted">{{ group.track.category || '未分类' }} · {{ group.rows.length }} 条</small>
          </div>
          <div class="sound-trackbody">
            <div class="sound-grid">
              <i v-for="n in 9" :key="n"></i>
            </div>
            <div v-for="row in group.rows" :key="row.id" class="sound-cliprow">
              <label class="sound-check"><input type="checkbox" :checked="checked.includes(row.id)" @change="toggleCheck(row.id)"></label>
              <button class="sound-bar" :class="{ active: selectedId === row.id, stale: row.status === 'needs_check' }"
                      :style="{ left: barLeft(row) + '%', width: barWidth(row) + '%', background: clipColor(row) }"
                      @click="selectClip(row)" :title="row.name + ' ' + timeLabel(row.start_ms) + '–' + timeLabel(row.end_ms)">
                <span>{{ row.name }}</span>
              </button>
              <span class="sound-range">{{ timeLabel(row.start_ms) }}–{{ timeLabel(row.end_ms) }} · {{ statusLabel(row.status) }} · {{ generationLabel(row.generation_status) }}</span>
            </div>
            <div v-if="!group.rows.length" class="sound-empty">还没有声音片段</div>
          </div>
        </div>
        <div v-if="!grouped.length" class="sound-empty">还没有声音轨；新增片段会自动建立对应轨。</div>
        <div class="sound-issues">
          <p v-for="item in issues.errors" :key="item.code + item.clip_id" class="error">阻止提交：{{ item.message }}</p>
          <p v-for="item in issues.warnings" :key="item.code + item.clip_id" class="warn">提示：{{ item.message }}</p>
          <p class="muted">重叠是允许的设计选择；背景声后期连续铺设，画内同步事件声保留视频原声、不派发独立生成。</p>
        </div>
      </div>

      <aside class="sound-detail">
        <template v-if="selected">
          <div class="sound-detailhead">
            <h3>{{ selected.name }}</h3>
            <span class="tag" :style="{ background: clipColor(selected) + '22', color: clipColor(selected) }">{{ selected.category }}</span>
          </div>
          <label>名称<input v-model="edit.name"></label>
          <label>用途 / 剧情说明<textarea v-model="edit.purpose" rows="2"></textarea></label>
          <label>剧情功能<textarea v-model="edit.story_function" rows="2"></textarea></label>
          <div class="sound-two">
            <label>开始（秒）<input v-model.number="edit.start" type="number" min="0" step="0.1"></label>
            <label>结束（秒）<input v-model.number="edit.end" type="number" min="0" step="0.1"></label>
          </div>
          <label>关联镜头<select v-model="edit.segment_id">
            <option value="">不指定</option>
            <option v-for="item in (plan.timeline?.clips || [])" :key="item.segment_id" :value="item.segment_id">第{{ item.segment_no }}段</option>
          </select></label>
          <label v-if="['后配对白', '旁白'].includes(edit.category)">说话人<input v-model="edit.speaker" placeholder="角色或旁白"></label>
          <label v-if="['后配对白', '旁白'].includes(edit.category)">逐字台词<textarea v-model="edit.dialogue" rows="3"></textarea></label>
          <label v-if="['后配对白', '旁白'].includes(edit.category)">表演要求<textarea v-model="edit.performance" rows="2"></textarea></label>
          <label v-if="edit.category !== '画内同步事件声'">生成提示词<textarea v-model="edit.prompt" rows="4"></textarea></label>
          <div class="sound-two">
            <label>目标时长（毫秒）<input v-model.number="edit.target_duration_ms" type="number" min="0"></label>
            <label>相对音量<input v-model.number="edit.volume" type="number" min="0" max="4" step="0.1"></label>
          </div>
          <div class="sound-two">
            <label>淡入（毫秒）<input v-model.number="edit.fade_in_ms" type="number" min="0"></label>
            <label>淡出（毫秒）<input v-model.number="edit.fade_out_ms" type="number" min="0"></label>
          </div>
          <label class="check"><input v-model="edit.loop" type="checkbox">允许循环铺满</label>
          <label>裁切/循环要求<input v-model="edit.trim" placeholder="例如 从 0:03 起循环"></label>
          <div v-if="selected.audio_prompt" class="sound-audio">
            <label>平台生成的音频提示词<textarea :value="selected.audio_prompt" rows="4" readonly></textarea></label>
          </div>
          <div v-if="selected.candidate_media_key || selected.adopted_media_key" class="sound-audio">
            <h4>音频试听</h4>
            <audio controls preload="none" :src="audioUrl(selected)"></audio>
            <small class="muted">
              生成状态 {{ generationLabel(selected.generation_status) }}
              <template v-if="selected.adopted_duration_ms"> · 已采用 {{ (selected.adopted_duration_ms / 1000).toFixed(1) }} 秒</template>
              <template v-else-if="selected.candidate_duration_ms"> · 候选 {{ (selected.candidate_duration_ms / 1000).toFixed(1) }} 秒</template>
            </small>
            <button v-if="selected.candidate_media_key" class="primary" :disabled="busy" @click="applyCandidate">采用候选音频</button>
          </div>
          <p v-if="selected.generation_error" class="error">{{ selected.generation_error }}</p>
          <div class="sound-actions">
            <button class="primary" :disabled="busy" @click="saveClip">保存本条</button>
            <button :disabled="busy || edit.category === '画内同步事件声'" @click="generate([selected.id])">生成本条</button>
            <button :disabled="busy" @click="removeClip">删除</button>
          </div>
          <p class="muted">修改只影响本条，不覆盖其他声音或已采用音频；生成结果先存为候选，手动采用后生效。</p>
        </template>
        <div v-else class="sound-empty">选择一条声音片段查看详情。</div>

        <div v-if="preview" class="sound-preview">
          <h3>生成检查 <span class="tag">{{ preview.connected ? '已接音频工作流' : '未登记音频工作流' }}</span></h3>
          <p class="muted">{{ preview.message }} · 可生成 {{ preview.eligible }} / {{ preview.total }} 条</p>
          <article v-for="item in preview.items" :key="item.clip_id">
            <b>{{ item.name }}</b>
            <small :class="{ warn: !item.eligible }">{{ item.eligible ? '可生成' : item.reason }}</small>
            <pre v-if="item.request">{{ JSON.stringify(item.request, null, 2) }}</pre>
          </article>
          <p class="muted">提交后进入声音队列；生成结果先作为候选音频，采用前不覆盖已采用音频。</p>
        </div>
      </aside>
    </div>
  </section>
  <section v-else class="sound"><p class="muted">正在读取声音方案…</p></section>
</template>

<style scoped>
.sound { display: flex; flex-direction: column; gap: 14px; }
.sound-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 14px; flex-wrap: wrap; }
.sound-head h2 { margin: 6px 0 4px; }
.sound-actions { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
.sound-actions button, .sound-toolbar button, .sound-detail button, .sound-add button { padding: 7px 12px; border: 1px solid #d5dbe3; border-radius: 7px; background: #fff; cursor: pointer; }
.sound-actions button.primary, .sound-toolbar button.primary, .sound-detail button.primary, .sound-add button.primary { background: #0f766e; color: #fff; border-color: #0f766e; }
.sound-status { display: flex; gap: 14px; flex-wrap: wrap; padding: 10px 12px; background: #f6f8fa; border-radius: 8px; font-size: 13px; }
.sound-status .warn { color: #9a5b00; }
.sound-status .tag, .tag { display: inline-block; padding: 2px 8px; border-radius: 999px; background: #eef1f5; color: #59636f; font-size: 12px; }
.sound-timeline { border: 1px solid #e2e7ee; border-radius: 9px; padding: 10px; background: #fff; }
.sound-ruler { display: flex; justify-content: space-between; color: #7b8794; font-size: 12px; margin-bottom: 6px; }
.sound-segments { display: flex; gap: 2px; min-height: 38px; }
.sound-segment { flex: 1; min-width: 34px; border-radius: 5px; background: #e8edf3; color: #5b6672; padding: 5px; font-size: 12px; display: flex; flex-direction: column; }
.sound-segment.adopted { background: #d9f3ee; color: #0b6b62; }
.sound-segment small { font-size: 10px; opacity: .8; }
.sound-main { display: grid; grid-template-columns: minmax(0, 1fr) 360px; gap: 16px; align-items: start; }
.sound-tracks, .sound-detail { display: flex; flex-direction: column; gap: 10px; }
.sound-toolbar { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.sound-add { display: grid; grid-template-columns: repeat(4, minmax(100px, 1fr)); gap: 8px; border: 1px dashed #cfd7e0; border-radius: 8px; padding: 12px; background: #fbfcfd; }
.sound-add label, .sound-detail label { display: flex; flex-direction: column; gap: 4px; font-size: 13px; color: #45525f; }
.sound-add label.wide { grid-column: span 2; }
.sound-add input, .sound-add select, .sound-detail input, .sound-detail select, .sound-detail textarea { padding: 7px 9px; border: 1px solid #d5dbe3; border-radius: 6px; font: inherit; }
.sound-track { border: 1px solid #e2e7ee; border-radius: 9px; background: #fff; padding: 10px; }
.sound-trackhead { display: flex; justify-content: space-between; margin-bottom: 6px; }
.sound-trackbody { position: relative; min-height: 46px; }
.sound-grid { position: absolute; inset: 0; display: grid; grid-template-columns: repeat(9, 1fr); pointer-events: none; }
.sound-grid i { border-left: 1px dashed #edf0f4; }
.sound-cliprow { position: relative; height: 34px; display: flex; align-items: center; gap: 6px; }
.sound-check { width: 18px; flex: none; }
.sound-bar { position: absolute; top: 4px; height: 26px; border: 0; border-radius: 5px; color: #fff; font-size: 12px; text-align: left; padding: 0 8px; overflow: hidden; white-space: nowrap; cursor: pointer; opacity: .9; }
.sound-bar.active { outline: 2px solid #0b1f2a; outline-offset: 1px; }
.sound-bar.stale { background-image: repeating-linear-gradient(45deg, rgba(255,255,255,.25) 0 4px, transparent 4px 8px) !important; }
.sound-range { margin-left: auto; color: #7b8794; font-size: 12px; position: relative; z-index: 1; background: #fff; padding-left: 4px; }
.sound-empty { padding: 18px; color: #8a96a3; font-size: 13px; border: 1px dashed #e2e7ee; border-radius: 8px; }
.sound-issues { display: flex; flex-direction: column; gap: 3px; font-size: 13px; }
.sound-detail { border: 1px solid #e2e7ee; border-radius: 9px; background: #fff; padding: 14px; }
.sound-detailhead { display: flex; justify-content: space-between; gap: 8px; align-items: center; }
.sound-detailhead h3 { margin: 0; }
.sound-two { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
.sound-preview { border-top: 1px solid #e6ebf1; padding-top: 10px; display: flex; flex-direction: column; gap: 8px; }
.sound-preview article { border: 1px solid #eceff3; border-radius: 7px; padding: 8px; display: flex; flex-direction: column; gap: 4px; }
.sound-preview pre { background: #f7f9fb; padding: 8px; border-radius: 6px; font-size: 11px; overflow: auto; max-height: 180px; }
.sound-audio { display: flex; flex-direction: column; gap: 6px; border-top: 1px solid #e6ebf1; padding-top: 10px; }
.sound-audio h4 { margin: 0; }
.sound-audio audio { width: 100%; }
.error { color: #b42318; }
.warn { color: #9a5b00; }
.notice { color: #0b6b62; }
.muted { color: #77838f; font-size: 13px; }
@media (max-width: 1000px) { .sound-main { grid-template-columns: 1fr; } .sound-add { grid-template-columns: 1fr 1fr; } }
</style>
