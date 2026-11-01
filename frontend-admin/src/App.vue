<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import LivePlatforms from './LivePlatforms.vue'
import PlanningWorkspace from './PlanningWorkspace.vue'
import VideoChains from './VideoChains.vue'
import GenerationQueue from './GenerationQueue.vue'
import AssetUpdateQueue from './AssetUpdateQueue.vue'
import { createApiClient } from './api'
import { createGenerationQueue } from './generationQueue'
import PromptManager from './PromptManager.vue'
import AvatarImages from './AvatarImages.vue'
import ColorSamplingEditor from './ColorSamplingEditor.vue'
import AssetChecks from './AssetChecks.vue'
import OriginalAudioEditor from './OriginalAudioEditor.vue'
import DramaWorkspace from './DramaWorkspace.vue'
import SystemSettings from './SystemSettings.vue'
import { needsColorReview } from './colorStatus'
type Row = Record<string, any>
const settingsTab = ref('services')
const openingWorkbench = ref(false)
async function openWorkbench() {
  if(openingWorkbench.value)return
  openingWorkbench.value=true
  try {
    notice.value='正在打开工作台…'
    for(let attempt=0;attempt<24;attempt++) {
      const result=await api('/workbench/open','POST',{})
      if(result.status!=='starting') {notice.value=result.message;return}
      await new Promise(resolve=>setTimeout(resolve,500))
    }
    throw new Error('工作台启动较慢或未能就绪，请稍后再点打开，或检查 logs/workbench-launch.log')
  } finally {openingWorkbench.value=false}
}
const module = ref(localStorage.getItem('woai-module') || 'live')
const dramaView = ref('projects')
const dramaNav = [['projects', '▤', '项目'], ['knowledge', '◫', '知识库'], ['roles', '◉', '角色与演员'], ['assets', '▦', '短剧素材库'], ['integration', '⇥', '外部剪辑']]
function switchModule(value: string) {
  module.value = value
  localStorage.setItem('woai-module', value)
}
function openDramaView(value: string) {
  module.value = 'drama'
  localStorage.setItem('woai-module', 'drama')
  dramaView.value = value
}
const tabs = ['数字人设置', '模型服务', '视频素材', '运行记录', '播放设置', '直播平台', '素材策划', '提示词管理', '视频链']
const tab = ref(localStorage.getItem('woai-tab') || tabs[0])
const promptDirty = ref(false), chainDirty=ref(false), poseChainOnly=ref(false)
const simulation = ref(false), error = ref(''), notice = ref(''), busy = ref(false)
const avatar = ref<Row>({}), saved = ref(''), services = ref<Row[]>([]), assets = ref<Row[]>([]), poses = ref<Row[]>([])
const scenes=ref<Row[]>([]), sceneId=ref(''), sceneTarget=ref(''), colorWarning=ref(false), colorWarningCount=ref(0)
const sceneEditor=ref<Row|null>(null)
const currentScene=computed(()=>scenes.value.find(s=>s.id===sceneId.value))
const colorLabels:Row={waiting_reference:'待起始动作参考图',queued:'待分析',analyzing:'全帧分析中',matched:'待应用',applied:'已校正',unchanged:'无需调整',review:'需复查',failed:'处理失败'}
const avatars = ref<Row[]>([]), avatarId = ref(localStorage.getItem('woai-avatar') || '')
const playback = ref<Row>({fit_speed_max:1.3,selection_weights:{group:{llm:60,freshness:25,duration:15},video:{llm:60,freshness:25,duration:15}}})
const videoGroups=ref<Row[]>([]), importGroup=ref(''), groupPage=ref(1)
const expandedGroup=ref(''), groupAssets=ref<Row[]>([]), groupAssetPage=ref(1), groupAssetTotal=ref(0), groupAssetsLoading=ref(false)
let groupAssetsRequest=0
const groupEdit=ref<Row|null>(null), videoGroupTarget=ref('')
const reverseEdit=ref<Row|null>(null)
function openReverse(row:Row){if(!row.can_reverse)return;reverseEdit.value={source:row,key:crypto.randomUUID(),name:'',description:'',category:row.category,emotions:[...(row.emotions||['平静'])],allow_speech:row.allow_speech}}
async function saveReverse(){const r=reverseEdit.value;if(!r)return;await api('/assets/'+r.source.id+'/reverse','POST',{version:r.source.version,key:r.key,name:r.name,description:r.description,category:r.category,emotions:r.emotions,allow_speech:r.allow_speech});reverseEdit.value=null;await refreshAssets();notice.value='倒放任务已提交，原视频保留；新视频需检查首尾并确认后启用'}
const groupFields=['name','purpose','category','emotions','description','start','end','allow_speech','chain_only']
const scoreLabels:Row={llm:'大模型动作意图',freshness:'避重（次数越少得分越高）',duration:'允许倍速内的时长匹配'}
const records = ref<Row[]>([]), events = ref<Row[]>([]), detail = ref<Row | null>(null), checks = ref<Row | null>(null)
const active = ref(false), edit = ref<Row | null>(null), query = ref(''), purpose = ref(''), page = ref(1), total = ref(0)
const recordKind = ref('session'), parent = ref(''), recordQuery = ref(''), recordStatus = ref('')
const assetEmotion=ref(''),assetStatus=ref(''),assetEnabled=ref('')
const assetCounts=ref<Row>({total:0,enabled:0,needs_check:0,needs_cache:0,color_warning:0})
const backendUpdated=ref(true)
const forceProcessSupported=ref(false)
const updateQueueSupported=ref(false), updateQueueRef=ref<InstanceType<typeof AssetUpdateQueue>|null>(null)
const selectedAssets=ref<string[]>([]), rowErrors=ref<Row>({}), matchingGroups=ref<Row>({})
const batchScope=ref<'filter'|'groups'|'videos'>('filter'), batchReport=ref('')
const importPurpose = ref('interaction'), uploadResults = ref<Row[]>([]), uploadFiles = new Map<string, File>()
const uploadGroupMode = ref<'individual'|'new'|'existing'>('individual'), uploadNewGroupName = ref(''), batchDescription = ref('')
const pendingFiles = ref<{id:string,file:File}[]>([]), uploadDone = ref(0), assetBatch = ref('')
const fileInput = ref<HTMLInputElement|null>(null), dragging = ref(false)
const uploadDialog = ref<HTMLDialogElement|null>(null)
function openUpload() { uploadDialog.value?.showModal() }
function closeUpload() { uploadDialog.value?.close(); dragging.value=false }
const selectedGroups = ref<string[]>([])
const batchId = ref(''), batchAvatar = ref(''), poseName = ref(''), poseDescription = ref(''), preview = ref<Row | null>(null), unsavedDialog = ref(false), pendingTab = ref('')

