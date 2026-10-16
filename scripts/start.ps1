param([switch]$Workbench)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot
if (-not (Test-Path -LiteralPath '.venv/Scripts/python.exe')) { throw '请先按部署说明创建.venv并安装requirements.lock.txt' }
if ($Workbench) {
    & .venv/Scripts/python.exe -m workbench
} else {
    & .venv/Scripts/python.exe -m backend --simulation
}
if ($LASTEXITCODE -ne 0) { throw "启动失败，退出码 $LASTEXITCODE" }
