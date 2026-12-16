<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import type { Api, Row } from './api'
import {
  drawModel, isSupportedModelFormat, modelExtension, parseModelBuffer, projectTriangles,
  type ModelGeometry, type ModelView,
} from './modelPreview3d'

const props = defineProps<{ api: Api, assetId: string, name: string }>()
const emit = defineEmits<{ (e: 'close'): void }>()

type PreviewFile = { file_id?: string, role?: string, name?: string, url?: string, format?: string, bytes?: number }

const loading = ref(true)
const failure = ref('')
const preview = ref<Row | null>(null)
const geometry = ref<ModelGeometry | null>(null)
const renderedCount = ref(0)
const canvas = ref<HTMLCanvasElement | null>(null)
const previewBox = ref<HTMLElement | null>(null)
const view = ref<ModelView>({ rotationX: -0.35, rotationY: 0.6, zoom: 1 })
const dragging = ref(false)
let pointer: { x: number, y: number } | null = null
let request: AbortController | null = null
let generation = 0
let resizeObserver: ResizeObserver | null = null

const files = computed<PreviewFile[]>(() => (preview.value?.files || []) as PreviewFile[])
const readonly = computed(() => preview.value?.readonly !== false)
const supportedFormats = computed(() => (preview.value?.supported_formats || []) as string[])
const modelFile = computed(() => {
  const list = files.value
  const withFormat = list.filter(file => modelExtension(file.name, file.format))
  const supported = withFormat.filter(file => isSupportedModelFormat(modelExtension(file.name, file.format)))
  const modelRole = (file: PreviewFile) => /model|mesh|geometry|模型/i.test(String(file.role || ''))
  return supported.find(modelRole) || supported[0] ||
    withFormat.find(modelRole) || withFormat[0] || list[0] || null
})
const totalBytes = computed(() => files.value.reduce((sum, file) => sum + Number(file.bytes || 0), 0))
const canvasBroken = ref(false)

function formatBytes(bytes: number) {
  if (!bytes) return '大小未知'
  if (bytes < 1024 * 1024) return Math.max(1, Math.round(bytes / 1024)) + ' KB'
  return (bytes / 1024 / 1024).toFixed(1) + ' MB'
}

function reasonFor(error: unknown) {
  const raw = error instanceof Error ? error.message : String(error)
  const status = (error as { status?: number })?.status || 0
  if (/PERMISSION_DENIED|无权限|禁止/.test(raw) || status === 401 || status === 403) {
    return '没有查看该模型文件的权限，请让项目负责人确认素材授权后重试。'
  }
  if (/MODEL_FILE_MISSING|缺少模型文件|not found|未找到/i.test(raw) || status === 404) {
    return '模型文件缺失或已被移动，素材记录仍在，但当前无法读取原始文件。'
  }
  if (/MODEL_TEXTURE_MISSING|缺少贴图|关联资源缺失/i.test(raw)) {
    return '模型关联的贴图或其他资源缺失，几何可以读取时继续显示，缺资源部分不显示。'
  }
  if (/MODEL_FORMAT_UNSUPPORTED|无法解析|unsupported/i.test(raw)) {
    return '该模型格式当前无法解析，页面只能列出文件，不能展示真实几何。'
  }
  if (/MODEL_VERSION_CHANGED|版本已变化|version changed/i.test(raw)) {
    return '素材版本已经变化，请关闭弹窗后重新打开预览。'
  }
  if (/ASSET_NOT_MODEL|不是三维模型/i.test(raw)) {
    return '这条素材不是三维模型，不能按模型预览打开。'
  }
  return raw || '模型加载失败，原因未说明。'
}

async function readFile(url: string, format: string) {
  const controller = new AbortController()
  request = controller
  const path = /^https?:|^\//.test(url) ? url : '/' + url
  const response = await fetch(path, { signal: controller.signal })
  if (!response.ok) {
    const missing = new Error(response.status === 403 ? 'PERMISSION_DENIED' : 'MODEL_FILE_MISSING') as Error & { status?: number }
    missing.status = response.status
    throw missing
  }
  return format === 'obj' ? response.text() : response.arrayBuffer()
}

