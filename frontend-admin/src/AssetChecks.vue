<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{ asset: Record<string, any> }>()
const shortLabels: Record<string,string> = {'原片上传':'片','媒体参数':'参','首尾姿态关联':'姿','视频转码':'转','口型缓存':'缓','白平衡':'白','首尾帧检查与确认':'帧','可用性检查':'检'}
const checks = computed(() => {
  const a = props.asset
  const media: Record<string,string> = { queued:'等待处理', validating:'校验中', transcoding:'转码中', failed:'失败', ready:'已完成', caching:'转码完成，等待缓存' }
  const lip: Record<string,string> = { pending:'等待缓存', preparing:'缓存中', queued:'等待缓存', failed:'失败' }
  const color: Record<string,string> = { waiting_reference:'等待起始动作参考图', queued:'等待分析', analyzing:'分析中', matched:'等待应用', review:'需复查', failed:'失败' }
  const colorState = a.color_analysis?.state
  const transcode = a.media_steps?.transcode
  const cache = a.media_steps?.lip_cache
  const cacheFailedOnly = !a.media_steps && a.lip_cache_state==='failed' && /10061|缓存等待GPU超时|Connection refused/.test(a.lip_cache_error || '')
  const colorDone = !!a.color_version && ['applied','unchanged'].includes(colorState) && !a.color_pending && !a.color_building && !a.media_failure_stage
  const manualAccepted = !!a.color_review?.applied
  const colorDetail = [!colorDone && a.color_version?'保留旧成功版本':'',
    ...(a.color_analysis?.warnings || []).filter((w:string) => !(cacheFailedOnly && w===a.lip_cache_error))].filter(Boolean).join('；')
  const confirmed = !!a.confirmed && !!a.start && !!a.end && !!a.head && !!a.tail
  const recognitionFailed = (a.warnings || []).some((w:string) => w.includes('首尾姿态识别失败'))
  return [
    { label:'原片上传', done:!!a.object, text:a.object?'已上传':'未完成' },
    { label:'媒体参数', done:a.duration>0 && a.frame_count>0 && a.fps>0, text:a.duration>0 && a.frame_count>0 && a.fps>0?'时长、帧数、帧率有效':'等待有效媒体参数' },
    { label:'首尾姿态关联', done:!!a.start && !!a.end, text:a.start && a.end?'已设置':'未完整设置' },
    { label:'视频转码', done:transcode?transcode.state==='ready':['ready','caching'].includes(a.media_state) && !!a.proxy, text:transcode?(transcode.state==='ready'?(transcode.published?'已完成':'已完成，本次未发布'):transcode.state==='processing'?'转码中':transcode.state==='failed'?'失败':'等待转码'):cacheFailedOnly?'口型缓存失败，旧记录未单列转码结果':a.media_state==='ready'?(a.proxy?'已完成':'代理缺失'):media[a.media_state] || '未记录', failed:transcode?transcode.state==='failed':a.media_state==='failed' && !cacheFailedOnly, detail:transcode?.error || (!cacheFailedOnly && !transcode?a.media_error:'') },
    { label:'口型缓存', done:a.allow_speech && (cache?cache.state==='ready':a.lip_cache_state==='ready'), text:!a.allow_speech?'无需（仅静音）':cache?.state==='failed'?'本次失败':cache?.state==='processing'?'缓存中':cache?.state==='pending'?'等待缓存':a.lip_cache_state==='ready'?'已完成':a.lip_cache_state==='skipped'?(a.simulation?'模拟模式已跳过，未验证真实缓存':'已跳过，未生成缓存'):lip[a.lip_cache_state] || '未记录', failed:a.allow_speech && (cache?cache.state==='failed':a.lip_cache_state==='failed'), detail:cache?.error || a.lip_cache_error },
    { label:'白平衡', done:colorDone || manualAccepted, text:manualAccepted?(a.color_review.mode==='original'?'已人工接受，保留原色':'已人工接受，保留当前画面'):a.color_review?'已选择原片颜色，等待处理完成':colorDone?(colorState==='unchanged'?'已检查，无需校正':'校正已应用'):a.media_steps?.white_balance?.state==='ready'?(a.media_steps.white_balance.verified?'分析/复检已完成，等待整套发布':'分析已完成，等待转码复检'):cacheFailedOnly && colorState==='failed'?'旧记录混入缓存错误，请以背景诊断为准':color[colorState] || (a.color_version?'等待当前检查完成':'未分析'), failed:['failed','review'].includes(colorState) && !cacheFailedOnly && !a.color_review, detail:colorDetail },
    { label:'首尾帧检查与确认', done:confirmed, text:confirmed?(a.endpoint_source==='planning_generation'?'按生成参考通过（未做视觉检测）':'已人工确认'):recognitionFailed?'识别失败，仍可手动确认':a.endpoint_recognition?'已识别，待人工确认':'待检查并人工确认', failed:!confirmed && recognitionFailed },
    { label:'可用性检查', done:a.status==='available' && !a.error, text:a.status==='available' && !a.error?'文件及处理链路已就绪':a.media_state==='failed'?'前置处理未就绪':a.status==='unavailable' || a.status==='failed'?'未通过':a.status==='unchecked'?'待检查':'待完善后检查', failed:a.status==='unavailable' || a.status==='failed' || !!a.enable_block_reason, detail:a.enable_block_reason || a.asset_check?.errors?.join('；') || a.error },
  ]
})
</script>

<template>
  <ul class="asset-checks" aria-label="视频处理与检查明细">
    <li v-for="check in checks" :key="check.label" :class="check.failed?'failed':check.done?'done':'pending'" tabindex="0"
      :aria-label="check.label+'：'+check.text+(check.detail?'；'+check.detail:'')" :title="check.label+'：'+check.text+(check.detail?'；'+check.detail:'')">
      <span aria-hidden="true">{{shortLabels[check.label]}}</span>
      <span class="check-tooltip" role="tooltip"><strong>{{check.label}}</strong>：{{check.text}}<small v-if="check.detail">{{check.detail}}</small></span>
    </li>
  </ul>
</template>

<style scoped>
.asset-checks { list-style:none; display:flex; flex-wrap:nowrap; gap:3px; margin:8px 0; padding:0; min-width:197px; max-width:230px; font-size:12px }
.asset-checks li { position:relative; display:grid; place-items:center; width:22px; height:24px; border:1px solid #cbd3db; border-radius:5px; background:#eef1f4; color:#687887; cursor:help }
.asset-checks li.done { color:#166f50; background:#e2f4eb; border-color:#8ec6af }
.asset-checks li.failed { color:#a53030; background:#fde8e8; border-color:#dfa3a3 }
.check-tooltip { display:none; position:absolute; bottom:calc(100% + 7px); left:50%; transform:translateX(-50%); z-index:4; width:240px; padding:10px; border:1px solid #d7e0e7; border-radius:6px; background:white; color:#253749; box-shadow:0 4px 18px #142b3b22; font-size:12px; line-height:1.6; overflow-wrap:anywhere; pointer-events:none }
.asset-checks li:hover .check-tooltip,.asset-checks li:focus .check-tooltip { display:block }
.check-tooltip small { display:block; color:inherit }
</style>
