# jianying.py - 生成剪映专业版明文草稿（单轨与 v1.2 多轨）

代码路径：`backend/drama/jianying.py`。
适用业务版本：v1.1（单轨）/ v1.2（`build_tracks_draft` 多轨）。
状态：已实现并通过结构测试；实际剪映打开和替换素材待验证。

## 职责与需求依据

把按时间线排好的片段写成剪映专业版可识别的草稿目录，包含视频轨和字幕轨，全部硬切。只生成新草稿，不修改用户已有工程，也不读回外部时间线。

依据：[v1.1 业务需求](../../../版本/v1.1/业务需求/业务需求.md) 4.9、[时间线与外部剪辑方案](../../../版本/v1.1/技术方案/时间线与外部剪辑方案.md) 5.2。

## 入口与输入输出

- `build_draft(clips, width=1920, height=1080, fps=30.0)`：返回草稿字典，不写文件。
- `write_draft(folder, clips, name, width, height, fps)`：在 `folder` 下写 `draft_content.json`、`draft_meta_info.json`，返回时长、轨道数、片段数、帧率和画布尺寸。
- 输入 clip 字段：`file`（片段绝对路径）、`in`、`duration`、`source_duration`、`width`、`height`、`text`（台词，可为空）。
- v1.2 多轨（剧情剪辑）：`build_tracks_draft(video_clips, audio_tracks, text_clips, ...)` / `write_tracks_draft(...)`。视频片段可选 `volume/speed/muted/transform(x,y,scale,rotation,alpha)/fade_in/fade_out/keyframes/transition`；音频轨为 `{'name','clips'}` 列表；文本条目含 `text/position/duration`。字幕轨由 text_clips 生成。

## 处理流程与依赖

1. 以剪映 5.9.0 的明文草稿结构为模板，写入画布、帧率、平台标识和版本号。
2. 每个片段登记一条视频素材，路径使用绝对路径并把反斜杠转成正斜杠；素材时长取源视频实际时长。
3. 每个视频片段生成一个速度引用，片段按累计时间排列，`target_timerange` 控制时间线位置，`source_timerange` 控制入点和取用时长。
4. 有台词的片段额外生成一条字幕素材和文本片段，文本片段与视频片段共用速度引用，但 `source_timerange` 为空。
5. 视频轨固定输出，字幕轨在存在台词时输出；`duration` 为整集累计微秒数。
6. 元信息文件写入草稿名称、目录、总时长、素材占位和封面等字段，供剪映识别草稿。

## 约束、异常与日志

- 单轨 `build_draft` 只做硬切，不写转场、特效、滤镜、关键帧、音频轨和调色；多轨函数为剧情剪辑导出新增，音量/变速/变换/透明度可写，音频淡入淡出写 `audio_fades`，视频淡入用透明度关键帧近似，转场只写名称与参数（资源由剪映客户端解析，可能显示"加载失败"）。
- 字幕使用纯文本，字号、颜色固定在白字默认样式，不读取用户的字幕样式。
- 不写日志；文件写入失败由调用方处理。
- 草稿格式非官方，剪映版本升级后可能失效；新版若加密草稿，需要重新适配或回退通用包。
- 不读取或覆盖用户已有草稿目录中的其他文件。

## 验证与限制

`tests/test_jianying.py` 覆盖两段视频加一条字幕的草稿结构；`tests/test_drama_edit.py::test_jianying_tracks_draft_fields` 覆盖多轨函数（音量、变速、变换、透明度关键帧、音频淡入淡出材料与转场名称）。

尚未验证：剪映实际打开草稿、多轨草稿与音量/变速/转场在剪映中的显示、中文路径、替换同名素材后入出点和字幕是否保留。开发机尚未安装剪映，登记版本号和实测结果待补。
