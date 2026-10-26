# verify_reversible_cache.py

代码路径：`tests/manual/verify_reversible_cache.py`，v0.5。按用户最新要求只调HTTP接口补验正反向真实口型缓存，不调用浏览器。

参数video指定上传的测试视频，output必须为项目tests/.artifacts下尚不存在的目录；base-url默认本机8765。只使用名称精确为“测试”的人物，开始确认没有活动直播。HTTP客户端直连trust_env=false，控制令牌仅留内存。

读取口型服务health后，新建独立interaction测试组、上传视频、等待实际media_state/lip_cache_state=ready且有缓存key；再创建独立反向组，等待真实缓存并核对文件、代理、缓存key独立及首尾对调。最后核对原人物设置未变化。所有新成员保持未启用，不重写原素材、不启停服务或重置GPU租约。

失败、校色失败、缺缓存key、实际缓存超时会明确失败，逐步骤写report.json供复查；240秒是验收观察期限，不等于模型性能达标指标。2026-10-25实际执行：服务health=200，正向缓存因GPU等待超时失败；GPU管理器8772的health和status直连均ConnectError。未完成真实反向缓存验收，未冒充通过。相关产物在tests/.artifacts/reversible-cache-api-20261025-01。
