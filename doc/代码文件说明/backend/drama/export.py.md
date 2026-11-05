# export.py - 按时间线导出通用包和剪映草稿

代码路径：`backend/drama/export.py`。
适用业务版本：v1.1。
状态：已实现；剪映草稿待实际软件验证，Premiere 目标未实现。

## 职责与需求依据

按集时间线的采用版本生成导出目录，包含片段、字幕、清单、说明和可选剪映草稿，再压缩成 zip。平台不修改用户已有工程；换片仍以替换同名源文件为主。

依据：[v1.1 业务需求](../../../版本/v1.1/业务需求/业务需求.md) 4.9、[v1.1 技术方案](../../../版本/v1.1/技术方案/技术方案.md) 第 9 节、[时间线与外部剪辑方案](../../../版本/v1.1/技术方案/时间线与外部剪辑方案.md) 第 5 节。

## 入口与输入输出

- `export_episode(service, episode_id, target='package', width=1920, height=1080, fps=30.0)`：创建 `data/drama/exports/{集ID}-{时间}/`，包含 `clips/`、`manifest.json`、`subtitles.srt`、`README.md`；`target=jianying` 时额外生成 `jianying/draft_content.json` 和 `draft_meta_info.json`，最后压缩为同名 zip。
- REST：`POST /api/drama/episodes/{id}/export`，请求体可带 `target`、`width`、`height`、`fps`；`GET /api/drama/exports/{name}` 下载 zip。
- 返回：导出路径、下载地址、片段数、缺失段、未二采段、剪映草稿信息和清单。

## 处理流程与依赖

1. 校验导出目标只支持 `package` 和 `jianying`；直播运行中拒绝导出。
2. 校验集存在，读取所属项目和当前时间线视图。
3. 从时间线取采用片段，逐个检查素材可读性并用媒体探测读取宽高和实际时长；不可读的段进入缺失清单。
4. 未采用、缺视频的段也写入缺失清单，不阻断导出；选中提示词只有一采、没有二采的段单独写入 `unsecondpassed`，随返回、清单和页面列出。
5. 按分镜段 `order` 检查未二采的段，并按分镜段 `no` 复制视频为 `clips/S{段号}.mp4`，文件名固定，便于后续替换同名文件。
6. 生成清单：导出目标、项目、集、画布与帧率、采用阶段、素材校验值和大小、缺失原因。
7. 按实际导出片段的台词和取用时长生成 SRT；缺段不会在字幕时间轴中占位。
8. 需要剪映草稿时调用 `jianying.write_draft`，用实际片段路径、时长和台词生成视频轨与字幕轨。
9. 写导出说明，压缩目录；说明中的编号按是否生成剪映草稿动态调整。

## 约束、异常与日志

- 目标不是 `package` 或 `jianying` 时返回 `INVALID_ARGUMENT`，所以当前 `premiere` 不可用。
- 直播运行中返回 `LIVE_ACTIVE`；集不存在返回 `NOT_FOUND`。
- 只读对象存储，不删除生成文件；不修改提示词、分镜或时间线。
- 缺失片段不阻断导出，但会在返回、清单和页面中列出。
- 导出是同步操作，没有导出任务表，也没有后台队列。

## 验证与限制

`tests/test_drama_runtime.py` 覆盖无视频时的导出包、缺失段和未二采段；`tests/test_drama_api_full.py` 覆盖时间线采用后导出、非法目标和非法替换；`tests/test_jianying.py` 覆盖草稿结构。

尚未验证：真实视频复制后的完整包、剪映实际打开和替换同名素材、Premiere FCPXML（未实现）。