const samplingPoseId=ref('')
const samplingPose=computed(()=>poses.value.find(p=>p.id===samplingPoseId.value && p.reference) || poses.value.find(p=>p.reference))
const samplingReference=computed(()=>samplingPose.value?.reference || null)
const safeEndsText = ref(''), previewVideo = ref<HTMLVideoElement | null>(null)
const poolOptions = ref<Row[]>([])
const batchCategory=ref('普通说话'), batchEmotion=ref(['平静']), batchStart=ref(''), batchEnd=ref(''), autoEnable=ref(false)
const previewText=ref('你好，很高兴认识你。'),previewEmotion=ref('平静'),previewAudio=ref('')
const voiceCatalog=ref<Row>({preset:{items:[]},design:{parameters:{}}}),rollDialog=ref(false),roll=ref<Row|null>(null),rollAudio=ref(''),rollText=ref('你好，很高兴认识你。'),rollResolved=ref<Row|null>(null)
const dirty = computed(() => saved.value !== '' && JSON.stringify(avatar.value) !== saved.value)
const mimoVoice = computed(() => voiceCatalog.value.provider === 'mimo_tts')
const staleVoice = computed(() => avatar.value.voice_service_version !== services.value.find(s=>s.id==='tts')?.version || !(voiceCatalog.value.modes || ['preset','design']).includes(avatar.value.voice_mode))
function resetVoice() {
  avatar.value.voice_mode = voiceCatalog.value.modes?.[0] || 'preset'
  avatar.value.voice = voiceCatalog.value.default_voice || ''
  avatar.value.voice_params = {}
  avatar.value.voice_service_version = services.value.find(s=>s.id==='tts')?.version
  if(previewAudio.value)URL.revokeObjectURL(previewAudio.value)
  previewAudio.value=''
}
function changeVoiceMode() {
  const mode=avatar.value.voice_mode
  resetVoice(); avatar.value.voice_mode=mode
}
function changeProvider(s:Row) {
  s.newKey=''; s.clearKey=false; s.has_key=false
  if(s.provider==='mimo_tts') { s.endpoint='https://api.xiaomimimo.com/v1'; s.model='mimo-v2.5-tts' }
  else if(s.provider==='qwen3_tts') { s.endpoint='http://127.0.0.1:8771'; s.model='' }
}
async function saveOriginalAudio(value:Row) {
  if(!edit.value)return
  const result=await api('/assets/'+edit.value.id+'/original-audio','PUT',value)
  Object.assign(edit.value,result)
  await refreshAssets()
  notice.value='原声资料已保存；已有媒体和口型缓存继续复用'
}
const assetFields = ['chain_only','scene_id','name','purpose','category','emotions','description','start','end','confirmed','allow_speech','allow_self_loop','natural_loop_confirmed','trim_start','trim_end','loop_start','loop_end','safe_ends','advanced_confirmed','speed_min','speed_max','manual_overrides']
const avatarFields = ['scene_id','name','persona','voice','voice_mode','voice_params','voice_service_version','initial_idle','render_resolution','memory_rounds','overlay']
const resolution = ref('1080p')
const resolutionLabels: Row = {original:'原始分辨率（不缩放）', '1080p':'1080p（适配1920×1080）', '720p':'720p（适配1280×720）', '540p':'540p（适配960×540）'}
const defaultResolutionPresets = [
  {value:'original', label:'原始分辨率（不缩放）'},
  {value:'1080p', label:'1080p（适配1920×1080）'},
  {value:'720p', label:'720p（适配1280×720）'},
  {value:'540p', label:'540p（适配960×540）'},
]
const availableRes = ref<Row>({presets:defaultResolutionPresets, custom:[], current:'1080p'})
function poseNameLabel(id?: string) { return poses.value.find(p=>p.id===id)?.name || (id?'姿态已移除':'未指定') }
function resolutionLabel(value: string) {
  const match = [...(availableRes.value.presets || []), ...(availableRes.value.custom || [])].find(r => r.value === value)
  return match?.label || resolutionLabels[value] || value
}
const idleCandidates = computed(() => {
  const groups=new Map<string,Row>()
  for(const a of poolOptions.value.filter(a=>a.purpose==='idle'||a.purpose==='idle_breath'||a.purpose==='transition')) {
    const id=a.group_id||a.id
    if(!groups.has(id))groups.set(id,{...a,id,name:a.group_name||a.name})
    if(a.id===avatar.value.initial_idle && a.id!==id)groups.set(a.id,{...a,name:a.name+'（历史初始视频）'})
  }
  return [...groups.values()]
})
const speakingCandidateCount = computed(() => poolOptions.value.filter(a => a.allow_speech).length)
const filteredGroups = computed(() => videoGroups.value.filter(g=>(matchingGroups.value[g.id]||0)>0))
const groupPageGroups = computed(() => filteredGroups.value.slice((groupPage.value-1)*20, groupPage.value*20))
const allVideosSelected = computed(()=>groupAssets.value.length>0 && groupAssets.value.every(a=>selectedAssets.value.includes(a.id)))
function selectVideo(id:string){selectedAssets.value=selectedAssets.value.includes(id)?selectedAssets.value.filter(v=>v!==id):[...selectedAssets.value,id];batchScope.value='videos'}
function selectAllVideos(event:Event){const ids=groupAssets.value.map(a=>a.id);selectedAssets.value=(event.target as HTMLInputElement).checked?[...new Set([...selectedAssets.value,...ids])]:selectedAssets.value.filter(id=>!ids.includes(id));batchScope.value='videos'}
function assetAbnormal(a:Row){return a.status!=='available'||!!a.enable_block_reason||needsColorReview(a)}
function clearAssetFilters(){query.value='';purpose.value='';assetEmotion.value='';assetStatus.value='';assetEnabled.value='';colorWarning.value=false;assetBatch.value=''}
const allGroupsSelected = computed(() => groupPageGroups.value.length>0 && groupPageGroups.value.every(g=>selectedGroups.value.includes(g.id)))
const uploadLocked = computed(() => uploadGroupMode.value==='existing' && !!importGroup.value)
const labels: Row = {incomplete:'异常',unchecked:'异常',available:'可用',unavailable:'异常',failed:'异常',running:'运行中',paused:'已暂停',ended:'已结束',candidate:'候选',ready:'待播放',playing:'播放中',completed:'已完成',cancelled:'已取消',skipped:'已跳过',expired:'已过期',evicted:'容量淘汰',deciding:'判断中',preparing:'生成中',queued:'排队中',transcoding:'转码中',caching:'缓存中'}
const mediaLabels: Row = {queued:'排队中',transcoding:'转码中',caching:'缓存中',ready:'已缓存',failed:'失败'}
const lipLabels: Row = {pending:'待缓存',caching:'缓存中',ready:'已缓存',failed:'失败',skipped:'无需'}
function pick(row: Row, fields: string[]) { return Object.fromEntries(fields.map(k => [k, row[k]])) }
const { api, authFetch } = createApiClient()
const generationQueue = createGenerationQueue(api)
const queueVisible = ref(false), planningDirty = ref(false), planningRefresh = ref(0), planningTarget = ref('')
const planningRef = ref<InstanceType<typeof PlanningWorkspace> | null>(null)
const plannedChecks = ref<Row[]>([]), plannedIndex = ref(0)
const plannedCurrent = computed(()=>plannedChecks.value[plannedIndex.value])
async function run(action: () => Promise<unknown>) {
  if (busy.value) return
  busy.value = true; error.value = ''; notice.value = ''
  try { await action() } catch (e) {
    error.value = String(e instanceof Error ? e.message : e)
    // 服务端因会话未结束拒绝修改时，立即切回只读，避免继续点删除却只得到失败。
    if (error.value.includes('请结束会话后修改')) active.value = true
  } finally { busy.value = false }
}
async function refreshSessionState() {
  try { const status = await api('/sessions/current'); active.value = !!status.session } catch { /* 保持当前状态 */ }
}
function onWindowFocus() { void refreshSessionState() }
function onVisibilityChange() { if (!document.hidden) void refreshSessionState() }
function notifyAssetsChanged() { try { localStorage.setItem('woai-assets-changed', crypto.randomUUID()) } catch { /* 本地存储不可用时仅当前窗口刷新 */ } }
function assetQuery(targetPage:number, groupId='') {
  const params=new URLSearchParams({q:query.value,purpose:purpose.value,page:String(targetPage),emotion:assetEmotion.value,
    status:assetStatus.value,avatar_id:avatarId.value,color_warning:String(colorWarning.value),batch_id:assetBatch.value,group_id:groupId})
  if(assetEnabled.value)params.set('enabled',assetEnabled.value)
  return '/assets?'+params
}
let assetsRequest = 0
async function refreshAssets() {
  const request = ++assetsRequest
  const owner = encodeURIComponent(avatarId.value)
  const sceneData=await api('/scenes?avatar_id='+owner); if(request!==assetsRequest)return; scenes.value=sceneData.items; sceneId.value=sceneData.selected
  const [data, poseRows, options, groups] = await Promise.all([
    api(assetQuery(page.value)),
    api('/pose-states?avatar_id=' + owner),
    api('/avatars/' + owner + '/resolutions').catch(() => ({presets: defaultResolutionPresets, custom: [], current: resolution.value})),
    api('/video-groups?avatar_id=' + owner),
  ])
  if(request!==assetsRequest)return
  backendUpdated.value=!!data.group_counts
  forceProcessSupported.value=data.force_process_supported===true
  updateQueueSupported.value=data.update_queue_supported===true
  const groupCounts:Row={...(data.group_counts||{})}
  if(!data.group_counts){
    const rows=[...data.items]
    for(let p=2;p<=Math.ceil(data.total/20);p++){
      if(request!==assetsRequest)return
      const extra=await api(assetQuery(p));rows.push(...extra.items)
    }
    for(const row of rows)groupCounts[row.group_id]=(groupCounts[row.group_id]||0)+1
  }
  if(request!==assetsRequest)return
  matchingGroups.value=groupCounts
  groupPage.value=Math.min(groupPage.value,Math.max(1,Math.ceil(Object.keys(matchingGroups.value).length/20)))
  if(edit.value){const fresh=data.items.find((r:Row)=>r.id===edit.value?.id);if(fresh)for(const k of ['color_analysis','color_review','color_needs_review','color_version','color_pending','color_media_pending','color_building','color_centers','proxy','media_steps','media_failure_stage'])edit.value[k]=fresh[k]}
  colorWarningCount.value=data.color_warning_count||0
  assetCounts.value=data.counts||assetCounts.value
  videoGroups.value=groups; assets.value = data.items; total.value = data.total; poses.value = poseRows; availableRes.value = options
  syncUploadResults()
  if (expandedGroup.value && !groups.some((g:Row)=>g.id===expandedGroup.value)) { expandedGroup.value=''; groupAssets.value=[]; groupAssetTotal.value=0 }
  else if (expandedGroup.value) { const pages=groupAssetPage.value; await loadGroupAssets(expandedGroup.value,1); for(let p=2;p<=pages;p++) await loadGroupAssets(expandedGroup.value,p) }
}
function uploadAsset(row:Row) { return assets.value.find(a=>a.id===row.id) }
function openFilePicker() { if(!active.value && !busy.value) fileInput.value?.click() }
function editUpload(row:Row) { const a=uploadAsset(row); if(a) { closeUpload(); openAsset(a) } }
async function checkUpload(row:Row) { const a=uploadAsset(row); if(a) { closeUpload(); await checkAsset(a) } }
function previewUpload(row:Row) { const a=uploadAsset(row); if(a) { closeUpload(); preview.value=a } }
function syncUploadResults() {
  for (const row of uploadResults.value) {
    const a = uploadAsset(row)
    if (a) Object.assign(row, {status:a.status, media_state:a.media_state, lip_cache_state:a.lip_cache_state,
      enabled:a.enabled, error:a.error, warnings:a.warnings})
  }
}
async function toggleGroupAssets(id:string) {
  if (expandedGroup.value===id) { groupAssetsRequest++;expandedGroup.value=''; groupAssets.value=[]; groupAssetTotal.value=0;groupAssetsLoading.value=false; return }
  expandedGroup.value=id; groupAssets.value=[]; groupAssetPage.value=1; groupAssetTotal.value=0
  await loadGroupAssets(id, 1)
}
async function loadGroupAssets(id:string, targetPage:number) {
  const request=++groupAssetsRequest, owner=encodeURIComponent(avatarId.value)
  groupAssetsLoading.value=true
  try {
    const data=await api(assetQuery(targetPage,id))
    if (request!==groupAssetsRequest || expandedGroup.value!==id) return
    groupAssets.value = targetPage===1 ? data.items : groupAssets.value.concat(data.items)
    groupAssetPage.value=targetPage; groupAssetTotal.value=data.total
  } finally { if (request===groupAssetsRequest) groupAssetsLoading.value=false }
}
function groupAssetsScroll(event:Event) {
  const el=event.target as HTMLElement
  if (!expandedGroup.value || groupAssetsLoading.value || groupAssets.value.length>=groupAssetTotal.value) return
  if (el.scrollTop+el.clientHeight>=el.scrollHeight-40) void loadGroupAssets(expandedGroup.value, groupAssetPage.value+1)
}
function showAllVideos() { expandedGroup.value=''; groupAssets.value=[]; groupAssetTotal.value=0; assetBatch.value=''; page.value=1; void refreshAssets() }
async function showUploadBatch() { closeUpload(); expandedGroup.value=''; groupAssets.value=[]; groupAssetTotal.value=0; assetBatch.value=batchId.value; page.value=1; await refreshAssets() }
function formatSize(value:number) { return value>=1024*1024 ? (value/1024/1024).toFixed(1)+' MB' : (value/1024).toFixed(1)+' KB' }
function addPendingFiles(files:File[]) {
  if(active.value || busy.value) return
  const allowed = ['.mp4','.m4v','.mov','.mkv','.webm','.avi','.wmv','.flv','.mpeg','.mpg','.mts','.m2ts','.3gp','.ogv']
  for (const file of files) {
    const suffix = file.name.includes('.') ? '.'+file.name.split('.').pop()!.toLowerCase() : ''
    if (!allowed.includes(suffix)) { error.value = `不支持的视频格式：${file.name}`; continue }
    pendingFiles.value.push({id:crypto.randomUUID().replaceAll('-',''),file})
  }
  if (pendingFiles.value.length) notice.value = `已选择 ${pendingFiles.value.length} 个视频，设置本批规则后点击“开始上传”`
}
function chooseFiles(event:Event) {
  const input = event.target as HTMLInputElement
  addPendingFiles(Array.from(input.files||[])); input.value=''
}
function dropFiles(event:DragEvent) {
  dragging.value = false
  addPendingFiles(Array.from(event.dataTransfer?.files||[]))
}
function removePending(id:string) { pendingFiles.value = pendingFiles.value.filter(f=>f.id!==id) }
function changeUploadGroupMode() { if(uploadGroupMode.value!=='existing') importGroup.value='' }