function drawGeometry() {
  const target = geometry.value
  const element = canvas.value
  if (!target || !element) return
  const context = element.getContext('2d')
  if (!context) { canvasBroken.value = true; return }
  const projected = projectTriangles(target, view.value, element.width, element.height)
  drawModel(context as any, projected, element.width, element.height)
  renderedCount.value = projected.length
}

function onPointerDown(event: PointerEvent) {
  if (event.button !== 0) return
  dragging.value = true
  pointer = { x: event.clientX, y: event.clientY }
  ;(event.currentTarget as HTMLElement)?.setPointerCapture?.(event.pointerId)
}

function onPointerMove(event: PointerEvent) {
  if (!dragging.value || !pointer) return
  view.value = {
    ...view.value,
    rotationY: view.value.rotationY + (event.clientX - pointer.x) * 0.01,
    rotationX: Math.max(-1.45, Math.min(1.45, view.value.rotationX + (event.clientY - pointer.y) * 0.01)),
  }
  pointer = { x: event.clientX, y: event.clientY }
  drawGeometry()
}

function onPointerUp() { dragging.value = false; pointer = null }

function onWheel(event: WheelEvent) {
  event.preventDefault()
  view.value = { ...view.value, zoom: Math.max(0.2, Math.min(8, view.value.zoom * Math.exp(-event.deltaY * 0.001))) }
  drawGeometry()
}

function resetView() {
  view.value = { rotationX: -0.35, rotationY: 0.6, zoom: 1 }
  drawGeometry()
}

function close() {
  generation += 1
  request?.abort()
  request = null
  emit('close')
}

async function load() {
  const token = ++generation
  request?.abort()
  request = null
  loading.value = true
  failure.value = ''
  geometry.value = null
  renderedCount.value = 0
  canvasBroken.value = false
  try {
    const data = await props.api('/drama/assets/' + props.assetId + '/model-preview')
    if (token !== generation) return
    const row = (data && typeof data === 'object' && 'data' in data ? data.data : data) as Row | null
    if (!row) {
      failure.value = '后台没有返回模型预览信息，可能是接口未提供或素材记录不可读。'
      return
    }
    preview.value = row
    if (row.renderable === false) {
      failure.value = files.value.length
        ? '后台判定该素材当前不可渲染，关联文件已列出但未显示几何；可重试或让项目负责人核对文件完整性。'
        : '当前素材没有可读取的模型文件，无法显示真实三维模型。'
      return
    }
    const file = modelFile.value
    if (!file?.url) {
      failure.value = '素材记录里没有模型文件地址，无法读取真实几何。'
      return
    }
    const format = modelExtension(file.name, file.format)
    if (!isSupportedModelFormat(format)) {
      failure.value = '该模型格式（' + (format || '未知') + '）当前无法解析，已列出关联文件，未显示几何。'
      return
    }
    const content = await readFile(file.url, format)
    if (token !== generation) return
    const parsed = parseModelBuffer(content, format)
    if (!parsed.triangles.length) {
      failure.value = '模型文件可以读取，但未解析出三角面几何，可能是文件损坏或只包含动画、相机等非几何数据。'
      return
    }
    geometry.value = parsed
    await nextTick()
    drawGeometry()
  } catch (error) {
    if (token !== generation) return
    if ((error as Error)?.name === 'AbortError') return
    failure.value = reasonFor(error)
  } finally {
    if (token === generation) loading.value = false
  }
}

onMounted(() => {
  void load()
  if (typeof ResizeObserver !== 'undefined' && previewBox.value) {
    resizeObserver = new ResizeObserver(() => {
      const element = canvas.value
      const box = previewBox.value
      if (!element || !box?.clientWidth) return
      element.width = Math.max(320, Math.round(box.clientWidth - 24))
      element.height = Math.round(Math.min(560, Math.max(320, element.width * 0.62)))
      drawGeometry()
    })
    resizeObserver.observe(previewBox.value)
  }
  window.addEventListener('keydown', onKeydown)
})

