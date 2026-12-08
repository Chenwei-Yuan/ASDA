# Start the official CLI from PowerShell and relay its native output to Python.
# Run under PowerShell 7 so the CLI's UTF-8 output and Unicode paths round-trip.
param(
    [string]$Python = 'python',
    [string]$Module = 'arrayboard',
    [string]$Cli,
    [string[]]$Arguments
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$utf8 = [Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = $utf8
$OutputEncoding = $utf8

$start = [Diagnostics.ProcessStartInfo]::new()
$start.FileName = (Get-Command $Python -CommandType Application).Source
$start.UseShellExecute = $false
$start.WorkingDirectory = (Get-Location).ProviderPath
$start.RedirectStandardOutput = $true
$start.RedirectStandardInput = $true
$start.StandardOutputEncoding = $utf8
$start.StandardInputEncoding = $utf8
$start.Environment['PYTHONUTF8'] = '1'
$start.Environment['PYTHONIOENCODING'] = 'utf-8'
$start.Environment['ARRAYBOARD_LCEDA_STDIO'] = '1'
if ($Cli) { $start.Environment['LCEDA_CLI'] = $Cli }
foreach ($argument in @('-m', $Module) + $Arguments) {
    $start.ArgumentList.Add($argument)
}
$child = [Diagnostics.Process]::Start($start)
try {
    while ($null -ne ($line = $child.StandardOutput.ReadLine())) {
        if (!$line.StartsWith('ARRAYBOARD_LCEDA ')) {
            Write-Output $line
            continue
        }
        $request = $line.Substring('ARRAYBOARD_LCEDA '.Length) | ConvertFrom-Json
        $cliArgs = @($request.args)
        $stderrPath = [IO.Path]::GetTempFileName()
        try {
            $exe = $request.cli
            $stdout = & $exe @cliArgs 2> $stderrPath | Out-String
            $response = @{
                returncode = $LASTEXITCODE
                stdout = $stdout
                stderr = [IO.File]::ReadAllText($stderrPath, $utf8)
            }
        } catch {
            $response = @{ returncode = 1; stdout = ''; stderr = $_.ToString() }
        } finally {
            Remove-Item -LiteralPath $stderrPath
        }
        $child.StandardInput.WriteLine(($response | ConvertTo-Json -Depth 5 -Compress))
    }
    $child.WaitForExit()
    $exitCode = $child.ExitCode
} finally {
    $child.Dispose()
}
exit $exitCode