async function selectScene(event:Event) {
  await planningRef.value?.flush(); planningTarget.value=''
  const next=(event.target as HTMLSelectElement).value
  if(dirty.value && !confirm('切换场景会重新加载人物设置，放弃未保存修改？')){(event.target as HTMLSelectElement).value=sceneId.value;return}
  await api('/avatars/'+avatarId.value+'/scene','POST',{scene_id:next})
  sceneId.value=next; expandedGroup.value='';groupAssets.value=[];selectedGroups.value=[];assetBatch.value='';importGroup.value='';batchStart.value='';batchEnd.value='';resetBatch();await loadTab()
}
async function createScene(){
  sceneEditor.value={name:'',appearance:'',background:'',isNew:true}
}
async function saveScene(){
  if(!sceneEditor.value)return
  const s=sceneEditor.value
  if(!s.name?.trim())throw new Error('请填写场景名称')
  await api(s.isNew?'/scenes':'/scenes/'+(s.id||'__legacy__'),s.isNew?'POST':'PUT',
    {avatar_id:avatarId.value,name:s.name.trim(),appearance:s.appearance||'',background:s.background||'',version:s.version})
  sceneEditor.value=null;await refreshAssets();notice.value='场景已保存；姿态、首尾帧与初始待机按当前场景管理'
}
async function moveScene(){
  if(!edit.value || sceneTarget.value===sceneId.value)return
  if(!confirm('将整个视频组移到目标场景，并清空首尾动作及确认；原片保留。继续？'))return
  await api('/assets/'+edit.value.id+'/scene','POST',{scene_id:sceneTarget.value});edit.value=null;await refreshAssets()
}
async function applySampling(centers:number[][]){
  if(!samplingReference.value || !samplingPose.value)throw new Error('请先上传当前场景的参考图片')
  const result=await api('/avatars/'+avatarId.value+'/scenes/'+(sceneId.value||'__legacy__')+'/white-balance','POST',
    {centers,pose_id:samplingPose.value.id,reference_checksum:samplingReference.value.checksum})
  await refreshAssets();notice.value=`已统一保存当前场景所有图片的采样位置，${result.queued} 个视频已排队从原片重校准；完成后请查看告警与预览`
}
async function reviewColor(mode:'current'|'original'){
  if(!edit.value)return
  const row=await api('/assets/'+edit.value.id+'/white-balance/review','POST',{version:edit.value.version,mode})
  for(const k of ['color_review','color_analysis','color_pending','color_media_pending','color_building','color_generation','media_state','proxy','color_version','version'])edit.value[k]=row[k]
  await refreshAssets()
  notice.value=row.color_review.applied?'已人工接受当前画面，保留原白平衡诊断；媒体就绪后可按原流程启用':'已选择原片颜色继续处理；完成后可按原流程启用'
}
async function recalibrate(a:Row){await api('/assets/'+a.id+'/white-balance','POST');await refreshAssets();notice.value='已申请重新校准；将从原片处理并重建口型缓存'}
function chooseUploadGroup() {
  const g=videoGroups.value.find(g=>g.id===importGroup.value)
  if(g){ importPurpose.value=g.purpose; batchCategory.value=g.category; batchEmotion.value=[...g.emotions]; batchStart.value=g.start; batchEnd.value=g.end; batchDescription.value=g.description||'' }
}
async function startUpload() {
  if (!avatarId.value) throw new Error('请先在页面顶部选择要上传到的数字人')
  if (!pendingFiles.value.length) throw new Error('请先选择视频')
  if (uploadGroupMode.value==='existing' && !importGroup.value) throw new Error('请选择要加入的已有视频组')
  let groupId: string|null = null
  if (uploadGroupMode.value==='new') {
    const name = uploadNewGroupName.value.trim() || pendingFiles.value[0].file.name.replace(/\.[^.]+$/,'').slice(0,50)
    const group = await api('/video-groups','POST',{name,avatar_id:avatarId.value,purpose:importPurpose.value,
      category:batchCategory.value,emotions:batchEmotion.value,description:batchDescription.value,
      start:batchStart.value,end:batchEnd.value,allow_speech:!['transition','idle_breath'].includes(importPurpose.value)})
    groupId = group.id
  } else if (uploadGroupMode.value==='existing') groupId = importGroup.value
  const batch = await api('/import-batches','POST',{purpose:importPurpose.value,avatar_id:avatarId.value,group_id:groupId})
  batchId.value = batch.id; batchAvatar.value = batch.avatar_id || avatarId.value
  await api('/import-batches/'+batch.id,'PUT',{defaults:{purpose:importPurpose.value,category:batchCategory.value,
    emotions:batchEmotion.value,description:batchDescription.value,start:batchStart.value,end:batchEnd.value,
    allow_speech:!['transition','idle_breath'].includes(importPurpose.value)},overwrite:false,auto_enable:autoEnable.value})
  uploadResults.value = pendingFiles.value.map(item=>({id:item.id,filename:item.file.name,status:'等待上传'}))
  uploadFiles.clear()
  for (const item of pendingFiles.value) uploadFiles.set(item.id,item.file)
  pendingFiles.value = []
  uploadDone.value = 0
  for (const row of uploadResults.value) {
    row.status='上传中'
    await retry(row)
    uploadDone.value++
  }
  page.value = 1; assetBatch.value = batchId.value
  await refreshAssets()
  const owner = avatars.value.find(a=>a.id===avatarId.value)?.name || '当前数字人'
  notice.value = `已上传 ${uploadResults.value.length} 个视频到“${owner}”；${autoEnable.value?'将自动检查并在检查、转码、缓存全部通过后启用':'可在列表中检查并启用'}`
}
function createGroup() {groupEdit.value={isNew:true,name:'',purpose:'interaction',category:'普通说话',description:'',emotions:['平静'],start:'',end:'',allow_speech:true,chain_only:false}}
async function saveGroup() {
  if(!groupEdit.value)return
  await api(groupEdit.value.isNew?'/video-groups':'/video-groups/'+groupEdit.value.id,groupEdit.value.isNew?'POST':'PUT',{...pick(groupEdit.value,groupFields),avatar_id:avatarId.value})
  groupEdit.value=null; await refreshAssets(); planningRefresh.value++; notice.value='视频组已保存；编排字段有改动时，组内视频需重新确认并启用'
}
function toggleGroupSelection(id:string) {
  batchScope.value='groups'
  const index=selectedGroups.value.indexOf(id)
  if(index>=0) selectedGroups.value.splice(index,1); else selectedGroups.value.push(id)
}
function toggleAllGroups(event:Event) {
  batchScope.value='groups'
  const checked=(event.target as HTMLInputElement).checked, ids=groupPageGroups.value.map(g=>g.id)
  if(checked) selectedGroups.value=[...new Set([...selectedGroups.value,...ids])]
  else selectedGroups.value=selectedGroups.value.filter(id=>!ids.includes(id))
}
function editGroupById(id:string) {
  const group=videoGroups.value.find(g=>g.id===id)
  if(!group)return
  edit.value=null; groupEdit.value=JSON.parse(JSON.stringify(group))
}
async function moveVideoGroup() {
  if(!edit.value)return
  const row=await api('/assets/'+edit.value.id+'/group','POST',{group_id:videoGroupTarget.value||null})
  await refreshAssets(); openAsset(row); notice.value='已调整视频归组'
}
let recordsRequest=0
async function refreshRecords() {
  const request=++recordsRequest
  const data = await api(`/records?kind=${recordKind.value}&parent=${parent.value}&q=${encodeURIComponent(recordQuery.value)}&status=${recordStatus.value}&page=${page.value}`)
  if(request!==recordsRequest || tab.value!==tabs[3])return
  records.value = data.items; total.value = data.total
}
async function loadTab() {
  const status = await api('/sessions/current'); active.value = !!status.session
  avatars.value = await api('/avatars')
  // 会话期间后台锁定在正在开播的数字人，避免误改其他人物的素材或误以为可以换人。
  if (status.session?.avatar_id) avatarId.value = status.session.avatar_id
  if (!avatarId.value) avatarId.value = avatars.value[0]?.id || ''
  else if (!avatars.value.some(a => a.id === avatarId.value)) {
    // 列表可能来自旧缓存（刚新建数字人时尤其明显）；只有该编号确实不存在才回退。
    try { await api('/avatar?avatar_id=' + encodeURIComponent(avatarId.value)) }
    catch { avatarId.value = avatars.value[0]?.id || '' }
  }
  if (avatarId.value) localStorage.setItem('woai-avatar', avatarId.value)
  const owner = encodeURIComponent(avatarId.value)
  if (tab.value === tabs[0]) {
    avatar.value = pick(await api('/avatar?avatar_id=' + owner), avatarFields)
    if(!avatar.value.voice_mode) avatar.value.voice_mode='preset'
    if(!avatar.value.voice_params) avatar.value.voice_params={}
    if(!avatar.value.initial_idle) avatar.value.initial_idle=''
    if(!avatar.value.render_resolution) avatar.value.render_resolution='1080p'
    saved.value = JSON.stringify(avatar.value)
    services.value = await api('/model-services'); poolOptions.value = await api('/pool-options?avatar_id=' + owner); voiceCatalog.value = await api('/voices'); await refreshAssets()
  } else if (tab.value === tabs[1]) services.value = await api('/model-services')
  else if (tab.value === tabs[2]) {
    resolution.value = (await api('/avatar?avatar_id=' + owner)).render_resolution || '1080p'
    await refreshAssets()
  }
  else if (tab.value === tabs[4]) playback.value = await api('/playback-settings')
  else if (tab.value === tabs[6] || tab.value === tabs[8]) {const s=await api('/scenes?avatar_id='+owner);scenes.value=s.items;sceneId.value=s.selected}
  else if (tab.value === tabs[5] || tab.value === tabs[7]) return
  else await refreshRecords()
}
async function navigate(next: string) {
  if(chainDirty.value && !window.confirm('视频链有未保存修改，确定离开？')) return
  if(planningDirty.value) await planningRef.value?.flush()
  if (next === tab.value) return
  if (promptDirty.value && !window.confirm('提示词草稿尚未保存，离开后会丢失。继续离开？')) return
  if (dirty.value) { pendingTab.value = next; unsavedDialog.value = true; return }
  tab.value = next; page.value = 1; localStorage.setItem('woai-tab', next); await loadTab()
}
async function saveAvatar() {
  await api('/avatar?avatar_id=' + encodeURIComponent(avatarId.value), 'PUT', avatar.value); saved.value = JSON.stringify(avatar.value)
  avatars.value = await api('/avatars')
  notice.value = active.value ? '已保存，后续接纳任务使用新配置，现有任务保持不变' : '已保存'
}
function resetBatch() { batchId.value=''; batchAvatar.value=''; uploadResults.value=[]; uploadFiles.clear(); pendingFiles.value=[]; uploadDone.value=0; assetBatch.value=''; page.value=1 }
async function applyResolution(event: Event) {
  const select = event.target as HTMLSelectElement
  const next = select.value, previous = resolution.value
  if (next === previous) return
  if (!confirm(`将把当前数字人的全部视频按“${resolutionLabel(next)}”从原片重新转码并重建口型缓存。旧分辨率缓存保留，处理期间素材不可启用。继续？`)) {
    select.value = previous
    return
  }
  await run(async () => {
    const result = await api('/avatars/' + encodeURIComponent(avatarId.value) + '/resolution', 'POST', {resolution: next})
    resolution.value = result.render_resolution
    page.value = 1
    await refreshAssets()
    notice.value = `已切换为${resolutionLabel(result.render_resolution)}，正在重新处理 ${result.queued} 个素材；旧分辨率缓存保留`
  })
  if (resolution.value !== next) select.value = resolution.value
}
async function switchAvatar(event: Event) {
  const select = event.target as HTMLSelectElement
  const next = select.value
  if (next === avatarId.value) return
  if (dirty.value && !confirm('当前数字人有未保存改动，切换后将放弃这些改动。继续切换？')) {
    select.value = avatarId.value
    return
  }
  expandedGroup.value=''; groupAssets.value=[]; groupAssetTotal.value=0; importGroup.value=''; groupPage.value=1; avatarId.value = next; localStorage.setItem('woai-avatar', next); selectedGroups.value=[]; selectedAssets.value=[]; resetBatch()
  await run(loadTab)
}
async function switchPlanningAvatar(id:string) {
  await planningRef.value?.flush(); planningTarget.value=''
  if(active.value && avatarId.value!==id){error.value='会话中不能切换数字人';return}
  avatarId.value=id; localStorage.setItem('woai-avatar',id); resetBatch(); await loadTab()
}
async function editPlannedAsset(row:Row) {
  const checked=await api('/assets/'+row.id+'/check','POST')
  await refreshAssets(); openAsset(checked)
}
async function createAvatar() {
  if (dirty.value && !confirm('当前数字人有未保存改动，新建后将放弃这些改动。继续？')) return
  const name = (prompt('请输入新数字人名称（1～30字）') || '').trim()
  if (!name) return
  const row = await api('/avatars', 'POST', {name})
  avatarId.value = row.id; localStorage.setItem('woai-avatar', row.id)
  avatars.value = await api('/avatars'); resetBatch()
  await loadTab(); notice.value = '已新建数字人，请继续配置人设、音色和素材'
}
async function deleteAvatar() {
  const row = avatars.value.find(a => a.id === avatarId.value)
  if (!row) return
  if (!confirm(`删除数字人“${row.name}”？其视频素材将移出平台（原文件保留），历史运行记录保留。`)) return
  await api('/avatars/' + encodeURIComponent(avatarId.value), 'DELETE')
  avatars.value = await api('/avatars')
  avatarId.value = avatars.value[0]?.id || ''; localStorage.setItem('woai-avatar', avatarId.value)
  resetBatch(); await loadTab(); notice.value = '已删除数字人'
}
async function savePlayback() {
  playback.value = await api('/playback-settings','PUT', {fit_speed_max:Number(playback.value.fit_speed_max),selection_weights:playback.value.selection_weights})
  notice.value = '已保存，后续接纳任务使用新的播放倍率上限；现有任务保持原设置'
}
async function leave(save: boolean) {
  await run(async () => { if (save) await saveAvatar(); else avatar.value = JSON.parse(saved.value)
    unsavedDialog.value = false; tab.value = pendingTab.value; await loadTab() })
}
async function saveService(s: Row) {
  await api('/model-services/' + s.id, 'PUT', {provider:s.provider,endpoint:s.endpoint,model:s.model,api_key:s.newKey ?? null,clear_key:!!s.clearKey,...(s.id==='lip_sync'?{gfpgan:!!s.gfpgan,render_fps:Number(s.render_fps||25)}:{})})
  services.value = await api('/model-services'); notice.value = '已保存，请重新检查；更换TTS后须重新选择音色'
}
async function checkService(s: Row) { await api(`/model-services/${s.id}/check`, 'POST'); services.value = await api('/model-services') }
function objectUrl(obj: Row | undefined) { return obj?.checksum ? '/api/objects/' + obj.checksum : '' }
async function voicePreview() {
  const design=avatar.value.voice_mode==='design'
  const params={...avatar.value.voice_params}
  if(mimoVoice.value)params.instruct=[params.instruct,`用${previewEmotion.value}的语气说。`].filter(Boolean).join('；')
  const response=await authFetch(design?'/api/voices/preview':'/api/voice-preview',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(design?{text:previewText.value,params}:{text:previewText.value,emotion:previewEmotion.value,voice:avatar.value.voice,voice_params:avatar.value.voice_params})})
  if(!response.ok)throw new Error((await response.json()).detail)
  if(previewAudio.value)URL.revokeObjectURL(previewAudio.value)
  previewAudio.value=URL.createObjectURL(await response.blob())
}
async function rollVoice() {
  roll.value = await api('/voices/roll','POST',{})
  rollAudio.value=''; rollResolved.value=null
}
function decodeHeader(value:string|null){ try { return decodeURIComponent(value || '') } catch { return value || '' } }
async function previewRoll() {
  if(!roll.value) return
  const response=await authFetch('/api/voices/preview',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({text:rollText.value,params:roll.value.params})})
  if(!response.ok)throw new Error((await response.json()).detail)
  const voice=decodeHeader(response.headers.get('X-Voice'))
  rollResolved.value = voice ? {voice, gender:response.headers.get('X-Voice-Gender'), age:response.headers.get('X-Voice-Age'),
    accent:response.headers.get('X-Voice-Accent'), seed:response.headers.get('X-Seed')} : null
  if(rollAudio.value)URL.revokeObjectURL(rollAudio.value)
  rollAudio.value=URL.createObjectURL(await response.blob())
}
function adoptVoice(){
  if(!roll.value)return
  const params={...roll.value.params}
  if(rollResolved.value){
    if(rollResolved.value.voice) params.voice=rollResolved.value.voice
    if(rollResolved.value.gender) params.gender=rollResolved.value.gender
    if(rollResolved.value.age) params.age=rollResolved.value.age
    if(rollResolved.value.accent) params.accent=decodeHeader(rollResolved.value.accent)
    if(rollResolved.value.seed) params.seed=Number(rollResolved.value.seed)
  }
  avatar.value.voice_mode='design'
  avatar.value.voice_params=params
  avatar.value.voice=params.instruct || params.voice
  avatar.value.voice_service_version=services.value.find(s=>s.id==='tts')?.version
  rollDialog.value=false
}
async function uploadEndpoint(side: 'start'|'end', event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0]
  if (!file || !edit.value) return
  const form = new FormData(); form.append('file', file)
  const row = await api(`/assets/${edit.value.id}/endpoints/${side}`, 'POST', form)
  edit.value.head = row.head; edit.value.tail = row.tail
  notice.value = side === 'start' ? '已更新首帧，请重新确认端点' : '已更新尾帧，请重新确认端点'
}
async function retry(row: Row) {
  const data = new FormData(); data.append('file',uploadFiles.get(row.id)!)
  try {
    const result = await api(`/import-batches/${batchId.value}/items/${row.id}`, 'POST',data)
    if (result.avatar_id && result.avatar_id !== avatarId.value) {
      throw new Error(`素材被保存到其他数字人（${result.avatar_id}），请刷新后重新上传`)
    }
    Object.assign(row, result)
  }
  catch(e) { row.status = 'failed'; row.error = String(e) }
}
async function saveAsset(keepOpen = false) {
  if (!edit.value) return
  const safeEnds = safeEndsText.value.split(/[,，\s]+/).filter(Boolean).map(Number).filter(n => Number.isFinite(n) && n > 0)
  const loopEnd = edit.value.loop_end === '' || edit.value.loop_end == null ? null : Number(edit.value.loop_end)
  const row=await api('/assets/'+edit.value.id,'PUT',{...pick(edit.value,assetFields),
    loop_start:Number(edit.value.loop_start||0),loop_end:loopEnd,safe_ends:safeEnds,
    advanced_confirmed:!!edit.value.advanced_confirmed,confirmed:true})
  if(keepOpen)openAsset(row,true);else edit.value=null; await refreshAssets(); planningRefresh.value++; notice.value='已保存';return row
}
function openAsset(row: Row, planned = false) {
  if(!planned)plannedChecks.value=[]
  const group=videoGroups.value.find(g=>g.id===row.group_id)
  edit.value = JSON.parse(JSON.stringify({...row,group_name:row.group_name||group?.name,group_description:row.group_description??group?.description??row.description??''}))
  sceneTarget.value=sceneId.value
  videoGroupTarget.value=row.group_id||''
  safeEndsText.value = (row.safe_ends || []).join(', ')
}
function previewLoaded() {
  const video = previewVideo.value, row = preview.value
  if (!video || !row || row.loop_end == null) return
  video.currentTime = Number(row.trim_start || 0) + Number(row.loop_start || 0)
}
function previewTick() {
  const video = previewVideo.value, row = preview.value
  if (!video || !row || row.loop_end == null) return
  const start = Number(row.trim_start || 0), end = Number(row.trim_start || 0) + Number(row.loop_end)
  if (video.currentTime >= end - 0.02) video.currentTime = start + Number(row.loop_start || 0)
}
async function checkAsset(a: Row) {
  rowErrors.value[a.id]=''
  try {if(!backendUpdated.value)throw new Error('控制服务尚未加载新版素材处理接口，请重启项目后重试');await api(`/assets/${a.id}/process`,'POST');await refreshAssets();notice.value='已处理：补齐检查、转码、白平衡和缓存；已完成步骤自动跳过，排队任务完成后更新结果'}
  catch(e){rowErrors.value[a.id]=e instanceof Error?e.message:String(e);throw e}
}
async function toggle(a: Row) {
  rowErrors.value[a.id]=''
  try {await api(`/assets/${a.id}/enabled`,'POST',{enabled:!a.enabled});await refreshAssets();notice.value=a.enabled?'已停用':'已启用'}
  catch(e){rowErrors.value[a.id]=e instanceof Error?e.message:String(e);throw e}
}
const batchScopeReady = computed(()=>batchScope.value==='filter'||(batchScope.value==='groups'?selectedGroups.value.length>0:selectedAssets.value.length>0))
function batchBody(){
  const flag=assetEnabled.value===''?null:assetEnabled.value==='true'
  return {avatar_id:avatarId.value,q:query.value,purpose:purpose.value,status:assetStatus.value,emotion:assetEmotion.value,
    filter_enabled:flag,batch_id:assetBatch.value,color_warning:colorWarning.value,
    group_ids:batchScope.value==='groups'?[...selectedGroups.value]:[],asset_ids:batchScope.value==='videos'?[...selectedAssets.value]:[]}
}
async function batchCheck(force=false){
  if(!backendUpdated.value)throw new Error('控制服务尚未加载新版素材处理接口，请重启项目后重试')
  if(force && (batchScope.value==='filter'||!batchScopeReady.value))throw new Error('请先勾选要强制更新的视频或视频组')
  if(force && !forceProcessSupported.value)throw new Error('控制服务尚未加载强制批量更新功能，请重启后端后重试')
  if(!updateQueueSupported.value||!updateQueueRef.value)throw new Error('控制服务尚未加载统一更新队列，请重启后端后重试')
  batchReport.value='正在提交统一更新队列…'
  let r:Row
  try{r=await updateQueueRef.value.submit({...batchBody(),force})}
  catch(e){batchReport.value='本次提交未完成确认，请在更新队列查看具体提示。';throw e}
  batchReport.value=`本次新增接收 ${r.processed.length} 条${r.skipped?.length?'；'+r.skipped.length+' 条已在队列中，未新增重复记录':''}。请在“更新队列”查看进行中、完成或失败结果。`
  await refreshAssets()
}
function updateQueueChanged(){if(tab.value===tabs[2]&&avatarId.value)void refreshAssets().catch(e=>{error.value=String(e)})}
async function batchToggle(flag:boolean){
  batchReport.value=''
  const r=await api('/assets/batch/enabled','POST',{...batchBody(),enabled:flag})
  await refreshAssets()
  const reasons=(r.skipped||[]).slice(0,3).map((s:Row)=>s.reason).join('；')
  batchReport.value=`已${flag?'启用':'停用'} ${r.updated.length}/${r.total} 个${r.skipped?.length?`；${r.skipped.length} 个未变更（${reasons}）`:''}`
}
async function remove(a: Row) {
  rowErrors.value[a.id]=''
  if (confirm(`移除“${a.name}”？该视频及其正向/反向视频会一起移除；同组其它视频保留；用户原文件保留。`)) {
    try { await api('/assets/'+a.id,'DELETE'); await refreshAssets(); planningRefresh.value++; notifyAssetsChanged() }
    catch(e){ rowErrors.value[a.id]=e instanceof Error?e.message:String(e); throw e }
  }
}
async function addPose(asset?: Row, side?: string) {
  if (!poseName.value.trim()) throw new Error('请填写姿态名称')
  const row = await api('/pose-states','POST',{name:poseName.value,description:poseDescription.value.trim(),chain_only:poseChainOnly.value,asset_id:asset?.id,side,avatar_id:avatarId.value})
  poses.value = await api('/pose-states?avatar_id=' + encodeURIComponent(avatarId.value)); poseName.value=''; poseDescription.value=''; if (edit.value && side) edit.value[side] = row.id
}
async function savePose(row: Row) {
  await api('/pose-states/'+row.id,'PUT',{name:row.name,description:row.description||'',chain_only:!!row.chain_only})
  poses.value = await api('/pose-states?avatar_id=' + encodeURIComponent(avatarId.value))
  notice.value='姿态说明已保存；素材策划新建批次时会默认继承'
}
async function bindReference(id: string, event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0]; if(!file) return
  const body = new FormData(); body.append('file',file); await api(`/pose-states/${id}/reference`,'POST',body); await refreshAssets()
}
async function inspect() { checks.value = await api('/sessions/check?avatar_id=' + encodeURIComponent(avatarId.value)) }
async function showRecord(row: Row) {
  if (row.kind === 'session') { parent.value=row.id; recordKind.value='message'; page.value=1; await refreshRecords(); return }
  detail.value=row; events.value = await api('/events' + (row.kind==='task' ? '?task_id='+row.id : ''))
  if(row.kind==='message') { const result=await api('/messages/'+row.id);detail.value=result;events.value=result.events||[] }
}
let filterTimer: ReturnType<typeof setTimeout> | undefined
watch([query,purpose,assetEmotion,assetStatus,assetEnabled,assetBatch],()=>{
  if(tab.value!==tabs[2])return
  page.value=1;groupPage.value=1;selectedGroups.value=[];selectedAssets.value=[];batchReport.value=''
  if(filterTimer)clearTimeout(filterTimer)
  filterTimer=setTimeout(()=>{void refreshAssets().catch(e=>{error.value=String(e)})},180)
})
watch([recordKind,recordQuery,recordStatus],()=>{
  if(tab.value!==tabs[3])return
  page.value=1
  if(filterTimer)clearTimeout(filterTimer)
  filterTimer=setTimeout(()=>{void refreshRecords().catch(e=>{error.value=String(e)})},180)
})
onMounted(() => {
  window.addEventListener('focus', onWindowFocus)
  document.addEventListener('visibilitychange', onVisibilityChange)
  run(async () => {const boot=await api('/bootstrap');simulation.value=boot.simulation;generationQueue.start();await loadTab()})
})
onUnmounted(()=>{if(filterTimer)clearTimeout(filterTimer);window.removeEventListener('focus', onWindowFocus);document.removeEventListener('visibilitychange', onVisibilityChange);generationQueue.stop()})
window.addEventListener('beforeunload', e => { if(dirty.value || edit.value || promptDirty.value || planningDirty.value || chainDirty.value) { e.preventDefault(); e.returnValue='' } })
window.addEventListener('storage', e => {
  // 同一浏览器多个后台标签页共享所选数字人，避免在旧标签页把素材传到上一个人物。
  if (e.key === 'woai-assets-changed') {
    if (tab.value === tabs[2]) void refreshAssets().catch(err => { error.value = String(err) })
    planningRefresh.value++
    return
  }
  if (e.key === 'woai-avatar' && e.newValue && e.newValue !== avatarId.value && !active.value) {
    if(planningDirty.value){error.value='另一个页面切换了人物，当前策划草稿尚未保存，请先保存再切换';return}
    avatarId.value = e.newValue; resetBatch(); run(loadTab)
  }
})

