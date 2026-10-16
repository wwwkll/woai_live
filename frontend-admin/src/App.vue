<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
type Row = Record<string, any>
const tabs = ['数字人设置', '模型服务', '视频素材', '运行记录']
const tab = ref(localStorage.getItem('woai-tab') || tabs[0])
const token = ref(''), simulation = ref(false), error = ref(''), notice = ref(''), busy = ref(false)
const avatar = ref<Row>({}), saved = ref(''), services = ref<Row[]>([]), assets = ref<Row[]>([]), poses = ref<Row[]>([])
const records = ref<Row[]>([]), events = ref<Row[]>([]), detail = ref<Row | null>(null), checks = ref<Row | null>(null)
const active = ref(false), edit = ref<Row | null>(null), query = ref(''), purpose = ref(''), page = ref(1), total = ref(0)
const recordKind = ref('session'), parent = ref(''), recordQuery = ref(''), recordStatus = ref('')
const assetEmotion=ref(''),assetStatus=ref(''),assetEnabled=ref('')
const importPurpose = ref('interaction'), uploadResults = ref<Row[]>([]), uploadFiles = new Map<string, File>()
const batchId = ref(''), poseName = ref(''), preview = ref<Row | null>(null), unsavedDialog = ref(false), pendingTab = ref('')
const poolOptions = ref<Row[]>([])
const batchCategory=ref('普通说话'), batchEmotion=ref(['平静']), batchStart=ref(''), batchEnd=ref(''), autoEnable=ref(false)
const previewText=ref('你好，很高兴认识你。'),previewEmotion=ref('平静'),previewAudio=ref('')
const dirty = computed(() => saved.value !== '' && JSON.stringify(avatar.value) !== saved.value)
const assetFields = ['name','purpose','category','emotions','description','start','end','confirmed','allow_speech','allow_self_loop','natural_loop_confirmed','trim_start','trim_end','speed_min','speed_max','manual_overrides']
const avatarFields = ['name','persona','voice','voice_service_version','idle_pool','speaking_pool','memory_rounds','overlay']
const labels: Row = {incomplete:'待补充',unchecked:'待检查',available:'可用',unavailable:'不可用',failed:'失败',running:'运行中',paused:'已暂停',ended:'已结束',candidate:'候选',ready:'待播放',playing:'播放中',completed:'已完成',cancelled:'已取消',skipped:'已跳过',expired:'已过期',evicted:'容量淘汰',deciding:'判断中',preparing:'生成中'}
function pick(row: Row, fields: string[]) { return Object.fromEntries(fields.map(k => [k, row[k]])) }
async function api(path: string, method = 'GET', data?: any): Promise<any> {
  const form = data instanceof FormData
  const result = await fetch('/api' + path, { method, headers: { 'x-control-token': token.value, ...(!form && data !== undefined ? {'Content-Type':'application/json'} : {}) }, body: data === undefined ? undefined : form ? data : JSON.stringify(data) })
  if (!result.ok) { const body = await result.json(); throw new Error(typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)) }
  return result.json()
}
async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true; error.value = ''; notice.value = ''
  try { await action() } catch (e) { error.value = String(e instanceof Error ? e.message : e) } finally { busy.value = false }
}
async function refreshAssets() {
  const data = await api(`/assets?q=${encodeURIComponent(query.value)}&purpose=${purpose.value}&page=${page.value}&emotion=${assetEmotion.value}&status=${assetStatus.value}${assetEnabled.value?'&enabled='+assetEnabled.value:''}`)
  assets.value = data.items; total.value = data.total; poses.value = await api('/pose-states')
}
async function refreshRecords() {
  const data = await api(`/records?kind=${recordKind.value}&parent=${parent.value}&q=${encodeURIComponent(recordQuery.value)}&status=${recordStatus.value}&page=${page.value}`)
  records.value = data.items; total.value = data.total
}
async function loadTab() {
  const status = await api('/sessions/current'); active.value = !!status.session
  if (tab.value === tabs[0]) {
    avatar.value = pick(await api('/avatar'), avatarFields); saved.value = JSON.stringify(avatar.value)
    services.value = await api('/model-services'); poolOptions.value = await api('/pool-options'); await refreshAssets()
  } else if (tab.value === tabs[1]) services.value = await api('/model-services')
  else if (tab.value === tabs[2]) await refreshAssets()
  else await refreshRecords()
}
async function navigate(next: string) {
  if (dirty.value) { pendingTab.value = next; unsavedDialog.value = true; return }
  tab.value = next; page.value = 1; localStorage.setItem('woai-tab', next); await run(loadTab)
}
async function saveAvatar() {
  await api('/avatar','PUT', avatar.value); saved.value = JSON.stringify(avatar.value)
  notice.value = active.value ? '已保存，后续接纳任务使用新配置，现有任务保持不变' : '已保存'
}
async function leave(save: boolean) {
  await run(async () => { if (save) await saveAvatar(); else avatar.value = JSON.parse(saved.value)
    unsavedDialog.value = false; tab.value = pendingTab.value; await loadTab() })
}
async function saveService(s: Row) {
  await api('/model-services/' + s.id, 'PUT', {provider:s.provider,endpoint:s.endpoint,model:s.model,api_key:s.newKey ?? null,clear_key:!!s.clearKey})
  services.value = await api('/model-services'); notice.value = '已保存，请重新检查；更换TTS后须重新选择音色'
}
async function checkService(s: Row) { await api(`/model-services/${s.id}/check`, 'POST'); services.value = await api('/model-services') }
function objectUrl(obj: Row | undefined) { return obj?.checksum ? '/api/objects/' + obj.checksum : '' }
async function upload(event: Event) {
  const files = Array.from((event.target as HTMLInputElement).files || [])
  await run(async () => {
    if (!batchId.value) batchId.value = (await api('/import-batches','POST',{purpose:importPurpose.value})).id
    await applyBatch(false)
    for (const file of files) {
      const id = crypto.randomUUID().replaceAll('-',''); uploadFiles.set(id,file)
      const row: Row = {id, filename:file.name, status:'上传中'}; uploadResults.value.push(row)
      await retry(row)
    }
    await refreshAssets()
  })
}
async function applyBatch(overwrite:boolean) {
  if(!batchId.value)return
  if(overwrite&&!confirm('覆盖该批次已经逐项修改的默认字段？端点将需重新确认。'))return
  await api('/import-batches/'+batchId.value,'PUT',{defaults:{purpose:importPurpose.value,category:batchCategory.value,emotions:batchEmotion.value,start:batchStart.value,end:batchEnd.value},overwrite,auto_enable:autoEnable.value})
  await refreshAssets()
}
async function voicePreview() {
  const response=await fetch('/api/voice-preview',{method:'POST',headers:{'Content-Type':'application/json','x-control-token':token.value},body:JSON.stringify({text:previewText.value,emotion:previewEmotion.value,voice:avatar.value.voice})})
  if(!response.ok)throw new Error((await response.json()).detail)
  if(previewAudio.value)URL.revokeObjectURL(previewAudio.value)
  previewAudio.value=URL.createObjectURL(await response.blob())
}
async function retry(row: Row) {
  const data = new FormData(); data.append('file',uploadFiles.get(row.id)!)
  try { Object.assign(row, await api(`/import-batches/${batchId.value}/items/${row.id}`, 'POST',data)) }
  catch(e) { row.status = 'failed'; row.error = String(e) }
}
async function saveAsset() { if (!edit.value) return; await api('/assets/'+edit.value.id,'PUT',pick(edit.value,assetFields)); edit.value=null; await refreshAssets(); notice.value='已保存，请检查并启用' }
async function checkAsset(a: Row) { await api(`/assets/${a.id}/check`,'POST'); await refreshAssets() }
async function toggle(a: Row) { await api(`/assets/${a.id}/enabled`,'POST',{enabled:!a.enabled}); await refreshAssets() }
async function remove(a: Row) { if (confirm(`移除“${a.name}”的平台引用和派生数据？用户原文件保留。`)) { await api('/assets/'+a.id,'DELETE'); await refreshAssets() } }
async function addPose(asset?: Row, side?: string) {
  if (!poseName.value.trim()) throw new Error('请填写姿态名称')
  const row = await api('/pose-states','POST',{name:poseName.value,asset_id:asset?.id,side})
  poses.value = await api('/pose-states'); poseName.value=''; if (edit.value && side) edit.value[side] = row.id
}
async function bindReference(id: string, event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0]; if(!file) return
  const body = new FormData(); body.append('file',file); await api(`/pose-states/${id}/reference`,'POST',body); await refreshAssets()
}
async function inspect() { checks.value = await api('/sessions/check') }
async function showRecord(row: Row) {
  if (row.kind === 'session') { parent.value=row.id; recordKind.value='message'; page.value=1; await refreshRecords(); return }
  detail.value=row; events.value = await api('/events' + (row.kind==='task' ? '?task_id='+row.id : ''))
  if(row.kind==='message') { const result=await api('/messages/'+row.id);detail.value=result;events.value=result.events||[] }
}
onMounted(() => run(async () => {const boot=await api('/bootstrap');token.value=boot.token;simulation.value=boot.simulation;await loadTab()}))
window.addEventListener('beforeunload', e => { if(dirty.value || edit.value) { e.preventDefault(); e.returnValue='' } })
</script>

