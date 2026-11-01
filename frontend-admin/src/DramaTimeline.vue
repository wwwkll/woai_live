<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { Api, Row } from './api'

const props = defineProps<{ api: Api, episodeId: string }>()
const emit = defineEmits<{ (e: 'second-pass'): void }>()

const timeline = ref<Row | null>(null)
const loading = ref(false), busy = ref(false), error = ref(''), notice = ref('')
const selectedIndex = ref(0)
const previewing = ref(false), previewIndex = ref(-1)
const video = ref<HTMLVideoElement | null>(null)
const exportResult = ref<Row | null>(null)
const clips = computed<Row[]>(() => timeline.value?.clips || [])
const currentClip = computed<Row | null>(() => {
  if (previewing.value && previewIndex.value >= 0) return clips.value[previewIndex.value] || null
  return clips.value[selectedIndex.value] || clips.value[0] || null
})
const currentIndex = computed(() => previewing.value ? previewIndex.value : selectedIndex.value)
const missingCount = computed(() => clips.value.filter(clip => !clip.available).length)
const unadoptedCount = computed(() => clips.value.filter(clip => clip.available && !clip.adopted).length)
const unsecondpassed = computed(() => clips.value.filter(clip =>
  clip.stage === 'pass1' && !(clip.candidates || []).some((item: Row) => item.stage === 'pass2')))
const episodeLabel = computed(() => {
  const episode = timeline.value?.episode
  return episode ? `第${String(episode.no).padStart(2, '0')}集 · ${episode.title || ''}` : '剪辑时间线'
})

function unwrap(result: Row) { return result?.data ?? result }
function stageLabel(stage: string) {
  return stage === 'pass2' ? '二采' : stage === 'pass1' ? '一采' : '无视频'
}

async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''; notice.value = ''
  try { await action() } catch (e) { error.value = e instanceof Error ? e.message : String(e) }
  finally { busy.value = false }
}

async function load() {
  if (!props.episodeId) { timeline.value = null; return }
  loading.value = true; error.value = ''
  try {
    timeline.value = unwrap(await props.api('/drama/episodes/' + props.episodeId + '/timeline'))
    if (selectedIndex.value >= clips.value.length) selectedIndex.value = 0
  } catch (e) {
    error.value = e instanceof Error ? e.message : String(e)
  } finally { loading.value = false }
}

watch(() => props.episodeId, () => {
  stopPreview(); selectedIndex.value = 0; timeline.value = null; void load()
}, { immediate: true })

function stopPreview() {
  previewing.value = false
  previewIndex.value = -1
  if (video.value) { video.value.pause() }
}

function syncVideo() {
  const clip = currentClip.value
  if (!video.value) return
  if (!clip?.preview_url) { video.value.removeAttribute('src'); video.value.load(); return }
  if (video.value.src !== new URL(clip.preview_url, window.location.href).href) {
    video.value.src = clip.preview_url
  }
}

async function selectClip(index: number) {
  stopPreview()
  selectedIndex.value = index
  await nextTick()
  syncVideo()
}

async function playFrom(index: number) {
  const clip = clips.value[index]
  if (!clip?.preview_url) { error.value = clip?.missing || '该段还没有可用视频'; return }
  previewing.value = true
  previewIndex.value = index
  selectedIndex.value = index
  await nextTick()
  if (video.value) { video.value.src = clip.preview_url; void video.value.play().catch(() => {}) }
}

function nextClip() {
  if (!previewing.value) return
  const index = previewIndex.value + 1
  if (index >= clips.value.length) { stopPreview(); return }
  if (!clips.value[index]?.preview_url) {
    notice.value = `第${clips.value[index]?.segment_no ?? index + 1}段缺视频，预览已停止`
    stopPreview(); selectedIndex.value = index
    return
  }
  void playFrom(index)
}

