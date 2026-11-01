# lip_cache.py - 登记并回收素材口型缓存引用，避免删除仍在使用的缓存

代码路径：`backend/lip_cache.py`。适用业务版本：v0.5。状态：平台开发实现，已按迁移后服务源码快照对齐；迁移完成及真实缓存联调待确认。

## 职责与依据

管理本数据库的MuseTalk素材缓存引用，依据[强制缓存及清理需求](../../公共/技术规范/MuseTalk强制重建素材缓存需求.md)。不删除服务目录或平台媒体文件。

## 入口与数据

`LipCache.prepare`接收客户端、代理文件、素材/分辨率/代理对象、冻结口型配置和force，返回prepare结果；`evidence`提取cached/rebuilt/generation供媒体版本保存。`inventory`获取当前服务完整分页清单；`snapshot`给出本地登记与引用诊断；`cleanup`每次至多释放一个已确认引用；`tick`在既有媒体线程空闲时最多每60秒尝试一次。

使用现有Entity JSON：`lip_cache_owner`保存该库稳定随机owner_id；`lip_cache_binding`记录素材、分辨率、代理、服务地址、凭据引用名、owner/reference、服务key/代次及释放结果，无新增表或迁移。reference由素材/分辨率/代理/地址确定。凭据由Vault按key_ref读取，不存密钥正文。复制数据库后并行使用的owner隔离尚需部署联调确认，不能将未知库认作当前库所有。

## 流程与生命周期

prepare前落preparing并配置客户端cache_reference；普通调用沿用原签名，force显式传递。prepare及引用清单确认成功落bound；请求失败、引用登记待核对或强制返回同key旧代次落unknown，不猜测远端是否已完成。引用待核对不抛弃已成功的媒体结果，绑定error保留原因。原始cached/rebuilt/generation由调用者写入发布版本。

完整扫描所有Entity嵌套对象引用，排除本模块记录及已removed素材，保留所有人物、变体、候选和历史任务快照引用。扫描保守，历史记录仍引用代理时会延迟释放；不会根据当前页面、文件名、未勾选或清单差集直接删除。历史无登记缓存不自动认领。

清理只作用于当前服务地址、本库服务已明确确认登记、且本地不再引用的绑定。直播/测试/试听、排队或正在处理媒体（含GPU口型线程执行中，2026-10-27起经`service.gpu_busy()`判断）时暂停。持业务锁完成复核与远端释放，防止本进程引用竞态；服务端须原子保护其他客户端/排队job/预取/运行持有。

释放结果deleted/not_found/retained_shared使本平台绑定released；deferred_in_use与失败保留release_pending，300秒后可重试；不虚报物理回收。代次冲突记conflict。unknown/conflict仅能通过完整清单references的[owner_id,reference_id]二元数组证据恢复到bound，恢复当轮不删除；清单缺失或歧义保持原状态并延迟重试。仅处理当前端点，已换地址的旧绑定保留待核对。

## 异常、日志与验证

远端失败不会撤销视频删除，不吞掉prepare失败；释放结果以`asset.cache_release`事件持久化。引用/释放可经本地API诊断。状态更新均沿用Service锁及Database事务，网络prepare在事务外；清理网络期间持业务锁，单次远端调用有超时。

`tests/test_lip_cache.py`覆盖强制/普通、候选重试、代次、共享/历史引用保护、延迟及失败释放、未知结果恢复。真实空间回收、服务重启恢复、多客户端并发及目标机性能未验证；当前字段已按用户给出的新目录快照核对，服务启动后需真实联调。未知所有权、旧端点及仍被历史引用的缓存可能暂留，不承诺全部垃圾自动清空。

相同代理因服务算法变化返回新key时，保留旧key的retired绑定；退休绑定按全库lip_cache_key引用保护，不因覆盖主绑定而遗失旧缓存清理记录。相关测试覆盖新旧key并存和历史任务保留。
