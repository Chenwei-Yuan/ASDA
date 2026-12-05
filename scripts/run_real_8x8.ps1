param(
    [switch]$Pcb
)

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

Write-Host "== 检查 lceda-pro =="
python -m arrayboard doctor
if ($LASTEXITCODE -ne 0) {
    Write-Host "未连接。请先启动嘉立创EDA专业版并登录。" -ForegroundColor Yellow
    exit 1
}

$args = @("-m", "arrayboard", "run", "specs/08x08_nano.yaml", "--backend", "lceda")
if ($Pcb) { $args += "--pcb" }

Write-Host "== 生成 8×8 =="
python @args
exit $LASTEXITCODE
