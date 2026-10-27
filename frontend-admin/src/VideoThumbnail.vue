<script setup lang="ts">
import { onUnmounted, ref, watch } from 'vue'
const props=defineProps<{src:string,label:string}>()
const image=ref('')
let cleanup=()=>{}
watch(()=>props.src,src=>{
  cleanup();image.value=''
  if(!src)return
  const video=document.createElement('video')
  let disposed=false
  video.muted=true;video.preload='metadata';video.playsInline=true
  const capture=()=>{
    if(disposed)return
    try{
      const canvas=document.createElement('canvas')
      canvas.width=160;canvas.height=160
      const context=canvas.getContext('2d')!
      context.fillStyle='#e9eef2';context.fillRect(0,0,160,160)
      const scale=Math.min(160/video.videoWidth,160/video.videoHeight)
      const w=video.videoWidth*scale,h=video.videoHeight*scale
      context.drawImage(video,(160-w)/2,(160-h)/2,w,h)
      image.value=canvas.toDataURL('image/jpeg',.75)
    }catch{/* 文件未就绪时保留可点击占位图 */}
    cleanup()
  }
  video.onloadedmetadata=()=>{video.currentTime=Math.min(.05,video.duration/2)}
  video.onseeked=capture
  video.onerror=()=>cleanup()
  const timeout=setTimeout(()=>cleanup(),15000)
  cleanup=()=>{if(disposed)return;disposed=true;clearTimeout(timeout);video.onloadedmetadata=null;video.onseeked=null;video.onerror=null;video.pause();video.removeAttribute('src');video.load()}
  video.src=src
},{immediate:true})
onUnmounted(()=>cleanup())
</script>
<template><img v-if="image" :src="image" :alt="label"><span v-else class="placeholder">▷ {{label}}</span></template>
<style scoped>img{width:100%;height:100%;object-fit:contain}.placeholder{display:grid;place-items:center;height:100%;font-size:11px;padding:8px;overflow-wrap:anywhere}</style>
