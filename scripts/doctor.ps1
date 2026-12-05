$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

Write-Host "== 检查 lceda-pro =="
python -m arrayboard doctor
if ($LASTEXITCODE -ne 0) {
    Write-Host ""
    Write-Host "未连接。请先手动启动嘉立创EDA专业版并登录，再重跑本脚本。" -ForegroundColor Yellow
    exit 1
}
