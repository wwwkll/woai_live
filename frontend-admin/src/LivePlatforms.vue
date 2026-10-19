<script setup lang="ts">
import { onMounted, onUnmounted, ref } from 'vue'
type Row = Record<string, any>
const props = defineProps<{api:(path:string,method?:string,data?:any)=>Promise<any>}>()
const platforms = [{id:'bilibili',name:'B站'},{id:'douyin',name:'抖音'}]
const inputs=ref<Row>({}), outputs=ref<Row>({}), states=ref<Row>({}), records=ref<Row[]>([])
const error=ref(''), notice=ref(''), busy=ref(false), kind=ref('gift'), filter=ref(''), page=ref(1), more=ref(false)
const labels:Row={disconnected:'未连接',connecting:'连接中',connected:'接收中',reconnecting:'重连中',failed:'失败'}
let timer:ReturnType<typeof setInterval>|undefined
let polling=false
async function run(action:()=>Promise<void>) {
  if(busy.value)return
  busy.value=true;error.value='';notice.value=''
  try {await action()} catch(e) {error.value=e instanceof Error?e.message:String(e)} finally {busy.value=false}
}
async function refresh() {
  const [live, rows]=await Promise.all([props.api('/live-inputs'), props.api(`/live-records?kind=${kind.value}&platform=${filter.value}&page=${page.value}`)])
  states.value=live.states;records.value=rows.items;more.value=rows.has_more
}
async function saveInput(id:string) {
  const value=inputs.value[id]
  const fields=['mode','room_id','app_id','access_key_id','bridge_url','access_key_secret','identity_code','bridge_token','clear_credentials','test_mode']
  inputs.value[id]=await props.api('/live-inputs/'+id,'PUT',Object.fromEntries(fields.filter(k=>value[k]!==undefined).map(k=>[k,value[k]])))
  notice.value='接收配置已保存；需要另行点击连接'
}
async function saveOutput(id:string) {
  const value=outputs.value[id]
  const fields=['server_url','stream_key','clear_credentials','width','height','bitrate_kbps']
  outputs.value[id]=await props.api('/streaming/settings/'+id,'PUT',Object.fromEntries(fields.filter(k=>value[k]!==undefined).map(k=>[k,value[k]])))
  notice.value='推流配置已保存；请在工作台开始/停止推流'
}
async function command(id:string,action:string) {await props.api(`/live-inputs/${id}/${action}`,'POST');await refresh()}
onMounted(()=>run(async()=>{
  const [live,stream]=await Promise.all([props.api('/live-inputs'),props.api('/streaming/settings')])
  inputs.value=live.settings;outputs.value=stream;await refresh()
  timer=setInterval(async()=>{if(polling||busy.value)return;polling=true;try{await refresh()}catch(e){error.value=e instanceof Error?e.message:String(e)}finally{polling=false}},2000)
}))
onUnmounted(()=>{if(timer)clearInterval(timer)})
</script>

