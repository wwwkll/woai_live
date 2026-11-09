<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import type { Api, Row } from './api'

const props = defineProps<{ api: Api, episodeId: string }>()
const api = props.api

// ---- 状态声明（keep all refs/lets declared before any watch/immediate callback runs）
const view = ref<Row | null>(null)
const loading = ref(false), busy = ref(false), error = ref(''), notice = ref('')
const revision = ref(0), initialized = ref(false)
const tracks = ref<Row[]>([]), items = ref<Row[]>([])
const selectedId = ref('')
const pps = ref(24)                      // 每秒像素，横向缩放
const playhead = ref(0)                  // 播放头（秒）
const playing = ref(false)
const subtitleOn = ref(true)
const snapEnabled = ref(true)
const undoStack: Row[] = [], redoStackRaw: Row[] = []
const videoEl = ref<HTMLVideoElement | null>(null)
const audioPool = new Map<string, HTMLAudioElement>()
type HistoryRow = { tracks: Row[], items: Row[] }
let saveTimer = 0, rafTimer = 0, lastTs = 0, loadedItemId = ''
let drag: { mode: 'move' | 'in' | 'out', item: Row, startX: number, orig: Row } | null = null
let altKey = false
const uid = () => Math.random().toString(16).slice(2, 10)

// ---- 计算属性
const duration = computed(() => Math.max(
  30, ...items.value.map(item => item.position + (item.out - item.in) / (item.speed || 1))))
const timelineWidth = computed(() => Math.ceil(duration.value * pps.value))
const videoTracks = computed(() => tracks.value.filter(t => t.type === 'video'))
const audioTracksList = computed(() => tracks.value.filter(t => t.type === 'audio'))
const subtitleTrack = computed(() => tracks.value.find(t => t.type === 'subtitle'))
const audioItemsBy = (track: string) => items.value.filter(i => i.track_id === track)
const videoItems = computed(() => items.value.filter(i => i.track_id === trackId('video')))
const subtitleItems = computed(() => {
  const track = subtitleTrack.value
  return track ? items.value.filter(i => i.track_id === track.id) : []
})
function trackId(type: string) { return tracks.value.find(t => t.type === type)?.id || `${type}-1` }
const selected = computed(() => items.value.find(i => i.id === selectedId.value) || null)
const summary = computed(() => view.value?.summary || {})
const subtitleAt = (item: Row) => item.position + (item.duration || span(item))
const activeSubtitle = computed(() => {
  if (!subtitleOn.value) return ''
  const row = subtitleItems.value.find(i => playhead.value >= i.position
    && playhead.value <= subtitleAt(i))
  return row?.text || ''
})
const timelineSpan = (item: Row) => (item.out - item.in) / (item.speed || 1)
const activeVideoItem = computed(() => videoItems.value.find(i =>
  playhead.value >= i.position && playhead.value < i.position + timelineSpan(i)) || null)

// ---- 工具函数
function unwrap(result: Row) { return result?.data ?? result }
function span(item: Row) { return item.out - item.in }
async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''; notice.value = ''
  try { await action() } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
  } finally { busy.value = false }
}

async function load() {
  if (!props.episodeId) { view.value = null; return }
  loading.value = true
  try {
    const data = unwrap(await api(`/drama/episodes/${props.episodeId}/edit-timeline`)) as Row
    view.value = data
    revision.value = data.revision
    initialized.value = data.initialized
    tracks.value = data.tracks || []
    items.value = data.items || []
    undoStack.length = 0; redoStackRaw.length = 0
    notice.value = (data.notices || []).join('；')
    if (data.initialized) void fitZoom()
  } catch (e) { error.value = e instanceof Error ? e.message : String(e) }
  finally { loading.value = false }
}

// watch 必须放在所有被引用变量初始化之后
watch(() => props.episodeId, () => {
  view.value = null
  selectedId.value = ''
  playhead.value = 0
  stopPlay()
  void load()
}, { immediate: true })

// ------------------------------------------------------------- 初始化与同步

