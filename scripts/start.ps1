param([switch]$Workbench, [string]$Config, [switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
# 中文窗口默认 GBK 会把 UTF-8 中文显示成乱码；统一切到 UTF-8 再启动。
try { chcp 65001 >$null } catch {}
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
try { $OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
if (-not (Test-Path -LiteralPath '.venv/Scripts/python.exe')) { throw '请先按部署说明创建.venv并安装requirements.lock.txt' }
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
