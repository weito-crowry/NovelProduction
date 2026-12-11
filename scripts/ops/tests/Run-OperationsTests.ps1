$ErrorActionPreference = "Stop"
$modulePath = Join-Path $PSScriptRoot "..\NovelProduction.Operations.psm1"
Import-Module -Name $modulePath -Force

$script:passed = 0
$script:failed = 0

function Assert-Equal($Actual, $Expected, [string]$Message) {
    if (($Actual | Out-String).Trim() -cne (($Expected | Out-String).Trim())) {
        throw "$Message (expected '$Expected', got '$Actual')"
    }
}

function Assert-True([bool]$Value, [string]$Message) {
    if (-not $Value) { throw $Message }
}

function Assert-Contains([string]$Text, [string]$Needle, [string]$Message) {
    if (-not $Text.Contains($Needle)) { throw "$Message (missing '$Needle')" }
}

function Assert-NotContains([string]$Text, [string]$Needle, [string]$Message) {
    if ($Text.Contains($Needle)) { throw "$Message (found '$Needle')" }
}

function Get-StatusCheck($Report, [string]$Name) {
    return @($Report.Checks | Where-Object { $_.Name -eq $Name } | Select-Object -First 1)[0]
}

function New-Observation {
    param(
        [string]$ApiProcess = "stopped",
        [string]$ApiHealthOutcome = "skip",
        [int]$ApiHttpStatus = 0,
        [string]$ApiResponseStatus = "",
        [string]$ApiPortOwner = "free",
        [string]$TunnelProcess = "stopped",
        [string]$TunnelPortOwner = "free",
        [Nullable[bool]]$ProfileImported = $false,
        [string]$ProfileOutcome = "skip",
        [bool]$ProfileExecutionValid = $false,
        [bool]$CredentialAvailable = $false,
        [string]$CredentialMode = "missing",
        [string]$TunnelHealthOutcome = "skip",
        [int]$TunnelHealthStatus = 0,
        [string]$TunnelReadyOutcome = "skip",
        [int]$TunnelReadyStatus = 0,
        [string]$McpOutcome = "skip",
        [object]$McpErrorCode = $null,
        [string]$McpPhase = "",
        [string]$McpExceptionType = ""
    )
    return [pscustomobject]@{
        ApiProcess = $ApiProcess
        ApiHealth = [pscustomobject]@{
            Outcome = $ApiHealthOutcome
            HttpStatusCode = $ApiHttpStatus
            ResponseStatus = $ApiResponseStatus
            ExceptionType = ""
        }
        ApiPortOwner = $ApiPortOwner
        TunnelProcess = $TunnelProcess
        TunnelPortOwner = $TunnelPortOwner
        ProfileImported = $ProfileImported
        ProfileInspection = [pscustomobject]@{
            Outcome = $ProfileOutcome
            ExecutionValid = $ProfileExecutionValid
            CredentialAvailable = $CredentialAvailable
            CredentialMode = $CredentialMode
            FailurePhase = ""
            FailureCode = ""
            CredentialValue = "SECRET_CREDENTIAL_VALUE"
        }
        TunnelHealthz = [pscustomobject]@{ Outcome = $TunnelHealthOutcome; HttpStatusCode = $TunnelHealthStatus }
        TunnelReadyz = [pscustomobject]@{ Outcome = $TunnelReadyOutcome; HttpStatusCode = $TunnelReadyStatus }
        McpProbe = [pscustomobject]@{
            Outcome = $McpOutcome
            Phase = $McpPhase
            ErrorCode = $McpErrorCode
            ExceptionType = $McpExceptionType
            RawBody = "SECRET_PROJECT_BODY"
        }
        LogPath = "C:\NovelProduction\logs"
    }
}

function New-ApiOnlyObservation {
    return New-Observation -ApiProcess "managed" -ApiHealthOutcome "ok" -ApiHttpStatus 200 `
        -ApiResponseStatus "ok" -ApiPortOwner "managed" -McpOutcome "ok"
}

function New-LocalHealthyObservation {
    return New-Observation -ApiProcess "managed" -ApiHealthOutcome "ok" -ApiHttpStatus 200 `
        -ApiResponseStatus "ok" -ApiPortOwner "managed" -TunnelProcess "managed" `
        -TunnelPortOwner "managed" -ProfileImported $true -ProfileOutcome "ok" `
        -ProfileExecutionValid $true -CredentialAvailable $true -CredentialMode "env_ref" `
        -TunnelHealthOutcome "ok" -TunnelHealthStatus 200 -TunnelReadyOutcome "ok" `
        -TunnelReadyStatus 200 -McpOutcome "ok"
}

function Invoke-Case([string]$Name, [scriptblock]$Body) {
    try {
        & $Body
        $script:passed++
        Write-Host "[PASS] $Name" -ForegroundColor Green
    } catch {
        $script:failed++
        Write-Host "[FAIL] $Name :: $($_.Exception.Message)" -ForegroundColor Red
    }
}

Invoke-Case "Test-RestartStopsAndStartsInRequiredOrder" {
    $events = New-Object 'System.Collections.Generic.List[string]'
    Invoke-NovelProductionRestart `
        -Preflight { $events.Add("preflight") } `
        -StopTunnel { $events.Add("stop-tunnel"); return $true } `
        -StopApi { $events.Add("stop-api"); return $true } `
        -StartApi { $events.Add("start-api"); return $null } `
        -StartTunnel { $events.Add("start-tunnel"); return $null } `
        -TestTunnelActive { return $false } | Out-Null
    Assert-Equal ($events -join ",") "preflight,stop-tunnel,stop-api,start-api,start-tunnel" "Restart callback order is incorrect"
}

