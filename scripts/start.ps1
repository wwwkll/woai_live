param([switch]$Workbench, [string]$Config, [switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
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