async function replace(clip: Row, candidate: Row) {
  await run(async () => {
    const result = unwrap(await props.api(`/drama/episodes/${props.episodeId}/timeline/clips/${clip.segment_id}/replace`, 'POST', { asset_id: candidate.asset_id }))
    timeline.value = result
    const index = clips.value.findIndex(item => item.segment_id === clip.segment_id)
    if (index >= 0) selectedIndex.value = index
    notice.value = `第${clip.segment_no}段已替换为${stageLabel(candidate.stage)}视频`
    await nextTick(); syncVideo()
  })
}

async function adopt(clip: Row, adopted: boolean) {
  await run(async () => {
    const action = adopted ? 'adopt' : 'unadopt'
    timeline.value = unwrap(await props.api(`/drama/episodes/${props.episodeId}/timeline/clips/${clip.segment_id}/${action}`, 'POST'))
    notice.value = adopted ? `第${clip.segment_no}段已采用` : `第${clip.segment_no}段已取消采用`
  })
}

async function exportTimeline(target: 'jianying' | 'package') {
  const missing = clips.value.filter(clip => !clip.available)
  const unadopted = clips.value.filter(clip => clip.available && !clip.adopted)
  if (missing.length || unadopted.length || unsecondpassed.value.length) {
    const parts: string[] = []
    if (missing.length) parts.push(`缺失 ${missing.length} 段：第${missing.map(clip => clip.segment_no).join('、')}段`)
    if (unadopted.length) parts.push(`未采用 ${unadopted.length} 段：第${unadopted.map(clip => clip.segment_no).join('、')}段`)
    if (unsecondpassed.value.length) parts.push(`未二采 ${unsecondpassed.value.length} 段：第${unsecondpassed.value.map(clip => clip.segment_no).join('、')}段`)
    if (!window.confirm(parts.join('；') + '。仍要导出吗？')) return
  }
  await run(async () => {
    exportResult.value = unwrap(await props.api(`/drama/episodes/${props.episodeId}/export`, 'POST', { target }))
    notice.value = target === 'jianying' ? '已生成剪映草稿和通用包' : '已生成通用导出包'
  })
}

function download() {
  if (exportResult.value?.download) window.open(exportResult.value.download, '_blank')
}
</script>

