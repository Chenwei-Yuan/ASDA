#Requires -Version 7.0
param(
    [string]$Text = '做一块 8×8 的触觉阵列读出板，板框 50×35mm',
    [string]$Out = 'specs/generated.yaml',
    [string]$Python = (Join-Path $PSScriptRoot '../.venv/Scripts/python.exe')
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath (Join-Path $PSScriptRoot '..')
& $Python -X utf8 -m arrayboard parse $Text --out $Out
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $Python -X utf8 -m arrayboard plan $Out
exit $LASTEXITCODE
