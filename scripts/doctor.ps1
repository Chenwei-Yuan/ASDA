#Requires -Version 7.0
param(
    [string]$Python = (Join-Path $PSScriptRoot '../.venv/Scripts/python.exe'),
    [string]$Cli
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$report = [ordered]@{
    ok = $false
    powershell = @{ ok = $true; version = "$($PSVersionTable.PSVersion)"; executable = [Environment]::ProcessPath }
    python = $null
    eda = $null
}
$interpreter = Get-Command $Python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
if (!$interpreter) {
    $report.python = @{ ok = $false; error = 'Project Python not found. Run scripts/setup.ps1.' }
} else {
    $check = @'
import importlib.metadata as md
import json
from pathlib import Path
import sys

deps = {}
for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    if not line or line.startswith("#"):
        continue
    name, expected = line.split("==")
    try:
        installed = md.version(name)
    except md.PackageNotFoundError:
        installed = None
    deps[name] = {"required": expected, "installed": installed, "ok": expected == installed}
try:
    import arrayboard
    import pytest
    import yaml
    package = arrayboard.__version__
except ImportError:
    package = None
print(json.dumps({
    "ok": sys.version_info[:2] == (3, 12) and sys.implementation.name == "cpython"
    and sys.prefix != sys.base_prefix and package == "0.1.1" and all(x["ok"] for x in deps.values()),
    "version": sys.version.split()[0], "executable": sys.executable,
    "virtualenv": sys.prefix != sys.base_prefix, "arrayboard": package, "dependencies": deps,
}))
'@
    $output = & $interpreter.Source -X utf8 -c $check (Join-Path $root 'requirements.txt') | Out-String
    if ($LASTEXITCODE -eq 0 -and $output.Trim()) {
        $report.python = $output | ConvertFrom-Json
        Push-Location -LiteralPath $root
        try {
            $eda = & (Join-Path $PSScriptRoot 'lceda.ps1') -Python $interpreter.Source -Cli $Cli -Arguments @('doctor') | Out-String
            $edaExit = $LASTEXITCODE
            $report.eda = $eda | ConvertFrom-Json
            if ($report.eda.cli -and (Test-Path -LiteralPath $report.eda.cli -PathType Leaf)) {
                $installed = (Get-Item -LiteralPath $report.eda.cli).VersionInfo.ProductVersion
                $report.eda | Add-Member -NotePropertyName installedVersion -NotePropertyValue $installed
            }
            $report.ok = $report.python.ok -and $edaExit -eq 0 -and $report.eda.mode -in @('HALF_OFFLINE', 'OFFLINE')
        } catch {
            $report.eda = @{ ok = $false; connected = $false; error = $_.ToString() }
        } finally {
            Pop-Location
        }
    } else {
        $report.python = @{ ok = $false; error = 'Python environment probe failed.' }
    }
}
$report | ConvertTo-Json -Depth 10
if (!$report.ok) { exit 1 }
exit 0