<template>
  <section class="timeline-console">
    <div class="timeline-head">
      <div>
        <h2>{{ episodeLabel }} · 剪辑时间线</h2>
        <p class="muted">已采用 {{ timeline?.adopted ?? 0 }} / {{ clips.length }} 段 · 缺失 {{ missingCount }} 段 · 未采用 {{ unadoptedCount }} 段 · 未二采 {{ unsecondpassed.length }} 段</p>
      </div>
      <div class="timeline-actions">
        <button :disabled="loading" @click="load">{{ loading ? '读取中…' : '刷新' }}</button>
        <button :disabled="busy || !clips.length" @click="playFrom(0)">预览整集</button>
        <button :disabled="busy" @click="emit('second-pass')">批量二采</button>
        <button class="primary" :disabled="busy || !clips.length" @click="exportTimeline('jianying')">导出剪映草稿</button>
        <button :disabled="busy || !clips.length" @click="exportTimeline('package')">导出通用包</button>
      </div>
    </div>
    <div class="readbox" style="margin-bottom:14px">换镜头只改时间线引用，字幕、配乐、剪辑点都保留。二采完成后，同一剪辑位置换成高清文件，不重建时间线。平台不做转场、调色、特效和配乐编排。</div>
    <p v-if="error" class="drama-error">{{ error }}</p>
    <p v-if="notice" class="drama-notice">{{ notice }}</p>

    <div v-if="loading && !clips.length" class="drama-empty">正在读取时间线…</div>
    <div v-else-if="!clips.length" class="drama-empty">本集还没有分镜段。</div>
    <div v-else class="timeline-layout">
      <section class="timeline-stage-panel">
        <div class="timeline-stage">
          <video v-if="currentClip?.preview_url" ref="video" controls :src="currentClip.preview_url" @ended="nextClip"></video>
          <div v-else class="stage-empty">还没有可用视频</div>
          <div v-if="currentClip" class="stage-caption">{{ currentClip.dialogue || currentClip.intro || '（无台词）' }}</div>
        </div>
        <div class="timeline-tracks">
          <div class="track">
            <span class="trackname">画面</span>
            <div class="clips">
              <button v-for="(clip, index) in clips" :key="clip.segment_id" class="clip"
                      :class="{ active: currentIndex === index }" @click="selectClip(index)">
                {{ String(clip.segment_no).padStart(2, '0') }} · {{ clip.duration }}s
              </button>
            </div>
          </div>
          <div class="track">
            <span class="trackname">字幕</span>
            <div class="clips">
              <button v-for="(clip, index) in clips" :key="clip.segment_id" class="clip sub"
                      :class="{ active: currentIndex === index }" @click="selectClip(index)">
                {{ clip.dialogue || '（无台词）' }}
              </button>
            </div>
          </div>
          <div class="track">
            <span class="trackname">配乐</span>
            <div class="clips"><div class="clip audio">外部剪辑 · 平台不编排配乐</div></div>
          </div>
        </div>
      </section>

      <section v-if="currentClip" class="timeline-side">
        <h3>当前镜头 · 第{{ String(currentClip.segment_no).padStart(2, '0') }}段</h3>
        <div class="readbox">{{ currentClip.dialogue || currentClip.intro || '（无台词）' }} · {{ currentClip.duration }} 秒 · 当前 {{ stageLabel(currentClip.stage) }}</div>
        <div class="field">
          <span>这一段用哪条结果</span>
          <label v-for="candidate in currentClip.candidates" :key="candidate.asset_id" class="bindrow">
            <input type="radio" :checked="candidate.asset_id === currentClip.asset_id"
                   :disabled="busy || !candidate.available" @change="replace(currentClip, candidate)">
            <span>
              <b>{{ stageLabel(candidate.stage) }} · {{ candidate.filename || candidate.asset_id }}</b>
              <small>{{ candidate.available ? '可用' : '文件不可用' }}{{ candidate.asset_id === currentClip.asset_id ? ' · 当前' : '' }}</small>
            </span>
          </label>
          <div v-if="!currentClip.candidates.length" class="muted">该段还没有生成视频。</div>
        </div>
        <div class="timeline-actions">
          <button :disabled="busy || !currentClip.available" @click="adopt(currentClip, true)">采用这段</button>
          <button :disabled="busy" @click="adopt(currentClip, false)">取消采用</button>
          <button :disabled="busy" @click="playFrom(currentIndex)">预览这段</button>
        </div>
        <div class="field">
          <span>字幕文本</span>
          <textarea :value="currentClip.dialogue" rows="3" readonly></textarea>
        </div>
        <div class="field">
          <span>配乐</span>
          <select disabled><option>外部剪辑软件编排</option></select>
        </div>
        <div class="readbox">
          <b>导出前检查</b><br>
          缺失 {{ missingCount }} 段 · 未采用 {{ unadoptedCount }} 段 · 未二采 {{ unsecondpassed.length }} 段。导出前会列出并确认。
        </div>
        <div v-if="exportResult" class="readbox" style="margin-top:12px">
          <p>片段 {{ exportResult.clips }} 个；缺失 {{ (exportResult.missing || []).length }} 段；未二采 {{ (exportResult.unsecondpassed || []).length }} 段。</p>
          <p class="muted">{{ exportResult.path }}</p>
          <button v-if="exportResult.download" @click="download">下载导出包</button>
          <div v-for="item in exportResult.missing" :key="item.segment_no" class="muted">第{{ item.segment_no }}段：{{ item.reason }}</div>
          <div v-for="item in exportResult.unsecondpassed" :key="'second-' + item.segment_id" class="muted">第{{ item.segment_no }}段：只有一采，未二采</div>
          <p v-if="exportResult.jianying" class="muted">剪映草稿已生成（{{ exportResult.jianying.clips }} 个片段）；草稿格式需要按实际剪映版本核对。</p>
        </div>
      </section>
    </div>
  </section>
