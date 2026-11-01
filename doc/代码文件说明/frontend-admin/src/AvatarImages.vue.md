# AvatarImages.vue - 按人物加载人设图列表，支持多选逐张上传并即时保存

代码路径：frontend-admin/src/AvatarImages.vue。适用版本v0.5，开发实现。依据：[人物人设图上传需求](../../../版本/v0.5/业务需求/人物人设图上传需求.md)。

props接收avatarId和App.api，挂载时加载所属人物图片；App用人物编号作key，切换时重建组件。upload读取文件多选列表，逐张用FormData提交，前端预检20MB，已成功图片立即加入列表，失败按文件汇总，不自动重试。独立uploading/error/notice不改变人物表单的保存及dirty状态。

使用归属校验的原图URL展示和打开图片，img懒加载、CSS contain，不裁剪或创建缩略图文件。名称通过Vue插值输出，打开新窗口使用noopener。支持PNG/JPEG/WebP/GIF，上传后立即保存；无单图删除、模型调用、姿态和素材联动。

验证为vue-tsc/Vite构建与对应API专项；目标机浏览器及实际存储待人工验收。