<template>
  <div class="shell">
    <aside><div class="brand">WOAI <span>LIVE</span></div><p class="sub">数字人互动平台 · v0.5</p><nav><button v-for="t in tabs" :key="t" :class="{selected:tab===t}" @click="navigate(t)">{{ t }}</button></nav><div class="aside-foot">本机管理 · 单人物<br>真实模型验收留待目标机</div></aside>
    <main>
      <header><div><p class="eyebrow">管理后台 / {{ tab }}</p><h1>{{ tab }}</h1></div><button @click="notice='在项目终端运行 .venv/Scripts/python -m workbench 启动独立 Qt 工作台'">打开工作台 ↗</button></header>
      <div v-if="simulation" class="banner">模拟后端已启用 · 测试音与合成画面，仅验证流程、编排和异常，不代表真实语音、口型或性能通过</div>
      <div v-if="active" class="banner">会话进行中：素材、姿态和模型服务只读。人设与音色保存仅影响后续接纳任务。</div>
      <p v-if="error" class="error" role="alert">{{ error }}</p><p v-if="notice" class="notice" role="status">{{ notice }}</p>
      <section v-if="tab===tabs[0]" class="panel form">
        <label>数字人名称<input v-model="avatar.name" maxlength="30" :disabled="active"></label>
        <label>人设介绍<textarea v-model="avatar.persona" rows="7" maxlength="10000" placeholder="描述性格、背景、说话方式与边界"></textarea></label>
        <div class="grid"><label>普通话音色<select v-model="avatar.voice" @change="avatar.voice_service_version=services.find(s=>s.id==='tts')?.version"><option value="">请选择</option><option v-if="simulation">模拟音色</option></select></label><label>近期记忆轮数<input v-model.number="avatar.memory_rounds" type="number" min="0" max="20"></label></div>
        <div class="grid"><label>待机素材池<select v-model="avatar.idle_pool" multiple :disabled="active"><option v-for="a in poolOptions" :value="a.id">{{ a.name }} · {{a.start}}→{{a.end}}</option></select></label><label>说话素材池<select v-model="avatar.speaking_pool" multiple :disabled="active"><option v-for="a in poolOptions.filter(a=>a.lip_ready)" :value="a.id">{{a.name}} · {{a.start}}→{{a.end}}</option></select></label></div>
        <p class="muted">两个池都须有持续回路并可双向转换；无素材时先导入、确认端点、检查并启用。</p>
        <label class="check"><input v-model="avatar.overlay" type="checkbox">显示当前回复弹幕</label>
        <details><summary>音色试听</summary><div class="form"><label>试听文本<textarea v-model="previewText" maxlength="200" :disabled="active"></textarea></label><div class="toolbar"><select v-model="previewEmotion" :disabled="active"><option v-for="e in ['平静','开心','安慰','疑问']">{{e}}</option></select><button :disabled="active||busy||!avatar.voice||!previewText.trim()" @click="run(voicePreview)">{{busy?'生成中':'生成试听'}}</button></div><audio v-if="previewAudio" :src="previewAudio" controls></audio><p class="muted">模拟模式只生成测试音，不证明情绪音效；会话运行时禁用试听。</p></div></details>
        <footer><button class="primary" :disabled="!dirty||busy" @click="run(saveAvatar)">保存</button><button :disabled="!dirty||busy" @click="avatar=JSON.parse(saved)">取消</button><button @click="run(inspect)">检查开始条件</button></footer>
      </section>
      <section v-if="tab===tabs[1]" class="cards">
        <article class="panel" v-for="s in services" :key="s.id"><h2>{{ ({llm:'语言模型',tts:'语音合成',lip_sync:'本地口型处理'} as Row)[s.id] }}</h2><div class="form"><label>已实现后端<select v-model="s.provider" :disabled="active"><option v-if="simulation" value="mock">模拟后端（非真实模型）</option><option v-if="s.id==='llm'" value="deepseek">DeepSeek 非思考</option></select></label><label>服务地址<input v-model="s.endpoint" :disabled="active" placeholder="https://api.deepseek.com"></label><label>模型<input v-model="s.model" :disabled="active"></label><label>密钥<input v-model="s.newKey" type="password" :disabled="active" :placeholder="s.has_key?'已设置，留空沿用':'未设置'" autocomplete="new-password"></label><label class="check"><input type="checkbox" v-model="s.clearKey" :disabled="active">清除密钥</label><p>{{s.checked?'可用':'未检查 / 不可用'}} · {{s.summary}}</p><footer><button :disabled="active||busy" @click="run(()=>saveService(s))">保存</button><button :disabled="active||busy" @click="run(()=>checkService(s))">检查</button></footer><p class="muted">真实 Qwen3-TTS / MuseTalk 不以模拟检查结果冒充就绪。见部署说明。</p></div></article>
      </section>
      <section v-if="tab===tabs[2]">
        <div class="toolbar"><input v-model="query" placeholder="搜索素材名称或编号"><select v-model="purpose"><option value="">全部用途</option><option value="idle">待机</option><option value="interaction">互动</option><option value="transition">衔接</option></select><select v-model="assetEmotion"><option value="">全部情绪</option><option v-for="e in ['平静','开心','安慰','疑问','惊讶']">{{e}}</option></select><select v-model="assetStatus"><option value="">全部可用状态</option><option v-for="s in ['incomplete','unchecked','available','unavailable','failed']" :value="s">{{labels[s]}}</option></select><select v-model="assetEnabled"><option value="">全部启用状态</option><option value="true">已启用</option><option value="false">未启用</option></select><button @click="page=1;run(refreshAssets)">查询</button><button @click="query='';purpose='';assetEmotion='';assetStatus='';assetEnabled='';run(refreshAssets)">清除筛选</button><button @click="run(inspect)">检查素材库</button></div>
        <div class="panel"><h2>批量导入</h2><div class="toolbar"><select v-model="importPurpose" :disabled="active"><option value="interaction">互动</option><option value="idle">待机</option><option value="transition">衔接</option></select><input v-model="batchCategory" placeholder="批次动作类别" maxlength="20" :disabled="active"><select v-model="batchEmotion" multiple :disabled="active"><option v-for="e in ['平静','开心','安慰','疑问','惊讶']">{{e}}</option></select><select v-model="batchStart" :disabled="active"><option value="">起点逐项选择</option><option v-for="p in poses" :value="p.id">{{p.name}}</option></select><select v-model="batchEnd" :disabled="active"><option value="">终点逐项选择</option><option v-for="p in poses" :value="p.id">{{p.name}}</option></select></div><div class="toolbar"><label class="check"><input type="checkbox" v-model="autoEnable" :disabled="active">检查通过后自动启用（仍需逐项首尾确认）</label><button :disabled="active||busy||!batchId" @click="run(()=>applyBatch(false))">应用到未覆盖字段</button><button :disabled="active||busy||!batchId" @click="run(()=>applyBatch(true))">覆盖已编辑项…</button><label class="upload">选择 MP4<input type="file" multiple accept=".mp4" :disabled="active||busy" @change="upload"></label><button :disabled="busy" @click="batchId='';uploadResults=[]">新批次</button></div><p class="muted">默认未启用。逐项确认首尾，再检查与启用；单项失败可重试。用户原文件保留。</p><p v-for="r in uploadResults">{{r.filename}} · {{labels[r.status]||r.status}} {{r.error}} <button v-if="r.status==='failed'" @click="run(()=>retry(r))">重试</button></p></div>
        <div class="panel table-wrap"><table><thead><tr><th>素材 / 编号</th><th>用途 · 动作</th><th>端点</th><th>媒体参数</th><th>检查 / 启用</th><th>操作</th></tr></thead><tbody><tr v-for="a in assets" :key="a.id"><td><img v-if="a.head" :src="objectUrl(a.head)" class="thumb"><strong>{{a.name||a.filename}}</strong><small>{{a.id}}</small></td><td>{{a.purpose}}<small>{{a.category}} · {{a.emotions?.join(' / ')}}</small></td><td>{{a.start||'?'}} → {{a.end||'?'}}</td><td>{{a.duration?.toFixed(2)}}s<small>{{a.width}}×{{a.height}} · {{a.fps}}fps</small></td><td>{{labels[a.status]||a.status}} · {{a.enabled?'已启用':'未启用'}}<small>{{a.lip_ready?'模拟口型就绪':'口型未就绪'}}</small><small class="error">{{a.error}}</small></td><td><button @click="preview=a">预览</button><button :disabled="active||!a.object" @click="edit=JSON.parse(JSON.stringify(a))">编辑</button><button :disabled="active||busy||!a.object" @click="run(()=>checkAsset(a))">检查</button><button :disabled="active||busy" @click="run(()=>toggle(a))">{{a.enabled?'停用':'启用'}}</button><button :disabled="active||busy" @click="run(()=>remove(a))">移除</button></td></tr></tbody></table><p v-if="!assets.length" class="empty">{{query||purpose?'暂无匹配结果':'请导入待机、普通说话及互动视频'}}</p><footer><button :disabled="page<=1" @click="page--;run(refreshAssets)">上一页</button>{{page}} / {{Math.max(1,Math.ceil(total/20))}}<button :disabled="page*20>=total" @click="page++;run(refreshAssets)">下一页</button></footer></div>
        <div class="panel"><h2>状态管理</h2><div class="toolbar"><input v-model="poseName" maxlength="30" placeholder="新姿态名称"><button :disabled="active" @click="run(()=>addPose())">新建状态</button></div><div class="pose-list"><article v-for="p in poses"><img v-if="p.reference" :src="objectUrl(p.reference)" class="thumb"><strong>{{p.id}} · {{p.name}}</strong><small>参考版本 {{p.version}} {{p.reference?'':'未绑定'}}</small><input type="file" accept="image/*" :disabled="active" @change="e=>run(()=>bindReference(p.id,e))"><button :disabled="active" @click="run(async()=>{await api('/pose-states/'+p.id,'DELETE');await refreshAssets()})">删除</button></article></div></div>
      </section>
      <section v-if="tab===tabs[3]" class="panel"><div class="toolbar"><select v-model="recordKind"><option value="session">会话</option><option value="message">消息</option><option value="task">任务</option></select><input v-model="recordQuery" placeholder="原弹幕文本"><input v-model="recordStatus" placeholder="状态，如 completed"><button @click="page=1;run(refreshRecords)">查询</button><button @click="parent='';recordQuery='';recordStatus='';run(refreshRecords)">清除筛选</button><a href="/api/diagnostics" download>导出脱敏诊断</a></div><p v-if="!records.length" class="empty">暂无运行记录</p><article v-for="r in records" class="record" @click="run(()=>showRecord(r))"><strong>{{r.id}}</strong> · {{labels[r.status]||r.status}}<small>{{new Date(r.created*1000).toLocaleString()}} {{r.text}}</small></article><footer><button :disabled="page<=1" @click="page--;run(refreshRecords)">上一页</button>{{page}}<button :disabled="page*20>=total" @click="page++;run(refreshRecords)">下一页</button></footer></section>
      <section v-if="checks" class="panel"><h2>{{checks.ok?'开始条件通过':'开始条件未通过'}}</h2><p v-for="e in checks.errors" class="error">{{e}}</p><p v-for="w in checks.library.warnings">{{w.asset_id}}：{{w.reason}}</p><p>已验证待机入口：{{checks.library.entry||'无'}}</p></section>
    </main>
  </div>
  <div v-if="edit" class="modal"><section class="dialog form"><h2>编辑素材 · {{edit.name}}</h2><div class="endpoints"><div><img :src="objectUrl(edit.head)"><p>实际首帧</p></div><div><img :src="objectUrl(edit.tail)"><p>实际尾帧</p></div></div><label>名称<input v-model="edit.name" maxlength="50"></label><div class="grid"><label>用途<select v-model="edit.purpose"><option value="idle">待机</option><option value="interaction">互动</option><option value="transition">衔接</option></select></label><label>动作类别<input v-model="edit.category" maxlength="20"></label></div><label>情绪<select v-model="edit.emotions" multiple><option v-for="e in ['平静','开心','安慰','疑问','惊讶']">{{e}}</option></select></label><label>描述<textarea v-model="edit.description" maxlength="500"></textarea></label><div class="grid"><div v-for="side in ['start','end']"><label>{{side==='start'?'起始':'结束'}}姿态<select v-model="edit[side]"><option value="">请选择</option><option v-for="p in poses" :value="p.id">{{p.id}} · {{p.name}}</option></select></label><img class="thumb" v-if="poses.find(p=>p.id===edit![side])?.reference" :src="objectUrl(poses.find(p=>p.id===edit![side])?.reference)"><input v-model="poseName" placeholder="新姿态名称"><button @click="run(()=>addPose(edit!,side))">用当前端点新建</button></div></div><label class="check"><input v-model="edit.confirmed" type="checkbox">已逐项对照实际端点与参考图，确认对应</label><label class="check"><input v-model="edit.allow_speech" type="checkbox">允许说话（仍须口型准备）</label><details><summary>高级设置</summary><div class="grid"><label>裁剪起点<input v-model.number="edit.trim_start" type="number" min="0" step="0.04"></label><label>裁剪终点<input v-model.number="edit.trim_end" type="number" min="0" step="0.04"></label><label>最低速度<input v-model.number="edit.speed_min" type="number" min="0.9" max="1.1" step="0.01"></label><label>最高速度<input v-model.number="edit.speed_max" type="number" min="0.9" max="1.1" step="0.01"></label></div><label class="check"><input v-model="edit.allow_self_loop" type="checkbox">允许完整片段自循环</label><label class="check"><input v-model="edit.natural_loop_confirmed" type="checkbox">实际首尾帧已确认可自然回绕</label><p class="muted">裁剪保存会更新实际端点并使确认失效，需重新对照后确认。当前仅支持完整片段循环与末尾安全结束，内部切点待补。</p></details><p class="error">{{error}}</p><footer><button :disabled="busy" class="primary" @click="run(saveAsset)">保存</button><button @click="edit=null">取消</button></footer></section></div>
  <div v-if="preview" class="modal"><section class="dialog"><h2>{{preview.name}} · 原片预览</h2><video :src="objectUrl(preview.object)" controls muted playsinline></video><p>原片默认静音；此预览不调用模型。</p><button @click="preview=null">关闭</button></section></div>
  <div v-if="detail" class="modal"><section class="dialog"><h2>记录详情</h2><pre>{{JSON.stringify(detail,null,2)}}</pre><h3>事件时序</h3><pre>{{JSON.stringify(events,null,2)}}</pre><button @click="detail=null">关闭</button></section></div>
  <div v-if="unsavedDialog" class="modal"><section class="dialog"><h2>有未保存改动</h2><footer><button @click="leave(true)">保存并离开</button><button @click="leave(false)">放弃改动</button><button @click="unsavedDialog=false">继续编辑</button></footer><p class="error">{{error}}</p></section></div>
</template>