Invoke-Case "Test-RestartProfilePreflightFailurePreventsStop" {
    $events = New-Object 'System.Collections.Generic.List[string]'
    $message = ""
    try {
        Invoke-NovelProductionRestart `
            -Preflight { $events.Add("profile-preflight"); throw "profile_execution_invalid" } `
            -StopTunnel { $events.Add("stop-tunnel") } `
            -StopApi { $events.Add("stop-api") } `
            -StartApi { $events.Add("start-api") } `
            -StartTunnel { $events.Add("start-tunnel") } `
            -TestTunnelActive { return $false }
    } catch { $message = $_.Exception.Message }
    Assert-Equal ($events -join ",") "profile-preflight" "A profile preflight failure must happen before any stop"
    Assert-Contains $message "Restart preflight failed" "Restart preflight failure was not identified"
    Assert-Contains $message "no process or state changes" "Restart preflight must state that no mutation occurred"
}

Invoke-Case "Test-RestartPreflightSuppressesSecretExceptionText" {
    $message = ""
    try {
        Invoke-NovelProductionRestart `
            -Preflight { throw "SECRET_CREDENTIAL_VALUE" } `
            -StopTunnel { } -StopApi { } -StartApi { } -StartTunnel { } `
            -TestTunnelActive { return $false }
    } catch { $message = $_.Exception.Message }
    Assert-NotContains $message "SECRET_CREDENTIAL_VALUE" "Restart preflight exposed exception text"
    Assert-Contains $message "Restart preflight failed" "Sanitized preflight failure was not reported"
}

Invoke-Case "Test-StartUsesApiThenTunnel" {
    $events = New-Object 'System.Collections.Generic.List[string]'
    Invoke-NovelProductionStart `
        -StartApi { $events.Add("start-api") } `
        -StartTunnel { $events.Add("start-tunnel") } | Out-Null
    Assert-Equal ($events -join ",") "start-api,start-tunnel" "Start callback order is incorrect"
}

Invoke-Case "Test-StartApiOnlyDoesNotStartTunnel" {
    $events = New-Object 'System.Collections.Generic.List[string]'
    $result = Invoke-NovelProductionStart `
        -StartApi { $events.Add("start-api") } `
        -StartTunnel { $events.Add("start-tunnel") } -ApiOnly
    Assert-Equal ($events -join ",") "start-api" "ApiOnly Start launched Tunnel"
    Assert-Equal $result.TunnelStarted $false "ApiOnly Start should report Tunnel not started"
}

Invoke-Case "Test-RestartStopsAfterTunnelStopFailure" {
    $events = New-Object 'System.Collections.Generic.List[string]'
    $message = ""
    try {
        Invoke-NovelProductionRestart `
            -Preflight { } `
            -StopTunnel { $events.Add("stop-tunnel"); throw "fixture stop failure" } `
            -StopApi { $events.Add("stop-api") } `
            -StartApi { $events.Add("start-api") } `
            -StartTunnel { $events.Add("start-tunnel") } `
            -TestTunnelActive { return $false }
    } catch { $message = $_.Exception.Message }
    Assert-Equal ($events -join ",") "stop-tunnel" "Later lifecycle stages ran after Tunnel stop failed"
    Assert-Contains $message "Tunnel stop failed" "Tunnel stop failure stage was not reported"
}

Invoke-Case "Test-RestartStopsAfterApiStopFailure" {
    $events = New-Object 'System.Collections.Generic.List[string]'
    $message = ""
    try {
        Invoke-NovelProductionRestart `
            -Preflight { } `
            -StopTunnel { $events.Add("stop-tunnel"); return $true } `
            -StopApi { $events.Add("stop-api"); throw "fixture API stop failure" } `
            -StartApi { $events.Add("start-api") } `
            -StartTunnel { $events.Add("start-tunnel") } `
            -TestTunnelActive { return $false }
    } catch { $message = $_.Exception.Message }
    Assert-Equal ($events -join ",") "stop-tunnel,stop-api" "Start ran after API stop failed"
    Assert-Contains $message "API stop failed" "API stop failure stage was not reported"
}

Invoke-Case "Test-RestartStopsAfterApiStartFailure" {
    $events = New-Object 'System.Collections.Generic.List[string]'
    $message = ""
    try {
        Invoke-NovelProductionRestart `
            -Preflight { } `
            -StopTunnel { $events.Add("stop-tunnel"); return $true } `
            -StopApi { $events.Add("stop-api"); return $true } `
            -StartApi { $events.Add("start-api"); throw "fixture API start failure" } `
            -StartTunnel { $events.Add("start-tunnel") } `
            -TestTunnelActive { return $false }
    } catch { $message = $_.Exception.Message }
    Assert-Equal ($events -join ",") "stop-tunnel,stop-api,start-api" "Tunnel started after API start failed"
    Assert-Contains $message "API start failed" "API start failure stage was not reported"
}

Invoke-Case "Test-RestartReportsTunnelStartFailureAndLeavesApiRunning" {
    $events = New-Object 'System.Collections.Generic.List[string]'
    $message = ""
    try {
        Invoke-NovelProductionRestart `
            -Preflight { } `
            -StopTunnel { $events.Add("stop-tunnel"); return $true } `
            -StopApi { $events.Add("stop-api"); return $true } `
            -StartApi { $events.Add("start-api"); return $null } `
            -StartTunnel { $events.Add("start-tunnel"); throw "fixture" } `
            -TestTunnelActive { return $false }
    } catch { $message = $_.Exception.Message }
    Assert-Equal ($events -join ",") "stop-tunnel,stop-api,start-api,start-tunnel" `
        "Tunnel failure should leave API started and end the sequence"
    Assert-Contains $message "Tunnel start failed" "Tunnel start failure stage was not reported"
}

Invoke-Case "Test-RestartApiOnlyRefusesActiveTunnelWithoutMutations" {
    $events = New-Object 'System.Collections.Generic.List[string]'
    $message = ""
    try {
        Invoke-NovelProductionRestart `
            -Preflight { } `
            -StopTunnel { $events.Add("stop-tunnel") } `
            -StopApi { $events.Add("stop-api") } `
            -StartApi { $events.Add("start-api") } `
            -StartTunnel { $events.Add("start-tunnel") } `
            -TestTunnelActive { return $true } -ApiOnly
    } catch { $message = $_.Exception.Message }
    Assert-Equal ($events.Count) 0 "ApiOnly Restart mutated an active Tunnel"
    Assert-Contains $message "No processes were changed" "ApiOnly refusal is not explicit"
}

Invoke-Case "Test-RestartApiOnlyKeepsStoppedTunnelStopped" {
    $events = New-Object 'System.Collections.Generic.List[string]'
    $result = Invoke-NovelProductionRestart `
        -Preflight { $events.Add("preflight") } `
        -StopTunnel { $events.Add("stop-tunnel"); return $false } `
        -StopApi { $events.Add("stop-api"); return $true } `
        -StartApi { $events.Add("start-api") } `
        -StartTunnel { $events.Add("start-tunnel") } `
        -TestTunnelActive { $events.Add("tunnel-check"); return $false } -ApiOnly
    Assert-Equal ($events -join ",") "tunnel-check,preflight,stop-tunnel,stop-api,start-api" `
        "ApiOnly Restart must check Tunnel before preflight and must not start Tunnel"
    Assert-Equal $result.ApiOnly $true "ApiOnly Restart result flag is incorrect"
    Assert-Equal $result.TunnelStarted $false "ApiOnly Restart must leave Tunnel stopped"
}

Invoke-Case "Test-RestartApiOnlyListenerQueryErrorFailsBeforeMutation" {
    $events = New-Object 'System.Collections.Generic.List[string]'
    $message = ""
    try {
        Invoke-NovelProductionRestart `
            -Preflight { $events.Add("preflight") } `
            -StopTunnel { $events.Add("stop-tunnel") } `
            -StopApi { $events.Add("stop-api") } `
            -StartApi { $events.Add("start-api") } `
            -StartTunnel { $events.Add("start-tunnel") } `
            -TestTunnelActive { throw "tunnel_listener_query_unavailable" } -ApiOnly
    } catch { $message = $_.Exception.Message }
    Assert-Equal $events.Count 0 "A Tunnel listener query error must not be treated as a free port"
    Assert-Contains $message "tunnel_listener_query_unavailable" "Listener query failure was not surfaced"
}

Invoke-Case "Test-ListenerSnapshotTreatsNoMatchAsFree" {
    $errorRecord = New-Object System.Management.Automation.ErrorRecord(
        ([InvalidOperationException]::new("no listener matches the requested port")),
        "CmdletizationQuery_NotFound,Get-NetTCPConnection",
        [System.Management.Automation.ErrorCategory]::ObjectNotFound,
        $null
    )
    $snapshot = Resolve-NovelProductionListenerSnapshot -Port 18768 -Query { throw $errorRecord }
    Assert-Equal $snapshot.Outcome "ok" "The exact TCP query no-match result should be a successful empty observation"
    Assert-Equal $snapshot.PortState "free" "An empty listener query should report a free port"
    Assert-Equal $snapshot.Listeners.Count 0 "An empty listener query should return no listeners"
}

Invoke-Case "Test-ListenerSnapshotKeepsRealQueryErrorsUnavailable" {
    $snapshot = Resolve-NovelProductionListenerSnapshot -Port 18768 -Query {
        throw [System.IO.IOException]::new("fixture query failure")
    }
    Assert-Equal $snapshot.Outcome "unavailable" "A real listener query error must stay distinct from an empty result"
    Assert-Equal $snapshot.PortState "unknown" "A failed listener query must not claim the port is free"
    Assert-Equal $snapshot.FailureType "IOException" "The listener failure summary should retain only the exception type"
}

Invoke-Case "Test-ListenerSnapshotFiltersPortFromSuccessfulQuery" {
    $connections = @(
        [pscustomobject]@{ LocalPort = 18768; OwningProcess = 100 },
        [pscustomobject]@{ LocalPort = 80; OwningProcess = 200 }
    )
    $snapshot = Resolve-NovelProductionListenerSnapshot -Port 18768 -Query { $connections }
    Assert-Equal $snapshot.Outcome "ok" "A successful listener inventory should be usable"
    Assert-Equal $snapshot.PortState "occupied" "A matching listener should report an occupied port"
    Assert-Equal $snapshot.Listeners.Count 1 "Only listeners for the requested port should be returned"
}

Invoke-Case "Test-BoundedProcessReturnsOutput" {
    $cmd = Join-Path $env:SystemRoot "System32\cmd.exe"
    $result = Invoke-NovelProductionBoundedProcess -FilePath $cmd `
        -Arguments @("/d", "/c", "echo", "bounded-output") -TimeoutSeconds 3
    Assert-Equal $result.Outcome "ok" "Bounded command did not complete"
    Assert-Contains $result.StandardOutput "bounded-output" "Bounded command output was lost"
}

Invoke-Case "Test-BoundedProcessPreservesQuotedProfilePathArgument" {
    $repo = (Resolve-Path (Join-Path $PSScriptRoot "..\..\..")).Path
    $python = Join-Path $repo "MCP\.venv\Scripts\python.exe"
    $argument = 'C:\fixture root\profile "quoted" and spaced.yaml'
    $code = 'import sys; raise SystemExit(0 if sys.argv[1] == sys.argv[2] else 91)'
    $result = Invoke-NovelProductionBoundedProcess -FilePath $python `
        -Arguments @("-c", $code, $argument, $argument) -TimeoutSeconds 3
    Assert-Equal $result.Outcome "ok" "The bounded process did not preserve a quoted profile path"
    Assert-Equal $result.ExitCode 0 "The profile path argument changed during Windows command-line quoting"
}

Invoke-Case "Test-BoundedProcessTimesOutAndKillsTree" {
    $powerShell = (Get-Command powershell.exe -ErrorAction Stop).Source
    $clock = [System.Diagnostics.Stopwatch]::StartNew()
    $result = Invoke-NovelProductionBoundedProcess -FilePath $powerShell `
        -Arguments @("-NoProfile", "-Command", "Start-Sleep -Seconds 20") `
        -TimeoutSeconds 1
    $clock.Stop()
    Assert-Equal $result.Outcome "timeout" "Long command did not time out"
    Assert-True ($clock.Elapsed.TotalSeconds -lt 8) "Timed process exceeded cleanup bound"
    Assert-True ($null -eq (Get-Process -Id $result.ProcessId -ErrorAction SilentlyContinue)) `
        "Timed process remained alive after cleanup"
}

Invoke-Case "Test-BoundedProcessSummarizesStderrWithoutLeakingContent" {
    $powerShell = (Get-Command powershell.exe -ErrorAction Stop).Source
    $result = Invoke-NovelProductionBoundedProcess -FilePath $powerShell `
        -Arguments @("-NoProfile", "-Command", "[Console]::Error.WriteLine('RuntimeError: SECRET_FIXTURE_TEXT'); exit 7") `
        -TimeoutSeconds 3
    Assert-Equal $result.Outcome "failed" "Nonzero child exit was not reported"
    Assert-Equal $result.StandardErrorType "RuntimeError" "Safe child error type was not extracted"
    Assert-NotContains $result.StandardErrorType "SECRET_FIXTURE_TEXT" "Child stderr content leaked"
}

Invoke-Case "Test-StatusStoppedIsNormal" {
    $report = Resolve-NovelProductionStatus -Observation (New-Observation)
    Assert-Equal $report.OverallState "STOPPED" "Stopped service summary is wrong"
    Assert-Equal $report.ExitCode 0 "Normal stopped state should use exit code 0"
}

Invoke-Case "Test-StatusApiOnlyIsNormal" {
    $report = Resolve-NovelProductionStatus -Observation (New-ApiOnlyObservation)
    Assert-Equal $report.OverallState "API_ONLY" "API-only summary is wrong"
    Assert-Equal $report.ExitCode 0 "Healthy API-only state should use exit code 0"
}

Invoke-Case "Test-StatusLocalHealthyDoesNotClaimExternal" {
    $report = Resolve-NovelProductionStatus -Observation (New-LocalHealthyObservation)
    Assert-Equal $report.OverallState "LOCAL_HEALTHY" "Local healthy summary is wrong"
    Assert-Equal $report.ExternalConnectivity "NOT_CHECKED" "External connectivity was overclaimed"
}

Invoke-Case "Test-StatusTreatsExpectedApiListenerAsPass" {
    $report = Resolve-NovelProductionStatus -Observation (New-ApiOnlyObservation)
    $check = Get-StatusCheck $report "API_PORT"
    Assert-Equal $check.Status "PASS" "Expected API listener should pass"
    Assert-Contains $check.Detail "managed API" "API port ownership explanation is missing"
}

Invoke-Case "Test-ListenerOwnerAcceptsManagedDescendant" {
    $state = Resolve-NovelProductionListenerOwner -ListenerOwnerIds @(300) -ManagedRootId 100 `
        -ProcessParents @{ 300 = 200; 200 = 100 }
    Assert-Equal $state "managed" "Managed descendant listener should be accepted"
}

Invoke-Case "Test-ListenerOwnerRejectsUntrackedProcess" {
    $state = Resolve-NovelProductionListenerOwner -ListenerOwnerIds @(300) -ManagedRootId 100 `
        -ProcessParents @{ 300 = 200; 200 = 999 }
    Assert-Equal $state "other" "Untracked process listener should remain unrelated"
}

Invoke-Case "Test-ListenerOwnerRejectsMixedListeners" {
    $state = Resolve-NovelProductionListenerOwner -ListenerOwnerIds @(300, 400) -ManagedRootId 100 `
        -ProcessParents @{ 300 = 100; 400 = 999 }
    Assert-Equal $state "other" "Mixed managed and untracked listeners should be rejected"
}

Invoke-Case "Test-StatusRejectsUnknownPortOwner" {
    $observation = New-ApiOnlyObservation
    $observation.ApiPortOwner = "other"
    $report = Resolve-NovelProductionStatus -Observation $observation
    Assert-Equal $report.OverallState "DEGRADED" "Unknown API port owner should degrade status"
    Assert-Equal (Get-StatusCheck $report "API_PORT").Status "FAIL" "Unknown API listener was not flagged"
}

Invoke-Case "Test-StatusRejectsOccupiedPortWhenApiIsStopped" {
    $observation = New-Observation -ApiProcess "stopped" -ApiHealthOutcome "failed" `
        -ApiPortOwner "other"
    $report = Resolve-NovelProductionStatus -Observation $observation
    Assert-Equal $report.OverallState "DEGRADED" "An occupied API port without the managed API should degrade status"
    Assert-Equal (Get-StatusCheck $report "API_PROCESS").Status "SKIP" "Stopped API process state should be shown"
    Assert-Equal (Get-StatusCheck $report "API_PORT").Status "FAIL" "Occupied unmanaged API port should fail"
    Assert-Equal (Get-StatusCheck $report "API_HEALTH").Status "FAIL" "API health failure with occupied port should fail"
}

Invoke-Case "Test-StatusReportsProcessProfileAndHealthFailures" {
    $processObservation = New-LocalHealthyObservation
    $processObservation.ApiProcess = "mismatch"
    $processObservation.ApiPortOwner = "other"
    $processObservation.TunnelProcess = "mismatch"
    $processObservation.TunnelPortOwner = "other"
    $processObservation.ApiHealth.Outcome = "failed"
    $processObservation.ApiHealth.HttpStatusCode = 503
    $processReport = Resolve-NovelProductionStatus -Observation $processObservation
    Assert-Equal $processReport.OverallState "DEGRADED" "Process identity failure should degrade status"
    foreach($name in @("API_PROCESS", "API_HEALTH", "TUNNEL_PROCESS")) {
        Assert-Equal (Get-StatusCheck $processReport $name).Status "FAIL" "$name failure was not shown"
    }

    $profileObservation = New-LocalHealthyObservation
    $profileObservation.ProfileInspection.Outcome = "invalid"
    $profileObservation.ProfileInspection.ExecutionValid = $false
    $profileObservation.ProfileInspection.CredentialAvailable = $false
    $profileObservation.TunnelHealthz.Outcome = "failed"
    $profileObservation.TunnelHealthz.HttpStatusCode = 503
    $profileObservation.TunnelReadyz.Outcome = "failed"
    $profileObservation.TunnelReadyz.HttpStatusCode = 503
    $profileReport = Resolve-NovelProductionStatus -Observation $profileObservation
    Assert-Equal $profileReport.OverallState "DEGRADED" "Profile/health failure should degrade status"
    foreach($name in @("TUNNEL_PROFILE_EXECUTION", "TUNNEL_CREDENTIAL_REF", "TUNNEL_HEALTHZ", "TUNNEL_READYZ")) {
        Assert-Equal (Get-StatusCheck $profileReport $name).Status "FAIL" "$name failure was not shown"
    }
}

Invoke-Case "Test-StatusReadyzWithMcpErrorIsDegraded" {
    $observation = New-LocalHealthyObservation
    $observation.McpProbe.Outcome = "tool_error"
    $observation.McpProbe.Phase = "project_list"
    $observation.McpProbe.ErrorCode = "BACKEND_UNAVAILABLE"
    $report = Resolve-NovelProductionStatus -Observation $observation
    Assert-Equal (Get-StatusCheck $report "TUNNEL_READYZ").Status "PASS" "readyz fixture should pass"
    Assert-Equal (Get-StatusCheck $report "LOCAL_MCP_STDIO").Status "FAIL" "MCP tool error was not shown"
    Assert-Equal $report.OverallState "DEGRADED" "MCP tool error should degrade status"
}

Invoke-Case "Test-StatusReadyzWithMcpTimeoutIsDegraded" {
    $observation = New-LocalHealthyObservation
    $observation.McpProbe.Outcome = "timeout"
    $observation.McpProbe.Phase = "project_list"
    $report = Resolve-NovelProductionStatus -Observation $observation
    Assert-Equal (Get-StatusCheck $report "TUNNEL_READYZ").Status "PASS" "readyz fixture should pass"
    Assert-Equal (Get-StatusCheck $report "LOCAL_MCP_STDIO").Status "FAIL" "MCP timeout was not shown"
    Assert-Equal $report.OverallState "DEGRADED" "MCP timeout should degrade status"
}

Invoke-Case "Test-StatusDiagnosticUnavailableIsDistinct" {
    $observation = New-LocalHealthyObservation
    $observation.McpProbe.Outcome = "unavailable"
    $observation.McpProbe.ExceptionType = "FileNotFoundError"
    $report = Resolve-NovelProductionStatus -Observation $observation
    Assert-Equal $report.OverallState "DIAGNOSTIC_UNAVAILABLE" "Unavailable probe must be distinct"
    Assert-Equal $report.ExitCode 2 "Diagnostic-unavailable exit code should be 2"
}

Invoke-Case "Test-StatusReportsSanitizedProfileFailureLayer" {
    $observation = New-LocalHealthyObservation
    $observation.ProfileInspection.Outcome = "unavailable"
    $observation.ProfileInspection.FailurePhase = "profile_inspection"
    $observation.ProfileInspection.FailureCode = "profile_inspection_timeout"
    $report = Resolve-NovelProductionStatus -Observation $observation
    $check = Get-StatusCheck $report "TUNNEL_PROFILE_EXECUTION"
    Assert-Contains $check.Detail "phase=profile_inspection" "Profile diagnostic phase is missing"
    Assert-Contains $check.Detail "cause=profile_inspection_timeout" "Sanitized profile cause is missing"
    Assert-NotContains $check.Detail "SECRET" "Profile diagnostic leaked a secret"
}

Invoke-Case "Test-StatusSuppressesSecretValues" {
    $observation = New-LocalHealthyObservation
    $observation.McpProbe.RawBody = "SECRET_RAW_BODY"
    $report = Resolve-NovelProductionStatus -Observation $observation
    $json = Format-NovelProductionStatus -Report $report -Format MachineReadable
    Assert-NotContains $json "SECRET_CREDENTIAL_VALUE" "Credential value leaked"
    Assert-NotContains $json "SECRET_PROJECT_BODY" "Project payload leaked"
    Assert-NotContains $json "SECRET_RAW_BODY" "Raw MCP body leaked"
}

Invoke-Case "Test-StatusFormatsLegacyAndHumanText" {
    $report = Resolve-NovelProductionStatus -Observation (New-LocalHealthyObservation)
    $human = (Format-NovelProductionStatus -Report $report -Format Human) -join "`n"
    $legacy = (Format-NovelProductionStatus -Report $report -Format Legacy) -join "`n"
    Assert-Contains $human "[PASS] API_PORT" "Human output lacks text status labels"
    Assert-Contains $human "STATE=LOCAL_HEALTHY" "Human summary state is missing"
    Assert-Contains $human "NOT_CHECKED" "Human external boundary is missing"
    Assert-Contains $legacy "API_PROCESS=True API_HEALTH=True API_PORT_FREE=False" "Legacy output contract changed"
    Assert-Contains $legacy "TUNNEL_PROFILE_IMPORTED=True TUNNEL_PROCESS=True TUNNEL_HEALTHZ=True TUNNEL_READYZ=True" "Legacy Tunnel keys changed"
}

Invoke-Case "Test-ManagerValidateSetContainsRestart" {
    $managerPath = Join-Path $PSScriptRoot "..\Manage-NovelProduction.ps1"
    $tokens = $null
    $parseErrors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile(
        $managerPath,
        [ref]$tokens,
        [ref]$parseErrors
    )
    Assert-Equal @($parseErrors).Count 0 "Manager has a PowerShell parse error"
    $modeParameter = @($ast.ParamBlock.Parameters | Where-Object {
        $_.Name.VariablePath.UserPath -eq "Mode"
    } | Select-Object -First 1)[0]
    $validateSet = @($modeParameter.Attributes | Where-Object {
        $_.TypeName.FullName -match "^ValidateSet(Attribute)?$"
    } | Select-Object -First 1)[0]
    $values = @($validateSet.PositionalArguments | ForEach-Object { $_.Value })
    Assert-True ($values -contains "Restart") "Manager ValidateSet does not include Restart"
}

Invoke-Case "Test-ManagerImportsTrackedOperationsModule" {
    $managerPath = Join-Path $PSScriptRoot "..\Manage-NovelProduction.ps1"
    $tokens = $null
    $parseErrors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile(
        $managerPath,
        [ref]$tokens,
        [ref]$parseErrors
    )
    $imports = @($ast.FindAll({
        param($node)
        $node -is [System.Management.Automation.Language.CommandAst] -and
            $node.GetCommandName() -eq "Import-Module" -and
            $node.Extent.Text -match '\$operationsModule'
    }, $true))
    $modulePath = @($ast.FindAll({
        param($node)
        $node -is [System.Management.Automation.Language.StringConstantExpressionAst] -and
            $node.Value -eq "NovelProduction.Operations.psm1"
    }, $true))
    Assert-True ($imports.Count -gt 0 -and $modulePath.Count -gt 0) `
        "Manager does not import the tracked operations module"
}

Invoke-Case "Test-ManagerProfileInventorySelectsScalarRecordOnWindowsPowerShell" {
    $managerPath = Join-Path $PSScriptRoot "..\Manage-NovelProduction.ps1"
    $tokens = $null
    $parseErrors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($managerPath, [ref]$tokens, [ref]$parseErrors)
    $definition = @($ast.FindAll({
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
            $node.Name -eq "Get-ProfileRecord"
    }, $true) | Select-Object -First 1)[0]
    Assert-True ($null -ne $definition) "Get-ProfileRecord function is missing"
    $profileJson = @(
        [pscustomobject]@{ name = "other-profile"; path = "C:\fixture\other.yaml" },
        [pscustomobject]@{ name = "novel-production"; path = "C:\fixture root\novel production.yaml" }
    ) | ConvertTo-Json -Compress
    $runner = {
        param($FunctionDefinition, $InventoryJson)
        $script:tunnelExe = "fixture-client.exe"
        $script:repoRoot = "C:\fixture-repo"
        $script:profileName = "novel-production"
        function Invoke-NovelProductionBoundedProcess {
            param($FilePath, $Arguments, $TimeoutSeconds, $WorkingDirectory)
            return [pscustomobject]@{ Outcome = "ok"; StandardOutput = $InventoryJson }
        }
        . $FunctionDefinition
        $record = Get-ProfileRecord
        return [pscustomobject]@{
            Type = $record.GetType().FullName
            Name = $record.name
            Path = $record.path
        }
    }
    $record = & $runner ([scriptblock]::Create($definition.Extent.Text)) $profileJson
    Assert-Equal $record.Type "System.Management.Automation.PSCustomObject" `
        "The selected profile must be one record, not the inventory array"
    Assert-Equal $record.Name "novel-production" "The inventory selected the wrong profile"
    Assert-Equal $record.Path "C:\fixture root\novel production.yaml" `
        "The selected absolute profile path was changed"
}

Invoke-Case "Test-ManagerRestartsWithReadOnlyPreflightCallback" {
    $managerPath = Join-Path $PSScriptRoot "..\Manage-NovelProduction.ps1"
    $tokens = $null
    $parseErrors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($managerPath, [ref]$tokens, [ref]$parseErrors)
    $restartArm = @($ast.FindAll({
        param($node)
        $node -is [System.Management.Automation.Language.SwitchStatementAst] -and
            $node.Clauses -and $node.Extent.Text -match '"Restart"'
    }, $true) | Select-Object -First 1)[0]
    Assert-True ($null -ne $restartArm) "Restart switch arm is missing"
    Assert-Contains $restartArm.Extent.Text "-Preflight `$restartPreflightAction" `
        "Restart does not pass the read-only preflight into the shared lifecycle helper"
    $preflight = @($ast.FindAll({
        param($node)
        $node -is [System.Management.Automation.Language.ScriptBlockExpressionAst] -and
            $node.Extent.Text -match 'Confirm-RestartPreflight'
    }, $true))
    Assert-True ($preflight.Count -gt 0) "Restart preflight callback is missing"
}

Invoke-Case "Test-RealProfilePreflightFailureDoesNotStopManagedServices" {
    $managerPath = Join-Path $PSScriptRoot "..\Manage-NovelProduction.ps1"
    $tokens = $null
    $parseErrors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($managerPath, [ref]$tokens, [ref]$parseErrors)
    $definition = @($ast.FindAll({
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
            $node.Name -eq "Confirm-RestartPreflight"
    }, $true) | Select-Object -First 1)[0]
    Assert-True ($null -ne $definition) "Confirm-RestartPreflight function is missing"
    $runner = {
        param($FunctionDefinition)
        $apiExe = "api.exe"; $mcpPython = "python.exe"; $tunnelExe = "tunnel.exe"
        $dataRoot = "data"; $stageReport = "stage.json"; $webuiDist = "webui"
        $apiPort = 18767; $tunnelHealthPort = 18768
        $state = [pscustomobject]@{ api = $null; tunnel = $null }
        function Test-Path { return $true }
        function Get-ManagedProcess { return $null }
        function Get-ListenerOwnerState { return "free" }
        function Confirm-StagedData { return $null }
        function Get-ProfileRecord { return [pscustomobject]@{ path = "C:\fixture profile.yaml" } }
        function Inspect-Profile {
            return [pscustomobject]@{
                health_listen_addr = "127.0.0.1:18768"
                admin_open_browser = $false
                credential_available = $false
                api_url = "http://127.0.0.1:18767"
                mcp_module_present = $true
                repository_path_present = $true
                retired_repository_reference_present = $false
            }
        }
        . $FunctionDefinition
        $events = New-Object 'System.Collections.Generic.List[string]'
        $message = ""
        try {
            Invoke-NovelProductionRestart `
                -Preflight { Confirm-RestartPreflight } `
                -StopTunnel { $events.Add("stop-tunnel") } `
                -StopApi { $events.Add("stop-api") } `
                -StartApi { $events.Add("start-api") } `
                -StartTunnel { $events.Add("start-tunnel") } `
                -TestTunnelActive { return $false }
        } catch { $message = $_.Exception.Message }
        return [pscustomobject]@{ Events = @($events.ToArray()); Message = $message }
    }
    $result = & $runner ([scriptblock]::Create($definition.Extent.Text))
    Assert-Equal $result.Events.Count 0 "An invalid imported profile must not stop the running API or Tunnel"
    Assert-Contains $result.Message "cause=restart_preflight_profile_invalid" `
        "Profile preflight failure must identify the sanitized profile cause"
}

Invoke-Case "Test-ApiOnlyRestartPreflightChecksApiPortBeforeAnyStop" {
    $managerPath = Join-Path $PSScriptRoot "..\Manage-NovelProduction.ps1"
    $tokens = $null
    $parseErrors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($managerPath, [ref]$tokens, [ref]$parseErrors)
    $definition = @($ast.FindAll({
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
            $node.Name -eq "Confirm-RestartPreflight"
    }, $true) | Select-Object -First 1)[0]
    Assert-True ($null -ne $definition) "Confirm-RestartPreflight function is missing"
    $runner = {
        param($FunctionDefinition)
        $apiExe = "api.exe"; $mcpPython = "python.exe"; $tunnelExe = "tunnel.exe"
        $dataRoot = "data"; $stageReport = "stage.json"; $webuiDist = "webui"
        $apiPort = 18767; $tunnelHealthPort = 18768
        $state = [pscustomobject]@{
            api = $null
            tunnel = $null
            checkedPorts = New-Object 'System.Collections.Generic.List[int]'
        }
        function Test-Path { return $true }
        function Confirm-StagedData { return $null }
        function Get-ManagedProcess { return $null }
        function Get-ListenerOwnerState([int]$Port, $ManagedProcess) {
            $state.checkedPorts.Add($Port)
            if ($Port -eq $apiPort) { return "other" }
            return "free"
        }
        function Get-ProfileRecord { throw "ApiOnly Restart must not inspect the Tunnel profile" }
        . $FunctionDefinition
        $events = New-Object 'System.Collections.Generic.List[string]'
        $message = ""
        try {
            Invoke-NovelProductionRestart `
                -Preflight { Confirm-RestartPreflight -ApiOnly } `
                -StopTunnel { $events.Add("stop-tunnel") } `
                -StopApi { $events.Add("stop-api") } `
                -StartApi { $events.Add("start-api") } `
                -StartTunnel { $events.Add("start-tunnel") } `
                -TestTunnelActive { return $false } -ApiOnly
        } catch { $message = $_.Exception.Message }
        return [pscustomobject]@{
            Events = @($events.ToArray())
            Message = $message
            CheckedPorts = @($state.checkedPorts.ToArray())
        }
    }
    $result = & $runner ([scriptblock]::Create($definition.Extent.Text))
    Assert-Equal $result.CheckedPorts.Count 1 "ApiOnly Restart should inspect only the API port"
    Assert-Equal $result.CheckedPorts[0] 18767 "ApiOnly Restart did not inspect the API port"
    Assert-Contains $result.Message "cause=restart_preflight_port_owned_by_untracked_process" `
        "An untracked API port owner must fail ApiOnly Restart preflight"
    Assert-Equal $result.Events.Count 0 "An occupied API port must not stop or start either service"
}

Invoke-Case "Test-TrackedManagerTemplateHasSanitizedConfigAndMatchingOperations" {
    $managerPath = Join-Path $PSScriptRoot "..\Manage-NovelProduction.ps1"
    $templatePath = Join-Path $PSScriptRoot "..\Manage-NovelProduction.ps1.template"
    Assert-True (Test-Path -LiteralPath $templatePath -PathType Leaf) "Generic Manager template is missing"
    $templateText = Get-Content -LiteralPath $templatePath -Raw
    Assert-True ($templateText -match '<CONFIGURE_[A-Z0-9_]+>') "Template lacks explicit local configuration placeholders"
    Assert-Equal ([regex]::Matches($templateText, '<CONFIGURE_[A-Z0-9_]+>').Count) 5 `
        "Template should expose only the five local configuration values"
    Assert-True ($templateText -notmatch '(?im)^[A-Z]:\\(?:NP-Migration|NovelProduction-Migration-Prep|Users)\\') `
        "Template contains a machine-specific absolute path"
    $managerTokens = $null; $managerErrors = $null; $templateTokens = $null; $templateErrors = $null
    $managerAst = [System.Management.Automation.Language.Parser]::ParseFile($managerPath, [ref]$managerTokens, [ref]$managerErrors)
    $templateAst = [System.Management.Automation.Language.Parser]::ParseFile($templatePath, [ref]$templateTokens, [ref]$templateErrors)
    Assert-Equal @($managerErrors).Count 0 "Local Manager has a parse error"
    Assert-Equal @($templateErrors).Count 0 "Generic Manager template has a parse error"
    foreach ($name in @("Get-ProfileRecord", "Inspect-Profile", "Confirm-StagedData", "Confirm-RestartPreflight", "Get-Listeners", "Get-ListenerOwnerState", "Start-Api", "Start-Tunnel")) {
        $local = @($managerAst.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name }, $true) | Select-Object -First 1)[0]
        $generic = @($templateAst.FindAll({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name }, $true) | Select-Object -First 1)[0]
        Assert-True ($null -ne $local -and $null -ne $generic) "Manager template parity is missing function $name"
        Assert-Equal $generic.Extent.Text $local.Extent.Text "Template function $name is out of sync with the local Manager"
    }
}

