# edit_export.py - 按剪辑时间线导出通用包、剪映草稿与 MP4

代码路径：`backend/drama/edit_export.py`。
适用业务版本：v1.2。
状态：已实现（解析、通用包、剪映多轨草稿、MP4 命令组装与真实渲染）；MP4 中转场、特效、滤镜、变换、关键帧不参与渲染。

## 职责与需求依据

实现[剧情剪辑需求](../../../版本/v1.2/业务需求/剧情剪辑需求.md)第 6 节导出：基于 `edit.py` 的集级剪辑时间线生成三种产物，每次新目录不覆盖旧工程；占位与缺素材不写入，列出缺段并要求确认。

## 入口与输入输出

- `_resolve_items(service, db, data)`：把条目解析成视频、按轨音频、字幕预览与缺段；素材路径走 `service.store`，宽高时长走 `media.probe`，音频轨有无用 `av` 判断。
- `export_edit(...)`：目标 `package|jianying|mp4`；目录 `data/drama/exports/edit-{集ID}-{时间}`。package/jianying 压 zip（clips/、audio/、manifest.json、subtitles.srt，剪映目录在 jianying/）；mp4 渲染单个成片并连同打包。
- `_render_mp4`：ffmpeg filter_complex——黑场底图 + 逐条目 overlay（变速、淡入淡出、缩放铺满）+ 多输入 amix（变速走 atempo 链、音量、adelay 定位）。
- `_atempo_chain`：atempo 0.5～2 链式到目标倍速。
- `create_router`：`POST /api/drama/episodes/{id}/edit-export`、`GET /api/drama/exports/{name}`（zip 下载，与 v1.1 导出共用目录）。

## 处理流程与依赖

缺素材且未带 `allow_missing` 时抛 `CONFIRM_REQUIRED`（错误详情带缺段清单）；直播运行中拒绝。清单含条目、轨道、入出点、时间线位置、音量、变速、占位与缺段。

依赖：`jianying.write_tracks_draft`（多轨草稿）、`edit._stored`（取剪辑时间线）、`imageio-ffmpeg`（ffmpeg 二进制）。

## 约束、异常与日志

- 转场/特效/滤镜资源不预下载，仅把名称与参数写入草稿，由剪映客户端解析。
- MP4 渲染是同步子进程，超时 3600 秒；失败抛 `EXPORT_FAILED` 带 ffmpeg 简短输出。
- 下载路由与 v1.1 `export.py` 的同名路由共目录；两者都只放行 zip。

## 验证与限制

`tests/test_drama_edit.py` 覆盖缺段确认、剪映导出与 zip 下载；MP4 用替换 ffmpeg 子进程验证滤镜图组装（不验证真实转码）。真实渲染的画质/性能、剪映 5.9 打开多轨草稿待剪映与目标机验证。
