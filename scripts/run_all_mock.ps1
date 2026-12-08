#Requires -Version 7.0
param(
    [string]$Python = (Join-Path $PSScriptRoot '../.venv/Scripts/python.exe')
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Join-Path $PSScriptRoot '..')
& $Python -X utf8 -m arrayboard run-all --backend mock --out build/mock
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& (Join-Path $PSScriptRoot 'test.ps1') -Python $Python -Offline -Arguments @('-q')
exit $LASTEXITCODE