Invoke-Case "Test-ManagerStopRejectsMismatchedProcessIdentity" {
    $managerPath = Join-Path $PSScriptRoot "..\Manage-NovelProduction.ps1"
    $tokens = $null
    $parseErrors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile(
        $managerPath,
        [ref]$tokens,
        [ref]$parseErrors
    )
    $definition = @($ast.FindAll({
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
            $node.Name -eq "Stop-TrackedProcess"
    }, $true) | Select-Object -First 1)[0]
    Assert-True ($null -ne $definition) "Stop-TrackedProcess function is missing"
    $stopFunction = [scriptblock]::Create($definition.Extent.Text)
    $runner = {
        param($FunctionDefinition)
        function Get-Process {
            param([int]$Id, [string]$ErrorAction)
            return [pscustomobject]@{ Id = $Id }
        }
        function Get-ManagedProcess {
            param($Record, [string]$ExpectedPath)
            return $null
        }
        . $FunctionDefinition
        try {
            Stop-TrackedProcess "API" ([pscustomobject]@{ pid = 123; started_utc = "2026-01-01T00:00:00Z" }) "api.exe"
            return "no failure"
        } catch {
            return $_.Exception.Message
        }
    }
    $message = & $runner $stopFunction
    Assert-Contains $message "identity no longer matches" "Mismatched process was not rejected"
    Assert-Contains $message "state were left unchanged" "Mismatched process handling did not preserve state"
}

if ($script:failed -gt 0) {
    Write-Output "Operations tests: $($script:passed) passed, $($script:failed) failed."
    exit 1
}

Write-Output "Operations tests: $($script:passed) passed, 0 failed."
exit 0