onBeforeUnmount(() => {
  generation += 1
  request?.abort()
  resizeObserver?.disconnect()
  window.removeEventListener('keydown', onKeydown)
})

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') close()
}
</script>

<template>
  <div class="model-preview-mask" role="dialog" aria-modal="true" aria-label="三维模型预览">
    <section class="model-preview-card">
      <header>
        <div>
          <p class="muted">短剧素材库 · 模型预览</p>
          <h2>{{ name }}</h2>
        </div>
        <button class="quiet" aria-label="关闭模型预览" @click="close">关闭</button>
      </header>

      <p v-if="!readonly" class="muted">素材未标记为只读：预览本身不修改模型、机位和摆位。</p>
      <p class="muted">拖动模型旋转 · 滚轮缩放 · 重置视角可恢复初始取景</p>

      <div ref="previewBox" class="model-preview-stage">
        <p v-if="loading" class="model-preview-state">正在读取模型文件和关联资源…</p>
        <template v-else-if="geometry">
          <canvas ref="canvas" class="model-preview-canvas" width="820" height="480"
            @pointerdown="onPointerDown" @pointermove="onPointerMove"
            @pointerup="onPointerUp" @pointercancel="onPointerUp" @wheel="onWheel"></canvas>
          <p class="muted model-preview-meter">
            已绘制 {{ renderedCount }} 个三角面 · 原文件 {{ geometry.sourceTriangles }} 个 · 格式 {{ geometry.format.toUpperCase() }}
            <template v-if="canvasBroken">· 当前浏览器不支持画布渲染</template>
          </p>
        </template>
        <div v-else class="model-preview-state" role="alert">
          <p>{{ failure }}</p>
          <div class="drama-actions">
            <button @click="load">重试</button>
            <button class="quiet" @click="close">关闭</button>
          </div>
        </div>
      </div>

      <div class="model-preview-actions">
        <button :disabled="!geometry" @click="resetView">重置视角</button>
        <span class="muted">关联文件 {{ files.length }} 个 · 约 {{ formatBytes(totalBytes) }}<template v-if="supportedFormats.length"> · 可解析 {{ supportedFormats.join(' / ') }}</template></span>
      </div>

      <details v-if="files.length" class="model-preview-files">
        <summary>查看关联文件清单</summary>
        <ul>
          <li v-for="file in files" :key="(file.file_id || '') + ':' + (file.name || '')">
            {{ file.role || '关联文件' }} · {{ file.name || '未命名' }}
            （{{ modelExtension(file.name, file.format).toUpperCase() || '格式未知' }} · {{ formatBytes(Number(file.bytes || 0)) }}）
          </li>
        </ul>
      </details>
      <p class="muted">只读预览显示的是素材实际文件的几何形状；没有 three 依赖，贴图、骨骼、动画和节点变换不参与显示，格式不支持时如实说明原因。</p>
    </section>
  </div>
</template>

<style scoped>
.model-preview-mask{position:fixed;inset:0;background:#10273366;display:flex;align-items:flex-start;justify-content:center;padding:40px 20px;z-index:60;overflow:auto}
.model-preview-card{width:min(900px,96vw);background:#fff;border-radius:14px;padding:18px;box-shadow:0 24px 80px #122e3b2e}
.model-preview-card header{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}
.model-preview-card h2{margin:4px 0 0;font-size:20px}
.model-preview-card p{margin:6px 0}
.model-preview-stage{position:relative;min-height:320px;border:1px solid #dfe9e7;border-radius:10px;background:#eff4f5;display:grid;place-items:center;overflow:hidden;touch-action:none}
.model-preview-canvas{width:100%;height:auto;display:block;cursor:grab;touch-action:none}
.model-preview-canvas:active{cursor:grabbing}
.model-preview-state{padding:24px;text-align:center;color:#5d7378}
.model-preview-meter{font-size:12px;text-align:center}
.model-preview-actions{display:flex;align-items:center;gap:10px;margin:12px 0}
.model-preview-actions .muted{margin-left:auto;font-size:12px}
.model-preview-files{font-size:12px;color:#5d7378}
.model-preview-files ul{margin:6px 0;padding-left:18px}
</style>
