<script setup lang="ts">
import { computed, ref, watch } from 'vue'

type Point = [number, number]
type Reference = { checksum: string, key: string }
const props = defineProps<{
  reference?: Reference | null
  imageUrl: string
  centers?: number[][] | null
  disabled: boolean
  actionChanged?: boolean
}>()
const emit = defineEmits<{ apply: [centers: Point[]] }>()
const defaults: Point[] = [[.06,.06],[.94,.06],[.06,.94],[.94,.94]]
const copy = (points: number[][]): Point[] => points.map(p => [p[0]!,p[1]!] as Point)
const points = ref<Point[]>(copy(props.centers || defaults))
const baseline = ref(JSON.stringify(points.value))
const selected = ref(0), message = ref(''), loaded = ref(false)
const dirty = computed(() => JSON.stringify(points.value) !== baseline.value)

watch(() => props.centers, value => {
  const next = copy(value || defaults)
  if (!dirty.value || JSON.stringify(next) === JSON.stringify(points.value)) {
    points.value = next; baseline.value = JSON.stringify(next)
    message.value = ''
  } else if (JSON.stringify(next) !== baseline.value) {
    message.value = '已保存的位置在其他页面发生变化；当前选择保留，保存时以本次选择为准。'
  }
}, { deep: true })
watch(() => props.reference?.checksum, (next, previous) => {
  loaded.value = false
  if (previous && next !== previous) message.value = '起始动作参考图已变化，请重新核对采样位置后保存。'
})

function choose(event: MouseEvent) {
  if (props.disabled || props.actionChanged || !loaded.value) return
  const image = event.currentTarget as HTMLImageElement
  const rect = image.getBoundingClientRect()
  if (!rect.width || !rect.height) return
  // 使用实际显示图片的坐标，页面滚动/缩放不改变归一化结果。
  const x = Math.min(.975, Math.max(.025, (event.clientX-rect.left)/rect.width))
  const y = Math.min(.975, Math.max(.025, (event.clientY-rect.top)/rect.height))
  const point: Point = [Number(x.toFixed(6)),Number(y.toFixed(6))]
  if (points.value.some((p,i) => i !== selected.value && Math.abs(p[0]-point[0]) < .04-1e-9 && Math.abs(p[1]-point[1]) < .04-1e-9)) {
    message.value = '采样区域不能重叠，请在另一块背景上选择。'; return
  }
  points.value[selected.value] = point
  message.value = `已调整区域 ${selected.value+1}，保存后才会重新校准。`
}
function reset() {
  points.value = copy(defaults); selected.value = 0
  message.value = '已恢复默认四角；保存后生效。'
}
function apply() { emit('apply', copy(points.value)) }
</script>

<template>
  <section class="sampling-editor">
    <h4>本视频的白平衡采样区域</h4>
    <p>选择区域编号，再点击已保存的起始关键帧调整位置。每处仍取周围一小片的平均色，建议分散选取稳定背景，避开灯光、人物和水印。</p>
    <p v-if="actionChanged" class="notice">起始动作有未保存修改，请先保存素材并重新打开，再调整采样区域。</p>
    <p v-if="!reference" class="muted">请先关联有参考图的起始动作并保存素材。</p>
    <template v-else>
      <div class="toolbar" role="group" aria-label="选择采样区域">
        <button v-for="(_,i) in points" :key="i" type="button" :aria-pressed="selected===i" :class="{primary:selected===i}"
          :disabled="disabled||actionChanged" @click="selected=i">区域 {{i+1}}</button>
      </div>
      <div class="sampling-picture">
        <img :src="imageUrl" alt="起始关键帧：点击设置当前采样区域" draggable="false" @load="loaded=true" @error="loaded=false;message='参考图加载失败，请刷新后重试'" @click="choose">
        <span v-for="(point,i) in points" :key="i" class="sampling-box" :class="{current:selected===i}"
          :style="{left:(point[0]*100-2)+'%',top:(point[1]*100-2)+'%'}"><b>{{i+1}}</b></span>
      </div>
      <div class="toolbar">
        <button type="button" :disabled="disabled||actionChanged" @click="reset">恢复默认四角</button>
        <button type="button" class="primary" :disabled="disabled||actionChanged||!loaded" @click="apply">保存采样位置并重新校准</button>
        <span v-if="dirty" class="muted">采样位置尚未保存</span>
      </div>
      <p v-if="message" role="status">{{message}}</p>
      <small>仅影响本视频。整段视频使用同一组位置和白平衡配置；全画面过曝保护继续生效。</small>
    </template>
  </section>
</template>

<style scoped>
.sampling-editor { border-top:1px solid #dce5df; margin-top:16px; padding-top:8px }
.sampling-editor h4 { margin:8px 0 }
.sampling-picture { position:relative; width:fit-content; max-width:100%; margin:12px auto; line-height:0 }
.sampling-picture img { display:block; width:auto; height:auto; max-width:100%; max-height:60vh; cursor:crosshair; user-select:none }
.sampling-box { position:absolute; width:4%; height:4%; border:2px solid #136d54; box-sizing:border-box; pointer-events:none; background:#ffffff22 }
.sampling-box.current { border-color:#fff; outline:2px solid #146cce }
.sampling-box b { position:absolute; top:-20px; left:0; background:#136d54; color:white; padding:3px 5px; border-radius:3px; line-height:1; font-size:12px }
.sampling-box.current b { background:#146cce }
</style>