async function initialize() {
  const plan = unwrap(await api(`/drama/episodes/${props.episodeId}/edit-timeline/initialize`, 'POST'))
  const summaryText = `将带入 ${plan.segments} 个分镜视频（其中 ${plan.videos} 已有素材），`
    + `${plan.audios} 条规划音频，共 ${plan.placeholders} 个占位。`
  const resetText = plan.reset ? '\n\n注意：本集已有剪辑时间线，重新初始化会丢失当前剪辑！' : ''
  if (!window.confirm(summaryText + resetText + '\n\n确认执行？')) {
    notice.value = plan.reset ? '初始化未执行（需要确认重置）' : '已取消'
    return
  }
  await run(async () => {
    const data = unwrap(await api(
      `/drama/episodes/${props.episodeId}/edit-timeline/initialize`, 'POST', { confirm: true }))
    revision.value = data.revision
    tracks.value = data.tracks || []; items.value = data.items || []
    initialized.value = true
    undoStack.length = 0; redoStackRaw.length = 0
    notice.value = '时间线已初始化'
    await fitZoom()
  })
}

async function sync() {
  await run(async () => {
    const data = unwrap(await api(`/drama/episodes/${props.episodeId}/edit-timeline/sync`, 'POST'))
    revision.value = data.revision
    tracks.value = data.tracks || []; items.value = data.items || []
    undoStack.length = 0; redoStackRaw.length = 0
    notice.value = data.notices?.length
      ? data.notices.join('；') : '时间线已核对，没有需要调整的内容'
  })
}

// ------------------------------------------------------------- 撤销重做与保存

function snapshot(): HistoryRow {
  return { tracks: JSON.parse(JSON.stringify(tracks.value)),
    items: JSON.parse(JSON.stringify(items.value)) }
}
function remember() {
  undoStack.push(snapshot())
  if (undoStack.length > 60) undoStack.shift()
  redoStackRaw.length = 0
  scheduleSave()
}
function undo() {
  if (!undoStack.length || busy.value) return
  redoStackRaw.push(snapshot())
  const state = undoStack.pop() as HistoryRow
  tracks.value = state.tracks; items.value = state.items
  scheduleSave()
}
function redo() {
  if (!redoStackRaw.length || busy.value) return
  undoStack.push(snapshot())
  const state = redoStackRaw.pop() as HistoryRow
  tracks.value = state.tracks; items.value = state.items
  scheduleSave()
}

function scheduleSave() {
  window.clearTimeout(saveTimer)
  saveTimer = window.setTimeout(() => void save(), 900)
}
async function save() {
  window.clearTimeout(saveTimer)
  await run(async () => {
    const data = unwrap(await api(`/drama/episodes/${props.episodeId}/edit-timeline`, 'PUT',
      { revision: revision.value, tracks: tracks.value, items: items.value }))
    revision.value = data.revision
    if (data.notices?.length) notice.value = data.notices.join('；')
  })
}

// ------------------------------------------------------------- 编辑操作

function snapTo(value: number, skipIds: string[] = []): number {
  if (!snapEnabled.value || altKey) return value
  const threshold = 8 / pps.value
  const targets = [0, playhead.value]
    .concat(items.value.filter(item => !skipIds.includes(item.id))
      .flatMap(item => [item.position, item.position + timelineSpan(item)]))
  const near = targets.filter(x => x != null && Math.abs(x - value) <= threshold)
  return near.length ? Math.min(...near) : value
}
function select(item: Row) { selectedId.value = item.id }
function update(item: Row, patch: Row) { Object.assign(item, patch); scheduleSave() }
function selectedNumber(prop: string, value: unknown) {
  const item = selected.value
  if (!item) return
  remember()
  update(item, { [prop]: value })
}
function setTransform(prop: string, value: number) {
  const item = selected.value
  if (!item) return
  remember()
  const transform = JSON.parse(JSON.stringify(item.transform || {}))
  transform[prop] = value
  update(item, { transform })
}
function addKeyframe(prop: string) {
  const item = selected.value
  if (!item) return
  remember()
  const keyframes: Row[] = JSON.parse(JSON.stringify(item.keyframes || []))
  const transform = item.transform || {}
  keyframes.push({
    prop,
    time: Math.max(0, playhead.value - (item.position || 0)),
    value: prop === 'alpha' ? (transform.alpha ?? 1) : (transform.scale ?? 1),
  })
  update(item, { keyframes })
}
function clearKeyframes() {
  const item = selected.value
  if (!item) return
  remember()
  update(item, { keyframes: [] })
}

