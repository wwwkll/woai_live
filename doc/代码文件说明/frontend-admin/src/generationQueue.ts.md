# generationQueue.ts

路径：`frontend-admin/src/generationQueue.ts`。依据[队列需求](../../../版本/v0.5/业务需求/ComfyUI视频生成队列需求.md)与[接口链路](../../../版本/v0.5/技术方案/ComfyUI前端接入与接口链路.md)。App只创建一个控制器，跨页面保留全局队列查询。

`createGenerationQueue(api)`提供snapshot、jobs、signature、pending/locked、generate、edit、control、recover、preflight和start/stop。snapshot使用后端current/queued/history，不自行伪造进度。查询并行去重，前一次结束后再安排下一次：活动任务2秒、空闲6秒、隐藏页面15秒；stop使迟到结果失效。初始化、刷新、挂载均不生成视频，preflight仅在用户点检查连接时调用。

generate显式接收卡片实体version与1～100整数次数，默认次数由页面提供。sessionStorage只保存每次用户提交意图的请求体、幂等键及可选已接收jobId，不存控制令牌。结果未知时保留原键；明确403/409/422等拒绝可清除意图，未知结果不得换参数静默重发。写入成功但查询失败保留jobId，后续核对不会重复提交。再次刷新只查询，显式重试才复用旧请求。

队列编辑携带全局版本及完整全局排序；次数修改另带各任务实体version。恢复区分retry-download与skip-unknown；原素材缓存重试不在此控制器。生成锁与后端ACTIVE集合一致，queued允许修订但旧任务不会自动改用新版。错误由页面展示，服务端仍最终校验。

验证：tests/frontend/generation_queue.test.cjs覆盖真实请求层和控制器的HTTP替身；不提交真实视频、不采样GPU、不取消或重启服务。

队列读取返回404时明确提示当前后台缺少接口、需要重新加载项目控制后台。该错误继续阻止生成，不自动重发生成请求，也不将缺少接口误报为队列为空。
