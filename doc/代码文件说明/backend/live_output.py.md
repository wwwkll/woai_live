# live_output.py - 校验并加密保存两个直播平台的推流地址与密钥

代码路径：`backend/live_output.py`。适用版本：v0.5当前增量F10。依据：直播推流需求与方案。

StreamSettings校验RTMP/RTMPS、偶数尺寸与最大像素总量、码率及控制字符。settings读取/保存两平台独立stream_output设置，复用entities，无新增DDL；server_url和stream_key经Vault保存不透明引用。默认GET只返回has_*和公开媒体规格，private=True仅供受认证POST解析一次工作台私有目标地址。

空值保留、clear_credentials清除后可填新值。完整地址不强制追加密钥；分开填写时拼接服务器和密钥。异常为固定中文ValueError，不把目标地址放入错误。main.py保护私有解析且校验运行会话；该模块不创建平台直播间或直接启动编码。

测试覆盖配置、权限、凭据保留及校验脱敏；真实平台地址资格、有效期及观众端未验证。
