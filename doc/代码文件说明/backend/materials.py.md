# materials.py

代码路径：`backend/materials.py`。适用版本：v0.5。状态：已实现开发版，真实MuseTalk与目标机待验收。

## 职责与依据

依据[白平衡方案](../../版本/v0.5/技术方案/场景与素材白平衡方案.md)，为Service提供场景实体、历史兼容、校色触发及完整代理/口型版本发布。依赖数据库Entity/VideoGroup、BlobStore、color_matching/media、LocalLipSync。

## 入口与数据

`scenes/save_scene/select_scene/validate_scene`管理同人物场景；空scene_id为历史待整理，创建场景生成自己的自然正面姿态。`move_scene`按整个视频组归类，清除旧场景动作引用和确认。`color_request`在事务内冻结起始动作图片、输入指纹及递增color_generation；已有color_version时普通动作/图片修改不重算。`request_color`用于显式重校准；首次补选和补图由调用方自动入队。

`process_color_media`对color_managed素材接管旧转码入口：锁内取快照，锁外全帧分析/高光保护/编码/全帧复检/口型prepare，然后同一事务更新variants、顶层proxy与口型引用、color_version和color_analysis。白平衡不可靠时原色转码并告警；重校准失败保留旧整套引用。模拟模式跳过真实口型，真实模式调用已配置MuseTalk，图片及视频对象按哈希入库。

## 生命周期与异常

新源数据、裁剪及显式重校准使用新代次；已校准改动作/图保留原参考快照。发布核对代次、当前分辨率、口型服务版本及会话锁，迟到结果拒绝并保留重建待办；color_pending/color_media_pending持久化待办，color_building记录在制，重启由Service恢复。临时目录finally回收。未完成缓存不能发布新颜色版本，分辨率变体含color_fingerprint。失败事件`asset.color_failed`、成功事件`asset.color_published`不含大帧或凭据。

测试覆盖首次补选、成功后编辑不重算、场景隔离及prepare故障原子回退；详见[验证报告](../../版本/v0.5/白平衡验证报告.md)。不新增DDL；旧JSON缺字段按兼容默认读取，不自动全库重转码。未实现场景删除及自动跨场景切播。

同场景重复归类是无副作用操作，不清空组规则。

## 自定义采样位置

自定义位置保存在素材color_centers；request_color保存前校验四点、当前已保存起始动作及reference_checksum，缺少或过期引用409且不更改代次。显式改点强制从原片重建，输入签名和版本指纹含位置，完成后原子发布；事件asset.color_regions_saved。跨场景移动清空位置，会话只读和失败保留旧版本继续适用。
