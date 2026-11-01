# generationQueue.ts - 创建全局生成队列控制器，负责快照读取、生成、排序与恢复请求

## 当前多提示词行为（2026-10-27）

generate接受提示词id和可选目标数量，按策划id＋提示词id存储幂等提交意图，pending可精确定位提示词。目标缺口由后端决定；skipped回执立即清理意图，不误记未知job。旧无提示词调用仍兼容。卡片级locked继续保护原有公共编辑。

依据：[多提示词与一致性检查需求](../../../版本/v0.5/业务需求/多提示词与一致性检查需求.md)。验证使用隔离库、内存模型/队列替身及前端构建；真实模型、生成效果与目标机另验收。以下旧单提示词约定以本节为准。

路径：`frontend-admin/src/generationQueue.ts`。依据[队列需求](../../../版本/v0.5/业务需求/ComfyUI视频生成队列需求.md)与[接口链路](../../../版本/v0.5/技术方案/ComfyUI前端接入与接口链路.md)。App只创建一个控制器，跨页面保留全局队列查询。

`createGenerationQueue(api)`提供snapshot、jobs、signature、pending/locked、generate、edit、control、recover、preflight、refreshRemote和start/stop。snapshot使用后端current/queued/history，不自行伪造进度。查询并行去重；start只在挂载时读取一次，不设定时刷新。refreshRemote调用后端手动刷新接口，由后端即时核对当前活动任务后返回最新快照，不派发新任务；页面“刷新状态”按钮使用它。刷新只读取后端快照，不触发业务表轮询，也不属于写请求重试。初始化、刷新、挂载均不生成视频，preflight仅在用户点检查连接时调用。

generate显式接收卡片实体version与1～100整数次数，默认次数由页面提供。sessionStorage只保存每次用户提交意图的请求体、幂等键及可选已接收jobId，不存控制令牌。结果未知时保留原键；明确403/409/422等拒绝可清除意图，未知结果不得换参数静默重发。写入成功但查询失败保留jobId，后续核对不会重复提交。再次刷新只查询，显式重试才复用旧请求。

队列编辑携带全局版本及完整全局排序；次数修改另带各任务实体version。恢复区分retry-download与skip-unknown；原素材缓存重试不在此控制器。生成锁与后端ACTIVE集合一致，queued允许修订但旧任务不会自动改用新版。错误由页面展示，服务端仍最终校验。

remove(ids)立即调用edit，仅发送当前队列版本和去重delete_ids，不带次数或排序草稿；失败刷新核对并抛回原错误，不自动重发。edit/control/recover通过mutate采用返回快照并推进本地写回代次；refresh丢弃早于成功写回发出的迟到读取，避免已移除项回显。

验证：tests/frontend/generation_queue.test.cjs覆盖真实请求层和控制器的HTTP替身；不提交真实视频、不采样GPU、不取消或重启服务。

队列读取返回404时明确提示当前后台缺少接口、需要重新加载项目控制后台。该错误继续阻止生成，不自动重发生成请求，也不将缺少接口误报为队列为空。
