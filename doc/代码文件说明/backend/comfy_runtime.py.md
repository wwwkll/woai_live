# comfy_runtime.py - 封装ComfyUI本机HTTP访问、GPU采样与进程重启

代码路径：`backend/comfy_runtime.py`。适用v0.5；依据[队列方案](../../版本/v0.5/技术方案/ComfyUI视频生成队列方案.md)。后端实现，真实取消/重启未测试。

`settings`合并并验证可选comfyui配置，默认workflow_path指向项目内锁定副本`work/comfyui/h3_pipe_lock_9c41f2.json`；`ComfyClient`只连接本机HTTP根地址，执行有界GET/上传/提交/按ID取消/流式下载，不使用环境代理。`ComfyClient`接收`client_id`参数，提交任务时登记给ComfyUI，WebSocket订阅必须复用同一标识才能收到该客户端的完成/失败推送；直播队列与短剧队列使用不同标识，避免互相顶掉连接。下载临时文件有最大字节限制，异常关闭；`safe_file`先把Windows反斜杠子目录统一为URL分隔符，再拒绝目录越界、盘符和非法输出类型，下载时以统一后的subfolder请求。远端原始错误不默认进入公开API。

`sample_gpu`以有4秒期限的nvidia-smi读取指定GPU UUID/利用率/功率/显存，解析失败返回None，不推断OOM。`GpuWindow.observe`只为正在执行的任务维护预热后的连续异常样本；正常/缺失/大间隔与任务切换清空，窗口达到条件返回证据。均值仅用于异常证据。

`LocalRecovery.restart`仅Windows且允许重启时运行。先校验根目录python/main.py与--port，再经PowerShell核对唯一监听PID的路径、命令和端口，停止对应Process并等待退出；不按进程名批量结束。隐藏启动原解释器及参数，保持cwd和TRITON_CACHE_DIR，将启动输出写受管日志comfyui-recovery.log。身份不符、不可取消或启动异常由队列暂停，不自动结束其他服务。

tests/test_comfyui.py覆盖窗口、路径、配置及队列层恢复分支；实际驱动采样已只读连通检查，进程恢复与GPU启发式误判率仍待用户授权真实验收。原始第三方源码与权重不复制到仓库。

## 远端协议校验

ComfyResponseError表示响应结构或大小非法。request读取中限制JSON响应16MiB并逐块检查10秒总期限，拒绝非对象/非JSON；queue校验running/pending列表和每项编号，history校验状态对象、completed布尔值、messages列表及outputs对象。safe_file先校验对象及文件名/子目录文本类型，拒绝控制字符并保留既有路径边界。上传/下载和已提交任务不因协议错误自动重发。专项tests/test_model_boundaries.py与test_comfyui.py使用替身，真实ComfyUI待验收。