async function openPlanningGroup(id:string){await planningRef.value?.flush();await refreshAssets();const group=videoGroups.value.find(g=>g.id===id);if(!group)throw new Error('视频组已移除或不在当前场景');groupEdit.value=JSON.parse(JSON.stringify(group))}
async function onPlanningAssetsChanged(){ if(avatarId.value) await refreshAssets(); notifyAssetsChanged() }
async function openPlannedChecks(items:Row[]){await planningRef.value?.flush();plannedChecks.value=items;plannedIndex.value=0;await openPlannedCurrent()}
async function openPlannedCurrent(){const item=plannedCurrent.value;if(!item){edit.value=null;return}await refreshAssets();const row=await api('/assets/'+item.asset.id+'/check','POST');openAsset(row,true)}
async function advancePlanned(){planningRefresh.value++;plannedIndex.value++;if(plannedIndex.value>=plannedChecks.value.length){edit.value=null;plannedChecks.value=[];notice.value='本轮首尾检查完成，可到视频素材统一处理与启用'}else await openPlannedCurrent()}
async function savePlanned(){if(!plannedCurrent.value||!edit.value)return;await saveAsset(true);await advancePlanned()}
async function locateGeneration(job:Row){await planningRef.value?.flush();if(active.value&&(avatarId.value!==job.avatar_id||sceneId.value!==(job.scene_id||'')))throw new Error('直播中不能切换人物或场景');avatarId.value=job.avatar_id;localStorage.setItem('woai-avatar',avatarId.value);const data=await api('/scenes?avatar_id='+encodeURIComponent(avatarId.value));if(data.selected!==(job.scene_id||''))await api('/avatars/'+avatarId.value+'/scene','POST',{scene_id:job.scene_id||''});planningTarget.value=job.parent;tab.value=tabs[6];localStorage.setItem('woai-tab',tab.value);await loadTab();await nextTick();queueVisible.value=false}

</script>