function splitAtPlayhead() {
  const item = selected.value
  const cut = item ? playhead.value : null
  if (!item || cut == null) { notice.value = '先选中要切分的条目'; return }
  const start = item.position, end = item.position + timelineSpan(item)
  if (!(cut > start + 0.05 && cut < end - 0.05)) { notice.value = '播放头不在该条目内部'; return }
  remember()
  const leftSpan = (cut - start) * (item.speed || 1)
  const right = { ...JSON.parse(JSON.stringify(item)), id: uid(),
    position: cut, in: item.in + leftSpan, fade_in: 0 }
  item.out = item.in + leftSpan
  items.value.push(right); selectedId.value = right.id
  scheduleSave()
  notice.value = '已在播放头处切分（不回写分镜段）'
}

function removeItem() {
  const item = selected.value
  if (!item) { notice.value = '先选中一个条目'; return }
  remember()
  items.value = items.value.filter(i => i.id !== item.id)
  selectedId.value = ''
  scheduleSave()
}

function createAudioTrack() {
  if (audioTracksList.value.length >= 8
      && !window.confirm('音频轨已超过建议上限 8 条，可能影响性能。仍要新建？')) return
  remember()
  tracks.value.push({ id: 'audio-' + uid(), type: 'audio',
    name: `音频轨 ${audioTracksList.value.length + 1}`,
    volume: 1, muted: false, order: tracks.value.length })
  scheduleSave()
}
function renameTrack(track: Row) {
  const name = window.prompt('音轨名称', track.name)
  if (name == null) return
  remember(); track.name = name; scheduleSave()
}
function deleteTrack(track: Row) {
  if (audioItemsBy(track.id).length) { notice.value = '音轨上还有条目，先删除或移动它们'; return }
  remember()
  tracks.value = tracks.value.filter(t => t.id !== track.id)
  scheduleSave()
}

