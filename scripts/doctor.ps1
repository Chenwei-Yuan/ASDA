param(
    [string]$Python = 'python',
    [string]$Cli
)

Set-Location (Join-Path $PSScriptRoot '..')
& (Join-Path $PSScriptRoot 'lceda.ps1') -Python $Python -Cli $Cli -Arguments @('doctor')
exit $LASTEXITCODE
