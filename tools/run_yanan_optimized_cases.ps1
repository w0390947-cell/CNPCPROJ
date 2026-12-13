#Requires -Version 5.1
[CmdletBinding()]
param(
    [switch]$Check,
    [string]$OutputDirectory,
    [double]$JobHours
)

$ErrorActionPreference = 'Stop'
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path $projectRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw "Project Python was not found at $python. Set up the Windows .venv as described in README.md."
}

if ($OutputDirectory) {
    $outputPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDirectory)
} else {
    $outputPath = Join-Path $projectRoot 'results\yanan-single-optimized\formal-windows-01'
}

$batchArguments = @('-B', '-X', 'utf8', '-m', 'tools.run_yanan_optimized_cases', '--output', $outputPath)
if ($Check) {
    $batchArguments += '--check'
}
if ($PSBoundParameters.ContainsKey('JobHours')) {
    $batchArguments += @('--job-hours', $JobHours.ToString('R', [Globalization.CultureInfo]::InvariantCulture))
}

Push-Location -LiteralPath $projectRoot
try {
    & $python @batchArguments
    $batchExitCode = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $batchExitCode
