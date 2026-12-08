#Requires -Version 7.0
param(
    [string]$Python,
    [string]$Venv = (Join-Path $PSScriptRoot '../.venv')
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$Venv = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Venv)
$venvPython = Join-Path $Venv 'Scripts/python.exe'
$uv = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
$versionCheck = 'import sys; raise SystemExit(sys.version_info[:2] != (3, 12) or sys.implementation.name != "cpython")'

if (!(Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    if ($Python) {
        $base = (Get-Command $Python -CommandType Application | Select-Object -First 1).Source
    } else {
        $base = $null
        if ($uv) {
            $found = & $uv.Source python find 3.12 2>$null | Select-Object -Last 1
            if ($LASTEXITCODE -eq 0 -and $found -and (Test-Path -LiteralPath $found -PathType Leaf)) { $base = $found }
        }
        $launcher = Get-Command py -CommandType Application -ErrorAction SilentlyContinue
        if (!$base -and $launcher) {
            $found = & $launcher.Source -3.12 -c 'import sys; print(sys.executable)' 2>$null | Select-Object -Last 1
            if ($LASTEXITCODE -eq 0 -and $found -and (Test-Path -LiteralPath $found -PathType Leaf)) { $base = $found }
        }
        if (!$base) {
            foreach ($name in @('python3.12', 'python')) {
                $command = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue
                if (!$command -or $command.Source -like '*\Microsoft\WindowsApps\*') { continue }
                & $command.Source -c $versionCheck
                if ($LASTEXITCODE -eq 0) { $base = $command.Source; break }
            }
        }
    }
    if (!$base) { throw 'CPython 3.12 was not found. Supply -Python with its full executable path.' }
    & $base -c $versionCheck
    if ($LASTEXITCODE -ne 0) { throw "CPython 3.12 is required for the project environment: $base" }
    & $base -m venv $Venv
    if ($LASTEXITCODE -ne 0) { throw "Could not create $Venv" }
}

& $venvPython -c $versionCheck
if ($LASTEXITCODE -ne 0) { throw "Existing environment is not CPython 3.12: $Venv. Choose a new -Venv path." }
$requirements = Join-Path $root 'requirements.txt'
& $venvPython -X utf8 -m pip --version 2>$null
if ($LASTEXITCODE -ne 0) {
    & $venvPython -X utf8 -m ensurepip --upgrade
    if ($LASTEXITCODE -ne 0) { throw 'Could not initialize pip in the project environment.' }
}
if ($uv) {
    & $uv.Source pip install --python $venvPython --no-progress -r $requirements
} else {
    & $venvPython -X utf8 -m pip install --disable-pip-version-check -r $requirements
}
if ($LASTEXITCODE -ne 0) { throw 'Pinned dependency installation failed.' }

Push-Location -LiteralPath $root
try {
    # A relative editable source prevents an absolute Windows path with # from
    # being interpreted as a URL containing a fragment.
    & $venvPython -X utf8 -m pip install --no-index --disable-pip-version-check --no-build-isolation --no-deps -e .
    if ($LASTEXITCODE -ne 0) { throw 'Editable project installation failed.' }
    & $venvPython -X utf8 -m pip check
    if ($LASTEXITCODE -ne 0) { throw 'Installed dependencies failed the dependency check.' }
} finally {
    Pop-Location
}
& $venvPython -X utf8 -c 'import sys, arrayboard; print(f"CPython {sys.version.split()[0]} | Arrayboard {arrayboard.__version__} | {sys.executable}")'
