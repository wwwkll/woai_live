# test_live_output.py

代码路径：`tests/test_live_output.py`。适用版本：v0.5当前增量F10。测试以临时本机端口启动FFmpeg RTMP接收器，分别以B站/抖音输出设置发送红色最终画布副本与1kHz测试音，PyAV解码验证H.264/AAC、尺寸、像素和实际声音。测试文件均在隔离目录，不向外部平台推流，结束回收子进程。

另验证8帧队列堵塞时GUI投递不等待、启动失败不泄露目标地址，以及Player消费PCM副本只包含新消费样本、软件时钟舍入不能回退。依赖PyAV、imageio-ffmpeg、Qt图像；本机短传输不证明目标机长时同步、平台权限或编码性能。
