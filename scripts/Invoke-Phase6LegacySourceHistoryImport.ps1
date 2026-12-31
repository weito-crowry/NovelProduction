[CmdletBinding()]
param(
    [string]$SourceStage,

    [string]$ConversionStage,

    [Parameter(Mandatory = $true)]
    [string]$CopyPath,

    [string]$BindingsJson,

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

    if (-not $VerifyOnly -and [string]::IsNullOrWhiteSpace($SourceStage)) {
        throw "SourceStage is required unless VerifyOnly is selected."
    }
    if (-not $VerifyOnly -and [string]::IsNullOrWhiteSpace($ConversionStage)) {
        throw "ConversionStage is required unless VerifyOnly is selected."
    }

    $arguments = @(
        "run",
        "--project",
        (Join-Path $repoRoot "CORE"),
        "python",
        "-m",
        "novel_core.phase6_conversion.legacy_source_history_cli",
        "--copy-path",
        $CopyPath
    )

    if ($VerifyOnly) {
        $arguments += "--verify-only"
    } else {
        if ([string]::IsNullOrWhiteSpace($LogPath)) {
            $stamp = Get-Date -Format "yyyyMMdd-HHmmss-fff"
            $LogPath = "$CopyPath.legacy-history-$stamp.jsonl"
        }
        $arguments += @(
            "--source-stage",
            $SourceStage,
            "--conversion-stage",
            $ConversionStage,
            "--log-path",
            $LogPath,
            "--heartbeat-seconds",
            [string]$HeartbeatSeconds
        )

        if (-not [string]::IsNullOrWhiteSpace($BindingsJson)) {
            $arguments += @("--bindings-json", $BindingsJson)
        }
    }

    & $uvCommand.Source @arguments
    if ($null -ne $LASTEXITCODE) {
        $exitCode = [int]$LASTEXITCODE
    }
} catch {
    [Console]::Error.WriteLine("Phase6 legacy history launcher failed.")
    $exitCode = 5
}
exit $exitCode
