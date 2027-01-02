<#
.SYNOPSIS
Adds legacy classification and semantic history to an existing B1 copy.

.DESCRIPTION
Reads the B1 source and B2 conversion stages and writes only the B3 history
stores in the supplied existing B1 copy. It does not create another copy.
The JSONL log is append-only, so the same command and log path can be used
again to resume an interrupted import. Progress reports actual workspace,
table, and row callbacks. Heartbeats report liveness without estimating
completion percentages.

VerifyOnly checks the B3 completion marker and workspace database metadata
only. It does not rescan legacy rows or B2 ledger rows.

.EXAMPLE
./scripts/Invoke-Phase7LegacyClassificationSemanticHistoryImport.ps1 `
  -SourceStage 'D:\NP-Phase6C2-Restore-20261231' `
  -ConversionStage 'D:\NP-Phase6C2-Conversion-20261231' `
  -CopyPath 'D:\NP-Phase7B1-LegacyHistoryCopy-20270101'

.EXAMPLE
./scripts/Invoke-Phase7LegacyClassificationSemanticHistoryImport.ps1 `
  -SourceStage 'D:\NP-Phase6C2-Restore-20261231' `
  -ConversionStage 'D:\NP-Phase6C2-Conversion-20261231' `
  -CopyPath 'D:\NP-Phase7B1-LegacyHistoryCopy-20270101' `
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
        $LogPath = "$CopyPath.legacy-classification-semantic-history.jsonl"
    }

    $arguments = @(
        "run",
        "--project",
        (Join-Path $repoRoot "CORE"),
        "python",
        "-m",
        "novel_core.phase6_conversion.legacy_classification_semantic_history_cli",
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
    [Console]::Error.WriteLine("Phase7-B3 legacy classification/semantic launcher failed.")
    $exitCode = 5
}
exit $exitCode
