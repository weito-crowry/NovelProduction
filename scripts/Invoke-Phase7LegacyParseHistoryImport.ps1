<#
.SYNOPSIS
Adds legacy parse history to an existing B1 copy.

.DESCRIPTION
Reads source and B2 conversion stages and writes only to the supplied existing
B1 copy. It does not create another B2 copy. The JSONL log is append-only, so
the same command and log path can be used again to resume an interrupted import.
Progress reports actual workspace, table, and row callbacks. Heartbeats show
that the process is alive and do not estimate completion percentages.

VerifyOnly checks completion markers only. It does not rescan legacy rows,
raw files, or the B2 ledger.

.EXAMPLE
./scripts/Invoke-Phase7LegacyParseHistoryImport.ps1 `
  -SourceStage '<completed B1 restore stage>' `
  -ConversionStage '<completed B2 conversion stage>' `
  -CopyPath '<existing B1 copy>'

.EXAMPLE
./scripts/Invoke-Phase7LegacyParseHistoryImport.ps1 `
  -SourceStage '<completed B1 restore stage>' `
  -ConversionStage '<completed B2 conversion stage>' `
  -CopyPath '<existing B1 copy>' `
  -VerifyOnly
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$SourceStage,

    [Parameter(Mandatory = $true)]
    [string]$ConversionStage,

    [Parameter(Mandatory = $true)]
    [string]$CopyPath,

    [string]$LogPath,

    [ValidateRange(1, 86400)]
    [int]$HeartbeatSeconds = 30,

    [switch]$VerifyOnly
)

$ErrorActionPreference = "Stop"
$exitCode = 5
try {
    $repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
    $uvCommands = @(Get-Command -Name "uv" -CommandType Application -ErrorAction Stop)
    if ($uvCommands.Count -eq 0) {
        throw "uv was not found."
    }
    $uvCommand = $uvCommands[0]

    if ([string]::IsNullOrWhiteSpace($LogPath)) {
        $LogPath = "$CopyPath.legacy-parse-history.jsonl"
    }

    $arguments = @(
        "run",
        "--project",
        (Join-Path $repoRoot "CORE"),
        "python",
        "-m",
        "novel_core.phase6_conversion.legacy_parse_history_cli",
        "--source-stage",
        $SourceStage,
        "--conversion-stage",
        $ConversionStage,
        "--copy-path",
        $CopyPath,
        "--log-path",
        $LogPath,
        "--heartbeat-seconds",
        [string]$HeartbeatSeconds
    )

    if ($VerifyOnly) {
        $arguments += "--verify-only"
    }

    & $uvCommand.Source @arguments
    if ($null -eq $LASTEXITCODE) {
        throw "uv did not return an exit code."
    }
    $exitCode = [int]$LASTEXITCODE
} catch {
    [Console]::Error.WriteLine("Phase7-B2 legacy parse-history launcher failed.")
    $exitCode = 5
}
exit $exitCode
