<script setup lang="ts">
import type { Row } from './api'
import { watch } from 'vue'
const props = defineProps<{ script: Row, poses: Row[], groups: Row[], groupId?: string, disabled: boolean }>()
const kinds = [{ id: 'idle', name: '待机' }, { id: 'transition', name: '衔接' }, { id: 'interaction', name: '互动' }]
watch(()=>props.script, script=>{script.original_audio_types ??= [];script.has_original_audio ??= null}, {immediate:true})
const emotions = ['平静', '开心', '安慰', '疑问', '惊讶']
watch(() => [props.script.purpose, props.script.reversible], () => {
  if (props.script.purpose === 'transition') {
    props.script.allow_speech = false
    props.script.reverse_allow_speech = false
  }
  if (props.script.reversible) {
    props.script.reverse_category ||= props.script.category || '普通说话'
    props.script.reverse_emotion ||= props.script.emotion || '平静'
    props.script.reverse_allow_speech ??= props.script.allow_speech ?? true
  }
}, { immediate: true })
</script>
<template>
  <fieldset :disabled="disabled" class="script-fields">
    <div class="grid"><label>名称<input v-model="script.name" maxlength="50"></label><label>用途<select v-model="script.purpose"><option v-for="kind in kinds" :value="kind.id">{{kind.name}}</option></select></label><label>首姿态<select v-model="script.start"><option v-for="pose in poses" :value="pose.id">{{pose.name}}</option></select></label><label>尾姿态<select v-model="script.end"><option v-for="pose in poses" :value="pose.id">{{pose.name}}</option></select></label></div>
    <label>视频说明（素材库和选组使用）<textarea v-model="script.group_description" maxlength="500" rows="3"></textarea></label>
    <details><summary>预期原声（成品仍需试听）</summary><label>是否有原声<select v-model="script.has_original_audio" @change="script.original_audio_types=[]"><option :value="null">未确认</option><option :value="false">无原声</option><option :value="true">有原声</option></select></label><div v-if="script.has_original_audio===true" class="toolbar"><label v-for="kind in [['person','人物发声'],['environment','环境/动作音'],['effect','特效音'],['other','其他']]" :key="kind[0]" class="check"><input type="checkbox" v-model="script.original_audio_types" :value="kind[0]">{{kind[1]}}</label></div><label>原声描述<textarea v-model="script.original_audio_description" maxlength="500"></textarea></label></details>
    <label>视频生成提示词<textarea class="prompt-input" v-model="script.prompt" maxlength="20000" rows="10"></textarea></label>
    <div class="grid"><label>期望秒数<input type="number" min="0.2" max="60" step="0.1" v-model.number="script.target_seconds"><small>当前ComfyUI工作流仅支持2～30秒整数；外部制作可使用批次允许的其他时长。</small></label><label>分类<input v-model="script.category" maxlength="20"></label></div>
    <details><summary>动作、情绪与归组资料</summary><div class="form"><div class="grid"><label>情绪<select v-model="script.emotion"><option v-for="emotion in emotions">{{emotion}}</option></select></label><label>目标视频组<select :value="groupId || script.group_id" :disabled="!!groupId" @change="script.group_id=($event.target as HTMLSelectElement).value"><option value="">新建组</option><option v-for="group in groups" :value="group.id">{{group.name}}</option></select></label></div><small v-if="groupId">已固定关联该组；策略修改不覆盖组资料，后续上传继续向原组追加。</small><label class="check"><input type="checkbox" v-model="script.allow_speech" :disabled="script.purpose==='transition'">允许后续对口型</label><label>选择理由<textarea v-model="script.reason" maxlength="1000"></textarea></label><label>动作过程<textarea v-model="script.process" maxlength="4000"></textarea></label><label>画面约束<textarea v-model="script.constraints" maxlength="2000"></textarea></label></div></details>
    <details :open="script.reversible"><summary>反向素材资料</summary><label class="check"><input type="checkbox" v-model="script.reversible">可反向（正向成品自动派生独立反向组）</label><div v-if="script.reversible" class="form"><p class="muted">只生成一份正向提示词；反向首尾自动对调，独立检查和缓存。</p><div class="grid"><label>反向组名称<input v-model="script.reverse_name" maxlength="50"></label><label>反向分类<input v-model="script.reverse_category" maxlength="20"></label><label>反向情绪<select v-model="script.reverse_emotion"><option v-for="emotion in emotions">{{emotion}}</option></select></label></div><label>反向中文动作说明<textarea v-model="script.reverse_description" maxlength="500"></textarea></label><label class="check"><input type="checkbox" v-model="script.reverse_allow_speech" :disabled="script.purpose==='transition'">反向允许后续对口型</label></div></details>
  </fieldset>
</template>
<style scoped>
.script-fields{border:0;margin:0;padding:0;display:grid;gap:18px;min-width:0}.script-fields details{border-top:1px solid #dce4eb;padding-top:14px}.script-fields details .form{margin-top:14px}.script-fields textarea{width:100%;line-height:1.8}.prompt-input{min-height:230px}small{max-width:none}
</style>
