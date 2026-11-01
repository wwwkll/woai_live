# avatar_images.py - 保存人物人设原图的上传记录并按人物读取文件

代码路径：backend/avatar_images.py。适用版本v0.5，开发实现。依据：[人物人设图上传方案](../../版本/v0.5/技术方案/人物人设图上传方案.md)。

upload(service, avatar_id, file)检查人物和20MiB边界，Pillow验证PNG/JPEG/WebP/GIF可读性，重置流后原样写BlobStore；在服务锁/事务内再次检查人物，以avatar_image实体保存name/object/mime和parent归属，记录上传元数据事件。不改变Avatar，不调用media.image、模型或处理队列。

listing按人物列出现有记录；image_file严格核对实体类型、人物归属和人物存在，返回原图描述供HTTP FileResponse使用。无效文件、超限或归属错误抛ValueError。文件名去路径、截至255字符，不作磁盘路径；图片正文无重编码、识别或生成。

tests/test_avatar_images.py验证原图不变、多图/隔离、删除引用、输入拒绝、会话独立性与无生成副作用；目标机尚待验收。