<template>
  <div class="shell">
    <aside><div class="brand">WOAI <span>LIVE</span></div><p class="sub">数字人互动平台 · v1.1</p><div class="module-switch"><button :class="{active:module==='live'}" @click="switchModule('live')">数字人直播</button><button :class="{active:module==='drama'}" @click="switchModule('drama')">短剧创作</button><button :class="{active:module==='settings'}" @click="switchModule('settings')">系统设置</button></div><nav v-if="module==='live'"><button v-for="t in tabs" :key="t" :class="{selected:tab===t}" @click="run(()=>navigate(t))">{{ t }}</button></nav><nav v-else-if="module==='drama'"><button v-for="item in dramaNav" :key="item[0]" :class="{selected:dramaView===item[0]}" @click="openDramaView(item[0])"><span class="navicon">{{item[1]}}</span> {{item[2]}}</button></nav><div v-if="module==='live'" class="aside-foot">本机管理 · 单人物<br>真实模型验收留待目标机</div><div v-else-if="module==='drama'" class="aside-foot">短剧创作 · 项目与分镜<br>数据与直播隔离</div><div v-else class="aside-foot">系统设置 · 模型与提示词<br>运行模式统一入口</div></aside>
    <main v-if="module==='live'">
      <header><div><p class="eyebrow">管理后台 / {{ tab }}</p><h1>{{ tab }}</h1></div><div class="toolbar"><button @click="queueVisible=true">视频生成队列</button><AssetUpdateQueue ref="updateQueueRef" :api="api" @changed="updateQueueChanged" /><button :disabled="busy||openingWorkbench" @click="run(openWorkbench)">{{openingWorkbench?'正在打开…':'打开工作台 ↗'}}</button></div></header>
      <div v-if="simulation" class="banner">模拟后端已启用 · 测试音与合成画面，仅验证流程、编排和异常，不代表真实语音、口型或性能通过</div>
      <div v-if="active" class="banner">会话进行中：素材、姿态和模型服务只读。人设与音色保存仅影响后续接纳任务。</div>
      <p v-if="generationQueue.error.value&&!queueVisible" class="error" role="alert">生成队列：{{generationQueue.error.value}}</p>
      <div v-if="tab===tabs[8]" class="panel toolbar"><strong>数字人</strong><select :value="avatarId" :disabled="active||busy||chainDirty" @change="switchAvatar($event)"><option v-for="a in avatars" :key="a.id" :value="a.id">{{a.name}}</option></select><strong>场景</strong><select :value="sceneId" :disabled="active||busy||chainDirty" @change="run(()=>selectScene($event))"><option v-for="s in scenes" :key="s.id" :value="s.id">{{s.name}}</option></select><button :disabled="active||busy||chainDirty" @click="run(createScene)">新建场景</button><button :disabled="active||busy||chainDirty||!currentScene" @click="sceneEditor={...currentScene}">编辑场景</button></div>
      <PromptManager v-if="tab===tabs[7]" :api="api" :avatars="avatars" :avatar-id="avatarId" @dirty="promptDirty=$event" />
      <div v-if="avatarId && (tab===tabs[0] || tab===tabs[6])" class="panel toolbar"><strong>当前场景</strong><select :value="sceneId" :disabled="active||busy||chainDirty" @change="run(()=>selectScene($event))"><option v-for="s in scenes" :key="s.id" :value="s.id">{{s.name}}</option></select><button :disabled="active||busy||chainDirty" @click="run(createScene)">新建场景</button><button :disabled="active||busy||chainDirty||!currentScene" @click="sceneEditor={...currentScene}">编辑场景</button><span class="muted">开播沿用当前场景；素材、动作与候选按场景隔离。历史素材可在编辑中归类。</span></div>
      <p v-if="error" class="error" role="alert">{{ error }}</p><p v-if="notice" class="notice" role="status">{{ notice }}</p>
      <section v-if="tab===tabs[0]" class="panel form">
        <div class="toolbar">
          <span>数字人</span>
          <select :value="avatarId" :disabled="active||busy" @change="switchAvatar($event)">
            <option v-for="a in avatars" :key="a.id" :value="a.id">{{a.id===avatarId ? (avatar.name||a.name) : a.name}}</option>
          </select>
          <button :disabled="active||busy" @click="run(createAvatar)">新建数字人</button>
          <button :disabled="active||busy||avatars.length<=1" @click="run(deleteAvatar)">删除数字人</button>
          <span v-if="active" class="muted">会话进行中：已锁定当前开播数字人，结束会话后才能切换或修改名称与素材池。</span>
        </div>
        <label>数字人名称<input v-model="avatar.name" maxlength="30" :disabled="active"></label>
        <label>人设介绍<textarea v-model="avatar.persona" rows="7" maxlength="10000" placeholder="描述性格、背景、说话方式与边界"></textarea></label>
        <AvatarImages v-if="avatarId" :key="avatarId" :avatar-id="avatarId" :api="api" />
        <p v-if="staleVoice" class="notice">TTS配置已变化，请重新选择音色。<button :disabled="active" @click="resetVoice">使用当前TTS重新选择</button></p>
        <div class="grid"><label>音色来源<select v-model="avatar.voice_mode" :disabled="active" @change="changeVoiceMode"><option v-if="(voiceCatalog.modes||[]).includes('preset')" value="preset">预设音色</option><option v-if="(voiceCatalog.modes||[]).includes('design')" value="design">{{mimoVoice?'文字设计音色':'设计音色（抽卡）'}}</option></select></label><label>近期记忆轮数<input v-model.number="avatar.memory_rounds" type="number" min="0" max="20"></label></div>
        <div v-if="avatar.voice_mode==='preset'" class="grid"><label>预置音色（选填）<select v-model="avatar.voice" @change="avatar.voice_service_version=services.find(s=>s.id==='tts')?.version"><option value="">暂不指定</option><option v-for="v in (voiceCatalog.preset && voiceCatalog.preset.items) || []" :key="v.id" :value="v.id">{{v.name}} · {{v.description}}</option></select></label></div>
        <label v-else-if="mimoVoice">音色描述<textarea v-model="avatar.voice_params.description" maxlength="2000" :disabled="active" placeholder="例如：年轻明亮的中文女声，咬字轻巧，带一点俏皮感。"></textarea></label>
        <div v-else class="toolbar"><button :disabled="active" @click="rollDialog=true;run(rollVoice)">音色抽卡</button><span class="muted">{{avatar.voice?'已采用：'+avatar.voice:'尚未抽取'}}</span></div>
        <label v-if="mimoVoice">语气与风格（选填）<textarea v-model="avatar.voice_params.instruct" maxlength="2000" :disabled="active" placeholder="例如：自然亲切，语速稍快。正式回复会叠加当前情绪。"></textarea></label>
        <label class="check"><input v-model="avatar.overlay" type="checkbox">显示当前回复弹幕</label>
        <details><summary>音色试听</summary><div class="form"><label>试听文本<textarea v-model="previewText" maxlength="200" :disabled="active"></textarea></label><div class="toolbar"><select v-model="previewEmotion" :disabled="active"><option v-for="e in ['平静','开心','安慰','疑问']">{{e}}</option></select><button :disabled="active||busy||staleVoice||(avatar.voice_mode==='preset'?!avatar.voice:(mimoVoice&&!avatar.voice_params.description?.trim()))||!previewText.trim()" @click="run(voicePreview)">{{busy?'生成中':'生成试听'}}</button></div><audio v-if="previewAudio" :src="previewAudio" controls></audio><p class="muted">{{mimoVoice?'试听调用MiMo云端接口，会产生API用量。保存后正式回复沿用相同音色与风格。':'模拟模式只生成测试音，不证明情绪音效。'}}会话运行时禁用试听。</p></div></details>
        <h3>场景设置 · {{currentScene?.name||'历史待整理'}}</h3><p>服装与外貌：{{currentScene?.appearance||'尚未填写'}}</p><p>场景与背景：{{currentScene?.background||'尚未填写'}}</p><button :disabled="active||busy" @click="sceneEditor={...currentScene}">编辑场景说明</button>
        <div class="grid">
          <label>本场景初始待机视频组（选填）<select v-model="avatar.initial_idle" :disabled="active"><option value="">自动选择待机入口</option><option v-for="a in idleCandidates" :value="a.id">{{a.name}} · {{a.start}}→{{a.end}}</option></select></label>
          <div class="muted">待机候选 {{idleCandidates.length}} 个 · 说话候选 {{speakingCandidateCount}} 个<br>候选由已启用素材自动生成，实际动作在回复时按姿态、情绪和近期使用实时编排。</div>
        </div>
        <p class="muted">不再需要手动勾选素材池：待机候选包含已启用的待机/衔接素材，说话候选包含已启用且允许说话的素材。无素材时先导入、确认端点并启用。</p>
        <footer><button class="primary" :disabled="!dirty||busy" @click="run(saveAvatar)">保存</button><button :disabled="!dirty||busy" @click="avatar=JSON.parse(saved)">取消</button><button @click="run(inspect)">检查开始条件</button></footer>
      </section>
      <section v-if="tab===tabs[1]" class="cards">
        <article class="panel" v-for="s in services" :key="s.id"><h2>{{ ({llm:'语言模型',tts:'语音合成',lip_sync:'本地口型处理'} as Row)[s.id] }}</h2><div class="form"><label>已实现后端<select v-model="s.provider" :disabled="active" @change="changeProvider(s)"><option v-if="simulation" value="mock">模拟后端（非真实模型）</option><option v-if="s.id==='llm'" value="deepseek">DeepSeek 非思考</option><option v-if="s.id==='tts'" value="mimo_tts">MiMo 云端语音合成</option><option v-if="s.id==='tts'" value="qwen3_tts">本地 Qwen3-TTS 服务（本项目）</option><option v-if="s.id==='lip_sync'" value="musetalk">本地 MuseTalk 对口型服务（本项目）</option></select></label><label>服务地址<input v-model="s.endpoint" :disabled="active" :placeholder="s.id==='lip_sync'?'示例：http://127.0.0.1:8770':s.id==='tts'?'示例：http://127.0.0.1:8771':'https://api.deepseek.com'"></label><label v-if="s.provider==='mimo_tts'">模型<select v-model="s.model" :disabled="active"><option value="mimo-v2.5-tts">mimo-v2.5-tts · 预置音色</option><option value="mimo-v2.5-tts-voicedesign">mimo-v2.5-tts-voicedesign · 文字设计音色</option></select></label><label v-else-if="s.id==='llm'">模型<input v-model="s.model" :disabled="active"></label><label>密钥<input v-model="s.newKey" type="password" :disabled="active" :placeholder="s.has_key?'已设置，留空沿用':'未设置'" autocomplete="new-password"></label><label class="check"><input type="checkbox" v-model="s.clearKey" :disabled="active">清除密钥</label><template v-if="s.id==='lip_sync' && s.provider==='musetalk'"><label class="check"><input type="checkbox" v-model="s.gfpgan" :disabled="active">GFPGAN 人脸增强</label><p class="muted">增强口型处理后的人脸细节，开启会增加渲染耗时。保存后用于后续任务；会话期间不可修改。</p><label>口型渲染帧率<select v-model.number="s.render_fps" :disabled="active"><option :value="25">25fps · 默认画质</option><option :value="12">12fps · 实验提速（每两帧生成一次嘴型）</option></select></label><p class="muted">12fps 会明显缩短单句 UNet 渲染时间，身体画面仍为 25fps；嘴型更新频率降低。保存后用于后续任务；会话期间不可修改。</p></template><p>{{s.checked?'可用':'未检查 / 不可用'}} · {{s.summary}}</p><footer><button :disabled="active||busy" @click="run(()=>saveService(s))">保存</button><button :disabled="active||busy" @click="run(()=>checkService(s))">处理</button></footer><p v-if="s.provider==='mimo_tts'" class="muted">基础地址：https://api.xiaomimimo.com/v1。填入MiMo API Key后保存；检查会进行一次短句合成。无需启动本地TTS。切换模型后，请到数字人设置重新选择音色。</p><p v-else class="muted">本地 MuseTalk 需先启动（http://127.0.0.1:8770），本地 TTS 需先启动（http://127.0.0.1:8771）；真实模型不以模拟检查结果冒充就绪。见 TTS_API.md。</p></div></article>
      </section>
      <section v-if="tab===tabs[2]" class="assets-page">
        <section class="panel asset-overview">
          <div class="toolbar">
            <span>数字人</span>
            <select :value="avatarId" :disabled="active||busy" @change="switchAvatar($event)">
              <option v-for="a in avatars" :key="a.id" :value="a.id">{{a.name}}</option>
            </select>
            <template v-if="avatarId"><strong>当前场景</strong><select :value="sceneId" :disabled="active||busy" @change="run(()=>selectScene($event))"><option v-for="s in scenes" :key="s.id" :value="s.id">{{s.name}}</option></select><button :disabled="active||busy" @click="run(createScene)">新建场景</button><button :disabled="active||busy||!currentScene" @click="sceneEditor={...currentScene}">编辑场景</button><span class="muted">开播沿用当前场景；素材、动作与候选按场景隔离。历史素材可在编辑中归类。</span></template>
          </div>
          <div class="toolbar">
            <span>统一分辨率</span>
            <select :value="resolution" :disabled="active||busy" @change="applyResolution">
              <optgroup label="默认预设">
                <option v-for="r in availableRes.presets" :key="r.value" :value="r.value">{{r.label}}</option>
              </optgroup>
              <optgroup v-if="(availableRes.custom || []).length" label="自定义分辨率（来自已上传视频）">
                <option v-for="r in availableRes.custom" :key="r.value" :value="r.value">{{r.label}}（{{r.count}} 个素材）</option>
              </optgroup>
            </select>
            <button :disabled="busy" @click="run(inspect)">检查开播条件</button>
            <span class="muted">视频素材和姿态按数字人分开管理。</span>
          </div>
          <div class="asset-stats">
            <span><strong>{{assetCounts.total}}</strong><small>素材</small></span>
            <span><strong>{{assetCounts.enabled}}</strong><small>已启用</small></span>
            <span :class="{warn:assetCounts.needs_check}"><strong>{{assetCounts.needs_check}}</strong><small>待检查</small></span>
            <span :class="{warn:assetCounts.needs_cache}"><strong>{{assetCounts.needs_cache}}</strong><small>待缓存</small></span>
            <span :class="{warn:assetCounts.color_warning}"><strong>{{assetCounts.color_warning}}</strong><small>白平衡需复查</small></span>
          </div>

        </section>

        <section class="panel batch-console">
          <div class="asset-list-heading">
            <div><h2>批量处理</h2><p class="muted">一次补齐检查、转码、白平衡和缓存；已完成步骤跳过。批量操作始终与当前筛选取交集。</p></div>
            <span class="muted" v-if="batchScope==='filter'">当前筛选结果 {{total}} 个素材</span>
            <span class="muted" v-else>已勾选 {{batchScope==='groups'?selectedGroups.length:selectedAssets.length}} {{batchScope==='groups'?'个视频组':'个视频'}}</span>
          </div>
          <div class="toolbar">
            <label class="inline-label">范围
              <select v-model="batchScope" :disabled="busy">
                <option value="filter">当前筛选结果</option>
                <option value="groups">已勾选的视频组</option><option value="videos">已勾选的视频</option>
              </select>
            </label>
            <button class="primary" :disabled="active||busy||!batchScopeReady||total===0" @click="run(batchCheck)">批量处理</button>
            <button :disabled="active||busy||batchScope==='filter'||!batchScopeReady||total===0" @click="run(()=>batchCheck(true))">强制批量更新</button>
            <button :disabled="active||busy||!batchScopeReady||total===0" @click="run(()=>batchToggle(true))">全部启用（范围内未启用）</button>
            <button :disabled="active||busy||!batchScopeReady||total===0" @click="run(()=>batchToggle(false))">批量停用</button>
          </div>
          <p class="muted">普通处理可覆盖当前筛选的所有分页；强制批量更新仅作用于勾选的视频组或视频，并重新校正、转码、准备缓存及检查。启用受阻时显示具体原因。</p>
          <p v-if="batchReport" class="notice" role="status">{{batchReport}}</p>
        </section>

        <section class="panel">
          <div class="asset-list-heading"><h2>视频组</h2><div class="toolbar"><button :disabled="active||busy||!avatarId" @click="createGroup">新建组</button><button :disabled="busy||!avatarId" @click="run(refreshAssets)">刷新列表</button><button class="primary" :disabled="active||!avatarId" @click="openUpload">上传视频</button></div></div>
          <div class="toolbar">
            <input v-model="query" placeholder="搜索素材名称或编号">
            <select v-model="purpose"><option value="">全部用途</option><option value="idle">待机</option><option value="idle_breath">待机呼吸</option><option value="interaction">互动</option><option value="transition">衔接</option></select>
            <select v-model="assetEmotion"><option value="">全部情绪</option><option v-for="e in ['平静','开心','安慰','疑问','惊讶']">{{e}}</option></select>
            <select v-model="assetStatus"><option value="">全部状态</option><option value="available">可用</option><option value="abnormal">异常</option></select>
            <select v-model="assetEnabled"><option value="">全部启用状态</option><option value="true">已启用</option><option value="false">未启用</option></select>
            <button @click="clearAssetFilters">清除筛选</button>
          </div>
          <div class="table-wrap">
            <table>
              <thead><tr><th class="select-col"><input type="checkbox" :checked="allGroupsSelected" aria-label="全选本页视频组" @change="toggleAllGroups"></th><th>组名</th><th>编排规则</th><th>视频数</th><th>操作</th></tr></thead>
              <tbody>
                <template v-for="g in groupPageGroups" :key="g.id">
                  <tr>
                    <td class="select-col"><input type="checkbox" :checked="selectedGroups.includes(g.id)" @change="toggleGroupSelection(g.id)"></td>
                    <td>{{g.name}}<small>{{g.description}}</small></td>
                    <td>{{g.purpose}} · {{g.category}}<small>{{poseNameLabel(g.start)}} → {{poseNameLabel(g.end)}} · {{g.emotions?.join(' / ')}}</small></td>
                    <td>{{matchingGroups[g.id]}}</td>
                    <td><button :aria-expanded="expandedGroup===g.id" @click="run(()=>toggleGroupAssets(g.id))">{{expandedGroup===g.id?'收起视频':'查看视频'}}</button><button :disabled="active||busy" @click="groupEdit=JSON.parse(JSON.stringify(g))">编辑组</button></td>
                  </tr>
                  <tr v-if="expandedGroup===g.id">
                    <td colspan="5">
                      <div class="group-assets" tabindex="0" :aria-label="g.name+'的视频列表'" @scroll="groupAssetsScroll">
                        <table>
                          <thead><tr><th class="select-col"><input type="checkbox" :checked="allVideosSelected" aria-label="全选已加载的视频" @change="selectAllVideos"></th><th>素材 / 编号</th><th>视频参数 / 端点</th><th>状态与检查</th><th>操作</th></tr></thead>
                          <tbody>
                            <template v-for="a in groupAssets" :key="a.id">
                              <tr>
                                <td class="select-col"><input type="checkbox" :checked="selectedAssets.includes(a.id)" :aria-label="'选择视频 '+a.name" @change="selectVideo(a.id)"></td><td class="asset-name"><img v-if="a.head" :src="objectUrl(a.head)" class="thumb"><strong>{{a.name||a.filename}}</strong><small>{{a.code||a.id}}</small></td>
                                <td class="asset-parameters">{{a.duration?.toFixed(2)}}s<small>{{poseNameLabel(a.start)}} → {{poseNameLabel(a.end)}}</small><small>{{a.width}}×{{a.height}} · 运行 {{a.fps}}fps</small><small>分辨率：{{resolutionLabel(a.resolution)||'未记录'}}</small><small v-if="a.source_fps && a.source_fps!==a.fps">原片 {{a.source_width}}×{{a.source_height}} · {{a.source_fps}}fps</small></td>
                                <td class="asset-state">
                                  <div class="asset-state-line">
                                    <span class="state-chip" :class="assetAbnormal(a)?'state-unavailable':'state-available'">{{assetAbnormal(a)?'异常':'可用'}}</span>
                                    <span class="state-chip" :class="{on:a.enabled}">{{a.enabled?'已启用':'未启用'}}</span>
                                    <span v-if="needsColorReview(a)" class="state-chip warn">白平衡需复查</span>
                                  </div>
                                  <small v-if="a.media_state">媒体：{{mediaLabels[a.media_state]||a.media_state}}</small>
                                  <small v-if="a.allow_speech && a.lip_cache_state">口型：{{lipLabels[a.lip_cache_state]||a.lip_cache_state}}</small>
                                  <small v-if="a.error" class="error">{{a.error}}</small>
                                  <AssetChecks :asset="a"/><small :title="a.original_audio_description||'尚无声音描述'">原声：{{a.has_original_audio===true?'有':a.has_original_audio===false?'无':'未确认'}} · {{a.original_audio_source==='manual'?'已试听':a.original_audio_source==='no_track'?'无音轨':a.original_audio_source==='prompt'?'提示词推断':'待核对'}}</small><small v-if="!a.enabled && a.enable_block_reason" class="error">{{a.enable_block_reason}}</small><small v-if="rowErrors[a.id]" class="error" role="alert">{{rowErrors[a.id]}}</small>
                                </td>
                                <td>
                                  <div class="row-actions">
                                    <button @click="preview=a">预览</button>
                                    <button :disabled="active||!a.object" @click="openAsset(a)">编辑</button>
                                    <button :disabled="active||busy||!a.object" @click="run(()=>checkAsset(a))">处理</button>
                                    <button :disabled="active||busy" :title="a.enabled?'停用':a.enable_block_reason||'启用视频'" @click="run(()=>toggle(a))">{{a.enabled?'停用':'启用'}}</button>
                                    <button v-if="needsColorReview(a)" :disabled="active||busy||!a.object" @click="openAsset(a)">白平衡人工处理</button>
                                    <button :disabled="active||busy||!a.can_reverse" :title="a.reverse_disabled_reason || '生成独立反向视频'" @click="openReverse(a)">反向生成</button>
                                    <button :disabled="active||busy" :title="active?'会话进行中，结束会话后才能移除':''" @click="run(()=>remove(a))">移除</button>
                                  </div>
                                </td>
                              </tr>

                            </template>
                          </tbody>
                        </table>
                        <p v-if="groupAssetsLoading">加载中…</p>
                        <p v-else-if="!groupAssets.length">该组暂无视频</p>
                        <p v-else-if="groupAssets.length>=groupAssetTotal">已显示全部 {{groupAssetTotal}} 条</p>
                      </div>
                    </td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>
          <p v-if="!filteredGroups.length">当前筛选没有匹配视频；空组不会显示，可在上传时选择已有组</p>
          <footer><button :disabled="groupPage<=1" @click="groupPage--">上一页</button>{{groupPage}} / {{Math.max(1,Math.ceil(filteredGroups.length/20))}}<button :disabled="groupPage*20>=filteredGroups.length" @click="groupPage++">下一页</button></footer>
        </section>
        <details class="panel settings-panel">
          <summary>姿态与白平衡采样设置 <small>姿态 {{poses.length}} 个 · 当前场景共用四处采样位置</small></summary>
          <div class="settings-block"><h2>状态管理</h2><div class="toolbar"><input v-model="poseName" maxlength="30" placeholder="新姿态名称"><input v-model="poseDescription" maxlength="500" placeholder="姿态说明（可选，供素材策划继承）"><label class="check"><input v-model="poseChainOnly" type="checkbox">视频链专用</label><button :disabled="active" @click="run(()=>addPose())">新建状态</button></div><div class="pose-list"><article v-for="p in poses"><img v-if="p.reference" :src="objectUrl(p.reference)" class="thumb"><strong>{{p.name}}</strong><label class="check"><input v-model="p.chain_only" type="checkbox" :disabled="active" @change="run(()=>savePose(p))">视频链专用</label><small>参考版本 {{p.version}} {{p.reference?'':'未绑定'}}</small><textarea v-model="p.description" maxlength="500" placeholder="姿态说明（素材策划默认继承）" :disabled="active" @change="run(()=>savePose(p))"></textarea><input type="file" accept="image/*" :disabled="active" @change="e=>run(()=>bindReference(p.id,e))"><button :disabled="active" @click="run(async()=>{await api('/pose-states/'+p.id,'DELETE');await refreshAssets()})">删除</button></article></div></div>
          <section class="settings-block"><h2>统一白平衡采样位置</h2><p>当前人物、当前场景的所有参考图片和视频共用这四处位置。点击任意图片检查背景位置；保存会从原片重新校准本场景视频。</p><div class="pose-list"><button v-for="p in poses.filter(p=>p.reference)" :key="p.id" :class="{primary:samplingPose?.id===p.id}" :disabled="active||busy" @click="samplingPoseId=p.id"><img :src="objectUrl(p.reference)" class="thumb"><span>{{p.name}}</span></button></div><ColorSamplingEditor :key="avatarId+':'+sceneId" :reference="samplingReference" :image-url="samplingReference?objectUrl(samplingReference):''" :centers="currentScene?.color_centers" :disabled="busy||active" @apply="points=>run(()=>applySampling(points))"/></section>
        </details>
      </section>
      <LivePlatforms v-if="tab===tabs[5]" :api="api" />
      <VideoChains v-if="tab===tabs[8]" :key="avatarId+':'+sceneId" :api="api" :avatar-id="avatarId" :active="active" @dirty="chainDirty=$event" @materials="run(()=>navigate(tabs[2]))" />
      <PlanningWorkspace ref="planningRef" :key="avatarId+':'+sceneId" v-if="tab===tabs[6]" :api="api" :avatar-id="avatarId" :avatars="avatars" :queue="generationQueue" :active="active" :refresh-key="planningRefresh" :target-card-id="planningTarget" @select-avatar="id=>run(()=>switchPlanningAvatar(id))" @check-assets="items=>run(()=>openPlannedChecks(items))" @edit-group="id=>run(()=>openPlanningGroup(id))" @open-queue="queueVisible=true" @dirty="planningDirty=$event" @located="planningTarget=''" @assets-changed="run(onPlanningAssetsChanged)" @session-active="active=true" />
      <section v-if="tab===tabs[3]" class="panel"><div class="toolbar"><select v-model="recordKind"><option value="session">会话</option><option value="message">消息</option><option value="task">任务</option></select><input v-model="recordQuery" placeholder="原弹幕文本"><input v-model="recordStatus" placeholder="状态，如 completed"><button @click="parent='';recordQuery='';recordStatus='';page=1;run(refreshRecords)">清除筛选</button><a href="/api/diagnostics" download>导出脱敏诊断</a></div><p v-if="!records.length" class="empty">暂无运行记录</p><article v-for="r in records" class="record" @click="run(()=>showRecord(r))"><strong>{{r.id}}</strong> · {{labels[r.status]||r.status}}<small>{{new Date(r.created*1000).toLocaleString()}} {{r.source? r.source.platform+' · '+r.source.display_name+' · ':''}}{{r.text}}</small><small v-if="r.speech_repair">{{r.speech_repair.message}}（{{r.speech_repair.attempt}}/{{r.speech_repair.limit}}）</small></article><footer><button :disabled="page<=1" @click="page--;run(refreshRecords)">上一页</button>{{page}}<button :disabled="page*20>=total" @click="page++;run(refreshRecords)">下一页</button></footer></section>
      <section v-if="tab===tabs[4]" class="panel form">
        <h2>播放设置</h2>
        <section v-for="stage in ['group','video']" :key="stage"><h3>{{stage==='group'?'视频组':'组内视频'}}选择评分</h3><label v-for="dimension in ['llm','freshness','duration']" :key="dimension">{{scoreLabels[dimension]}} 权重<input v-model.number="playback.selection_weights[stage][dimension]" type="number" min="0" max="100" step="1"></label></section><p class="muted">各阶段权重自动归一化，不能全部为0。默认60:25:15，大模型意图占比最高；组内同一动作意图得分相同，主要由避重与时长区分。时长按每条视频允许倍速换算，目标落在可覆盖区间内得满分。硬性衔接与媒体可用性始终先校验。新配置影响后续接纳任务，已生成计划保留快照。</p><label>语音结束后底片加速上限<input v-model.number="playback.fit_speed_max" type="number" min="1" max="2" step="0.05"></label>
        <p class="muted">允许范围 1.00～2.00，建议 1.20～1.30。MuseTalk 只生成语音范围内的口型，语音结束后的底片由工作台本地加速播放；超过上限的剩余动作继续完整播放，不中途截断。该值只影响后续接纳的任务，现有任务保持原设置。</p>
        <footer><button class="primary" :disabled="busy" @click="run(savePlayback)">保存</button></footer>
      </section>
      <section v-if="checks" class="panel"><h2>{{checks.can_start?'可以开播':'暂时不能开播'}}</h2><p v-if="checks.can_start">当前没有阻止开播的条件。</p><p v-for="reason in checks.errors" :key="reason">{{reason}}</p></section>
    </main>
    <main v-else-if="module==='settings'" class="settings-main"><SystemSettings :api="api" :tab="settingsTab" :avatars="avatars" :avatar-id="avatarId" @tab="settingsTab=$event" /></main>
    <main v-else class="drama-main"><DramaWorkspace :api="api" :view="dramaView" @view="dramaView=$event" /></main>
    <button v-if="module!=='live'" class="queue-trigger-fixed" @click="queueVisible=true">视频生成队列</button>
    <GenerationQueue :queue="generationQueue" :api="api" :open="queueVisible" @close="queueVisible=false" @locate="job=>run(()=>locateGeneration(job))" />
  </div>
  <dialog ref="uploadDialog" class="upload-dialog" aria-labelledby="upload-title" @close="dragging=false">
          <div class="upload-heading"><h2 id="upload-title">上传视频</h2><button autofocus aria-label="关闭上传视频弹窗" @click="closeUpload">关闭</button></div>
          <p v-if="error" class="error" role="alert">{{error}}</p>
          <p v-if="notice" class="notice" role="status">{{notice}}</p>
          <p class="muted">先选择视频并设置本批共享规则，确认后再上传；上传后自动转码、缓存。勾选自动启用时，检查、转码、缓存全部通过后自动启用。</p>
          <div class="upload-grid">
            <section class="batch-block">
              <h3>1. 上传到</h3>
              <p>数字人：<strong>{{avatars.find(a=>a.id===avatarId)?.name || '未选择数字人'}}</strong></p>
              <label>视频组
                <select v-model="uploadGroupMode" :disabled="active||busy" @change="changeUploadGroupMode">
                  <option value="individual">每个视频自动独立建组</option>
                  <option value="new">这些视频加入同一个新组</option>
                  <option value="existing">加入已有视频组</option>
                </select>
              </label>
              <label v-if="uploadGroupMode==='new'">新组名称<input v-model="uploadNewGroupName" maxlength="50" placeholder="留空则用第一个视频名" :disabled="active||busy"></label>
              <label v-if="uploadGroupMode==='existing'">已有视频组<select v-model="importGroup" :disabled="active||busy" @change="chooseUploadGroup"><option value="">请选择</option><option v-for="g in videoGroups" :key="g.id" :value="g.id">{{g.name}}（{{g.member_count}}个视频）</option></select></label>
              <p v-if="uploadGroupMode==='existing'" class="muted">采用所选组现有用途、类别、说明、情绪、首尾姿态与允许说话规则；组规则优先于本批默认值。</p>
            </section>
            <section class="batch-block">
              <h3>2. 本批共享规则</h3>
              <div class="grid">
                <label>用途<select v-model="importPurpose" :disabled="active||busy||uploadLocked"><option value="interaction">互动</option><option value="idle">待机</option><option value="idle_breath">待机呼吸</option><option value="transition">衔接</option></select></label>
                <label>动作类别<input v-model="batchCategory" maxlength="20" placeholder="例如：普通说话" :disabled="active||busy||uploadLocked"></label>
                <label>情绪<select v-model="batchEmotion" multiple :disabled="active||busy||uploadLocked"><option v-for="e in ['平静','开心','安慰','疑问','惊讶']">{{e}}</option></select></label>
                <label>首帧姿态<select v-model="batchStart" :disabled="active||busy||uploadLocked"><option value="">不指定</option><option v-for="p in poses" :value="p.id">{{p.name}}</option></select></label>
                <label>尾帧姿态<select v-model="batchEnd" :disabled="active||busy||uploadLocked"><option value="">不指定</option><option v-for="p in poses" :value="p.id">{{p.name}}</option></select></label>
              </div>
              <label>动作描述<textarea v-model="batchDescription" maxlength="500" placeholder="这组动作的说明，供模型选择动作组时参考" :disabled="active||busy||uploadLocked"></textarea></label>
              <label class="check"><input type="checkbox" v-model="autoEnable" :disabled="active||busy">检查通过后自动启用</label>
              <p class="muted">勾选后：上传完成会依次执行检查、转码、缓存；全部无错误后启用。未勾选则保持未启用，可稍后手动检查/启用。</p>
            </section>
          </div>
          <section class="batch-block">
            <h3>3. 选择视频并确认</h3>
            <div class="dropzone" :class="{'dropzone-active':dragging}" @dragover.prevent="dragging=true" @dragleave.prevent="dragging=false" @drop.prevent="dropFiles" @click="openFilePicker">
              <strong>拖拽视频到这里，或点击选择</strong>
              <small>支持多选；导入时自动转25fps标准代理，原片保留用于预览</small>
              <input ref="fileInput" type="file" multiple accept=".mp4,.m4v,.mov,.mkv,.webm,.avi,.wmv,.flv,.mpeg,.mpg,.mts,.m2ts,.3gp,.ogv" hidden @change="chooseFiles">
            </div>
            <div v-if="pendingFiles.length" class="pending-list">
              <p class="muted">待上传 {{pendingFiles.length}} 个视频</p>
              <article v-for="f in pendingFiles" :key="f.id"><span>{{f.file.name}}</span><small>{{formatSize(f.file.size)}}</small><button :disabled="busy" @click="removePending(f.id)">移除</button></article>
              <div class="toolbar"><button class="primary" :disabled="busy" @click="run(startUpload)">开始上传 {{pendingFiles.length}} 个视频</button><button :disabled="busy" @click="pendingFiles=[]">清空</button></div>
            </div>
            <p v-else class="muted">还未选择视频。选好文件后可先核对名称和大小，再开始上传。</p>
          </section>
          <div v-if="uploadResults.length" class="batch-results">
            <div class="toolbar"><strong>本批次 {{uploadResults.length}} 个视频</strong><span>{{uploadDone}} / {{uploadResults.length}}</span><button @click="run(showUploadBatch)">只看本次上传</button><button @click="closeUpload();showAllVideos()">显示全部</button></div>
            <article v-for="r in uploadResults" :key="r.id" class="upload-result">
              <div><strong>{{r.filename}}</strong><small>{{labels[r.status]||r.status}}<template v-if="r.media_state"> · {{mediaLabels[r.media_state]||r.media_state}}</template><template v-if="r.lip_cache_state"> · 口型 {{lipLabels[r.lip_cache_state]||r.lip_cache_state}}</template><template v-if="r.enabled"> · 已启用</template></small><small class="error">{{r.error}}</small></div>
              <div class="toolbar"><button v-if="r.status==='failed'" :disabled="busy" @click="run(()=>retry(r))">重试</button><button v-if="uploadAsset(r)" @click="editUpload(r)">编辑</button><button v-if="uploadAsset(r)" :disabled="busy" @click="run(()=>checkUpload(r))">处理</button><button v-if="uploadAsset(r)" @click="previewUpload(r)">预览</button></div>
            </article>
          </div>
          <footer><span class="muted">关闭后保留已选文件和配置；已开始的上传及后续处理会继续。</span><button @click="closeUpload">关闭</button></footer>
  </dialog>
  <div v-if="rollDialog" class="modal"><section class="dialog form"><h2>音色抽卡</h2><p class="muted">按 TTS 接口字段生成一次语音。满意后点“采用并保存”，会把 seed 与实际音色标签写入人设，后续请求沿用这些参数。</p><template v-if="roll"><div class="grid"><label>音色<select v-model="roll.params.voice"><option value="">按标签自动</option><option v-for="v in (voiceCatalog.preset && voiceCatalog.preset.items) || []" :key="v.id" :value="v.id">{{v.id}} · {{v.description}}</option></select></label><label>语言<select v-model="roll.params.language"><option>Chinese</option><option>English</option><option>Japanese</option><option>Korean</option><option>Auto</option></select></label><label>性别<select v-model="roll.params.gender"><option value="">不限</option><option value="female">female</option><option value="male">male</option></select></label><label>年龄<select v-model="roll.params.age"><option value="">不限</option><option value="child">child</option><option value="teen">teen</option><option value="young">young</option><option value="middle">middle</option><option value="senior">senior</option></select></label><label>seed<input v-model.number="roll.params.seed" type="number" min="0"></label><label>temperature<input v-model.number="roll.params.temperature" type="number" step="0.05" min="0.1" max="2"></label><label>top_k<input v-model.number="roll.params.top_k" type="number" min="1" max="200"></label><label>top_p<input v-model.number="roll.params.top_p" type="number" step="0.01" min="0.01" max="1"></label></div><label>情感/风格指令<input v-model="roll.params.instruct" maxlength="200"></label></template><label>试听文本<input v-model="rollText" maxlength="200"></label><div v-if="rollResolved" class="notice">实际音色：{{rollResolved.voice}} · {{rollResolved.gender}}/{{rollResolved.age}} · {{decodeHeader(rollResolved.accent)}} · seed {{rollResolved.seed}}</div><div class="toolbar"><button :disabled="busy" @click="run(rollVoice)">随机参数</button><button :disabled="busy||!roll" @click="run(previewRoll)">生成试听</button><button :disabled="busy||!roll" @click="adoptVoice">采用并保存</button><button @click="rollDialog=false">关闭</button></div><audio v-if="rollAudio" :src="rollAudio" controls></audio></section></div>
  <div v-if="reverseEdit" class="modal"><section class="dialog form"><h2>反向生成独立视频组</h2><p>保留原视频，倒放当前已保存的有效裁剪范围；无音轨，首尾姿态对调。</p><p>{{poseNameLabel(reverseEdit.source.end)}} → {{poseNameLabel(reverseEdit.source.start)}}</p><label>新视频组名称<input v-model="reverseEdit.name" maxlength="50"></label><label>反向动作描述<textarea v-model="reverseEdit.description" maxlength="500" placeholder="请描述反向播放后人物的动作"></textarea></label><label>动作类别<input v-model="reverseEdit.category" maxlength="20"></label><label>情绪<select multiple v-model="reverseEdit.emotions"><option v-for="e in ['平静','开心','安慰','疑问','惊讶']">{{e}}</option></select></label><label class="check"><input type="checkbox" v-model="reverseEdit.allow_speech">允许后续对口型</label><p class="error">{{error}}</p><footer><button :disabled="busy||!reverseEdit.name.trim()||!reverseEdit.description.trim()" @click="run(saveReverse)">生成反向视频</button><button :disabled="busy" @click="reverseEdit=null">取消</button></footer></section></div>
  <div v-if="groupEdit" class="modal"><section class="dialog form"><h2>{{groupEdit.isNew?'新建组':'编辑视频组'}}</h2><label>组名<input v-model="groupEdit.name" maxlength="50"></label><label>用途<select v-model="groupEdit.purpose"><option value="idle">待机</option><option value="idle_breath">待机呼吸</option><option value="interaction">互动</option><option value="transition">衔接</option></select></label><label>动作类别<input v-model="groupEdit.category" maxlength="20"></label><label>动作描述<textarea v-model="groupEdit.description" maxlength="500"></textarea></label><label>情绪<select v-model="groupEdit.emotions" multiple><option v-for="e in ['平静','开心','安慰','疑问','惊讶']">{{e}}</option></select></label><label v-for="side in ['start','end']" :key="side">{{side==='start'?'起始':'结束'}}姿态<select v-model="groupEdit[side]"><option value="">请选择</option><option v-for="p in poses" :key="p.id" :value="p.id">{{p.id}} · {{p.name}}</option></select></label><label class="check"><input v-model="groupEdit.allow_speech" type="checkbox">允许说话</label><label class="check"><input v-model="groupEdit.chain_only" type="checkbox">视频链专用（普通编排不调用）</label><p class="muted">编排规则变更会同步组内所有视频，取消确认与启用，需逐项重审。仅改组名不影响视频授权。</p><p class="error">{{error}}</p><footer><button :disabled="busy" @click="run(saveGroup)">保存视频组</button><button @click="groupEdit=null">取消</button></footer></section></div>

  <div v-if="sceneEditor" class="modal"><section class="dialog form"><h2>{{sceneEditor.isNew?'新建场景':'编辑场景'}}</h2><label>场景名称<input v-model="sceneEditor.name" maxlength="30" :disabled="!sceneEditor.isNew&&!sceneEditor.id" placeholder="例如：客厅、户外"></label><label>人物服装与外貌说明<textarea v-model="sceneEditor.appearance" maxlength="4000" rows="5" placeholder="服装、发型、妆容和需要保持一致的外貌特征"></textarea></label><label>场景与背景说明<textarea v-model="sceneEditor.background" maxlength="4000" rows="5" placeholder="空间布局、背景物件、机位与光线"></textarea></label><p v-if="error" class="error">{{error}}</p><footer><button :disabled="busy||!sceneEditor.name?.trim()" @click="run(saveScene)">保存场景</button><button :disabled="busy" @click="sceneEditor=null">取消</button></footer></section></div>
  <div v-if="edit" class="modal"><section class="dialog form"><h2>编辑素材 · {{edit.name}}</h2><label>归类到场景（整个视频组）<select v-model="sceneTarget"><option v-for="s in scenes" :key="s.id" :value="s.id">{{s.name}}</option></select></label><button :disabled="active||busy||sceneTarget===sceneId" @click="run(moveScene)">移动到场景</button>
    <section class="panel"><h3>白平衡 · {{edit.color_review?.applied?'已人工接受（保留原诊断）':colorLabels[edit.color_analysis?.state]||'未分析'}}</h3><p v-if="!needsColorReview(edit) && ['applied','unchanged'].includes(edit.color_analysis?.state) && edit.color_analysis?.warnings?.length" class="muted">本视频白平衡已通过，以下为参考图对比提示，无需人工处理。</p><p v-for="w in edit.color_analysis?.warnings" :class="needsColorReview(edit)?'error':'muted'">{{w}}</p><p v-if="edit.color_analysis?.frames">检查 {{edit.color_analysis.frames}} 帧；异常 {{((edit.color_analysis.invalid_ratio||0)*100).toFixed(1)}}%；最长异常 {{(edit.color_analysis.longest_invalid_seconds||0).toFixed(2)}} 秒</p><p v-if="edit.color_analysis?.before_delta_e76!=null">背景色差 {{edit.color_analysis.before_delta_e76.toFixed(2)}} → {{(edit.color_analysis.encoded_delta_e76 ?? edit.color_analysis.after_delta_e76).toFixed(2)}}（仅背景诊断）</p><p v-if="edit.color_analysis?.color_assumption" class="muted">{{edit.color_analysis.color_assumption}}</p><p class="muted">采样位置请到素材页底部的参考图片区统一调整。</p><p v-if="edit.color_version?.reference" class="muted">已应用版本的冻结参考图与采样位置</p><div v-if="edit.color_version?.reference" style="position:relative;width:180px"><img :src="objectUrl(edit.color_version.reference)" style="width:100%"><span v-for="(point,i) in edit.color_version.centers" :key="i" :style="{position:'absolute',left:(point[0]*100-2)+'%',top:(point[1]*100-2)+'%',width:'4%',height:'4%',border:'2px solid #20ad83'}"></span></div><div class="grid" v-if="edit.color_analysis?.representatives?.length"><div v-for="r in edit.color_analysis.representatives"><img :src="objectUrl(r.image)" class="thumb"><small>异常位置 {{r.time.toFixed(2)}} 秒</small></div></div><p v-if="edit.color_version" class="muted">使用已校准时冻结的起始动作图片；修改动作或参考图不会自动重复校准。</p><button :disabled="active||busy||edit.color_building" @click="run(()=>recalibrate(edit!))">从原片重新校准</button><div v-if="needsColorReview(edit) || edit.color_review" class="panel"><p>白平衡告警本身不限制启用。可人工接受当前画面，或改用原片颜色继续处理；文件、转码及其他就绪条件仍单独检查。</p><p v-if="edit.color_review">{{edit.color_review.applied?'已人工接受，未把算法诊断改成通过。':'已选择原片颜色，等待处理完成。'}} 重新校准会取消本次人工选择。</p><div class="toolbar"><button v-if="edit.media_state==='ready' && edit.proxy && !edit.color_review?.applied" :disabled="active||busy||edit.color_building||edit.color_pending||edit.color_media_pending" @click="run(()=>reviewColor('current'))">保留当前画面并接受告警</button><button v-if="!edit.color_review?.applied || edit.color_version" :disabled="active||busy||edit.color_building||edit.color_pending||edit.color_media_pending" @click="run(()=>reviewColor('original'))">使用原片颜色继续处理</button></div></div><details v-if="edit.color_analysis?.intervals?.length"><summary>异常时间段</summary><p v-for="range in edit.color_analysis.intervals">{{range[0]}}～{{range[1]}} 秒</p></details></section><label>所属视频组<select v-model="videoGroupTarget"><option value="">移出为新的独立组</option><option v-for="g in videoGroups" :key="g.id" :value="g.id">{{g.name}}</option></select></label><button :disabled="busy||active" @click="run(moveVideoGroup)">应用归组（按已保存属性校验）</button><p class="muted">同组视频的用途、动作、情绪、首尾姿态、允许说话必须一致；多视频组请从“编辑组”统一调整，或先移出为独立组。</p><p class="muted">请对照实际视频端点和所选姿态参考图。识别分数仅用于候选排序，不代表正确率；背景相同但动作差异小的候选可能需要手动选择。确认首尾后再保存。</p><div v-if="edit.endpoint_recognition" class="panel"><strong>首尾姿态识别建议（待人工确认）</strong><div class="grid"><div v-for="side in ['start','end']" :key="side"><p>{{side==='start'?'首帧':'尾帧'}} · 识别建议仅供参考</p><img class="thumb" :src="objectUrl(edit.endpoint_recognition[side].frame)"><small>视频位置 {{edit.endpoint_recognition[side].time.toFixed(3)}}s</small><p v-if="!edit.endpoint_recognition[side].pose_id" class="error">候选接近或证据不足，请手动判断</p><small v-for="c in edit.endpoint_recognition[side].candidates" :key="c.pose_id">{{c.pose_id}} · {{poses.find(p=>p.id===c.pose_id)?.name}} · 相似分 {{c.score.toFixed(3)}}</small></div></div></div><div class="endpoints"><div><img v-if="edit.head" :src="objectUrl(edit.head)"><p>实际首帧</p><input type="file" accept="image/*" @change="run(()=>uploadEndpoint('start',$event))"></div><div><img v-if="edit.tail" :src="objectUrl(edit.tail)"><p>实际尾帧</p><input type="file" accept="image/*" @change="run(()=>uploadEndpoint('end',$event))"></div></div><label>名称<input v-model="edit.name" maxlength="50"></label><OriginalAudioEditor :asset="edit" :disabled="busy||active" @save="value=>run(()=>saveOriginalAudio(value))"/><div class="panel group-summary"><strong>共享规则（由所属视频组统一设置）</strong><p>{{edit.purpose}} · {{edit.category}} · {{edit.emotions?.join(' / ')}} · {{poseNameLabel(edit.start)}} → {{poseNameLabel(edit.end)}} · {{edit.allow_speech?'允许说话':'仅静音'}}</p><p class="muted">{{edit.group_description||'暂无组说明'}}</p><button :disabled="busy||!edit.group_id" @click="editGroupById(edit.group_id)">编辑所属视频组</button></div><details><summary>高级设置</summary><div class="grid"><label>裁剪起点<input v-model.number="edit.trim_start" type="number" min="0" step="0.04"></label><label>裁剪终点<input v-model.number="edit.trim_end" type="number" min="0" step="0.04"></label><label>最低速度<input v-model.number="edit.speed_min" type="number" min="0.9" max="1.1" step="0.01"></label><label>最高速度<input v-model.number="edit.speed_max" type="number" min="0.9" max="1.1" step="0.01"></label><label>循环起点<input v-model.number="edit.loop_start" type="number" min="0" step="0.04"></label><label>循环终点<input v-model.number="edit.loop_end" type="number" min="0" step="0.04"></label></div><label>安全结束位置（秒，逗号分隔）<input v-model="safeEndsText" placeholder="例如：1.2, 2.4；留空仅片段末尾"></label><label class="check"><input v-model="edit.allow_self_loop" type="checkbox">允许完整片段自循环</label><label class="check"><input v-model="edit.natural_loop_confirmed" type="checkbox">实际首尾帧已确认可自然回绕</label><label class="check"><input v-model="edit.advanced_confirmed" type="checkbox">已对照实际帧确认内部循环/安全结束点的姿态</label><p class="muted">循环区间须满足 0≤起点＜终点≤有效时长且至少一帧；安全结束点只能是人工确认过的实际帧位置。修改裁剪会清空这些高级点，需重新对照确认。未标记安全结束点时仍完整播放已选动作。</p></details><p class="error">{{error}}</p><footer><template v-if="plannedCurrent"><label>当前成品首尾确认</label><button class="primary" :disabled="busy" @click="run(savePlanned)">保存首尾{{plannedIndex+1<plannedChecks.length?'，下一条':''}}</button><span>{{plannedIndex+1}} / {{plannedChecks.length}}</span></template><button v-else :disabled="busy" class="primary" @click="run(()=>saveAsset())">保存素材并确认</button><button :disabled="busy" @click="edit=null;plannedChecks=[]">关闭</button></footer></section></div>
  <div v-if="preview" class="modal"><section class="dialog"><h2>{{preview.name}} · 原片预览</h2><h3>原片</h3><video :src="objectUrl(preview.object)" ref="previewVideo" controls muted playsinline @loadedmetadata="previewLoaded" @timeupdate="previewTick"></video><template v-if="preview.proxy"><h3>运行代理（校正后）</h3><video :src="objectUrl(preview.proxy)" controls muted playsinline></video></template><p>原片默认静音；此预览不调用模型。已标记内部循环区间时在区间内回放。</p><button @click="preview=null">关闭</button></section></div>
  <div v-if="detail" class="modal"><section class="dialog"><h2>记录详情</h2>
    <template v-if="(detail.task || detail).speech_repair">
      <p>{{(detail.task || detail).speech_repair.message}}（{{(detail.task || detail).speech_repair.attempt}}/{{(detail.task || detail).speech_repair.limit}}）</p>
      <article v-for="r in (detail.task || detail).duration_repairs" :key="r.attempt" class="panel">
        <h3>第{{r.attempt}}次语音时长调整</h3>
        <template v-if="r.feedback"><p>{{r.feedback.mode==='video_chain'?'视频链：保持原路径':'视频组：重选或改写'}} · 视频总长{{r.feedback.video_total_seconds.toFixed(2)}}秒，可说话{{r.feedback.capacity_seconds.toFixed(2)}}秒，原语音{{r.feedback.audio_seconds.toFixed(2)}}秒</p><p>调整前：{{r.feedback.current_segment.text}}</p></template>
        <p v-if="r.result_segment">调整后：{{r.result_segment.text}}</p>
        <p v-if="r.actual_audio_seconds!=null">调整后实际语音：{{r.actual_audio_seconds.toFixed(2)}}秒</p>
        <p v-if="r.error" class="error">{{r.error}}</p>
      </article>
    </template>
    <pre>{{JSON.stringify(detail,null,2)}}</pre><h3>事件时序</h3><pre>{{JSON.stringify(events,null,2)}}</pre><button @click="detail=null">关闭</button></section></div>
  <div v-if="unsavedDialog" class="modal"><section class="dialog"><h2>有未保存改动</h2><footer><button @click="leave(true)">保存并离开</button><button @click="leave(false)">放弃改动</button><button @click="unsavedDialog=false">继续编辑</button></footer><p class="error">{{error}}</p></section></div>
</template>
