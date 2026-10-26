# test_musetalk_contract.py

代码路径：`tests/test_musetalk_contract.py`。适用业务版本：v0.5。状态：显式运行的迁移后服务源码契约测试，不代表真实模型或网络联调。

## 职责与输入输出

依据[缓存协议](../../公共/技术规范/LIPSYNC_API.md)和[交接第7节](../../公共/技术规范/MuseTalk强制重建素材缓存需求.md)，从环境变量WOAI_MUSETALK_SOURCE读取已确认的MuseTalk源码目录。不设置时pytest明确skip，不扫描机器猜路径。

fixture直接加载该目录的avatar_store.py和lipsync_service.py，构造不执行模型初始化的Engine、真实FastAPI路由和替身构建器；缓存/源样本全部在pytest临时目录，TestClient通过MockTransport接到平台LocalLipSync。使用测试专用令牌，不读取现场凭据。不监听端口、不加载GPU模型、不修改服务文件；导入期间关闭外部pycache写入。测试前后校验两个源码文件哈希，期间变化则失败并要求重新核对。

## 验证与限制

覆盖prepare首次与热命中、force新代次及登记确认、完整清单和未知统计、HTTP 200代次冲突、实际删除及重复删除、渲染锁占用下延迟释放、新prepare取消待删、unknown归属保留和零释放字节。输出pytest断言结果，服务原有日志不含真实业务输入。

依赖现有pytest/httpx/FastAPI测试环境及显式提供的服务源码。迁移仍在进行时仅代表当前快照，不能宣称迁移完成、运行服务可用或真实GPU重建通过。