<template>
  <section>
    <p class="error" v-if="error">{{error}}</p><p v-if="notice">{{notice}}</p>
    <p>接收、生成会话、推流分别控制。礼物只展示和记录，不调用模型、不自动感谢。接收连接不代表平台已开播。</p>
    <article v-for="p in platforms" :key="p.id" class="panel">
      <h2>{{p.name}} · 弹幕与礼物接收</h2>
      <template v-if="inputs[p.id]">
        <p>{{labels[states[p.id]?.status]||'未连接'}} · 已接收 {{states[p.id]?.received||0}} · 无效事件 {{states[p.id]?.rejected||0}}</p>
        <p class="error">{{states[p.id]?.error}}</p>
        <div class="grid">
          <label>接收方式<select v-model="inputs[p.id].mode"><option value="bridge">本地事件桥（外部工具）</option><option v-if="p.id==='bilibili'" value="bilibili_open">B站直播开放平台</option></select></label>
          <label>直播间编号<input v-model="inputs[p.id].room_id" maxlength="100"></label>
        </div>
        <div v-if="inputs[p.id].mode==='bilibili_open'" class="grid">
          <label>应用ID<input type="number" v-model.number="inputs[p.id].app_id"></label>
          <label>Access Key ID<input v-model="inputs[p.id].access_key_id" autocomplete="off"></label>
          <label>Access Key Secret<input type="password" v-model="inputs[p.id].access_key_secret" :placeholder="inputs[p.id].has_access_key_secret?'已保存，留空保留':'未保存'" autocomplete="new-password"></label>
          <label>主播身份码<input type="password" v-model="inputs[p.id].identity_code" :placeholder="inputs[p.id].has_identity_code?'已保存，留空保留':'未保存'" autocomplete="new-password"></label>
        </div>
        <div v-else class="grid">
          <label>本机WebSocket地址<input v-model="inputs[p.id].bridge_url" placeholder="ws://127.0.0.1:9898"></label>
          <label>工具令牌（如需要）<input type="password" v-model="inputs[p.id].bridge_token" :placeholder="inputs[p.id].has_bridge_token?'已保存，留空保留':'未保存'" autocomplete="new-password"></label>
        </div>
        <p class="muted" v-if="p.id==='douyin'">安装直播伴侣不等于具有数据接入权限。这里连接能输出约定事件的授权插件/本地工具，不会自动从直播伴侣读取消息。</p>
        <p class="muted" v-else>B站官方接入需开发者应用及主播身份码；房间号不能代替身份码。本地事件桥需外部工具符合项目事件协议。</p>
        <label class="check"><input type="checkbox" v-model="inputs[p.id].clear_credentials">清除旧接收凭据（保存后生效）</label>
        <label class="check"><input type="checkbox" v-model="inputs[p.id].test_mode">测试采集（记录标为测试，评论不进入AI队列）</label>
        <div class="toolbar"><button :disabled="busy" @click="run(()=>saveInput(p.id))">保存接收配置</button><button :disabled="busy" @click="run(()=>command(p.id,'connect'))">连接</button><button :disabled="busy" @click="run(()=>command(p.id,'disconnect'))">断开</button></div>
      </template>
      <h2>{{p.name}} · 直接推流</h2>
      <template v-if="outputs[p.id]">
        <div class="grid">
          <label>推流地址<input type="password" v-model="outputs[p.id].server_url" :placeholder="outputs[p.id].has_server_url?'已保存，留空保留':'rtmp:// 或 rtmps://'" autocomplete="new-password"></label>
          <label>串流密钥<input type="password" v-model="outputs[p.id].stream_key" :placeholder="outputs[p.id].has_stream_key?'已保存，留空保留':'平台如提供完整地址可留空'" autocomplete="new-password"></label>
          <label>宽度<input type="number" step="2" v-model.number="outputs[p.id].width"></label><label>高度<input type="number" step="2" v-model.number="outputs[p.id].height"></label>
          <label>视频码率 kbps<input type="number" v-model.number="outputs[p.id].bitrate_kbps"></label>
        </div>
        <p class="muted">25fps，H.264/AAC，复用最终画面和语音；需要平台提供有效推流权限与地址。抖音不保证所有账号可取得推流码。</p>
        <label class="check"><input type="checkbox" v-model="outputs[p.id].clear_credentials">清除旧推流地址和密钥（保存后生效）</label>
        <button :disabled="busy" @click="run(()=>saveOutput(p.id))">保存推流配置</button>
      </template>
    </article>
    <section class="panel"><h2>来源记录</h2>
      <div class="toolbar"><select v-model="kind" @change="page=1;run(refresh)"><option value="gift">礼物</option><option value="event">全部来源事件</option></select><select v-model="filter" @change="page=1;run(refresh)"><option value="">全部平台</option><option v-for="p in platforms" :value="p.id">{{p.name}}</option></select></div>
      <table><thead><tr><th>接收时间 / 来源</th><th>观众</th><th>内容</th><th>状态 / 来源编号</th></tr></thead><tbody><tr v-for="r in records" :key="r.id"><td>{{new Date(r.received_at*1000).toLocaleString()}}<small>{{r.platform}} · {{r.room_id}} {{r.test?'[测试]':''}}</small></td><td>{{r.display_name||r.viewer_id||'平台未提供'}}</td><td>{{r.event_type==='gift'?(r.gift_name||r.gift_id||'平台未提供名称')+' × '+r.quantity:r.text}}<small v-if="r.quantity_mode==='cumulative'">连击累计数量</small></td><td>{{r.status}}<small>{{r.event_id}}</small></td></tr></tbody></table>
      <p v-if="!records.length">暂无记录</p><footer><button :disabled="page<=1||busy" @click="page--;run(refresh)">上一页</button>{{page}}<button :disabled="!more||busy" @click="page++;run(refresh)">下一页</button></footer>
    </section>
  </section>
</template>
