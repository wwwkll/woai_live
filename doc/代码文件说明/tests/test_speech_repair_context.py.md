# test_speech_repair_context.py

代码路径：`tests/test_speech_repair_context.py`。适用v0.5。状态：HTTP封包模拟验证。依据[语音超长需求](../../版本/v0.5/业务需求/语音超长反馈与重新生成需求.md)，结果见[模拟报告](../../版本/v0.5/语音超长返修上下文模拟验证报告.md)。

## 职责与入口

pytest运行五个参数化生成器场景及一个Service真实任务入口场景。`install_transport`只替换httpx.Client的传输为MockTransport，保留DeepSeek的decide、完整messages构造、JSON序列化、bounded_post与响应／目录校验。`inspect_request`读取实际POST正文，核对原问题、原模板、人设、场景、姿态、记忆、声音风格、完整组级摘要目录及逐轮反馈。目录断言只保留组说明、video_count和时长区间，确认不再出现videos成员明细或路径/凭据。

## 输入输出与约束

输入全部为虚构自定义模板、弹幕、人物、记忆、素材元数据、脚本化DeepSeek响应和合成WAV。Service场景使用test_core的隔离数据库、临时对象及口型替身；不访问现场数据库、外部网络、真实凭据或GPU。

覆盖组只重选／只改写／两者结合／两轮返修、链缩写锁定实际成员、Service多句目标范围；断言TTS调用次数、真实样本数、原问题引用、每轮current_segment及reply_segments更新、返修辅助规则只追加一次、任务快照与实际HTTP消息一致、未消费内容不写入已播记忆。输出六份`tests/.artifacts/speech-repair-context/*.json`，仅含虚构HTTP正文／脚本响应和最终结果，不保存鉴权头；该目录为生成产物，不逐文件镜像。

测试异常由pytest显示并停止当前断言，不回退真实模型或运行配置。原始.venv启动器不可用时可用同版本Python3.12加载项目依赖并指定工作区临时目录。此验证不能证明真实模型语义、压缩保真、TTS听感或目标机性能。
