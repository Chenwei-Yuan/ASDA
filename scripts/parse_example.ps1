param(
    [string]$Text = "做一块 8×8 的触觉阵列读出板，板框 50×35mm",
    [string]$Out = "specs/generated.yaml"
)

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

python -m arrayboard parse $Text --out $Out
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

python -m arrayboard plan $Out
