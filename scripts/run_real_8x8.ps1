#Requires -Version 7.0
param(
    [switch]$Pcb,
    [switch]$Headless,
    [string]$Python = (Join-Path $PSScriptRoot '../.venv/Scripts/python.exe'),
    [string]$Cli,
    [string]$Out
)

Set-Location (Join-Path $PSScriptRoot '..')
$arguments = @('run', 'specs/08x08_nano.yaml', '--backend', 'lceda')
if ($Pcb) { $arguments += '--pcb' }
if ($Headless) { $arguments += '--headless' }
if ($Out) { $arguments += @('--out', $Out) }
& (Join-Path $PSScriptRoot 'lceda.ps1') -Python $Python -Cli $Cli -Arguments $arguments
exit $LASTEXITCODE
