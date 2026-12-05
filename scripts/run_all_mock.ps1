$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

Write-Host "== 跑 3 个 Mock 案例 =="
python -m arrayboard run-all --backend mock --out build/mock
if ($LASTEXITCODE -ne 0) {
    Write-Host "Mock 回归失败" -ForegroundColor Red
    exit 1
}

Write-Host ""
Write-Host "== 跑单元测试 =="
python -m pytest -q
if ($LASTEXITCODE -ne 0) {
    Write-Host "单元测试失败" -ForegroundColor Red
    exit 1
}

Write-Host ""
Write-Host "全部通过。" -ForegroundColor Green
