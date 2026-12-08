#Requires -Version 7.0
param(
    [string]$Python = (Join-Path $PSScriptRoot '../.venv/Scripts/python.exe'),
    [string]$Module = 'arrayboard',
    [string]$Cli,
    [switch]$RequireEda,
    [string[]]$Arguments
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8

$start = [Diagnostics.ProcessStartInfo]::new()
$start.FileName = if (Test-Path -LiteralPath $Python -PathType Leaf) {
    (Resolve-Path -LiteralPath $Python).Path
} else {
    (Get-Command $Python -CommandType Application | Select-Object -First 1).Source
}
$start.UseShellExecute = $false
$start.WorkingDirectory = (Get-Location).ProviderPath
$start.RedirectStandardOutput = $true
$start.RedirectStandardInput = $true
$start.StandardOutputEncoding = $utf8
$start.StandardInputEncoding = $utf8
$start.Environment['PYTHONUTF8'] = '1'
$start.Environment['PYTHONIOENCODING'] = 'utf-8'
$start.Environment['ARRAYBOARD_LCEDA_STDIO'] = '1'
if ($RequireEda) { $start.Environment['ARRAYBOARD_REQUIRE_EDA'] = '1' }
if ($Cli) { $start.Environment['LCEDA_CLI'] = (Get-Command $Cli -CommandType Application | Select-Object -First 1).Source }
foreach ($argument in @('-m', $Module) + $Arguments) {
    $start.ArgumentList.Add($argument)
}

$child = [Diagnostics.Process]::Start($start)
try {
    while ($null -ne ($line = $child.StandardOutput.ReadLine())) {
        if (!$line.StartsWith('ARRAYBOARD_LCEDA ')) {
            if ($line) { Write-Output $line }
            continue
        }
        $request = $line.Substring('ARRAYBOARD_LCEDA '.Length) | ConvertFrom-Json
        $stdoutPath = [IO.Path]::GetTempFileName()
        $stderrPath = [IO.Path]::GetTempFileName()
        try {
            # Keep native bytes until the process exits. PowerShell's host
            # encoding and line formatting should never touch the CLI JSON.
            $process = Start-Process -FilePath $request.cli -ArgumentList $request.command_line -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath
            try {
                $finished = $process.WaitForExit([int]$request.timeout_s * 1000)
                if (!$finished) {
                    try { $process.Kill() } catch [InvalidOperationException] {}
                    [void]$process.WaitForExit(2000)
                }
                $response = @{
                    returncode = if ($finished) { $process.ExitCode } else { 124 }
                    timed_out = !$finished
                    stdout = [IO.File]::ReadAllText($stdoutPath, $utf8)
                    stderr = [IO.File]::ReadAllText($stderrPath, $utf8)
                }
            } finally {
                $process.Dispose()
            }
        } catch {
            $response = @{ returncode = 1; stdout = ''; stderr = $_.ToString() }
        } finally {
            foreach ($temporary in @($stdoutPath, $stderrPath)) {
                try { [IO.File]::Delete($temporary) } catch [IO.IOException] {}
            }
        }
        $child.StandardInput.WriteLine(($response | ConvertTo-Json -Depth 5 -Compress))
    }
    $child.WaitForExit()
    $exitCode = $child.ExitCode
} finally {
    $child.Dispose()
}
exit $exitCode