function onSrtChange(event: Event) {
  const input = event.target as HTMLInputElement
  importSrt(input.files)
  input.value = ''
}
function importSrt(files: FileList | null) {
  const file = files?.[0]
  if (!file) return
  const reader = new FileReader()
  reader.onload = () => {
    const text = String(reader.result || '')
    const rows: Row[] = []
    for (const block of text.replace(/\r/g, '').split(/\n\n+/)) {
      const lines = block.split('\n').filter(Boolean)
      const timeLine = lines.find(line => line.includes('-->'))
      if (!timeLine) continue
      const [from, to] = timeLine.split('-->')
      rows.push({ id: uid(), track_id: trackId('subtitle'), kind: 'subtitle',
        text: lines.filter(line => !line.includes('-->') && !/^\d+$/.test(line)).join('\n'),
        position: srtClock(from), duration: Math.max(0.2, srtClock(to) - srtClock(from)) })
    }
    if (!rows.length) { error.value = '没有识别到 SRT 字幕'; return }
    remember()
    items.value = items.value.filter(i => i.track_id !== trackId('subtitle')).concat(rows)
    scheduleSave()
    notice.value = `已导入 ${rows.length} 条字幕`
  }
  reader.readAsText(file, 'utf-8')
}
function srtClock(value: string) {
  const [h, m, s] = value.trim().split(':')
  return Number(h) * 3600 + Number(m) * 60 + Number(String(s).replace(',', '.'))
}
function exportSrt() {
  const rows = subtitleItems.value.slice().sort((a, b) => a.position - b.position)
  const body = rows.map((row, index) =>
    `${index + 1}\n${srtFormat(row.position)} --> ${srtFormat(subtitleAt(row))}\n${row.text}\n`).join('\n')
  const url = URL.createObjectURL(new Blob([body], { type: 'text/plain;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url; link.download = 'episode.srt'; link.click()
  URL.revokeObjectURL(url)
}
function srtFormat(seconds: number) {
  const ms = Math.round(seconds * 1000)
  const h = String(Math.floor(ms / 3600000)).padStart(2, '0')
  const m = String(Math.floor(ms % 3600000 / 60000)).padStart(2, '0')
  const s = String(Math.floor(ms % 60000 / 1000)).padStart(2, '0')
  return `${h}:${m}:${s},${String(ms % 1000).padStart(3, '0')}`
}

// ------------------------------------------------------------- 拖拽（磁性吸附）

function startDrag(event: MouseEvent, item: Row, mode: 'move' | 'in' | 'out') {
  remember()
  drag = { mode, item, startX: event.clientX, orig: { ...item } }
}
function onMouseMove(event: MouseEvent) {
  if (!drag) return
  const delta = (event.clientX - drag.startX) / pps.value
  const item = drag.item, orig = drag.orig
  if (drag.mode === 'move') {
    item.position = Math.max(0, snapTo(orig.position + delta, [item.id]))
  } else if (drag.mode === 'in') {
    item.in = Math.min(Math.max(0, snapTo(orig.in + delta)), item.out - 0.2)
  } else {
    item.out = Math.max(snapTo(orig.out + delta), item.in + 0.2)
  }
  scheduleSave()
}
function endDrag() { if (drag) { drag = null; scheduleSave() } }
function onAltDown(event: KeyboardEvent) { if (event.key === 'Alt') altKey = true }
function onAltUp(event: KeyboardEvent) { if (event.key === 'Alt') altKey = false }
document.addEventListener('mousemove', onMouseMove)
document.addEventListener('mouseup', endDrag)
document.addEventListener('keydown', onAltDown)
document.addEventListener('keyup', onAltUp)
onBeforeUnmount(() => {
  document.removeEventListener('mousemove', onMouseMove)
  document.removeEventListener('mouseup', endDrag)
  document.removeEventListener('keydown', onAltDown)
  document.removeEventListener('keyup', onAltUp)
  stopPlay()
})

// ------------------------------------------------------------- 播放头与预览

function seek(event: MouseEvent) {
  playhead.value = Math.max(0, (event.clientX - (event.currentTarget as HTMLElement)
    .getBoundingClientRect().left) / pps.value)
  if (playing.value) refreshVideoSource()
}
async function fitZoom() {
  await new Promise(resolve => setTimeout(resolve))
  const lane = document.querySelector('.edit-console .timeline') as HTMLElement | null
  if (lane?.clientWidth) pps.value = Math.max(6, Math.min(40, lane.clientWidth / duration.value))
}
function seekPlayheadRow(item: Row) {
  playhead.value = item.position
  if (playing.value) refreshVideoSource()
}

function stopPlay() {
  playing.value = false
  window.cancelAnimationFrame(rafTimer)
  videoEl.value?.pause()
  audioPool.forEach(audio => { audio.pause() })
}
function togglePlay() {
  if (playing.value) { stopPlay(); return }
  startPlay()
}
function startPlay() {
  if (!videoItems.value.length) { notice.value = '时间线上没有视频条目'; return }
  playing.value = true
  lastTs = performance.now()
  refreshVideoSource()
  rafTimer = window.requestAnimationFrame(tick)
}
function refreshVideoSource() {
  const v = videoEl.value
  const item = activeVideoItem.value
  if (loadedItemId === (item?.id || '')) return
  loadedItemId = item?.id || ''
  if (!v) return
  if (!item || !item.preview_url) {
    v.pause(); v.removeAttribute('src'); v.load()
    return
  }
  v.src = item.preview_url
  v.playbackRate = clampSpeed(item.speed)
  v.volume = clampVolume(item.muted ? 0 : item.volume)
  const target = item.in + (playhead.value - item.position) * (item.speed || 1)
  v.currentTime = Math.max(0, target)
  void v.play().catch(() => {})
}
function clampSpeed(speed?: number) { return Math.max(0.1, Math.min(4, speed || 1)) }
function clampVolume(volume?: number) { return Math.max(0, Math.min(1, volume ?? 1)) }

function tick(ts: number) {
  if (!playing.value) return
  const item = activeVideoItem.value
  const v = videoEl.value
  if (item && v && loadedItemId === item.id && !v.paused) {
    const wall = item.position + (v.currentTime - item.in) / (item.speed || 1)
    if (Math.abs(wall - playhead.value) < 1) playhead.value = Math.max(0, wall)
    else playhead.value += (ts - lastTs) / 1000
  } else {
    playhead.value += (ts - lastTs) / 1000
  }
  lastTs = ts
  if (playhead.value >= duration.value) { stopPlay(); return }
  refreshVideoSource()
  syncAudio()
  rafTimer = window.requestAnimationFrame(tick)
}

function trackOf(trackId: string): Row | undefined {
  return tracks.value.find(track => track.id === trackId)
}
function syncAudio() {
  const seen: string[] = []
  for (const item of items.value) {
    if (item.kind !== 'audio' || !item.preview_url) continue
    const start = item.position, spanT = timelineSpan(item)
    const active = playing.value && playhead.value >= start && playhead.value < start + spanT
    if (!active) {
      const idle = audioPool.get(item.id)
      if (idle && !idle.paused) idle.pause()
      continue
    }
    seen.push(item.id)
    let audio = audioPool.get(item.id)
    if (!audio || !audio.src.endsWith(item.preview_url)) {
      audio?.pause()
      audio = new Audio(item.preview_url)
      audioPool.set(item.id, audio)
    }
    audio.playbackRate = clampSpeed(item.speed)
    const track = trackOf(item.track_id)
    audio.volume = clampVolume((item.muted || track?.muted) ? 0 : (item.volume ?? 1) * (track?.volume ?? 1))
    const target = item.in + (playhead.value - start) * (item.speed || 1)
    if (Math.abs(audio.currentTime - target) > 0.3) {
      try { audio.currentTime = Math.max(0, target) } catch { /* 未加载时暂不定位 */ }
    }
    if (audio.paused) void audio.play().catch(() => {})
  }
  audioPool.forEach((audio, id) => {
    if (!seen.includes(id) && !audio.paused) { audio.pause() }
    if (!seen.includes(id) && playing.value) audioPool.delete(id)
  })
}

// ------------------------------------------------------------- 导出

const exportResult = ref<Row | null>(null)
async function doExport(target: 'jianying' | 'package' | 'mp4') {
  await run(async () => {
    const result = unwrap(await api(`/drama/episodes/${props.episodeId}/edit-export`, 'POST',
      { target }))
    exportResult.value = result
    notice.value = target === 'jianying' ? '已生成剪映草稿（含通用包清单）'
      : target === 'mp4' ? 'MP4 已渲染完成' : '通用导出包已生成'
  })
}
function confirmExport(target: 'jianying' | 'package' | 'mp4') {
  const missing = items.value.filter(item => item.placeholder)
  const text = missing.length
    ? `有 ${missing.length} 个占位尚未生成（${missing.map(i => i.label || i.id).join('、')}）。占位不会写入导出。仍要导出？`
    : '确认导出？'
  if (!window.confirm(text)) { notice.value = '已取消导出'; return }
  void doExport(target)
}
function downloadExport() {
  if (exportResult.value?.download) window.open(exportResult.value.download, '_blank')
}
</script>

<template>
  <section class="edit-console">
    <p v-if="error" class="drama-error">{{ error }}</p>
    <p v-if="notice" class="drama-notice">{{ notice }}</p>

    <div v-if="!initialized" class="drama-empty">
      <p>本集还没有初始化剪辑时间线。</p>
      <button class="btn-primary" :disabled="busy || !episodeId"
              @click="initialize">初始化时间线</button>
      <p class="muted">初始化会带入本集全部分镜视频与规划音频，缺失用占位保留时间结构。</p>
    </div>

    <template v-else>
      <div class="edit-head">
        <div>
          <h3>{{ view?.title || '剧情剪辑' }}</h3>
          <p class="muted">视频 {{ summary.videos }} · 音频 {{ summary.audios }} · 字幕 {{ summary.subtitles }}
            · 占位 {{ summary.placeholders }}</p>
        </div>
        <div class="drama-inline wrap">
          <button :disabled="busy" @click="initialize">重新初始化（重置）</button>
          <button :disabled="busy" @click="sync">增量同步</button>
          <button :disabled="busy || !undoStack.length" @click="undo">撤销</button>
          <button :disabled="busy || !redoStackRaw.length" @click="redo">重做</button>
          <button :disabled="busy" @click="save">保存</button>
          <button class="btn-primary" :disabled="busy" @click="confirmExport('jianying')">导出剪映草稿</button>
          <button :disabled="busy" @click="confirmExport('package')">导出通用包</button>
          <button :disabled="busy" @click="confirmExport('mp4')">导出 MP4</button>
        </div>
      </div>

      <div v-if="exportResult" class="readbox">
        <span>导出完成：{{ exportResult.items ?? 'MP4' }}
          <button v-if="exportResult.download" @click="downloadExport">下载</button></span>
        <div v-for="(item, index) in exportResult.missing || []" :key="index" class="muted">
          {{ item.label }}：{{ item.reason }}
        </div>
      </div>

      <div class="player-row">
        <video ref="videoEl" playsinline></video>
        <div class="stage-empty" v-if="!playing && !activeVideoItem?.preview_url">
          {{ playhead.toFixed(1) }} 秒：{{ activeVideoItem?.label || '黑场' }}
        </div>
        <div v-if="subtitleOn && activeSubtitle" class="player-caption">{{ activeSubtitle }}</div>
        <button class="playbtn" @click="togglePlay">{{ playing ? '暂停' : '播放' }}</button>
        <span class="muted" style="position:absolute;right:10px;bottom:14px;color:#a9d9cd;font-size:11px">
          {{ playhead.toFixed(1) }}s</span>
      </div>

      <div class="edit-toolbar">
        <label class="muted">缩放
          <input type="range" min="6" max="120" v-model.number="pps" /></label>
        <label class="check"><input type="checkbox" v-model="snapEnabled"> 磁性吸附</label>
        <label class="check"><input type="checkbox" v-model="subtitleOn"> 字幕</label>
        <button :disabled="busy" @click="splitAtPlayhead">在播放头切分</button>
        <button :disabled="busy" @click="removeItem">删除条目</button>
        <button :disabled="busy" @click="createAudioTrack">新建音轨</button>
        <button :disabled="busy" @click="exportSrt">导出 SRT</button>
        <label class="import-btn">导入 SRT<input type="file" accept=".srt" @change="onSrtChange" /></label>
        <span class="muted">拖动条目移动；按住 Alt 临时关闭吸附</span>
      </div>

      <div class="timeline" @mousedown="seek">
        <div class="playhead-line" :style="{ left: `${playhead * pps}px` }"></div>
        <div class="track-row" v-for="track in videoTracks" :key="track.id">
          <span class="trackname">{{ track.name }}</span>
          <div class="lane" :style="{ width: `${timelineWidth}px` }">
            <div v-for="item in videoItems" :key="item.id"
                 class="clip video" :class="{ active: selectedId === item.id, placeholder: item.placeholder }"
                 :style="{ left: `${item.position * pps}px`, width: `${Math.max(8, timelineSpan(item) * pps)}px` }"
                 @mousedown.stop="select(item); startDrag($event, item, 'move'); seekPlayheadRow(item)">
              <span class="handle left" @mousedown.stop="select(item); startDrag($event, item, 'in')"></span>
              <span class="clipname">{{ item.label || item.id }}</span><br />
              <small>{{ item.placeholder ? '视频未生成' : `${span(item).toFixed(2)}s` }}</small>
              <span class="handle right" @mousedown.stop="select(item); startDrag($event, item, 'out')"></span>
            </div>
          </div>
        </div>
        <div class="track-row" v-for="track in audioTracksList" :key="track.id">
          <span class="trackname editable" @click="renameTrack(track)" :title="track.name">{{ track.name }} ✎</span>
          <div class="lane" :style="{ width: `${timelineWidth}px` }">
            <div v-for="item in audioItemsBy(track.id)" :key="item.id" class="clip audio"
                 :class="{ active: selectedId === item.id, placeholder: item.placeholder }"
                 :style="{ left: `${item.position * pps}px`, width: `${Math.max(8, timelineSpan(item) * pps)}px` }"
                 @mousedown.stop="select(item); startDrag($event, item, 'move'); seekPlayheadRow(item)">
              <span class="handle left" @mousedown.stop="select(item); startDrag($event, item, 'in')"></span>
              <span class="clipname">{{ item.label || item.id }}</span>
              <span class="handle right" @mousedown.stop="select(item); startDrag($event, item, 'out')"></span>
            </div>
          </div>
          <button class="quiet tiny" v-if="!audioItemsBy(track.id).length"
                  @click.stop="deleteTrack(track)">删除空音轨</button>
        </div>
        <div class="track-row" v-for="track in [subtitleTrack].filter(Boolean)" :key="track!.id">
          <span class="trackname">{{ track!.name }}</span>
          <div class="lane" :style="{ width: `${timelineWidth}px` }">
            <div v-for="item in items.filter(i => i.track_id === track!.id)" :key="item.id" class="clip sub"
                 :class="{ active: selectedId === item.id }"
                 :style="{ left: `${item.position * pps}px`, width: `${Math.max(8, (item.duration || 1) * pps)}px` }"
                 @mousedown.stop="select(item); seekPlayheadRow(item)">
              {{ item.text }}
            </div>
          </div>
        </div>
      </div>

      <div v-if="selected" class="attr-panel">
        <h4>条目属性{{ selected.label ? ` · ${selected.label}` : '' }}</h4>
        <div class="attr-grid">
          <label>起点（秒）<input type="number" step="0.1" min="0" :value="selected.position"
                                 @change="remember(); selectedNumber('position', Number(($event.target as HTMLInputElement).value))" /></label>
          <label>入点（素材内）<input type="number" step="0.1" min="0" :value="selected.in"
                                    @change="remember(); selectedNumber('in', Number(($event.target as HTMLInputElement).value))" /></label>
          <label>出点（素材内）<input type="number" step="0.1" :value="selected.out"
                                    @change="remember(); selectedNumber('out', Number(($event.target as HTMLInputElement).value))" /></label>
          <label>音量（0～2）<input type="number" step="0.1" min="0" max="2" :value="selected.volume"
                                   @change="remember(); selectedNumber('volume', Number(($event.target as HTMLInputElement).value))" /></label>
          <label class="check"><input type="checkbox" :checked="selected.muted"
                                      @change="remember(); selectedNumber('muted', ($event.target as HTMLInputElement).checked)"> 静音</label>
          <label>变速（0.1～10）<input type="number" step="0.1" min="0.1" max="10" :value="selected.speed"
                                      @change="remember(); selectedNumber('speed', Number(($event.target as HTMLInputElement).value))" /></label>
          <label>淡入（秒）<input type="number" step="0.1" min="0" :value="selected.fade_in"
                                 @change="remember(); selectedNumber('fade_in', Number(($event.target as HTMLInputElement).value))" /></label>
          <label>淡出（秒）<input type="number" step="0.1" min="0" :value="selected.fade_out"
                                 @change="remember(); selectedNumber('fade_out', Number(($event.target as HTMLInputElement).value))" /></label>
          <label>透明度（0～1）<input type="number" step="0.1" min="0" max="1"
                                     :value="selected.transform?.alpha ?? 1"
                                     @change="setTransform('alpha', Number(($event.target as HTMLInputElement).value))" /></label>
          <label>缩放<input type="number" step="0.1" min="0.1" max="5"
                            :value="selected.transform?.scale ?? 1"
                            @change="setTransform('scale', Number(($event.target as HTMLInputElement).value))" /></label>
          <label>位置X<input type="number" step="0.05" :value="selected.transform?.x ?? 0"
                             @change="setTransform('x', Number(($event.target as HTMLInputElement).value))" /></label>
          <label>位置Y<input type="number" step="0.05" :value="selected.transform?.y ?? 0"
                             @change="setTransform('y', Number(($event.target as HTMLInputElement).value))" /></label>
          <label>旋转（度）<input type="number" step="1" :value="selected.transform?.rotation ?? 0"
                                 @change="setTransform('rotation', Number(($event.target as HTMLInputElement).value))" /></label>
        </div>
        <div class="muted tiny-note">
          {{ selected.placeholder ? '这是一个占位，素材生成后会自动就位。' : '' }}
          关键帧（{{ (selected.keyframes || []).length }} 个）：
          <span v-for="(kf, index) in selected.keyframes || []" :key="index" class="muted">
            {{ kf.prop }}@{{ ((kf.time || 0) + (selected.position || 0)).toFixed(2) }}s={{ kf.value }}
          </span>
          <button class="quiet tiny" :disabled="busy" @click="addKeyframe('alpha')">加透明度关键帧</button>
          <button class="quiet tiny" :disabled="busy" @click="addKeyframe('scale')">加缩放关键帧</button>
          <button class="quiet tiny" :disabled="busy" @click="clearKeyframes">清除关键帧</button>
          <div>转场到下一片段：<input v-model="selected.transition" placeholder="名称可空" size="14"
                @change="remember(); scheduleSave()" />
            时长（秒）<input type="number" step="0.1" min="0" max="5" v-model="selected.transition_duration" style="width:70px"
                    @change="remember(); scheduleSave()" /></div>
        </div>
      </div>
    </template>
  </section>
</template>

<style scoped>
.edit-console{display:grid;gap:12px}
.edit-head{display:flex;justify-content:space-between;gap:12px;align-items:flex-start;flex-wrap:wrap}
.edit-head h3{margin:0 0 4px}
.drama-inline.wrap{flex-wrap:wrap}
.drama-empty{display:grid;gap:8px;justify-items:center;padding:40px 0}
.btn-primary{background:#197a70;color:#fff;border:1px solid #197a70;border-radius:7px;padding:7px 14px;cursor:pointer}
.player-row{position:relative;height:230px;background:#0d2422;border-radius:10px;overflow:hidden}
.player-row video{width:100%;height:100%;object-fit:contain;background:#000}
.stage-empty{position:absolute;top:8px;left:12px;color:#9fc8bd;font-size:12px}
.player-caption{position:absolute;left:0;right:0;bottom:26px;text-align:center;color:#fff;font-size:14px;text-shadow:0 1px 3px #000}
.playbtn{position:absolute;left:12px;bottom:12px;border-radius:6px;border:1px solid #4e8d84;background:#123c37;color:#d9f3ec;cursor:pointer;padding:6px 12px}
.edit-toolbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;font-size:12px;color:#71888a}
.edit-toolbar button,.quiet{border:1px solid #d5e0df;background:#fff;border-radius:6px;padding:5px 10px;cursor:pointer;font-size:12px}
.import-btn{border:1px dashed #b8cdc9;border-radius:6px;padding:4px 10px;cursor:pointer}
.import-btn input{display:none}
.timeline{position:relative;background:#f8fbfa;border:1px solid #e2ecec;border-radius:8px;padding:10px 12px;overflow-x:auto}
.playhead-line{position:absolute;top:8px;bottom:8px;width:1px;background:#d7685a;pointer-events:none;z-index:2}
.track-row{display:flex;align-items:center;gap:8px;margin-bottom:8px}
.trackname{width:96px;font-size:11px;color:#6f8a8e;flex-shrink:0}
.trackname.editable{cursor:pointer}
.lane{position:relative;height:44px;background:#eef4f3;border-radius:5px;flex-shrink:0}
.clip{position:absolute;top:3px;bottom:3px;border-radius:4px;font-size:10px;color:#fff;padding:3px 6px;overflow:hidden;cursor:pointer;line-height:1.4}
.clip.video{background:linear-gradient(135deg,#315f5d,#4b8c7c)}
.clip.audio{background:#5f5480}
.clip.sub{background:#37686f;height:30px;top:8px;bottom:auto}
.clip.active{outline:2px solid #d7685a}
.clip.placeholder{background:repeating-linear-gradient(45deg,#32404a,#32404a 6px,#3d4c58 6px,#3d4c58 12px)}
.clipname{white-space:nowrap;overflow:hidden;display:inline-block;max-width:100%}
.handle{position:absolute;top:0;bottom:0;width:7px;cursor:ew-resize}
.handle.left{left:0}.handle.right{right:0}
.quiet.tiny{font-size:11px;padding:3px 7px;margin-left:6px}
.attr-panel{border:1px solid #e0e8e8;border-radius:9px;background:#fff;padding:14px}
.attr-panel h4{margin:0 0 8px}
.attr-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:8px}
.attr-grid label{display:grid;font-size:11px;color:#627b81;gap:3px}
.attr-grid input{border:1px solid #e0e8e8;border-radius:6px;padding:5px 7px;font:inherit}
.tiny-note{font-size:11px;line-height:1.8}
.tiny-note button{margin:0 4px}
</style>
