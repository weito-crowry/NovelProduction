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
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$uvCommand = Get-Command -Name "uv" -CommandType Application -ErrorAction Stop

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
$exitCode = $LASTEXITCODE
if ($null -eq $exitCode) {
    $exitCode = 5
}
exit $exitCode
