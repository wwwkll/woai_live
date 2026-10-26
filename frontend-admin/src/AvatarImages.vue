<script setup lang="ts">
import { onMounted, ref } from 'vue'
type Row = Record<string, any>
const props = defineProps<{avatarId: string, api: (path:string, method?:string, data?:any)=>Promise<any>}>()
const images = ref<Row[]>([]), uploading = ref(false), error = ref(''), notice = ref('')
const url = (image:Row) => `/api/avatars/${encodeURIComponent(props.avatarId)}/images/${encodeURIComponent(image.id)}/file`
async function load() {
  try { images.value = await props.api(`/avatars/${encodeURIComponent(props.avatarId)}/images`) }
  catch(e) { error.value = e instanceof Error ? e.message : String(e) }
}
async function upload(event:Event) {
  const input = event.target as HTMLInputElement, files = Array.from(input.files || [])
  input.value = ''
  if (!files.length || uploading.value) return
  uploading.value = true; error.value = ''; notice.value = ''
  let count = 0
  const errors:string[] = []
  for (const file of files) {
    if (file.size > 20 * 1024 * 1024) { errors.push(`${file.name}：超过20MB`); continue }
    try {
      const data = new FormData(); data.append('file', file)
      const image = await props.api(`/avatars/${encodeURIComponent(props.avatarId)}/images`, 'POST', data)
      images.value.push(image); count++
    } catch(e) { errors.push(`${file.name}：${e instanceof Error ? e.message : String(e)}`) }
  }
  notice.value = `已上传 ${count} / ${files.length} 张图片，立即保存。`
  error.value = errors.join('；'); uploading.value = false
}
onMounted(load)
</script>

<template>
  <section class="avatar-images">
    <div class="toolbar"><h3>人设图片</h3><label class="image-upload">{{uploading?'正在上传…':'上传图片（可多选）'}}<input type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple :disabled="uploading" @change="upload"></label></div>
    <p class="muted">仅保存到当前人物，不参与识别、生成或其他处理。支持PNG、JPEG、WebP、GIF，每张不超过20MB；上传后立即保存，无需点击人物设置的“保存”。</p>
    <p v-if="notice" role="status" class="notice">{{notice}}</p><p v-if="error" role="alert" class="error">{{error}}</p>
    <p v-if="!images.length" class="muted">尚未上传人设图片。</p>
    <div class="image-grid"><figure v-for="image in images" :key="image.id"><a :href="url(image)" target="_blank" rel="noopener"><img :src="url(image)" :alt="image.name" loading="lazy"></a><figcaption>{{image.name}}</figcaption></figure></div>
  </section>
</template>

<style scoped>
.avatar-images{border:1px solid #dce5ea;border-radius:8px;padding:18px;margin:8px 0}.avatar-images h3{margin:0}.image-upload{cursor:pointer;display:inline-flex;border:1px solid #ccd9df;border-radius:6px;padding:8px 12px;background:white}.image-upload input{display:none}.image-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(140px,1fr));gap:14px}.image-grid figure{margin:0;min-width:0}.image-grid img{width:100%;height:160px;object-fit:contain;background:#f1f5f7;border-radius:6px}.image-grid figcaption{font-size:12px;overflow-wrap:anywhere;margin-top:6px}
</style>
