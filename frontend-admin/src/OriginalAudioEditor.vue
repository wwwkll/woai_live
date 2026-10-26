<script setup lang="ts">
import { ref, watch } from 'vue'
const props = defineProps<{asset:Record<string,any>, disabled?:boolean}>()
const emit = defineEmits<{save:[value:Record<string,any>]}>()
const status=ref('unknown'), types=ref<string[]>([]), description=ref('')
const labels:Record<string,string>={unknown:'未确认',prompt:'提示词推断，待试听',manual:'人工确认',no_track:'原片无音轨'}
const kinds=[['person','人物发声'],['environment','环境/动作音'],['effect','特效音'],['other','其他']]
watch(()=>[props.asset.id,props.asset.version],()=>{
  status.value=props.asset.has_original_audio===true?'yes':props.asset.has_original_audio===false?'no':'unknown'
  types.value=[...(props.asset.original_audio_types||[])]
  description.value=props.asset.original_audio_description||''
},{immediate:true})
watch(status,value=>{if(value!=='yes')types.value=[]})
function save(){emit('save',{version:props.asset.version,has_original_audio:status.value==='unknown'?null:status.value==='yes',original_audio_types:types.value,original_audio_description:description.value})}
</script>
<template>
  <section class="panel">
    <strong>原片声音</strong><p class="muted">{{labels[asset.original_audio_source||'unknown']||'未确认'}}。与“允许后续对口型”独立；同组每条视频分别记录。</p>
    <fieldset :disabled="disabled" style="border:0;padding:0">
      <label>是否有原声<select v-model="status"><option value="unknown">未确认</option><option value="no">无原声</option><option value="yes">有原声</option></select></label>
      <div v-if="status==='yes'" class="toolbar"><label v-for="kind in kinds" :key="kind[0]" class="check"><input type="checkbox" v-model="types" :value="kind[0]">{{kind[1]}}</label></div>
      <label>原声描述<textarea v-model="description" maxlength="500" placeholder="例如：轻叹一声，伴随衣服摩擦声"></textarea></label>
      <p class="muted">请试听原片后确认。人物原声遇TTS强制关闭；待机、衔接和未确认声音默认关闭；其他允许的原声共用30秒冷却。</p>
      <button type="button" :disabled="status==='yes'&&(!types.length||!description.trim())" @click="save">{{status==='unknown'?'保存为未确认':'已试听，保存原声资料'}}</button>
    </fieldset>
  </section>
</template>
