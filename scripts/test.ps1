#Requires -Version 7.0
param(
    [string]$Python = (Join-Path $PSScriptRoot '../.venv/Scripts/python.exe'),
    [string]$Cli,
    [switch]$Offline,
    [string[]]$Arguments = @()
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$Python = (Get-Command $Python -CommandType Application | Select-Object -First 1).Source
Push-Location -LiteralPath $root
try {
    if ($Offline) {
        & $Python -X utf8 -m pytest --ignore=tests/test_real_cli.py @Arguments
    } else {
        & (Join-Path $PSScriptRoot 'lceda.ps1') -Python $Python -Cli $Cli -Module pytest -RequireEda -Arguments (@('-s') + $Arguments)
    }
    $result = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $result
