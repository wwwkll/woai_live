# MiMo 云端语音接入

适用版本：v0.5。接口依据：2026-10-17 阅读的[语音合成官方文档](https://mimo.mi.com/docs/zh-CN/quick-start/usage-guide/audio/speech-synthesis-v2.5)和[首次调用 API](https://mimo.mi.com/docs/zh-CN/quick-start/summary/first-api-call)。已实现适配与133项离线回归；用户提供凭据后，预置模型完成本机真实短句播放，VoiceDesign目前仅离线验证。

## 后台配置与音色

结束会话后，在模型服务的语音合成中选择“MiMo 云端语音合成”，基础地址填 `https://api.xiaomimimo.com/v1`，在后台密码框填写 API Key 并保存。密钥存入既有 Vault，不写进样例、日志或返回数据；切换提供商不会继承原提供商密钥。相同提供商留空密钥表示沿用，清除须勾选“清除密钥”。服务配置存在数据库，修改样例不会覆盖已有设置。

模型 `mimo-v2.5-tts` 对应预置音色：冰糖、茉莉、苏打、白桦、Mia、Chloe、Milo、Dean、mimo_default。系统显式默认冰糖，避免默认集群音色差异。`mimo-v2.5-tts-voicedesign` 对应文字音色描述，不接受预置音色。数字人表单按模型展示音色方式；切换服务或模型后须点击重新选择并保存，不能沿用 Qwen 的 seed、性别、年龄、采样参数。两种模型均可填写语气风格。音色设计每次根据相同描述请求，不承诺生成结果或身份完全一致。

本次不接入 voiceclone。预置模型不能仅靠语气描述变为 VoiceDesign。TTS 音色与说话视频素材池分别管理，视频仍交给现有本地 MuseTalk 链路。

## 调用与媒体边界

向基础地址的 `/chat/completions` 发起 POST，通过 `api-key` 头认证。待播文本原样置于 assistant 消息；描述和语气置于 user 消息。请求 `stream:false`、`audio.format:wav`；预置模型设置 audio.voice，设计模型不发送该字段并设置 optimize_text_preview:false，避免服务润色改变已确定回复。

读取 choices[0].message.audio.data，严格 Base64 解码，校验 WAV 与非空音频，重采样为48kHz、单声道、S16 WAV，交给原有编排、MuseTalk及唯一音频播放器。试听和正式任务使用同一适配。当前按完整句段返回文件，尚未接入 MiMo 流式播放；不改变本地媒体协议1.0。

项目侧在逐句生成时最多并发2路完整句段请求：前两句可同时合成，后续按播放窗口提前预取；MuseTalk提交和播放仍严格按句序。服务端并发额度、429限流与目标机收益以实际调用为准，本项目不自动重试收费请求。

单次请求期限120秒，响应上限64MiB；禁止重定向及自动重试收费请求。认证、限额、超时和无效音频给出可读错误，不输出原始响应正文或凭据。检查发起一次“你好”短句合成，试听也产生用量，检查失败仅预警而不阻止创建会话；实际语音请求失败须显示任务错误。

云端 TTS 无需启动本地 Qwen，MuseTalk 仍须可用。用户授权后已将本机TTS切换为MiMo预置模型、数字人绑定冰糖并保留语气、人设与素材池。此前真实全链路单次完成耗时77.11秒采用整条生成后播放；当前逐句路径的并发合成、句间衔接和目标机性能仍需单独验收，不能据此宣称实时或长期稳定。脱敏结果见项目data/mimo-real-bridge-result.json，版本测试报告记录边界。
