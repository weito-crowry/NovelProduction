[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

function Invoke-LauncherMock {
    param(
        [Parameter(Mandatory = $true)]
        [string]$ScriptPath,

        [Parameter(Mandatory = $true)]
        [string]$ShellPath,

        [Parameter(Mandatory = $true)]
        [string]$TestRoot,

        [switch]$VerifyOnly
    )

    $stdoutPath = Join-Path $TestRoot ([guid]::NewGuid().ToString("N") + ".stdout")
    $stderrPath = Join-Path $TestRoot ([guid]::NewGuid().ToString("N") + ".stderr")
    $arguments = @(
        "-NoProfile",
        "-File",
        $ScriptPath,
        "-CopyPath",
        "copy",
        "-SourceStage",
        "source",
        "-ConversionStage",
        "conversion",
        "-LogPath",
        "log",
        "-HeartbeatSeconds",
        "7"
    )
    if ($VerifyOnly) {
        $arguments += "-VerifyOnly"
    }
    $process = Start-Process `
        -FilePath $ShellPath `
        -ArgumentList $arguments `
        -Wait `
        -PassThru `
        -RedirectStandardOutput $stdoutPath `
        -RedirectStandardError $stderrPath

    [pscustomobject]@{
        ExitCode = $process.ExitCode
        StandardOutput = [IO.File]::ReadAllText($stdoutPath)
        StandardError = [IO.File]::ReadAllText($stderrPath)
    }
}

$testRoot = Join-Path $env:TEMP ("phase7-b3-uv-launcher-test-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $testRoot | Out-Null

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$launcher = Join-Path $repoRoot "scripts\Invoke-Phase7LegacyClassificationSemanticHistoryImport.ps1"
$multiCandidateLauncher = Join-Path $testRoot "launcher-multiple-uv.ps1"
$lookupFailureLauncher = Join-Path $testRoot "launcher-lookup-failure.ps1"
$lookupLine = '    $uvCommands = @(Get-Command -Name "uv" -CommandType Application -ErrorAction Stop)'
$multiCandidateLookup = @'
    $uvCommands = @(
        [pscustomobject]@{ Source = $env:PHASE7_B3_TEST_UV_FIRST },
        [pscustomobject]@{ Source = $env:PHASE7_B3_TEST_UV_SECOND }
    )
'@

$oldFirst = $env:PHASE7_B3_TEST_UV_FIRST
$oldSecond = $env:PHASE7_B3_TEST_UV_SECOND

try {
    $sourceText = Get-Content -LiteralPath $launcher -Raw
    if (-not $sourceText.Contains($lookupLine)) {
        throw "The uv lookup seam was not found."
    }
    [IO.File]::WriteAllText(
        $multiCandidateLauncher,
        $sourceText.Replace($lookupLine, $multiCandidateLookup),
        [Text.Encoding]::UTF8
    )
    [IO.File]::WriteAllText(
        $lookupFailureLauncher,
        $sourceText.Replace($lookupLine, '    throw "Injected uv lookup failure."'),
        [Text.Encoding]::UTF8
    )

    $firstUv = Join-Path $testRoot "uv-first.cmd"
    $secondUv = Join-Path $testRoot "uv-second.cmd"
    [IO.File]::WriteAllText($firstUv, "@echo off`necho FIRST %*`nexit /b 37", [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText($secondUv, "@echo off`necho SECOND %*`nexit /b 29", [Text.Encoding]::ASCII)

    $env:PHASE7_B3_TEST_UV_FIRST = $firstUv
    $env:PHASE7_B3_TEST_UV_SECOND = $secondUv
    $shellPath = (Get-Process -Id $PID).Path

    $firstSelected = Invoke-LauncherMock -ScriptPath $multiCandidateLauncher -ShellPath $shellPath -TestRoot $testRoot
    if ($firstSelected.ExitCode -ne 37) {
        throw "Multiple-candidate invocation returned $($firstSelected.ExitCode), expected 37."
    }
    if (-not $firstSelected.StandardOutput.StartsWith("FIRST ")) {
        throw "The first uv candidate was not selected."
    }
    if (-not $firstSelected.StandardOutput.Contains("--copy-path") -or -not $firstSelected.StandardOutput.Contains("copy")) {
        throw "The runner CLI arguments were not forwarded."
    }
    $verifyOnly = Invoke-LauncherMock -ScriptPath $multiCandidateLauncher -ShellPath $shellPath -TestRoot $testRoot -VerifyOnly
    if ($verifyOnly.ExitCode -ne 37 -or -not $verifyOnly.StandardOutput.Contains("--verify-only")) {
        throw "VerifyOnly was not forwarded with the native exit code."
    }

    $env:PHASE7_B3_TEST_UV_FIRST = Join-Path $testRoot "missing-uv.cmd"
    $launchFailure = Invoke-LauncherMock -ScriptPath $multiCandidateLauncher -ShellPath $shellPath -TestRoot $testRoot
    if ($launchFailure.ExitCode -ne 5) {
        throw "First-candidate launch failure returned $($launchFailure.ExitCode), expected 5."
    }
    if ($launchFailure.StandardOutput.Contains("SECOND ")) {
        throw "The second uv candidate was invoked after the first candidate failed."
    }

    $lookupFailure = Invoke-LauncherMock -ScriptPath $lookupFailureLauncher -ShellPath $shellPath -TestRoot $testRoot
    if ($lookupFailure.ExitCode -ne 5) {
        throw "Lookup failure returned $($lookupFailure.ExitCode), expected 5."
    }

    "PASS: first uv selected; VerifyOnly forwarded; exit 37 propagated; lookup and launch failures returned 5."
}
finally {
    $env:PHASE7_B3_TEST_UV_FIRST = $oldFirst
    $env:PHASE7_B3_TEST_UV_SECOND = $oldSecond
    $tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
    $resolvedTestRoot = [IO.Path]::GetFullPath($testRoot)
    if (
        $resolvedTestRoot.StartsWith($tempRoot, [StringComparison]::OrdinalIgnoreCase) -and
        (Split-Path -Leaf $resolvedTestRoot).StartsWith("phase7-b3-uv-launcher-test-")
    ) {
        Remove-Item -LiteralPath $resolvedTestRoot -Recurse -Force
    }
}