</template>

<style scoped>
.timeline-console{width:100%}
.timeline-head{display:flex;justify-content:space-between;gap:16px;align-items:flex-start;margin-bottom:12px;flex-wrap:wrap}
.timeline-head h2{font-size:19px;margin:0 0 4px}
.timeline-head p{margin:0}
.timeline-actions{display:flex;gap:6px;flex-wrap:wrap;align-items:center}
.timeline-actions button{border:1px solid #d5e0df;border-radius:7px;background:#fff;padding:7px 11px;cursor:pointer}
.timeline-actions button.primary{background:#197a70;color:#fff;border-color:#197a70}
.timeline-layout{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(320px,.9fr);gap:16px;align-items:start}
.timeline-stage-panel{border:1px solid #dce4eb;border-radius:10px;background:#fff;overflow:hidden}
.timeline-stage{position:relative;height:250px;background:radial-gradient(circle at 50% 40%,#3b6f69,#183b3d 70%);display:grid;place-items:center;color:#d8efe7}
.timeline-stage video{width:100%;height:100%;object-fit:contain;background:#000}
.stage-empty{font-size:13px;color:#b9d8d0}
.stage-caption{position:absolute;left:16px;right:16px;bottom:14px;padding:6px 10px;text-align:center;color:#fff;font-size:13px;background:#0000008a;border-radius:6px}
.timeline-tracks{padding:14px 16px}
.track{display:flex;gap:8px;align-items:center;margin-bottom:9px}
.trackname{width:62px;color:#7b8f93;font-size:11px;flex-shrink:0}
.clips{display:flex;gap:4px;overflow:auto;padding-bottom:3px;flex:1}
.clip{min-width:76px;height:40px;border-radius:5px;background:linear-gradient(135deg,#315f5d,#4b8c7c);color:#e0f3ec;font-size:10px;display:grid;place-items:center;cursor:pointer;border:2px solid transparent;padding:0 8px}
.clip.active{border-color:#fff;box-shadow:0 0 0 2px #197a70}
.clip.sub{background:#eef4f2;color:#5d7f7b;height:28px;min-width:100px}
.clip.audio{background:#f2eef7;color:#7b6c95;height:28px;min-width:160px}
.timeline-side{border:1px solid #dce4eb;border-radius:10px;background:#fff;padding:18px}
.timeline-side h3{font-size:15px;margin:0 0 8px}
.field{display:grid;gap:6px;font-size:12px;color:#627b81;margin:12px 0}
.field textarea,.field select{border:1px solid #e0e8e8;border-radius:7px;padding:8px 10px;background:#fbfcfc;font:inherit;width:100%}
.bindrow{display:flex;gap:9px;align-items:flex-start;padding:8px 0;border-top:1px solid #eef2f2}
.bindrow:first-of-type{border-top:0}
.bindrow input{margin-top:3px;accent-color:#197a70}
.bindrow b{font-size:12px;display:block}
.bindrow small{color:#849699;font-size:11px;line-height:1.55;display:block}
.readbox{background:#f6f9f8;border:1px solid #e3ece9;border-radius:8px;padding:12px;font-size:12px;color:#71888a;line-height:1.7}
.muted{color:#849699;font-size:12px}
.drama-empty{padding:30px;text-align:center;color:#8c9b9c;font-size:12px}
.drama-error{background:#fdf0f0;color:#a33a3a;padding:9px 12px;border-radius:8px}
.drama-notice{background:#eaf6f0;color:#287e65;padding:9px 12px;border-radius:8px}
@media(max-width:1100px){.timeline-layout{grid-template-columns:1fr}}
</style>
