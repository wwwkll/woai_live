type Asset = Record<string, any>

// 控制“需复查”计数、筛选和人工处理入口的业务语义；兼容旧接口缺少派生字段。
export function needsColorReview(asset: Asset): boolean {
  if (asset.color_review?.applied) return false
  if (asset.color_pending || asset.color_building || asset.color_media_pending) return false
  if (typeof asset.color_needs_review === 'boolean') return asset.color_needs_review
  const state = asset.color_analysis?.state
  if (['review', 'failed'].includes(asset.media_steps?.white_balance?.state)) return true
  if (['applied', 'unchanged'].includes(state)) return false
  if (['review', 'failed', 'waiting_reference'].includes(state)) return true
  if (['queued', 'analyzing', 'matched'].includes(state)) return false
  return !!asset.color_analysis?.warnings?.length
}
