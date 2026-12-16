param([switch]$Workbench, [string]$Config, [switch]$CheckOnly, [switch]$Restart)
$ErrorActionPreference = 'Stop'
# 中文窗口默认 GBK 会把 UTF-8 中文显示成乱码；统一切到 UTF-8 再启动。
try { chcp 65001 >$null } catch {}
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
try { $OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
if (-not (Test-Path -LiteralPath '.venv/Scripts/python.exe')) { throw '请先按部署说明创建.venv并安装requirements.lock.txt' }
if ($Restart) {
    # 受控重启：核对目标进程身份、正常停止、确认端口释放后再启动，并做限时就绪核对。
    # 不按进程名批量结束任何 Python 或 MCP 转发进程；省略 -Config 时复用运行中实例的启动参数。
    if ($Workbench) { throw '-Restart仅适用于控制服务，不能与-Workbench同时使用' }
    if ($CheckOnly) { throw '-Restart不做配置检查；只想核对时运行 scripts/service_control.py status' }
    $restartArgs = @('scripts/service_control.py', 'restart')
    if ($Config) { $restartArgs += @('--config', $Config) }
    & .venv/Scripts/python.exe @restartArgs
    if ($LASTEXITCODE -ne 0) { throw "受控重启失败，退出码 $LASTEXITCODE；日志见上方报告" }
    exit 0
}
if ($Workbench) {
    if ($Config -or $CheckOnly) { throw 'Config和CheckOnly仅适用于控制服务' }
    & .venv/Scripts/python.exe -m workbench
} else {
    $backendArgs = @('-m', 'backend')
    if ($Config) { $backendArgs += @('--config', $Config) } else { $backendArgs += '--simulation' }
    if ($CheckOnly) { $backendArgs += '--check-only' }
    & .venv/Scripts/python.exe @backendArgs
}
if ($LASTEXITCODE -ne 0) { throw "启动失败，退出码 $LASTEXITCODE" }
