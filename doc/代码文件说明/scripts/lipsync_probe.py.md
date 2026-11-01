# lipsync_probe.py - 实测口型服务流式输出的吞吐、首包延迟与缓冲欠载

代码路径：`scripts/lipsync_probe.py`。适用业务版本：v0.5（MVP）。涉及媒体时协议版本为1.0。

## 职责与依据

P0 探针：对本地口型服务的输出侧流式做实测，产出吞吐、首包与缓冲欠载数据，供决定“慢放/限长/提吞吐”策略。接口依据 `C:\models\musetalk\LIPSYNC_API.md`，缓冲语义复用 `backend/lipsync.py`。

## 入口、处理与约束

以 `--video/--audio` 提交本机绝对路径任务并强制 `options.stream=true`；后台线程读取 `/v1/jobs/{id}/stream` 记录字节到达时间，主线程轮询 `/v1/jobs/{id}` 记录进度，成功后下载 `/result` 并用 PyAV 统计实际帧数。按进度采样把每帧换算为到达时间，再用 `SegmentBuffer` 与播放时钟模拟启动门槛（默认1000ms）与容量（默认2000ms），输出欠载次数、累计停顿与最大积压。

## 验证与限制

探针不修改业务状态，只读服务并写入 `data/lipsync_probe.mp4`。帧到达时间由进度采样插值，精度受轮询间隔（0.5秒）限制；`/stream` 只统计字节不逐帧解码。结果受同机其他GPU任务影响，必须与负载情况一并记录，不能当作目标机性能承诺。
