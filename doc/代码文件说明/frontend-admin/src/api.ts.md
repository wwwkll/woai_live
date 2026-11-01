# api.ts - 统一封装后台请求、内存令牌与401重试

路径：`frontend-admin/src/api.ts`。适用v0.5，依据[ComfyUI接口链路](../../../版本/v0.5/技术方案/ComfyUI前端接入与接口链路.md)。统一管理后台的JSON/FormData请求和控制令牌，供App及策划/队列调用，不向ComfyUI直连。

`createApiClient`返回api与authFetch；bootstrap响应更新内存令牌。401/403明确拒绝时重新bootstrap并重发原请求一次，保留原请求体与幂等键；网络断开、非JSON及未知结果不重发。ApiError保留HTTP状态供409/422和已知失败处理，errorMessage将字段数组转换为可读文字；短剧业务错误返回 `{ok:false,error:{code,message}}` 时提取其中的 message，页面不再只显示笼统的“未说明错误”。无令牌持久化，不记录密钥和请求全文。

输入为相对API路径、方法、可选数据/幂等键；输出解析后的响应或结构化异常。authFetch用于原有音频二进制试听。依赖浏览器fetch、Headers、FormData；Token仅在内存。前端隔离测试验证令牌恢复、错误格式及不重发网络失败；真实服务鉴权仍由后端Host/Origin/令牌验证。
